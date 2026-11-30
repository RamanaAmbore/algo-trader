/**
 * derivatives_pinned_column_opacity_audit.spec.js
 *
 * 2026-11-29 — dedicated regression coverage for a multi-item code audit
 * of /admin/derivatives's pinned-column opacity/background mechanism
 * (several prior commits claimed to unify this but left real gaps). This
 * file grows one `describe` block per audit item, each with its own
 * source-level assertion (pins the exact CSS shape so a future edit that
 * reintroduces the bug fails immediately) PLUS a live computed-style/
 * hit-test assertion (a source grep alone would have missed every bug
 * in this audit — see each item's own commit for the specific miss).
 *
 * Shared fixture: real mocked positions across two accounts and two
 * strikes, same shape as derivatives_legs_scrollbar_overlap_regression.spec.js's
 * own `_mockCommonEndpoints` (proven reliable — avoids depending on
 * whatever real data happens to exist on a live/dev backend).
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import { fileURLToPath } from 'url';
import { dirname, join } from 'path';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(60_000);

const __dirname = dirname(fileURLToPath(import.meta.url));
const PAGE_SOURCE_PATH = join(__dirname, '..', 'src', 'routes', '(algo)', 'admin', 'derivatives', '+page.svelte');
const LEG_ROW_SOURCE_PATH = join(__dirname, '..', 'src', 'routes', '(algo)', 'admin', 'derivatives', 'CandidateLegRow.svelte');
const APP_CSS_PATH = join(__dirname, '..', 'src', 'app.css');

const UNDERLYING = 'NIFTY';
const ACCOUNT_A = 'ZG0790';
const ACCOUNT_B = 'ZJ6294';
const FUTURE_EXPIRY = '2026-12-31';
const DERIV_URL = `/admin/derivatives?u=${UNDERLYING}`;

function _positionsBody(rows) {
  return { rows, summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null };
}

function _ceRow(sym, qty, strike, account, extra = {}) {
  return {
    tradingsymbol: sym, symbol: sym, exchange: 'NFO',
    quantity: qty, opening_quantity: qty, overnight_quantity: qty,
    day_buy_quantity: 0, day_sell_quantity: 0, day_sell_value: 0,
    average_price: 150.0, last_price: 160.0, close_price: 145.0,
    pnl: 750.0, day_change_val: 750.0, unrealised_pnl: 750.0, realised_pnl: 0,
    account: account, source: 'live', strike,
    ...extra,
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

/** Rows: two opposite-sign CE legs on the same root/strike across two
 *  accounts (so auto-pairing assigns a real `pair_group_key`, giving the
 *  Paired view's St badge a non-null state to render — needed for the
 *  badge-opacity item below) plus a wide spread of strikes so both the
 *  Legs grid and the Snapshot (by-underlying) grid have real rows and
 *  enough columns/rows to force both scroll axes. */
async function setupDerivativesPage(page, { paired = false } = {}) {
  await loginAsAdmin(page);
  const strikes = [];
  for (let i = 0; i < 15; i++) strikes.push(20000 + i * 200);
  const rows = strikes.map((k, i) => {
    if (i === 0) {
      // The auto-pair candidate: opposite-sign legs, same root+strike+type,
      // different accounts — matches `_auto_pair_positions()`'s own key
      // (account, root_symbol, option_type), so a real P1 pair_group_key
      // is assigned server-side... but this is a pure frontend mock, so
      // assign it directly, matching what the real backend would send.
      return _ceRow(`NIFTY26JUN${k}CE`, 75, k, ACCOUNT_A, { pair_group_key: 'P1' });
    }
    if (i === 1) {
      return _ceRow(`NIFTY26JUN${k}CE`, -75, k, ACCOUNT_B, { pair_group_key: 'P1' });
    }
    return _ceRow(`NIFTY26JUN${k}CE`, i % 2 === 0 ? 75 : -75, k, i % 3 === 0 ? ACCOUNT_B : ACCOUNT_A);
  });
  const instruments = strikes.map((k) => ({
    s: `NIFTY26JUN${k}CE`, e: 'NFO', t: 'CE', ls: 75, ts: 0.05, u: UNDERLYING, x: FUTURE_EXPIRY, k,
  }));
  await _mockCommonEndpoints(page, rows, instruments);

  await page.goto(DERIV_URL, { waitUntil: 'domcontentloaded', timeout: 30_000 });
  await expect(page.locator('.cand-row:not(.cand-row-total)').first()).toBeVisible({ timeout: 20_000 });
  await page.waitForTimeout(300);

  if (paired) {
    const trigger = page.locator('#opt-legs-view');
    await trigger.click();
    await page.getByRole('option', { name: /^Paired/ }).click();
    await page.waitForTimeout(300);
  }
}

/** Opaque check: an element's computed background resolves to a fully
 *  opaque effective colour — either an opaque backgroundColor, or a
 *  gradient/background-image stack whose final (lowest) stop is a solid
 *  hex/rgb with no alpha channel at all. */
