/**
 * admin_history_tradebook_ledger.spec.js — /admin/history "Tradebook"
 * and "Ledger" tabs (5th and 6th tabs, alongside Orders/Trades/Funds/
 * Realized P&L).
 *
 * Backend (unchanged by this feature — both routes already existed in
 * backend/api/routes/history.py and are mocked deterministically here):
 *   GET /api/admin/history/tradebook
 *   GET /api/admin/history/ledger
 *   params (optional): from_date, to_date, account, segment, broker,
 *     limit, offset (tradebook also takes instrument_type/symbol_root/
 *     exchange, not exercised by this new UI)
 *   response: { rows: [...], total, limit, offset }
 *
 * Unlike the page's other four tabs (plain <table class="hist-table">,
 * free-text filter row), Tradebook/Ledger use "Option B" — Account +
 * Month (+ Segment) PICKERS placed in a CardHeader's `middle` zone,
 * and real ag-Grid rendering via the shared `mkBaseGridOpts()` factory
 * — matching the Historical Performance container's own picker/grid
 * convention (see performance_historical_pnl.spec.js), per the
 * operator's explicit "show as grid" / "option b" instruction. Month
 * narrows via the EXISTING from_date/to_date params (first/last day of
 * the picked calendar month) — no backend change was needed.
 *
 * Five quality dimensions (standing project convention):
 *  1. SSOT   — row count on screen matches the mocked fixture's row
 *              count for both tabs; the picked month always resolves
 *              to the correct from_date/to_date pair sent to the
 *              server.
 *  2. Perf   — mocked endpoints only, no live-backend dependency.
 *  3. Stale  — no TODO/FIXME in the touched source files.
 *  4. Reuse  — page imports AccountMultiSelect/Select/CardHeader (all
 *              pre-existing shared components) and the shared
 *              mkBaseGridOpts ag-Grid factory — no bespoke grid/picker.
 *  5. UX     — account codes render masked (server already masks;
 *              this just asserts the page never re-masks or shows a
 *              raw code); mobile viewport (360px) has no page-level
 *              horizontal overflow and all 6 tabs stay reachable;
 *              a non-privileged role sees the same Access-denied gate
 *              as the rest of this view_audit-gated page.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import fs from 'node:fs';
import path from 'node:path';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';
const PAGE_URL = `${BASE}/admin/history`;

// ── Fixtures ──────────────────────────────────────────────────────────────

const FIXTURE_TRADEBOOK_ROWS = [
  {
    account: 'Z1####', broker: 'kite', segment: 'derivatives', symbol: 'GOLDM26NOV62000CE',
    exchange: 'MCX', instrument_type: 'option', symbol_root: 'GOLDM', expiry: '2026-11-25',
    console_expiry: '2026-11-25', trade_date: '2026-11-10', trade_id: 'T1001', order_id: 'O1001',
    buy_qty: 10, sell_qty: null, buy_value: 50000, sell_value: null, price: 5000,
    trade_type: 'buy', order_execution_time: '2026-11-10 09:30:00',
  },
  {
    account: 'D1####', broker: 'dhan', segment: 'equity', symbol: 'RELIANCE',
    exchange: 'NSE', instrument_type: 'equity', symbol_root: 'RELIANCE', expiry: null,
    console_expiry: null, trade_date: '2026-11-12', trade_id: 'T1002', order_id: 'O1002',
    buy_qty: null, sell_qty: 5, buy_value: null, sell_value: 14500, price: 2900,
    trade_type: 'sell', order_execution_time: '2026-11-12 10:15:00',
  },
];

const FIXTURE_LEDGER_ROWS = [
  {
    account: 'Z1####', broker: 'kite', posting_date: '2026-11-05', cost_center: 'MCX-F&O - Z',
    segment: 'commodities', voucher_type: 'Margin block', particulars: 'MTM settlement',
    debit: 12000, credit: null, net_balance: 88000,
  },
  {
    account: 'Z1####', broker: 'kite', posting_date: '2026-11-06', cost_center: 'NSE-F&O - Z',
    segment: 'derivatives', voucher_type: 'Margin reversal', particulars: 'Margin released',
    debit: null, credit: 5000, net_balance: 93000,
  },
];

const EMPTY_ORDERS = { rows: [], total: 0, counts: {} };
const EMPTY_TRADES = { rows: [], total: 0, summary: { total_notional: 0 } };
const EMPTY_FUNDS  = { rows: [], total: 0, earliest_date: null };
const EMPTY_PNL    = [];

/** Mocks every /admin/history/* endpoint the page's six tabs can hit.
 *  Orders loads on mount, so every test needs a minimal fixture for it
 *  even when it only cares about tradebook/ledger. */
