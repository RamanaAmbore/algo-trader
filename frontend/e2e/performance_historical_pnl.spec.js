/**
 * performance_historical_pnl.spec.js — "Historical Performance" container
 * on the public /performance page (PerformancePage.svelte).
 *
 * Backend: GET /api/admin/history/pnl-by-account-month (already shipped,
 * tested, merged — see backend/api/routes/history.py and
 * backend/api/algo/pnl_history.py). This spec mocks it deterministically
 * via canned fixtures — the real table is actively being backfilled on
 * dev/prod right now, so asserting against live data would be flaky.
 *
 * Auth / RBAC note: the container is gated on hasCap('view_audit', ...).
 * `userRole`/`userCaps` are populated ONLY by bootstrapRBAC(), which is
 * called exclusively from the (algo) layout's onMount — the public
 * (public) layout that wraps /performance never calls it (by design —
 * adding an authenticated /whoami call to a public layout would mean an
 * unauthenticated fetch for every anonymous visitor). So a direct
 * `page.goto('/performance')` NEVER sees the container, even with a
 * valid session token in sessionStorage. The real path or an operator
 * actually reaches this container is: sign in → land on an (algo) page
 * (bootstrapRBAC runs) → client-navigate to /performance (the `g v`
 * Bloomberg-style shortcut, or any other in-SPA `goto()`) — the
 * singleton userRole/userCaps stores survive that client-side nav. This
 * spec reproduces exactly that path rather than a direct load.
 *
 * Every /api/** call is mocked (a generic catch-all registered FIRST,
 * then specific overrides registered after — Playwright tries the
 * MOST-RECENTLY-registered matching handler first) so the whole flow is
 * deterministic with no live backend dependency at all.
 *
 * Five quality dimensions (per project convention):
 *  1. SSOT   — table headers/rows/totals all read from the ONE mocked
 *              response; no second hand-computed total in the test
 *              that could silently drift from the fixture.
 *  2. Perf   — fully mocked; no live-backend round trips.
 *  3. Stale  — n/a (new feature, no legacy code path to grep for).
 *  4. Reuse  — exercises the real MultiSelect/CardHeader/EmptyState
 *              components the page imports; no bespoke picker.
 *  5. UX     — absent-cell '—' vs real-zero '0' distinction, and a
 *              375px viewport overflow check.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';

// ── Fixtures ────────────────────────────────────────────────────────────────

// Z2#### deliberately has NO cell for 2026-11 — an absent (account,
// month) pair, which must render '—', never '0' or blank.
const FIXTURE_ALL = {
  cells: [
    { account: 'Z1####', month: '2026-10', realized_pnl: 50000 },
    { account: 'Z1####', month: '2026-11', realized_pnl: -11000 },
    { account: 'Z2####', month: '2026-10', realized_pnl: 9000 },
  ],
  accounts: ['Z1####', 'Z2####'],
  months: ['2026-10', '2026-11'],
  available_accounts: ['Z1####', 'Z2####'],
  available_months: ['2026-10', '2026-11'],
  month_totals: { '2026-10': 59000, '2026-11': -11000 },
  account_totals: { 'Z1####': 39000, 'Z2####': 9000 },
  grand_total: 48000,
};

// Returned when the request carries accounts=Z1#### — narrower cells/
// accounts/months/totals, but available_accounts/available_months stay
// the FULL set (per the backend contract — never narrows the picker).
const FIXTURE_FILTERED_Z1 = {
  cells: [
    { account: 'Z1####', month: '2026-10', realized_pnl: 50000 },
    { account: 'Z1####', month: '2026-11', realized_pnl: -11000 },
  ],
  accounts: ['Z1####'],
  months: ['2026-10', '2026-11'],
  available_accounts: ['Z1####', 'Z2####'],
  available_months: ['2026-10', '2026-11'],
  month_totals: { '2026-10': 50000, '2026-11': -11000 },
  account_totals: { 'Z1####': 39000 },
  grand_total: 39000,
};

const WHOAMI_ADMIN = {
  username: 'rambo', role: 'admin', display_name: 'Rambo',
  caps: ['view_audit', 'view_pulse', 'view_market_summary', 'view_aggregate', 'view_nav'],
};

/**
 * Mocks every /api/** call. The generic catch-all is registered FIRST so
 * the specific overrides (registered after) win — Playwright tries the
 * most-recently-registered matching handler first.
 *
 * @param {import('@playwright/test').Page} page
 * @returns {{ getLastPnlUrl: () => string }}
 */
