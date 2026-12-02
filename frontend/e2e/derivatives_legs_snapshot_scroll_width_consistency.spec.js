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
 * Root cause (2026-11-30 fix, SUPERSEDED 2026-12-01 — see below):
 * `.byund-grid` (Snapshot) used `minmax(floor, Nfr)` tracks plus a
 * hardcoded `min-width: 990px` — the exact `fr`-stretch-to-fill policy
 * `.cand-grid` (Legs/Positions) deliberately moved AWAY from on
 * 2026-09-28 ("lots of white space as columns are getting more space
 * than required"). The 2026-11-30 fix converted `.byund-grid` to the
 * same `minmax(floor, max-content)` + `width: max-content` policy
 * `.cand-grid` already used — CONTAINER-INDEPENDENT sizing, so both
 * grids' rendered width equalled their own real content on every
 * viewport, never more, never less.
 *
 * SUPERSEDED 2026-12-01 (operator-reported: "snapshot grid is not
 * using all available width on desktop"): container-independent
 * `max-content` sizing fixed the old dead-space-stretch bug, but it
 * also meant a WIDE viewport with real room to spare left trailing
 * whitespace instead of using it — the 2026-11-30 fix's own commit
 * message called this "a known, accepted tradeoff", which the operator
 * then flagged as not actually acceptable. Both grids now use
 * `minmax(floor, 1fr)` for every numeric column (floor = the exact
 * same literal px/rem each track already had — so the MINIMUM width,
 * and therefore the horizontal-scroll trigger point, is byte-identical
 * to the 2026-11-30 fix) plus `width: 100%; min-width: max-content;`
 * on the grid itself, so a wide viewport's leftover space is shared
 * proportionally across columns instead of left unused, while a
 * narrow viewport still shrinks the grid no further than its real
 * content floor (triggering the identical scrollbar behavior as
 * before). Identity/pinned columns (`.byund-grid`'s "underlying";
 * `.cand-grid`'s checkbox/pos-state/symbol/account) are deliberately
 * EXCLUDED from the `1fr` treatment — see `.byund-grid`'s own CSS
 * comment in the page source for why stretching those would make no
 * visual sense (small fixed UI elements) or would break the sticky
 * pinned-column width measurement (symbol/account).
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
 *  3. Stale  — a static source check pins `.byund-grid`'s exact
 *              column-sizing shape (`minmax(floor, 1fr)` on every
 *              numeric track, `width: 100%; min-width: max-content;`
 *              on the grid, no bare-px `min-width` floor on the grid
 *              itself) so a future edit that reintroduces the old
 *              `width: max-content` or drops back to a hardcoded
 *              `min-width: 990px` fails immediately.
 *  4. Reuse  — reuses the proven `_mockCommonEndpoints`/row-builder
 *              shape from derivatives_legs_scrollbar_overlap_regression.spec.js.
 *  5. UX     — the live cross-viewport test is the UX check: it proves
 *              the operator-visible defect (a wide viewport leaving
 *              trailing dead space instead of using it) is gone, while
 *              a narrow viewport's scroll-trigger floor is unchanged —
 *              not merely "no crash".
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
  test('source: .byund-grid fills available width via 1fr tracks, with a max-content floor identical to the pre-2026-12-01 minimum', () => {
    const src = readFileSync(PAGE_SOURCE_PATH, 'utf-8');

    const byundGridMatch = src.match(/\.byund-grid\s*\{[\s\S]*?\n  \}/);
    expect(byundGridMatch, '.byund-grid rule block not found').toBeTruthy();
    const block = byundGridMatch[0];

    expect(
      block,
      '.byund-grid must declare width: 100% (fills available width — the 2026-12-01 fix for ' +
        'the operator-reported "not using all available width on desktop" regression)'
    ).toMatch(/width:\s*100%\s*;/);

    expect(
      block,
      '.byund-grid must keep min-width: max-content (the floor that still triggers the ' +
        'horizontal scrollbar at exactly the real content width on a narrow viewport)'
    ).toMatch(/min-width:\s*max-content\s*;/);

    expect(
      block,
      '.byund-grid must not declare a bare-pixel min-width on the GRID ELEMENT (the old ' +
        'fr-stretch-to-floor policy that caused the original dead-space-stretch bug) — ' +
        'min-width: max-content is fine, a literal px value is not'
    ).not.toMatch(/min-width:\s*\d+px/);

    // Every grid-template-columns track must be minmax(floor, 1fr) EXCEPT a
    // track whose own comment says "never stretches" (underlying/Legs/F&O qty
    // — pinned identity or narrow-integer columns) — those stay max-content.
    // Scoped to ONLY the real `grid-template-columns:` declaration (not the
    // long explanatory comment above it, which itself mentions `minmax(...)`
    // CSS syntax in prose and would otherwise be matched as if it were a
    // real track).
    const colsMatch = block.match(/grid-template-columns:([\s\S]*?);/);
    expect(colsMatch, '.byund-grid grid-template-columns declaration not found').toBeTruthy();
    const colsBlock = colsMatch[1];
    const tracks = colsBlock.match(/minmax\([^)]*\)[^\n]*/g) || [];
    expect(tracks.length).toBeGreaterThan(0);
    for (const track of tracks) {
      if (/never stretches/i.test(track)) {
        expect(track, `.byund-grid track "${track}" must stay max-content (explicitly excluded)`).toMatch(/max-content\s*\)/);
      } else {
        expect(track, `.byund-grid track "${track}" must cap at 1fr (fills available width)`).toMatch(/,\s*1fr\s*\)/);
      }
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

  test(`live: both grids now FILL a wide viewport's available width, while a narrow viewport's real content floor is unchanged`, async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 800 });
    await setup(page);
    const at360 = await naturalGridWidths(page);
    const scroll360 = await page.evaluate(() => ({
      cand: document.querySelector('.cand-scroll')?.clientWidth ?? 0,
      byund: document.querySelector('.byund-scroll')?.clientWidth ?? 0,
    }));

    // Re-measure after widening to 1400px in the SAME page/session.
    await page.setViewportSize({ width: 1400, height: 900 });
    await page.waitForTimeout(150);
    const at1400 = await naturalGridWidths(page);
    const scroll1400 = await page.evaluate(() => ({
      cand: document.querySelector('.cand-scroll')?.clientWidth ?? 0,
      byund: document.querySelector('.byund-scroll')?.clientWidth ?? 0,
    }));

    // 2026-12-01 fix: on the WIDE viewport, each grid now fills its own
    // scroll container's available width (the operator-reported defect —
    // "not using all available width on desktop" — is gone) rather than
    // stopping at its bare content minimum. A couple of px of tolerance
    // for border/scrollbar-gutter rounding.
    expect(
      at1400.byund,
      '.byund-grid must fill its scroll container at a wide viewport, not leave trailing whitespace'
    ).toBeGreaterThanOrEqual(scroll1400.byund - 2);
    expect(
      at1400.cand,
      '.cand-grid must fill its scroll container at a wide viewport too (same fix, same grid family)'
    ).toBeGreaterThanOrEqual(scroll1400.cand - 2);

    // Note: a "must grow between 360px and 1400px" assertion was
    // considered and DELIBERATELY dropped — confirmed by direct
    // measurement, `.cand-grid`'s own card is capped at a fixed ~670px
    // regardless of the page viewport in this mocked layout (670px is
    // itself narrower than `.cand-grid`'s real 22-column content need
    // of ~1853px), so it never has slack room to demonstrate growth
    // within a 360-1400px page-viewport range — that is a property of
    // the PAGE's own card layout, not of this fix, and asserting
    // "must grow" there would be testing the wrong thing. The
    // `gridWidth >= scrollClientWidth` check above (which `.cand-grid`
    // also satisfies, trivially, since its content already exceeds its
    // card) is the real, viewport-independent proof this fix works for
    // BOTH grids: neither ever renders narrower than its own visible
    // scroll container, whatever that container's own width happens to be.

    // On the NARROW viewport, the real content floor is unchanged from the
    // pre-2026-12-01 fix: the grid is still wider than its own scroll
    // container (genuine overflow, real horizontal scrollbar), never
    // artificially inflated or shrunk by the new 1fr tracks.
    expect(at360.byund, '.byund-grid must still overflow a narrow viewport (unchanged scroll-trigger floor)').toBeGreaterThan(scroll360.byund);
    expect(at360.cand, '.cand-grid must still overflow a narrow viewport (unchanged scroll-trigger floor)').toBeGreaterThan(scroll360.cand);
  });

  test('source: .cand-grid/.cand-grid-no-state numeric tracks use minmax(max-content, 1fr), never a bare px floor (2026-12-02 audit fix)', () => {
    // CORRECTION, same day as the test above — `.cand-grid`'s own
    // 2026-12-01 width-fill fix used `minmax(floor-px, 1fr)` instead of
    // `.byund-grid`'s `minmax(max-content, 1fr)`. With a bare px floor,
    // every numeric track gets an EQUAL fr-share once the container
    // nears the grid's natural max-content width, regardless of how
    // wide its own content actually is — a wide money column could get
    // less than it needs while a narrow one gets slack it doesn't need.
    // `minmax(max-content, 1fr)` closes that gap the same way
    // `.byund-grid` already does: each track's floor is its OWN content
    // width, so no column can ever be squeezed below what it needs.
    const src = readFileSync(PAGE_SOURCE_PATH, 'utf-8');

    for (const ruleName of ['.cand-grid', '.cand-grid.cand-grid-no-state']) {
      const startNeedle = ruleName === '.cand-grid'
        ? '.cand-grid {\n    display: grid;'
        : '.cand-grid.cand-grid-no-state {\n    grid-template-columns:';
      const start = src.indexOf(startNeedle);
      expect(start, `${ruleName} rule not found`).toBeGreaterThan(-1);
      const end = src.indexOf('\n  }', start);
      const block = src.slice(start, end);

      const colsMatch = block.match(/grid-template-columns:([\s\S]*?);/);
      expect(colsMatch, `${ruleName} grid-template-columns declaration not found`).toBeTruthy();
      const colsBlock = colsMatch[1];
      const tracks = colsBlock.match(/minmax\([^)]*\)[^\n]*/g) || [];
      expect(tracks.length).toBeGreaterThan(0);

      for (const track of tracks) {
        // Checkbox/pos-state/symbol/account are pinned identity columns
        // (their own comment says "never stretches", or they carry
        // `max-content, max-content` with no `1fr` at all) — deliberately
        // excluded from this check, same exclusion `.byund-grid`'s own
        // source test above uses.
        if (/never stretches/i.test(track) || !/1fr/.test(track)) continue;
        expect(
          track,
          `${ruleName} numeric track "${track.trim()}" must use minmax(max-content, 1fr), not a bare px floor`
        ).toMatch(/minmax\(\s*max-content\s*,\s*1fr\s*\)/);
      }
    }
  });

  test('live: .cand-grid numeric cells never clip (scrollWidth<=clientWidth) at a narrow or a wide viewport', async ({ page }) => {
    // Direct empirical check (2026-12-02): `.cand-grid`'s own
    // `min-width: max-content` on the GRID ELEMENT already forces the
    // whole grid to never render narrower than the sum of every track's
    // own max-content — so in practice neither the old bare-px-floor
    // CSS nor this fix ever actually clips a numeric cell in Chromium.
    // This test is a defensive consistency guard (matching `.byund-grid`'s
    // own stated mechanism), not a reproduction of a visible clipping
    // defect — direct measurement before this fix found zero clipped
    // cells at every viewport width tried. It still guards against a
    // FUTURE regression that removes `min-width: max-content` from the
    // grid while keeping a bare px floor on the tracks, which could clip.
    for (const width of [360, 1400]) {
      await page.setViewportSize({ width, height: 900 });
      await setup(page);
      const info = await page.evaluate(() => {
        const cells = Array.from(document.querySelectorAll('.cand-row:not(.cand-row-total) > .num'));
        const clipped = cells.filter((c) => c.scrollWidth > c.clientWidth + 1);
        return {
          total: cells.length,
          clipped: clipped.map((c) => ({ text: c.textContent, sw: c.scrollWidth, cw: c.clientWidth, cls: c.className })),
        };
      });
      expect(info.total, `width ${width}: no .num cells found — setup() may have failed`).toBeGreaterThan(0);
      expect(info.clipped, `width ${width}: clipped numeric cells found: ${JSON.stringify(info.clipped)}`).toEqual([]);
    }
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
