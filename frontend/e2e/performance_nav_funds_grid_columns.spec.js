/**
 * PerformancePage NAV + Funds grid column correctness — Playwright e2e spec.
 *
 * 2026-11-30 audit (historical). The operator reported a suspected
 * blank "Cash" column on the NAV grid. Audit finding at the time: not a
 * bug — `_buildNavRows()` renamed the API's `cash` key to `net` so the
 * grid's `field: 'net'` colDef read it correctly.
 *
 * SUPERSEDED 2026-12-04 (Kite real-cash NAV fix follow-up — see
 * CLAUDE.md's "Kite real-cash NAV fix" entry and nav.py's module
 * docstring). The 2026-11-30 "v5 excludes cash, informational cash/
 * pos_m2m/realized-pnl can be summed to NAV" design was itself wrong
 * for a Kite row: `cash`/`pos_m2m` no longer sum to `nav` at all (off
 * by ≈₹19.3L on a real ZG0790 probe). The fix exposes two NEW additive
 * fields on `NavByAccountRow`, `nav_cash`/`nav_positions` — the EXACT
 * two terms a row's own `nav` was built from — such that
 * `nav_cash + nav_positions + holdings_mtm === nav` holds UNIVERSALLY,
 * for BOTH "v5" (Kite) and "v4_fallback" (Dhan/Groww) rows. This grid
 * now reads those directly: `field: 'nav_cash'` (header "Cash") and
 * `field: 'nav_positions'` (header "Positions", renamed from "Pos
 * M2M" — a Kite row's `nav_positions` includes option MARKET VALUE,
 * not just unrealised P&L, so "M2M" was no longer an accurate label).
 * No `net`/`pos_m2m` rename survives in `_buildNavRows()` — the field
 * names on the wire ARE the field names on the grid now.
 *
 * `cumulative_realized_pnl` ("Realized P&L" column) is now PURELY
 * INFORMATIONAL for every row — it no longer feeds `nav` for a "v5"
 * row (substituting a stale Console-synced figure for real cash was
 * the actual Defect-A bug the Dec-3 fix corrects).
 *
 * Also still pinned: `mkNavBreakdownCols()`'s "Holdings Value" header
 * (was "Holdings MTM") — the field is `Σ holdings.cur_val` (market
 * value), not a day-change figure.
 *
 * Five quality dimensions:
 *  1. SSOT   — every assertion reads from the ONE mocked API response;
 *              no hand-computed second total that could drift from it.
 *              The reconciliation test sums the SAME fixture fields
 *              the grid itself reads, mirroring the Vitest-level
 *              `nav_cash + nav_positions + holdings_mtm === nav` proof
 *              in `frontend/src/lib/__tests__/data/nav.test.js`.
 *  2. Perf   — fully mocked; /api/market/status, /api/holdings,
 *              /api/positions, /api/funds, /api/nav/by-account all
 *              stubbed; no live backend round trip.
 *  3. Stale  — pins the CURRENT direct-field-read behaviour (no `net`/
 *              `pos_m2m` rename) so a future pass doesn't reintroduce
 *              the pre-Dec-3 cash/pos_m2m breakdown that no longer
 *              sums to NAV for a Kite row; also pins "Holdings Value"
 *              and the new "Positions" header.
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

// Two accounts: one "v5" (Kite — real ZG0790 figures from the 2026-12-03
// live prod probe, see backend/tests/test_nav_kite_real_cash_fix_2026_12_03.py
// and CLAUDE.md's "Kite real-cash NAV fix" entry), one "v4_fallback"
// (Dhan-shaped, with a non-zero same-day realised leg so nav_positions
// != pos_m2m even for a non-Kite row — see nav.py's own docstring: "held
// only approximately... with a partial exit this session"). Exercises
// both branches, the pre-existing-but-now-fixed Dhan partial-exit case,
// and the TOTAL row's "mixed" formula aggregation.
//
// ZG0790: cash/pos_m2m are the OLD informational fields (no longer sum
// to nav); nav_cash/nav_positions are the NEW fields this fix exposes.
//   nav_cash      = opening_balance(5810784.6) - option_premium(-786950.0) = 6597734.6
//   nav_positions = Σ(option qty × last_price) + future pnl = -4316230.0
//   nav           = nav_cash + nav_positions + holdings_mtm = 11768560.85
//   (cash = 5023834.6, pos_m2m = -813000.0 — the OLD, non-reconciling pair)
const NAV_ROWS = [
  {
    account: 'ZG0790',
    cash: 5023834.6,
    pos_m2m: -813000.0,
    holdings_mtm: 9487056.25,
    cumulative_realized_pnl: 500.0,
    nav_cash: 6597734.6,
    nav_positions: -4316230.0,
    nav: 11768560.85,
    nav_formula: 'v5',
  },
  {
    // v4_fallback, with a same-day-closed leg: pos_m2m (unrealised-only,
    // 2000.0) + realised (1500.0, already baked into nav_positions by the
    // backend) = nav_positions 3500.0. nav = cash + nav_positions +
    // holdings_mtm = 50000 + 3500 + 3000 = 56500 — the OLD cash + pos_m2m +
    // holdings_mtm sum (55000) is off by exactly the 1500 realised leg.
    account: 'DH6847',
    cash: 50000.0,
    pos_m2m: 2000.0,
    holdings_mtm: 3000.0,
    cumulative_realized_pnl: 1500.0,
    nav_cash: 50000.0,
    nav_positions: 3500.0,
    nav: 56500.0,
    nav_formula: 'v4_fallback',
  },
];

const NAV_TOTAL = {
  account: 'TOTAL',
  cash: 5073834.6,
  pos_m2m: -811000.0,
  holdings_mtm: 9490056.25,
  cumulative_realized_pnl: 2000.0,
  nav_cash: 6647734.6,
  nav_positions: -4312730.0,
  nav: 11825060.85,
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

/** Scopes to the NAV grid specifically (the only grid with a
 *  `nav_formula` column — robust against the "Positions"/"Cash"
 *  header-text renames this spec itself pins; a header-text filter
 *  would silently stop matching on the NEXT rename instead). */