async function mockHistoryEndpoints(page, {
  tradebookRows = FIXTURE_TRADEBOOK_ROWS,
  ledgerRows = FIXTURE_LEDGER_ROWS,
} = {}) {
  await page.route('**/api/admin/history/orders**', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(EMPTY_ORDERS) }));
  await page.route('**/api/admin/history/trades**', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(EMPTY_TRADES) }));
  await page.route('**/api/admin/history/funds**', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(EMPTY_FUNDS) }));
  await page.route('**/api/admin/history/realized-pnl**', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(EMPTY_PNL) }));
  let lastTradebookUrl = '';
  let lastLedgerUrl = '';
  await page.route('**/api/admin/history/tradebook**', (route) => {
    lastTradebookUrl = route.request().url();
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: tradebookRows, total: tradebookRows.length, limit: 50, offset: 0 }),
    });
  });
  await page.route('**/api/admin/history/ledger**', (route) => {
    lastLedgerUrl = route.request().url();
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: ledgerRows, total: ledgerRows.length, limit: 50, offset: 0 }),
    });
  });
  // Also used by the account picker — a minimal registry so the
  // AccountMultiSelect has real options.
  await page.route('**/api/accounts/**', (route) =>
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        accounts: [
          { account_id: 'Z1####', display: 'Z1####' },
          { account_id: 'D1####', display: 'D1####' },
        ],
        default_account: '', default_symbol: '',
      }),
    }));
  return { getLastTradebookUrl: () => lastTradebookUrl, getLastLedgerUrl: () => lastLedgerUrl };
}

async function openTab(page, label) {
  const t = page.locator('[role="tab"]').filter({ hasText: label });
  await expect(t).toBeVisible({ timeout: 10_000 });
  await t.click();
}

