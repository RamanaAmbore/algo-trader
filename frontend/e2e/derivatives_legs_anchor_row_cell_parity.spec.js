/**
 * derivatives_legs_anchor_row_cell_parity.spec.js
 *
 * Operator follow-up bug report (2026-11-28/29), AFTER the pinned-cell
 * background-unification fix (commit 15f181c1a) shipped: a screenshot
 * of the GOLD underlying-anchor row directly above a real
 * GOLD-27NOV26-123000-CE leg row showed (1) a visibly different pinned-
 * cell background shade between the two rows, and (2) the checkbox not
 * lining up between them. Operator's own theory: "the grid cells are
 * using standalone code" — i.e. the anchor row's pinned cells might be
 * bypassing the shared `--row-bg`/`.grid-pin-bg` mechanism entirely.
 *
 * Investigation found TWO separate things, only one of which was a bug:
 *
 *  1. Background shade — NOT a bug, NOT a bypass. Live computed-style
 *     capture confirmed the anchor row's pinned cells DO go through the
 *     identical `.grid-pin-bg` composite every leg-row pinned cell
 *     uses (`background-image: linear-gradient(var(--row-bg)...),
 *     none` over an opaque `rgb(29,42,68)` floor) — they just read a
 *     legitimately different `--row-bg` input: `--c-underlying-bg`
 *     (purple, `rgba(192,132,252,0.10)`), the SAME token MarketPulse's
 *     own `.ag-row.row-und .ag-col-sym` rule already uses for this
 *     exact "underlying spot, not a held position" row type — a
 *     pre-existing, deliberate visual convention, unrelated to and
 *     unchanged by the pinned-column fix.
 *
 *  2. Checkbox/cell vertical alignment — a REAL, independent bug. The
 *     anchor row's markup carried ONE MORE `<span class="num">` than
 *     there are column tracks in `.cand-grid`/`.cand-grid-no-state` (23
 *     children vs 22 tracks in 'legs' mode). CSS Grid auto-placement
 *     wrapped that orphan 23rd item into a second, auto-sized implicit
 *     row, so the row's real 26px height (`--grid-row-height`) ended up
 *     split across TWO row tracks instead of one. `align-items:
 *     stretch` correctly stretched every cell to fill ITS OWN track —
 *     which was now only ~18.6px, not the full 26px — so the checkbox
 *     (and every other cell) sat visibly higher/smaller than a real leg
 *     row's own cells. Fixed by removing the one orphan element, and by
 *     switching `.cand-row-underlying-anchor` from `min-height` (a
 *     floor, which silently allowed this row to resolve taller than a
 *     real leg row) to `height` (forces exact parity, matching the
 *     rule's own pre-existing "Height parity with real leg rows"
 *     comment, which the orphan element had quietly defeated).
 *
 * Five quality dimensions:
 *  1. SSOT   — reads the real rendered DOM/computed style, not a
 *              reimplementation of the grid/subgrid math.
 *  2. Perf   — one page load, a handful of cheap DOM reads.
 *  3. Stale  — a source-level track-count check pins the exact
 *              23-children-in-legs-mode / 24-with-St shape (22/23 before
 *              the 2026-12-03 Model Price column addition), so a future
 *              column add/remove that forgets to update this row fails
 *              this spec immediately, not as a silent visual drift.
 *  4. Reuse  — reuses the same `.grid-pin-bg`/`--row-bg` mechanism
 *              checks established in derivatives_legs_account_column_
 *              pin.spec.js, applied to the anchor row specifically.
 *  5. UX     — asserts the actual on-screen pixel offset of the
 *              checkbox relative to its OWN row's top edge is IDENTICAL
 *              between the anchor row and a real leg row — the literal
 *              "do they line up" the operator asked about.
 *
 * Run:
 *   cd frontend && npx playwright test \
 *     e2e/derivatives_legs_anchor_row_cell_parity.spec.js
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import { fileURLToPath } from 'url';
import { dirname, join } from 'path';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(60_000);
test.use({ launchOptions: { ignoreDefaultArgs: ['--hide-scrollbars'] } });

const __dirname = dirname(fileURLToPath(import.meta.url));
const PAGE_SOURCE_PATH = join(
  __dirname, '..', 'src', 'routes', '(algo)', 'admin', 'derivatives', '+page.svelte'
);

const UNDERLYING = 'GOLD';
const ACCOUNT = 'ZG0790';
const FUTURE_EXPIRY = '2026-11-27';

function _ceRow(sym, qty, strike) {
  return {
    tradingsymbol: sym, symbol: sym, exchange: 'MCX',
    quantity: qty, opening_quantity: qty, overnight_quantity: qty,
    day_buy_quantity: 0, day_sell_quantity: 0, day_sell_value: 0,
    average_price: 150.0, last_price: 160.0, close_price: 145.0,
    pnl: 750.0, day_change_val: 750.0, unrealised_pnl: 750.0, realised_pnl: 0,
    account: ACCOUNT, source: 'live', strike,
  };
}

async function _setup(page) {
  await loginAsAdmin(page);
  const rows = [_ceRow('GOLD26NOV123000CE', 1, 123000)];
  const instruments = [
    { s: 'GOLD26NOV123000CE', e: 'MCX', t: 'CE', ls: 1, ts: 1, u: UNDERLYING, x: FUTURE_EXPIRY, k: 123000 },
    { s: 'GOLD26NOVFUT', e: 'MCX', t: 'FUT', ls: 1, ts: 1, u: UNDERLYING, x: FUTURE_EXPIRY },
  ];
  await page.route('**/api/positions**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ rows, summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null }) });
  });
  await page.route('**/api/instruments**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ cycle_date: '2026-11-27', count: instruments.length, items: instruments }) });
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
  await page.goto(`/admin/derivatives?u=${UNDERLYING}`, { waitUntil: 'domcontentloaded', timeout: 30_000 });
  await expect(page.locator('#opt-legs-view')).toBeVisible({ timeout: 20_000 });
  await expect(page.locator('.cand-row-underlying-anchor').first()).toBeVisible({ timeout: 20_000 });
  await expect(page.locator('.cand-row:not(.cand-row-underlying-anchor):not(.cand-row-total)').first()).toBeVisible({ timeout: 20_000 });
  await page.waitForTimeout(300);
}