function _isOpaqueBackground({ bgColor, bgImage }) {
  const hasOpaqueColorStop = /#[0-9a-fA-F]{6}\b|rgb\(\s*\d+\s*,\s*\d+\s*,\s*\d+\s*\)/.test(bgImage || '');
  const bgColorOpaque = /rgba?\(\s*\d+\s*,\s*\d+\s*,\s*\d+\s*(,\s*1(\.0+)?\s*)?\)/.test(bgColor || '')
    && !/,\s*0(\.\d+)?\s*\)/.test(bgColor || '');
  return hasOpaqueColorStop || bgColorOpaque;
}

test.describe('Fix 1 (P1) — pinned checkbox cell is a full-width wrapper, not a bare <input>', () => {
  test('source: header + leg-row checkbox carries grid-pin-bg on a <span> wrapper, never on the bare <input>', () => {
    const pageSrc = readFileSync(PAGE_SOURCE_PATH, 'utf-8');
    const legSrc = readFileSync(LEG_ROW_SOURCE_PATH, 'utf-8');

    // Header: the wrapper span, not the <input>, carries the pin classes.
    expect(pageSrc).toMatch(/<span class="cand-pin-cb grid-pin-sticky grid-pin-bg">\s*<input type="checkbox"\s*\n\s*class="cand-check cand-check-master"/);
    // Leg row: same shape.
    expect(legSrc).toMatch(/<span class="cand-pin-cb grid-pin-sticky grid-pin-bg">\s*<input type="checkbox"/);

    // Neither file's checkbox <input> itself carries `grid-pin-bg` any more.
    expect(pageSrc).not.toMatch(/<input type="checkbox"[^>]*grid-pin-bg/);
    expect(legSrc).not.toMatch(/<input type="checkbox"[^>]*grid-pin-bg/);
  });

  test('live: header checkbox pinned cell is fully opaque and wins hit-testing at its own coordinates while scrolled', async ({ page }) => {
    await setupDerivativesPage(page);
    const scrollEl = page.locator('.cand-scroll').first();
    await scrollEl.evaluate((el) => { el.scrollLeft = el.scrollWidth; });
    await page.waitForTimeout(150);

    const headerCbCell = page.locator('.cand-headrow > .cand-pin-cb').first();
    await expect(headerCbCell).toBeVisible();
    const d = await headerCbCell.evaluate((el) => {
      const cs = getComputedStyle(el);
      const r = el.getBoundingClientRect();
      return {
        bgColor: cs.backgroundColor,
        bgImage: cs.backgroundImage,
        width: r.width,
        x: r.x, y: r.y, w: r.width, h: r.height,
      };
    });
    expect(_isOpaqueBackground(d), `header checkbox cell background not opaque: ${JSON.stringify(d)}`).toBe(true);
    // The wrapper cell must span (approximately) the whole 28px-class
    // pinned track, not shrink to the checkbox widget's own ~0.9rem box —
    // this is the actual structural bug (a transparency-only check would
    // have passed on the broken code, since the <input>'s OWN box WAS
    // opaque, just tiny).
    expect(d.width).toBeGreaterThan(16);

    const hit = await page.evaluate(({ x, y, w, h }) => {
      const probe = (px, py) => {
        const el = document.elementFromPoint(px, py);
        return !!el && (el.classList.contains('cand-pin-cb') || !!el.closest('.cand-pin-cb'));
      };
      return {
        left: probe(x + 1, y + h / 2),
        right: probe(x + w - 1, y + h / 2),
      };
    }, d);
    expect(hit.left, 'left edge of pinned checkbox cell must hit-test into the cell, not scrolled content').toBe(true);
    expect(hit.right, 'right edge of pinned checkbox cell must hit-test into the cell, not scrolled content').toBe(true);
  });

  test('live: leg-row checkbox pinned cell is fully opaque across its full width while scrolled', async ({ page }) => {
    await setupDerivativesPage(page);
    const scrollEl = page.locator('.cand-scroll').first();
    await scrollEl.evaluate((el) => { el.scrollLeft = el.scrollWidth; });
    await page.waitForTimeout(150);

    const legCbCell = page.locator('.cand-row:not(.cand-row-total):not(.cand-row-underlying-anchor) > .cand-pin-cb').first();
    await expect(legCbCell).toBeVisible();
    const d = await legCbCell.evaluate((el) => {
      const cs = getComputedStyle(el);
      const r = el.getBoundingClientRect();
      return { bgColor: cs.backgroundColor, bgImage: cs.backgroundImage, width: r.width, x: r.x, y: r.y, w: r.width, h: r.height };
    });
    expect(_isOpaqueBackground(d), `leg checkbox cell background not opaque: ${JSON.stringify(d)}`).toBe(true);
    expect(d.width).toBeGreaterThan(16);

    const hit = await page.evaluate(({ x, y, w, h }) => {
      const probe = (px, py) => {
        const el = document.elementFromPoint(px, py);
        return !!el && (el.classList.contains('cand-pin-cb') || !!el.closest('.cand-pin-cb'));
      };
      return { left: probe(x + 1, y + h / 2), right: probe(x + w - 1, y + h / 2) };
    }, d);
    expect(hit.left).toBe(true);
    expect(hit.right).toBe(true);
  });
});

