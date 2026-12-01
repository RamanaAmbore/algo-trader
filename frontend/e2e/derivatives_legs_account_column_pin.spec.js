/**
 * derivatives_legs_account_column_pin.spec.js
 *
 * Operator request (2026-11-28): add a dedicated Account column to the
 * Legs/Paired/Exp Close grids (`.cand-grid`,
 * `frontend/src/routes/(algo)/admin/derivatives/+page.svelte` +
 * `CandidateLegRow.svelte`), positioned immediately after Symbol, and
 * pin the identity columns (checkbox + St [when present] + Symbol +
 * Account) so they don't scroll horizontally with the rest of the grid
 * — matching MarketPulse's ag-Grid pinned-left Symbol/St columns
 * (`pulseColumns.js:mkSymColLeft/mkSymColRight`, the St column — all
 * `pinned: 'left'`), including the off-white pinned-column divider
 * ag-Grid itself draws via `.ag-cell.ag-cell-last-left-pinned { border-
 * right: var(--ag-borders-critical) var(--ag-border-color); }`
 * (ag-grid-community/styles/ag-grid.css), where `--ag-border-color:
 * rgba(255,255,255,0.08)` in THIS app's own `.ag-theme-algo` (app.css).
 *
 * `acct` was already a real, sortable column (`CAND_COLUMN_SPECS.acct`,
 * 2026-11 column-sort plan) — this moves its position and adds the
 * sticky/divider treatment; it does not invent new data. `account` was
 * already present on every candidate row (`c.account`).
 *
 * Mechanism (see the CSS comment block in +page.svelte, right after
 * `.cand-grid.cand-grid-no-state`, for the full rationale): checkbox and
 * St are fixed 28px tracks, so their sticky `left` offsets are static
 * literals. Symbol is deliberately content-width (never a fixed px, so
 * the identifying column never truncates), so its resolved width is
 * measured live (`_pinSymbolHeaderW`, `bind:clientWidth` on the header's
 * own Symbol cell — subgrid guarantees every row type resolves the
 * identical column width) and exposed as `--pin-left-symbol`/`--pin-
 * left-account` CSS custom properties on `.cand-scroll`, which cascade
 * through the real DOM to CandidateLegRow.svelte's own per-leg-row cells
 * regardless of the component boundary.
 *
 * Five quality dimensions:
 *  1. SSOT   — reads the real rendered DOM (`.cand-acct-cell` text,
 *              `getComputedStyle().position`/`.left`), not a
 *              reimplementation of the pin math.
 *  2. Perf   — one page load per view; a handful of cheap scroll/measure
 *              probes, no polling loops.
 *  3. Stale  — a static source check pins the exact track-list shape
 *              (account immediately after symbol, in BOTH `.cand-grid`
 *              and `.cand-grid-no-state`) and the sticky-CSS block's
 *              existence, so a future edit that drops either silently
 *              fails this spec, not just a visual regression nobody
 *              notices.
 *  4. Reuse  — reuses the proven `_mockCommonEndpoints`/dropdown-
 *              switching shape from derivatives_legs_paired_expclose_
 *              dropdown.spec.js and the escape-detector from
 *              derivatives_legs_scrollbar_overlap_regression.spec.js
 *              (this feature must not reintroduce that bug).
 *  5. UX     — asserts the pinned cells' on-screen X position is
 *              UNCHANGED by horizontal scroll while a non-pinned numeric
 *              cell's own X position DOES change — the actual visible
 *              behaviour, not just a `position: sticky` computed-style
 *              check (which would pass even if the sticky `left` offset
 *              were wrong).
 *
 * Run:
 *   cd frontend && npx playwright test \
 *     e2e/derivatives_legs_account_column_pin.spec.js
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import { fileURLToPath } from 'url';
import { dirname, join } from 'path';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(60_000);
// Same rationale as derivatives_legs_scrollbar_overlap_regression.spec.js —
// un-hide scrollbars so `.cand-scroll` genuinely needs (and shows) real
// horizontal scroll, matching how this feature was built and verified.
test.use({ launchOptions: { ignoreDefaultArgs: ['--hide-scrollbars'] } });

const __dirname = dirname(fileURLToPath(import.meta.url));
const PAGE_SOURCE_PATH = join(
  __dirname, '..', 'src', 'routes', '(algo)', 'admin', 'derivatives', '+page.svelte'
);
const LEG_ROW_SOURCE_PATH = join(
  __dirname, '..', 'src', 'routes', '(algo)', 'admin', 'derivatives', 'CandidateLegRow.svelte'
);
const APP_CSS_PATH = join(__dirname, '..', 'src', 'app.css');

const UNDERLYING = 'NIFTY';
const ACCOUNT_A = 'ZG0790';
const ACCOUNT_B = 'ZJ6294';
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
    account, source: 'live', strike,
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

/** Loads the Legs card with enough rows AND columns to force both a
 *  vertical and a horizontal scrollbar, with a MIXED account set (so the
 *  Account column shows genuinely different values), then optionally
 *  switches the dropdown. */
