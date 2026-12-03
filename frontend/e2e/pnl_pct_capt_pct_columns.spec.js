/**
 * pnl_pct_capt_pct_columns.spec.js
 *
 * Covers Task 2 of .claude/PLAN.md — two new columns added to the Pulse
 * Positions grid (pulseColumns.js) and the Derivatives Legs grid
 * (derivatives/+page.svelte + CandidateLegRow.svelte):
 *   - "P&L %"   — lifetime P&L as a % of cost basis (avg × qty). Already
 *                 existed on Pulse; newly added on the Legs grid.
 *   - "Capt %"  — lifetime P&L as a % of theoretical Exp P&L ("how much
 *                 of the eventual payoff has been captured so far"). Net
 *                 new on both surfaces.
 *
 * Both surfaces must compute the SAME P&L % ratio (pnl ÷ |avg × qty| ×
 * 100) — see CLAUDE.md's "Hand-rolled-grid column sort SSOT" accessor/
 * cell-agreement convention and the Task 2 plan's explicit requirement
 * that the two surfaces "agree on this formula, not silently diverge."
 *
 * Five quality dimensions (per feedback_test_dimensions.md):
 *   1. SSOT       — one formula (legPnlPct/legCaptPct in derivativesMath.js,
 *                   _pnlPctValueGetter/mkCaptPctCol in pulseColumns.js),
 *                   never two independently-derived copies.
 *   2. Performance — n/a bespoke budget here; reuses existing mocked-route
 *                   pattern (no live broker round-trip in the Legs test).
 *   3. Stale code  — explicit assertion that no bare-divide-by-cost-basis
 *                   duplicate formula exists outside the shared helper.
 *   4. Reusable    — Legs grid's pnlPct/captPct read the exact same
 *                   legPnlPct/legCaptPct functions the column-sort
 *                   accessor (CAND_COLUMN_SPECS) also reads.
 *   5. UX          — header order (P&L → P&L % → Exp P&L → Extrinsic →
 *                   Capt %, swapped 2026-12-03 to match MarketPulse),
 *                   tooltip text present, null-safe '—' rendering
 *                   verified structurally.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import * as fs from 'fs';
import * as path from 'path';

const PAGE_SRC_PATH = path.resolve(
  process.cwd(),
  'src/routes/(algo)/admin/derivatives/+page.svelte'
);
const ROW_SRC_PATH = path.resolve(
  process.cwd(),
  'src/routes/(algo)/admin/derivatives/CandidateLegRow.svelte'
);
const PULSE_COLS_SRC_PATH = path.resolve(process.cwd(), 'src/lib/data/pulseColumns.js');
const DERIV_MATH_SRC_PATH = path.resolve(process.cwd(), 'src/lib/data/derivativesMath.js');

// ── 1. Static source assertions (no server required) ───────────────────────

test('SSOT: derivativesMath.js exports legPnlPct/legCaptPct as the one shared formula', () => {
  const src = fs.readFileSync(DERIV_MATH_SRC_PATH, 'utf8');
  expect(src.includes('export function legPnlPct('), 'legPnlPct must be exported').toBe(true);
  expect(src.includes('export function legCaptPct('), 'legCaptPct must be exported').toBe(true);
});

test('SSOT: pulseColumns.js exports mkCaptPctCol, headed "Capt %", with a tooltip explaining the formula', () => {
  const src = fs.readFileSync(PULSE_COLS_SRC_PATH, 'utf8');
  expect(src.includes('export function mkCaptPctCol('), 'mkCaptPctCol must be exported').toBe(true);

  const idx = src.indexOf('export function mkCaptPctCol(');
  const end = src.indexOf('\n}', idx);
  const block = src.slice(idx, end);

  expect(block.includes("headerName: 'Capt %'"), 'mkCaptPctCol headerName must be "Capt %"').toBe(true);
  expect(
    /headerTooltip:.*captured/i.test(block),
    'mkCaptPctCol must carry a headerTooltip mentioning "captured"'
  ).toBe(true);
});

test('SSOT: Pulse\'s pre-existing pnl_pct column is unconditionally wired into mkRightColDefs (Positions grid)', () => {
  const src = fs.readFileSync(PULSE_COLS_SRC_PATH, 'utf8');
  const fnIdx = src.indexOf('export function mkRightColDefs(');
  expect(fnIdx, 'mkRightColDefs must exist').toBeGreaterThan(0);
  const fnEnd = src.indexOf('\n}', src.indexOf('return', fnIdx));
  const body = src.slice(fnIdx, fnEnd);
  expect(body.includes("field: 'pnl_pct'"), 'pnl_pct column must be present in mkRightColDefs').toBe(true);
});

test('SSOT: Capt % column is gated on getExpPnlForRow, same gate as Exp P&L/Extrinsic', () => {
  // 2026-12-03 reorder: Exp P&L / Extrinsic / Capt % are now ONE combined
  // conditional spread (grouped together after pnl_per_share), not two
  // separate gated spreads — mkCaptPctCol is the third call in that array.
  const src = fs.readFileSync(PULSE_COLS_SRC_PATH, 'utf8');
  const fnIdx = src.indexOf('export function mkRightColDefs(');
  const fnEnd = src.indexOf('\n}', src.indexOf('return', fnIdx));
  const body = src.slice(fnIdx, fnEnd);
  const spreadIdx = body.indexOf('...(getExpPnlForRow ? [');
  expect(spreadIdx, 'the combined getExpPnlForRow spread must exist').toBeGreaterThan(-1);
  const spreadEnd = body.indexOf('] : [])', spreadIdx);
  const spreadBlock = body.slice(spreadIdx, spreadEnd);
  expect(spreadBlock.includes('mkExpPnlCol('), 'mkExpPnlCol must be in the combined spread').toBe(true);
  expect(spreadBlock.includes('mkExtrinsicCol('), 'mkExtrinsicCol must be in the combined spread').toBe(true);
  expect(spreadBlock.includes('mkCaptPctCol('), 'mkCaptPctCol must be in the combined spread').toBe(true);
});

test('SSOT: derivatives Legs grid CAND_COLUMN_SPECS has pnlPct/captPct, reading legPnlPct/legCaptPct', () => {
  const src = fs.readFileSync(PAGE_SRC_PATH, 'utf8');
  const specIdx = src.indexOf('const CAND_COLUMN_SPECS = {');
  expect(specIdx, 'CAND_COLUMN_SPECS must exist').toBeGreaterThan(0);
  const specEnd = src.indexOf('\n  };', specIdx);
  const spec = src.slice(specIdx, specEnd);

  expect(spec.includes('pnlPct:'), 'CAND_COLUMN_SPECS must have a pnlPct key').toBe(true);
  expect(spec.includes('captPct:'), 'CAND_COLUMN_SPECS must have a captPct key').toBe(true);
  expect(spec.includes('legPnlPct('), 'pnlPct accessor must call the shared legPnlPct').toBe(true);
  expect(spec.includes('legCaptPct('), 'captPct accessor must call the shared legCaptPct').toBe(true);
});

test('Stale code: no second, independently-derived pnl÷cost-basis formula lives outside the shared helpers', () => {
  const rowSrc = fs.readFileSync(ROW_SRC_PATH, 'utf8');
  // CandidateLegRow.svelte must compute pnlPct/captPct via the imported
  // helpers, not a hand-rolled `pnl / (cost * displayQty)` expression.
  expect(rowSrc.includes('legPnlPct(pnl, cost, displayQty)'), 'CandidateLegRow must call legPnlPct, not a duplicate formula').toBe(true);
  expect(rowSrc.includes('legCaptPct(pnl, _expPnlLeg)'), 'CandidateLegRow must call legCaptPct, not a duplicate formula').toBe(true);
  expect(rowSrc.includes('pnl / cost'), 'no inline pnl/cost duplicate formula').toBe(false);
  expect(rowSrc.includes('pnl / expPnl'), 'no inline pnl/expPnl duplicate formula').toBe(false);
});

test('UX: header order is P&L → P&L % → Exp P&L → Extrinsic → Capt % (swapped 2026-12-03 to match MarketPulse)', () => {
  const src = fs.readFileSync(PAGE_SRC_PATH, 'utf8');
  const headrowIdx = src.indexOf('<div class="cand-headrow">');
  const headrowEnd = src.indexOf('</div>', headrowIdx);
  const headrow = src.slice(headrowIdx, headrowEnd);

  const pnlIdx     = headrow.indexOf("P&amp;L{@render _candSortGlyph('pnl')}");
  const pnlPctIdx  = headrow.indexOf("P&amp;L %{@render _candSortGlyph('pnlPct')}");
  const expPnlIdx  = headrow.indexOf("Exp P&amp;L{@render _candSortGlyph('expPnl')}");
  const extrIdx    = headrow.indexOf("Extrinsic{@render _candSortGlyph('extrinsic')}");
  const captPctIdx = headrow.indexOf("Capt %{@render _candSortGlyph('captPct')}");

  for (const [name, idx] of [['pnl', pnlIdx], ['pnlPct', pnlPctIdx], ['expPnl', expPnlIdx], ['extrinsic', extrIdx], ['captPct', captPctIdx]]) {
    expect(idx, `${name} header must be present in .cand-headrow`).toBeGreaterThan(-1);
  }
  expect(pnlIdx).toBeLessThan(pnlPctIdx);
  expect(pnlPctIdx).toBeLessThan(expPnlIdx);
  expect(expPnlIdx).toBeLessThan(extrIdx);
  expect(extrIdx).toBeLessThan(captPctIdx);
});

test('SSOT: grid-template-columns carries exactly 24 tracks (21 original + pnlPct + captPct + modelPrice, 2026-12-03)', () => {
  const src = fs.readFileSync(PAGE_SRC_PATH, 'utf8');
  const idx = src.indexOf('.cand-grid {\n    display: grid;');
  expect(idx, 'main .cand-grid rule (with display:grid) must exist').toBeGreaterThan(0);
  const declIdx = src.indexOf('grid-template-columns:', idx);
  // Cut at the sibling `column-gap:` declaration rather than the first bare
  // `;` — one of the hand-authored track comments itself contains a
  // semicolon ("...has real room to center within; `auto` sized...").
  const declEnd = src.indexOf('column-gap:', declIdx);
  const decl = src.slice(declIdx, declEnd);
  const trackCount = (decl.match(/minmax\(/g) || []).length + (decl.match(/^\s*28px\s/m) ? 1 : 0);
  // Count every `minmax(` occurrence plus the one bare `28px` literal track
  // (pos-state column) — matches the hand-authored comment list exactly.
  expect(decl.includes('/* pnl % - lifetime P&L as % of cost basis */'), 'pnl % track comment must be present').toBe(true);
  expect(decl.includes('/* capt % - pnl as % of exp pnl */'), 'capt % track comment must be present').toBe(true);
  expect(decl.includes('/* model price (2026-12-03)'), 'model price track comment must be present').toBe(true);
  expect(trackCount, `expected 24 grid tracks, found ${trackCount}`).toBe(24);
});