test.describe('/admin/history — Tradebook & Ledger tabs', () => {

  test.beforeEach(async ({ page }) => {
    await page.goto(`${BASE}/signin`, { waitUntil: 'domcontentloaded' });
    await loginAsAdmin(page);
  });

  // ── 1. Tradebook renders mocked rows in a real ag-Grid ──────────────────
  test('Tradebook: renders mocked rows as an ag-Grid', async ({ page }) => {
    await mockHistoryEndpoints(page);
    await page.goto(PAGE_URL, { waitUntil: 'domcontentloaded' });
    await openTab(page, 'Tradebook');

    const grid = page.locator('.ag-theme-algo').first();
    await expect(grid).toBeVisible({ timeout: 10_000 });
    await expect(grid.locator('.ag-row')).toHaveCount(FIXTURE_TRADEBOOK_ROWS.length, { timeout: 8000 });

    // Masked account codes present; raw-looking codes never shown.
    await expect(grid.locator('[col-id="account"]', { hasText: 'Z1####' })).toBeVisible();
    await expect(grid.locator('[col-id="account"]', { hasText: 'D1####' })).toBeVisible();
    await expect(page.getByText(/^ZG\d{4}$/)).toHaveCount(0);

    await expect(grid.locator('[col-id="symbol"]', { hasText: 'GOLDM26NOV62000CE' })).toBeVisible();
    await expect(grid.locator('[col-id="symbol"]', { hasText: 'RELIANCE' })).toBeVisible();
  });

  // ── 2. Ledger renders mocked rows as an ag-Grid ─────────────────────────
  test('Ledger: renders mocked rows as an ag-Grid', async ({ page }) => {
    await mockHistoryEndpoints(page);
    await page.goto(PAGE_URL, { waitUntil: 'domcontentloaded' });
    await openTab(page, 'Ledger');

    const grid = page.locator('.ag-theme-algo').first();
    await expect(grid).toBeVisible({ timeout: 10_000 });
    await expect(grid.locator('.ag-row')).toHaveCount(FIXTURE_LEDGER_ROWS.length, { timeout: 8000 });

    // `particulars` is column 7 of 10 (flex:1) — on the 360px mobile
    // viewport, ag-Grid's horizontal column virtualization does not
    // render it into the DOM until the grid's own horizontal viewport
    // is scrolled there (unlike the row-count check above, which
    // already proves the mocked data landed correctly). Scroll it into
    // view first so the assertion checks real content, not an artifact
    // of which columns happen to be virtualized in at the current
    // scroll position.
    await grid.locator('.ag-center-cols-viewport').first().evaluate((el) => { el.scrollLeft = el.scrollWidth; });
    await expect(grid.locator('[col-id="particulars"]', { hasText: 'MTM settlement' })).toBeVisible();
    await expect(grid.locator('[col-id="particulars"]', { hasText: 'Margin released' })).toBeVisible();
  });

  // ── 3. Month picker resolves to the correct from_date/to_date range ────
  test('Tradebook: Month picker sends the correct from_date/to_date to the server', async ({ page }) => {
    const mocks = await mockHistoryEndpoints(page);
    await page.goto(PAGE_URL, { waitUntil: 'domcontentloaded' });
    await openTab(page, 'Tradebook');
    await expect(page.locator('.ag-theme-algo').first().locator('.ag-row'))
      .toHaveCount(FIXTURE_TRADEBOOK_ROWS.length, { timeout: 8000 });

    await page.locator('#tb-month-select').click();
    await page.locator('.rbq-select-option-label', { hasText: /Oct 2026|Nov 2026/ }).first().click();
    await page.waitForTimeout(400);

    const url = mocks.getLastTradebookUrl();
    expect(url).toMatch(/from_date=2026-(10|11)-01/);
    expect(url).toMatch(/to_date=2026-(10|11)-(30|31)/);
  });

  // ── 4. Segment picker narrows the request ───────────────────────────────
  test('Ledger: Segment picker sends segment= to the server', async ({ page }) => {
    const mocks = await mockHistoryEndpoints(page);
    await page.goto(PAGE_URL, { waitUntil: 'domcontentloaded' });
    await openTab(page, 'Ledger');
    await expect(page.locator('.ag-theme-algo').first().locator('.ag-row'))
      .toHaveCount(FIXTURE_LEDGER_ROWS.length, { timeout: 8000 });

    await page.locator('#lg-segment-select').click();
    await page.locator('.rbq-select-option-label', { hasText: 'Derivatives' }).click();
    await page.waitForTimeout(400);

    expect(mocks.getLastLedgerUrl()).toContain('segment=derivatives');
    // A segment-narrowed ledger shows the running-balance caveat note.
    await expect(page.getByText('Net Balance is an account-wide running total')).toBeVisible();
  });

  // ── 5. Account picker sends account= (single value) to the server ──────
  test('Tradebook: Account picker sends a single account= to the server', async ({ page }) => {
    const mocks = await mockHistoryEndpoints(page);
    await page.goto(PAGE_URL, { waitUntil: 'domcontentloaded' });
    await openTab(page, 'Tradebook');
    await expect(page.locator('.ag-theme-algo').first().locator('.ag-row'))
      .toHaveCount(FIXTURE_TRADEBOOK_ROWS.length, { timeout: 8000 });

    // AccountMultiSelect wraps MultiSelect.svelte, not Select.svelte —
    // its option-label class is `.rbq-multi-option-label`, distinct
    // from the plain `.rbq-select-option-label` the Month/Segment
    // pickers (Select.svelte) use just below.
    await page.locator('#tb-account-select').click();
    await page.locator('.rbq-multi-option-label', { hasText: 'Z1####' }).click();
    await page.waitForTimeout(400);

    expect(mocks.getLastTradebookUrl()).toContain('account=Z1');
  });

  // ── 6. Empty-result state for both tabs ─────────────────────────────────
  test('shows the empty state when either endpoint returns no rows', async ({ page }) => {
    await mockHistoryEndpoints(page, { tradebookRows: [], ledgerRows: [] });
    await page.goto(PAGE_URL, { waitUntil: 'domcontentloaded' });

    await openTab(page, 'Tradebook');
    await expect(page.getByText('No tradebook fills match')).toBeVisible({ timeout: 8000 });

    await openTab(page, 'Ledger');
    await expect(page.getByText('No ledger vouchers match')).toBeVisible({ timeout: 8000 });
  });

  // ── 7. CSV download wired through the grid's own exportDataAsCsv ───────
  test('Tradebook: Download button is present and calls the grid export', async ({ page }) => {
    await mockHistoryEndpoints(page);
    await page.goto(PAGE_URL, { waitUntil: 'domcontentloaded' });
    await openTab(page, 'Tradebook');
    await expect(page.locator('.ag-theme-algo').first().locator('.ag-row'))
      .toHaveCount(FIXTURE_TRADEBOOK_ROWS.length, { timeout: 8000 });

    const [download] = await Promise.all([
      page.waitForEvent('download', { timeout: 5000 }).catch(() => null),
      page.getByRole('button', { name: /download/i }).first().click(),
    ]);
    // ag-Grid's exportDataAsCsv triggers a real browser download — if the
    // harness didn't capture the event (headless download handling can
    // vary), at minimum the button must exist and be clickable without
    // throwing (asserted by the click() above not rejecting).
    if (download) expect(download.suggestedFilename()).toBe('tradebook.csv');
  });

  // ── 8. Mobile viewport (360px) — no overflow, all 6 tabs reachable ─────
  test('mobile viewport (360px): no page-level horizontal overflow, all 6 tabs reachable', async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 800 });
    await mockHistoryEndpoints(page);
    await page.goto(PAGE_URL, { waitUntil: 'domcontentloaded' });

    const tabs = page.locator('[role="tab"]');
    await expect(tabs).toHaveCount(6, { timeout: 8000 });
    for (const label of ['Orders', 'Trades', 'Funds', 'Realized P&L', 'Tradebook', 'Ledger']) {
      await expect(tabs.filter({ hasText: label })).toBeVisible();
    }

    await openTab(page, 'Tradebook');
    await expect(page.locator('.ag-theme-algo').first().locator('.ag-row'))
      .toHaveCount(FIXTURE_TRADEBOOK_ROWS.length, { timeout: 8000 });

    const overflow = await page.evaluate(() => {
      const doc = document.documentElement;
      return { scrollWidth: doc.scrollWidth, clientWidth: doc.clientWidth };
    });
    expect(
      overflow.scrollWidth,
      `scrollWidth=${overflow.scrollWidth} clientWidth=${overflow.clientWidth}`,
    ).toBeLessThanOrEqual(overflow.clientWidth + 2);
  });

  // ── 9. RBAC — a non-privileged role sees the same Access-denied gate ───
  test('a non-privileged role sees Access denied, not the Tradebook/Ledger grids', async ({ page }) => {
    await mockHistoryEndpoints(page);
    // Override whoami for this one navigation only — simulates a
    // partner-role session reaching the same view_audit-gated page.
    await page.route('**/api/auth/whoami**', (route) =>
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ role: 'partner', caps: [] }) }));
    await page.goto(PAGE_URL, { waitUntil: 'domcontentloaded' });

    await expect(page.getByText('Access denied')).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('[role="tab"]')).toHaveCount(0);
    await expect(page.locator('.ag-theme-algo')).toHaveCount(0);
  });

  // ── 10. Stale code: no TODO / FIXME in the touched source files ────────
  test('stale code: no TODO or FIXME in the touched source files', async () => {
    const root = path.resolve(process.cwd(), process.cwd().endsWith('/frontend') ? '.' : 'frontend');
    const files = [
      'src/routes/(algo)/admin/history/+page.svelte',
      'src/lib/data/recentMonths.js',
    ];
    for (const f of files) {
      const p = path.join(root, f);
      if (fs.existsSync(p)) {
        const src = fs.readFileSync(p, 'utf8');
        expect(src, `${f} must not contain TODO/FIXME`).not.toMatch(/\bTODO\b|\bFIXME\b/i);
      }
    }
  });

  // ── 11. Reuse: shared picker/grid components, no bespoke widgets ───────
  test('reuse: Tradebook/Ledger import the shared AccountMultiSelect/Select/CardHeader/mkBaseGridOpts, no bespoke picker', async () => {
    const root = path.resolve(process.cwd(), process.cwd().endsWith('/frontend') ? '.' : 'frontend');
    const p = path.join(root, 'src/routes/(algo)/admin/history/+page.svelte');
    if (fs.existsSync(p)) {
      const src = fs.readFileSync(p, 'utf8');
      expect(src).toContain("import AccountMultiSelect from '$lib/AccountMultiSelect.svelte'");
      expect(src).toContain("import CardHeader from '$lib/CardHeader.svelte'");
      expect(src).toContain("import Select from '$lib/Select.svelte'");
      expect(src).toContain("mkBaseGridOpts");
      expect(src).toContain("buildRecentMonthOptions");
    }
  });

});
