/**
 * page_recorder_payoff_auth_gating.spec.js
 *
 * Operator decision (2026-12-01): "this should be enabled to
 * authenticated users. for others it should be shown, but disabled.
 * similarly payoff video clip. download button. for non-authenticated
 * users, the download button for payoff should be disabled. for
 * authenticated users, it should be enabled."
 *
 * Covers:
 *  (a) logged-out — PageRecorder's Rec button is VISIBLE and carries the
 *      native `disabled` attribute, with a "Sign in to record" title.
 *      The derivatives Payoff card's download button is likewise VISIBLE
 *      and disabled, with a "Sign in to download..." title — never
 *      hidden entirely, which was this card's prior (now explicitly
 *      rejected) behaviour for an unauthorised/unauthenticated viewer.
 *  (b) logged-in — both fully enabled, same behaviour as before this
 *      change (no `disabled` attribute at all).
 *  (c) mobile viewport (375px) — PageRecorder's text labels are hidden
 *      but the button element itself IS visible with a real, non-zero
 *      bounding box — guards against regressing back into "hidden
 *      entirely", the prior (now explicitly rejected) mobile behaviour.
 *
 * Mocking:
 *  - The (algo) layout's own anonymous->/signin redirect
 *    (`+layout.svelte`'s `$effect` keyed on `paperStatus.branch`) only
 *    skips demo mode when the FRONTEND's own `/api/charts/paper-status`
 *    fetch resolves `branch !== 'main'`. Mocking that one endpoint to
 *    report `branch: 'main'` reproduces the real "anonymous-on-main"
 *    code path deterministically in any environment (local dev proxies
 *    to a real `dev` branch backend, which never reports 'main' for
 *    real) — this is the SAME real frontend branch-check the app
 *    already ships, not a bypass of it; see `demo_mode.spec.js`'s own
 *    header comment for the underlying mechanism this mock reproduces
 *    deterministically instead of relying on which real branch happens
 *    to be deployed when the suite runs.
 *  - PageRecorder's own `isLoggedIn` derivation reads ONLY the client-side
 *    `authStore` (sessionStorage-backed, no network call) — so the (a)
 *    cases need no backend mocking beyond the paper-status override
 *    above to avoid the redirect. Other anonymous backend calls on the
 *    page may 401 against the real (non-demo) dev backend; that only
 *    affects unrelated panels (toast errors), never this header control,
 *    which has no data dependency of its own.
 *  - The derivatives Payoff card additionally needs `/api/positions`,
 *    `/api/instruments`, `/api/watchlist`, `/api/holdings` and
 *    `/api/simulator/status` mocked with a real leg so the card renders
 *    at all — reusing the exact same minimal-mock shapes
 *    `derivatives_payoff_clip_download.spec.js` already established for
 *    this page, so the only thing under test is the NEW `downloadDisabled`
 *    wiring, not Payoff-card plumbing this spec doesn't own.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin, visitAnonymous } from './fixtures/auth.js';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';

/** Forces the (algo) layout's anonymous-redirect `$effect` onto the
 *  "demo mode, no redirect" branch regardless of the real backend's
 *  actual branch — see file header comment. */
async function _forceFrontendDemoBranch(page) {
  await page.route('**/api/charts/paper-status', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ enabled: false, open_order_count: 0, branch: 'main' }),
    });
  });
}

/** Quiets long-lived streams so an anonymous session's page load settles
 *  (`domcontentloaded`, never `networkidle`, which these would block). */
async function _quietStreams(page) {
  await page.route('**/api/quotes/stream', (route) => route.abort());
  await page.routeWebSocket('**/ws/performance', (ws) => ws.close());
  await page.routeWebSocket('**/ws/algo', (ws) => ws.close());
}

// ─── (a)/(b) PageRecorder — visible+disabled when logged out, fully
//     enabled when logged in ──────────────────────────────────────────

test.describe('PageRecorder — auth gating (visible, never hidden)', () => {
  test('(a) logged out: Rec button is visible AND disabled, with a sign-in title', async ({ page }) => {
    await _forceFrontendDemoBranch(page);
    await _quietStreams(page);
    await visitAnonymous(page);
    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded', timeout: 30_000 });

    const start = page.locator('[data-testid="algo-ts-record-start"]').first();
    await expect(start).toBeVisible({ timeout: 15_000 });
    await expect(start).toBeDisabled();
    await expect(start).toHaveAttribute('title', 'Sign in to record');
    await expect(start).toHaveAttribute('aria-label', 'Sign in to record');
    // Still carries its dot + "Rec" label in the DOM — visible-but-inert,
    // never unmounted.
    await expect(start).toContainText('Rec');
  });

  test('(b) logged in: Rec button is visible and fully enabled (no disabled attribute)', async ({ page }) => {
    await loginAsAdmin(page);
    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded', timeout: 30_000 });

    const start = page.locator('[data-testid="algo-ts-record-start"]').first();
    await expect(start).toBeVisible({ timeout: 15_000 });
    await expect(start).toBeEnabled();
    await expect(start).toHaveAttribute('aria-label', 'Record this page');
  });
});

// ─── (c) mobile — icon-only, never hidden entirely ─────────────────────