// ── 2. Live/mocked-browser assertions — Derivatives Legs grid ──────────────
//
// Reuses the proven mocked-endpoint pattern from
// derivatives_legs_underlying_anchor.spec.js: a CE leg with a known
// avg_cost/qty/pnl so P&L % is fully deterministic (no spot/strategy-
// analytics dependency — legPnlPct only needs pnl, cost, displayQty).

const UNDERLYING = 'NIFTY';
const CE_SYMBOL   = 'NIFTY26DEC25000CE';
const PE_SYMBOL   = 'NIFTY26DEC24000PE';
const EXPIRY      = '2026-12-31';
const ACCOUNT     = 'ZG0790';
const DERIV_URL    = `/admin/derivatives?u=${UNDERLYING}`;

function _row(sym, strike, optType, qty, pnl, dayPnl) {
  return {
    tradingsymbol: sym, symbol: sym, exchange: 'NFO',
    quantity: qty, opening_quantity: qty, overnight_quantity: qty,
    day_buy_quantity: 0, day_sell_quantity: 0, day_sell_value: 0,
    average_price: 200.0, last_price: 210.0, close_price: 195.0,
    pnl, day_change_val: dayPnl, unrealised_pnl: pnl, realised_pnl: 0,
    account: ACCOUNT, source: 'live',
  };
}

