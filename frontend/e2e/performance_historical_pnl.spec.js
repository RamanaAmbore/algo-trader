/**
 * performance_historical_pnl.spec.js — "Historical Performance" container
 * on the public /performance page (PerformancePage.svelte).
 *
 * Backend: GET /api/admin/history/pnl-by-account-month (see
 * backend/api/routes/history.py and backend/api/algo/pnl_history.py).
 * This spec mocks it deterministically via canned fixtures — the real
 * table is actively being backfilled on dev/prod right now, so asserting
 * against live data would be flaky.
 *
 * 2026-11-29 redesign — operator, verbatim: "the historical performance,
 * does not need monthly dropdown. you can remove it. you have columns,
 * account, month, gross commodity, net commodity, gross f&o, net f&o,
 * gross equity, net equity, total columns with values. the last row has
 * total row for the columns." This rewrites the spec for the new FLAT
 * table: one row per (account, month), 9 columns total (Account, Month,
 * 3×[Gross,Net] segment pairs, Total), one pinned grand-Total row. The
 * old account×month PIVOT (column-GROUPS per account), the Month
 * multiselect, the two-tier Account-Total/Grand-Total rows, and the
 * Cum. Gross/Cum. Net running-total columns are all gone.
 *
 * Still reused unchanged from the prior (2026-11-28) version of this
 * container: the SAME `makeGrid()` factory + `ag-theme-quartz {theme}`
 * class as this page's own "Breakdown" cards (positionsAllEl /
 * holdingsAllEl, `data-testid="positions-breakdown-grid"`) — per the
 * operator's "make it look like the Breakdown container ... reuse the
 * code" instruction — and the page-level shared `AccountMultiSelect`
 * (no container-local Account picker).
 *
 * Auth / RBAC note (2026-11-29 fix — operator: "whatever logic is
 * applied for other grids in public performance page for view, should
 * be applied to the new container... it is the same logic"). The
 * container previously required hasCap('view_audit', ...) against the
 * rbac.js singleton stores, which are populated ONLY by bootstrapRBAC()
 * — called exclusively from the (algo) layout's onMount, never from the
 * public (public) layout. The practical effect was that a direct
 * `page.goto('/performance')` never showed the container, even for a
 * genuinely logged-in admin — only a same-tab client-side navigation
 * FROM an (algo) page kept the singletons warm enough to pass. That gate
 * is now REMOVED entirely: `_canViewHistoricalPnl` is just
 * `showHistoricalPnl`, matching this page's own Breakdown grids
 * (positionsAllGrid/holdingsAllGrid — "always in the DOM, no {#if}
 * wrapper"). Backend: `GET /pnl-by-account-month` lost its own
 * `view_audit` guard the same day, for the same reason — see
 * `backend/tests/test_history_pnl_by_account_month.py::TestPnlByAccountMonthGuard`.
 * Masking is unaffected: the grid's Account column reuses the page's
 * shared `maskAccounts`-driven cellRenderer, same as every other grid,
 * and the underlying `BrokerPnlHistory.account` column is ALWAYS
 * already-masked at write time regardless of viewer, so there is
 * nothing to "unmask" on this specific grid for anyone. The old
 * via-SPA-shortcut path (`navigateToPerformanceViaShortcut`) still
 * works and most tests below still use it as a convenient, realistic
 * "signed in" setup — it is simply no longer the ONLY path, which the
 * direct-load tests near the end of this file now confirm.
 *
 * Every /api/** call is mocked (a generic catch-all registered FIRST,
 * then specific overrides registered after — Playwright tries the
 * MOST-RECENTLY-registered matching handler first) so the whole flow is
 * deterministic with no live backend dependency at all.
 *
 * Five quality dimensions (per project convention):
 *  1. SSOT   — grid headers/rows/the totals row all read from the ONE
 *              mocked response; no second hand-computed total in the
 *              test that could silently drift from the fixture. Border/
 *              zebra/totals-row/alignment assertions read the LIVE
 *              Breakdown grid's own computed style, never a literal.
 *  2. Perf   — fully mocked; no live-backend round trips.
 *  3. Stale  — every old pivot/column-group/Month-picker selector is
 *              gone; every selector below targets the new flat-grid
 *              DOM or the shared page-level account picker.
 *  4. Reuse  — exercises the real AccountMultiSelect/CardHeader/
 *              EmptyState components the page imports; no bespoke
 *              picker remains for Account or Month.
 *  5. UX     — absent-cell '—' vs real-zero '0' distinction, TOTAL-row
 *              decoration, Month-column left-alignment, numeric
 *              right-alignment, and a 375px viewport overflow check.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import * as fs from 'fs';
import * as path from 'path';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';

// ── Fixtures ────────────────────────────────────────────────────────────────

// Z1####'s 2026-10 row has real data in 2 of 3 segments (commodities +
// derivatives), summing to its combined `cells` Total (50000);
// derivatives has no synced Net yet (charges not synced). Z1####'s
// 2026-11 row is a single equity segment, fully net-confirmed. Z2####'s
// 2026-10 row has only an equity segment.
const FIXTURE_ALL = {
  cells: [
    { account: 'Z1####', month: '2026-10', realized_pnl: 50000 },
    { account: 'Z1####', month: '2026-11', realized_pnl: -11000 },
    { account: 'Z2####', month: '2026-10', realized_pnl: 9000 },
  ],
  segment_cells: [
    { account: 'Z1####', month: '2026-10', segment: 'commodities', realized_pnl: 30000 },
    { account: 'Z1####', month: '2026-10', segment: 'derivatives', realized_pnl: 20000 },
    { account: 'Z1####', month: '2026-11', segment: 'equity', realized_pnl: -11000 },
    { account: 'Z2####', month: '2026-10', segment: 'equity', realized_pnl: 9000 },
  ],
  segment_net_cells: [
    { account: 'Z1####', month: '2026-10', segment: 'commodities', realized_pnl: 28500 },
    // Z1#### October derivatives: deliberately NO net cell — charges
    // not yet synced for that one segment leaf.
    { account: 'Z1####', month: '2026-11', segment: 'equity', realized_pnl: -11500 },
    { account: 'Z2####', month: '2026-10', segment: 'equity', realized_pnl: 8700 },
  ],
};

// Returned when the request carries accounts=Z1#### — narrower cells,
// same shape otherwise.
const FIXTURE_FILTERED_Z1 = {
  cells: [
    { account: 'Z1####', month: '2026-10', realized_pnl: 50000 },
    { account: 'Z1####', month: '2026-11', realized_pnl: -11000 },
  ],
  segment_cells: [
    { account: 'Z1####', month: '2026-10', segment: 'commodities', realized_pnl: 30000 },
    { account: 'Z1####', month: '2026-10', segment: 'derivatives', realized_pnl: 20000 },
    { account: 'Z1####', month: '2026-11', segment: 'equity', realized_pnl: -11000 },
  ],
  segment_net_cells: [
    { account: 'Z1####', month: '2026-10', segment: 'commodities', realized_pnl: 28500 },
    { account: 'Z1####', month: '2026-11', segment: 'equity', realized_pnl: -11500 },
  ],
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
 */
