/**
 * derivatives_payoff_freeze_cache_clear.spec.js
 *
 * P1 fix (2026-11-29 audit): the Payoff chart kept drawing a DEAD curve
 * after the 08:00 IST expiry-freeze boundary, disagreeing with every
 * other surface (Legs grid, Snapshot, NavStrip — which all correctly
 * switch to the frozen value).
 *
 * Root cause: `loadStrategy()` (+page.svelte) wipes `strategy = null`
 * once every F&O leg for the current root is `_expiredFrozen` (held but
 * past its own expiry-freeze window). `_strategyStale` is `!!strategy &&
 * ...` — i.e. FALSE whenever `strategy` itself is null, not just when a
 * NEW root doesn't match yet — so `payoffDisplay`'s `strategy &&
 * !_strategyStale` branch is false too, and it fell through to
 * `_payoffSnapshotByRoot[selectedUnderlying]`: the LAST snapshot
 * successfully cached for this root BEFORE the freeze (written on every
 * live 5s refresh while the leg was still current), with its stale
 * payoff curve/breakevens/legCount/expiryPnlOffset. That stale bundle
 * never got cleared, so the chart's Exp P&L readout re-interpolated the
 * OLD backend curve against the CURRENT live `payoffSpot` — a genuinely
 * different number from both the stale curve's own value and the
 * correct frozen value, confirmed below (pre-fix: ₹1,332; correct
 * frozen: ₹777; stale curve's own flat value: ₹555).
 *
 * Fix: the one `strategy = null` wipe site now also deletes this root's
 * entry from `_payoffSnapshotByRoot` in the same statement, so
 * `payoffDisplay` genuinely falls through to null (never a stale
 * snapshot) and the template's own null fallback — `_clientPayoffStub`
 * (a flat line at the real frozen value, `sumExpiredFrozenLegsPnl`) for
 * `payoff`, `_equityLegs.length` (0, no equity legs here) for
 * `legCount` — takes over.
 *
 * Test strategy (same session, no reload needed):
 *   1. Install a fake clock BEFORE the expiry-freeze boundary. Mock
 *      positions/instruments/strategy-analytics so one option leg is
 *      live (not expired) and the backend returns a real one-leg
 *      strategy with a FLAT ₹555 curve. Confirm the chart renders real
 *      stats (LEGS=1) — this is also what populates
 *      `_payoffSnapshotByRoot['NATURALGAS']` for the first time.
 *   2. Jump the SAME page's fake clock PAST the freeze boundary (no
 *      reload — the component, and its `_payoffSnapshotByRoot` cache,
 *      stay mounted exactly as in the real "tab left open overnight"
 *      scenario) and click the page's own Refresh button
 *      (`_refreshAll()` → `loadPositions({fresh:true})` +
 *      `loadStrategy({force:true})`, the same two calls a real 5s poll
 *      tick makes).
 *   3. Assert the stale pre-freeze bundle is gone: `LEGS` must read `0`
 *      (not `1`, the stale snapshot's `legCount`), and `Exp P&L` must
 *      read the real frozen value `₹777` (`unrealised` on the mocked
 *      position row) — never the stale curve re-evaluated against the
 *      new live spot (₹1,332, confirmed below by temporarily disabling
 *      the fix) and never the stale curve's own flat value (₹555).
 *
 * Five quality dimensions:
 *  1. SSOT   — asserts the real reactive transition (`strategy` → null
 *              while cached), not a source-grep proxy for it.
 *  2. Perf   — one page load + one clock jump + one button click, no
 *              reload, no fast-forwarding thousands of poll ticks.
 *  3. Stale  — this is the exact gap the audit found: no existing spec
 *              drives `strategy` from live to null while a per-root
 *              cache entry exists. Verified this spec actually catches
 *              the regression by temporarily disabling the fix locally
 *              (not committed) — pre-fix: LEGS stayed "1", Exp P&L
 *              showed ₹1,332 (the stale curve mis-evaluated against the
 *              new live spot); post-fix: LEGS "0", Exp P&L ₹777.
 *  4. Reuse  — mocks the same REST endpoints every other derivatives
 *              spec uses (see derivatives_payoff_dart_number_parity
 *              .spec.js's `mockCommonEndpoints` for the proven pattern)
 *              and reuses the page's own Refresh button rather than
 *              reimplementing a poll trigger.
 *  5. UX     — the operator-visible outcome (the real frozen Exp P&L
 *              number, not a wrong one) is asserted directly.
 *
 * Run:
 *   cd frontend && npx playwright test \
 *     e2e/derivatives_payoff_freeze_cache_clear.spec.js \
 *     --project=chromium-desktop --workers=1
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(60_000);

const ACCOUNT = 'ZG0790';
const SYM = 'NATURALGAS26JUN400CE';
const UNDERLYING = 'NATURALGAS';
// Well clear of any weekday/boundary edge case: PRE is many days before
// EXPIRY, POST is many days after the next-weekday-after-EXPIRY boundary.
const EXPIRY_ISO = '2026-06-18';
const PRE_FREEZE_ISO = '2026-06-10T10:00:00+05:30';
const POST_FREEZE_ISO = '2026-06-25T10:00:00+05:30';
// The mocked strategy-analytics backend's flat curve value (pre-freeze).
const STALE_CURVE_VALUE = 555;
// The real frozen value: `unrealised` on the mocked position row — this
// is what `currentTotalProfit()`/`sumExpiredFrozenLegsPnl` must compute.
const FROZEN_VALUE = 777;

function positionsBody(rows) {
  return { rows, summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null };
}

async function blockLiveTicks(page) {
  await page.route('**/api/quotes/stream', (route) => route.abort());
  await page.routeWebSocket('**/ws/performance', (ws) => ws.close());
  await page.routeWebSocket('**/ws/algo', (ws) => ws.close());
}

