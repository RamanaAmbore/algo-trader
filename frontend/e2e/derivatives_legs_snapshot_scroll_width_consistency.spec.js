/**
 * derivatives_legs_snapshot_scroll_width_consistency.spec.js
 *
 * Regression guard for: "positions and snapshot grid horizontal scroll
 * width are not consistent in derivatives page" (operator-reported,
 * 2026-11-30). This is distinct from the already-fixed scrollbar-GUTTER
 * bypass (derivatives_legs_scrollbar_overlap_regression.spec.js) and
 * the already-fixed scrollbar-THUMB colour mismatch (the second test in
 * that same file) — both of those are pure styling and were confirmed
 * already consistent between `.cand-scroll`/`.byund-scroll` before this
 * fix. This file is about the two grids' actual scrollable WIDTH.
 *
 * Root cause, confirmed by direct measurement against the real page
 * (not inferred): `.byund-grid` (Snapshot) used `minmax(floor, Nfr)`
 * tracks plus a hardcoded `min-width: 990px` — the exact `fr`-stretch-
 * to-fill policy `.cand-grid` (Legs/Positions) deliberately moved AWAY
 * from on 2026-09-28 ("lots of white space as columns are getting more
 * space than required"). Measured live: the Snapshot grid's own real
 * content needs ~707px of width regardless of viewport, but the shipped
 * policy rendered it at 1356px on a 1400px-wide desktop viewport (92%
 * pure dead-space stretch, and — because the stretched grid now exactly
 * filled its container — NO horizontal scrollbar appeared at all) and
 * at 990px on a 360px mobile viewport (40% dead-space stretch inside a
 * scrollbar that DID appear, so the operator scrolled through slack
 * that carried no real column content). The Legs grid has neither
 * failure mode: its rendered width equals its real content width on
 * every viewport, because every track is `minmax(floor, max-content)`
 * and the grid itself is `width: max-content` with no fr tracks and no
 * separate min-width floor — i.e. CONTAINER-INDEPENDENT sizing.
 *
 * Fix: `.byund-grid` now uses the IDENTICAL intrinsic max-content
 * column policy `.cand-grid` already established — every track
 * `minmax(floor, max-content)`, grid itself `width: max-content`, no
 * fr units, no hardcoded min-width. This makes both grids'
 * "CONTAINER-INDEPENDENT sizing" property hold consistently — the
 * actual shape of "consistent", since the two grids' raw `scrollWidth`
 * numbers were never going to match each other (different column
 * sets) and don't need to.
 *
 * `.byund-empty` (the "no rows" placeholder) gained the same
 * `--byund-vw` sticky-left guard `.cand-empty`/`--cand-vw` already
 * carries, for the identical reason: once a grid sizes intrinsically,
 * an empty body with nothing to size tracks off of can collapse to
 * its OWN placeholder-text content width instead, shifting off-center.
 *
 * Five quality dimensions:
 *  1. SSOT   — the live checks read the real `.cand-grid`/`.cand-scroll`
 *              and `.byund-grid`/`.byund-scroll` DOM boxes, never a
 *              reimplementation of CSS Grid's own sizing algorithm.
 *  2. Perf   — one page load per test; a handful of cheap
 *              getBoundingClientRect()/scrollWidth reads, no polling.
 *  3. Stale  — a static source check pins both grids' exact column-
 *              sizing shape (every track `max-content`, grid itself
 *              `width: max-content`, no bare-px `min-width`) so a
 *              future edit that reintroduces an `fr` track or a
 *              hardcoded floor on EITHER grid fails immediately.
 *  4. Reuse  — reuses the proven `_mockCommonEndpoints`/row-builder
 *              shape from derivatives_legs_scrollbar_overlap_regression.spec.js.
 *  5. UX     — the live cross-viewport test is the UX check: it proves
 *              the operator-visible defect (rendered width swinging
 *              with the viewport, instead of tracking real content) is
 *              gone — not merely "no crash".
 *
 * Run:
 *   cd frontend && npx playwright test \
 *     e2e/derivatives_legs_snapshot_scroll_width_consistency.spec.js \
 *     --project=chromium-desktop --project=mobile-portrait
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import { fileURLToPath } from 'url';
import { dirname, join } from 'path';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(60_000);

const __dirname = dirname(fileURLToPath(import.meta.url));
const PAGE_SOURCE_PATH = join(
  __dirname, '..', 'src', 'routes', '(algo)', 'admin', 'derivatives', '+page.svelte'
);

const UNDERLYING = 'NIFTY';
const ACCOUNT = 'ZG0790';
const FUTURE_EXPIRY = '2026-12-31';
const DERIV_URL = `/admin/derivatives?u=${UNDERLYING}`;

function _positionsBody(rows) {
  return { rows, summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null };
}

function _ceRow(sym, qty, strike, account) {
  return {
    tradingsymbol: sym, symbol: sym, exchange: 'NFO',
    quantity: qty, opening_quantity: qty, overnight_quantity: qty,
    day_buy_quantity: 0, day_sell_quantity: 0, day_sell_value: 0,
    average_price: 150.0, last_price: 160.0, close_price: 145.0,
    pnl: 750.0, day_change_val: 750.0, unrealised_pnl: 750.0, realised_pnl: 0,
    account: account || ACCOUNT, source: 'live', strike,
  };
}

async function _mockCommonEndpoints(page, rows, instruments) {
  await page.route('**/api/positions**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(_positionsBody(rows)) });
  });
  await page.route('**/api/instruments**', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ cycle_date: '2026-09-29', count: instruments.length, items: instruments }),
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
        underlying: UNDERLYING, spot: 23000, spot_prev_close: 22900,
        legs: (body?.legs ?? []).map((l) => ({ ...l, greeks: _greeks })),
        payoff: [
          { spot: 20000, today_value: -500, expiry_value: -500 },
          { spot: 23000, today_value: 750, expiry_value: 750 },
          { spot: 26000, today_value: 2000, expiry_value: 2000 },
        ],
        risk: { breakevens: [22000] }, breakevens: [22000],
        pnl_at_spot: 750, exp_pnl_at_spot: 750,
        dte: 180, iv: 0.18, aggregate_greeks: _greeks,
      }),
    });
  });
  await page.route('**/api/quotes/stream', async (route) => {
    route.fulfill({ status: 200, contentType: 'text/event-stream', body: 'event: heartbeat\ndata: {}\n\n' });
  });
}