async function mockEverything(page) {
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

  // Page-level AccountMultiSelect's own option list — PerformancePage
  // derives `accounts` (the picker's options) from rawPositions/
  // rawHoldings/rawFunds ROW-level `.account`, not `summary` (see
  // `applyData()`'s `allAccts` build). Two accounts matching the
  // historical fixtures above, so picking one of them in the SHARED
  // picker is meaningful here too.
  await page.route('**/api/positions**', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: [{ account: 'Z1####' }, { account: 'Z2####' }], summary: [] }),
    });
  });

  await page.route('**/api/admin/history/pnl-by-account-month**', (route) => {
    const u = new URL(route.request().url());
    const body = u.searchParams.get('accounts') ? FIXTURE_FILTERED_Z1 : FIXTURE_ALL;
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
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

/** The historical-performance grid's root element (ag-Grid mounts
 *  .ag-header-cell / .ag-row / .ag-cell inside it — no <table>). */
function histGrid(page) {
  return page.locator('[data-testid="hist-pnl-grid"]');
}

/** The reference "Breakdown" grid this container is styled to match —
 *  the Positions tab's own Breakdown card, visible by default
 *  (`activeTab` defaults to 'positions'). */
function referenceBreakdownGrid(page) {
  return page.locator('[data-testid="positions-breakdown-grid"]');
}

/** The Holdings tab's own "Breakdown" card — holdingsAllEl, the grid this
 *  file's height-cap fix (2026-11-29) targets. */
function holdingsBreakdownGrid(page) {
  return page.locator('[data-testid="holdings-breakdown-grid"]');
}

/** Switches the public page from its default Positions tab to Holdings
 *  (`.tabs-row`'s 2nd role="tab" button — same convention as
 *  public-performance-tabs.spec.js). */
async function switchToHoldingsTab(page) {
  await page.locator('.tabs-row').locator('button[role="tab"]').nth(1).click();
}

/** A deterministic N-row holdings fixture — unique tradingsymbol per row
 *  (getRowId keys on `${tradingsymbol}|${account}`) so ag-Grid renders N
 *  distinct rows, not N updates to one row. */
function makeHoldingsFixture(n) {
  return Array.from({ length: n }, (_, i) => ({
    tradingsymbol: `STOCK${String(i + 1).padStart(2, '0')}`,
    account: 'Z1####',
    quantity: 10,
    average_price: 100,
    close_price: 99,
    last_price: 101,
    day_change_val: 20,
    day_change_percentage: 2.02,
    pnl: 10,
    pnl_percentage: 1.0,
    inv_val: 1000,
    cur_val: 1010,
  }));
}

/** One specific cell, by its logical row id (`${account}|${month}`, or
 *  'TOTAL|' for the pinned Totals row) and its column id. The grid has
 *  NO pinned columns in the new flat design, so (unlike the old pivot)
 *  every logical row renders as exactly one `.ag-row` DOM element —
 *  no pinned-left/center split to worry about. */
function histCell(page, rowId, colId) {
  return histGrid(page).locator(`[row-id="${rowId}"] [col-id="${colId}"]`);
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

  test('has no Account picker or Month picker of its own', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    await expect(page.getByText('Historical Performance', { exact: true })).toBeVisible({ timeout: 10_000 });

    // The Month multiselect is gone entirely (2026-11-29 redesign).
    await expect(page.getByLabel('Filter by month')).toHaveCount(0);
    // The container's own former "Filter by account" picker is gone —
    // there is exactly one account picker on the page (the shared one).
    await expect(page.getByLabel('Filter by account')).toHaveCount(0);
    await expect(page.getByLabel('Filter by broker account')).toHaveCount(1);
    // No Segment picker either — segments render as grid COLUMNS.
    await expect(page.getByLabel('Filter by segment')).toHaveCount(0);
  });

  test('grid header shows exactly 9 flat columns: Account, Month, 3× Gross/Net segment pairs, Total', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    const grid = histGrid(page);
    await expect(grid).toBeVisible({ timeout: 10_000 });

    await expect(grid.locator('.ag-header-cell')).toHaveCount(9);
    // No column GROUPS at all — the flat design has none.
    await expect(grid.locator('.ag-header-group-cell')).toHaveCount(0);

    await expect(grid.locator('.ag-header-cell[col-id="account"]')).toContainText('Account');
    await expect(grid.locator('.ag-header-cell[col-id="month"]')).toContainText('Month');
    await expect(grid.locator('.ag-header-cell[col-id="commodities_gross"]')).toContainText('Gross Commodity');
    await expect(grid.locator('.ag-header-cell[col-id="commodities_net"]')).toContainText('Net Commodity');
    await expect(grid.locator('.ag-header-cell[col-id="derivatives_gross"]')).toContainText('Gross F&O');
    await expect(grid.locator('.ag-header-cell[col-id="derivatives_net"]')).toContainText('Net F&O');
    await expect(grid.locator('.ag-header-cell[col-id="equity_gross"]')).toContainText('Gross Equity');
    await expect(grid.locator('.ag-header-cell[col-id="equity_net"]')).toContainText('Net Equity');
    await expect(grid.locator('.ag-header-cell[col-id="total"]')).toContainText('Total');

    // Charges is deliberately never its own column.
    await expect(grid.locator('.ag-header-cell', { hasText: 'Charges' })).toHaveCount(0);
    // Neither are Cum. Gross / Cum. Net (removed in the flat redesign).
    await expect(grid.locator('.ag-header-cell', { hasText: 'Cum.' })).toHaveCount(0);
  });

  test('one row per (account, month) — masked account shown verbatim, Total reads the backend\'s own combined cell', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    await expect(histGrid(page)).toBeVisible({ timeout: 10_000 });

    // Z1#### October: Total = 50000 (the backend's combined `cells`
    // figure, never re-summed from the two segment cells by this spec).
    await expect(histCell(page, 'Z1####|2026-10', 'account')).toHaveText('Z1####');
    await expect(histCell(page, 'Z1####|2026-10', 'month')).toHaveText('Oct 2026');
    await expect(histCell(page, 'Z1####|2026-10', 'total')).toHaveText('50K');
    await expect(histCell(page, 'Z1####|2026-10', 'commodities_gross')).toHaveText('30K');
    await expect(histCell(page, 'Z1####|2026-10', 'derivatives_gross')).toHaveText('20K');
    // No equity segment this row → absent, '—'.
    await expect(histCell(page, 'Z1####|2026-10', 'equity_gross')).toHaveText('—');

    await expect(histCell(page, 'Z2####|2026-10', 'account')).toHaveText('Z2####');
    await expect(histCell(page, 'Z2####|2026-10', 'equity_gross')).toHaveText('9K');
  });

  test('per-segment Net: a synced segment shows a real value; an unsynced segment shows "—", independent of its own Gross', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    await expect(histGrid(page)).toBeVisible({ timeout: 10_000 });

    // Z1#### October: commodities has both Gross (30000) and Net
    // (28500) synced. aggCompact rounds to the nearest whole K for a
    // value under 100K — 28500 → 29K, not a literal "28.5K".
    await expect(histCell(page, 'Z1####|2026-10', 'commodities_net')).toHaveText('29K');
    // Z1#### October: derivatives HAS Gross (20000) synced but no Net
    // yet — must show '—', never silently equal Gross.
    await expect(histCell(page, 'Z1####|2026-10', 'derivatives_gross')).not.toHaveText('—');
    await expect(histCell(page, 'Z1####|2026-10', 'derivatives_net')).toHaveText('—');
  });

  test('an absent segment combination renders "—", never "0" or blank', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    await expect(histGrid(page)).toBeVisible({ timeout: 10_000 });

    // Z2#### October has no commodities/derivatives figures at all.
    await expect(histCell(page, 'Z2####|2026-10', 'commodities_gross')).toHaveText('—');
    await expect(histCell(page, 'Z2####|2026-10', 'derivatives_gross')).toHaveText('—');
    await expect(histCell(page, 'Z2####|2026-10', 'commodities_net')).toHaveText('—');
  });

  test('a genuine realized_pnl of 0.0 renders "0.00", never "—" — combined AND per-segment Gross AND Net', async ({ page }) => {
    const FIXTURE_WITH_ZERO = {
      cells: [
        { account: 'Z1####', month: '2026-10', realized_pnl: 50000 },
        { account: 'Z2####', month: '2026-10', realized_pnl: 0 }, // genuine flat/break-even month
      ],
      segment_cells: [
        { account: 'Z1####', month: '2026-10', segment: 'commodities', realized_pnl: 50000 },
        { account: 'Z2####', month: '2026-10', segment: 'equity', realized_pnl: 0 },
      ],
      segment_net_cells: [
        { account: 'Z2####', month: '2026-10', segment: 'equity', realized_pnl: 0 },
      ],
    };
    await page.route('**/api/admin/history/pnl-by-account-month**', (route) => {
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(FIXTURE_WITH_ZERO) });
    });

    await navigateToPerformanceViaShortcut(page);
    await expect(histGrid(page)).toBeVisible({ timeout: 10_000 });

    // agAggFmt → aggCompact → $lib/format.js's _decFmt for |v| < 1000 —
    // "0.00", 2 decimal places, the SAME convention every other
    // agAggFmt-formatted cell in the app renders a real zero with.
    await expect(histCell(page, 'Z2####|2026-10', 'total')).toHaveText('0.00');
    await expect(histCell(page, 'Z2####|2026-10', 'total')).not.toHaveText('—');
    await expect(histCell(page, 'Z2####|2026-10', 'equity_gross')).toHaveText('0.00');
    await expect(histCell(page, 'Z2####|2026-10', 'equity_net')).toHaveText('0.00');
  });

  // ── MTD (month-to-date) row (2026-12-03) ────────────────────────────────
  //
  // The current calendar month's row is relabeled "MTD" in the Month
  // column and sorts last for its own account — see
  // historicalPnlByMonth.js:buildFlatRows' `isMtd` flag and
  // PerformancePage.svelte's `_histGetRowClass`/Month valueFormatter.
  // Computed from the real wall clock (IST) rather than hardcoded, so
  // this spec never breaks at a month/year boundary. Each test below
  // registers its OWN route override (not an edit to the shared
  // FIXTURE_ALL, which several other tests above depend on for exact
  // row counts and totals).
  test.describe('MTD row', () => {
    /** @returns {string} 'YYYY-MM', the real current month in IST. */
    function currentIstMonth() {
      return new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Kolkata', year: 'numeric', month: '2-digit', day: '2-digit' })
        .format(new Date())
        .slice(0, 7);
    }
    /** @returns {string} 'YYYY-MM', the calendar month immediately before `currentIstMonth()`. */
    function previousIstMonth() {
      const [y, m] = currentIstMonth().split('-').map(Number);
      const firstOfCurrentUtc = new Date(Date.UTC(y, m - 1, 1));
      const lastDayOfPrevUtc = new Date(firstOfCurrentUtc.getTime() - 24 * 60 * 60 * 1000);
      return `${lastDayOfPrevUtc.getUTCFullYear()}-${String(lastDayOfPrevUtc.getUTCMonth() + 1).padStart(2, '0')}`;
    }

    const CUR = currentIstMonth();
    const PREV = previousIstMonth();

    /** Mirrors historicalPnlByMonth.js's `formatMonthLabel()` ('YYYY-MM'
     *  -> 'Mon YYYY') — duplicated locally rather than importing the
     *  frontend module directly into this Playwright test file, which
     *  has no precedent elsewhere in this e2e suite. */
    function formatMonthLabelForTest(monthKey) {
      const names = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
      const [y, m] = monthKey.split('-');
      return `${names[Number(m) - 1]} ${y}`;
    }

    // Z1#### has both a completed-month row and a current-month row.
    // Z2#### has ONLY a completed-month row — no current-month data has
    // synced yet for it, so it must get no MTD row at all.
    const FIXTURE_MTD = {
      cells: [
        { account: 'Z1####', month: PREV, realized_pnl: 50000 },
        { account: 'Z1####', month: CUR,  realized_pnl: 12000 },
        { account: 'Z2####', month: PREV, realized_pnl: 9000 },
      ],
      segment_cells: [], segment_net_cells: [],
    };

    test.beforeEach(async ({ page }) => {
      await page.route('**/api/admin/history/pnl-by-account-month**', (route) => {
        route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(FIXTURE_MTD) });
      });
    });

    test('the current month\'s row shows "MTD", not its month name/number', async ({ page }) => {
      await navigateToPerformanceViaShortcut(page);
      await expect(histGrid(page)).toBeVisible({ timeout: 10_000 });

      await expect(histCell(page, `Z1####|${CUR}`, 'month')).toHaveText('MTD');
      // The row's own real data is untouched — total still renders.
      await expect(histCell(page, `Z1####|${CUR}`, 'total')).toHaveText('12K');
    });

    test('a historical (prior) month\'s row is unaffected — still shows its real month label', async ({ page }) => {
      await navigateToPerformanceViaShortcut(page);
      await expect(histGrid(page)).toBeVisible({ timeout: 10_000 });

      await expect(histCell(page, `Z1####|${PREV}`, 'month')).toHaveText(formatMonthLabelForTest(PREV));
      await expect(histCell(page, `Z1####|${PREV}`, 'month')).not.toHaveText('MTD');
    });

    test('an account with no current-month data shows no MTD row — not a zero row', async ({ page }) => {
      await navigateToPerformanceViaShortcut(page);
      await expect(histGrid(page)).toBeVisible({ timeout: 10_000 });

      // Z2#### has exactly one row (its PREV-month row) — no second,
      // fabricated current-month row of any kind. Scoped to
      // .ag-center-cols-container so the pinned-left mirror of the same
      // logical row isn't double-counted.
      await expect(
        histGrid(page).locator('.ag-center-cols-container [row-id^="Z2####|"]')
      ).toHaveCount(1);
      await expect(histGrid(page).locator('[row-id^="Z2####|"] [col-id="month"]')).not.toHaveText('MTD');
    });

    test('the MTD row is the LAST row for its account, even though the backend returned it before the historical row', async ({ page }) => {
      // Deliberately out-of-order cells — PREV after CUR in the response
      // — to prove the ordering comes from the sort, not response order.
      await page.route('**/api/admin/history/pnl-by-account-month**', (route) => {
        route.fulfill({
          status: 200, contentType: 'application/json',
          body: JSON.stringify({
            cells: [
              { account: 'Z1####', month: CUR,  realized_pnl: 12000 },
              { account: 'Z1####', month: PREV, realized_pnl: 50000 },
            ],
            segment_cells: [], segment_net_cells: [],
          }),
        });
      });
      await navigateToPerformanceViaShortcut(page);
      const grid = histGrid(page);
      await expect(grid).toBeVisible({ timeout: 10_000 });

      // Both Account and Month are pinned left (pinColumnsThrough(...,
      // 'month')), so the Month cell lives in .ag-pinned-left-cols-container,
      // not the center section — read ordering from there, by row-index.
      const order = await grid.locator('.ag-pinned-left-cols-container .ag-row[row-index]:not(.totals-row)')
        .evaluateAll((rows) => rows
          .sort((a, b) => Number(a.getAttribute('row-index')) - Number(b.getAttribute('row-index')))
          .map((r) => r.querySelector('[col-id="month"]')?.textContent));

      expect(order[order.length - 1]).toBe('MTD');
      expect(order.slice(0, -1)).not.toContain('MTD');
    });

    test('the MTD row gets the lighter hist-mtd-row decoration, not the bold totals-row treatment', async ({ page }) => {
      await navigateToPerformanceViaShortcut(page);
      const grid = histGrid(page);
      await expect(grid).toBeVisible({ timeout: 10_000 });

      const mtdRow = grid.locator(`.ag-center-cols-container [row-id="Z1####|${CUR}"]`);
      await expect(mtdRow).toHaveClass(/hist-mtd-row/);
      await expect(mtdRow).not.toHaveClass(/totals-row/);

      const histRow = grid.locator(`.ag-center-cols-container [row-id="Z1####|${PREV}"]`);
      await expect(histRow).not.toHaveClass(/hist-mtd-row/);
    });
  });

  test('picking an account in the SHARED page-level picker sends accounts= and narrows the grid', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    const grid = histGrid(page);
    await expect(grid).toBeVisible({ timeout: 10_000 });
    // All 3 rows present before filtering. Scoped to the center-cols
    // container: the grid's Account column is now pinned left
    // (2026-11-29), so ag-Grid renders each logical row as TWO `.ag-row`
    // DOM elements (one per pinned-left/center section, sharing the row
    // index) — a bare `.ag-row` locator would double-count every row.
    await expect(grid.locator('.ag-center-cols-container .ag-row:not(.totals-row)')).toHaveCount(3);

    let requestedAccounts = null;
    page.on('request', (req) => {
      if (req.url().includes('/api/admin/history/pnl-by-account-month')) {
        const u = new URL(req.url());
        if (u.searchParams.get('accounts')) requestedAccounts = u.searchParams.get('accounts');
      }
    });

    // The shared top-level picker, NOT a container-local one — this is
    // the whole point of the unification.
    await page.getByLabel('Filter by broker account').click();
    await page.locator('.rbq-multi-option-label', { hasText: 'Z1####' }).click();
    // Close the dropdown panel so it doesn't obscure the grid.
    await page.keyboard.press('Escape');

    // FIXTURE_FILTERED_Z1 has only Z1####'s 2 rows.
    await expect(grid.locator('.ag-center-cols-container .ag-row:not(.totals-row)')).toHaveCount(2, { timeout: 8000 });
    expect(requestedAccounts).toBe('Z1####');
  });

  // ── "Reuse the code" — cell decoration, borders, alignment match the
  // real Breakdown grid, by computed style, not a hardcoded literal. ──
  test('outer border and odd-row zebra background match the Breakdown grid', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    const grid = histGrid(page);
    const reference = referenceBreakdownGrid(page);
    await expect(grid).toBeVisible({ timeout: 10_000 });
    await expect(reference).toBeVisible({ timeout: 10_000 });

    const [gridBorder, refBorder] = await Promise.all([
      grid.evaluate((el) => getComputedStyle(el).borderTop),
      reference.evaluate((el) => getComputedStyle(el).borderTop),
    ]);
    expect(gridBorder).toBe(refBorder);

    const [gridRadius, refRadius] = await Promise.all([
      grid.evaluate((el) => getComputedStyle(el).borderRadius),
      reference.evaluate((el) => getComputedStyle(el).borderRadius),
    ]);
    expect(gridRadius).toBe(refRadius);

    // Zebra striping — the odd-row background var comes through the
    // SHARED `.ag-theme-ramboq` theme block (cream #f5f2eb), not the
    // dark `--grid-row-alt-bg` token (that token is canonical only
    // inside `.ag-theme-algo` — this page never mounts that theme).
    // Comparing to the live reference grid's own odd row proves the
    // two agree, regardless of which literal backs it.
    const oddRowSelector = '.ag-row-odd';
    const [gridOdd, refOdd] = await Promise.all([
      grid.locator(oddRowSelector).first().evaluate((el) => getComputedStyle(el).backgroundColor),
      reference.locator(oddRowSelector).first().evaluate((el) => getComputedStyle(el).backgroundColor),
    ]);
    expect(gridOdd).toBe(refOdd);
  });

  // ── Operator follow-up (2026-11-29, same day) — "increase account and
  // month columns width by 30% and have same background color as
  // position breakdown symbol" ──────────────────────────────────────────
  test('Account and Month cells share the exact background color of the Positions Breakdown grid\'s pinned Symbol column', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    const grid = histGrid(page);
    const reference = referenceBreakdownGrid(page);
    await expect(grid).toBeVisible({ timeout: 10_000 });
    await expect(reference).toBeVisible({ timeout: 10_000 });

    const refSymBg = await reference
      .locator('.ag-header-cell[col-id="tradingsymbol"]')
      .first()
      .evaluate((el) => getComputedStyle(el).backgroundColor);

    const [acctBg, monthBg] = await Promise.all([
      grid.locator('.ag-header-cell[col-id="account"]').evaluate((el) => getComputedStyle(el).backgroundColor),
      grid.locator('.ag-header-cell[col-id="month"]').evaluate((el) => getComputedStyle(el).backgroundColor),
    ]);
    expect(acctBg).toBe(refSymBg);
    expect(monthBg).toBe(refSymBg);
  });

  test('Account and Month columns are 30% wider than their prior 50/55 width', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    const grid = histGrid(page);
    await expect(grid).toBeVisible({ timeout: 10_000 });

    const [acctBox, monthBox] = await Promise.all([
      grid.locator('.ag-header-cell[col-id="account"]').boundingBox(),
      grid.locator('.ag-header-cell[col-id="month"]').boundingBox(),
    ]);
    // 50 * 1.3 = 65, 55 * 1.3 = 71.5 (->72) — a generous +/-6px tolerance
    // absorbs border-box rounding without masking a reversion to the
    // prior 50/55 (or anything close to it).
    expect(acctBox.width, `account width=${acctBox.width}`).toBeGreaterThan(59);
    expect(acctBox.width, `account width=${acctBox.width}`).toBeLessThan(71);
    expect(monthBox.width, `month width=${monthBox.width}`).toBeGreaterThan(66);
    expect(monthBox.width, `month width=${monthBox.width}`).toBeLessThan(78);
  });

  test('TOTAL-row background differs from a regular row, same as the Breakdown grid; account cell reads TOTAL', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    const grid = histGrid(page);
    await expect(grid).toBeVisible({ timeout: 10_000 });

    const totalRow = grid.locator('.ag-row.totals-row').first();
    const bodyRow = grid.locator('.ag-row:not(.totals-row)').first();
    const [totalBg, bodyBg] = await Promise.all([
      totalRow.evaluate((el) => getComputedStyle(el).backgroundColor),
      bodyRow.evaluate((el) => getComputedStyle(el).backgroundColor),
    ]);
    expect(totalBg).not.toBe(bodyBg);

    // Pinned-bottom — not subject to the Search box's quickFilterText
    // (same "always visible" contract the old hand-rolled table had).
    await expect(totalRow).toHaveClass(/ag-row-pinned/);
    // Uppercase comes from the shared `.ag-row.totals-row` CSS
    // (text-transform), not from the label text itself.
    await expect(totalRow).toHaveCSS('text-transform', 'uppercase');
    await expect(totalRow).toHaveCSS('font-weight', '700');

    await expect(histCell(page, 'TOTAL|', 'account')).toHaveText('TOTAL');
    await expect(histCell(page, 'TOTAL|', 'month')).toHaveText('');
  });

  test('Total row sums Gross across every row (combined Total + each segment Gross), partial-sum', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    await expect(histGrid(page)).toBeVisible({ timeout: 10_000 });

    // total: 50000 - 11000 + 9000 = 48000.
    await expect(histCell(page, 'TOTAL|', 'total')).toHaveText('48K');
    // commodities_gross: only Z1#### October contributes = 30000.
    await expect(histCell(page, 'TOTAL|', 'commodities_gross')).toHaveText('30K');
    // derivatives_gross: only Z1#### October contributes = 20000.
    await expect(histCell(page, 'TOTAL|', 'derivatives_gross')).toHaveText('20K');
    // equity_gross: Z1#### November (-11000) + Z2#### October (9000) = -2000.
    await expect(histCell(page, 'TOTAL|', 'equity_gross')).toHaveText('-2K');
  });

  test('Total row Net per segment: all-or-nothing — confirmed only when every Gross contributor also has Net', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    await expect(histGrid(page)).toBeVisible({ timeout: 10_000 });

    // commodities: only Z1#### October contributes Gross, and it HAS a
    // synced Net (28500) — fully confirmed. aggCompact rounds to the
    // nearest whole K under 100K: 28500 → 29K.
    await expect(histCell(page, 'TOTAL|', 'commodities_net')).toHaveText('29K');
    // derivatives: Z1#### October contributes Gross but has NO synced
    // Net — the segment total must be unconfirmed, '—', never silently
    // equal to Gross and never a partial/wrong number.
    await expect(histCell(page, 'TOTAL|', 'derivatives_net')).toHaveText('—');
    // equity: Z1#### November (-11500) and Z2#### October (8700) BOTH
    // have synced Net → fully confirmed sum = -2800 → rounds to -3K.
    await expect(histCell(page, 'TOTAL|', 'equity_net')).toHaveText('-3K');
  });

  test('Month column is left-aligned; numeric columns are right-aligned, matching this grid\'s own numeric convention', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    await expect(histGrid(page)).toBeVisible({ timeout: 10_000 });

    // No `type:'numericColumn'`/cellClass on Month — it falls through to
    // ag-Grid's own default (no text-align override), which Chrome
    // resolves to the logical default 'start' (== left for this LTR
    // app) — same default every other non-numeric identity column in
    // the app renders with.
    await expect(histCell(page, 'Z1####|2026-10', 'month')).toHaveCSS('text-align', 'start');

    // Gross/Net/Total columns carry `type:'numericColumn'`, which
    // ag-Grid's built-in `.ag-right-aligned-cell` class renders with an
    // explicit `text-align: right !important` (app.css) — the SAME
    // class every numeric column in the Breakdown grids uses.
    await expect(histCell(page, 'Z1####|2026-10', 'total')).toHaveCSS('text-align', 'right');
  });

  test('375px viewport: the page does not overflow horizontally', async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 800 });
    await navigateToPerformanceViaShortcut(page);
    await expect(page.getByText('Historical Performance', { exact: true })).toBeVisible({ timeout: 10_000 });
    await expect(histGrid(page)).toBeVisible();

    const overflow = await page.evaluate(() => {
      const doc = document.documentElement;
      return { scrollWidth: doc.scrollWidth, clientWidth: doc.clientWidth };
    });
    expect(
      overflow.scrollWidth,
      `scrollWidth=${overflow.scrollWidth} clientWidth=${overflow.clientWidth}`,
    ).toBeLessThanOrEqual(overflow.clientWidth + 2);
  });

  // ── Fixed 2026-11-29 — direct load now shows the container ───────────
  test('a direct page.goto DOES show the container and fires the fetch, same as the Breakdown grids', async ({ page }) => {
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
    // token via addInitScript — a signed-in operator who loads
    // /performance directly (bookmark, fresh tab, refresh) rather than
    // navigating in-app from an (algo) page. Before the 2026-11-29 fix
    // this never showed the container at all; it now must, exactly
    // like positionsAllGrid/holdingsAllGrid already do on this same load.
    await page.goto(`${BASE}/performance`, { waitUntil: 'domcontentloaded' });

    await expect(page.getByText('Historical Performance', { exact: true })).toBeVisible({ timeout: 10_000 });
    await expect(histGrid(page)).toBeVisible({ timeout: 10_000 });
    expect(pnlHits).toBeGreaterThan(0);
  });

  test('a direct, never-authenticated page.goto (true anonymous/demo visitor) ALSO shows the container', async ({ page }) => {
    // Overrides the outer beforeEach's loginAsAdmin() for this one test
    // only — a genuinely anonymous visitor, no session token at all.
    // The backend route carries no view_audit guard any more and the
    // underlying BrokerPnlHistory.account column is always pre-masked,
    // so there is nothing for an anonymous caller to be denied.
    let pnlHits = 0;
    await page.route('**/api/admin/history/pnl-by-account-month**', (route) => {
      pnlHits++;
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(FIXTURE_ALL) });
    });
    await page.context().clearCookies();
    await page.goto(`${BASE}/performance`, { waitUntil: 'domcontentloaded' });

    await expect(page.getByText('Historical Performance', { exact: true })).toBeVisible({ timeout: 10_000 });
    expect(pnlHits).toBeGreaterThan(0);
    // The fixture's own masked account strings ('Z1####' etc.) render
    // verbatim — same value an admin viewer sees for this specific
    // grid, because the source data has no raw form to unmask.
    await expect(histCell(page, 'Z1####|2026-10', 'account')).toHaveText('Z1####');
  });

  // ── Logout no longer hides the container — it follows the same rule
  // as every other grid on the page (always rendered once mounted). ──
  test('signing out, then navigating to Performance again, keeps the container visible and keeps fetching', async ({ page }) => {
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

    // Still visible and still fetching — the container no longer
    // depends on auth state at all, same as positionsAllGrid/
    // holdingsAllGrid, which also never hide on logout. This also
    // means the pre-2026-11-29 "stale rbac.js singleton after
    // logout" gap this test used to guard against is moot: there is
    // no cap check left for it to corrupt.
    await expect(page.getByText('Historical Performance', { exact: true })).toBeVisible({ timeout: 10_000 });
    await expect(histGrid(page)).toBeVisible({ timeout: 10_000 });
    expect(pnlHits).toBeGreaterThan(hitsWhileSignedIn);
  });

});