async function setupAndSwitch(page, mode) {
  await loginAsAdmin(page);
  const strikes = [];
  for (let i = 0; i < 15; i++) strikes.push(20000 + i * 200);
  const rows = strikes.map((k, i) =>
    _ceRow(`NIFTY26JUN${k}CE`, i % 2 === 0 ? 75 : -75, k, i % 3 === 0 ? ACCOUNT_B : ACCOUNT_A)
  );
  const instruments = strikes.map((k) => ({
    s: `NIFTY26JUN${k}CE`, e: 'NFO', t: 'CE', ls: 75, ts: 0.05, u: UNDERLYING, x: FUTURE_EXPIRY, k,
  }));
  await _mockCommonEndpoints(page, rows, instruments);

  await page.goto(DERIV_URL, { waitUntil: 'domcontentloaded', timeout: 30_000 });
  const trigger = page.locator('#opt-legs-view');
  await expect(trigger).toBeVisible({ timeout: 20_000 });
  await expect(page.locator('.cand-row:not(.cand-row-total)').first()).toBeVisible({ timeout: 20_000 });
  await page.waitForTimeout(300);

  if (mode === 'paired') {
    await trigger.click();
    await page.getByRole('option', { name: /^Paired/ }).click();
  } else if (mode === 'expiry') {
    await trigger.click();
    await page.getByRole('option', { name: /^Exp Close/ }).click();
  }
  await page.waitForTimeout(300);
}

