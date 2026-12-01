/**
 * derivatives_legs_gold_anchor_collision_and_color.spec.js
 *
 * Operator bug report (2026-11-29), verbatim: "when the top level account
 * filter in the page selected, in derivatives page, the positions grid
 * header cells for why gold is showing in two rows. the 2nd row with
 * account number for gold is not required. the first row has gold cell
 * and account cell have different colors compared to rest of the cells
 * of the same row. the positons grid in derivaives is following
 * different logic and code pattern compared to pulse positions."
 *
 * Reproduced live: an account holding BOTH an MCX GOLD CE option AND the
 * GOLD front-month future showed TWO "GOLD" rows — the LEGITIMATE
 * synthetic underlying-anchor row (`legsUnderlyingAnchor`, +page.svelte —
 * shows the underlying's own spot even though it isn't itself a held
 * position) AND the real future leg, which ALSO rendered as bare "GOLD"
 * (`CandidateLegRow.svelte`'s own `rootOfLabel()` virtual-root shortcut —
 * the SAME shortcut MarketPulse's Positions grid applies, via
 * `formatPositionSymbol`, rootOf.js).
 *
 * Operator correction: the anchor row is the legitimate one — it is the
 * REAL future leg that must disambiguate itself, by showing its own full
 * tradingsymbol (e.g. "GOLD-27NOV26-FUT") instead of the virtual root.
 * `CandidateLegRow.svelte`'s symbol cell no longer takes the virtual-root
 * branch for `c.kind === 'fut'` — a held future always shows its OWN
 * full symbol now, so it can never collide with the anchor's label
 * again. The anchor itself is unchanged.
 *
 * DELIBERATE, confirmed divergence from MarketPulse (checked live against
 * dev.ramboq.com before this fix): MarketPulse's own Positions grid still
 * shows a directly-held front-month future as bare "GOLD" — this change
 * was NOT also applied there.
 *
 * The within-row color mismatch (second part of the report) was a
 * separate, independent defect: `.cand-row-underlying-anchor`'s own
 * `background` was a flat `var(--c-underlying-bg)`, so its non-pinned
 * cells (LTP/Chg%/every blank numeric span — transparent spans with no
 * background of their own) showed through to `.cand-scroll`/
 * `.opt-legs-card`'s ambient top-to-bottom GRADIENT background, while its
 * PINNED cells (checkbox/Symbol/Account — `.grid-pin-bg`) always
 * composited against a FLAT opaque floor regardless of scroll position.
 * The anchor row sits directly under the header (the gradient's lightest
 * point), so the mismatch was most visible exactly where the operator saw
 * it. Fixed by giving the row the identical two-layer composite
 * `.cand-headrow` and `.cand-row-total` already use for this same reason.
 * The same composite was also applied to the Legs grid's odd/even stripe
 * rows (`.cand-row.row-tint-odd`/`-even`), which carried the identical
 * structural defect for any row near the top of the grid.
 *
 * Five quality dimensions:
 *  1. SSOT   — reproduces the exact live scenario (a held front-month
 *              future + option on the same underlying/account), reads
 *              the real rendered DOM/computed style.
 *  2. Perf   — one page load per test, cheap DOM/style reads.
 *  3. Stale  — a source-level check pins the exact `c.kind !== 'fut'`
 *              guard so a future refactor can't silently drop it.
 *  4. Reuse  — `formatSymbol`/`rootOfLabel` themselves are unchanged and
 *              still unit-tested elsewhere; this spec only proves the
 *              derivatives page wires the guard in.
 *  5. UX     — asserts there is exactly ONE row showing the BARE "GOLD"
 *              label (the anchor), and that the real future leg shows
 *              its own full symbol AND carries the account.
 *
 * Run:
 *   cd frontend && npx playwright test \
 *     e2e/derivatives_legs_gold_anchor_collision_and_color.spec.js
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import { fileURLToPath } from 'url';
import { dirname, join } from 'path';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(60_000);

const __dirname = dirname(fileURLToPath(import.meta.url));
const LEG_ROW_SOURCE_PATH = join(
  __dirname, '..', 'src', 'routes', '(algo)', 'admin', 'derivatives', 'CandidateLegRow.svelte'
);

const UNDERLYING = 'GOLD';
const ACCOUNT = 'ZG0790';
// Fixture expiry must stay in the future: a hard-coded past date (the old
// '2026-11-27') made the GOLD future read as expired on/after 2026-11-28,
// which switches the Legs grid onto its expired-leg branch and drops the
// bare-GOLD anchor label these tests count. Derive it ~3 weeks ahead.
const FUTURE_EXPIRY = new Date(Date.now() + 21 * 86_400_000).toISOString().slice(0, 10);

function _ceRow(sym, qty, strike, account) {
  return {
    tradingsymbol: sym, symbol: sym, exchange: 'MCX',
    quantity: qty, opening_quantity: qty, overnight_quantity: qty,
    day_buy_quantity: 0, day_sell_quantity: 0, day_sell_value: 0,
    average_price: 150.0, last_price: 160.0, close_price: 145.0,
    pnl: 750.0, day_change_val: 750.0, unrealised_pnl: 750.0, realised_pnl: 0,
    account, source: 'live', strike,
  };
}

function _futRow(sym, qty, account) {
  return {
    tradingsymbol: sym, symbol: sym, exchange: 'MCX',
    quantity: qty, opening_quantity: qty, overnight_quantity: qty,
    day_buy_quantity: 0, day_sell_quantity: 0, day_sell_value: 0,
    average_price: 120000, last_price: 123000, close_price: 122000,
    pnl: 3000.0, day_change_val: 3000.0, unrealised_pnl: 3000.0, realised_pnl: 0,
    account, source: 'live',
  };
}

const INSTRUMENTS = [
  { s: 'GOLD26NOV123000CE', e: 'MCX', t: 'CE', ls: 1, ts: 1, u: UNDERLYING, x: FUTURE_EXPIRY, k: 123000 },
  { s: 'GOLD26NOVFUT', e: 'MCX', t: 'FUT', ls: 1, ts: 1, u: UNDERLYING, x: FUTURE_EXPIRY },
];

async function _mockEndpoints(page, rows) {
  await page.route('**/api/positions**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ rows, summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null }) });
  });
  await page.route('**/api/instruments**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ cycle_date: '2026-11-27', count: INSTRUMENTS.length, items: INSTRUMENTS }) });
  });
  await page.route('**/api/holdings**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ rows: [], summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null }) });
  });
  await page.route('**/api/watchlist**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ watchlists: [], symbols: [] }) });
  });
  await page.route('**/api/options/strategy-analytics**', (route) => {
    const body = route.request().postDataJSON();
    const _greeks = { delta: 0.5, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 };
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        underlying: UNDERLYING, spot: 123000, spot_prev_close: 122000,
        legs: (body?.legs ?? []).map((l) => ({ ...l, greeks: _greeks })),
        payoff: [
          { spot: 120000, today_value: -500, expiry_value: -500 },
          { spot: 123000, today_value: 750, expiry_value: 750 },
          { spot: 126000, today_value: 2000, expiry_value: 2000 },
        ],
        risk: { breakevens: [122000] }, breakevens: [122000],
        pnl_at_spot: 750, exp_pnl_at_spot: 750,
        dte: 10, iv: 0.18, aggregate_greeks: _greeks,
        spot_anchor_contract: 'GOLD26NOVFUT',
      }),
    });
  });
  await page.route('**/api/quotes/stream', (route) => {
    route.fulfill({ status: 200, contentType: 'text/event-stream', body: 'event: heartbeat\ndata: {}\n\n' });
  });
}