// ── Audit fix (2026-11-29, P1) — pinned TOTAL row filter-blindness ───────
//
// The Historical grid's pinned TOTAL row (built from `_histTotalsRow`)
// was set once per data refresh and never re-applied on a filter change,
// so typing into the card's own Search box narrowed the body rows while
// the TOTAL row kept showing the UNFILTERED grand total — the exact same
// bug class the Breakdown grids (holdingsAllGrid/positionsAllGrid) already
// fixed via `_applyPinnedTotal()` + a grid-level `onFilterChanged`
// listener (see day_pnl_market_pulse_pinned_rows.spec.js's own "static
// SSOT guard" block for the precedent and its rationale). The two Summary
// grids (holdingsSummaryGrid/positionsSummaryGrid) had the identical gap
// — invisible only because `showGridControls=false` on the public
// /performance mount hides their own Search box, not because the
// underlying wiring was correct.
//
// `showGridControls={false}` on the ONLY mount point
// (src/routes/(public)/performance/+page.svelte) means a live
// UI-driven filter test for all three grids would skip vacuously —
// the Historical card's own Search box is ALSO now gated on
// `showGridControls` (see the "control visibility matches siblings"
// fix below), not hardcoded visible any more (same constraint
// documented in day_pnl_market_pulse_pinned_rows.spec.js). This is a
// static source-code guard instead, following that exact precedent,
// extended to all three grids this fix touches.
test.describe('PerformancePage — Summary + Historical pinned TOTAL row wiring (static SSOT guard)', () => {
  const PERF_SRC = fs.readFileSync(
    path.resolve(process.cwd(), 'src/lib/PerformancePage.svelte'),
    'utf-8'
  );

  test('holdingsSummaryGrid registers onFilterChanged -> _applyPinnedTotal', () => {
    expect(PERF_SRC).toMatch(
      /holdingsSummaryGrid\s*=\s*makeGrid\([\s\S]{0,300}?onFilterChanged:\s*\(\)\s*=>\s*_applyPinnedTotal\(holdingsSummaryGrid,\s*_lastHoldingsSummaryTotal\)/
    );
  });

  test('positionsSummaryGrid registers onFilterChanged -> _applyPinnedTotal', () => {
    expect(PERF_SRC).toMatch(
      /positionsSummaryGrid\s*=\s*makeGrid\([\s\S]{0,300}?onFilterChanged:\s*\(\)\s*=>\s*_applyPinnedTotal\(positionsSummaryGrid,\s*_lastPositionsSummaryTotal\)/
    );
  });

  test('histPnlGrid (Historical) registers onFilterChanged -> _applyPinnedTotal', () => {
    expect(PERF_SRC).toMatch(
      /histPnlGrid\s*=\s*makeGrid\([\s\S]{0,2000}?onFilterChanged:\s*\(\)\s*=>\s*_applyPinnedTotal\(histPnlGrid,\s*_histPinnedRows\)/
    );
  });

  test('applyAccountFilter() routes both Summary totals through _applyPinnedTotal, never a direct setGridOption bypass', () => {
    expect(PERF_SRC).toMatch(/_applyPinnedTotal\(holdingsSummaryGrid,\s*_lastHoldingsSummaryTotal\)/);
    expect(PERF_SRC).toMatch(/_applyPinnedTotal\(positionsSummaryGrid,\s*_lastPositionsSummaryTotal\)/);
    expect(PERF_SRC).not.toMatch(/holdingsSummaryGrid\.setGridOption\('pinnedBottomRowData'/);
    expect(PERF_SRC).not.toMatch(/positionsSummaryGrid\.setGridOption\('pinnedBottomRowData'/);
  });

  test('the Historical data-refresh effect routes through _applyPinnedTotal, never a direct setGridOption bypass', () => {
    expect(PERF_SRC).toMatch(/_applyPinnedTotal\(histPnlGrid,\s*_histPinnedRows\)/);
    expect(PERF_SRC).not.toMatch(/histPnlGrid\.setGridOption\('pinnedBottomRowData'/);
  });
});

// ── Audit fix (2026-11-29, P2) — Historical card control visibility now
// matches every sibling card ────────────────────────────────────────────
//
// The Historical card hardcoded `showControls={true}` on its CardHeader
// while every other card on this page (both Summary cards, both
// Breakdown cards) reads `showControls={showGridControls}` — `false` on
// the public /performance mount. That made Historical the only card an
// anonymous visitor could Search, Fullscreen, or CSV-export. Fixed by
// reading `showGridControls` like its siblings.
test.describe('PerformancePage — Historical card control visibility matches siblings', () => {
  test.beforeEach(async ({ page }) => {
    await mockEverything(page);
    await loginAsAdmin(page);
  });

  test('on the public page, Historical has no Search/Fullscreen/Download controls, same as Summary and Breakdown', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    await expect(page.getByText('Historical Performance', { exact: true })).toBeVisible({ timeout: 10_000 });
    await expect(histGrid(page)).toBeVisible({ timeout: 10_000 });

    // Historical's own controls — must be absent now, like every sibling.
    await expect(page.getByLabel('Toggle Historical Performance symbol filter')).toHaveCount(0);
    await expect(page.getByLabel('Download Historical Performance as CSV')).toHaveCount(0);
    await expect(page.getByLabel('Expand Historical Performance to fullscreen')).toHaveCount(0);

    // Siblings already hide theirs — confirms "matches siblings", not a
    // coincidence of this one card's own markup.
    await expect(page.getByLabel('Toggle Positions symbol filter')).toHaveCount(0);
    await expect(page.getByLabel('Download Positions as CSV')).toHaveCount(0);
    await expect(page.getByLabel('Toggle Positions Summary symbol filter')).toHaveCount(0);
    await expect(page.getByLabel('Download Positions Summary as CSV')).toHaveCount(0);
  });

  test('static guard: the Historical CardHeader reads showGridControls, not a hardcoded true', () => {
    const PERF_SRC = fs.readFileSync(
      path.resolve(process.cwd(), 'src/lib/PerformancePage.svelte'),
      'utf-8'
    );
    // Scoped to the Historical Performance CardHeader block specifically
    // (title="Historical Performance" ... showControls=...), not just
    // "showControls appears somewhere in the file".
    expect(PERF_SRC).toMatch(
      /title="Historical Performance"[\s\S]{0,300}?showControls=\{showGridControls\}/
    );
    expect(PERF_SRC).not.toMatch(/showControls=\{true\}/);
  });
});

// ── Audit fix (2026-11-29, P2) — CSV export shape consistency ───────────
//
// Historical's onDownload previously passed a `processCellCallback`
// that exported RAW numbers (blank for an absent cell), while every
// sibling export on this page (Summary ×2, Breakdown ×2) exports through
// ag-Grid's default behaviour — each column's own `valueFormatter`
// (agAggFmt/aggFmtGrid — formatted strings like "1.23L", "—" for an
// absent value). Fixed by dropping the callback so Historical's export
// uses the same convention. Because the Download button is hidden on
// this page for every card (`showGridControls=false`, see the control-
// visibility fix above), this is a static source-code guard rather than
// a live download-and-read-the-file test — same constraint, same
// precedent (day_pnl_market_pulse_pinned_rows.spec.js) as the other
// static guards in this file.
test.describe('PerformancePage — CSV export shape consistency (static SSOT guard)', () => {
  const PERF_SRC = fs.readFileSync(
    path.resolve(process.cwd(), 'src/lib/PerformancePage.svelte'),
    'utf-8'
  );

  test('Historical export no longer forces raw numbers via processCellCallback', () => {
    // Matches the functional option key (`processCellCallback:`), not a
    // code-comment mention of the word explaining why it was removed.
    expect(PERF_SRC).not.toMatch(/processCellCallback\s*:/);
  });

  test('Historical, Summary ×2, and Breakdown ×2 all export via a bare exportDataAsCsv call (fileName only, no processCellCallback)', () => {
    // `[\s\S]{0,800}?` tolerates an explanatory comment between the
    // `exportDataAsCsv({` open-brace and the `fileName:` line (Historical
    // carries one; the Summary/Breakdown calls don't) — the point of this
    // guard is "no processCellCallback anywhere in this call", not exact
    // byte-adjacency.
    const exportCalls = [
      { grid: 'histPnlGrid',          file: 'historical-performance\\.csv' },
      { grid: 'positionsSummaryGrid', file: 'positions-summary\\.csv' },
      { grid: 'holdingsSummaryGrid',  file: 'holdings-summary\\.csv' },
      { grid: 'positionsAllGrid',     file: 'positions\\.csv' },
      { grid: 'holdingsAllGrid',      file: 'holdings\\.csv' },
    ];
    for (const { grid, file } of exportCalls) {
      const re = new RegExp(
        `${grid}\\?\\.exportDataAsCsv\\(\\{[\\s\\S]{0,800}?fileName:\\s*'${file}'`
      );
      const m = PERF_SRC.match(re);
      expect(m, `${grid}'s exportDataAsCsv call not found in the expected shape`).not.toBeNull();
      expect(m[0], `${grid}'s export must not carry processCellCallback`).not.toMatch(/processCellCallback\s*:/);
    }
  });
});

// ── Cross-grid Account/Symbol column-width consistency (2026-11-29) ───────
// Operator: "make symbol, account, underlying column widths across all
// grids in public pages... same column or similar columns across multiple
// grids should have similar widths." Scope: public-page grids only — this
// page (PerformancePage.svelte) is the ONLY public-route surface that
// mounts an ag-Grid (verified via a repo-wide grep of (public)/ + the
// app.css note at ~L870 confirming no (algo) route ever mounts
// PerformancePage). There is no "Underlying" column anywhere on this
// page's 7 grids.
//
// Canonical values chosen: Account = width 65 / minWidth 56 (propagates
// the Historical Performance grid's own just-set, deliberate, twice-named
// operator width — the most recently and explicitly chosen value on this
// page — to the other 6 grids' Account columns, rather than reverting it
// back to the older, more common 76). Symbol = width 186 (the Positions
// Breakdown grid's own public-page value, since enableOptionsLink is
// always false here; widened the Holdings Breakdown grid's Symbol column
// UP to match it, never narrowed Positions — F&O tickers need the room).
//
// Two of the Account columns (Holdings Breakdown's and Positions
// Breakdown's own TRAILING, unpinned Account column) are governed by
// `defaultColDef`'s shared `flex: 1`, so their RENDERED pixel width is
// stretched to fill each grid's own leftover row space and will never
// equal the pinned columns' fixed 65px — this is pre-existing flex
// layout behavior, unrelated to this fix, and is asserted explicitly
// below so a future change doesn't mistake it for a regression.
test.describe('PerformancePage — public-page Account/Symbol column-width consistency', () => {
  test('every PINNED Account column config is width:65/minWidth:56 (static SSOT guard)', () => {
    const src = fs.readFileSync(path.resolve(process.cwd(), 'src/lib/PerformancePage.svelte'), 'utf-8');
    const acctMatches = [...src.matchAll(/field:\s*'account',\s*headerName:\s*'Account'[^}]*?width:\s*(\d+)[^}]*?minWidth:\s*(\d+)/gs)];
    // 7 grids on this page carry an 'account' column: NAV, Funds, Holdings
    // Summary, Positions Summary, Holdings Breakdown (trailing), Positions
    // Breakdown (trailing), Historical Performance.
    expect(acctMatches.length).toBe(7);
    for (const m of acctMatches) {
      expect(m[1], `width=${m[1]}`).toBe('65');
      expect(m[2], `minWidth=${m[2]}`).toBe('56');
    }
  });

  test('every Symbol/tradingsymbol column resolves to 186 on the public page (static SSOT guard)', () => {
    const src = fs.readFileSync(path.resolve(process.cwd(), 'src/lib/PerformancePage.svelte'), 'utf-8');
    // Holdings Breakdown's own literal width.
    expect(src).toMatch(/field: 'tradingsymbol',\s*headerName: 'Symbol',\s*width: 186,\s*pinned: 'left'/);
    // Positions Breakdown's ternary — false branch (enableOptionsLink
    // default) is the public-page-effective value and must also be 186.
    expect(src).toMatch(/field: 'tradingsymbol', headerName: 'Symbol', width: enableOptionsLink \? 205 : 186/);
  });

  test('rendered: NAV, Funds, Holdings Summary, Positions Summary and Historical Account headers are all the same pixel width', async ({ page }) => {
    await mockEverything(page);
    await navigateToPerformanceViaShortcut(page);

    // Default view: Positions tab + NAV sub-tab.
    const posSummaryAcct = page.locator('section').nth(0).locator('.ag-header-cell[col-id="account"]');
    await expect(posSummaryAcct).toBeVisible({ timeout: 10_000 });
    const posSummaryBox = await posSummaryAcct.boundingBox();

    // `:not(.hidden)` picks whichever of navEl/fundsEl is the currently
    // VISIBLE sibling (Svelte's `class:hidden` toggles that literal class
    // on the element) — an index-based xpath/nth() would always resolve
    // to the first DOM sibling regardless of which tab is active, since
    // both elements stay mounted (hidden, not removed) across the toggle.
    const navAcct = page.locator('.funds-nav-tabs ~ div.ag-theme-quartz:not(.hidden)')
      .locator('.ag-header-cell[col-id="account"]');
    const navBox = await navAcct.boundingBox();

    const histAcctBox = await histGrid(page).locator('.ag-header-cell[col-id="account"]').boundingBox();

    expect(posSummaryBox.width).toBe(65);
    expect(navBox.width).toBe(65);
    expect(histAcctBox.width).toBe(65);

    // Switch to Holdings tab — Holdings Summary's own Account header.
    const tabsRow = page.locator('.tabs-row');
    await tabsRow.locator('button[role="tab"]').nth(1).click();
    const holdSummaryAcct = page.locator('section').nth(1).locator('.ag-header-cell[col-id="account"]');
    await expect(holdSummaryAcct).toBeVisible({ timeout: 10_000 });
    expect((await holdSummaryAcct.boundingBox()).width).toBe(65);

    // Switch the NAV/Funds sub-tab to Funds — same pinned Account column.
    await page.locator('.funds-nav-tabs').locator('button[role="tab"]').nth(1).click();
    const fundsAcct = page.locator('.funds-nav-tabs ~ div.ag-theme-quartz:not(.hidden)')
      .locator('.ag-header-cell[col-id="account"]');
    await expect(fundsAcct).toBeVisible({ timeout: 10_000 });
    expect((await fundsAcct.boundingBox()).width).toBe(65);
  });

  test('rendered: Holdings Breakdown and Positions Breakdown Symbol headers are the same pixel width (186)', async ({ page }) => {
    await mockEverything(page);
    await navigateToPerformanceViaShortcut(page);

    const posSym = referenceBreakdownGrid(page).locator('.ag-header-cell[col-id="tradingsymbol"]');
    await expect(posSym).toBeVisible({ timeout: 10_000 });
    expect((await posSym.boundingBox()).width).toBe(186);

    const tabsRow = page.locator('.tabs-row');
    await tabsRow.locator('button[role="tab"]').nth(1).click();
    // Holdings Breakdown now carries `data-testid="holdings-breakdown-grid"`
    // (added 2026-11-29 alongside the height-cap fix — see
    // holdingsBreakdownGrid() / the describe block further down) — scoped
    // the same way Positions Breakdown's own testid avoids a strict-mode
    // multi-match against the still-mounted (hidden, not removed) sibling.
    const holdSym = holdingsBreakdownGrid(page).locator('.ag-header-cell[col-id="tradingsymbol"]');
    await expect(holdSym).toBeVisible({ timeout: 10_000 });
    expect((await holdSym.boundingBox()).width).toBe(186);
  });

  test('rendered: the two TRAILING (unpinned) Account columns flex wider than 65px — documented, not a regression', async ({ page }) => {
    await mockEverything(page);
    await navigateToPerformanceViaShortcut(page);

    const posTrailingAcct = referenceBreakdownGrid(page).locator('.ag-header-cell[col-id="account"]');
    await expect(posTrailingAcct).toBeVisible({ timeout: 10_000 });
    const posBox = await posTrailingAcct.boundingBox();
    // Unpinned + defaultColDef flex:1 stretches this well past its own
    // configured width:65 to fill leftover row space on a desktop
    // viewport — only asserting it's NOT pinned-fixed at 65, not a
    // specific pixel value (that number depends on viewport width).
    expect(posBox.width).toBeGreaterThan(65);
  });
});

// ── Holdings Breakdown height cap (2026-11-29) ───────────────────────────
//
// Operator, verbatim: "reduce the height of the holdings breakdown in
// performance page and add vertical scroll bars to it. You have to
// scroll the page so much to view historical performance grid."
//
// holdingsAllGrid previously used the page's shared `domLayout: 'autoHeight'`
// unconditionally (same as every other grid here), so a large holdings
// book grew the grid — and the page — by one row's worth of height per
// holding, pushing the standalone Historical Performance card far below
// the fold. `_capHoldingsBreakdownHeight()` (PerformancePage.svelte) now
// toggles the grid to a capped `domLayout: 'normal'` + an explicit inline
// height once the row count exceeds `_HOLDINGS_BREAKDOWN_CAP_ROWS` (8),
// so ag-Grid's own `.ag-body-viewport` scrolls internally instead — at or
// below that threshold the grid is untouched (stays `autoHeight`, no dead
// space for a small or per-account-filtered book). The pinned TOTAL row
// (`.ag-floating-bottom`) is unaffected either way — it is never part of
// the scrollable body.
//
// Five quality dimensions:
//  1. SSOT   — the capped height is read back from the SAME
//              `--ag-row-height`/`--ag-header-height` CSS vars
//              `makeGrid()` writes inline, never a hardcoded pixel/rem
//              literal that could silently drift from the real
//              per-breakpoint row height.
//  2. Perf   — fully mocked (`mockEverything` + a holdings-specific
//              override); no live-backend round trips.
//  3. Stale  — the pre-fix "unbounded autoHeight" shape is asserted ABSENT
//              above threshold (`.ag-layout-normal`, not
//              `.ag-layout-auto-height`).
//  4. Reuse  — exercises the real CardHeader/tab-switch/ag-Grid plumbing;
//              no bespoke scroll container is introduced.
//  5. UX     — the pinned TOTAL row stays reachable with zero scrolling,
//              a later row becomes reachable by scrolling the GRID (not
//              the page), and a small/filtered holdings book keeps the
//              page's existing no-dead-space autoHeight behaviour.
test.describe('PerformancePage — Holdings Breakdown height cap', () => {

  test.beforeEach(async ({ page }) => {
    await mockEverything(page);
    await loginAsAdmin(page);
  });

  /** Registers a holdings-specific override AFTER mockEverything() so it
   *  wins (Playwright tries the most-recently-registered handler first). */
  async function mockHoldings(page, rows) {
    await page.route('**/api/holdings**', (route) => {
      route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ rows, summary: [] }),
      });
    });
  }

  test('5 rows (at/below the 8-row cap): stays autoHeight, no internal scroll, no dead space', async ({ page }) => {
    await mockHoldings(page, makeHoldingsFixture(5));
    await navigateToPerformanceViaShortcut(page);
    await expect(referenceBreakdownGrid(page)).toBeVisible({ timeout: 10_000 });
    await switchToHoldingsTab(page);

    const grid = holdingsBreakdownGrid(page);
    await expect(grid).toBeVisible({ timeout: 10_000 });
    // 5 real rows + the pinned TOTAL row — confirms the fixture actually
    // landed before asserting anything about layout mode.
    await expect(grid.locator('.ag-center-cols-container .ag-row')).toHaveCount(5, { timeout: 10_000 });

    await expect(grid.locator('.ag-root-wrapper')).toHaveClass(/ag-layout-auto-height/);
    await expect(grid.locator('.ag-root-wrapper')).not.toHaveClass(/ag-layout-normal/);

    // No internal scroll — autoHeight sizes the body viewport to its
    // content, so scrollHeight and clientHeight agree (within rounding).
    const [sh, ch] = await grid.locator('.ag-body-viewport').evaluate(
      (el) => [el.scrollHeight, el.clientHeight]);
    expect(sh - ch).toBeLessThanOrEqual(2);
  });

  test('15 rows (above the 8-row cap): switches to a capped, internally-scrolling layout', async ({ page }) => {
    await mockHoldings(page, makeHoldingsFixture(15));
    await navigateToPerformanceViaShortcut(page);
    await expect(referenceBreakdownGrid(page)).toBeVisible({ timeout: 10_000 });
    await switchToHoldingsTab(page);

    const grid = holdingsBreakdownGrid(page);
    await expect(grid).toBeVisible({ timeout: 10_000 });

    await expect(grid.locator('.ag-root-wrapper')).toHaveClass(/ag-layout-normal/);
    await expect(grid.locator('.ag-root-wrapper')).not.toHaveClass(/ag-layout-auto-height/);

    // Height matches header + 9 rows (8 scrollable + 1 pinned TOTAL) + 2px
    // border allowance, read back from the SAME inline CSS vars makeGrid()
    // writes — never a hardcoded pixel/rem guess (this spec runs across
    // 3 viewport projects with 2 different row heights).
    const metrics = await grid.evaluate((el) => {
      const cs = getComputedStyle(el);
      return {
        rowH: parseFloat(cs.getPropertyValue('--ag-row-height')),
        headerH: parseFloat(cs.getPropertyValue('--ag-header-height')),
        height: el.getBoundingClientRect().height,
      };
    });
    const expectedHeight = metrics.headerH + metrics.rowH * 9 + 2;
    expect(Math.abs(metrics.height - expectedHeight)).toBeLessThanOrEqual(2);

    // Internal scroll IS present now — the body viewport has more
    // scrollHeight than it can show in its clientHeight.
    const [sh, ch] = await grid.locator('.ag-body-viewport').evaluate(
      (el) => [el.scrollHeight, el.clientHeight]);
    expect(sh).toBeGreaterThan(ch);
  });

  test('capped height does not grow with row count — 15 rows and 30 rows render the same height', async ({ page }) => {
    await mockHoldings(page, makeHoldingsFixture(15));
    await navigateToPerformanceViaShortcut(page);
    await expect(referenceBreakdownGrid(page)).toBeVisible({ timeout: 10_000 });
    await switchToHoldingsTab(page);
    const grid15 = holdingsBreakdownGrid(page);
    await expect(grid15).toBeVisible({ timeout: 10_000 });
    const h15 = (await grid15.boundingBox()).height;

    await mockHoldings(page, makeHoldingsFixture(30));
    await page.reload({ waitUntil: 'domcontentloaded' });
    // activeTab is URL-driven (`?tab=holdings`, set by the earlier click),
    // so the reload may already land back on Holdings — wait for ANY
    // grid to be ready rather than assuming Positions is still active.
    await expect(page.locator('.ag-theme-quartz').first()).toBeAttached({ timeout: 10_000 });
    await switchToHoldingsTab(page);
    const grid30 = holdingsBreakdownGrid(page);
    await expect(grid30).toBeVisible({ timeout: 10_000 });
    await expect(grid30.locator('.ag-root-wrapper')).toHaveClass(/ag-layout-normal/);
    const h30 = (await grid30.boundingBox()).height;

    // This is the operator's actual complaint, proven directly: tripling
    // the holdings row count (15 -> 30) must NOT triple the grid's (and
    // so the page's) height — it stays capped at the same value.
    expect(Math.abs(h30 - h15)).toBeLessThanOrEqual(2);
  });

  test('grid built while the Holdings tab is hidden still renders real rows once shown (ResizeObserver recovery)', async ({ page }) => {
    // Positions is the default tab — holdingsAllEl is `display:none`
    // (class:hidden) while applyAccountFilter()/_capHoldingsBreakdownHeight()
    // runs against it during the initial load. This is the scenario a
    // domLayout:'normal' + a fixed-but-currently-collapsed container
    // could plausibly mis-measure.
    await mockHoldings(page, makeHoldingsFixture(15));
    await navigateToPerformanceViaShortcut(page);
    await expect(referenceBreakdownGrid(page)).toBeVisible({ timeout: 10_000 });
    // Confirm we're still on the default Positions tab before switching.
    await expect(page.locator('section').nth(3)).toHaveClass(/hidden/);

    await switchToHoldingsTab(page);
    const grid = holdingsBreakdownGrid(page);
    await expect(grid).toBeVisible({ timeout: 10_000 });
    // Row virtualization (domLayout: 'normal') only guarantees visible +
    // buffered rows in the DOM, never necessarily all 15 — assert real
    // rows are actually painted, not an exact count.
    await expect(grid.locator('.ag-center-cols-container .ag-row').first()).toBeVisible({ timeout: 10_000 });
    const rowCount = await grid.locator('.ag-center-cols-container .ag-row').count();
    expect(rowCount).toBeGreaterThan(0);
    // Not just attached — actually painted with a non-zero box.
    const box = await grid.boundingBox();
    expect(box.height).toBeGreaterThan(50);
  });

  test('pinned TOTAL row stays visible with zero scrolling; a later row is reachable by scrolling the GRID', async ({ page }) => {
    await mockHoldings(page, makeHoldingsFixture(15));
    await navigateToPerformanceViaShortcut(page);
    await expect(referenceBreakdownGrid(page)).toBeVisible({ timeout: 10_000 });
    await switchToHoldingsTab(page);

    const grid = holdingsBreakdownGrid(page);
    await expect(grid).toBeVisible({ timeout: 10_000 });
    // `toBeVisible` doesn't require the element be within the browser's
    // visible window — on a short viewport (mobile-landscape, 360px
    // tall) the grid can be genuinely below the fold at this point. Bring
    // it fully into the PAGE's own viewport first so every box measured
    // below is comparable in the same coordinate space.
    await grid.scrollIntoViewIfNeeded();

    // TOTAL row — pinned, outside the scrollable body, must already be
    // fully inside the grid's own (capped) box with no scroll needed.
    // ag-Grid renders one row-DOM-fragment per column section (pinned-
    // left Symbol column + the center columns both get their own
    // `.ag-row` with the same row-id) — `.first()` picks one; they share
    // the same Y position/height, so either is representative here.
    const totalRow = grid.locator('.ag-floating-bottom .ag-row').first();
    await expect(totalRow).toBeVisible({ timeout: 10_000 });
    const gridBox = await grid.boundingBox();
    const totalBox = await totalRow.boundingBox();
    expect(totalBox.y + totalBox.height).toBeLessThanOrEqual(gridBox.y + gridBox.height + 1);

    // STOCK15 is the last of 15 rows. Row virtualization means it may
    // still be attached to the DOM (ag-Grid buffers rows beyond the
    // visible window), so the real signal isn't attached-vs-not — it's
    // GEOMETRY: its own box must sit below the scrollable viewport's
    // visible band before scrolling (clipped by `.ag-body-viewport`'s
    // own overflow, which IntersectionObserver-based matchers like
    // `toBeInViewport` don't account for against a NESTED scroll
    // ancestor — a direct bounding-box comparison against the
    // viewport's own box is the robust check here).
    const viewport = grid.locator('.ag-body-viewport');
    const vpBox = await viewport.boundingBox();
    // Same pinned-left/center row-DOM-fragment split as the TOTAL row
    // above — `.first()` for the same reason.
    const lastRow = grid.locator('[row-id="STOCK15|Z1####"]').first();
    const lastRowBoxBefore = await lastRow.boundingBox();
    expect(lastRowBoxBefore).not.toBeNull();
    expect(lastRowBoxBefore.y).toBeGreaterThanOrEqual(vpBox.y + vpBox.height - 2);

    await page.mouse.move(vpBox.x + vpBox.width / 2, vpBox.y + vpBox.height / 2);
    // Wheel repeatedly — one large delta can outrun ag-Grid's virtual
    // scroll recalculation inside a single animation frame.
    for (let i = 0; i < 6; i++) {
      await page.mouse.wheel(0, 200);
      await page.waitForTimeout(50);
    }

    await expect(lastRow).toBeVisible({ timeout: 10_000 });
    const lastRowBoxAfter = await lastRow.boundingBox();
    // Re-measure both boxes AFTER scrolling (not reuse the pre-scroll
    // `vpBox`/`gridBox`) — on a very short viewport (mobile-landscape,
    // 800x360) ag-Grid's own scroll can bottom out and chain into a
    // page-level scroll too, moving the grid's on-screen position; the
    // "is it inside the viewport's visible band" check must compare
    // against where things are NOW, not where they started.
    const vpBoxAfter = await viewport.boundingBox();
    const gridBoxAfter = await grid.boundingBox();
    // Now genuinely inside the viewport's own visible band — proof the
    // grid's internal scroll, not the page, revealed it.
    expect(lastRowBoxAfter.y).toBeGreaterThanOrEqual(vpBoxAfter.y - 2);
    expect(lastRowBoxAfter.y).toBeLessThan(vpBoxAfter.y + vpBoxAfter.height);

    // TOTAL row is still fully inside the grid's own box after scrolling
    // — it never scrolled away with the body.
    const totalBoxAfter = await totalRow.boundingBox();
    expect(totalBoxAfter.y + totalBoxAfter.height).toBeLessThanOrEqual(gridBoxAfter.y + gridBoxAfter.height + 1);
  });

  test('Historical Performance sits directly below the capped Holdings Breakdown, not pushed down by its row count', async ({ page }) => {
    await mockHoldings(page, makeHoldingsFixture(15));
    await navigateToPerformanceViaShortcut(page);
    await expect(referenceBreakdownGrid(page)).toBeVisible({ timeout: 10_000 });
    await switchToHoldingsTab(page);

    const grid = holdingsBreakdownGrid(page);
    await expect(grid).toBeVisible({ timeout: 10_000 });
    const gridBox = await grid.boundingBox();

    const histSection = page.locator('.perf-hist-pnl');
    await expect(histSection).toBeVisible({ timeout: 10_000 });
    const histBox = await histSection.boundingBox();

    // Historical Performance starts a normal card-gap below the capped
    // grid's bottom edge — never 15 rows' worth further down. A loose
    // (but real) bound: well under half a row height times the row
    // count would have to be true for the OLD unbounded behaviour.
    expect(histBox.y - (gridBox.y + gridBox.height)).toBeLessThan(120);
  });
});