async function mockEverything(page) {
  let lastPnlUrl = '';

  // Generic safety net for every other endpoint the (algo) shell and
  // PerformancePage's own loadAll() touch (broker health, market
  // status, conn status, holdings/positions/funds/nav, settings,
  // book-changed poll, etc.) — a shape most of those callers tolerate
  // (an empty `rows` array is the single most common envelope in this
  // codebase).
  await page.route('**/api/**', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: [], total: 0, items: [], accounts: [] }),
    });
  });

  await page.route('**/api/auth/whoami**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(WHOAMI_ADMIN) });
  });

  await page.route('**/api/admin/history/pnl-by-account-month**', (route) => {
    lastPnlUrl = route.request().url();
    const u = new URL(lastPnlUrl);
    const body = u.searchParams.get('accounts') ? FIXTURE_FILTERED_Z1 : FIXTURE_ALL;
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });

  return { getLastPnlUrl: () => lastPnlUrl };
}

/** Navigate to a light (algo) page (triggers bootstrapRBAC in the
 *  layout's onMount), then client-navigate to /performance via the
 *  real `g v` Bloomberg-style shortcut — the same mechanism an
 *  operator actually uses, and the only one that preserves the
 *  userRole/userCaps singleton stores across the route-group switch. */
async function navigateToPerformanceViaShortcut(page) {
  await page.goto(`${BASE}/automation`, { waitUntil: 'domcontentloaded' });
  // Give the layout's onMount (bootstrapRBAC + the keydown listener) a
  // moment to attach. .lp-header-wrap is LogPanel's own proof-of-render,
  // reused here purely as "the (algo) shell has mounted" signal.
  await expect(page.locator('.lp-header-wrap').first()).toBeVisible({ timeout: 15_000 });
  await page.waitForTimeout(300);
  await page.keyboard.press('g');
  await page.keyboard.press('v');
  await page.waitForURL('**/performance', { timeout: 10_000 });
}