async function mockCommonEndpoints(page) {
  // One held NATURALGAS call option, qty=1, never changes across the
  // freeze boundary — only the fake clock moves. This matches the real
  // GOLDM/CRUDEOIL incident: the broker never un-holds an expired
  // contract on its own.
  const row = {
    tradingsymbol: SYM, symbol: SYM, account: ACCOUNT,
    quantity: 1, average_price: 100, last_price: 120,
    pnl: 0, realised: 0, unrealised: FROZEN_VALUE,
    overnight_quantity: 1, day_buy_quantity: 0, day_sell_quantity: 0,
    day_buy_value: 0, day_sell_value: 0,
  };

  await page.route('**/api/positions**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(positionsBody([row])) });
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
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: [], summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null }),
    });
  });

  await page.route('**/api/watchlist**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ watchlists: [], symbols: [] }) });
  });

  // Real backend curve for the live (not-yet-expired) leg — a FLAT curve
  // so the assertion is immune to exactly which spot the chart resolves.
  await page.route('**/api/options/strategy-analytics**', (route) => {
    const pts = [320, 400, 480].map((spot) => ({ spot, today_value: STALE_CURVE_VALUE, expiry_value: STALE_CURVE_VALUE }));
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        underlying: UNDERLYING, spot: 400, spot_prev_close: 400,
        spot_anchor_contract: `${UNDERLYING}_TEST_SPOT_ANCHOR`, spot_source: 'futures',
        legs: [{ symbol: SYM, qty: 1, strike: 400, opt_type: 'CE', greeks: { delta: 0.5, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 } }],
        payoff: pts,
        risk: { breakevens: [400] }, breakevens: [400],
        pnl_at_spot: STALE_CURVE_VALUE, exp_pnl_at_spot: STALE_CURVE_VALUE,
        dte: 8, iv: 0.3, aggregate_greeks: { delta: 1.0, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 },
      }),
    });
  });
}

test.describe('Payoff chart — strategy-wipe-while-cached (P1, 2026-11-29)', () => {
  test('cached pre-freeze snapshot is cleared on the next refresh, not re-shown against a new live spot', async ({ page }) => {
    await page.clock.install({ time: new Date(PRE_FREEZE_ISO) });
    await loginAsAdmin(page);
    await blockLiveTicks(page);
    await mockCommonEndpoints(page);

    await page.goto(`/admin/derivatives?u=${UNDERLYING}`, { waitUntil: 'domcontentloaded' });

    // ── Step 1: pre-freeze — real one-leg strategy renders, and gets
    //    cached into `_payoffSnapshotByRoot['NATURALGAS']` ───────────────
    const overlay = page.locator('.payoff-stats');
    await expect(overlay).toBeVisible({ timeout: 20_000 });
    const legsChip = overlay.locator('.ps-row', { has: page.locator('.ps-k', { hasText: 'LEGS' }) }).locator('.ps-v');
    await expect(legsChip).toHaveText('1', { timeout: 15_000 });

    // ── Step 2: cross the freeze boundary, SAME session (no reload) ────
    // Same mocked position/instrument (symbol, qty, expiry) — only "now"
    // moves past the expiry-freeze window. Clicking Refresh fires the
    // same `loadPositions({fresh:true})` + `loadStrategy({force:true})`
    // pair a real 5s poll tick would — the exact "tab left open past
    // 08:00 IST" trigger the audit describes, without fast-forwarding
    // thousands of interval ticks to get there.
    await page.clock.setFixedTime(new Date(POST_FREEZE_ISO));
    const refreshBtn = page.locator('button[aria-label*="derivatives"]').first();
    await refreshBtn.click();

    // ── Step 3: the stale pre-freeze bundle must NOT reappear ───────────
    // Pre-fix, `payoffDisplay` would still return the cached snapshot
    // (legCount=1), and its `payoff` curve (flat at STALE_CURVE_VALUE)
    // gets re-interpolated against the NEW live spot that ticked while
    // `strategy` was frozen — a THIRD, wrong number (confirmed ₹1,332
    // while verifying this spec), never STALE_CURVE_VALUE and never
    // FROZEN_VALUE. Post-fix, `payoffDisplay` is null (cache entry
    // deleted at the same wipe site) and the template's null-fallback
    // renders the real frozen value via `_clientPayoffStub`.
    await expect(legsChip).toHaveText('0', { timeout: 20_000 });

    const expPnlRow = overlay.locator('.ps-row', { has: page.locator('.ps-k', { hasText: 'Exp P&L' }) }).first();
    const expPnlText = (await expPnlRow.locator('.ps-v').textContent()) || '';
    const expPnlValue = parseFloat(expPnlText.replace(/[₹,\s]/g, ''));
    expect(Number.isFinite(expPnlValue), `Exp P&L text "${expPnlText}" did not parse to a number`).toBe(true);
    expect(
      Math.round(expPnlValue),
      `Exp P&L showed ${expPnlText} — expected the real frozen value (₹${FROZEN_VALUE}), ` +
      `never the stale cached curve's own flat value (₹${STALE_CURVE_VALUE}) or that stale ` +
      `curve mis-evaluated against the new live spot`
    ).toBe(FROZEN_VALUE);

    // P2-A tie-in (2026-11-29 audit follow-up): the degraded-data badge
    // (`_payoffStaleReason`, +page.svelte) must read FROZEN in this
    // exact transition — ties the badge to the real P1 live-to-frozen
    // transition this spec drives, not just to a synthetic fixture.
    const staleBadge = page.locator('.payoff-stale-badge');
    await expect(staleBadge).toBeVisible({ timeout: 10_000 });
    await expect(staleBadge).toHaveText('FROZEN');
  });
});