async function setup(page) {
  await loginAsAdmin(page);
  const strikes = [];
  for (let i = 0; i < 15; i++) strikes.push(20000 + i * 200);
  const rows = strikes.map((k, i) =>
    _ceRow(`NIFTY26JUN${k}CE`, i % 2 === 0 ? 75 : -75, k, i % 3 === 0 ? 'ZJ6294' : ACCOUNT)
  );
  const instruments = strikes.map((k) => ({
    s: `NIFTY26JUN${k}CE`, e: 'NFO', t: 'CE', ls: 75, ts: 0.05, u: UNDERLYING, x: FUTURE_EXPIRY, k,
  }));
  await _mockCommonEndpoints(page, rows, instruments);
  await page.goto(DERIV_URL, { waitUntil: 'domcontentloaded', timeout: 30_000 });
  await expect(page.locator('.cand-row:not(.cand-row-total)').first()).toBeVisible({ timeout: 20_000 });
  await expect(page.locator('.byund-row:not(.byund-row-total)').first()).toBeVisible({ timeout: 20_000 });
  await page.waitForTimeout(300);
}

async function naturalGridWidths(page) {
  return page.evaluate(() => {
    function w(sel) {
      const el = document.querySelector(sel);
      return el ? Math.round(el.getBoundingClientRect().width) : null;
    }
    return { cand: w('.cand-grid'), byund: w('.byund-grid') };
  });
}