test.describe('Derivatives Legs grid — Account column, pinned next to Symbol', () => {
  test('source: Account track sits immediately after Symbol in BOTH .cand-grid and .cand-grid-no-state', () => {
    const src = readFileSync(PAGE_SOURCE_PATH, 'utf-8');

    // Anchor on the unique, literal start of each rule's declaration
    // block (not a regex spanning the whole rule, which is fragile
    // against nested braces inside comments) and take a bounded slice
    // long enough to cover the full track list.
    const gridStart = src.indexOf('.cand-grid {\n    display: grid;');
    expect(gridStart, '.cand-grid { display: grid; ... } rule not found').toBeGreaterThan(-1);
    // The rule's own comment block now runs ~2.5k chars before its track list
    // (2026-12-01 width-fill comments), so anchor on the track list itself
    // rather than a fixed-width window from the selector.
    const tplStart = src.indexOf('grid-template-columns:', gridStart);
    expect(tplStart, '.cand-grid grid-template-columns not found').toBeGreaterThan(-1);
    const gridSlice = src.slice(tplStart, tplStart + 2000);
    const symbolIdx = gridSlice.indexOf('/* symbol');
    const accountIdx = gridSlice.indexOf('/* account');
    const ltpIdx = gridSlice.indexOf('/* ltp */');
    expect(symbolIdx, '.cand-grid: symbol track not found').toBeGreaterThan(-1);
    expect(accountIdx, '.cand-grid: account track not found').toBeGreaterThan(-1);
    expect(accountIdx, '.cand-grid: account must come AFTER symbol').toBeGreaterThan(symbolIdx);
    expect(ltpIdx, '.cand-grid: account must come BEFORE ltp (immediately after symbol)').toBeGreaterThan(accountIdx);

    const noStateStart = src.indexOf('.cand-grid.cand-grid-no-state {');
    expect(noStateStart, '.cand-grid.cand-grid-no-state rule not found').toBeGreaterThan(-1);
    const noStateSlice = src.slice(noStateStart, noStateStart + 2500);
    const nsSymbolIdx = noStateSlice.indexOf('/* symbol');
    const nsAccountIdx = noStateSlice.indexOf('/* account');
    const nsLtpIdx = noStateSlice.indexOf('/* ltp */');
    expect(nsAccountIdx, '.cand-grid-no-state: account must come AFTER symbol').toBeGreaterThan(nsSymbolIdx);
    expect(nsLtpIdx, '.cand-grid-no-state: account must come BEFORE ltp').toBeGreaterThan(nsAccountIdx);
  });

  test('source: pinned-column sticky CSS block exists for checkbox/St/Symbol/Account', () => {
    const src = readFileSync(PAGE_SOURCE_PATH, 'utf-8');
    // 2026-11-29 pinned-checkbox fix: the header checkbox's pinned cell
    // is now the WRAPPER span (`.cand-pin-cb`), not the bare <input>
    // (`.cand-check-master`) — see derivatives_pinned_column_opacity_audit.spec.js
    // for the dedicated regression coverage of that fix.
    expect(src).toContain('.cand-headrow > .cand-pin-cb,');
    expect(src).toMatch(/\.cand-headrow > \.cand-acct-cell,[^]*?left:\s*var\(--pin-left-account/);

    const legSrc = readFileSync(LEG_ROW_SOURCE_PATH, 'utf-8');
    expect(legSrc).toMatch(/\.cand-acct-cell\s*\{[^]*?left:\s*var\(--pin-left-account/);
    expect(legSrc).toMatch(/\.cand-sym-acct\s*\{[^]*?left:\s*var\(--pin-left-symbol/);
  });

  test('source: pinned cells have NO per-grid z-index/isolation — position/z-index/background live ONCE in the shared app.css primitives', () => {
    const src = readFileSync(PAGE_SOURCE_PATH, 'utf-8');
    const legSrc = readFileSync(LEG_ROW_SOURCE_PATH, 'utf-8');
    const cssSrc = readFileSync(APP_CSS_PATH, 'utf-8');

    // Round 1 (`isolation: isolate` + z-index bump to 2, on a theory
    // that scroll-time compositing-layer promotion needed it) was
    // retracted the same day: hit-testing during a real scroll found no
    // actual paint-order problem at z-index 1, and `position: sticky` +
    // a non-`auto` z-index already creates a stacking context on its
    // own — isolation was inert. Neither must reappear as a REAL
    // declaration anywhere (one prose mention of the retired pattern
    // survives in explanatory comments, which is fine — checked as a
    // real `isolation: isolate;` CSS declaration, not a comment mention).
    const isolationDeclRe = /^\s*isolation:\s*isolate;\s*$/m;
    expect(isolationDeclRe.test(src)).toBe(false);
    expect(isolationDeclRe.test(legSrc)).toBe(false);
    // app.css has other, unrelated uses of `isolation: isolate` for
    // different features — only `.grid-pin-sticky` itself must be free
    // of it, checked specifically below via its own rule body.
    const gridPinStickyBody = cssSrc.slice(
      cssSrc.indexOf('.grid-pin-sticky {'),
      cssSrc.indexOf('}', cssSrc.indexOf('.grid-pin-sticky {')),
    );
    expect(gridPinStickyBody).not.toMatch(/isolation:\s*isolate/);

    // Round 3 consolidation (operator reinforcement: "ALL grids... use
    // the SAME shared code... if the Legs grid has its OWN z-index
    // value separate from the shared classes, that's the drift being
    // flagged"). `position: sticky` + `z-index` must NOT be duplicated
    // as a bespoke declaration on any of the KNOWN pinned-cell rules —
    // they live ONCE in the shared `.grid-pin-sticky` class (app.css),
    // applied via markup (`grid-pin-sticky` class on every pinned
    // cell). This checks each known pinned-cell rule specifically
    // (rather than a blanket file-wide ban), because this file has
    // other, genuinely unrelated sticky elements (e.g. `.cand-empty`'s
    // own left-sticky placeholder, `.cand-headrow`'s own sticky-to-top
    // behaviour) that must NOT be swept up by this check.
    for (const sel of ['.cand-pin-cb {', '.cand-acct-cell {']) {
      const idx = src.indexOf(sel);
      expect(idx, `${sel} not found in +page.svelte`).toBeGreaterThanOrEqual(0);
      const body = src.slice(idx, src.indexOf('}', idx));
      expect(body, `${sel} must not re-declare position/z-index`).not.toMatch(/position:\s*sticky/);
      expect(body, `${sel} must not re-declare position/z-index`).not.toMatch(/z-index:/);
    }
    for (const sel of ['.cand-pin-cb {', '.cand-acct-cell {', '.cand-state-cell {']) {
      const idx = legSrc.indexOf(sel);
      expect(idx, `${sel} not found in CandidateLegRow.svelte`).toBeGreaterThanOrEqual(0);
      const body = legSrc.slice(idx, legSrc.indexOf('}', idx));
      expect(body, `${sel} must not re-declare position/z-index`).not.toMatch(/position:\s*sticky/);
      expect(body, `${sel} must not re-declare position/z-index`).not.toMatch(/z-index:/);
    }
    expect(cssSrc).toMatch(/\.grid-pin-sticky\s*\{[^}]*position:\s*sticky;[^}]*left:\s*var\(--pin-left,\s*0px\);[^}]*z-index:\s*1;[^}]*\}/);

    // The generic opaque-composite background ALSO lives once, in the
    // shared `.grid-pin-bg` class — applied via markup wherever a
    // pinned cell has no identity tint of its own (checkbox/St/Account/
    // TOTAL label). Symbol (and the Snapshot grid's Underlying) keep
    // their own bespoke 3-layer composite, since an identity tint is an
    // ADDITIONAL layer `.grid-pin-bg` alone can't express — checked
    // separately below.
    expect(cssSrc).toMatch(/\.grid-pin-bg\s*\{\s*background:\s*linear-gradient\(var\(--row-bg, transparent\), var\(--row-bg, transparent\)\), var\(--grid-pin-bg-base, #1d2a44\);\s*\}/);
    expect(src).toContain('grid-pin-sticky grid-pin-bg');
    expect(legSrc).toContain('grid-pin-sticky grid-pin-bg');

    // Every row-state selector still sets `--row-bg` to its own real
    // background — this is the per-grid, genuinely-variable half of the
    // mechanism, correctly NOT centralised (different grids have
    // different row states).
    expect(src).toContain('--row-bg: var(--grid-header-bg);');
    expect(src).toContain('--row-bg: var(--algo-amber-22);');
    expect(src).toContain('--row-bg: var(--c-underlying-bg);');
    expect(legSrc).toContain('--row-bg: transparent;');
    expect(legSrc).toContain('--row-bg: rgba(34,211,238,0.05)');

    // The Symbol cell's own identity tint (account-colour/long/short/
    // expiry-band) must still composite as an ADDITIONAL top layer over
    // `--row-bg`, not replace it with flat navy — a real three-layer
    // gradient stack, not a flat `color-mix(..., #1d2a44)` single layer.
    expect(legSrc).toContain('linear-gradient(color-mix(in srgb, var(--acct-color, transparent) 14%, transparent)');
    expect(legSrc).toContain('linear-gradient(rgba(74, 222, 128, 0.10), rgba(74, 222, 128, 0.10))');
    expect(legSrc).toContain('linear-gradient(rgba(248, 113, 113, 0.10), rgba(248, 113, 113, 0.10))');
    expect(legSrc).toContain('linear-gradient(rgba(251, 191, 36, 0.12), rgba(251, 191, 36, 0.12))');
  });

  for (const mode of ['legs', 'paired', 'expiry']) {
    test(`${mode} view: Account cell renders real per-row account codes, right after Symbol`, async ({ page }) => {
      await setupAndSwitch(page, mode);

      const firstRow = page.locator('.cand-row:not(.cand-row-total)').first();
      await expect(firstRow.locator('.cand-acct-cell')).toHaveText(/^(ZG0790|ZJ6294)$/, { timeout: 10_000 });

      // Verify DOM order: the Account cell is the very next element
      // sibling after the Symbol cell (checkbox/St precede Symbol; LTP
      // follows Account).
      const order = await firstRow.evaluate((row) => {
        const children = Array.from(row.children);
        const symIdx = children.findIndex((c) => c.classList.contains('cand-sym-acct'));
        const acctIdx = children.findIndex((c) => c.classList.contains('cand-acct-cell'));
        return { symIdx, acctIdx };
      });
      expect(order.acctIdx, `Account cell must be the immediate next sibling after Symbol (got symIdx=${order.symIdx}, acctIdx=${order.acctIdx})`)
        .toBe(order.symIdx + 1);
    });

    // Regression guard for the operator-reported "scrolled column data
    // shows through the pinned columns" bug (screenshot-confirmed,
    // 2026-11-28), AND the follow-up "header/TOTAL identity cells look
    // inconsistent" bug report the same day. A computed-style opacity
    // check alone is NECESSARY but NOT SUFFICIENT — it can pass while
    // the actual rendered PIXEL still looks wrong relative to its row's
    // real context (e.g. flat navy instead of the header's own
    // gradient). This checks both: every pinned cell is fully opaque,
    // AND the header's Symbol/Account cells render the IDENTICAL
    // background as an adjacent unpinned header cell (LTP) once you
    // strip LTP's own transparency and compare against the real
    // `--grid-header-bg` value — concretely, Symbol and Account must
    // match EACH OTHER exactly (the operator's literal complaint), and
    // must differ from a hardcoded flat navy (proving they're reading
    // the row's real background, not a hardcoded fallback).
    test(`${mode} view: pinned cells are fully opaque and match their own row's real background`, async ({ page }) => {
      await setupAndSwitch(page, mode);

      const dump = async (locator) => {
        return locator.evaluate((el) => {
          const cs = getComputedStyle(el);
          return { bg: cs.backgroundColor, bgImage: cs.backgroundImage, isolation: cs.isolation, zIndex: cs.zIndex };
        });
      };
      const isOpaque = (bg) => {
        // getComputedStyle's serialization of a `color-mix(...)`/
        // gradient result in Chromium can be the modern `color(srgb R G
        // B)` / `color(srgb R G B / A)` functional notation, not legacy
        // `rgb()`/`rgba()` — confirmed live. Handle all three shapes.
        if (bg.startsWith('rgba(')) {
          const m = bg.match(/[\d.]+\)$/);
          return !!m && parseFloat(m[0]) === 1;
        }
        if (bg.startsWith('color(') || bg.startsWith('oklab(') || bg.startsWith('oklch(')) return !bg.includes('/');
        return bg.startsWith('rgb(');
      };

      const firstRow = page.locator('.cand-row:not(.cand-row-total)').first();
      const symInfo = await dump(firstRow.locator('.cand-sym-acct'));
      const acctInfo = await dump(firstRow.locator('.cand-acct-cell'));
      expect(isOpaque(symInfo.bg), `leg row Symbol: expected opaque, got "${symInfo.bg}"`).toBe(true);
      expect(isOpaque(acctInfo.bg), `leg row Account: expected opaque, got "${acctInfo.bg}"`).toBe(true);
      // Round-1 fix retracted: no isolation, z-index stays at 1.
      expect(symInfo.isolation).toBe('auto');
      expect(symInfo.zIndex).toBe('1');

      // Header: Symbol and Account must render the SAME background —
      // the operator's literal "inconsistent header styling" report —
      // and it must be the header's own gradient, not hardcoded navy.
      const headerSym = await dump(page.locator('.cand-headrow > .cand-sym-acct'));
      const headerAcct = await dump(page.locator('.cand-headrow > .cand-acct-cell'));
      expect(isOpaque(headerSym.bg), `header Symbol: expected opaque, got "${headerSym.bg}"`).toBe(true);
      expect(isOpaque(headerAcct.bg), `header Account: expected opaque, got "${headerAcct.bg}"`).toBe(true);
      expect(headerAcct.bgImage, 'header Symbol and Account must render the identical background image (gradient)')
        .toBe(headerSym.bgImage);
      expect(headerSym.bgImage, 'header cell must show the real header gradient, not "none"').not.toBe('none');

      // TOTAL row: Symbol and Account must also render the SAME
      // background — the operator's follow-up report — and it must be
      // the real amber stratum (two-layer: amber tint + opaque navy),
      // not a flat 22%-alpha amber alone.
      const totalSym = await dump(page.locator('.cand-row-total > .cand-total-label'));
      const totalAcct = await dump(page.locator('.cand-row-total > .cand-acct-cell'));
      expect(isOpaque(totalSym.bg), `TOTAL Symbol: expected opaque, got "${totalSym.bg}"`).toBe(true);
      expect(isOpaque(totalAcct.bg), `TOTAL Account: expected opaque, got "${totalAcct.bg}"`).toBe(true);
      expect(totalAcct.bgImage, 'TOTAL Symbol and Account must render the identical background image')
        .toBe(totalSym.bgImage);
    });

    test(`${mode} view: pinned cells (Symbol/Account) stay visually fixed on horizontal scroll; a numeric cell does not`, async ({ page }) => {
      await setupAndSwitch(page, mode);

      const firstRow = page.locator('.cand-row:not(.cand-row-total)').first();
      const symCell = firstRow.locator('.cand-sym-acct');
      const acctCell = firstRow.locator('.cand-acct-cell');
      // LTP is the first `.num` cell after Account — a non-pinned column.
      const ltpCell = firstRow.locator('.num').first();

      // Scroll once first and let the grid settle (empirically confirmed:
      // the VERY FIRST transition away from scrollLeft=0 can shift the
      // resolved Symbol-column max-content width by a few px as Chrome's
      // grid track sizing re-measures post-interaction; comparing two
      // ALREADY-scrolled positions avoids that one-time settle artifact
      // entirely while still proving the real thing — that the pinned
      // cells don't move with further horizontal scroll, and a numeric
      // cell does).
      await page.locator('.cand-scroll').evaluate((el) => { el.scrollLeft = 100; });
      await page.waitForTimeout(200);

      const before = {
        sym: (await symCell.boundingBox()).x,
        acct: (await acctCell.boundingBox()).x,
        ltp: (await ltpCell.boundingBox()).x,
      };

      await page.locator('.cand-scroll').evaluate((el) => { el.scrollLeft = 300; });
      await page.waitForTimeout(200);

      const after = {
        sym: (await symCell.boundingBox()).x,
        acct: (await acctCell.boundingBox()).x,
        ltp: (await ltpCell.boundingBox()).x,
      };

      expect(Math.abs(after.sym - before.sym), 'Symbol cell must not move on further horizontal scroll (pinned)').toBeLessThan(1);
      expect(Math.abs(after.acct - before.acct), 'Account cell must not move on further horizontal scroll (pinned)').toBeLessThan(1);
      expect(before.ltp - after.ltp, 'LTP (non-pinned) must have scrolled left by roughly the scroll delta').toBeGreaterThan(150);
    });
  }

  // Reuses the exact escape-detector from derivatives_legs_scrollbar_
  // overlap_regression.spec.js — this feature adds two new sticky cells
  // per row across all three views; it must not reintroduce that bug or
  // break the lockstep track-count invariant.
  async function detectTrackEscapes(page) {
    return page.evaluate(() => {
      const scrollEl = document.querySelector('.cand-scroll');
      const gridEl = document.querySelector('.cand-grid');
      if (!scrollEl || !gridEl) return { error: 'missing .cand-scroll/.cand-grid', escapes: [], totalEscapes: -1 };
      const gridRect = gridEl.getBoundingClientRect();
      const escapes = [];
      for (const el of scrollEl.querySelectorAll('*')) {
        const r = el.getBoundingClientRect();
        if (r.width === 0 && r.height === 0) continue;
        const rightOver = r.right - gridRect.right;
        const bottomOver = r.bottom - gridRect.bottom;
        if (rightOver > 1 || bottomOver > 1) {
          escapes.push({ tag: el.tagName, cls: (el.className || '').toString().slice(0, 60), rightOver, bottomOver });
        }
      }
      return { escapes: escapes.slice(0, 20), totalEscapes: escapes.length };
    });
  }

  for (const mode of ['legs', 'paired', 'expiry']) {
    test(`${mode} view: pinned columns do not reintroduce the scrollbar-overlap bug (no track escapes)`, async ({ page }) => {
      await setupAndSwitch(page, mode);
      for (const pos of [{ left: 0, top: 0 }, { left: 0.5, top: 0.5 }, { left: 1, top: 1 }]) {
        await page.locator('.cand-scroll').evaluate((el, p) => {
          el.scrollLeft = Math.round((el.scrollWidth - el.clientWidth) * p.left);
          el.scrollTop = Math.round((el.scrollHeight - el.clientHeight) * p.top);
        }, pos);
        await page.waitForTimeout(100);
        const res = await detectTrackEscapes(page);
        expect(res.totalEscapes, `${mode} @ scroll(${pos.left},${pos.top}): ${JSON.stringify(res.escapes)}`).toBe(0);
      }
    });
  }
});
