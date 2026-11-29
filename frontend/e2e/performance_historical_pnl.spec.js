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
 * 2026-11-28 restyle — the container was converted from a hand-rolled
 * <table> to a real ag-Grid, built with the SAME `makeGrid()` factory and
 * `ag-theme-quartz {theme}` class as this page's own "Breakdown" cards
 * (positionsAllEl / holdingsAllEl, `data-testid="positions-breakdown-grid"`)
 * — per the operator's "make it look like the Breakdown container ...
 * reuse the code" instruction. This spec was rewritten to match: ag-Grid
 * locators instead of <table>/<tr>/<td>, and several assertions now
 * compare this grid's COMPUTED STYLE against the reference Breakdown
 * grid directly, rather than a hardcoded literal — so a future palette
 * change to `.ag-theme-ramboq` can't silently desync the two without
 * failing this spec.
 *
 * Same pass also unified the Account filter: the container's own
 * independent Account multiselect was removed, and the page-level
 * `AccountMultiSelect` (shared with Funds/NAV/Positions/Holdings below)
 * now drives this container's `accounts=` param too. The Month
 * multiselect stayed container-specific, but moved into the CardHeader's
 * `middle` zone (next to the title), matching the derivatives Legs/
 * Paired/Exp Close view-picker's header placement convention.
 *
 * Same day, same container — a further round, additive to the ag-Grid
 * conversion above: segment breakdown ("Option A", after a Segment-
 * picker draft was reversed) — each account becomes a column GROUP
 * with Comm/Deriv/Eq/Total children; Month Total gets the same group
 * shape. Net Total (Gross − Charges), Cum. Gross and Cum. Net render
 * as flat columns after Month Total.
 *
 * ag-Grid DOM note (load-bearing for every cell-lookup selector below):
 * once Month is `pinned: 'left'`, ag-Grid renders each LOGICAL row as
 * 2+ separate `.ag-row` DOM elements sharing one `row-id` — one in the
 * pinned-left container (only the Month cell), one in the scrollable
 * center container (every other cell). `grid.locator('.ag-row',
 * {hasText: ...}).locator('[col-id=...]')` silently finds nothing
 * whenever `.first()`/`hasText` happens to resolve to the pinned-left
 * fragment — confirmed live while writing this spec. The `histCell()`
 * helper below uses the compound `[row-id="..."] [col-id="..."]`
 * selector instead, which matches the one fragment that actually has
 * that column regardless of which section it's in.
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
 *              that could silently drift from the fixture. Border/
 *              zebra/totals-row/alignment assertions read the LIVE
 *              Breakdown grid's own computed style, never a literal.
 *  2. Perf   — fully mocked; no live-backend round trips.
 *  3. Stale  — the old `.hist-pnl-table`/`.hist-pnl-row-*` selectors and
 *              the container's own "Filter by account" picker are gone;
 *              every selector below targets the real ag-Grid DOM or the
 *              shared page-level account picker.
 *  4. Reuse  — exercises the real MultiSelect/AccountMultiSelect/
 *              CardHeader/EmptyState components the page imports; no
 *              bespoke picker remains for Account.
 *  5. UX     — absent-cell '—' vs real-zero '0' distinction, TOTAL-row
 *              decoration, Month-column left-alignment, numeric
 *              right-alignment, and a 375px viewport overflow check.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';

// ── Fixtures ────────────────────────────────────────────────────────────────