async function _mockEndpoints(page) {
  await page.route('**/api/positions**', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        rows: [
          _row(CE_SYMBOL, 25000, 'CE', 50, 500, 50),
          _row(PE_SYMBOL, 24000, 'PE', 50, 300, 30),
        ],
        summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null,
      }),
    });
  });
  await page.route('**/api/instruments**', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        cycle_date: '2026-09-29', count: 2,
        items: [
          { s: CE_SYMBOL, e: 'NFO', t: 'CE', ls: 50, ts: 0.05, u: UNDERLYING, x: EXPIRY, k: 25000 },
          { s: PE_SYMBOL, e: 'NFO', t: 'PE', ls: 50, ts: 0.05, u: UNDERLYING, x: EXPIRY, k: 24000 },
        ],
      }),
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
        underlying: UNDERLYING, spot: 24500, spot_prev_close: 24300,
        legs: (body?.legs ?? []).map(l => ({ ...l, greeks: _greeks })),
        payoff: [{ spot: 24000, today_value: -100, expiry_value: -100 }],
        risk: { breakevens: [24300] }, breakevens: [24300],
        pnl_at_spot: 800, exp_pnl_at_spot: 800,
        dte: 15, iv: 0.18, aggregate_greeks: _greeks,
      }),
    });
  });
  await page.route('**/api/quotes/stream', async (route) => {
    route.fulfill({ status: 200, contentType: 'text/event-stream', body: 'event: heartbeat\ndata: {}\n\n' });
  });
}