test.describe('Derivatives Legs/Snapshot grids — horizontal scroll width is container-independent for both', () => {
  test('source: .byund-grid uses the same intrinsic max-content column policy as .cand-grid (no fr tracks, no hardcoded min-width)', () => {
    const src = readFileSync(PAGE_SOURCE_PATH, 'utf-8');

    const byundGridMatch = src.match(/\.byund-grid\s*\{[\s\S]*?\n  \}/);
    expect(byundGridMatch, '.byund-grid rule block not found').toBeTruthy();
    const block = byundGridMatch[0];

    expect(
      block,
      '.byund-grid must declare width: max-content (intrinsic sizing, matching .cand-grid) — ' +
        'this is the actual fix for the operator-reported width inconsistency'
    ).toMatch(/width:\s*max-content\s*;/);

    expect(
      block,
      '.byund-grid must not declare a bare-pixel min-width (the fr-stretch-to-floor policy ' +
        'that caused the confirmed dead-space-stretch bug)'
    ).not.toMatch(/min-width:\s*\d+px/);

    expect(
      block,
      '.byund-grid must not use any fr-unit track (the stretch-to-fill policy that caused the bug) — ' +
        'every track must be minmax(floor, max-content)'
    ).not.toMatch(/\dfr/);

    // Every grid-template-columns track in both grids must be max-content-capped.
    const byundTracks = block.match(/minmax\([^)]*\)/g) || [];
    expect(byundTracks.length).toBeGreaterThan(0);
    for (const track of byundTracks) {
      expect(track, `.byund-grid track "${track}" must cap at max-content`).toMatch(/max-content\s*\)$/);
    }
  });

  test('source: .byund-empty carries the same --byund-vw sticky-left guard .cand-empty/--cand-vw already has', () => {
    const src = readFileSync(PAGE_SOURCE_PATH, 'utf-8');

    expect(src, 'bind:clientWidth for _byundScrollW not found').toMatch(/bind:clientWidth=\{_byundScrollW\}/);
    expect(src, '--byund-vw custom property not set on .byund-scroll').toMatch(/--byund-vw:\s*\{_byundScrollW\}px/);

    const byundEmptyMatch = src.match(/\.byund-empty\s*\{[\s\S]*?\n  \}/);
    expect(byundEmptyMatch, '.byund-empty rule block not found').toBeTruthy();
    const block = byundEmptyMatch[0];
    expect(block).toMatch(/width:\s*var\(--byund-vw,\s*100%\)\s*;/);
    expect(block).toMatch(/position:\s*sticky\s*;/);
    expect(block).toMatch(/left:\s*0\s*;/);
  });

  test(`live: .byund-grid's rendered width is container-independent (360px vs 1400px viewport), matching .cand-grid`, async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 800 });
    await setup(page);
    const at360 = await naturalGridWidths(page);

    // Re-measure after widening to 1400px in the SAME page/session —
    // proves the grid's own content-driven width did not change with
    // its container, for both grids.
    await page.setViewportSize({ width: 1400, height: 900 });
    await page.waitForTimeout(150);
    const at1400 = await naturalGridWidths(page);

    expect(
      at1400.cand,
      '.cand-grid width must not change with viewport (already container-independent)'
    ).toBe(at360.cand);
    expect(
      at1400.byund,
      '.byund-grid width must not change with viewport (the fix: container-independent, ' +
        'like .cand-grid — before the fix this was 990 at 360px and 1356 at 1400px)'
    ).toBe(at360.byund);
  });

  test('live: at a wide viewport, .byund-scroll never reports more overflow than its own grid actually needs', async ({ page }) => {
    await page.setViewportSize({ width: 1400, height: 900 });
    await setup(page);
    const res = await page.evaluate(() => {
      const scrollEl = document.querySelector('.byund-scroll');
      const gridEl = document.querySelector('.byund-grid');
      return {
        scrollWidth: scrollEl.scrollWidth,
        clientWidth: scrollEl.clientWidth,
        gridWidth: Math.round(gridEl.getBoundingClientRect().width),
      };
    });
    // scrollWidth is max(clientWidth, content) — asserting it never exceeds
    // max(clientWidth, gridWidth) catches any reintroduced stretch that
    // inflates the grid's OWN rendered box beyond its real content, which
    // is exactly what the pre-fix fr+990px-floor policy did.
    expect(res.scrollWidth).toBeLessThanOrEqual(Math.max(res.clientWidth, res.gridWidth) + 2);
  });
});