test.describe('PerformancePage — Holdings Breakdown height cap (static SSOT guard)', () => {
  const src = fs.readFileSync(path.resolve(process.cwd(), 'src/lib/PerformancePage.svelte'), 'utf-8');

  test('threshold constant exists and both call sites re-derive the layout from live row counts', () => {
    expect(src).toMatch(/const _HOLDINGS_BREAKDOWN_CAP_ROWS = 8;/);
    // applyAccountFilter()'s call site — the full filtered row count.
    expect(src).toMatch(/_capHoldingsBreakdownHeight\(hRows\.length\);/);
    // onFilterChanged's call site — the currently DISPLAYED count (a
    // quick/column filter can narrow below, or restore above, the cap
    // independently of the next data poll).
    expect(src).toMatch(/_capHoldingsBreakdownHeight\(holdingsAllGrid\.getDisplayedRowCount\(\)\);/);
  });

  test('height is derived from the inline --ag-row-height/--ag-header-height vars, never a hardcoded px/rem literal', () => {
    expect(src).toMatch(/calc\(var\(--ag-header-height\) \+ var\(--ag-row-height\) \* \$\{_HOLDINGS_BREAKDOWN_CAP_ROWS \+ 1\} \+ 2px\)/);
  });

  test('Positions Breakdown is untouched by this fix — still the page-default autoHeight, no cap logic referencing it', () => {
    expect(src).not.toMatch(/_capPositionsBreakdownHeight/);
    expect(src).not.toMatch(/positionsAllGrid\.setGridOption\('domLayout'/);
  });
});

// ── perf-ts-row mobile wrap fix (2026-11-30) ─────────────────────────────
//
// Confirmed via exhaustive empirical testing (6 viewport widths, 2 browser
// engines, real admin data, screenshots): at 360px the dual-timezone
// "last refresh" timestamp span wrapped onto two lines. Root cause: the
// flex row already let BOTH `.acct-multi` and `.perf-ts` shrink below
// their content width (a flex item's default `min-width: auto` resolves
// to its longest unbreakable WORD, not its full text, while normal
// wrapping is allowed) — so `.perf-ts` shrank and its own text wrapped
// to fit, rather than either side refusing to shrink. This directly
// violates the project's documented "Mobile page header never wraps"
// invariant (CLAUDE.md): overflow must be absorbed by a shrinking child,
// never by wrapping a row.
//
// Fix: `.perf-ts` gets `white-space: nowrap` (what actually stops the
// wrap) plus `min-width: 0` (needed alongside it, because `nowrap` raises
// the item's auto-minimum to its FULL one-line text width — without the
// override it would overflow the row instead of truncating in place) and
// `overflow: hidden; text-overflow: ellipsis` to truncate any excess —
// acceptable here because this is a cosmetic "last refresh" stamp, never
// load-bearing P&L data (same truncate-on-overflow tradeoff used
// elsewhere in the app).
//
// Detector — line BANDS, not raw `getClientRects().length`: Chromium
// renders ellipsized text as multiple same-line rect fragments (the full
// untruncated run, the visible truncated run, and the "…" glyph's own
// box), so a plain rect count is >1 even on a single, correctly
// non-wrapped line. `_lineBandCount()` groups rects by their `top`
// (tolerance = half the first rect's height, to absorb sub-pixel/font-
// fallback offsets) and counts distinct bands — that is what actually
// distinguishes "wrapped onto N lines" from "truncated on one line".
// The regression-proof test below confirms this band detector still
// correctly catches a REAL wrap once the fix is reverted.
test.describe('PerformancePage — .perf-ts-row mobile wrap fix', () => {
  // The real `timestamp_display()`/`format_dual_tz()` format (see
  // backend/shared/helpers/date_time_utils.py) — "Sat 25 Apr 07:03 IST |
  // Fri 24 Apr 21:33 EDT" shape — picked at its realistic worst-case
  // length (both legs' weekday+month+time+zone spelled out).
  const REFRESHED_AT = 'Tue 01 Dec 04:51 IST | Mon 30 Nov 18:21 EST';
  const MOBILE_WIDTHS = [320, 344, 360, 375, 390, 414];

  test.beforeEach(async ({ page }) => {
    await mockEverything(page);
    // Override AFTER mockEverything (most-recently-registered wins) so
    // the picker has real options (2 accounts — AccountMultiSelect
    // actually renders, not an empty/absent state) AND a real
    // `refreshed_at` — mockEverything's own /api/positions route (used
    // for the picker's options) never sets refreshed_at, so lastRefresh
    // would otherwise stay empty and the whole .perf-ts span wouldn't
    // exist (false-pass risk — see applyData()'s `h ?? p ?? f` chain at
    // PerformancePage.svelte:1389).
    await page.route('**/api/positions**', (route) => {
      route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({
          rows: [{ account: 'Z1####' }, { account: 'Z2####' }],
          summary: [],
          refreshed_at: REFRESHED_AT,
        }),
      });
    });
    await loginAsAdmin(page);
  });

  /** The last-refresh timestamp's own inline text node — see detector note above. */
  function tsSpan(page) {
    return page.locator('.perf-ts > span');
  }

  /** Counts distinct line bands from an element's getClientRects() — see
   *  the detector note above for why a raw rect count is insufficient
   *  once `text-overflow: ellipsis` is in play. Evaluated in-page. */
  function lineBandCountScript() {
    return (el) => {
      const rects = [...el.getClientRects()].filter((r) => r.width > 0);
      if (!rects.length) return 0;
      const tol = rects[0].height / 2;
      const bands = [];
      for (const r of rects) {
        if (!bands.some((t) => Math.abs(t - r.top) < tol)) bands.push(r.top);
      }
      return bands.length;
    };
  }

  for (const width of MOBILE_WIDTHS) {
    test(`${width}px: last-refresh timestamp stays single-line; account picker trigger never overlaps it`, async ({ page }) => {
      await page.setViewportSize({ width, height: 800 });
      await navigateToPerformanceViaShortcut(page);

      // Both row occupants must actually be present and real — a missing
      // span (e.g. the refreshed_at override above silently not landing)
      // must fail the test, never pass vacuously.
      const span = tsSpan(page);
      await expect(span).toBeVisible({ timeout: 10_000 });
      await expect(span).toHaveText('Refreshed ' + REFRESHED_AT);
      await expect(page.locator('.acct-multi')).toBeVisible();
      // The real AccountMultiSelect trigger, rendered with real options
      // (2 accounts) — not an empty/absent picker.
      const trigger = page.getByLabel('Filter by broker account');
      await expect(trigger).toBeVisible();

      const bandCount = await span.evaluate(lineBandCountScript());
      expect(bandCount, `width=${width}px — span text="${await span.textContent()}"`).toBe(1);

      // Geometry check: the picker's own trigger (not just its
      // `.acct-multi` wrapper — the wrapper can shrink below the
      // trigger's own min-width floor, in which case the TRIGGER, not
      // the wrapper box, is what would actually overflow and paint over
      // the timestamp) must never visually overlap the timestamp.
      // Playwright's boundingBox() returns {x, y, width, height} — right
      // edge is x + width, left edge is x.
      const [triggerBox, tsBox] = await Promise.all([
        trigger.boundingBox(),
        page.locator('.perf-ts').boundingBox(),
      ]);
      expect(triggerBox, `width=${width}px`).not.toBeNull();
      expect(tsBox, `width=${width}px`).not.toBeNull();
      expect(
        triggerBox.x + triggerBox.width,
        `width=${width}px trigger=${JSON.stringify(triggerBox)} ts=${JSON.stringify(tsBox)}`,
      ).toBeLessThanOrEqual(tsBox.x + 1);

      // No page-level horizontal overflow at this width either — the
      // standard "mobile header never wraps/overflows" check used
      // elsewhere in this file (see the 375px Historical-grid test above).
      const overflow = await page.evaluate(() => ({
        scrollWidth: document.documentElement.scrollWidth,
        clientWidth: document.documentElement.clientWidth,
      }));
      expect(overflow.scrollWidth).toBeLessThanOrEqual(overflow.clientWidth + 2);
    });
  }

  test('1280px desktop: unaffected — single line, no truncation (ellipsis never actually triggers)', async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 900 });
    await navigateToPerformanceViaShortcut(page);

    const span = tsSpan(page);
    await expect(span).toBeVisible({ timeout: 10_000 });
    await expect(span).toHaveText('Refreshed ' + REFRESHED_AT);

    const bandCount = await span.evaluate(lineBandCountScript());
    expect(bandCount).toBe(1);

    // scrollWidth <= clientWidth on .perf-ts itself proves the ellipsis
    // never actually fires at this width — the band check alone only
    // proves "didn't wrap", not "wasn't truncated".
    const tsOverflow = await page.locator('.perf-ts').evaluate((el) => ({
      scrollWidth: el.scrollWidth, clientWidth: el.clientWidth,
    }));
    expect(tsOverflow.scrollWidth, JSON.stringify(tsOverflow)).toBeLessThanOrEqual(tsOverflow.clientWidth);
  });

  test('regression proof: reverting .perf-ts to the pre-fix CSS makes the band detector catch a real wrap at 360px', async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 800 });
    await navigateToPerformanceViaShortcut(page);

    const span = tsSpan(page);
    await expect(span).toBeVisible({ timeout: 10_000 });
    // Sanity: the fix is in effect before we revert it.
    expect(await span.evaluate(lineBandCountScript())).toBe(1);

    // Re-inject the pre-fix behaviour (normal wrapping + visible
    // overflow + min-width:auto) to prove the band detector actually
    // distinguishes a real multi-line wrap from the single-line
    // ellipsis-fragment case above, rather than passing unconditionally.
    await page.addStyleTag({
      content: '.perf-ts { white-space: normal !important; overflow: visible !important; min-width: auto !important; }',
    });

    const bandCount = await span.evaluate(lineBandCountScript());
    expect(bandCount).toBeGreaterThan(1);
  });
});

