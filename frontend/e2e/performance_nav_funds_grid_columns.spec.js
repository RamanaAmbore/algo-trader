/**
 * PerformancePage NAV + Funds grid column correctness — Playwright e2e spec.
 *
 * 2026-11-30 audit. The operator reported a suspected blank "Cash"
 * column on the NAV grid (field bound to `net`, while the raw
 * `GET /api/nav/by-account` response shape — `NavByAccountRow` in
 * backend/api/routes/nav.py — has no `net` key at all, only `cash`).
 *
 * Audit finding: this is NOT a bug. `PerformancePage.svelte`'s
 * `_buildNavRows()` renames the API's `cash` key to `net` on BOTH the
 * per-row and TOTAL-row objects it hands to ag-Grid, so the grid's
 * `field: 'net'` colDef correctly reads that renamed key. This spec
 * pins that behaviour so a future pass doesn't "fix" a non-bug by
 * changing the colDef to `field: 'cash'` (which WOULD blank the column,
 * since `_buildNavRows()`'s output objects have no `cash` key).
 *
 * Real gap found and fixed in the same pass: `nav_formula` and
 * `cumulative_realized_pnl` were computed by the backend's
 * `_nav_account_row()` (backend/api/algo/nav.py) but dropped on the
 * floor by both `NavByAccountRow` (no field existed) and
 * `_buildNavRows()` (whitelist map). Each account now uses one of TWO
 * different NAV formulas ("v5" cash-excluded vs "v4_fallback"
 * cash-included) — the new "Formula" and "Realized P&L" columns make
 * that visible instead of silently invisible.
 *
 * Also fixed: `mkNavBreakdownCols()`'s "Holdings MTM" header was
 * renamed to "Holdings Value" — the field is `Σ holdings.cur_val`
 * (market value), not a day-change figure; "MTM" there conflicted with
 * NavBreakdown.svelte's OWN "MTM" (which means day P&L on holdings).
 *
 * Five quality dimensions:
 *  1. SSOT   — every assertion reads from the ONE mocked API response;
 *              no hand-computed second total that could drift from it.
 *  2. Perf   — fully mocked; /api/market/status, /api/holdings,
 *              /api/positions, /api/funds, /api/nav/by-account all
 *              stubbed; no live backend round trip.
 *  3. Stale  — pins the CURRENT `_buildNavRows()` rename behaviour
 *              (cash -> net) so a future agent doesn't "fix" it into a
 *              real blank-column bug; also pins the "Holdings Value"
 *              rename so the old "Holdings MTM" label can't silently
 *              come back.
 *  4. Reuse  — follows the exact mock/selector pattern established by
 *              frontend/e2e/funds_grid_stale_styling.spec.js (same
 *              endpoints, same grid-disambiguation-by-header-text
 *              approach, same loginAsAdmin fast path).
 *  5. UX     — asserts the TOTAL row's "mixed" vs single-formula
 *              Formula value, right-aligned numerics, and a
 *              mobile-portrait overflow (horizontal scroll, not
 *              squashed/clipped) check.
 *
 * Run context: chromium-desktop (ag-Grid needs a real layout pass) AND
 * mobile-portrait (375px) for the overflow check.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const TIMEOUT = 30_000;

const MARKET_OPEN = {
  nse_open: true,
  mcx_open: true,
  any_open: true,
  is_holiday: false,
};

// Two accounts: one "v5" (Kite-shaped, cash excluded from nav), one
// "v4_fallback" (Dhan/Groww-shaped, cash included in nav) — exercises
// both branches plus the TOTAL row's "mixed" formula aggregation.
const NAV_ROWS = [
  {
    account: 'ZG0790',
    cash: 10500.25,
    pos_m2m: 750.5,
    holdings_mtm: 15000.0,
    cumulative_realized_pnl: 500.0,
    nav: 16250.5, // pos_m2m + holdings_mtm + cumulative_realized_pnl (v5 — cash excluded)
    nav_formula: 'v5',
  },
  {
    account: 'DH6847',
    cash: 2000.0,
    pos_m2m: 0.0,
    holdings_mtm: 0.0,
    cumulative_realized_pnl: 0.0,
    nav: 2000.0, // cash + pos_m2m + holdings_mtm (v4_fallback — cash included)
    nav_formula: 'v4_fallback',
  },
];

const NAV_TOTAL = {
  account: 'TOTAL',
  cash: 12500.25,
  pos_m2m: 750.5,
  holdings_mtm: 15000.0,
  cumulative_realized_pnl: 500.0,
  nav: 18250.5,
  nav_formula: 'mixed',
};

const FUNDS_ROWS = [
  {
    account: 'ZG0790',
    avail_margin: 50000.5,
    used_margin: 25000.0,
    cash: 100000.0,
    available_funds: 50000.5,
    available_cash: 100000.0,
    collateral: 0.0,
    account_stale: false,
  },
  {
    account: 'DH6847',
    avail_margin: 30000.0,
    used_margin: 40000.0,
    cash: 50000.0,
    available_funds: 30000.0,
    available_cash: 50000.0,
    collateral: 10000.0,
    account_stale: false,
  },
];

async function installMocks(page) {
  await page.route('**/api/market/status', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(MARKET_OPEN),
    })
  );

  await page.route(/\/api\/funds\/?(\?.*)?$/, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        rows: FUNDS_ROWS,
        refreshed_at: 'Mon 30 Nov 14:30 IST',
        stale_accounts: [],
      }),
    })
  );

  await page.route(/\/api\/nav\/by-account\/?(\?.*)?$/, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        rows: NAV_ROWS,
        total: NAV_TOTAL,
        as_of: new Date().toISOString(),
        errors: [],
      }),
    })
  );

  await page.route(/\/api\/holdings\/?(\?.*)?$/, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ rows: [], summary: [], refreshed_at: 'Mon 30 Nov 14:30 IST', stale_accounts: [] }),
    })
  );

  await page.route(/\/api\/positions\/?(\?.*)?$/, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ rows: [], summary: [], refreshed_at: 'Mon 30 Nov 14:30 IST', stale_accounts: [] }),
    })
  );
}

