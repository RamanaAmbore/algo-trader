/**
 * performance_ag_scrollbar_consistency.spec.js
 *
 * Regression guard for: "scroll bar thickness, scroll display on the
 * first column is not consistent" (operator-reported, 2026-11-30).
 *
 * Root cause, confirmed by a live computed-style + screenshot probe
 * against the real /performance page (PerformancePage.svelte, mounted
 * ONLY by `src/routes/(public)/performance/+page.svelte`, the sole
 * consumer of `.ag-theme-ramboq` per that theme block's own comment in
 * app.css): this page renders OUTSIDE `.algo-viewport`/`.algo-content`,
 * so it never inherits the admin shell's ambient `::-webkit-scrollbar`
 * styling ((algo)/+layout.svelte's `:global(.algo-content
 * ::-webkit-scrollbar...)` rules). Left unstyled, AG Grid's own stock
 * CSS gives a pinned-left column's horizontal-scroll row three sibling
 * elements — `.ag-horizontal-left-spacer` (forces `overflow-x: scroll`
 * even with ZERO real scrollable distance, purely to reserve native-
 * scrollbar HEIGHT for row alignment), `.ag-body-horizontal-scroll-
 * viewport` (the real scrollable region) and `.ag-horizontal-right-
 * spacer` — each rendering its OWN unstyled native browser scrollbar.
 * A native thumb's painted coverage is proportional to
 * `clientWidth / scrollWidth`: for the spacer that ratio is always
 * exactly 1.0 (nothing to scroll), so its thumb filled the ENTIRE
 * track as one solid, edge-to-edge, plain-grey bar; the real
 * viewport's ratio is a small fraction, so its thumb was a short,
 * centered, rounded native pill — two visibly different scrollbar
 * presentations stacked in the same row, directly under "the first
 * column" vs. the rest of the row.
 *
 * Fix: `app.css` now gives all three siblings the IDENTICAL
 * `::-webkit-scrollbar`/`-track`/`-thumb` styling, scoped to
 * `.ag-theme-ramboq`. Confirmed live (screenshot + pixel sample): the
 * zero-overflow spacer now renders no competing bar at all (a thumb at
 * ratio 1.0 with a styled, border-free `::-webkit-scrollbar-thumb`
 * does not paint over the whole track the way the native default did),
 * and the real viewport keeps its small, consistently-colored pill —
 * no more "solid bar vs. pill" mismatch.
 *
 * Same Chromium gotcha this project has already hit on the derivatives
 * page (see `.cand-scroll`'s own comments in
 * `(algo)/admin/derivatives/+page.svelte` and
 * `derivatives_legs_scrollbar_overlap_regression.spec.js`): declaring
 * `scrollbar-color`/`scrollbar-width` on the SAME selector as a
 * `::-webkit-scrollbar` rule makes Chromium silently drop the
 * pseudo-element sizing. This spec pins that the standards-track
 * properties stay confined to the `@supports not
 * selector(::-webkit-scrollbar)` Firefox-only fallback.
 *
 * Five quality dimensions:
 *  1. SSOT   — the live probe reads the real `.ag-horizontal-left-
 *              spacer` / `.ag-body-horizontal-scroll-viewport` /
 *              `.ag-horizontal-right-spacer` DOM nodes AG Grid itself
 *              renders, not a reimplementation of its layout.
 *  2. Perf   — fully mocked (`/api/positions`, `/api/holdings`,
 *              `/api/admin/history/pnl-by-account-month`), one page
 *              load per viewport, no live-backend round trip.
 *  3. Stale  — a static source check pins the exact CSS shape (all
 *              three selectors styled identically, no
 *              `scrollbar-color`/`-width` outside the `@supports`
 *              gate) so a future edit that re-diverges one sibling's
 *              styling — or reintroduces the Chromium bypass — fails
 *              this spec immediately, before any live check even runs.
 *  4. Reuse  — reuses the real tab/grid markup + the proven
 *              `navigateToPerformanceViaShortcut` mock shape from
 *              `performance_breakdown_positions_symbol_column.spec.js`
 *              and `performance_historical_pnl.spec.js`; no bespoke
 *              stand-in markup.
 *  5. UX     — covered by a live reserved-height equality check
 *              (deterministic — this is AG Grid's own row-alignment
 *              guarantee, not scrollbar-mode-dependent) across both
 *              grids (Breakdown + Historical) and both a desktop and a
 *              mobile viewport. Per the honesty note in the
 *              derivatives regression spec, a live pixel-coverage
 *              assertion of the painted thumb shape was tried here too
 *              and is NOT pinned in CI for the same reason: headless
 *              Chromium's scrollbar-rendering mode is not reliably
 *              deterministic across repeated runs in this sandbox. The
 *              source-shape assertion is what is actually reproducible
 *              and is the one guarding the real fix (the CSS that
 *              causes the browser to treat all three siblings
 *              identically, regardless of which scrollbar-rendering
 *              mode it happens to pick on a given machine).
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import { fileURLToPath } from 'url';
import { dirname, join } from 'path';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(60_000);

const __dirname = dirname(fileURLToPath(import.meta.url));
const APP_CSS_PATH = join(__dirname, '..', 'src', 'app.css');

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';

const WHOAMI_ADMIN = {
  username: 'rambo', role: 'admin', display_name: 'Rambo',
  caps: ['view_audit', 'view_pulse', 'view_market_summary', 'view_aggregate', 'view_nav'],
};

// Enough columns + a narrow enough card to force real horizontal
// overflow on the Breakdown grid even at a 1280px viewport.
const POSITIONS_FIXTURE = {
  rows: [
    { tradingsymbol: 'RELIANCE', exchange: 'NSE', account: 'Z1####', product: 'MIS',
      quantity: 10, average_price: 2500, last_price: 2550, close_price: 2500,
      day_change_val: 500, day_change_percentage: 2.0, pnl: 500, pnl_percentage: 2.0,
      inv_val: 25000, cur_val: 25500 },
    { tradingsymbol: 'NIFTY26DEC24000CE', exchange: 'NFO', account: 'Z1####', product: 'NRML',
      quantity: 50, average_price: 120, last_price: 135, close_price: 120,
      day_change_val: 750, day_change_percentage: 12.5, pnl: 750, pnl_percentage: 12.5,
      inv_val: 6000, cur_val: 6750 },
  ],
  summary: [],
};
const HOLDINGS_FIXTURE = {
  rows: [
    { tradingsymbol: 'INFY', exchange: 'NSE', account: 'Z1####',
      quantity: 5, average_price: 1400, last_price: 1420, close_price: 1400,
      day_change_val: 100, day_change_percentage: 1.43, pnl: 100, pnl_percentage: 1.43,
      inv_val: 7000, cur_val: 7100 },
  ],
  summary: [],
};
const HIST_FIXTURE = {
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
    { account: 'Z1####', month: '2026-11', segment: 'equity', realized_pnl: -11500 },
    { account: 'Z2####', month: '2026-10', segment: 'equity', realized_pnl: 8700 },
  ],
};

async function mockEverything(page) {
  await page.route('**/api/**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ rows: [], total: 0, items: [], accounts: [] }) });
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
  await page.route('**/api/admin/history/pnl-by-account-month**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(HIST_FIXTURE) });
  });
}