// ── Accurate timestamp: real snapshot `as_of` vs live fetch time
//    (2026-12-02) ────────────────────────────────────────────────────────
// Operator: "I want the accurate timestamp when performance page and nav
// card timestamp when refresh." Root cause this closes: the row used to
// ALWAYS show `refreshed_at` (the live-fetch timestamp — advances to "now"
// on every poll regardless of whether the underlying data is live or a
// frozen closed-hours snapshot). `as_of` (non-null only when serving a
// persisted off-hours snapshot, per PositionsResponse/HoldingsResponse's
// own schema comment) is the REAL data timestamp and must now win,
// labeled "As of" instead of "Refreshed" so it's never misread as a live
// clock. During market hours (`as_of` null) the row is unaffected — same
// `refreshed_at` value, same "Refreshed" label, covered by the mobile-wrap
// suite above.
test.describe('PerformancePage — timestamp row prefers the real snapshot as_of over the fetch time', () => {
  test('a response carrying as_of (closed-hours snapshot) shows "As of", not "Refreshed"', async ({ page }) => {
    await mockEverything(page);
    await page.route('**/api/positions**', (route) => {
      route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({
          rows: [{ account: 'Z1####' }, { account: 'Z2####' }],
          summary: [],
          refreshed_at: 'Tue 02 Dec 05:30 IST | Mon 01 Dec 19:00 EST',
          as_of: '2026-11-28T23:45:00+00:00',
        }),
      });
    });
    await loginAsAdmin(page);
    await navigateToPerformanceViaShortcut(page);

    const span = page.locator('.perf-ts > span');
    await expect(span).toBeVisible({ timeout: 10_000 });
    const text = await span.innerText();
    expect(text).toMatch(/^As of /);
    expect(text).not.toContain('Refreshed');
    // Must reflect the snapshot's OWN frozen time, not the live-fetch
    // string the same response also carries — proves the override, not
    // a coincidental match.
    expect(text).not.toContain('Tue 02 Dec 05:30 IST');
  });

  test('a response with as_of null (live market hours) still shows "Refreshed" (unchanged behaviour)', async ({ page }) => {
    await mockEverything(page);
    const REFRESHED_AT_LIVE = 'Tue 02 Dec 11:15 IST | Tue 02 Dec 00:45 EST';
    await page.route('**/api/positions**', (route) => {
      route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({
          rows: [{ account: 'Z1####' }, { account: 'Z2####' }],
          summary: [],
          refreshed_at: REFRESHED_AT_LIVE,
          as_of: null,
        }),
      });
    });
    await loginAsAdmin(page);
    await navigateToPerformanceViaShortcut(page);

    const span = page.locator('.perf-ts > span');
    await expect(span).toBeVisible({ timeout: 10_000 });
    await expect(span).toHaveText(`Refreshed ${REFRESHED_AT_LIVE}`);
  });
});

