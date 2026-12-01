/**
 * derivatives_snapshot_underlying_pin.spec.js
 *
 * Operator follow-up (2026-11-28) to the Legs-grid pinned-identity-
 * column feature: the Snapshot grid (`.byund-grid`, same `+page.svelte`
 * file, per-underlying rollup below the Legs/Paired/Exp Close grid) is
 * ALSO a hand-rolled grid with `min-width: 990px` + `overflow-x: auto`
 * (`.byund-scroll`) and its own identity column (Underlying) — it can
 * horizontally scroll on narrow/mobile viewports with no pinning. This
 * pins "Underlying" the same way, reusing the exact shared primitives
 * built for the Legs grid rather than a bespoke rule:
 *   - `.grid-pin-sticky` (app.css) — `position: sticky`, `z-index: 1`,
 *     `left: var(--pin-left, 0px)`. No `--pin-left` override is needed
 *     here: Underlying is both the first AND only pinned column in this
 *     grid (unlike the Legs grid's checkbox+St+Symbol+Account block),
 *     so the utility's own `0px` default is exactly right.
 *   - `.grid-pin-divider` (app.css) — the off-white box-shadow divider,
 *     `var(--grid-pin-divider)`, the SAME token the Legs grid and
 *     MarketPulse's ag-Grid pinned columns use. This REPLACES `.byund-
 *     und`'s previous bespoke 0.40-alpha slate box-shadow (a different,
 *     independently-chosen value for the identical visual concept), so
 *     all three surfaces' pinned-column dividers are now visually
 *     identical, not three separate decisions.
 *   - Deliberately NOT applied to the TOTAL row's cell — `.byund-und-
 *     total` already sets `box-shadow: none` on purpose (the TOTAL
 *     row's own amber stratum is the boundary there); only `.grid-pin-
 *     sticky` (position only) is added to that cell, so "TOTAL" itself
 *     doesn't scroll away.
 *
 * This grid has no vertical scroll (`.byund-scroll` sets no `max-
 * height`/`overflow-y`), so — unlike the Legs grid's header — the
 * header row needs no `position: sticky; top`, only the per-cell
 * `.grid-pin-sticky` for the horizontal pin.
 *
 * Five quality dimensions:
 *  1. SSOT   — reads the real rendered DOM (`getComputedStyle`,
 *              bounding boxes), not a reimplementation of the pin math.
 *  2. Perf   — one page load; a couple of cheap scroll/measure probes.
 *  3. Stale  — a static source check pins that `.byund-und` carries
 *              both shared classes in the header/row (and only the
 *              sticky one, not the divider, in TOTAL), and that the
 *              bespoke box-shadow literal is gone from `.byund-und`'s
 *              own rule — so a future edit can't silently drop the
 *              shared-primitive reuse back to a bespoke value.
 *  4. Reuse  — the test itself reuses `_mockCommonEndpoints`'s shape
 *              from the Legs-grid specs; the FEATURE reuses the exact
 *              `.grid-pin-sticky`/`.grid-pin-divider`/`--grid-pin-
 *              divider` primitives already shipped for the Legs grid,
 *              asserted directly rather than re-implemented.
 *  5. UX     — asserts the pinned Underlying cell's on-screen X
 *              position is unchanged by further horizontal scroll
 *              while a non-pinned numeric cell's X position does
 *              change (the real visible behaviour).
 *
 * Run:
 *   cd frontend && npx playwright test \
 *     e2e/derivatives_snapshot_underlying_pin.spec.js
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import { fileURLToPath } from 'url';
import { dirname, join } from 'path';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(60_000);
// Same rationale as the Legs-grid specs — un-hide scrollbars so
// `.byund-scroll` genuinely needs (and shows) real horizontal scroll.
test.use({ launchOptions: { ignoreDefaultArgs: ['--hide-scrollbars'] } });

const __dirname = dirname(fileURLToPath(import.meta.url));
const PAGE_SOURCE_PATH = join(
  __dirname, '..', 'src', 'routes', '(algo)', 'admin', 'derivatives', '+page.svelte'
);

const UNDERLYING = 'NIFTY';
const ACCOUNT = 'ZG0790';
const FUTURE_EXPIRY = '2026-12-31';
const DERIV_URL = `/admin/derivatives?u=${UNDERLYING}`;

function _ceRow(sym, qty, strike) {
  return {
    tradingsymbol: sym, symbol: sym, exchange: 'NFO',
    quantity: qty, opening_quantity: qty, overnight_quantity: qty,
    day_buy_quantity: 0, day_sell_quantity: 0, day_sell_value: 0,
    average_price: 150.0, last_price: 160.0, close_price: 145.0,
    pnl: 750.0, day_change_val: 750.0, unrealised_pnl: 750.0, realised_pnl: 0,
    account: ACCOUNT, source: 'live', strike,
  };
}

async function _mockCommonEndpoints(page, rows, instruments) {
  await page.route('**/api/positions**', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows, summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null }),
    });
  });
  await page.route('**/api/instruments**', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ cycle_date: '2026-09-29', count: instruments.length, items: instruments }),
    });
  });
  await page.route('**/api/holdings**', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: [], summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null }),
    });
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
        underlying: UNDERLYING, spot: 23000, spot_prev_close: 22900,
        legs: (body?.legs ?? []).map((l) => ({ ...l, greeks: _greeks })),
        payoff: [
          { spot: 20000, today_value: -500, expiry_value: -500 },
          { spot: 23000, today_value: 750, expiry_value: 750 },
          { spot: 26000, today_value: 2000, expiry_value: 2000 },
        ],
        risk: { breakevens: [22000] }, breakevens: [22000],
        pnl_at_spot: 750, exp_pnl_at_spot: 750,
        dte: 180, iv: 0.18, aggregate_greeks: _greeks,
      }),
    });
  });
  await page.route('**/api/quotes/stream', async (route) => {
    route.fulfill({ status: 200, contentType: 'text/event-stream', body: 'event: heartbeat\ndata: {}\n\n' });
  });
}

