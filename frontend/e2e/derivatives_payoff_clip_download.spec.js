/**
 * derivatives_payoff_clip_download.spec.js
 *
 * Frontend flow for the new POST /api/derivatives/payoff-clip feature —
 * the "Download" button in the Payoff card's shared card-button-group
 * (CardHeader → CardControls → GridDownloadButton, per CLAUDE.md's "UI
 * Card Button Group" convention). Backend contract: real JWT only (never
 * demo), RBAC-scoped to designated/trader/risk, returns a video/mp4 blob
 * on success, HTTPException(401/403/404/422/500) otherwise.
 *
 * Covers:
 *  1. Button renders in the Payoff card's own CardControls cluster
 *     (scoped to `.opt-payoff`, not the Legs/Snapshot cards' own
 *     unrelated CSV-export download buttons on the same page).
 *  2. Click sends the correct request shape (underlying from the
 *     currently-charted Payoff symbol, accounts auto-resolved as the
 *     full list of accounts candidatePositions touches for this
 *     underlying — one combined clip, never a single-account pick).
 *  3. A genuine loading state (disabled + aria-busy + spinning icon +
 *     an info toast) renders while the server-side render is in flight —
 *     not an optimistic instant one.
 *  4. A successful response triggers a real browser download.
 *  5. Each of 401/403/404/422/500 shows a distinct, specific error toast
 *     — never a generic/identical failure message.
 *
 * Mocking follows the established local, fully-mocked pattern (see
 * derivatives_leg_coherence.spec.js's _mockCommonEndpoints) rather than
 * driving a real backend render — the clip endpoint itself is mocked
 * directly via page.route, same as every other REST endpoint on this
 * page, so no real matplotlib/ffmpeg render ever runs in this spec.
 *
 * Five quality dimensions:
 *  1. SSOT   — the request body's `underlying`/`accounts` are read off the
 *              same `selectedUnderlying` / `candidatePositions` state the
 *              rest of the Payoff card already renders from; no second,
 *              independently-typed account resolution.
 *  2. Perf   — the loading state must appear within one render tick of
 *              the click (no intermediate "nothing happening" window),
 *              and is proven genuinely synchronous-with-the-request (not
 *              a canned animation) by having the mock *delay* its reply.
 *  3. Stale  — grep guard confirms no second ad-hoc fetch/XHR path was
 *              added outside the api.js chokepoint.
 *  4. Reuse  — reuses GridDownloadButton/CardControls/CardHeader (every
 *              other card's own CSV download button on this same page)
 *              rather than a bespoke standalone button.
 *  5. UX     — every error status renders distinct text, matching the
 *              app's existing toast.error() convention (no bespoke popup).
 *
 * Run:
 *   cd frontend && npx playwright test \
 *     e2e/derivatives_payoff_clip_download.spec.js \
 *     --project=chromium-desktop --workers=1
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import * as fs from 'fs';
import * as path from 'path';

test.setTimeout(60_000);

const UNDERLYING = 'NIFTY';
const SYMBOL      = 'NIFTY26DEC25000CE';
const FUTURE_EXPIRY = '2026-12-31';
const DERIV_URL   = `/admin/derivatives?u=${UNDERLYING}`;
const ACCOUNT     = 'ZG0790';
const ACCOUNT_2   = 'ZJ6294';

// Scoped to the Payoff card only — the Legs grid and the top-level
// Snapshot/positions card on this same page each wire their OWN
// onDownload (CSV export) into the identical GridDownloadButton
// component, so an unscoped `.grid-download-btn` locator would match
// three buttons.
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

async function _mockCommonEndpoints(page, { rows = [_realRow()] } = {}) {
  // loginAsAdmin's cached token is role='admin' on this harness — the
  // real backend's own view_derivatives capability deliberately EXCLUDES
  // admin/partner (backend/api/routes/derivatives.py's own module
  // docstring: "admin and partner are excluded by the view_derivatives
  // capability itself"), so the real-login role alone would hide the
  // button under test. hasCap() (rbac.js) trusts whatever non-empty
  // `caps` array /whoami returns over the JWT's role, so mocking it
  // here resolves the frontend's VISIBILITY gate only — the actual
  // backend enforcement (and every error-status case below) is
  // exercised entirely by the separately-mocked payoff-clip route,
  // never by this real admin session's real RBAC.
  await page.route('**/api/auth/whoami', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        username: 'rambo', role: 'designated', display_name: 'Ramana Ambore',
        contribution: 0, caps: ['view_derivatives', 'view_pulse', 'view_charts'],
      }),
    });
  });

  await page.route('**/api/positions**', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify(_positionsBody(rows)),
    });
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

  // Deterministic `simActive=false` — without this, `candidatePositions`
  // reads the REAL (unmocked) /api/simulator/status, which can go stale-
  // true on a shared dev backend that another spec (e.g. payoff_cards.
  // spec.js) left mid-run. A true `simActive` flips `wantedSource` to
  // 'sim' inside buildCandidatePositions, excluding this spec's own
  // `source: 'live'` mock row — the account-resolution guard then
  // intermittently fires ("No positions found for this underlying.")
  // with no deterministic cause visible from this file alone. Found via
  // a flaky rerun of case (4) after running payoff_cards.spec.js moments
  // earlier.
  await page.route('**/api/simulator/status', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ active: false }) });
  });

  await page.route('**/api/quotes/stream', (route) => route.abort());
  await page.routeWebSocket('**/ws/performance', (ws) => ws.close());
  await page.routeWebSocket('**/ws/algo', (ws) => ws.close());
}

