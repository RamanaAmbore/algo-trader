/**
 * performance_breakdown_positions_symbol_column.spec.js — lock-in guard
 * for the Positions tab's "Breakdown" grid (PerformancePage.svelte,
 * `positionsAllEl` / `data-testid="positions-breakdown-grid"`) on the
 * public /performance page.
 *
 * Context: an operator bug report claimed the Symbol column is missing
 * when the page's Positions/Holdings tab toggle is on Positions. A live
 * probe against both dev.ramboq.com and ramboq.com (desktop 1280px and
 * mobile 360px) found the column present and rendering real
 * tradingsymbol text in every case — `positionsCols` (PerformancePage.
 * svelte) already defines `{ field: 'tradingsymbol', headerName:
 * 'Symbol', pinned: 'left', ... }` via `positionsSymbolCol`, wired into
 * `positionsAllGrid` at grid-creation time. No code change was made.
 * This spec locks the NOT-REPRODUCED state in so a future refactor of
 * `positionsCols` / `makeGrid()` / the tab-switch wiring cannot silently
 * drop the column again.
 *
 * Five quality dimensions (per project convention):
 *  1. SSOT   — asserts against the one mocked /api/positions fixture;
 *              the symbol text asserted is the exact fixture value.
 *  2. Perf   — fully mocked, no live-backend round trip.
 *  3. Stale  — targets the current `data-testid`/`col-id` DOM, same
 *              convention as performance_historical_pnl.spec.js.
 *  4. Reuse  — reuses the real tab toggle, CardHeader and AG Grid the
 *              page already renders; no bespoke stand-in markup.
 *  5. UX     — covers both the Holdings→Positions default state and an
 *              explicit Holdings round-trip, at a mobile (360px) and a
 *              desktop (1280px) viewport, so a column dropped only on
 *              one breakpoint would still be caught.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';

const WHOAMI_ADMIN = {
  username: 'rambo', role: 'admin', display_name: 'Rambo',
  caps: ['view_audit', 'view_pulse', 'view_market_summary', 'view_aggregate', 'view_nav'],
};

// Deterministic, realistic rows — mirrors the real /api/positions shape
// (see backend/api/routes/positions.py: tradingsymbol/exchange/account/
// quantity/average_price/last_price/close_price/day_change_val/
// day_change_percentage/pnl/pnl_percentage).
const POSITIONS_FIXTURE = {
  rows: [
    {
      tradingsymbol: 'RELIANCE', exchange: 'NSE', account: 'Z1####', product: 'MIS',
      quantity: 10, average_price: 2500, last_price: 2550, close_price: 2500,
      day_change_val: 500, day_change_percentage: 2.0, pnl: 500, pnl_percentage: 2.0,
    },
    {
      tradingsymbol: 'NIFTY26DEC24000CE', exchange: 'NFO', account: 'Z1####', product: 'NRML',
      quantity: 50, average_price: 120, last_price: 135, close_price: 120,
      day_change_val: 750, day_change_percentage: 12.5, pnl: 750, pnl_percentage: 12.5,
    },
  ],
  summary: [],
};

const HOLDINGS_FIXTURE = {
  rows: [
    {
      tradingsymbol: 'INFY', exchange: 'NSE', account: 'Z1####',
      quantity: 5, average_price: 1400, last_price: 1420, close_price: 1400,
      day_change_val: 100, day_change_percentage: 1.43, pnl: 100, pnl_percentage: 1.43,
      inv_val: 7000, cur_val: 7100,
    },
  ],
  summary: [],
};

/** Mocks every /api/** call the (algo) shell + PerformancePage touch. */
async function mockEverything(page) {
  await page.route('**/api/**', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: [], total: 0, items: [], accounts: [] }),
    });
  });

  await page.route('**/api/auth/whoami**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(WHOAMI_ADMIN) });
  });

  await page.route('**/api/positions**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(POSITIONS_FIXTURE) });
  });

  await page.route('**/api/holdings**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(HOLDINGS_FIXTURE) });
  });
}

/** Same real `g v` shortcut the historical-pnl spec uses — preserves the
 *  userRole/userCaps singleton stores across the (algo)→(public) switch. */