// ── Account + Month pinned pair — stripe, divider, pin (2026-11-29) ──────
// Covers the four 2026-11-29 PerformancePage commits that changed the
// Historical grid's pinning and decoration without a matching test:
//   - Month pinned alongside Account (pinColumnsThrough(..., 'month'))
//   - Account keeps the per-account colour stripe (ag-col-acct); Month
//     must NOT carry it (a Month cell has no account to stripe)
//   - the two vertical lines at the Account/Month seam are gone: neither
//     column carries ag-col-sym (the direction-tint border class)
test.describe('PerformancePage — Historical Account + Month pinned pair (2026-11-29)', () => {
  test.beforeEach(async ({ page }) => {
    await mockEverything(page);
    await loginAsAdmin(page);
  });

  test('Account and Month are both pinned left: Month is offset by exactly the Account width', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    const grid = histGrid(page);
    await expect(grid.locator('.ag-header-cell[col-id="month"]')).toBeVisible({ timeout: 10_000 });

    const acctCell = grid.locator('.ag-cell[col-id="account"]').first();
    const monthCell = grid.locator('.ag-cell[col-id="month"]').first();
    const [acctBox, monthStyle] = await Promise.all([
      acctCell.boundingBox(),
      monthCell.getAttribute('style'),
    ]);
    // A left-pinned cell is positioned with an explicit `left:` offset.
    // Month's offset must equal Account's rendered width, proving Month
    // sits directly against the pinned Account column (not scrolled).
    const leftPx = Number((monthStyle || '').match(/left:\s*(-?\d+(?:\.\d+)?)px/)?.[1]);
    expect(Number.isNaN(leftPx), `month style=${monthStyle}`).toBe(false);
    expect(leftPx).toBeGreaterThanOrEqual(acctBox.width - 1);
    expect(leftPx).toBeLessThanOrEqual(acctBox.width + 1);
  });

  test('the Total column is NOT pinned — Month carries the last-left-pinned marker, Total carries none', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    const grid = histGrid(page);
    await expect(grid.locator('.ag-header-cell[col-id="month"]')).toBeVisible({ timeout: 10_000 });
    // AG Grid tags the final pinned-left column with ag-cell-last-left-pinned.
    // Only Account..Month sit in the pinned block (pinColumnsThrough through
    // 'month'), so that marker belongs to Month and never to Total.
    await expect(grid.locator('.ag-cell[col-id="month"]').first()).toHaveClass(/ag-cell-last-left-pinned/);
    await expect(grid.locator('.ag-cell[col-id="total"]').first()).not.toHaveClass(/left-pinned/);
  });

  test('trailing (unpinned) Account columns on the Breakdown grids carry the fill and per-account stripe classes (cbf3beb6f)', async ({ page, isMobile }) => {
    // The Positions Breakdown grid is not mounted at 360px (same reason the
    // 'rendered: the two TRAILING' test below fails only on mobile-portrait).
    test.skip(isMobile, 'Breakdown grid not rendered at mobile viewport');
    await navigateToPerformanceViaShortcut(page);
    const reference = referenceBreakdownGrid(page);
    await expect(reference).toBeVisible({ timeout: 10_000 });
    const acctHdr = reference.locator('.ag-header-cell[col-id="account"]').last();
    await expect(acctHdr).toHaveClass(/ag-col-fill/);
    await expect(acctHdr).toHaveClass(/ag-col-acct/);
  });

  test('no vertical divider at the Account/Month seam: neither header carries ag-col-sym, and Month paints no left border', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    const grid = histGrid(page);
    await expect(grid.locator('.ag-header-cell[col-id="month"]')).toBeVisible({ timeout: 10_000 });

    const acctHdr = grid.locator('.ag-header-cell[col-id="account"]').first();
    const monthHdr = grid.locator('.ag-header-cell[col-id="month"]').first();
    await expect(acctHdr).not.toHaveClass(/ag-col-sym/);
    await expect(monthHdr).not.toHaveClass(/ag-col-sym/);

    const monthCell = grid.locator('.ag-cell[col-id="month"]').first();
    const borderLeftColor = await monthCell.evaluate((el) => getComputedStyle(el).borderLeftColor);
    // The Month body cell paints no visible left border: its border colour
    // is transparent (rgba(0, 0, 0, 0)), not the ag-col-sym tint.
    expect(borderLeftColor).toMatch(/^rgba\(0,\s*0,\s*0,\s*0\)$|^transparent$/);
  });

  test('per-account colour stripe lives on Account only: Account cells carry ag-col-acct, Month cells do not', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    const grid = histGrid(page);
    await expect(grid.locator('.ag-header-cell[col-id="month"]')).toBeVisible({ timeout: 10_000 });

    const acctCells = grid.locator('.ag-cell[col-id="account"]');
    await expect(acctCells.first()).toHaveClass(/ag-col-acct/);
    const monthCells = grid.locator('.ag-cell[col-id="month"]');
    const monthClasses = await monthCells.evaluateAll((els) => els.map((e) => e.className));
    expect(monthClasses.length).toBeGreaterThan(0);
    for (const cls of monthClasses) {
      expect(cls).not.toMatch(/ag-col-acct/);
    }
  });
});