/** Counts rows (anchor + real legs) whose visible text is the BARE
 *  virtual-root label "GOLD" — immediately followed by neither a digit
 *  nor a hyphen. A real leg's own dated-contract text always carries
 *  one of those right after "GOLD" (raw Kite form "GOLD26NOV123000CE",
 *  or the hyphenated display form "GOLD-27NOV26-123000-CE" /
 *  "GOLD-27NOV26-FUT") — either way distinct from the bare root. */
async function _bareGoldLabelCount(page) {
  const rows = page.locator('.cand-row-underlying-anchor, .cand-row:not(.cand-row-total)');
  const count = await rows.count();
  let n = 0;
  for (let i = 0; i < count; i++) {
    const t = (await rows.nth(i).textContent()) || '';
    if (/^GOLD(?![-\d])/.test(t.trim())) n++;
  }
  return n;
}

test.describe('Derivatives Legs grid — GOLD anchor/real-future-leg disambiguation + anchor cell color consistency', () => {
  test('a held front-month GOLD future + CE option (same account): the anchor stays the SOLE bare-"GOLD" row, and the future leg shows its own full symbol + account', async ({ page }) => {
    await loginAsAdmin(page);
    await _mockEndpoints(page, [
      _ceRow('GOLD26NOV123000CE', 1, 123000, ACCOUNT),
      _futRow('GOLD26NOVFUT', 1, ACCOUNT),
    ]);
    await page.goto(`/admin/derivatives?u=${UNDERLYING}`, { waitUntil: 'domcontentloaded', timeout: 30_000 });
    await expect(page.locator('#opt-legs-view')).toBeVisible({ timeout: 20_000 });
    await expect(page.locator('.cand-row-underlying-anchor').first()).toBeVisible({ timeout: 20_000 });
    await expect(page.locator('.cand-row:not(.cand-row-total)').first()).toBeVisible({ timeout: 20_000 });
    await page.waitForTimeout(500);

    // The anchor is the legitimate row and is unaffected by this fix.
    await expect(page.locator('.cand-row-underlying-anchor')).toHaveCount(1);
    // It is now the ONLY row reading as bare "GOLD" — the real future
    // leg has disambiguated itself.
    expect(await _bareGoldLabelCount(page)).toBe(1);

    // The real future leg carries its own full symbol and the account —
    // never the bare root, and never dropped.
    const futRow = page.locator('.cand-row:not(.cand-row-total)', { hasText: 'FUT' }).first();
    await expect(futRow).toBeVisible();
    await expect(futRow).toContainText(ACCOUNT);
    await expect(futRow).not.toContainText(/^GOLD\s/);
  });

  test('negative control: a non-MCX/CDS future-free scenario (option only) is unaffected — the anchor still renders, and no spurious relabel occurs', async ({ page }) => {
    await loginAsAdmin(page);
    await _mockEndpoints(page, [_ceRow('GOLD26NOV123000CE', 1, 123000, ACCOUNT)]);
    await page.goto(`/admin/derivatives?u=${UNDERLYING}`, { waitUntil: 'domcontentloaded', timeout: 30_000 });
    await expect(page.locator('#opt-legs-view')).toBeVisible({ timeout: 20_000 });
    await expect(page.locator('.cand-row-underlying-anchor').first()).toBeVisible({ timeout: 20_000 });
    expect(await _bareGoldLabelCount(page)).toBe(1);
  });

  // SUPERSEDED 2026-11-29 (audit finding #10): the `c.kind !== 'fut'`
  // guard + `rootOfLabel()` virtual-root branch this test pinned was
  // found to be DEAD CODE, not merely a guard — `rootOfLabel()` only
  // ever differs from `c.symbol` for a futures-shaped tradingsymbol in
  // the first place (rootOf.js's `_FUT_RE`), and every candidate's
  // `c.kind` is derived from that same symbol via `decomposeSymbol()`,
  // which sets `kind: 'fut'` for exactly that shape. So `c.kind !==
  // 'fut'` and `rootOfLabel(...) !== c.symbol` could never both be
  // true for the same row — the branch was unreachable for every row,
  // not merely redundant for futures rows. Removed; the symbol cell
  // now unconditionally renders `formatSymbol(c.symbol)`, which was
  // already the only branch that could ever execute. The operator-
  // facing invariant this test protects — a held future always shows
  // its own full symbol, never the virtual root — still holds,
  // unconditionally now, covered by this file's own live tests above
  // (e.g. "a real held GOLD future + a GOLD option on the same
  // underlying/account" and the negative control).
  test('source: the symbol cell always renders formatSymbol(c.symbol) — no virtual-root branch remains', () => {
    const src = readFileSync(LEG_ROW_SOURCE_PATH, 'utf-8');
    // The word may still appear in an explanatory comment (why it was
    // removed) — check the actual import and call sites are gone.
    expect(src).not.toMatch(/import\s*\{\s*rootOfLabel\s*\}/);
    expect(src).not.toMatch(/\{#if c\.kind !== 'fut'/);
    expect(src).not.toMatch(/rootOfLabel\(c\.symbol/);
    expect(src).toMatch(/<span class="sym-main \{_optClass\}">\{formatSymbol\(c\.symbol\)\}<\/span>/);
  });

  test('every cell in the (still-rendered) anchor row resolves to the IDENTICAL composited background — pinned and non-pinned alike', async ({ page }) => {
    await loginAsAdmin(page);
    await _mockEndpoints(page, [_ceRow('GOLD26NOV123000CE', 1, 123000, ACCOUNT)]);
    await page.goto(`/admin/derivatives?u=${UNDERLYING}`, { waitUntil: 'domcontentloaded', timeout: 30_000 });
    await expect(page.locator('#opt-legs-view')).toBeVisible({ timeout: 20_000 });
    await expect(page.locator('.cand-row-underlying-anchor').first()).toBeVisible({ timeout: 20_000 });
    await page.waitForTimeout(400);

    const d = await page.evaluate(() => {
      const anchor = document.querySelector('.cand-row-underlying-anchor');
      const pinnedLabel = anchor.querySelector('.cand-anchor-label');
      const pinnedAcct = anchor.querySelector('.cand-acct-cell');
      // A plain blank `<span class="num">` — the "rest of the cells" the
      // operator's report refers to.
      const plainCells = Array.from(anchor.querySelectorAll(':scope > span.num:not(.tf-cell)'));
      function visibleBg(el) {
        const cs = getComputedStyle(el);
        if (cs.backgroundColor !== 'rgba(0, 0, 0, 0)') return cs.backgroundColor;
        return getComputedStyle(el.parentElement).backgroundColor;
      }
      return {
        pinnedLabelBg: visibleBg(pinnedLabel),
        pinnedAcctBg: visibleBg(pinnedAcct),
        plainCellBgs: plainCells.map(visibleBg),
      };
    });

    expect(d.pinnedLabelBg).toBe(d.pinnedAcctBg);
    expect(d.plainCellBgs.length).toBeGreaterThan(0);
    for (const bg of d.plainCellBgs) {
      expect(bg, `plain cell background ${bg} must match the pinned Symbol/Account cell background ${d.pinnedLabelBg}`).toBe(d.pinnedLabelBg);
    }
  });

  test('live: an odd-striped leg row (not the anchor) also gets the two-layer opaque composite — same defect class, same fix', async ({ page }) => {
    await loginAsAdmin(page);
    await _mockEndpoints(page, [
      _ceRow('GOLD26NOV123000CE', 1, 123000, ACCOUNT),
      _futRow('GOLD26NOVFUT', 1, ACCOUNT),
    ]);
    await page.goto(`/admin/derivatives?u=${UNDERLYING}`, { waitUntil: 'domcontentloaded', timeout: 30_000 });
    await expect(page.locator('#opt-legs-view')).toBeVisible({ timeout: 20_000 });
    await expect(page.locator('.cand-row.row-tint-odd').first()).toBeVisible({ timeout: 20_000 });

    const d = await page.evaluate(() => {
      const row = document.querySelector('.cand-row.row-tint-odd');
      const cs = getComputedStyle(row);
      return { bg: cs.backgroundColor, bgImage: cs.backgroundImage };
    });
    expect(d.bg).toBe('rgb(29, 42, 68)');
    expect(d.bgImage).toMatch(/^linear-gradient\(.+\),\s*none$/);
  });
});