test.describe('Derivatives Legs grid — underlying-anchor row cell parity with real leg rows', () => {
  test('source: anchor row child-span count matches the column-track count exactly (legs mode, no St)', () => {
    const src = readFileSync(PAGE_SOURCE_PATH, 'utf-8');
    const anchorStart = src.indexOf('<div class="cand-row-underlying-anchor"');
    expect(anchorStart).toBeGreaterThanOrEqual(0);
    const anchorEnd = src.indexOf('</div>', anchorStart);
    // Strip HTML comments FIRST — this block's own explanatory comments
    // (e.g. documenting the historical bug this test guards) can quote
    // markup-shaped text as prose, which would otherwise false-positive
    // a naive `<span` substring count. Same pitfall already hit once
    // earlier this session (a `.cand-sym-acct` color-mix comment).
    const anchorBlock = src.slice(anchorStart, anchorEnd).replace(/<!--[\s\S]*?-->/g, '');

    // Count TOP-LEVEL `<span` opening tags, excluding the entire
    // `{#if legsTab !== 'legs'} ... {/if}` St-cell branch (which itself
    // contains a NESTED `<span class="cand-state-badge-btn">` that must
    // not be double-counted as a top-level grid cell either way).
    const ifStart = anchorBlock.indexOf("{#if legsTab !== 'legs'}");
    const ifEnd = anchorBlock.indexOf('{/if}', ifStart) + '{/if}'.length;
    expect(ifStart).toBeGreaterThanOrEqual(0);
    expect(ifEnd).toBeGreaterThan(ifStart);
    const outsideIf = anchorBlock.slice(0, ifStart) + anchorBlock.slice(ifEnd);
    const spanOpens = (outsideIf.match(/<span[\s>]/g) || []).length;

    // `.cand-grid-no-state` (legs mode, no St) column count: checkbox,
    // symbol, account, ltp, chg%, lots, model price (2026-12-03, NEW),
    // qty, o/n qty, avg, prev close, day pnl, pnl, pnl%, exp pnl,
    // extrinsic, capt% (extrinsic/capt% swapped 2026-12-03), iv, delta,
    // gamma, theta, vega, ev = 23.
    expect(spanOpens, 'anchor row (legs mode) must have exactly 23 pinned/data cells, matching .cand-grid-no-state\'s 23 column tracks — not 22 (missing a cell) or 24 (an orphan element that wraps into a second implicit grid row)').toBe(23);
  });

  test('live: anchor row and a real leg row resolve to the IDENTICAL height (--grid-row-height, no internal row-track split)', async ({ page }) => {
    await _setup(page);
    const heights = await page.evaluate(() => {
      const anchor = document.querySelector('.cand-row-underlying-anchor');
      const leg = document.querySelector('.cand-row:not(.cand-row-underlying-anchor):not(.cand-row-total)');
      return {
        anchorH: anchor.getBoundingClientRect().height,
        legH: leg.getBoundingClientRect().height,
        anchorGridTemplateRows: getComputedStyle(anchor).gridTemplateRows,
      };
    });
    expect(heights.anchorH).toBeCloseTo(heights.legH, 1);
    // A SINGLE resolved row-track value (no internal space character) —
    // confirms the orphan-element-induced second implicit row is gone.
    expect(heights.anchorGridTemplateRows.trim().split(/\s+/).length, `expected one row track, got "${heights.anchorGridTemplateRows}"`).toBe(1);
  });

  test('live: anchor row checkbox and leg row checkbox sit at the IDENTICAL pixel offset from their own row\'s top edge (and identical X)', async ({ page }) => {
    await _setup(page);
    const d = await page.evaluate(() => {
      const anchorRow = document.querySelector('.cand-row-underlying-anchor');
      const anchorCb = anchorRow.querySelector('input[type="checkbox"]');
      const legRow = document.querySelector('.cand-row:not(.cand-row-underlying-anchor):not(.cand-row-total)');
      // 2026-11-29 pinned-checkbox fix: `.cand-pin-cb` is now the
      // full-width WRAPPER span (matching the anchor row's own
      // `.cand-anchor-checkbox-cell` wrapper), not the checkbox widget
      // itself — compare the actual <input> elements so this stays an
      // apples-to-apples checkbox-widget position check, not a
      // wrapper-span-vs-bare-input mismatch.
      const legCb = legRow.querySelector('.cand-pin-cb input[type="checkbox"]');
      const ar = anchorRow.getBoundingClientRect();
      const ac = anchorCb.getBoundingClientRect();
      const lr = legRow.getBoundingClientRect();
      const lc = legCb.getBoundingClientRect();
      return {
        anchorOffsetY: ac.top - ar.top,
        legOffsetY: lc.top - lr.top,
        anchorX: ac.left,
        legX: lc.left,
      };
    });
    expect(d.anchorOffsetY, `anchor checkbox top-offset ${d.anchorOffsetY} must match leg checkbox top-offset ${d.legOffsetY}`).toBeCloseTo(d.legOffsetY, 1);
    expect(d.anchorX, `anchor checkbox X ${d.anchorX} must match leg checkbox X ${d.legX}`).toBeCloseTo(d.legX, 1);
  });

  test('live: anchor row pinned cells go through the SAME shared .grid-pin-bg composite as a leg row — different --row-bg input, not a bypass', async ({ page }) => {
    await _setup(page);
    const d = await page.evaluate(() => {
      function dump(el) {
        const cs = getComputedStyle(el);
        return { bg: cs.backgroundColor, bgImage: cs.backgroundImage, rowBg: cs.getPropertyValue('--row-bg') };
      }
      const anchorCbCell = document.querySelector('.cand-row-underlying-anchor > .cand-anchor-checkbox-cell');
      const legCb = document.querySelector('.cand-row:not(.cand-row-underlying-anchor):not(.cand-row-total) > .cand-pin-cb');
      return { anchorCbCell: dump(anchorCbCell), legCb: dump(legCb) };
    });
    // Both resolve through the identical two-layer composite shape —
    // `linear-gradient(<row-bg>, <row-bg>), <opaque floor>` — never a
    // bespoke/standalone rule. The actual --row-bg VALUE legitimately
    // differs (anchor = the pre-existing purple underlying-row
    // convention, leg = whatever stripe/hover state applies) — that
    // is NOT the bug; a shared mechanism with different inputs is
    // exactly the design.
    // NOTE: a plain `[^,]+` for the first gradient-stop group would
    // stop at the FIRST comma, which is INSIDE the rgba()/color() value
    // itself (those have internal commas) — use a non-greedy match
    // against the stable `), rgba` and `), none` anchors instead.
    const bgImageShape = /^linear-gradient\(.+\),\s*none$/;
    expect(d.anchorCbCell.bgImage).toMatch(bgImageShape);
    expect(d.legCb.bgImage).toMatch(bgImageShape);
    expect(d.anchorCbCell.bg).toBe('rgb(29, 42, 68)');
    expect(d.legCb.bg).toBe('rgb(29, 42, 68)');
    // The anchor row's own real background is the pre-existing purple
    // underlying-row convention — confirms it is not accidentally
    // inheriting a stray/transparent value.
    expect(d.anchorCbCell.rowBg.trim()).toBe('rgba(192, 132, 252, 0.10)');
  });
});