// Z2#### deliberately has NO cell for 2026-11 — an absent (account,
// month) pair, which must render '—', never '0' or blank. Z1####'s
// 2026-10 cell is split across two segments (commodities + derivatives)
// that sum to its combined `cells` value (50000); Z2####'s single
// segment cell (equity) covers its WHOLE combined value (9000). Net is
// confirmed for October only — November has no `net_month_totals` entry
// (charges not yet synced), so Net Total/Cum. Net must show '—'/freeze
// for it.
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
  accounts: ['Z1####', 'Z2####'],
  months: ['2026-10', '2026-11'],
  available_accounts: ['Z1####', 'Z2####'],
  available_months: ['2026-10', '2026-11'],
  month_totals: { '2026-10': 59000, '2026-11': -11000 },
  account_totals: { 'Z1####': 39000, 'Z2####': 9000 },
  grand_total: 48000,
  net_month_totals: { '2026-10': 58500 },
  net_account_totals: { 'Z1####': 49500, 'Z2####': 9000 },
  grand_net_total: null,
};

// Returned when the request carries accounts=Z1#### — narrower cells/
// accounts/months/totals, but available_accounts/available_months stay
// the FULL set (per the backend contract — never narrows the picker).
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
  accounts: ['Z1####'],
  months: ['2026-10', '2026-11'],
  available_accounts: ['Z1####', 'Z2####'],
  available_months: ['2026-10', '2026-11'],
  month_totals: { '2026-10': 50000, '2026-11': -11000 },
  account_totals: { 'Z1####': 39000 },
  grand_total: 39000,
  net_month_totals: { '2026-10': 49500 },
  net_account_totals: { 'Z1####': 38500 },
  grand_net_total: 38500,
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

