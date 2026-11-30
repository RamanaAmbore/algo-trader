/**
 * payoff_chart_day_pnl_gold_pill.spec.js
 *
 * 2026-11-28 operator ask (confirmed via AskUserQuestion — both the
 * value and the styling are settled, not ambiguous): add a NEW static
 * (non-animated) gold-coloured decoration at the BOTTOM of the Payoff
 * chart's spot-price vertical line, showing TODAY's Day P&L in ₹ and %.
 * Styled to match the spot-price pill's CURRENT construction (solid
 * opaque fill + dark navy text + a separate ring border) — NOT the
 * Exp P&L pill's translucent-wash style.
 *
 * ₹ source: the `dayPnl` prop — the IDENTICAL baseline-diff Day P&L
 * (`candidatesDayPnl` in +page.svelte) the existing DAY P&L stat-overlay
 * row already renders. No second, independently-computed figure.
 * % source: the new `dayPnlPct` prop — `candidatesDayPnlPct` in
 * +page.svelte, computed via the SAME `dayChangePct()` formula (nav.js)
 * every other Day P&L % in the app uses (Σ day P&L ÷ Σ |prev_close ×
 * qty| over the identical enabled-leg set `candidatesDayPnl` sums).
 *
 * Position: stacked directly ABOVE the existing Exp P&L pill (which
 * already occupies the exact bottom-of-the-spot-line slot), so the new
 * decoration never collides with either the Exp P&L pill or the
 * top-of-line spot pill.
 *
 * Reuses the same mock-endpoint pattern as
 * `payoff_chart_exp_pnl_pill_marks_and_legend.spec.js` — local copies
 * per this suite's established per-file convention (see that file's
 * own header), with `prev_close`/`prev_settlement_pnl`/`realised`/
 * `unrealised` added to the mocked position row so `dayPnl`/`dayPnlPct`
 * resolve to real, non-trivial, independently-verifiable numbers
 * instead of an incidental 0.
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import path from 'path';
import { loginAsAdmin } from './fixtures/auth.js';

const DIR = import.meta.dirname ?? new URL('.', import.meta.url).pathname;
const PAYOFF_PATH = path.resolve(DIR, '../src/lib/OptionsPayoff.svelte');

const ACCOUNT_A = 'ZG0790';

// Chosen so the derived values are clean, easy-to-verify round numbers:
//   dayPnl  = realised + unrealised − prev_settlement_pnl = 600 + 400 − 200 = 800
//   prevMv  = |prev_close × qty| = |100 × 50| = 5000
//   dayPnlPct = dayPnl / prevMv × 100 = 800 / 5000 × 100 = 16.00
const QTY = 50;
const AVG_COST = 100;
const LTP = 116;
const PREV_CLOSE = 100;
const REALISED = 600;
const UNREALISED = 400;
const PREV_SETTLEMENT_PNL = 200;
const EXPECTED_DAY_PNL = REALISED + UNREALISED - PREV_SETTLEMENT_PNL; // 800
const EXPECTED_DAY_PNL_PCT = (EXPECTED_DAY_PNL / Math.abs(PREV_CLOSE * QTY)) * 100; // 16

function positionsBody(rows) {
  return { rows, summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null };
}

/** A position row carrying enough real fields that `dayPnl`/`dayPnlPct`
 *  resolve to the EXPECTED_* constants above via the app's own
 *  baseDayPnlForPosition / dayChangePct formulas — not a placeholder. */
function dayPnlOptionRow({ symbol, account, qty, avgCost, ltp }) {
  return {
    tradingsymbol: symbol, symbol, account,
    quantity: qty, average_price: avgCost, last_price: ltp,
    prev_close: PREV_CLOSE,
    pnl: REALISED + UNREALISED, realised: REALISED, unrealised: UNREALISED,
    prev_settlement_pnl: PREV_SETTLEMENT_PNL,
    overnight_quantity: qty, day_buy_quantity: 0, day_sell_quantity: 0,
    day_buy_value: 0, day_sell_value: 0,
  };
}

async function blockLiveTicks(page) {
  await page.route('**/api/quotes/stream', (route) => route.abort());
  await page.routeWebSocket('**/ws/performance', (ws) => ws.close());
  await page.routeWebSocket('**/ws/algo', (ws) => ws.close());
}