test.describe('PageRecorder — mobile (375px): icon-only, not hidden', () => {
  test('(c) text label hidden, button element visible with a real bounding box', async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 800 });
    await loginAsAdmin(page);
    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded', timeout: 30_000 });

    const start = page.locator('[data-testid="algo-ts-record-start"]').first();
    await expect(start).toBeVisible({ timeout: 15_000 });

    const box = await start.boundingBox();
    expect(box, 'Record button must keep a real, non-zero bounding box on mobile — never display:none').not.toBeNull();
    expect(box.width).toBeGreaterThan(0);
    expect(box.height).toBeGreaterThan(0);

    // The "Rec" text label is present in markup (a11y/testability) but
    // visually hidden — this must NOT regress into the whole button
    // being display:none (the prior, now explicitly rejected, behaviour).
    const label = start.locator('.ats-rec-label');
    await expect(label).toHaveCount(1);
    await expect(label).toBeHidden();
  });
});

// ─── Payoff clip download button — same auth-gating convention ────────

const UNDERLYING = 'NIFTY';
const SYMBOL = 'NIFTY26DEC25000CE';
const FUTURE_EXPIRY = '2026-12-31';
const DERIV_URL = `/admin/derivatives?u=${UNDERLYING}`;
const ACCOUNT = 'ZG0790';
const PAYOFF_DOWNLOAD_BTN = '.opt-payoff .grid-download-btn';

function _positionsBody(rows) {
  return { rows, summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null };
}

function _realRow(qty = 50, account = ACCOUNT) {
  return {
    tradingsymbol: SYMBOL, symbol: SYMBOL, exchange: 'NFO',
    quantity: qty, opening_quantity: qty, overnight_quantity: qty,
    day_buy_quantity: 0, day_sell_quantity: 0, day_sell_value: 0,
    average_price: 200.0, last_price: 210.0, close_price: 195.0,
    pnl: 500.0, day_change_val: 50.0, unrealised_pnl: 500.0, realised_pnl: 0,
    account, source: 'live',
  };
}

/** Same minimal-mock shapes `derivatives_payoff_clip_download.spec.js`
 *  already established for this page — this spec adds no new plumbing,
 *  it only varies auth state against the identical fixtures. */
async function _mockDerivativesEndpoints(page, { whoamiStatus = 200 } = {}) {
  await page.route('**/api/auth/whoami', (route) => {
    if (whoamiStatus !== 200) {
      route.fulfill({ status: whoamiStatus, contentType: 'application/json', body: JSON.stringify({ detail: 'unauthenticated' }) });
      return;
    }
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        username: 'rambo', role: 'designated', display_name: 'Ramana Ambore',
        contribution: 0, caps: ['view_derivatives', 'view_pulse', 'view_charts'],
      }),
    });
  });
  await page.route('**/api/positions**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(_positionsBody([_realRow()])) });
  });
  await page.route('**/api/instruments**', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        cycle_date: '2026-09-29', count: 1,
        items: [{ s: SYMBOL, e: 'NFO', t: 'CE', ls: 50, ts: 0.05, u: UNDERLYING, x: FUTURE_EXPIRY, k: 25000 }],
      }),
    });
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
        underlying: UNDERLYING, spot: 25100, spot_prev_close: 24900,
        legs: (body?.legs ?? []).map((l) => ({ ...l, greeks: _greeks })),
        payoff: [
          { spot: 24000, today_value: -100, expiry_value: -100 },
          { spot: 25100, today_value: 500, expiry_value: 500 },
          { spot: 26000, today_value: 900, expiry_value: 900 },
        ],
        risk: { breakevens: [24800] }, breakevens: [24800],
        pnl_at_spot: 500, exp_pnl_at_spot: 500,
        dte: 15, iv: 0.18, aggregate_greeks: _greeks,
      }),
    });
  });
  await page.route('**/api/simulator/status', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ active: false }) });
  });
  await _quietStreams(page);
}

test.describe('Derivatives Payoff clip download — auth gating (visible, never hidden)', () => {
  test('(a) logged out: download button is visible AND disabled, with a sign-in title', async ({ page }) => {
    await _forceFrontendDemoBranch(page);
    await _mockDerivativesEndpoints(page, { whoamiStatus: 401 });
    await visitAnonymous(page);
    await page.goto(`${BASE}${DERIV_URL}`, { waitUntil: 'domcontentloaded', timeout: 30_000 });

    await expect(page.locator('.cand-grid')).toBeVisible({ timeout: 15_000 });
    const btn = page.locator(PAYOFF_DOWNLOAD_BTN);
    await expect(btn).toBeVisible({ timeout: 15_000 });
    await expect(btn).toBeDisabled();
    await expect(btn).toHaveAttribute('title', /sign in/i);
  });

  test('(b) logged in with the capability: download button is visible and fully enabled', async ({ page }) => {
    await loginAsAdmin(page);
    await _mockDerivativesEndpoints(page);
    await page.goto(`${BASE}${DERIV_URL}`, { waitUntil: 'domcontentloaded', timeout: 30_000 });

    await expect(page.locator('.cand-grid')).toBeVisible({ timeout: 15_000 });
    await expect(page.locator('.cand-grid .cand-row:not(.cand-row-total)')).toHaveCount(1, { timeout: 15_000 });
    const btn = page.locator(PAYOFF_DOWNLOAD_BTN);
    await expect(btn).toBeVisible({ timeout: 15_000 });
    await expect(btn).toBeEnabled();
    await expect(btn).toHaveAttribute('aria-label', /MP4/i);
  });
});
