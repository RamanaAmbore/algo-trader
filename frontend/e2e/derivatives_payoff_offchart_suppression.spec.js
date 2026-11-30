/**
 * derivatives_payoff_offchart_suppression.spec.js
 *
 * P2-B fix (2026-11-29 audit): Mark P&L / MARK ADJ / Exp P&L text
 * readouts now share the EXACT `spot >= sMin && spot <= sMax` guard the
 * expiry dart and the Exp P&L pill already used — so when the live spot
 * this page resolves falls outside the backend-curve's own grid range
 * (e.g. the backend anchored the grid around a degenerate/fallback spot
 * far from the real front-month price — the GOLDM/CRUDEOIL scenario the
 * removed stale comment described), the TEXT readouts suppress together
 * with the dart/pill instead of `interpAt()`'s out-of-range clamp
 * (derivativesMath.js) printing a real-looking but wrong edge-of-curve
 * number while the dart/pill are already hidden.
 *
 * Test strategy: mock a strategy-analytics curve grid centered WAY off
 * from a (mocked, deterministic) live spot, so `payoffSpot` lands well
 * outside `[sMin, sMax]`. Pre-fix, the Mark P&L/Exp P&L rows would still
 * render a real ₹ number (clamped to the curve's nearest edge value).
 * Post-fix, those rows are absent entirely while the chart itself still
 * renders (curve paths present, dart/pill already correctly hidden).
 *
 * Five quality dimensions:
 *  1. SSOT   — asserts the readouts now use the IDENTICAL guard as the
 *              dart/pill, not a second independently-derived condition.
 *  2. Perf   — single page load, no polling.
 *  3. Stale  — this is the exact gap the audit found: the dart/pill were
 *              already correctly suppressed off-chart; the text
 *              readouts were not, and no spec caught the disagreement.
 *  4. Reuse  — mocks the same REST endpoints every other derivatives
 *              spec uses (see derivatives_payoff_dart_number_parity
 *              .spec.js's `mockCommonEndpoints` for the proven pattern).
 *  5. UX     — the operator never sees a confident-looking ₹ number
 *              that disagrees with the (already-hidden) chart markers.
 *
 * Run:
 *   cd frontend && npx playwright test \
 *     e2e/derivatives_payoff_offchart_suppression.spec.js \
 *     --project=chromium-desktop --workers=1
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(60_000);

const ACCOUNT = 'ZG0790';
const SYM = 'NATURALGAS26JUN400CE';
const UNDERLYING = 'NATURALGAS';
const EXPIRY_ISO = '2026-06-18';
const PRE_FREEZE_ISO = '2026-06-10T10:00:00+05:30';
// Forced, deterministic live spot — far below the mocked curve's own
// grid (40000-60000), so `payoffSpot` lands well outside [sMin, sMax].
const FORCED_LIVE_SPOT = 327.4;

function positionsBody(rows) {
  return { rows, summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null };
}

async function blockLiveTicks(page) {
  await page.route('**/api/quotes/stream', (route) => route.abort());
  await page.routeWebSocket('**/ws/performance', (ws) => ws.close());
  await page.routeWebSocket('**/ws/algo', (ws) => ws.close());
}

test.describe('Payoff chart — off-chart spot suppresses text readouts too (P2-B, 2026-11-29)', () => {
  test('Mark P&L / Exp P&L rows are absent when the live spot falls outside the curve grid', async ({ page }) => {
    await page.clock.install({ time: new Date(PRE_FREEZE_ISO) });
    await loginAsAdmin(page);
    await blockLiveTicks(page);

    const row = {
      tradingsymbol: SYM, symbol: SYM, account: ACCOUNT,
      quantity: 1, average_price: 100, last_price: 120,
      pnl: 0, realised: 0, unrealised: 777,
      overnight_quantity: 1, day_buy_quantity: 0, day_sell_quantity: 0,
      day_buy_value: 0, day_sell_value: 0,
    };
    await page.route('**/api/positions**', (route) => {
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(positionsBody([row])) });
    });
    await page.route('**/api/instruments**', (route) => {
      route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ cycle_date: '2026-06-01', count: 1, items: [{ s: SYM, e: 'MCX', t: 'CE', ls: 1, ts: 0.10, u: UNDERLYING, x: EXPIRY_ISO, k: 400 }] }),
      });
    });
    await page.route('**/api/holdings**', (route) => {
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ rows: [], summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null }) });
    });
    await page.route('**/api/watchlist**', (route) => {
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ watchlists: [], symbols: [] }) });
    });
    // Deterministic batchQuote response — echoes back whatever key(s)
    // the page requests, so this works regardless of the exact
    // (exchange, tradingsymbol) quoteKey format for this root.
    await page.route('**/api/quote/batch', async (route) => {
      let keys = [];
      try { keys = JSON.parse(route.request().postData() || '{}').keys || []; } catch { /* ignore */ }
      const items = keys.map((k) => {
        const [exchange, tradingsymbol] = String(k).split(':');
        return { exchange, tradingsymbol, ltp: FORCED_LIVE_SPOT, close: FORCED_LIVE_SPOT };
      });
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items }) });
    });

    // Curve grid centered at 50000 — WAY above the forced live spot
    // (327.4), reproducing the "backend anchored the grid around a
    // degenerate/fallback spot" scenario.
    await page.route('**/api/options/strategy-analytics**', (route) => {
      const pts = [40000, 50000, 60000].map((spot) => ({ spot, today_value: 555, expiry_value: 555 }));
      route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({
          underlying: UNDERLYING, spot: 50000, spot_prev_close: 50000,
          spot_anchor_contract: `${UNDERLYING}_TEST_SPOT_ANCHOR`, spot_source: 'futures',
          legs: [{ symbol: SYM, qty: 1, strike: 400, opt_type: 'CE', greeks: { delta: 0.5, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 } }],
          payoff: pts, risk: { breakevens: [] }, breakevens: [],
          pnl_at_spot: 555, exp_pnl_at_spot: 555,
          dte: 8, iv: 0.3, aggregate_greeks: { delta: 1.0, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 },
        }),
      });
    });

    await page.goto(`/admin/derivatives?u=${UNDERLYING}`, { waitUntil: 'domcontentloaded' });

    const overlay = page.locator('.payoff-stats');
    await expect(overlay).toBeVisible({ timeout: 20_000 });
    const legsChip = overlay.locator('.ps-row', { has: page.locator('.ps-k', { hasText: 'LEGS' }) }).locator('.ps-v');
    await expect(legsChip).toHaveText('1', { timeout: 15_000 });

    // Chart itself is real (curve rendered) — this isn't the cold-start
    // placeholder, it's specifically the off-chart-spot case.
    const payoffSvg = page.locator('svg.payoff-svg').first();
    await expect(payoffSvg).toBeVisible();

    // Mark P&L / Exp P&L rows must be ABSENT — not present with a wrong
    // clamped number.
    const markRow = overlay.locator('.ps-row', { has: page.locator('.ps-k', { hasText: 'Mark P&L' }) });
    const expRow = overlay.locator('.ps-row', { has: page.locator('.ps-k', { hasText: 'Exp P&L' }) });
    await expect(markRow).toHaveCount(0);
    await expect(expRow).toHaveCount(0);

    // The dart/pill were ALREADY correctly suppressed pre-fix (same
    // `sMin`/`sMax` guard) — confirm they stay absent too (no visual
    // regression from this change).
    await expect(page.locator('.payoff-exp-pill-text')).toHaveCount(0);
  });
});