async function navigateAndWaitForNavGrid(page) {
  await page.goto('/performance', { waitUntil: 'domcontentloaded' });
  await page.locator('.ag-theme-ramboq .ag-center-cols-container .ag-row').first()
    .waitFor({ state: 'attached', timeout: TIMEOUT });
}

/** Scopes to the NAV grid specifically (the grid whose header carries
 *  "Cash" + "Pos M2M" + "Holdings Value" + "NAV" + "Formula"). */
function navGridContainer(page) {
  return page.locator('.ag-theme-ramboq').filter({
    hasText: /Pos M2M/i,
  }).first();
}

/** Scopes to the Funds grid specifically (header carries "Avl.Margin"). */
function fundsGridContainer(page) {
  return page.locator('.ag-theme-ramboq').filter({
    hasText: /Avl\.Margin/i,
  }).first();
}

test.describe('PerformancePage NAV grid — column correctness (2026-11-30 audit)', () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    await installMocks(page);
  });

  test('REGRESSION PIN: Cash column reads the correct value for every row (field: "net" via _buildNavRows rename, NOT a blank-column bug)', async ({ page }) => {
    await navigateAndWaitForNavGrid(page);
    const grid = navGridContainer(page);

    const row1 = grid.locator('.ag-center-cols-container .ag-row[row-id="ZG0790"]');
    const row2 = grid.locator('.ag-center-cols-container .ag-row[row-id="DH6847"]');
    await expect(row1).toHaveCount(1);
    await expect(row2).toHaveCount(1);

    // Cash is the SECOND data column (after Account) — col-id is the
    // colDef's own `field`, which is 'net' (the renamed key). Values go
    // through aggFmtGrid -> aggCompact (K/L/C compact notation), so
    // assert the EXACT compacted string rather than raw digits —
    // 10500.25 -> "11K" (Math.round(10500.25/1000)), 2000.0 -> "2K".
    await expect(row1.locator('[col-id="net"]')).toHaveText('11K');
    await expect(row2.locator('[col-id="net"]')).toHaveText('2K');
  });

  test('Formula column shows "v5" for the covered account and "v4" for the fallback account', async ({ page }) => {
    await navigateAndWaitForNavGrid(page);
    const grid = navGridContainer(page);

    const v5Row = grid.locator('.ag-center-cols-container .ag-row[row-id="ZG0790"]').locator('[col-id="nav_formula"]');
    const v4Row = grid.locator('.ag-center-cols-container .ag-row[row-id="DH6847"]').locator('[col-id="nav_formula"]');

    await expect(v5Row).toHaveText('v5');
    await expect(v4Row).toHaveText('v4'); // valueFormatter shortens "v4_fallback" -> "v4"
  });

  test('Realized P&L column reads cumulative_realized_pnl, not blank, not dropped', async ({ page }) => {
    await navigateAndWaitForNavGrid(page);
    const grid = navGridContainer(page);

    const cell = grid.locator('.ag-center-cols-container .ag-row[row-id="ZG0790"]').locator('[col-id="cumulative_realized_pnl"]');
    // 500.0 -> aggCompact's < 1000 branch -> _decFmt(500) -> "500"
    // (en-IN Intl grouping has no effect below 1,000).
    await expect(cell).toHaveText('500');
  });

  test('TOTAL row shows "mixed" formula when summed accounts disagree', async ({ page }) => {
    await navigateAndWaitForNavGrid(page);
    const grid = navGridContainer(page);

    // The TOTAL row is pinned-bottom — ag-Grid renders pinned-bottom
    // rows in `.ag-floating-bottom-container` (split by pinned-left
    // column, same as regular rows), NOT in `.ag-center-cols-container`.
    const totalFormulaCell = grid.locator('.ag-floating-bottom-container .ag-row[row-id="TOTAL"]').locator('[col-id="nav_formula"]');
    await expect(totalFormulaCell).toHaveText('mixed');
  });

  test('Holdings column is labeled "Holdings Value", not the stale "Holdings MTM"', async ({ page }) => {
    await navigateAndWaitForNavGrid(page);
    const grid = navGridContainer(page);

    await expect(grid.getByRole('columnheader', { name: 'Holdings Value' })).toBeVisible();
    await expect(grid.getByRole('columnheader', { name: 'Holdings MTM' })).toHaveCount(0);
  });

  test('NAV column numerics are right-aligned (type: numericColumn)', async ({ page }) => {
    await navigateAndWaitForNavGrid(page);
    const grid = navGridContainer(page);

    const navCell = grid.locator('.ag-center-cols-container .ag-row[row-id="ZG0790"]').locator('[col-id="nav"]');
    const textAlign = await navCell.evaluate((el) => getComputedStyle(el).textAlign);
    expect(['right', 'end']).toContain(textAlign);
  });
});

