/**
 * derivatives_payoff_stale_badge.spec.js
 *
 * P2-A fix (2026-11-29 audit): the Payoff chart showed no visible marker
 * at all when it was displaying degraded/frozen data — `strategyErr`
 * only renders when `!strategy` (i.e. never on top of a successfully
 * loaded-then-frozen/fallback value), and the backend's own
 * `spot_source`/leg `ltp_source` degradation signals were never
 * surfaced anywhere on the page. Fix: a small amber `_payoffStaleReason`
 * badge in the Payoff CardHeader, reusing the app's existing
 * STALE@HH:MM pill convention (pulseColumns.js / RefreshButton.svelte's
 * TICKS STALE badge).
 *
 * Five quality dimensions:
 *  1. SSOT   — one derived (`_payoffStaleReason`) feeds the one badge;
 *              asserted via its real rendered text, not a source grep.
 *  2. Perf   — single page load per case, no polling.
 *  3. Stale  — this is the exact gap the audit found: no existing spec
 *              checks for a degraded-data marker on this chart at all.
 *  4. Reuse  — visual convention matches `.rf-tick-stale-badge`
 *              (RefreshButton.svelte) exactly (amber pill, same palette).
 *  5. UX     — the badge carries a `title` tooltip explaining WHY the
 *              data is degraded, not just that it is.
 *
 * Run:
 *   cd frontend && npx playwright test \
 *     e2e/derivatives_payoff_stale_badge.spec.js \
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

function positionsBody(rows) {
  return { rows, summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null };
}

async function blockLiveTicks(page) {
  await page.route('**/api/quotes/stream', (route) => route.abort());
  await page.routeWebSocket('**/ws/performance', (ws) => ws.close());
  await page.routeWebSocket('**/ws/algo', (ws) => ws.close());
}

async function mockBaseEndpoints(page, { quantity = 1 } = {}) {
  const row = {
    tradingsymbol: SYM, symbol: SYM, account: ACCOUNT,
    quantity, average_price: 100, last_price: 120,
    pnl: 0, realised: 0, unrealised: 777,
    overnight_quantity: quantity, day_buy_quantity: 0, day_sell_quantity: 0,
    day_buy_value: 0, day_sell_value: 0,
  };
  await page.route('**/api/positions**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(positionsBody(quantity ? [row] : [])) });
  });
  await page.route('**/api/instruments**', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        cycle_date: '2026-06-01', count: 1,
        items: [{ s: SYM, e: 'MCX', t: 'CE', ls: 1, ts: 0.10, u: UNDERLYING, x: EXPIRY_ISO, k: 400 }],
      }),
    });
  });
  await page.route('**/api/holdings**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ rows: [], summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null }) });
  });
  await page.route('**/api/watchlist**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ watchlists: [], symbols: [] }) });
  });
}

test.describe('Payoff chart — degraded/frozen data marker (P2-A, 2026-11-29)', () => {
  test('shows "FALLBACK SPOT" when the backend reports a degenerate anchor', async ({ page }) => {
    await page.clock.install({ time: new Date(PRE_FREEZE_ISO) });
    await loginAsAdmin(page);
    await blockLiveTicks(page);
    await mockBaseEndpoints(page);

    await page.route('**/api/options/strategy-analytics**', (route) => {
      const pts = [320, 400, 480].map((spot) => ({ spot, today_value: 555, expiry_value: 555 }));
      route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({
          underlying: UNDERLYING, spot: 400, spot_prev_close: 400,
          spot_anchor_contract: null, spot_source: 'fallback',
          legs: [{ symbol: SYM, qty: 1, strike: 400, opt_type: 'CE', greeks: { delta: 0.5, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 } }],
          payoff: pts, risk: { breakevens: [400] }, breakevens: [400],
          pnl_at_spot: 555, exp_pnl_at_spot: 555,
          dte: 8, iv: 0.3, aggregate_greeks: { delta: 1.0, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 },
        }),
      });
    });

    await page.goto(`/admin/derivatives?u=${UNDERLYING}`, { waitUntil: 'domcontentloaded' });

    const badge = page.locator('.payoff-stale-badge');
    await expect(badge).toBeVisible({ timeout: 20_000 });
    await expect(badge).toHaveText('FALLBACK SPOT');
  });

  test('shows no badge when the backend reports a real futures anchor (healthy case)', async ({ page }) => {
    await page.clock.install({ time: new Date(PRE_FREEZE_ISO) });
    await loginAsAdmin(page);
    await blockLiveTicks(page);
    await mockBaseEndpoints(page);

    await page.route('**/api/options/strategy-analytics**', (route) => {
      const pts = [320, 400, 480].map((spot) => ({ spot, today_value: 555, expiry_value: 555 }));
      route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({
          underlying: UNDERLYING, spot: 400, spot_prev_close: 400,
          spot_anchor_contract: `${UNDERLYING}_TEST_SPOT_ANCHOR`, spot_source: 'futures',
          legs: [{ symbol: SYM, qty: 1, strike: 400, opt_type: 'CE', greeks: { delta: 0.5, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 } }],
          payoff: pts, risk: { breakevens: [400] }, breakevens: [400],
          pnl_at_spot: 555, exp_pnl_at_spot: 555,
          dte: 8, iv: 0.3, aggregate_greeks: { delta: 1.0, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 },
        }),
      });
    });

    await page.goto(`/admin/derivatives?u=${UNDERLYING}`, { waitUntil: 'domcontentloaded' });

    const overlay = page.locator('.payoff-stats');
    await expect(overlay).toBeVisible({ timeout: 20_000 });
    await expect(page.locator('.payoff-stale-badge')).toHaveCount(0);
  });
});