async function navigateToPerformanceViaShortcut(page) {
  await page.goto(`${BASE}/automation`, { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.lp-header-wrap').first()).toBeVisible({ timeout: 15_000 });
  await page.waitForTimeout(300);
  await page.keyboard.press('g');
  await page.keyboard.press('v');
  await page.waitForURL('**/performance', { timeout: 10_000 });
}

function positionsBreakdownGrid(page) {
  return page.locator('[data-testid="positions-breakdown-grid"]');
}

function holdingsBreakdownGrid(page) {
  return page.locator('[data-testid="holdings-breakdown-grid"]');
}

async function switchToHoldingsTab(page) {
  await page.locator('.tabs-row').locator('button[role="tab"]').nth(1).click();
}

for (const vp of [
  { name: 'desktop (1280px)', width: 1280, height: 900 },
  { name: 'mobile (360px)',   width: 360,  height: 800 },
]) {
  test.describe(`PerformancePage — Breakdown grid Symbol column (Positions mode, ${vp.name})`, () => {
    test.beforeEach(async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await mockEverything(page);
      await loginAsAdmin(page);
    });

    test('Positions tab (default) — Breakdown grid shows a Symbol column with real tradingsymbol text', async ({ page }) => {
      await navigateToPerformanceViaShortcut(page);

      const grid = positionsBreakdownGrid(page);
      await expect(grid.locator('.ag-root')).toBeVisible({ timeout: 15_000 });

      // Column present at all — col-id, not just header label, so a
      // renamed-but-present column still satisfies this structural check.
      const colIds = await grid.locator('.ag-header-cell').evaluateAll(
        (els) => els.map((e) => e.getAttribute('col-id')),
      );
      expect(colIds).toContain('tradingsymbol');

      // Header renders "Symbol".
      const symHeader = grid.locator('.ag-header-cell[col-id="tradingsymbol"]');
      await expect(symHeader).toContainText('Symbol');

      // Real tradingsymbol text from the mocked fixture, not blank.
      const symCells = grid.locator('.ag-cell[col-id="tradingsymbol"]');
      await expect(symCells.first()).toBeVisible();
      const texts = await symCells.allTextContents();
      expect(texts.some((t) => t.includes('RELIANCE'))).toBe(true);
      // Every data row (excluding the pinned TOTAL row) has non-blank text.
      for (const t of texts) {
        expect(t.trim().length).toBeGreaterThan(0);
      }
    });

    test('Holdings tab — Breakdown grid keeps its own Symbol column (reference) and Positions keeps its Symbol column on switch-back', async ({ page }) => {
      await navigateToPerformanceViaShortcut(page);

      await switchToHoldingsTab(page);
      const hGrid = holdingsBreakdownGrid(page);
      await expect(hGrid.locator('.ag-root')).toBeVisible({ timeout: 15_000 });
      const hColIds = await hGrid.locator('.ag-header-cell').evaluateAll(
        (els) => els.map((e) => e.getAttribute('col-id')),
      );
      expect(hColIds).toContain('tradingsymbol');
      const hSymCells = hGrid.locator('.ag-cell[col-id="tradingsymbol"]');
      const hTexts = await hSymCells.allTextContents();
      expect(hTexts.some((t) => t.includes('INFY'))).toBe(true);

      // Switch back to Positions — Symbol column must still be present.
      await page.locator('.tabs-row').locator('button[role="tab"]').nth(0).click();
      const pGrid = positionsBreakdownGrid(page);
      await expect(pGrid.locator('.ag-root')).toBeVisible({ timeout: 15_000 });
      const pColIds = await pGrid.locator('.ag-header-cell').evaluateAll(
        (els) => els.map((e) => e.getAttribute('col-id')),
      );
      expect(pColIds).toContain('tradingsymbol');
      const pSymCells = pGrid.locator('.ag-cell[col-id="tradingsymbol"]');
      const pTexts = await pSymCells.allTextContents();
      expect(pTexts.some((t) => t.includes('RELIANCE'))).toBe(true);
    });
  });
}