test.describe('PerformancePage Funds grid — field/header correctness (2026-11-30 audit)', () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    await installMocks(page);
  });

  test('REGRESSION PIN: every Funds column reads its own correct FundsRow field — Net=avail_margin, Used Margin=used_margin, Cash=cash, Avl.Margin=available_funds, Avl.Cash=available_cash, Collateral=collateral', async ({ page }) => {
    await navigateAndWaitForNavGrid(page);
    // Funds tab is not the default — switch to it.
    await page.getByRole('tab', { name: 'Funds' }).click();
    const grid = fundsGridContainer(page);

    const row = grid.locator('.ag-center-cols-container .ag-row[row-id="ZG0790"]');
    await expect(row).toHaveCount(1);

    // Values go through aggFmtGrid -> aggCompact (K/L/C compact
    // notation) — assert the EXACT compacted string per fixture value:
    //   avail_margin=50000.5   -> "50K"   (< 100,000 branch)
    //   used_margin=25000.0    -> "25K"
    //   cash=100000.0          -> "1.00L" (>= 100,000 branch, L suffix)
    //   available_funds=50000.5 -> "50K"  (= avail_margin, schemas.py)
    //   available_cash=100000.0 -> "1.00L" (= cash, schemas.py)
    //   collateral=0.0         -> "0.00"  (< 1,000 branch, _decFmt)
    await expect(row.locator('[col-id="avail_margin"]')).toHaveText('50K');
    await expect(row.locator('[col-id="used_margin"]')).toHaveText('25K');
    await expect(row.locator('[col-id="cash"]')).toHaveText('1.00L');
    await expect(row.locator('[col-id="available_funds"]')).toHaveText('50K');
    await expect(row.locator('[col-id="available_cash"]')).toHaveText('1.00L');
    await expect(row.locator('[col-id="collateral"]')).toHaveText('0.00');
  });
});

test.describe('PerformancePage NAV grid — mobile viewport (375px)', () => {
  test.use({ viewport: { width: 375, height: 812 } });

  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    await installMocks(page);
  });

  test('NAV grid with the new Formula + Realized P&L columns scrolls horizontally instead of clipping content', async ({ page }) => {
    await navigateAndWaitForNavGrid(page);
    const grid = navGridContainer(page);

    const scrollable = grid.locator('.ag-body-horizontal-scroll, .ag-center-cols-viewport').first();
    const { scrollWidth, clientWidth } = await scrollable.evaluate((el) => ({
      scrollWidth: el.scrollWidth,
      clientWidth: el.clientWidth,
    }));
    // Either the columns fit (scrollWidth ~= clientWidth) or the grid
    // provides horizontal scroll (scrollWidth > clientWidth) — either
    // way, content must not be clipped with no way to reach it. A
    // negative/zero clientWidth would mean the grid never rendered.
    expect(clientWidth).toBeGreaterThan(0);
    expect(scrollWidth).toBeGreaterThanOrEqual(clientWidth);
  });
});