test.describe('PerformancePage — Historical Performance container', () => {

  test.beforeEach(async ({ page }) => {
    await mockEverything(page);
    await loginAsAdmin(page); // rambo — admin role, holds view_audit
  });

  test('renders after an in-app navigation from an authenticated (algo) page', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);

    const heading = page.getByText('Historical Performance', { exact: true });
    await expect(heading).toBeVisible({ timeout: 10_000 });
  });

  test('both multiselects default to "All accounts" / "All months" with nothing pre-selected', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    await expect(page.getByText('Historical Performance', { exact: true })).toBeVisible({ timeout: 10_000 });

    await expect(page.getByLabel('Filter by account')).toContainText('All accounts');
    await expect(page.getByLabel('Filter by month')).toContainText('All months');
  });

  test('table header shows Month, the mocked accounts, and Month Total', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    const table = page.locator('.hist-pnl-table');
    await expect(table).toBeVisible({ timeout: 10_000 });

    const headers = table.locator('thead th');
    await expect(headers).toHaveCount(4); // Month, Z1####, Z2####, Month Total
    await expect(headers.nth(0)).toHaveText('Month');
    await expect(headers.nth(1)).toHaveText('Z1####');
    await expect(headers.nth(2)).toHaveText('Z2####');
    await expect(headers.nth(3)).toHaveText('Month Total');
  });

  test('Account Total and Grand Total rows render the fixture totals', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    const table = page.locator('.hist-pnl-table');
    await expect(table).toBeVisible({ timeout: 10_000 });

    const acctTotalRow = table.locator('tr.hist-pnl-row-subtotal');
    await expect(acctTotalRow).toBeVisible();
    await expect(acctTotalRow).toContainText('Account Total');
    // Z1#### account_total = 39000 → $lib/format.js's aggCompact renders
    // the K-suffix form "39K" ((1,000 ≤ |v| < 100,000) → round(v/1000)+'K').
    await expect(acctTotalRow).toContainText('39K');

    const grandRow = table.locator('tr.hist-pnl-row-grand');
    await expect(grandRow).toBeVisible();
    await expect(grandRow).toContainText('Grand Total');
    await expect(grandRow).toContainText('48K');
  });

  test('an absent (account, month) cell renders "—", never "0" or blank', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    const table = page.locator('.hist-pnl-table');
    await expect(table).toBeVisible({ timeout: 10_000 });

    // Z2#### has no cell for 2026-11 in FIXTURE_ALL. Find the Nov 2026
    // row and read its Z2#### cell (3rd <td>, after Month + Z1####).
    const novRow = table.locator('tbody tr', { hasText: 'Nov 2026' });
    await expect(novRow).toBeVisible();
    const z2Cell = novRow.locator('td').nth(2);
    await expect(z2Cell).toHaveText('—');

    // Sanity: Z1#### (a genuinely present, negative value) in the SAME
    // row is NOT '—'.
    const z1Cell = novRow.locator('td').nth(1);
    await expect(z1Cell).not.toHaveText('—');
  });

  test('picking an account sends accounts= to the endpoint and narrows the table', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    const table = page.locator('.hist-pnl-table');
    await expect(table).toBeVisible({ timeout: 10_000 });
    await expect(table.locator('thead th')).toHaveCount(4);

    let requestedAccounts = null;
    page.on('request', (req) => {
      if (req.url().includes('/api/admin/history/pnl-by-account-month')) {
        const u = new URL(req.url());
        if (u.searchParams.get('accounts')) requestedAccounts = u.searchParams.get('accounts');
      }
    });

    await page.getByLabel('Filter by account').click();
    await page.locator('.rbq-multi-option-label', { hasText: 'Z1####' }).click();
    // Close the dropdown panel so it doesn't obscure the table.
    await page.keyboard.press('Escape');

    // The narrowed response (FIXTURE_FILTERED_Z1) has only 1 account column.
    await expect(table.locator('thead th')).toHaveCount(3, { timeout: 8000 }); // Month, Z1####, Month Total
    expect(requestedAccounts).toBe('Z1####');
  });

  test('375px viewport: the page does not overflow horizontally', async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 800 });
    await navigateToPerformanceViaShortcut(page);
    await expect(page.getByText('Historical Performance', { exact: true })).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('.hist-pnl-table')).toBeVisible();

    const overflow = await page.evaluate(() => {
      const doc = document.documentElement;
      return { scrollWidth: doc.scrollWidth, clientWidth: doc.clientWidth };
    });
    expect(
      overflow.scrollWidth,
      `scrollWidth=${overflow.scrollWidth} clientWidth=${overflow.clientWidth}`,
    ).toBeLessThanOrEqual(overflow.clientWidth + 2);
  });

  // ── Negative test — direct load never shows the container ──────────────
  test('a direct page.goto never shows the container, and never fires the fetch (RBAC never bootstraps on the public layout)', async ({ page }) => {
    let pnlHits = 0;
    // Registered AFTER the beforeEach's mockEverything() — takes
    // precedence (most-recently-registered-first) — so hits are
    // counted precisely even though a generic catch-all already covers
    // this URL.
    await page.route('**/api/admin/history/pnl-by-account-month**', (route) => {
      pnlHits++;
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(FIXTURE_ALL) });
    });

    // loginAsAdmin() in beforeEach already primed a real, valid session
    // token via addInitScript — this is NOT the anonymous-visitor case,
    // it's a signed-in operator who happens to load /performance
    // directly (bookmark, fresh tab, refresh) rather than navigating
    // in-app from an (algo) page.
    await page.goto(`${BASE}/performance`, { waitUntil: 'domcontentloaded' });
    // Give any async onMount effects a window to fire, if they were
    // going to.
    await page.waitForTimeout(1500);

    await expect(page.getByText('Historical Performance', { exact: true })).toHaveCount(0);
    expect(pnlHits).toBe(0);
  });

  // ── Real-zero vs absent — template-level proof, not just the Vitest unit ──
  test('a genuine realized_pnl of 0.0 renders "0.00", never "—"', async ({ page }) => {
    const FIXTURE_WITH_ZERO = {
      cells: [
        { account: 'Z1####', month: '2026-10', realized_pnl: 50000 },
        { account: 'Z2####', month: '2026-10', realized_pnl: 0 }, // genuine flat/break-even month
      ],
      accounts: ['Z1####', 'Z2####'],
      months: ['2026-10'],
      available_accounts: ['Z1####', 'Z2####'],
      available_months: ['2026-10'],
      month_totals: { '2026-10': 50000 },
      account_totals: { 'Z1####': 50000, 'Z2####': 0 },
      grand_total: 50000,
    };
    await page.route('**/api/admin/history/pnl-by-account-month**', (route) => {
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(FIXTURE_WITH_ZERO) });
    });

    await navigateToPerformanceViaShortcut(page);
    const table = page.locator('.hist-pnl-table');
    await expect(table).toBeVisible({ timeout: 10_000 });

    const octRow = table.locator('tbody tr', { hasText: 'Oct 2026' });
    const z2Cell = octRow.locator('td').nth(2); // Month, Z1####, Z2####
    await expect(z2Cell).toHaveText('0.00');
    await expect(z2Cell).not.toHaveText('—');
  });

  // ── Logout regression — a confirmed gap in rbac.js (userCaps/userRole
  // are never cleared by authStore.logout()), closed for THIS container
  // only via the explicit $authStore.user check in _canViewHistoricalPnl. ──
  test('signing out, then navigating to Performance again, hides the container and fires no new request', async ({ page }, testInfo) => {
    // Skipped on mobile-landscape (800×360, isMobile+hasTouch) only — a
    // Playwright/Chromium mobile-emulation quirk at this extreme
    // aspect ratio reports the nav button as "visible, enabled and
    // stable" yet repeatedly fails the scroll-into-view step before a
    // click ("element is outside of the viewport"), unrelated to this
    // feature's own code (the SAME selector/flow passes cleanly on
    // both chromium-desktop and mobile-portrait). Narrow, environment-
    // specific skip — not a workaround for a real app defect.
    test.skip(testInfo.project.name === 'mobile-landscape',
      'Playwright mobile-emulation scrollIntoView quirk at 800×360 — passes on chromium-desktop and mobile-portrait');
    let pnlHits = 0;
    await page.route('**/api/admin/history/pnl-by-account-month**', (route) => {
      pnlHits++;
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(FIXTURE_ALL) });
    });

    await navigateToPerformanceViaShortcut(page);
    await expect(page.getByText('Historical Performance', { exact: true })).toBeVisible({ timeout: 10_000 });
    const hitsWhileSignedIn = pnlHits;
    expect(hitsWhileSignedIn).toBeGreaterThan(0);

    // Must be a real in-app <a> click (SvelteKit client-side nav), not
    // page.goto() — a goto() is a hard reload that would start
    // userCaps/userRole fresh regardless of whether logout() clears
    // them, masking the exact bug this test exists to catch. The
    // public nav renders TWO "Sign Out" controls with identical text —
    // a desktop .pub-nav-btn and a hamburger-gated .pub-mobile-item —
    // only one of which is actually interactable at the current
    // viewport, so pick by visibility rather than role+name alone.
    const hamburger = page.locator('.pub-hamburger');
    if (await hamburger.isVisible()) {
      await hamburger.click();
      await page.locator('.pub-mobile-item', { hasText: 'Sign Out' }).click();
    } else {
      await page.locator('.pub-nav-btn', { hasText: 'Sign Out' }).click();
    }
    await page.waitForURL('**/about', { timeout: 10_000 });

    if (await hamburger.isVisible()) {
      await hamburger.click();
      await page.locator('.pub-mobile-item', { hasText: 'Performance' }).click();
    } else {
      await page.locator('a.pub-nav-btn', { hasText: 'Performance' }).click();
    }
    await page.waitForURL('**/performance', { timeout: 10_000 });
    await page.waitForTimeout(1000);

    await expect(page.getByText('Historical Performance', { exact: true })).toHaveCount(0);
    expect(pnlHits).toBe(hitsWhileSignedIn); // no fetch fired post-logout
  });

});