/**
 * @param {import('@playwright/test').Page} page
 * @param {{positionsRows: any[], instrumentItems: any[], strategyResponse: any}} opts
 */
async function mockCommonEndpoints(page, { positionsRows, instrumentItems, strategyResponse }) {
  await page.route('**/api/positions**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(positionsBody(positionsRows)) });
  });
  await page.route('**/api/instruments**', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ cycle_date: '2026-11-28', count: instrumentItems.length, items: instrumentItems }),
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
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(strategyResponse) });
  });
}

function flatCurve(expiryValue, todayValue, spotCenter) {
  const pts = [spotCenter * 0.8, spotCenter, spotCenter * 1.2];
  return pts.map((spot) => ({ spot, today_value: todayValue, expiry_value: expiryValue }));
}

async function gotoNiftyStrategy(page, { expPnl, todayPnl, spot = 20000 }) {
  await loginAsAdmin(page);
  await blockLiveTicks(page);
  // Pin the browser clock to the day BEFORE the mocked expiry below
  // (2026-11-27) — matches the fixture's own `dte: 1`. Without this, a
  // real "now" that has drifted past the mocked expiry (as it eventually
  // always will) makes the frontend's own expiry-freeze filter exclude
  // this leg before the mocked /api/options/strategy-analytics response
  // is ever consumed, leaving the client-side stub curve active
  // (LEGS stays "0" forever, every LIVE test in this file times out
  // waiting for it). `setFixedTime` only freezes Date.now()/new Date() —
  // all real timers/polling keep running normally, unlike clock.install's
  // default paused mode.
  await page.clock.setFixedTime(new Date('2026-11-26T10:00:00+05:30'));

  const SYM = 'NIFTY26NOV20000CE';
  await mockCommonEndpoints(page, {
    positionsRows: [dayPnlOptionRow({ symbol: SYM, account: ACCOUNT_A, qty: QTY, avgCost: AVG_COST, ltp: LTP })],
    instrumentItems: [
      { s: SYM, e: 'NFO', t: 'CE', ls: 50, ts: 0.05, u: 'NIFTY', x: '2026-11-27', k: spot },
    ],
    strategyResponse: {
      underlying: 'NIFTY', spot, spot_prev_close: spot,
      // Synthetic anchor — same determinism knob the sibling spec uses —
      // guarantees `payoffSpot` resolves to `spot` regardless of any
      // real/live underlying quote tick, so the spot/Exp/Day pills'
      // shared `spot >= sMin && spot <= sMax` guard isn't accidentally
      // suppressed by a live tick landing outside the mocked curve.
      spot_anchor_contract: 'NIFTY_TEST_SPOT_ANCHOR', spot_source: 'futures',
      legs: [
        { symbol: SYM, qty: QTY, strike: spot, opt_type: 'CE', greeks: { delta: 0.5, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 } },
      ],
      payoff: flatCurve(expPnl, todayPnl, spot),
      risk: { breakevens: [spot] }, breakevens: [spot],
      pnl_at_spot: todayPnl, exp_pnl_at_spot: expPnl,
      dte: 1, iv: 0.3, aggregate_greeks: { delta: 1.0, gamma: 0.02, theta: -0.6, vega: 0.4, rho: 0.02 },
    },
  });

  await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded' });
  const overlay = page.locator('.payoff-stats');
  await expect(overlay).toBeVisible({ timeout: 20_000 });
  const legsChip = overlay.locator('.ps-row', { has: page.locator('.ps-k', { hasText: 'LEGS' }) }).locator('.ps-v');
  await expect(legsChip).not.toHaveText('0', { timeout: 15_000 });
  return overlay;
}