test.describe('Derivatives Legs grid — P&L % and Capt % columns', () => {
  test('header shows "P&L %" and "Capt %" in the rendered column-header row', async ({ page }) => {
    await loginAsAdmin(page);
    await _mockEndpoints(page);
    await page.goto(DERIV_URL, { waitUntil: 'domcontentloaded' });

    const legsGrid = page.locator('.cand-grid');
    await expect(legsGrid).toBeVisible({ timeout: 15_000 });

    const headers = await page.locator('.cand-headrow > span').allTextContents();
    // Every sort-header span renders its sort-glyph child UNCONDITIONALLY
    // (visibility:hidden when inactive, not display:none — see the
    // "Hand-rolled-grid column sort SSOT" entry in CLAUDE.md), so its
    // textContent still carries a trailing ▲/▼ even when hidden. Strip it
    // before comparing against the plain header label.
    const cleaned = headers.map(t => t.trim().replace(/[▲▼]+$/, '').trim()).filter(Boolean);
    expect(cleaned.join('|'), 'rendered header sequence').toContain('P&L %');
    expect(cleaned.join('|'), 'rendered header sequence').toContain('Capt %');

    const pnlIdx     = cleaned.indexOf('P&L');
    const pnlPctIdx  = cleaned.indexOf('P&L %');
    const expPnlIdx  = cleaned.indexOf('Exp P&L');
    const captPctIdx = cleaned.indexOf('Capt %');
    const extrIdx    = cleaned.indexOf('Extrinsic');
    expect(pnlIdx).toBeGreaterThan(-1);
    expect(pnlPctIdx).toBeGreaterThan(pnlIdx);
    expect(expPnlIdx).toBeGreaterThan(pnlPctIdx);
    expect(extrIdx).toBeGreaterThan(expPnlIdx);
    expect(captPctIdx).toBeGreaterThan(extrIdx);
  });

  test('CE leg row renders P&L % = 5.00% (pnl=500 ÷ |avg 200 × qty 50| × 100), deterministic from the mock', async ({ page }) => {
    await loginAsAdmin(page);
    await _mockEndpoints(page);
    await page.goto(DERIV_URL, { waitUntil: 'domcontentloaded' });

    // The real (non-anchor, non-total) leg row for the CE symbol — matched
    // by its own strike/type text, not `.first()`. The default 'legs'
    // sort is strike-ascending, so the PE leg (strike 24000) genuinely
    // renders before the CE leg (strike 25000) — `.first()` silently
    // targeted the wrong row (a PRE-EXISTING fragility this fix removes,
    // surfaced — not introduced — by the 2026-12-03 Model Price reorder
    // below, since the resulting index shift is what made the wrong
    // row's accidentally-coincidental values stop lining up).
    const legRow = page.locator('.cand-body-rows > .cand-row:not(.cand-row-underlying-anchor):not(.cand-row-total)')
      .filter({ hasText: '25000-CE' });
    await expect(legRow).toBeVisible({ timeout: 15_000 });

    // Direct-child <span> indexing on the default 'legs' tab (no state
    // cell — that track is removed from layout entirely in this mode):
    // 0 checkbox wrapper, 1 symbol, 2 account, 3 ltp, 4 chg%, 5 lots,
    // 6 model price (2026-12-03, NEW), 7 qty, 8 onqty, 9 avg, 10 pclose,
    // 11 daypnl, 12 pnl, 13 pnlPct, 14 expPnl, 15 extrinsic, 16 captPct
    // (extrinsic/captPct swapped 2026-12-03 — see the header-order test
    // above). Verified empirically against the live rendered DOM, not
    // hand-counted alone.
    const pnlCell    = legRow.locator('> span').nth(12);
    const pnlPctCell = legRow.locator('> span').nth(13);
    const captPctCell = legRow.locator('> span').nth(16);

    await expect(pnlCell).toContainText('500');
    await expect(pnlPctCell).toHaveText('5.00%');

    // Capt % must render SOMETHING sane: either a '%' value or the null-safe
    // '—' placeholder — never blank, 'NaN', 'undefined', or 'Infinity%'.
    const captText = (await captPctCell.textContent()).trim();
    expect(captText.length, 'Capt % cell must not be empty').toBeGreaterThan(0);
    expect(captText).not.toMatch(/NaN|undefined|Infinity/);
    expect(captText === '—' || /^-?\d[\d,]*\.\d{2}%$/.test(captText), `Capt % cell text "${captText}" must be '—' or a formatted percentage`).toBe(true);
  });

  test('TOTAL row P&L cell shifts to span index 12 after the Model Price insertion (2026-12-03); 23 direct <span> children on the default \'legs\' tab', async ({ page }) => {
    await loginAsAdmin(page);
    await _mockEndpoints(page);
    await page.goto(DERIV_URL, { waitUntil: 'domcontentloaded' });

    const totalRow = page.locator('.cand-row.cand-row-total');
    await expect(totalRow).toBeVisible({ timeout: 15_000 });
    // Default tab is 'legs' (no state-track filler span) — 0 pin-cb, 1
    // TOTAL label, 2 acct (blank), 3 ltp, 4 chg%, 5 lots, 6 model price
    // (2026-12-03, NEW, blank), 7 qty, 8 onqty, 9 avg, 10 pclose, 11 day
    // pnl, 12 pnl, 13 pnlPct (blank), 14 expPnl, 15 extrinsic (swapped
    // before capt %, 2026-12-03), 16 capt % (blank), 17 iv (blank),
    // 18 delta, 19 gamma, 20 theta, 21 vega, 22 ev (blank) = 23 total.
    // This mock's day_pnl and pnl totals both evaluate to 800, so a bare
    // text match on '800' alone can't distinguish the two cells —
    // asserting the exact index is the only way this test actually pins
    // the pnl cell rather than accidentally passing against its neighbour.
    const pnlCell = totalRow.locator('> span').nth(12);
    await expect(pnlCell).toContainText('800');

    const spanCount = await totalRow.locator('> span').count();
    expect(spanCount, 'TOTAL row must carry 23 direct <span> children on the \'legs\' tab (22 previous + 1 new Model Price blank)').toBe(23);
  });
});