test.describe('Fix 2 (P1) — St badge composite never drops the opaque floor beneath its own colour', () => {
  test('source: leg-row and anchor-row St cell background composes the badge colour as a TOP layer, never a bare style:background replacement', () => {
    const legSrc = readFileSync(LEG_ROW_SOURCE_PATH, 'utf-8');
    const pageSrc = readFileSync(PAGE_SOURCE_PATH, 'utf-8');

    // Leg row: no longer a bare `style:background={... _stateBadge.bg ...}`
    // — the markup now reads a pre-composed `_stateCellBg` derived value.
    expect(legSrc).not.toMatch(/style:background=\{legsTab === 'expiry' \? null : \(_stateBadge\.bg/);
    expect(legSrc).toMatch(/style:background=\{_stateCellBg\}/);
    // The derived composite itself must layer badge-tint over --row-bg
    // over an opaque floor — the same 3-term shape `.cand-sym-acct` uses.
    expect(legSrc).toMatch(/_stateCellBg = \$derived\(/);
    expect(legSrc).toContain('linear-gradient(${_stateBadge.bg}, ${_stateBadge.bg}),');
    expect(legSrc).toMatch(/var\(--row-bg, transparent\), var\(--row-bg, transparent\)\)/);
    expect(legSrc).toMatch(/var\(--grid-pin-bg-base, #1d2a44\)/);

    // Anchor row (+page.svelte): same fix, same shape.
    expect(pageSrc).not.toMatch(/style:background=\{_anchorBadge\.bg\}/);
    expect(pageSrc).toMatch(/style:background=\{_anchorStateCellBg\}/);
    expect(pageSrc).toMatch(/_anchorStateCellBg = `linear-gradient\(\$\{_anchorBadge\.bg\}, \$\{_anchorBadge\.bg\}\),/);
  });

  test('live: leg-row St badge cell (Paired view) is fully opaque and its own colour is still visible', async ({ page }) => {
    await setupDerivativesPage(page, { paired: true });
    const scrollEl = page.locator('.cand-scroll').first();
    await scrollEl.evaluate((el) => { el.scrollLeft = el.scrollWidth; });
    await page.waitForTimeout(150);

    const stateCell = page.locator('.cand-state-cell[style*="background"]').first();
    await expect(stateCell).toBeVisible({ timeout: 10_000 });
    const d = await stateCell.evaluate((el) => {
      const cs = getComputedStyle(el);
      return { bgImage: cs.backgroundImage, bgColor: cs.backgroundColor };
    });
    expect(_isOpaqueBackground(d), `St badge cell not opaque: ${JSON.stringify(d)}`).toBe(true);
    // Two gradient layers (badge tint + row-bg) are both present in the
    // computed background-image stack — i.e. the badge's own colour is
    // genuinely still showing, not silently dropped by the opacity fix.
    const layerCount = (d.bgImage.match(/linear-gradient\(/g) || []).length;
    expect(layerCount, `expected 2 gradient layers (badge tint + row-bg), got: ${d.bgImage}`).toBe(2);
  });

  test('live: underlying-anchor row St badge cell is fully opaque', async ({ page }) => {
    await setupDerivativesPage(page, { paired: true });
    const scrollEl = page.locator('.cand-scroll').first();
    await scrollEl.evaluate((el) => { el.scrollLeft = el.scrollWidth; });
    await page.waitForTimeout(150);

    const anchorStateCell = page.locator('.cand-row-underlying-anchor > .cand-state-cell').first();
    const count = await anchorStateCell.count();
    if (count === 0) {
      test.skip(true, 'no underlying-anchor row rendered for this fixture');
    }
    const d = await anchorStateCell.evaluate((el) => {
      const cs = getComputedStyle(el);
      return { bgImage: cs.backgroundImage, bgColor: cs.backgroundColor };
    });
    expect(_isOpaqueBackground(d), `anchor St badge cell not opaque: ${JSON.stringify(d)}`).toBe(true);
  });
});

test.describe('Fix 3 & 4 (P1/P2) — Snapshot grid genuinely shares the --row-bg/grid-pin-bg mechanism', () => {
  test('source: .byund-headrow > span excludes .byund-und, and .byund-und reads --row-bg instead of a flat colour', () => {
    const src = readFileSync(PAGE_SOURCE_PATH, 'utf-8');

    // Fix 3: the header's generic span background rule must not also
    // paint the pinned Underlying cell — that's the exact specificity
    // trap (a `span` type selector outranks `.byund-und`'s class-only
    // rule) that let the translucent 0.65-alpha header tint win.
    expect(src).toMatch(/\.byund-headrow > span:not\(\.byund-und\)\s*\{\s*\n\s*background:\s*var\(--grid-header-bg\);/);
    expect(src).not.toMatch(/\.byund-headrow > span\s*\{[^}]*background:\s*var\(--grid-header-bg\)/);

    // --row-bg is now set per Snapshot row-state, mirroring the Legs grid.
    expect(src).toMatch(/\.byund-headrow\s*\{\s*--row-bg:\s*var\(--grid-header-bg\);\s*\}/);
    expect(src).toMatch(/\.byund-row\s*\{\s*--row-bg:\s*transparent;\s*\}/);
    expect(src).toMatch(/\.byund-row:nth-of-type\(odd\)\s*\{\s*--row-bg:/);
    expect(src).toMatch(/\.byund-row:hover\s*\{\s*--row-bg:/);

    // Fix 4: .byund-und's own composite now reads var(--row-bg, ...)
    // instead of a flat color-mix(...) literal, and the now-redundant
    // per-state override rules (odd-stripe / hover) that this replaces
    // are gone — the mechanism is shared, not duplicated.
    const byundUndStart = src.indexOf('.byund-und {');
    expect(byundUndStart).toBeGreaterThan(-1);
    const byundUndBody = src.slice(byundUndStart, src.indexOf('\n  }', byundUndStart));
    expect(byundUndBody).toMatch(/var\(--row-bg, transparent\), var\(--row-bg, transparent\)/);
    expect(byundUndBody).toMatch(/var\(--grid-pin-bg-base, #1d2a44\)/);
    expect(byundUndBody).not.toMatch(/color-mix\(in srgb, rgb\(126,151,184\)/);
    expect(src).not.toMatch(/\.byund-row:nth-of-type\(odd\) > \.byund-und/);
    expect(src).not.toMatch(/\.byund-row:hover > \.byund-und/);
  });

  test('live: Snapshot header "Underlying" cell is fully opaque and wins hit-testing while scrolled', async ({ page }) => {
    await setupDerivativesPage(page);
    const byundScroll = page.locator('.byund-scroll').first();
    const count = await byundScroll.count();
    if (count === 0) {
      test.skip(true, 'Snapshot grid not rendered for this fixture');
    }
    await byundScroll.evaluate((el) => { el.scrollLeft = el.scrollWidth; });
    await page.waitForTimeout(150);

    const headerUnd = page.locator('.byund-headrow > .byund-und').first();
    await expect(headerUnd).toBeVisible({ timeout: 10_000 });
    const d = await headerUnd.evaluate((el) => {
      const cs = getComputedStyle(el);
      const r = el.getBoundingClientRect();
      return { bgColor: cs.backgroundColor, bgImage: cs.backgroundImage, x: r.x, y: r.y, w: r.width, h: r.height };
    });
    expect(_isOpaqueBackground(d), `Snapshot header Underlying cell not opaque: ${JSON.stringify(d)}`).toBe(true);

    const hit = await page.evaluate(({ x, y, w, h }) => {
      const el = document.elementFromPoint(x + w / 2, y + h / 2);
      return !!el && (el.classList.contains('byund-und') || !!el.closest('.byund-und'));
    }, d);
    expect(hit, 'header Underlying cell must win hit-testing at its own coordinates after scrolling').toBe(true);
  });

  test('live: Snapshot body-row Underlying cell (odd stripe) stays opaque', async ({ page }) => {
    await setupDerivativesPage(page);
    const byundScroll = page.locator('.byund-scroll').first();
    const count = await byundScroll.count();
    if (count === 0) {
      test.skip(true, 'Snapshot grid not rendered for this fixture');
    }
    await byundScroll.evaluate((el) => { el.scrollLeft = el.scrollWidth; });
    await page.waitForTimeout(150);

    const bodyUnd = page.locator('.byund-row:not(.byund-row-total) > .byund-und').first();
    await expect(bodyUnd).toBeVisible({ timeout: 10_000 });
    const d = await bodyUnd.evaluate((el) => {
      const cs = getComputedStyle(el);
      return { bgColor: cs.backgroundColor, bgImage: cs.backgroundImage };
    });
    expect(_isOpaqueBackground(d), `Snapshot body Underlying cell not opaque: ${JSON.stringify(d)}`).toBe(true);
  });
});

test.describe('Fix 5 (P2) — every row state sets --row-bg, so its pinned cells show the real row tint', () => {
  test('source: .cand-eq, every .cand-draft variant, .cand-disabled:hover and .cand-closed:hover all set --row-bg', () => {
    const legSrc = readFileSync(LEG_ROW_SOURCE_PATH, 'utf-8');
    const checks = [
      // 2026-11-29, Fix 6: `.cand-eq`'s --row-bg is now !important (see
      // the dedicated Fix 6 describe block below), and every
      // `.cand-draft` selector now repeats `.cand-row` once more for
      // deliberate extra specificity — both shapes reflected here.
      [/\.cand-row\.cand-eq\s*\{[^}]*--row-bg:\s*rgba\(56, 189, 248, 0\.05\)\s*!important;/, '.cand-row.cand-eq'],
      [/\.cand-row\.cand-row\.cand-draft\s*\{[^}]*--row-bg:\s*rgba\(240,171,252,0\.06\);/, '.cand-row.cand-row.cand-draft'],
      [/\.cand-row\.cand-row\.cand-draft:hover\s*\{[^}]*--row-bg:\s*rgba\(240,171,252,0\.14\);/, '.cand-row.cand-row.cand-draft:hover'],
      [/\.cand-row\.cand-row\.cand-draft\.cand-draft-selected\s*\{[^}]*--row-bg:\s*rgba\(240,171,252,0\.20\);/, '.cand-row.cand-row.cand-draft.cand-draft-selected'],
      [/\.cand-row\.cand-row\.cand-draft\.cand-draft-selected:hover\s*\{[^}]*--row-bg:\s*rgba\(240,171,252,0\.26\);/, '.cand-row.cand-row.cand-draft.cand-draft-selected:hover'],
      [/\.cand-disabled:hover\s*\{[^}]*--row-bg:\s*rgba\(248,113,113,0\.05\);/, '.cand-disabled:hover'],
      [/\.cand-row\.cand-closed:hover\s*\{[^}]*--row-bg:\s*transparent;/, '.cand-row.cand-closed:hover'],
    ];
    for (const [re, label] of checks) {
      expect(legSrc, `${label} must set --row-bg`).toMatch(re);
    }
  });

  // Live checks apply the real row-state class directly to an already-
  // rendered leg row, rather than waiting on the candidate-building
  // pipeline to classify a draft/eq row from mocked data (confirmed, by
  // direct investigation, to need the real instrument-cache resolution
  // path other specs in this suite wait up to 200s for — see
  // draft_positions_derivatives_legs.spec.js's own LEG_WAIT). This still
  // exercises the REAL compiled stylesheet and the REAL DOM/cascade —
  // only the row's own classification is synthesized, not the CSS rule
  // being tested.
  test('live: a row with .cand-eq applied resolves --row-bg to its own sky tint on the pinned Account cell', async ({ page }) => {
    await setupDerivativesPage(page);
    const scrollEl = page.locator('.cand-scroll').first();
    await scrollEl.evaluate((el) => { el.scrollLeft = el.scrollWidth; });
    await page.waitForTimeout(150);

    const row = page.locator('.cand-row:not(.cand-row-total):not(.cand-row-underlying-anchor)').first();
    await expect(row).toBeVisible();
    const d = await row.evaluate((el) => {
      // Strip the zebra-stripe class first — the specificity tie between
      // `.cand-eq` and `:global(.cand-row.row-tint-odd/even)` is Fix 6's
      // own, SEPARATE bug (see that fix's dedicated coverage below).
      // This test isolates Fix 5's own change: that `.cand-eq` declares
      // --row-bg at all.
      el.classList.remove('row-tint-odd', 'row-tint-even');
      el.classList.add('cand-eq');
      const acctCell = el.querySelector('.cand-acct-cell');
      const cs = getComputedStyle(acctCell);
      return { bgImage: cs.backgroundImage, bgColor: cs.backgroundColor, rowBg: cs.getPropertyValue('--row-bg').trim() };
    });
    expect(d.rowBg, 'eq row must resolve --row-bg to its own sky tint, not the transparent default').toBe('rgba(56, 189, 248, 0.05)');
    expect(_isOpaqueBackground(d), `eq row acct cell not opaque: ${JSON.stringify(d)}`).toBe(true);
  });

  test('live: a row with .cand-draft applied resolves --row-bg to its own magenta tint on the pinned Account cell', async ({ page }) => {
    await setupDerivativesPage(page);
    const scrollEl = page.locator('.cand-scroll').first();
    await scrollEl.evaluate((el) => { el.scrollLeft = el.scrollWidth; });
    await page.waitForTimeout(150);

    const row = page.locator('.cand-row:not(.cand-row-total):not(.cand-row-underlying-anchor)').first();
    await expect(row).toBeVisible();
    const d = await row.evaluate((el) => {
      el.classList.add('cand-draft');
      const acctCell = el.querySelector('.cand-acct-cell');
      const cs = getComputedStyle(acctCell);
      return { bgImage: cs.backgroundImage, bgColor: cs.backgroundColor, rowBg: cs.getPropertyValue('--row-bg').trim() };
    });
    expect(d.rowBg).toBe('rgba(240,171,252,0.06)');
    expect(_isOpaqueBackground(d), `draft row acct cell not opaque: ${JSON.stringify(d)}`).toBe(true);
  });
});

test.describe('Fix 6 (P2) — .cand-eq / .cand-draft always beat the zebra-stripe specificity tie, never by load order', () => {
  test('source: .cand-eq uses the two-layer composite (not a flat colour) and marks both declarations !important; every .cand-draft selector repeats .cand-row for deliberate extra specificity', () => {
    const legSrc = readFileSync(LEG_ROW_SOURCE_PATH, 'utf-8');

    const eqBlock = legSrc.slice(legSrc.indexOf('.cand-row.cand-eq {'), legSrc.indexOf('\n  }', legSrc.indexOf('.cand-row.cand-eq {')));
    expect(eqBlock).not.toMatch(/background:\s*rgba\(56, 189, 248, 0\.05\)\s*!important;/);
    expect(eqBlock).toMatch(/linear-gradient\(rgba\(56, 189, 248, 0\.05\), rgba\(56, 189, 248, 0\.05\)\),\s*\n\s*var\(--grid-pin-bg-base, #1d2a44\) !important;/);
    expect(eqBlock).toMatch(/--row-bg:\s*rgba\(56, 189, 248, 0\.05\)\s*!important;/);

    for (const sel of [
      '.cand-row.cand-row.cand-draft {',
      '.cand-row.cand-row.cand-draft.cand-row-long,',
      '.cand-row.cand-row.cand-draft:hover {',
      '.cand-row.cand-row.cand-draft.cand-draft-selected {',
      '.cand-row.cand-row.cand-draft.cand-draft-selected:hover {',
    ]) {
      expect(legSrc, `expected repeated-.cand-row selector: ${sel}`).toContain(sel);
    }
    // The old single-.cand-row shape must be gone — not just the new
    // shape added alongside it.
    expect(legSrc).not.toMatch(/\n {2}\.cand-row\.cand-draft \{/);
    expect(legSrc).not.toMatch(/\n {2}\.cand-row\.cand-draft:hover \{/);
  });

  test('live: an eq row wins its own tint over the zebra stripe regardless of which stripe class it carries', async ({ page }) => {
    await setupDerivativesPage(page);
    const scrollEl = page.locator('.cand-scroll').first();
    await scrollEl.evaluate((el) => { el.scrollLeft = el.scrollWidth; });
    await page.waitForTimeout(150);

    for (const stripe of ['row-tint-odd', 'row-tint-even']) {
      const row = page.locator('.cand-row:not(.cand-row-total):not(.cand-row-underlying-anchor)').first();
      const d = await row.evaluate((el, stripeClass) => {
        el.classList.remove('row-tint-odd', 'row-tint-even', 'cand-eq');
        el.classList.add(stripeClass, 'cand-eq');
        const acctCell = el.querySelector('.cand-acct-cell');
        const cs = getComputedStyle(acctCell);
        return { bgImage: cs.backgroundImage, bgColor: cs.backgroundColor, rowBg: cs.getPropertyValue('--row-bg').trim() };
      }, stripe);
      expect(d.rowBg, `eq row on ${stripe} must still resolve its own tint, not the zebra one`).toBe('rgba(56, 189, 248, 0.05)');
      expect(_isOpaqueBackground(d), `eq row acct cell not opaque on ${stripe}: ${JSON.stringify(d)}`).toBe(true);
    }
  });

  test('live: a draft row wins its own tint over the zebra stripe regardless of which stripe class it carries', async ({ page }) => {
    await setupDerivativesPage(page);
    const scrollEl = page.locator('.cand-scroll').first();
    await scrollEl.evaluate((el) => { el.scrollLeft = el.scrollWidth; });
    await page.waitForTimeout(150);

    for (const stripe of ['row-tint-odd', 'row-tint-even']) {
      const row = page.locator('.cand-row:not(.cand-row-total):not(.cand-row-underlying-anchor)').first();
      const d = await row.evaluate((el, stripeClass) => {
        el.classList.remove('row-tint-odd', 'row-tint-even', 'cand-draft');
        el.classList.add(stripeClass, 'cand-draft');
        const acctCell = el.querySelector('.cand-acct-cell');
        const cs = getComputedStyle(acctCell);
        return { bgImage: cs.backgroundImage, bgColor: cs.backgroundColor, rowBg: cs.getPropertyValue('--row-bg').trim() };
      }, stripe);
      expect(d.rowBg, `draft row on ${stripe} must still resolve its own tint, not the zebra one`).toBe('rgba(240,171,252,0.06)');
      expect(_isOpaqueBackground(d), `draft row acct cell not opaque on ${stripe}: ${JSON.stringify(d)}`).toBe(true);
    }
  });
});

test.describe('Fix 7 (P1) — .cand-scroll / .byund-scroll scrollbar-color genuinely resolves auto in Chromium', () => {
  test('source: both scroll wrappers set an unconditional scrollbar-color/-width: auto, outside the Firefox-only @supports block', () => {
    const src = readFileSync(PAGE_SOURCE_PATH, 'utf-8');

    // Anchor on the base rule specifically (not the fullscreen-variant
    // or `:global(...) .cand-scroll` compound selectors elsewhere in
    // this file, which also contain the literal substring ".cand-scroll {").
    const candIdx = src.indexOf('\n  .cand-scroll {');
    expect(candIdx, '.cand-scroll base rule not found').toBeGreaterThan(-1);
    const candBlock = src.slice(candIdx, src.indexOf('\n  }', candIdx));
    expect(candBlock, '.cand-scroll base rule must set scrollbar-color/-width: auto unconditionally')
      .toMatch(/scrollbar-color:\s*auto;\s*\n\s*scrollbar-width:\s*auto;/);

    const byundBlock = src.slice(src.indexOf('.byund-scroll {'), src.indexOf('\n  }', src.indexOf('.byund-scroll {')));
    expect(byundBlock, '.byund-scroll must set scrollbar-color/-width: auto unconditionally')
      .toMatch(/scrollbar-color:\s*auto;\s*\n\s*scrollbar-width:\s*auto;/);

    // The Firefox-only override must still exist, unconditionally
    // targeting .cand-scroll, and must still come AFTER the base rule
    // in source order (same-specificity tie-break — Firefox's colored
    // thin scrollbar must still win there).
    const supportsIdx = src.indexOf('@supports not selector(::-webkit-scrollbar)');
    expect(supportsIdx).toBeGreaterThan(src.indexOf('.cand-scroll {'));
    expect(src.slice(supportsIdx, supportsIdx + 200)).toMatch(/scrollbar-width:\s*auto;\s*\n\s*scrollbar-color:\s*var\(--algo-amber-border\)/);
  });

  test('live: .cand-scroll and .byund-scroll resolve scrollbar-color/-width to auto (not the ambient layout thin/amber value)', async ({ page }) => {
    await setupDerivativesPage(page);
    const d = await page.evaluate(() => {
      const get = (sel) => {
        const el = document.querySelector(sel);
        if (!el) return null;
        const cs = getComputedStyle(el);
        return { scrollbarColor: cs.scrollbarColor, scrollbarWidth: cs.scrollbarWidth };
      };
      return { cand: get('.cand-scroll'), byund: get('.byund-scroll') };
    });
    expect(d.cand, '.cand-scroll not found').toBeTruthy();
    expect(d.cand.scrollbarColor).toBe('auto');
    expect(d.cand.scrollbarWidth).toBe('auto');
    expect(d.byund, '.byund-scroll not found').toBeTruthy();
    expect(d.byund.scrollbarColor).toBe('auto');
    expect(d.byund.scrollbarWidth).toBe('auto');
  });

  // .opt-kv-greeks / .opt-kv-risk carry the SAME ambient `thin`/amber
  // scrollbar-color (confirmed live, by direct investigation: both
  // resolve the identical `rgba(251, 191, 36, 0.45) rgba(148, 163, 184,
  // 0.08)` / `thin` the Legs/Snapshot grids had before this fix) — but
  // neither has a `grid-pin-sticky` pinned column (confirmed by source
  // grep: no match in either card's markup), so there is no scrolled
  // content for an overlay scrollbar to paint OVER in the first place.
  // Per the audit's own instruction, these are left unfixed on purpose,
  // not overlooked — pinned the structural absence here so this stays
  // a deliberate decision, not silent.
  test('source: .opt-kv-greeks / .opt-kv-risk have no pinned column, so no scrollbar-overlap risk to fix', () => {
    const src = readFileSync(PAGE_SOURCE_PATH, 'utf-8');
    const greeksMarkupIdx = src.indexOf('opt-kv opt-kv-greeks');
    const riskMarkupIdx = src.indexOf('opt-kv opt-kv-risk');
    expect(greeksMarkupIdx).toBeGreaterThan(-1);
    expect(riskMarkupIdx).toBeGreaterThan(-1);
    // Scan a generous window after each card's opening tag for any
    // grid-pin-sticky pinned cell — none should exist in either.
    expect(src.slice(greeksMarkupIdx, greeksMarkupIdx + 4000)).not.toContain('grid-pin-sticky');
    expect(src.slice(riskMarkupIdx, riskMarkupIdx + 4000)).not.toContain('grid-pin-sticky');
  });
});

test.describe('Fix 8 (P2) — Snapshot TOTAL row gets the same pinned divider as the Legs TOTAL row', () => {
  test('source: Snapshot TOTAL label carries grid-pin-divider, matching Legs TOTAL\'s Account cell', () => {
    const src = readFileSync(PAGE_SOURCE_PATH, 'utf-8');
    expect(src).toMatch(/<span class="byund-und byund-und-total grid-pin-sticky grid-pin-divider" title="F&O positions total">TOTAL<\/span>/);
    // The override that used to cancel it is gone.
    expect(src).not.toMatch(/\.byund-und-total\s*\{\s*font-weight:\s*800;\s*box-shadow:\s*none;\s*\}/);
    expect(src).toMatch(/\.byund-und-total\s*\{\s*font-weight:\s*800;\s*\}/);
  });

  test('live: Snapshot TOTAL label shows the off-white pinned-column divider', async ({ page }) => {
    await setupDerivativesPage(page);
    const totalLabel = page.locator('.byund-row-total > .byund-und-total').first();
    const count = await totalLabel.count();
    if (count === 0) {
      test.skip(true, 'Snapshot TOTAL row not rendered for this fixture');
    }
    const boxShadow = await totalLabel.evaluate((el) => getComputedStyle(el).boxShadow);
    expect(boxShadow, `expected the shared --grid-pin-divider box-shadow, got: ${boxShadow}`)
      .toMatch(/rgba\(255,\s*255,\s*255,\s*0\.08\)/);
  });
});

test.describe('Fix 9 (P2) — Exp Close band header pill is pinned, header has an opaque background floor', () => {
  test('source: .expiry-band-pill carries grid-pin-sticky; .expiry-band-header declares an opaque background', () => {
    const legSrc = readFileSync(LEG_ROW_SOURCE_PATH, 'utf-8');
    expect(legSrc).toMatch(/<span class="expiry-band-pill grid-pin-sticky">/);
    const headerBlock = legSrc.slice(legSrc.indexOf('.expiry-band-header {'), legSrc.indexOf('\n  }', legSrc.indexOf('.expiry-band-header {')));
    expect(headerBlock).toMatch(/background:\s*var\(--grid-pin-bg-base, #1d2a44\);/);
  });

  test('live: Exp Close band pill stays visible (sticky) and the header row is opaque, while scrolled', async ({ page }) => {
    await setupDerivativesPage(page);
    const trigger = page.locator('#opt-legs-view');
    await trigger.click();
    await page.getByRole('option', { name: /^Exp Close/ }).click();
    await page.waitForTimeout(300);

    const bandHeader = page.locator('.expiry-band-header').first();
    const count = await bandHeader.count();
    if (count === 0) {
      test.skip(true, 'no Exp Close band header rendered for this fixture');
    }
    await expect(bandHeader).toBeVisible({ timeout: 10_000 });

    const scrollEl = page.locator('.cand-scroll').first();
    await scrollEl.evaluate((el) => { el.scrollLeft = el.scrollWidth; });
    await page.waitForTimeout(150);

    const d = await bandHeader.evaluate((el) => {
      const pill = el.querySelector('.expiry-band-pill');
      const headerCs = getComputedStyle(el);
      const pillCs = getComputedStyle(pill);
      const pillRect = pill.getBoundingClientRect();
      return {
        headerBg: headerCs.backgroundColor,
        pillPosition: pillCs.position,
        pillLeft: pillCs.left,
        pillX: pillRect.x,
      };
    });
    expect(_isOpaqueBackground({ bgImage: '', bgColor: d.headerBg }), `band header not opaque: ${d.headerBg}`).toBe(true);
    expect(d.pillPosition).toBe('sticky');

    // The pill must win hit-testing at its own on-screen coordinates
    // after scrolling (i.e. it genuinely stayed in the viewport, not
    // merely `position: sticky` with no visible effect).
    const hit = await page.evaluate(() => {
      const header = document.querySelector('.expiry-band-header');
      const pill = header.querySelector('.expiry-band-pill');
      const r = pill.getBoundingClientRect();
      const el = document.elementFromPoint(r.x + 2, r.y + r.height / 2);
      return !!el && (el.classList.contains('expiry-band-pill') || !!el.closest('.expiry-band-pill'));
    });
    expect(hit, 'band pill must win hit-testing at its own coordinates after scrolling').toBe(true);
  });
});

test.describe('Fix 10 (P3) — dead rootOfLabel() virtual-root branch removed from the symbol cell', () => {
  // Full live coverage (the real "held GOLD future + GOLD option" scenario
  // this branch was added for, plus a negative control) lives in
  // derivatives_legs_gold_anchor_collision_and_color.spec.js, which this
  // commit also updates. This is just the source-level pin, kept here too
  // so every audit item has a block in this file.
  test('source: no rootOfLabel import or call remains in the symbol cell; formatSymbol(c.symbol) always renders', () => {
    const legSrc = readFileSync(LEG_ROW_SOURCE_PATH, 'utf-8');
    expect(legSrc).not.toMatch(/import\s*\{\s*rootOfLabel\s*\}/);
    expect(legSrc).not.toMatch(/\{#if c\.kind !== 'fut'/);
    expect(legSrc).not.toMatch(/rootOfLabel\(c\.symbol/);
    expect(legSrc).toMatch(/<span class="sym-main \{_optClass\}">\{formatSymbol\(c\.symbol\)\}<\/span>/);
  });
});

test.describe('Fix 11 (P3) — underlying-anchor row uses min-height, matching its .cand-row/.cand-row-total siblings', () => {
  test('source: .cand-row-underlying-anchor sets min-height, not a hard height', () => {
    const src = readFileSync(PAGE_SOURCE_PATH, 'utf-8');
    const anchorIdx = src.indexOf('.cand-row-underlying-anchor {');
    expect(anchorIdx).toBeGreaterThan(-1);
    const anchorBlock = src.slice(anchorIdx, src.indexOf('\n  }', anchorIdx));
    expect(anchorBlock).toMatch(/min-height:\s*var\(--grid-row-height\);/);
    expect(anchorBlock).not.toMatch(/\n\s*height:\s*var\(--grid-row-height\);/);
  });

  // Full live height-parity coverage (anchor row vs. a real leg row,
  // identical 26px, single internal row track, identical checkbox
  // offset) already lives in derivatives_legs_anchor_row_cell_parity.spec.js
  // (re-run as part of this fix, still green) — this is just the
  // source-level pin, kept here so every audit item has a block in
  // this file too.
});