async function _gotoDerivatives(page, { rows, rowCount = 1 } = {}) {
  await _mockCommonEndpoints(page, rows ? { rows } : undefined);
  await page.goto(DERIV_URL, { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.cand-grid')).toBeVisible({ timeout: 15_000 });
  // Wait for an actual leg row, not just the (always-rendered, possibly
  // empty) grid container — candidatePositions needs the mocked
  // /api/positions response to actually land first.
  await expect(page.locator('.cand-grid .cand-row:not(.cand-row-total)'))
    .toHaveCount(rowCount, { timeout: 15_000 });
  const btn = page.locator(PAYOFF_DOWNLOAD_BTN);
  await expect(btn).toBeVisible({ timeout: 15_000 });
  return btn;
}

// ── Stale-code grep guard ───────────────────────────────────────────────

test('SSOT/stale: the clip request goes through the api.js chokepoint, not a second fetch path', () => {
  const pagePath = path.resolve(process.cwd(), 'src/routes/(algo)/admin/derivatives/+page.svelte');
  const apiPath  = path.resolve(process.cwd(), 'src/lib/api.js');
  const pageSrc  = fs.readFileSync(pagePath, 'utf8');
  const apiSrc   = fs.readFileSync(apiPath, 'utf8');

  expect(pageSrc.includes('fetchPayoffClip'), '+page.svelte must call the shared api.js fetchPayoffClip helper').toBe(true);
  // The page itself must not hand-roll its own fetch/XHR for this feature.
  const clipHandlerMatch = pageSrc.match(/async function _downloadPayoffClip\(\)[\s\S]*?\n  \}/);
  expect(clipHandlerMatch, 'Could not locate _downloadPayoffClip handler').not.toBeNull();
  expect(clipHandlerMatch[0].includes('fetch('), '_downloadPayoffClip must not call fetch() directly — use fetchPayoffClip()').toBe(false);

  expect(apiSrc.includes('export async function fetchPayoffClip'), 'api.js must export fetchPayoffClip').toBe(true);
  expect(apiSrc.includes("/derivatives/payoff-clip"), 'api.js fetchPayoffClip must target /derivatives/payoff-clip').toBe(true);
});

// ── Live-UI cases ────────────────────────────────────────────────────────

test.describe('Derivatives — Payoff clip download', () => {
  test('(1) button renders inside the Payoff card\'s own card-button-group', async ({ page }) => {
    await loginAsAdmin(page);
    await _gotoDerivatives(page);

    // Must sit inside this card's own <CardHeader>'s control cluster
    // (the shared card-button-group slot, CLAUDE.md "UI Card Button
    // Group" — Search/Expand-Contract/Full screen/Default size/
    // Download), not a bespoke standalone button elsewhere on the page.
    const scoped = page.locator('.opt-payoff .card-header .grid-download-btn');
    await expect(scoped).toHaveCount(1);
    await expect(scoped).toHaveAttribute('aria-label', /MP4/i);

    // Confirms the Payoff button is additive, not a replacement of an
    // existing one: at least one OTHER download button exists elsewhere
    // on the page (the Legs grid's / Snapshot card's own CSV export),
    // outside `.opt-payoff` — not an exact total count, which would
    // break the instant a third unrelated card adds its own CSV export.
    const totalCount = await page.locator('.grid-download-btn').count();
    const payoffCount = await scoped.count();
    expect(totalCount - payoffCount).toBeGreaterThanOrEqual(1);
  });

  test('(2) click sends underlying + auto-resolved accounts (one account) in the request body', async ({ page }) => {
    await loginAsAdmin(page);
    const btn = await _gotoDerivatives(page);

    /** @type {any} */
    let capturedBody = null;
    await page.route('**/api/derivatives/payoff-clip', async (route) => {
      capturedBody = route.request().postDataJSON();
      await route.fulfill({
        status: 200, contentType: 'video/mp4',
        headers: { 'Content-Disposition': 'attachment; filename="ramboq_nifty_clip_2026-12-04-120000.mp4"' },
        body: Buffer.from('fake-mp4-bytes'),
      });
    });

    const [download] = await Promise.all([
      page.waitForEvent('download', { timeout: 15_000 }),
      btn.click(),
    ]);
    expect(download).toBeTruthy();

    expect(capturedBody, 'payoff-clip request never fired').not.toBeNull();
    expect(capturedBody.underlying).toBe(UNDERLYING);
    // New plural `accounts: string[]` shape only — the old singular
    // `account: string` field must be gone, not merely alongside it.
    expect(capturedBody.accounts).toEqual([ACCOUNT]);
    expect(capturedBody).not.toHaveProperty('account');
  });

  test('(2b) two accounts holding the same underlying combine into ONE clip request, never blocked as ambiguous', async ({ page }) => {
    await loginAsAdmin(page);
    // Both accounts hold the identical mocked strike (the instruments
    // mock only knows SYMBOL) — the point under test is account UNION,
    // not multi-strike resolution, which other specs already cover.
    const btn = await _gotoDerivatives(page, {
      rows: [_realRow(50, ACCOUNT), _realRow(30, ACCOUNT_2)],
      rowCount: 2,
    });

    /** @type {any} */
    let capturedBody = null;
    await page.route('**/api/derivatives/payoff-clip', async (route) => {
      capturedBody = route.request().postDataJSON();
      await route.fulfill({
        status: 200, contentType: 'video/mp4',
        headers: { 'Content-Disposition': 'attachment; filename="ramboq_nifty_clip_2026-12-04-120000.mp4"' },
        body: Buffer.from('fake-mp4-bytes'),
      });
    });

    // No "Select one account first." / ambiguous-account error toast —
    // the click proceeds straight to a real download.
    const [download] = await Promise.all([
      page.waitForEvent('download', { timeout: 15_000 }),
      btn.click(),
    ]);
    expect(download).toBeTruthy();

    expect(capturedBody, 'payoff-clip request never fired').not.toBeNull();
    expect(capturedBody.underlying).toBe(UNDERLYING);
    expect([...capturedBody.accounts].sort()).toEqual([ACCOUNT, ACCOUNT_2].sort());
  });

  test('(3) a genuine loading state renders while the render is in flight', async ({ page }) => {
    await loginAsAdmin(page);
    const btn = await _gotoDerivatives(page);

    let _resolveRoute;
    await page.route('**/api/derivatives/payoff-clip', async (route) => {
      await new Promise((resolve) => { _resolveRoute = resolve; });
      await route.fulfill({
        status: 200, contentType: 'video/mp4',
        headers: { 'Content-Disposition': 'attachment; filename="ramboq_nifty_clip_2026-12-04-120000.mp4"' },
        body: Buffer.from('fake-mp4-bytes'),
      });
    });

    await btn.click();

    // Busy state: disabled + aria-busy, while the mocked server "renders".
    await expect(btn).toBeDisabled({ timeout: 2_000 });
    await expect(btn).toHaveAttribute('aria-busy', 'true');

    // A genuine (not optimistic/instant) progress toast — sticky
    // (timeoutMs: 0) so it's still present however long the mock holds.
    const toast = page.locator('.rbq-toast', { hasText: /Rendering payoff clip/i });
    await expect(toast).toBeVisible({ timeout: 2_000 });

    // Let the mocked render complete; busy state must clear.
    const [download] = await Promise.all([
      page.waitForEvent('download', { timeout: 15_000 }),
      (async () => { _resolveRoute(); })(),
    ]);
    expect(download).toBeTruthy();
    await expect(btn).not.toBeDisabled({ timeout: 5_000 });
  });

  test('(4) error statuses show distinct, specific messages', async ({ page }) => {
    await loginAsAdmin(page);
    const btn = await _gotoDerivatives(page);

    const cases = [
      { status: 403, detail: 'Account not in your assigned scope', expect: /not authorised|not allowed|assigned scope/i },
      { status: 404, detail: 'No position-change events found for this underlying/account/date range.', expect: /no position-change events/i },
      { status: 422, detail: 'This date range would produce 45 frames (cap is 30) — narrow the date range.', expect: /cap is 30/i },
      { status: 500, detail: 'Clip rendering failed', expect: /rendering failed|try again/i },
    ];

    const seenMessages = new Set();
    for (const c of cases) {
      await page.unroute('**/api/derivatives/payoff-clip').catch(() => {});
      await page.route('**/api/derivatives/payoff-clip', (route) => {
        route.fulfill({
          status: c.status, contentType: 'application/json',
          body: JSON.stringify({ detail: c.detail }),
        });
      });

      await btn.click();
      // Wait out the sticky "Rendering payoff clip…" info toast before
      // reading `.last()` — otherwise this assertion can observe it
      // (still mounted, dismiss pending in the handler's `finally`)
      // instead of the error toast that replaces it, making this a
      // flaky race rather than a deterministic check.
      await expect(page.locator('.rbq-toast', { hasText: /Rendering payoff clip/i }))
        .toHaveCount(0, { timeout: 10_000 });
      const toast = page.locator('.rbq-toast').last();
      await expect(toast).toBeVisible({ timeout: 10_000 });
      const text = (await toast.textContent()) || '';
      expect(text, `status ${c.status} did not render a specific message`).toMatch(c.expect);
      seenMessages.add(text.trim());

      // Dismiss (error toasts are sticky) so the next case's toast is
      // unambiguously the newest one.
      await toast.locator('button, [role="button"]').first().click({ timeout: 2_000 }).catch(() => {});
      await page.waitForTimeout(300);
    }

    // Every status produced genuinely distinct text, not one generic
    // "request failed" string reused across all four.
    expect(seenMessages.size).toBe(cases.length);
  });

  test('(5) a 401 clears the session and redirects to /signin', async ({ page }) => {
    await loginAsAdmin(page);
    const btn = await _gotoDerivatives(page);

    await page.route('**/api/derivatives/payoff-clip', (route) => {
      route.fulfill({ status: 401, contentType: 'application/json', body: JSON.stringify({ detail: 'Not authenticated' }) });
    });

    await btn.click();
    // api.js's shared _handle401() (authStore.logout() + redirect) is the
    // assertion here — the same path every other authed call already
    // goes through on a 401. A toast would not survive the navigation,
    // so this is the one outcome worth asserting. (Token re-presence
    // after the redirect is NOT asserted: loginAsAdmin's fast-path
    // re-injects the cached token via `addInitScript`, which Playwright
    // re-runs on every new document in this context, including the
    // /signin navigation itself — a harness artifact of this auth
    // fixture, not a real app behaviour, so it would be a false signal
    // either way.)
    await page.waitForURL(/\/signin/, { timeout: 10_000 });
  });
});