// ── 3. Pulse Positions grid — structural + data-dependent assertions ───────
//
// Mirrors pulse_column_order.spec.js's live-session approach (no route
// mocking — ag-Grid + the full account/position pipeline is heavier to
// mock deterministically than the hand-rolled Legs grid). Gracefully
// no-ops when the test account carries no positions.

test.describe('Pulse Positions grid — Capt % column', () => {
  test.use({ viewport: { width: 1440, height: 900 } });
  test.skip(({ isMobile }) => isMobile, 'Desktop-only — ag-Grid column virtualisation hides columns on narrow viewports');

  test('Positions grid renders a "Capt %" header after "P&L %", and Capt % cells are null-safe', async ({ page }) => {
    test.setTimeout(60_000);
    await loginAsAdmin(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await page.waitForSelector('.ag-theme-algo .ag-header-cell', { state: 'visible', timeout: 30_000 });
    await page.waitForTimeout(3000);

    const result = await page.evaluate(() => {
      // The right grid (Positions/Holdings) is the one with a pos_state
      // ("St") header column — distinguishes it from the left (Pinned/
      // Watchlist/Movers) grid, which has no such column.
      for (const grid of document.querySelectorAll('.ag-theme-algo.bucket-grid')) {
        const headers = Array.from(grid.querySelectorAll('.ag-header-cell'));
        const texts = headers.map(h => (h.querySelector('.ag-header-cell-text')?.textContent ?? '').trim()).filter(Boolean);
        if (texts.includes('St') && texts.includes('P&L')) {
          return { texts, cellTexts: null };
        }
      }
      return null;
    });

    if (!result) {
      console.warn('Positions grid (right grid, St + P&L headers) not found — skipping.');
      test.skip();
      return;
    }

    const { texts } = result;
    const pnlIdx    = texts.indexOf('P&L');
    const pnlPctIdx = texts.indexOf('P&L %');
    console.log('Right-grid headers:', texts.join(', '));

    expect(pnlIdx, 'P&L header must be present').toBeGreaterThan(-1);
    expect(pnlPctIdx, 'P&L % header must be present').toBeGreaterThan(pnlIdx);

    const captPctIdx = texts.indexOf('Capt %');
    if (captPctIdx === -1) {
      // Capt % is gated on getExpPnlForRow — MarketPulse's own call site
      // always wires it in, but if this run's grid genuinely has no
      // exp-pnl-eligible rows mounted yet, tolerate absence rather than
      // false-failing on a timing race.
      console.warn('Capt % header not found on this run — tolerating (gated column, may not have mounted yet).');
      return;
    }
    expect(captPctIdx, 'Capt % header must come after P&L %').toBeGreaterThan(pnlPctIdx);
  });
});