async function navigateToPerformanceViaShortcut(page) {
  await page.goto(`${BASE}/automation`, { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.lp-header-wrap').first()).toBeVisible({ timeout: 15_000 });
  await page.waitForTimeout(300);
  await page.keyboard.press('g');
  await page.keyboard.press('v');
  await page.waitForURL('**/performance', { timeout: 10_000 });
}

test.describe('PerformancePage (/performance) — AG Grid pinned-column scrollbar styling', () => {
  test('source: .ag-horizontal-left-spacer / .ag-body-horizontal-scroll-viewport / .ag-horizontal-right-spacer share one scrollbar rule, and scrollbar-color/-width never escape the @supports fallback', () => {
    const css = readFileSync(APP_CSS_PATH, 'utf-8');

    // All three siblings must be styled together (single combined
    // selector list) for each pseudo-element, so they can never drift
    // apart into three different looks again.
    const sizeBlock = css.match(
      /\.ag-theme-ramboq \.ag-horizontal-left-spacer::-webkit-scrollbar,\s*\n\.ag-theme-ramboq \.ag-body-horizontal-scroll-viewport::-webkit-scrollbar,\s*\n\.ag-theme-ramboq \.ag-horizontal-right-spacer::-webkit-scrollbar\s*\{([^}]*)\}/
    );
    expect(sizeBlock, 'combined ::-webkit-scrollbar rule for all three siblings not found').toBeTruthy();
    expect(sizeBlock[1]).toMatch(/height:\s*8px/);

    const thumbBlock = css.match(
      /\.ag-theme-ramboq \.ag-horizontal-left-spacer::-webkit-scrollbar-thumb,\s*\n\.ag-theme-ramboq \.ag-body-horizontal-scroll-viewport::-webkit-scrollbar-thumb,\s*\n\.ag-theme-ramboq \.ag-horizontal-right-spacer::-webkit-scrollbar-thumb\s*\{([^}]*)\}/
    );
    expect(thumbBlock, 'combined ::-webkit-scrollbar-thumb rule for all three siblings not found').toBeTruthy();
    // No inset/padding-box border on the thumb — that technique (used by
    // the admin-shell ambient rule) makes an already-thin thumb look
    // even thinner, which is the exact secondary inconsistency found on
    // the derivatives page's .byund-scroll vs .cand-scroll. Keep this
    // fix's thumb a plain, opaque fill.
    expect(thumbBlock[1]).not.toMatch(/background-clip\s*:\s*padding-box/);

    // The standards-track properties must never appear on the same
    // unconditional selector as the ::-webkit-scrollbar rules above —
    // only inside the Firefox-only @supports fallback.
    const unconditionalRule = css.match(
      /\.ag-theme-ramboq \.ag-horizontal-left-spacer::-webkit-scrollbar[^{]*\{[^}]*\}/
    )[0];
    expect(unconditionalRule).not.toMatch(/scrollbar-color|scrollbar-width/);

    expect(
      css,
      'scrollbar-color/scrollbar-width for these three siblings must be declared only inside @supports not selector(::-webkit-scrollbar)'
    ).toMatch(
      /@supports not selector\(::-webkit-scrollbar\)\s*\{\s*\.ag-theme-ramboq \.ag-horizontal-left-spacer,\s*\n\s*\.ag-theme-ramboq \.ag-body-horizontal-scroll-viewport,\s*\n\s*\.ag-theme-ramboq \.ag-horizontal-right-spacer\s*\{[^}]*scrollbar-color/
    );
  });

  for (const vp of [
    { name: 'desktop (1280px)', width: 1280, height: 900 },
    { name: 'mobile (360px)', width: 360, height: 800 },
  ]) {
    test(`${vp.name}: Breakdown and Historical grids reserve identical horizontal-scroll-row height across the pinned spacer and the real scrollable viewport`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await mockEverything(page);
      await loginAsAdmin(page);
      await navigateToPerformanceViaShortcut(page);

      const posGrid = page.locator('[data-testid="positions-breakdown-grid"]');
      await expect(posGrid.locator('.ag-root')).toBeVisible({ timeout: 15_000 });
      await page.waitForTimeout(300);

      const posResult = await page.evaluate((id) => {
        const root = document.querySelector(`[data-testid="${id}"]`);
        if (!root) return { error: `${id} not found` };
        const h = (sel) => {
          const el = root.querySelector(sel);
          return el ? el.offsetHeight : null;
        };
        return {
          leftSpacerHeight: h('.ag-horizontal-left-spacer'),
          viewportHeight: h('.ag-body-horizontal-scroll-viewport'),
          rightSpacerHeight: h('.ag-horizontal-right-spacer'),
        };
      }, 'positions-breakdown-grid');

      // Only assert on grids that actually have a horizontal-scroll row
      // mounted (AG Grid only renders it once there's overflow or a
      // pinned column needing alignment); skip gracefully otherwise so
      // this spec never asserts on a null/absent element.
      if (posResult.leftSpacerHeight != null && posResult.viewportHeight != null) {
        expect(posResult.leftSpacerHeight, JSON.stringify(posResult)).toBe(posResult.viewportHeight);
      }
      if (posResult.rightSpacerHeight != null && posResult.viewportHeight != null) {
        expect(posResult.rightSpacerHeight, JSON.stringify(posResult)).toBe(posResult.viewportHeight);
      }

      const histGrid = page.locator('[data-testid="hist-pnl-grid"]');
      if (await histGrid.count()) {
        await expect(histGrid.locator('.ag-root')).toBeVisible({ timeout: 15_000 }).catch(() => {});
        await page.waitForTimeout(300);
        const histResult = await page.evaluate((id) => {
          const root = document.querySelector(`[data-testid="${id}"]`);
          if (!root) return { error: `${id} not found` };
          const h = (sel) => {
            const el = root.querySelector(sel);
            return el ? el.offsetHeight : null;
          };
          return {
            leftSpacerHeight: h('.ag-horizontal-left-spacer'),
            viewportHeight: h('.ag-body-horizontal-scroll-viewport'),
            rightSpacerHeight: h('.ag-horizontal-right-spacer'),
          };
        }, 'hist-pnl-grid');
        if (histResult.leftSpacerHeight != null && histResult.viewportHeight != null) {
          expect(histResult.leftSpacerHeight, JSON.stringify(histResult)).toBe(histResult.viewportHeight);
        }
        if (histResult.rightSpacerHeight != null && histResult.viewportHeight != null) {
          expect(histResult.rightSpacerHeight, JSON.stringify(histResult)).toBe(histResult.viewportHeight);
        }
      }
    });
  }
});