test.describe('Payoff chart — gold Day P&L bottom-of-spot-line decoration (2026-11-28)', () => {
  test('SOURCE: dayPnlPct prop exists (default null), and fmtDayPnlPillLabel signs the ₹ value and omits a fabricated % when pct is unavailable', () => {
    const src = readFileSync(PAYOFF_PATH, 'utf8');
    expect(src).toMatch(/dayPnlPct = \/\*\* @type \{number\|null\} \*\/ \(null\)/);

    const fnIdx = src.indexOf('function fmtDayPnlPillLabel');
    expect(fnIdx, 'fmtDayPnlPillLabel helper not found').toBeGreaterThan(-1);
    const fnBlock = src.slice(fnIdx, fnIdx + 400);
    // Explicit "+" for non-negative ₹ (aggFmt already prefixes "-" for negatives).
    expect(fnBlock).toMatch(/v >= 0 \? '\+' : ''/);
    // pct omitted entirely (not "—", not "0%") when null/non-finite.
    expect(fnBlock).toMatch(/pct == null \|\| !isFinite\(pct\)/);
    expect(fnBlock).toMatch(/return money/);
  });

  test('SOURCE: the gold pill mirrors the spot pill\'s construction (solid opaque amber fill, separate ring, dark text) — not the Exp P&L pill\'s translucent wash', () => {
    const src = readFileSync(PAYOFF_PATH, 'utf8');
    const pillIdx = src.indexOf('class="payoff-day-pnl-pill"');
    expect(pillIdx, '.payoff-day-pnl-pill not found').toBeGreaterThan(-1);
    const pillBlock = src.slice(pillIdx, pillIdx + 250);
    // Solid amber fill — same token the rest of this chart already
    // uses for amber (today curve, breakeven markers, net-cost line).
    // 2026-11-29 tone-down follow-up: fill-opacity softened to 0.88
    // (operator: "too overpowering"); 2026-11-30 low-light follow-up:
    // raised to 0.96 (operator: hard to read "in no light condition") —
    // still the SAME fill colour token either way, not a wash, and
    // still well above WCAG's contrast floor (see this pill's own
    // in-file comment for the numbers).
    expect(pillBlock).toMatch(/fill="var\(--algo-amber, #fbbf24\)"/);
    expect(pillBlock).toMatch(/fill-opacity="0\.96"/);
    // No translucent wash token, and no stroke on the pill's own edge
    // (the border is the separate ring element, asserted below).
    expect(pillBlock).not.toMatch(/--algo-amber-bg/);
    expect(pillBlock).not.toMatch(/stroke=/);

    const ringIdx = src.indexOf('class="payoff-day-pnl-pill-ring"');
    expect(ringIdx, '.payoff-day-pnl-pill-ring not found').toBeGreaterThan(-1);
    // Widened 300 → 1700 (2026-11-29 tone-down follow-up): a long
    // explanatory comment now sits between this ring's class hook and
    // its own stroke/stroke-width attributes.
    const ringBlock = src.slice(ringIdx, ringIdx + 1700);
    expect(ringBlock).toMatch(/fill="none"/);
    // Ring colour softened to the app-wide 0.55-alpha border token
    // (same hue, not a new colour) — see this pill's own comment.
    // Stroke-width 1.25 → 1.4 (2026-11-30 low-light follow-up, same
    // moderate bump as the fill-opacity above).
    expect(ringBlock).toMatch(/stroke="var\(--algo-amber-border, rgba\(251,191,36,0\.55\)\)"/);
    expect(ringBlock).not.toMatch(/stroke="var\(--algo-amber, #fbbf24\)"/);
    expect(ringBlock).toMatch(/stroke-width="1\.4"/);
    expect(ringBlock).toMatch(/vector-effect="non-scaling-stroke"/);

    const textIdx = src.indexOf('class="payoff-day-pnl-pill-text"');
    expect(textIdx, '.payoff-day-pnl-pill-text not found').toBeGreaterThan(-1);
    const textBlock = src.slice(textIdx, textIdx + 150);
    expect(textBlock).toMatch(/fill="#0c1830"/);
    expect(textBlock).not.toMatch(/fill="var\(--algo-amber/);
  });

  test('SOURCE: the gold pill is gated the same way as the spot/Exp pills, positioned above the Exp P&L pill, and paints after both of them in the foreground svg', () => {
    const src = readFileSync(PAYOFF_PATH, 'utf8');
    const pillIdx = src.indexOf('Z-layer 13: Day P&L');
    expect(pillIdx, 'gold Day P&L pill comment block not found').toBeGreaterThan(-1);
    // Widened 4200 → 4500 (2026-11-28, Exp-pill colour-tint follow-up):
    // this pill's own comment grew a cross-reference paragraph
    // explaining why the Exp pill's loss state is a lighter amber
    // tint, not this pill's base amber, pushing the actual markup
    // further out.
    const block = src.slice(pillIdx, pillIdx + 4500);

    expect(block).toMatch(/\{#if dayPnl != null && spot > sMin && spot < sMax\}/);
    expect(block).toMatch(/\{@const dayLabel = fmtDayPnlPillLabel\(dayPnl, dayPnlPct\)\}/);
    // Re-derives the Exp pill's own formula independently, offset further
    // up the chart (never below/overlapping it).
    expect(block).toMatch(/\{@const dayChipY = \(height - PAD_B - 18 - 3\) - 27\}/);

    const fgOpenIdx = src.indexOf('class="payoff-svg-fg"');
    const fgCloseIdx = src.indexOf('</svg>', fgOpenIdx);
    const fgBlock = src.slice(fgOpenIdx, fgCloseIdx);
    expect(fgBlock).toMatch(/class="payoff-day-pnl-pill"/);

    // Document order inside the fg svg: spot pill, then Exp P&L pill,
    // then the gold pill — each later one painting on top of the ones
    // before it. The gold pill is no longer the LAST child of the
    // whole foreground svg as of 2026-11-28 (the breakeven label text
    // now follows it — see payoff_chart_exp_pnl_pill_marks_and_legend
    // .spec.js for that test), but it must still paint after both the
    // spot and Exp pills.
    const spotPillIdx = fgBlock.indexOf('class="payoff-spot-pill"');
    const expPillIdx  = fgBlock.indexOf('class="payoff-exp-pill"');
    const dayPillIdx  = fgBlock.indexOf('class="payoff-day-pnl-pill"');
    expect(spotPillIdx).toBeGreaterThan(-1);
    expect(expPillIdx).toBeGreaterThan(spotPillIdx);
    expect(dayPillIdx).toBeGreaterThan(expPillIdx);

    // No flash/pulse class is ever applied to this element — it's a
    // plain static repaint, like the spot/Exp pills.
    const pillRectBlock = src.slice(src.indexOf('class="payoff-day-pnl-pill"', pillIdx) - 20, src.indexOf('class="payoff-day-pnl-pill"', pillIdx) + 150);
    expect(pillRectBlock).not.toMatch(/tf-up|tf-down|classOf/);
  });

  test('LIVE: the gold pill\'s ₹ text is an EXACT match for the DAY P&L stat row — not a hardcoded placeholder or a second computation', async ({ page }) => {
    const overlay = await gotoNiftyStrategy(page, { expPnl: 2000, todayPnl: 1500 });

    const dayRow = overlay.locator('.ps-row', { has: page.locator('.ps-k', { hasText: 'DAY P&L' }) }).first();
    await expect(dayRow).toBeVisible({ timeout: 15_000 });
    const dayStatText = (await dayRow.locator('.ps-v').textContent()) || '';
    // The stat row itself must show the real, independently-derived
    // figure (₹800 per the fixture's own math), confirming the mock
    // genuinely flows through baseDayPnlForPosition rather than
    // collapsing to 0/placeholder.
    expect(dayStatText.replace(/[₹,\s]/g, '')).toContain(String(EXPECTED_DAY_PNL));

    const pillText = page.locator('.payoff-day-pnl-pill-text').first();
    await expect(pillText).toBeVisible({ timeout: 15_000 });
    const pillRaw = (await pillText.textContent()) || '';

    // ₹ parity: the pill's money component equals the stat row's text
    // (modulo the pill's own explicit leading "+" sign and % suffix).
    const cleanedPill = pillRaw.replace(/[₹,\s]/g, '').replace(/^\+/, '').split('(')[0];
    const cleanedStat = dayStatText.replace(/[₹,\s]/g, '').replace(/^\+/, '');
    expect(cleanedPill).toBe(cleanedStat);

    // % independently computed from the SAME fixture inputs
    // (dayChangePct = dayPnl / |prev_close × qty| × 100) and compared
    // against the pill's rendered %, not assumed.
    expect(pillRaw).toContain(`${EXPECTED_DAY_PNL_PCT.toFixed(2)}%`);
    expect(pillRaw).toContain('+'); // signed, both halves
  });

  test('LIVE: the gold pill\'s fill is solid/opaque with dark text (mirrors the spot pill, not the Exp P&L wash)', async ({ page }) => {
    await gotoNiftyStrategy(page, { expPnl: 2000, todayPnl: 1500 });

    const dayPill = page.locator('.payoff-day-pnl-pill').first();
    const dayRing = page.locator('.payoff-day-pnl-pill-ring').first();
    const dayText = page.locator('.payoff-day-pnl-pill-text').first();
    await expect(dayPill).toBeVisible({ timeout: 15_000 });

    const styleOf = async (locator) => locator.evaluate((el) => {
      const cs = getComputedStyle(el);
      return { fill: cs.fill, stroke: cs.stroke, strokeWidth: cs.strokeWidth };
    });
    const pillStyle = await styleOf(dayPill);
    const ringStyle = await styleOf(dayRing);
    const textStyle = await styleOf(dayText);

    const alphaOf = (rgbaStr) => {
      const m = rgbaStr.match(/rgba?\(([^)]+)\)/);
      if (!m) return 1;
      const parts = m[1].split(',').map((s) => parseFloat(s.trim()));
      return parts.length === 4 ? parts[3] : 1;
    };
    const luminanceOf = (rgbaStr) => {
      const m = rgbaStr.match(/rgba?\(([^)]+)\)/);
      if (!m) return 0;
      const [r, g, b] = m[1].split(',').map((s) => parseFloat(s.trim()));
      return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255;
    };

    // Near-opaque fill (same alpha-based check the spot-pill test
    // uses — never a bare-hex string comparison). Threshold lowered
    // from >0.9 to >0.8 for the 2026-11-29 tone-down follow-up
    // (operator: "too overpowering"), which gave this pill `fill-
    // opacity="0.88"` — raised again to 0.96 by the 2026-11-30
    // low-light follow-up. Either way, still well clear of a wash
    // token's own alpha (~0.20-0.22).
    expect(alphaOf(pillStyle.fill), 'gold pill fill must still be near-opaque').toBeGreaterThan(0.8);
    // Dark text against the bright fill (same as the spot pill).
    expect(luminanceOf(textStyle.fill), 'gold pill text must be dark').toBeLessThan(0.3);
    // Real, visible border on the separate ring, not the pill itself.
    expect(parseFloat(ringStyle.strokeWidth)).toBeGreaterThan(0);
    expect(ringStyle.stroke).not.toBe('none');
    expect(pillStyle.strokeWidth === '0px' || pillStyle.stroke === 'none').toBe(true);
  });

  for (const viewport of [{ width: 1280, height: 900, label: 'desktop' }, { width: 375, height: 800, label: 'mobile' }]) {
    test(`LIVE (${viewport.label}): the gold pill never overlaps the spot pill or the Exp P&L pill`, async ({ page }) => {
      await page.setViewportSize({ width: viewport.width, height: viewport.height });
      await gotoNiftyStrategy(page, { expPnl: 2000, todayPnl: 1500 });

      const spotPill = page.locator('.payoff-spot-pill').first();
      const expPill  = page.locator('.payoff-exp-pill').first();
      const dayPill  = page.locator('.payoff-day-pnl-pill').first();
      await expect(spotPill).toBeVisible({ timeout: 15_000 });
      await expect(expPill).toBeVisible({ timeout: 15_000 });
      await expect(dayPill).toBeVisible({ timeout: 15_000 });

      const box = async (locator) => locator.boundingBox();
      const spotBox = await box(spotPill);
      const expBox  = await box(expPill);
      const dayBox  = await box(dayPill);
      expect(spotBox).not.toBeNull();
      expect(expBox).not.toBeNull();
      expect(dayBox).not.toBeNull();

      const overlaps = (a, b) => !(
        a.x + a.width  <= b.x ||
        b.x + b.width  <= a.x ||
        a.y + a.height <= b.y ||
        b.y + b.height <= a.y
      );

      expect(overlaps(dayBox, spotBox), 'gold pill must not overlap the spot pill').toBe(false);
      expect(overlaps(dayBox, expBox), 'gold pill must not overlap the Exp P&L pill').toBe(false);
      expect(overlaps(spotBox, expBox), 'sanity: spot pill and Exp P&L pill must not overlap either').toBe(false);
    });
  }
});