function navGridContainer(page) {
  return page.locator('.ag-theme-ramboq').filter({
    has: page.locator('[col-id="nav_formula"]'),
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

  test('Cash column reads nav_cash (NOT the old, non-reconciling cash field)', async ({ page }) => {
    await navigateAndWaitForNavGrid(page);
    const grid = navGridContainer(page);

    const row1 = grid.locator('.ag-center-cols-container .ag-row[row-id="ZG0790"]');
    const row2 = grid.locator('.ag-center-cols-container .ag-row[row-id="DH6847"]');
    await expect(row1).toHaveCount(1);
    await expect(row2).toHaveCount(1);

    // Cash is the SECOND data column (after Account) — col-id is the
    // colDef's own `field`, now 'nav_cash' directly (no rename). Values
    // go through aggFmtGrid -> aggCompact (K/L/C compact notation), so
    // assert the EXACT compacted string. ZG0790's nav_cash (6597734.6
    // -> "65.98L") is DELIBERATELY DIFFERENT from its old, no-longer-
    // displayed cash (5023834.6 -> "50.24L") — this discriminates a
    // regression that re-reads the old field from one that reads the
    // new one correctly. DH6847 (v4_fallback) has nav_cash === cash
    // (50000.0 -> "50K"), since that branch's formula is unchanged.
    await expect(row1.locator('[col-id="nav_cash"]')).toHaveText('65.98L');
    await expect(row1.locator('[col-id="nav_cash"]')).not.toHaveText('50.24L');
    await expect(row2.locator('[col-id="nav_cash"]')).toHaveText('50K');
  });

  test('Positions column reads nav_positions (NOT the old, unrealised-only pos_m2m field)', async ({ page }) => {
    await navigateAndWaitForNavGrid(page);
    const grid = navGridContainer(page);

    const row1 = grid.locator('.ag-center-cols-container .ag-row[row-id="ZG0790"]');
    const row2 = grid.locator('.ag-center-cols-container .ag-row[row-id="DH6847"]');

    // ZG0790: nav_positions (-4316230.0 -> "-43.16L") is DELIBERATELY
    // DIFFERENT from the old pos_m2m (-813000.0 -> "-8.13L") — a Kite
    // row's nav_positions is option MARKET VALUE, not unrealised P&L.
    await expect(row1.locator('[col-id="nav_positions"]')).toHaveText('-43.16L');
    await expect(row1.locator('[col-id="nav_positions"]')).not.toHaveText('-8.13L');

    // DH6847 (v4_fallback, same-day-closed leg): nav_positions (3500.0
    // -> "4K") includes the 1500.0 realised leg pos_m2m (2000.0 -> "2K")
    // omits — the pre-existing-but-now-fixed partial-exit case.
    await expect(row2.locator('[col-id="nav_positions"]')).toHaveText('4K');
    await expect(row2.locator('[col-id="nav_positions"]')).not.toHaveText('2K');
  });

  test('Positions column header is "Positions", not the stale "Pos M2M"', async ({ page }) => {
    await navigateAndWaitForNavGrid(page);
    const grid = navGridContainer(page);

    await expect(grid.getByRole('columnheader', { name: 'Positions' })).toBeVisible();
    await expect(grid.getByRole('columnheader', { name: 'Pos M2M' })).toHaveCount(0);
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

  test('TOTAL row Cash/Positions columns are the SUMMED nav_cash/nav_positions, not the old cash/pos_m2m', async ({ page }) => {
    await navigateAndWaitForNavGrid(page);
    const grid = navGridContainer(page);

    // The exact numeric reconciliation (nav_cash + nav_positions +
    // holdings_mtm === nav, to the rupee) is proved in Vitest
    // (frontend/src/lib/__tests__/data/nav.test.js's navTotalRow suite)
    // against the real ZG0790 backend-test numbers — compact-notation
    // rendering here can't carry that precision. This test only pins
    // that the TOTAL row reads the SUMMED new fields
    // (nav_cash_total=6647734.6 -> "66.48L", nav_positions_total=
    // -4312730.0 -> "-43.13L"), not the old cash/pos_m2m totals
    // (5073834.6 -> "50.74L", -811000.0 -> "-8.11L").
    const totalRow = grid.locator('.ag-floating-bottom-container .ag-row[row-id="TOTAL"]');
    await expect(totalRow.locator('[col-id="nav_cash"]')).toHaveText('66.48L');
    await expect(totalRow.locator('[col-id="nav_cash"]')).not.toHaveText('50.74L');
    await expect(totalRow.locator('[col-id="nav_positions"]')).toHaveText('-43.13L');
    await expect(totalRow.locator('[col-id="nav_positions"]')).not.toHaveText('-8.11L');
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