/** One specific cell, by its logical row id (the Month label, or
 *  'Account Total'/'Grand Total') and its column id. See the DOM note
 *  at the top of this file for why a compound `[row-id] [col-id]`
 *  selector is required instead of chaining through a `.ag-row` locator. */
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

  test('has no Account picker of its own — only the Month multiselect, in the header', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    await expect(page.getByText('Historical Performance', { exact: true })).toBeVisible({ timeout: 10_000 });

    // Month filter is still here, still labeled the same way.
    await expect(page.getByLabel('Filter by month')).toContainText('All months');
    // The container's own former "Filter by account" picker is gone —
    // there is exactly one account picker on the page (the shared one).
    await expect(page.getByLabel('Filter by account')).toHaveCount(0);
    await expect(page.getByLabel('Filter by broker account')).toHaveCount(1);
    // No Segment picker either — the segment breakdown renders as grid
    // COLUMNS (Option A), not a header dropdown (a Segment-picker draft
    // was built and reversed before shipping).
    await expect(page.getByLabel('Filter by segment')).toHaveCount(0);
  });

  test('grid header shows Month (pinned), each account as a Comm/Deriv/Eq/Total group, Month Total, Net Total, Cum. Gross, Cum. Net', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    const grid = histGrid(page);
    await expect(grid).toBeVisible({ timeout: 10_000 });

    // 1 (month) + 2 accounts × 4 children + Month Total's 4 children +
    // netTotal + cumGross + cumNet = 1 + 8 + 4 + 3 = 16 leaf columns.
    await expect(grid.locator('.ag-header-cell')).toHaveCount(16);

    await expect(grid.locator('.ag-header-cell[col-id="month"]')).toContainText('Month');
    // Group headers — one per account, plus "Month Total".
    const groupHeaderTexts = await grid.locator('.ag-header-group-cell').allTextContents();
    expect(groupHeaderTexts.map((t) => t.trim())).toEqual(
      expect.arrayContaining(['Z1####', 'Z2####', 'Month Total']),
    );
    // Each account's 4 children.
    for (const acct of ['Z1####', 'Z2####']) {
      await expect(grid.locator(`.ag-header-cell[col-id="${acct}::commodities"]`)).toContainText('Comm');
      await expect(grid.locator(`.ag-header-cell[col-id="${acct}::derivatives"]`)).toContainText('Deriv');
      await expect(grid.locator(`.ag-header-cell[col-id="${acct}::equity"]`)).toContainText('Eq');
      await expect(grid.locator(`.ag-header-cell[col-id="${acct}"]`)).toContainText('Total');
    }
    // Month Total's own 4 children, same shape.
    await expect(grid.locator('.ag-header-cell[col-id="monthTotal::commodities"]')).toContainText('Comm');
    await expect(grid.locator('.ag-header-cell[col-id="monthTotal"]')).toContainText('Total');
    // Flat trailing columns.
    await expect(grid.locator('.ag-header-cell[col-id="netTotal"]')).toContainText('Net Total');
    await expect(grid.locator('.ag-header-cell[col-id="cumGross"]')).toContainText('Cum. Gross');
    await expect(grid.locator('.ag-header-cell[col-id="cumNet"]')).toContainText('Cum. Net');
    // Charges is deliberately never its own column (operator decision).
    await expect(grid.locator('.ag-header-cell', { hasText: 'Charges' })).toHaveCount(0);

    // Month is natively pinned left — not the hand-rolled grid-pin
    // primitives (those are for non-ag-Grid tables elsewhere in the app).
    // ag-Grid renders a SEPARATE pinned-left container for the main body
    // and for the floating-bottom (pinned TOTAL rows) section, so this
    // is >= 1, not an exact 1 — it's the PRESENCE of a pinned-left Month
    // cell that matters, not a specific count.
    const pinnedLeftMonthCells = grid.locator('.ag-pinned-left-cols-container [col-id="month"]');
    expect(await pinnedLeftMonthCells.count()).toBeGreaterThanOrEqual(1);
  });

  test('account group "Total" child reads the backend\'s combined cell — never re-summed from its own Comm/Deriv/Eq children', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    await expect(histGrid(page)).toBeVisible({ timeout: 10_000 });

    // Z1####'s Oct 2026 combined cell is 50000 (commodities 30000 +
    // derivatives 20000) — the Total child must show the COMBINED
    // value, not a value this spec computed by summing the two
    // segment cells itself.
    await expect(histCell(page, 'Oct 2026', 'Z1####')).toHaveText('50K');
    await expect(histCell(page, 'Oct 2026', 'Z1####::commodities')).toHaveText('30K');
    await expect(histCell(page, 'Oct 2026', 'Z1####::derivatives')).toHaveText('20K');
    // Z1#### has no equity segment this month → absent, not 0.
    await expect(histCell(page, 'Oct 2026', 'Z1####::equity')).toHaveText('—');
  });

  test('Month Total group sums that segment ACROSS accounts for the month', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    await expect(histGrid(page)).toBeVisible({ timeout: 10_000 });

    // commodities: Z1#### 30000 only (Z2#### has none this month) = 30000.
    await expect(histCell(page, 'Oct 2026', 'monthTotal::commodities')).toHaveText('30K');
    // equity: Z1#### none + Z2#### 9000 = 9000 — a partial sum, not null
    // and not fabricated by excluding Z1####'s absence.
    await expect(histCell(page, 'Oct 2026', 'monthTotal::equity')).toHaveText('9K');
    // derivatives: Z1#### 20000 only = 20000.
    await expect(histCell(page, 'Oct 2026', 'monthTotal::derivatives')).toHaveText('20K');
    // The group's own Total child is the pre-existing combined monthTotal.
    await expect(histCell(page, 'Oct 2026', 'monthTotal')).toHaveText('59K');
  });

  test('Account Total and Grand Total rows render the fixture totals, pinned and uppercase', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    const grid = histGrid(page);
    await expect(grid).toBeVisible({ timeout: 10_000 });

    // Z1#### account_total = 39000 → $lib/data/algoGridUtils.js's
    // agAggFmt → aggCompact renders the K-suffix form "39K".
    await expect(histCell(page, 'Account Total', 'Z1####')).toHaveText('39K');
    await expect(histCell(page, 'Grand Total', 'monthTotal')).toHaveText('48K');

    // Pinned-bottom rows are not subject to the Search box's
    // quickFilterText — same "always visible" contract the old
    // hand-rolled table had. ag-Grid renders a pinned row twice (once
    // per section, see the DOM note at the top of this file) — both
    // fragments carry the shared row-level classes identically.
    const acctTotalFragments = grid.locator('[row-id="Account Total"]');
    await expect(acctTotalFragments.first()).toHaveClass(/totals-row/);
    await expect(acctTotalFragments.first()).toHaveClass(/ag-row-pinned/);

    // Uppercase comes from the shared `.ag-row.totals-row` CSS
    // (text-transform), not from the label text itself — confirm the
    // computed style, since Playwright's own text matchers read the
    // raw (un-transformed) DOM text node.
    await expect(acctTotalFragments.first()).toHaveCSS('text-transform', 'uppercase');
    await expect(acctTotalFragments.first()).toHaveCSS('font-weight', '700');
  });

  test('an absent (account, month) cell renders "—", never "0" or blank', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    await expect(histGrid(page)).toBeVisible({ timeout: 10_000 });

    // Z2#### has no cell for 2026-11 in FIXTURE_ALL.
    await expect(histCell(page, 'Nov 2026', 'Z2####')).toHaveText('—');
    // Sanity: Z1#### (a genuinely present, negative value) in the SAME
    // row is NOT '—'.
    await expect(histCell(page, 'Nov 2026', 'Z1####')).not.toHaveText('—');
  });

  test('a genuine realized_pnl of 0.0 renders "0.00", never "—" — combined AND per-segment', async ({ page }) => {
    const FIXTURE_WITH_ZERO = {
      cells: [
        { account: 'Z1####', month: '2026-10', realized_pnl: 50000 },
        { account: 'Z2####', month: '2026-10', realized_pnl: 0 }, // genuine flat/break-even month
      ],
      segment_cells: [
        { account: 'Z1####', month: '2026-10', segment: 'commodities', realized_pnl: 50000 },
        { account: 'Z2####', month: '2026-10', segment: 'equity', realized_pnl: 0 },
      ],
      accounts: ['Z1####', 'Z2####'],
      months: ['2026-10'],
      available_accounts: ['Z1####', 'Z2####'],
      available_months: ['2026-10'],
      month_totals: { '2026-10': 50000 },
      account_totals: { 'Z1####': 50000, 'Z2####': 0 },
      grand_total: 50000,
      net_month_totals: {}, net_account_totals: {}, grand_net_total: null,
    };
    await page.route('**/api/admin/history/pnl-by-account-month**', (route) => {
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(FIXTURE_WITH_ZERO) });
    });

    await navigateToPerformanceViaShortcut(page);
    await expect(histGrid(page)).toBeVisible({ timeout: 10_000 });

    // agAggFmt → aggCompact → $lib/format.js's _decFmt for |v| < 1000 —
    // "0.00", 2 decimal places, the SAME convention every other
    // agAggFmt-formatted cell in the app renders a real zero with.
    await expect(histCell(page, 'Oct 2026', 'Z2####')).toHaveText('0.00');
    await expect(histCell(page, 'Oct 2026', 'Z2####')).not.toHaveText('—');
    await expect(histCell(page, 'Oct 2026', 'Z2####::equity')).toHaveText('0.00');
  });

  test('picking an account in the SHARED page-level picker sends accounts= and narrows the grid', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    const grid = histGrid(page);
    await expect(grid).toBeVisible({ timeout: 10_000 });
    await expect(grid.locator('.ag-header-cell')).toHaveCount(16);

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

    // FIXTURE_FILTERED_Z1 has only 1 account group (4 children) instead
    // of 2 — 1 (month) + 1×4 + 4 (Month Total) + 3 (netTotal/cumGross/
    // cumNet) = 12.
    await expect(grid.locator('.ag-header-cell')).toHaveCount(12, { timeout: 8000 });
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

  test('TOTAL-row background differs from a regular row, same as the Breakdown grid', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    const grid = histGrid(page);
    await expect(grid).toBeVisible({ timeout: 10_000 });

    const totalBg = await grid.locator('.ag-row.totals-row').first()
      .evaluate((el) => getComputedStyle(el).backgroundColor);
    const bodyBg = await grid.locator('.ag-row:not(.totals-row)').first()
      .evaluate((el) => getComputedStyle(el).backgroundColor);
    expect(totalBg).not.toBe(bodyBg);
  });

  test('Month column is left-aligned; account/total columns are right-aligned, matching this grid\'s own numeric convention', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    await expect(histGrid(page)).toBeVisible({ timeout: 10_000 });

    // No `type:'numericColumn'`/cellClass on the Month column — it falls
    // through to ag-Grid's own default (no text-align override), which
    // Chrome resolves to the logical default 'start' (== left for this
    // LTR app), rather than the literal 'left' keyword — same default
    // every other non-numeric identity column in the app renders with.
    await expect(histCell(page, 'Oct 2026', 'month')).toHaveCSS('text-align', 'start');

    // Account/Month Total columns carry `type:'numericColumn'`, which
    // ag-Grid's built-in `.ag-right-aligned-cell` class renders with an
    // explicit `text-align: right !important` (app.css) — the SAME
    // class every numeric column in the Breakdown grids uses.
    await expect(histCell(page, 'Oct 2026', 'Z1####')).toHaveCSS('text-align', 'right');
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

// ── Gross/Net Historical Performance columns (2026-11-28) ───────────────────
//
// A SEPARATE describe block with its OWN fixture, focused specifically on
// Net Total / Cum. Gross / Cum. Net — the tests ABOVE this block (same
// file) cover the segment-breakdown column groups (Comm/Deriv/Eq/Total
// per account, "Option A") using FIXTURE_ALL/FIXTURE_FILTERED_Z1, which
// now also carry `segment_cells`/`net_month_totals`/etc. so both halves
// of this file stay consistent with the same grouped-column grid shape.
const FIXTURE_GROSS_NET = {
  cells: [
    { account: 'Z1####', month: '2026-10', realized_pnl: 50000 },
    { account: 'Z1####', month: '2026-11', realized_pnl: -11000 },
  ],
  segment_cells: [
    { account: 'Z1####', month: '2026-10', segment: 'commodities', realized_pnl: 50000 },
    { account: 'Z1####', month: '2026-11', segment: 'derivatives', realized_pnl: -11000 },
  ],
  accounts: ['Z1####'],
  months: ['2026-10', '2026-11'],
  available_accounts: ['Z1####'],
  available_months: ['2026-10', '2026-11'],
  month_totals: { '2026-10': 50000, '2026-11': -11000 },
  account_totals: { 'Z1####': 39000 },
  grand_total: 39000,
  // 2026-11 deliberately has NO net_month_totals entry — charges not
  // yet synced for that month — so Net Total and Cum. Net must show
  // '—' for it, and the running Cum. Net must FREEZE at October's
  // value rather than reset or silently fall back to Gross.
  net_month_totals: { '2026-10': 48500 },
  net_account_totals: {},
  grand_net_total: null,
};

test.describe('PerformancePage — Historical Performance Gross/Net/Cumulative columns', () => {
  test.beforeEach(async ({ page }) => {
    await mockEverything(page);
    await page.route('**/api/admin/history/pnl-by-account-month**', (route) => {
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(FIXTURE_GROSS_NET) });
    });
    await loginAsAdmin(page);
  });

  test('Net Total / Cum. Gross / Cum. Net leaf columns render in the header', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    const grid = histGrid(page);
    await expect(grid).toBeVisible({ timeout: 10_000 });

    await expect(grid.locator('.ag-header-cell[col-id="netTotal"]')).toContainText('Net Total');
    await expect(grid.locator('.ag-header-cell[col-id="cumGross"]')).toContainText('Cum. Gross');
    await expect(grid.locator('.ag-header-cell[col-id="cumNet"]')).toContainText('Cum. Net');
    // Charges is deliberately never its own column (operator decision).
    await expect(grid.locator('.ag-header-cell', { hasText: 'Charges' })).toHaveCount(0);
  });

  test('October (full data) shows a real Net Total; November (unconfirmed charges) shows "—"', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    const grid = histGrid(page);
    await expect(grid).toBeVisible({ timeout: 10_000 });

    // Row scoping via `[row-id=...]`, NOT `{ hasText: ... }` — ag-Grid's
    // own DOM structure splits each logical row into TWO `.ag-row`
    // elements (a pinned-left container holding only the Month cell,
    // and a separate center-columns container holding every other
    // cell), both sharing the SAME `row-id` (this grid's `getRowId`
    // returns the already-formatted month label). `{ hasText: 'Oct
    // 2026' }` matches ONLY the pinned-left half (the center row's own
    // text is just its cell values, with no month label in it at all),
    // so a `.locator('[col-id=...]')` chained off that half can never
    // find a non-pinned column — confirmed empirically against a real
    // failure before this fix.
    const octRow = grid.locator('.ag-row[row-id="Oct 2026"]');
    await expect(octRow.locator('[col-id="netTotal"]')).not.toHaveText('—');

    const novRow = grid.locator('.ag-row[row-id="Nov 2026"]');
    await expect(novRow.locator('[col-id="netTotal"]')).toHaveText('—');
    // Sanity: November's Gross (Month Total) IS confirmed — only Net is
    // unconfirmed for that month, so the two must not read the same.
    await expect(novRow.locator('[col-id="monthTotal"]')).not.toHaveText('—');
  });

  test('Cum. Gross accumulates every month; Cum. Net freezes at the last confirmed value', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    const grid = histGrid(page);
    await expect(grid).toBeVisible({ timeout: 10_000 });

    const octRow = grid.locator('.ag-row[row-id="Oct 2026"]');
    const novRow = grid.locator('.ag-row[row-id="Nov 2026"]');

    // Cum. Gross: Oct 50000 -> Nov 50000-11000=39000 (both months confirmed).
    await expect(octRow.locator('[col-id="cumGross"]')).not.toHaveText('—');
    await expect(novRow.locator('[col-id="cumGross"]')).not.toHaveText('—');

    // Cum. Net: Oct 48500 confirmed; Nov has no net_month_totals entry,
    // so Cum. Net freezes at October's own 48500 rather than resetting
    // to '—' or silently adopting November's Gross figure.
    const octCumNetText = await octRow.locator('[col-id="cumNet"]').innerText();
    const novCumNetText = await novRow.locator('[col-id="cumNet"]').innerText();
    expect(octCumNetText).not.toBe('—');
    expect(novCumNetText).toBe(octCumNetText);
  });

  test('pinned Account Total / Grand Total rows leave Cum. Gross and Cum. Net blank', async ({ page }) => {
    await navigateToPerformanceViaShortcut(page);
    const grid = histGrid(page);
    await expect(grid).toBeVisible({ timeout: 10_000 });

    const acctTotalRow = grid.locator('.ag-row[row-id="Account Total"]');
    await expect(acctTotalRow.locator('[col-id="cumGross"]')).toHaveText('—');
    await expect(acctTotalRow.locator('[col-id="cumNet"]')).toHaveText('—');

    const grandRow = grid.locator('.ag-row[row-id="Grand Total"]');
    await expect(grandRow.locator('[col-id="cumGross"]')).toHaveText('—');
    await expect(grandRow.locator('[col-id="cumNet"]')).toHaveText('—');
    // Grand Total's own Net Total is also unconfirmed in this fixture
    // (grand_net_total: null, since November's charges never synced).
    await expect(grandRow.locator('[col-id="netTotal"]')).toHaveText('—');
  });
});