async function setup(page) {
  await loginAsAdmin(page);
  const strikes = [20000, 20200, 20400];
  const rows = strikes.map((k, i) => _ceRow(`NIFTY26JUN${k}CE`, i % 2 === 0 ? 75 : -75, k));
  const instruments = strikes.map((k) => ({
    s: `NIFTY26JUN${k}CE`, e: 'NFO', t: 'CE', ls: 75, ts: 0.05, u: UNDERLYING, x: FUTURE_EXPIRY, k,
  }));
  await _mockCommonEndpoints(page, rows, instruments);
  await page.goto(DERIV_URL, { waitUntil: 'domcontentloaded', timeout: 30_000 });
  await expect(page.locator('#opt-legs-view')).toBeVisible({ timeout: 20_000 });
  await expect(page.locator('.byund-row:not(.byund-row-total)').first()).toBeVisible({ timeout: 20_000 });
  await page.waitForTimeout(300);
}

test.describe('Derivatives Snapshot grid — Underlying column pinned (shared primitives)', () => {
  test('source: .byund-und reuses the shared .grid-pin-sticky/.grid-pin-divider classes, not a bespoke rule', () => {
    const src = readFileSync(PAGE_SOURCE_PATH, 'utf-8');

    expect(src, 'header Underlying cell must carry byund-und + both shared pin classes')
      .toMatch(/<span class="byund-und grid-pin-sticky grid-pin-divider">Underlying<\/span>/);
    expect(src, 'leg row Underlying cell must carry byund-und + both shared pin classes')
      .toMatch(/<span class="byund-und grid-pin-sticky grid-pin-divider">\{g\.underlying\}<\/span>/);
    // SUPERSEDED 2026-11-29 (audit finding #8): this used to assert the
    // TOTAL cell carries grid-pin-sticky but NOT grid-pin-divider,
    // believing box-shadow:none parity with the Legs grid's own TOTAL
    // row was correct. False — Legs TOTAL's own last pinned column
    // (Account) DOES carry grid-pin-divider unconditionally. Genuine
    // parity means this cell carries it too.
    expect(src, 'TOTAL row cell must carry grid-pin-sticky AND grid-pin-divider — genuine parity with the Legs grid TOTAL row')
      .toMatch(/<span class="byund-und byund-und-total grid-pin-sticky grid-pin-divider" title="F&O positions total">TOTAL<\/span>/);

    const byundUndBlock = src.match(/\.byund-und\s*\{[^}]*\}/);
    expect(byundUndBlock, '.byund-und base rule not found').toBeTruthy();
    expect(
      byundUndBlock[0],
      '.byund-und base rule must no longer declare its own bespoke box-shadow divider — ' +
        'that is now the shared .grid-pin-divider utility class applied in markup'
    ).not.toMatch(/box-shadow:/);
    // 2026-11-29 audit finding #4 (rewrite — see
    // derivatives_pinned_column_opacity_audit.spec.js for the dedicated
    // regression coverage): the flat `color-mix(...)` composite above
    // was itself the bug this suite's own "odd-stripe and hover
    // overrides" test (below) existed to patch around — a flat literal
    // can't know the row's real state, so odd/hover each needed their
    // own hand-duplicated override rule. `.byund-und` now reads the
    // shared `--row-bg` custom property instead (the same mechanism the
    // Legs grid's `.cand-sym-acct` already used), so this background is
    // a 3-layer composite — identity tint, `--row-bg`, opaque floor —
    // not a flat color-mix string.
    expect(
      byundUndBlock[0],
      '.byund-und background must read the shared --row-bg custom property, composited ' +
        'over the shared opaque floor token — not a flat color-mix literal that cannot ' +
        'vary by row state'
    ).toMatch(/var\(--row-bg, transparent\), var\(--row-bg, transparent\)\)[\s\S]*var\(--grid-pin-bg-base, #1d2a44\)/);
  });

  test('live: Underlying cells are sticky-positioned, and the generic divider token is the shared one', async ({ page }) => {
    await setup(page);
    const check = await page.evaluate(() => {
      const hdr = document.querySelector('.byund-headrow > .byund-und');
      const row = document.querySelector('.byund-row:not(.byund-row-total) > .byund-und');
      const total = document.querySelector('.byund-row-total > .byund-und');
      return {
        hdrPos: hdr && getComputedStyle(hdr).position,
        rowPos: row && getComputedStyle(row).position,
        totalPos: total && getComputedStyle(total).position,
        rowBoxShadow: row && getComputedStyle(row).boxShadow,
        totalBoxShadow: total && getComputedStyle(total).boxShadow,
      };
    });
    expect(check.hdrPos).toBe('sticky');
    expect(check.rowPos).toBe('sticky');
    expect(check.totalPos).toBe('sticky');
    // rgba(255,255,255,0.08) — the shared --grid-pin-divider token.
    expect(check.rowBoxShadow).toMatch(/rgba\(255,\s*255,\s*255,\s*0\.08\)/);
    // SUPERSEDED 2026-11-29 (audit finding #8): TOTAL now carries the
    // divider too, for genuine parity with the Legs grid's own TOTAL
    // row (see the source test above).
    expect(check.totalBoxShadow).toMatch(/rgba\(255,\s*255,\s*255,\s*0\.08\)/);
  });

  // Regression guard for the operator-reported "scrolled column data
  // shows through the pinned columns" bug (screenshot-confirmed on the
  // Legs grid, 2026-11-28) — the identical mechanism applied here:
  // `.byund-und`'s own background was fixed from a flat 10%-alpha
  // `rgba(...)` to a `color-mix(...)` against the opaque navy base.
  // CORRECTION (same day, follow-up audit): `isolation: isolate` + a
  // z-index bump to 2, on a theory that scroll-time compositing-layer
  // promotion needed it, was retracted — hit-testing found no actual
  // paint-order problem at z-index 1, and `position: sticky` + a
  // non-`auto` z-index already creates a stacking context on its own.
  // `.grid-pin-sticky` is back to z-index 1, no isolation.
  // ALSO found in the same audit: `.byund-row:nth-of-type(odd) > span`
  // and `.byund-row:hover > span` both target `.byund-und` too, at
  // HIGHER specificity than `.byund-und`'s own rule — so on an odd row,
  // or on hover, this cell silently fell back to THEIR translucent
  // colour, reopening the exact bleed-through the base-rule fix above
  // just closed. Fixed with dedicated, higher-specificity overrides
  // that composite a three-layer gradient (identity tint, then the
  // row's real state colour, then opaque navy) — this test checks the
  // base/default row, the odd-striped row and the hovered row all stay
  // opaque.
  test('live: Underlying cell is fully opaque — default and hovered rows alike', async ({ page }) => {
    await setup(page);

    const dumpBg = async (locator) => locator.evaluate((el) => {
      const cs = getComputedStyle(el);
      return { bg: cs.backgroundColor, isolation: cs.isolation, zIndex: cs.zIndex };
    });
    // Same three real shapes as the Legs-grid spec: `rgb(...)` (always
    // opaque), `rgba(...)` (alpha is the 4th value), `color(srgb ...)`
    // (opaque unless it carries a `/ A` segment) — Chromium serializes a
    // `color-mix(...)`/gradient result as the modern `color()` notation,
    // not legacy `rgb()`/`rgba()`.
    const isOpaque = (bg) => {
      if (bg.startsWith('rgba(')) {
        const m = bg.match(/[\d.]+\)$/);
        return !!m && parseFloat(m[0]) === 1;
      }
      if (bg.startsWith('color(') || bg.startsWith('oklab(') || bg.startsWith('oklch(')) return !bg.includes('/');
      return bg.startsWith('rgb(');
    };

    // This fixture seeds a single by-underlying rollup row, so the
    // odd-striped-row case can't be exercised live here — it is covered
    // structurally by the source test immediately below instead (the
    // dedicated higher-specificity override exists and uses the same
    // opaque three-layer composite as this default-row check).
    const firstCell = page.locator('.byund-row:not(.byund-row-total) > .byund-und').first();
    const firstInfo = await dumpBg(firstCell);
    expect(isOpaque(firstInfo.bg), `default row: expected opaque, got "${firstInfo.bg}"`).toBe(true);
    // Round-1 fix retracted: no isolation, z-index stays at 1.
    expect(firstInfo.isolation).toBe('auto');
    expect(firstInfo.zIndex).toBe('1');

    await firstCell.hover();
    const hoverInfo = await dumpBg(firstCell);
    expect(isOpaque(hoverInfo.bg), `hovered row: expected opaque, got "${hoverInfo.bg}"`).toBe(true);
  });

  // SUPERSEDED 2026-11-29 (audit finding #4): the dedicated odd-stripe
  // and hover override rules this test originally pinned (duplicated
  // literal composites, one per row state) are gone — `.byund-und`'s
  // single base rule now reads the shared `--row-bg` custom property,
  // set per row-state by `.byund-headrow`/`.byund-row`/`:nth-of-type(odd)`/
  // `:hover` themselves (mirroring the Legs grid's `.cand-headrow`/
  // `.cand-row` mechanism), so one rule covers every state instead of
  // one rule per state. See derivatives_pinned_column_opacity_audit.spec.js
  // for the dedicated regression coverage of the rewritten mechanism.
  test('source: .byund-und reads the shared --row-bg custom property, set per row-state, instead of duplicated per-state override rules', () => {
    const src = readFileSync(PAGE_SOURCE_PATH, 'utf-8');
    expect(src).not.toContain('.byund-row:nth-of-type(odd) > .byund-und {');
    expect(src).not.toContain('.byund-row:hover > .byund-und {');
    expect(src).toMatch(/\.byund-headrow\s*\{\s*--row-bg:\s*var\(--grid-header-bg\);\s*\}/);
    expect(src).toMatch(/\.byund-row\s*\{\s*--row-bg:\s*transparent;\s*\}/);
    expect(src).toMatch(/\.byund-row:nth-of-type\(odd\)\s*\{\s*--row-bg:\s*var\(--ag-odd-row-background-color, var\(--grid-row-alt-bg\)\);\s*\}/);
    expect(src).toMatch(/\.byund-row:hover\s*\{\s*--row-bg:\s*rgba\(34, 211, 238, 0\.05\);\s*\}/);
  });

  test('live: Underlying column stays visually fixed on further horizontal scroll; a numeric cell does not', async ({ page }) => {
    // 2026-12-01 (12d059824): the Snapshot grid now fills the card width on
    // desktop, so the 700px-wide overflow this test used to rely on is only
    // ~40px and a 220px scroll clamps. Use a phone-width viewport, where the
    // grid's content floor (`min-width: max-content`) overflows by far more,
    // and assert against the ACTUALLY applied scrollLeft delta, not a fixed px.
    await page.setViewportSize({ width: 360, height: 800 });
    await setup(page);

    const firstRow = page.locator('.byund-row:not(.byund-row-total)').first();
    const undCell = firstRow.locator('.byund-und');
    const ltpCell = firstRow.locator('.num').first();
    const scroller = page.locator('.byund-scroll');

    // Scroll once first and let the grid settle, same precedent as the
    // Legs-grid pin spec (avoids a one-time Chromium track-remeasure
    // artifact on the very first transition away from scrollLeft=0).
    await scroller.evaluate((el) => { el.scrollLeft = 40; });
    await page.waitForTimeout(200);

    const before = {
      und: (await undCell.boundingBox()).x,
      ltp: (await ltpCell.boundingBox()).x,
      scroll: await scroller.evaluate((el) => el.scrollLeft),
    };

    await scroller.evaluate((el) => { el.scrollLeft = 220; });
    await page.waitForTimeout(200);

    const after = {
      und: (await undCell.boundingBox()).x,
      ltp: (await ltpCell.boundingBox()).x,
      scroll: await scroller.evaluate((el) => el.scrollLeft),
    };

    const applied = after.scroll - before.scroll;
    expect(applied, 'the Snapshot grid must actually be horizontally scrollable at 360px').toBeGreaterThan(50);
    expect(Math.abs(after.und - before.und), 'Underlying cell must not move on further horizontal scroll (pinned)').toBeLessThan(1);
    expect(Math.abs((before.ltp - after.ltp) - applied), 'LTP (non-pinned) must move by the applied scroll delta').toBeLessThan(2);
  });

  test('mobile viewport (360px): Underlying column renders and stays pinned', async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 800 });
    await setup(page);
    const firstRow = page.locator('.byund-row:not(.byund-row-total)').first();
    await expect(firstRow.locator('.byund-und')).toHaveText(UNDERLYING, { timeout: 10_000 });
    const pos = await firstRow.locator('.byund-und').evaluate((el) => getComputedStyle(el).position);
    expect(pos).toBe('sticky');
  });
});
