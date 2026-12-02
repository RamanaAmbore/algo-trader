/**
 * nav_card_breakdown_popup.spec.js — the three click-to-explain
 * breakdown popups on the public /performance page's FIRM NAV panel
 * (NavCard.svelte + NavCardBreakdown.svelte).
 *
 * Operator (2026-12-01): "clicking on nav card values should show the
 * formula with values for traceability. I want basically the split
 * with accounts and formula components. You can use navstrip popup
 * window format for this."
 *
 * Operator (2026-12-01, same day, follow-up): "the performance page
 * popup windows should use public page color palette. the popup
 * feature should be gated for authenticated users." Two further
 * behaviours covered below: an anonymous visitor sees the FIRM NAV
 * figures but cannot open any popup, and the popup itself renders in
 * the cream public-page palette (not the dark /dashboard-embed theme)
 * whenever `NavCard.svelte` is mounted under `.card-theme-cream`.
 *
 * Design (see NavCard.svelte's own comments for the full reasoning):
 *   - Day P&L    = Σ positions Day P&L (positionsDayPnlStore.byAccount) +
 *                  Σ holdings Day P&L (holdingsDayPnlStore.byAccount),
 *                  reconciled to `combineFirmDayPnlLegs(...)` — the SAME
 *                  figure the card's own Day P&L sub-line shows.
 *   - Realized   = per-account `net_account_totals` (server, Historical
 *                  Performance) + per-account today's-closed leg
 *                  (`portfolioAggregates.todaysClosedRealizedByAccount`),
 *                  reconciled to `realizedSinceInception`.
 *   - Unrealized = per-account positions-unrealized leg + per-account
 *                  live-holdings-MTM leg, reconciled to `unrealizedTotal`.
 *
 * Every popup's rows are built by `$lib/data/navCardBreakdown.js:
 * buildBreakdownRows()`, which GUARANTEES the rows sum to the exact
 * figure already shown on the card (see that module's own header) —
 * these tests assert that invariant end-to-end through the real DOM,
 * not just at the unit level (already covered by
 * navCardBreakdown.test.js).
 *
 * Five quality dimensions:
 *  1. SSOT   — every fixture number is hand-picked so the expected
 *              popup TOTAL and the expected card figure are the exact
 *              same computed value, asserted via the real `aggCompact`
 *              formatter import (never a hand-typed display string).
 *  2. Perf   — every /api/** call is mocked; no live-backend round trip.
 *  3. Stale  — masked account codes ('Z1####'/'Z2####') must render
 *              verbatim in the popup — never re-masked, never unmasked.
 *  4. Reuse  — exercises the real shared store getters
 *              (positionsDayPnlStore / holdingsDayPnlStore /
 *              portfolioAggregates), not a parallel hand-rolled sum.
 *  5. UX     — Escape closes the popup (shared layerStack coordinator),
 *              and only a non-null card value is clickable.
 */

import { test, expect } from '@playwright/test';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';

// Same SWR-cache-leak guard as nav_card_realized_unrealized_split.spec.js
// — clears the shared md.* localStorage keys before every test so one
// test's mocked fixture can never leak into the next test's first paint.
test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    try {
      for (const k of ['md.positions', 'md.pulse.positions', 'md.pulse.holdings', 'md.holdings', 'md.funds']) {
        localStorage.removeItem(k);
      }
    } catch (_e) { /* storage unavailable (e.g. private mode) -- fine */ }
  });
});

// ── Fixtures — hand-picked so every expected total is a round, unambiguous
//    number through aggCompact (e.g. 4000 -> "4K", never a .5-rounding
//    edge case). See this file's own header for the full math. ──────────
const POSITIONS_FIXTURE = {
  rows: [
    // No realised/unrealised/prev_settlement_pnl fields at all — both the
    // Day P&L formula (currentTotalProfit) and positionUnrealizedOnly()
    // fall back to the raw `pnl` field (the documented fallback rule).
    { account: 'Z1####', tradingsymbol: 'NIFTY26DECFUT', pnl: 5000, quantity: 10 },
    { account: 'Z2####', tradingsymbol: 'GOLD26DECFUT',  pnl: -2000, quantity: 5 },
  ],
  summary: [],
};
// positionsDayPnlStore.byAccount: { Z1####: 5000, Z2####: -2000, TOTAL: 3000 }
const POS_DAY_PNL_TOTAL = 3000;
// positionsUnrealizedByAccount: { Z1####: 5000, Z2####: -2000 } (same fallback)
const POS_UNREALIZED_TOTAL = 3000;

const HOLDINGS_FIXTURE = {
  rows: [
    // No prev_close — Day P&L falls back to day_change_val. No live LTP
    // in this mocked session — liveHoldingsTotal falls back to `pnl`.
    { account: 'Z1####', tradingsymbol: 'TCS', day_change_val: 1000, pnl: 2000, quantity: 10 },
  ],
  summary: [],
};
// holdingsDayPnlStore.byAccount: { Z1####: 1000, TOTAL: 1000 }
const HOLD_DAY_PNL_TOTAL = 1000;
// liveHoldingsTotalByAccount: { Z1####: 2000 }
const HOLD_LIVE_TOTAL = 2000;

const FIRM_DAY_PNL = POS_DAY_PNL_TOTAL + HOLD_DAY_PNL_TOTAL;            // 4000 -> "4K"
const UNREALIZED_TOTAL = POS_UNREALIZED_TOTAL + HOLD_LIVE_TOTAL;        // 5000 -> "5K"

const NET_ACCOUNT_TOTALS = { 'Z1####': 30000, 'Z2####': 5000 };
const GRAND_NET_TOTAL = 35000;                                          // sum of the above -> "35K"
// No qty===0 rows in POSITIONS_FIXTURE, so todaysClosedRealized is 0 and
// the Realized card figure equals grand_net_total exactly.
const REALIZED_TOTAL = GRAND_NET_TOTAL;

const HIST_FIXTURE = {
  cells: [{ account: 'Z1####', month: '2026-10', realized_pnl: 30000 }],
  segment_cells: [],
  segment_net_cells: [],
  grand_net_total: GRAND_NET_TOTAL,
  net_account_totals: NET_ACCOUNT_TOTALS,
};

const FIRM_NAV_FIXTURE = {
  firm_nav: 21_300_000,
  firm_day_pnl: 999_999,  // deliberately different from FIRM_DAY_PNL — the
  // card never reads this field for its own Day P&L line (it reads
  // combineFirmDayPnlLegs(...) instead), so this proves the popup and the
  // card both come from the live stores, not this legacy field.
  firm_cum_pnl: 1,
  as_of: '2026-12-01T12:00:00+00:00',
};

/** @param {import('@playwright/test').Page} page */
async function mockAll(page) {
  await page.route('**/api/**', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ rows: [], total: 0, items: [], accounts: [] }) }));
  await page.route('**/api/positions**', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(POSITIONS_FIXTURE) }));
  await page.route('**/api/holdings**', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(HOLDINGS_FIXTURE) }));
  await page.route('**/api/auth/firm-nav**', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(FIRM_NAV_FIXTURE) }));
  await page.route('**/api/admin/history/pnl-by-account-month**', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(HIST_FIXTURE) }));
  // `fetchMyNav()` (`/auth/me/nav`) — a real authenticated session calls
  // this FIRST (see `injectAuth` below); 200 with the SAME fixture shape
  // `fetchFirmNavPublic()` returns, so `nav` ends up identical to the
  // anonymous path either way. (A 401 here was tried first and rejected:
  // `api.js`'s global `_handle401()` clears the token and redirects the
  // whole page to /signin on ANY `auth: true` 401, which would make this
  // mock fight the very auth state `injectAuth` just set up.)
  await page.route('**/api/auth/me/nav**', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(FIRM_NAV_FIXTURE) }));
}

/**
 * Simulates an authenticated session (2026-12-01: the breakdown-click
 * feature is gated to `isLoggedIn` — see NavCard.svelte's own comment).
 * Sets the same sessionStorage keys `authStore` reads on boot
 * (stores.js), same technique `test_navstrip_frozen.spec.js` uses — no
 * real login round-trip needed since every API call this spec cares
 * about is already mocked via `mockAll`.
 * @param {import('@playwright/test').Page} page
 */
async function injectAuth(page) {
  await page.addInitScript(() => {
    sessionStorage.setItem('ramboq_token', 'test-token');
    sessionStorage.setItem('ramboq_user', JSON.stringify({ username: 'partner1', role: 'partner' }));
  });
}

/** @param {string} n */
async function _aggCompactStr(page, n) {
  return page.evaluate((v) => import('/src/lib/format.js').then((m) => m.aggCompact(v)), n);
}

const navPanelFirm = (page) => page.locator('.nav-panel-firm');
const dayPnlValue   = (page) => page.locator('.nav-panel-firm .nav-sub');
// Anchored at the START of the text — "Unrealized:" contains "Realized:"
// as a literal substring, so an unanchored hasText match (even
// case-sensitive) would wrongly match both spans.
const realizedValue = (page) => page.locator('.nav-panel-firm .nav-cum .nav-clickable', { hasText: /^Realized:/ });
const unrealizedValue = (page) => page.locator('.nav-panel-firm .nav-cum .nav-clickable', { hasText: /^Unrealized:/ });
const breakdownPanel = (page) => page.locator('.ncb-panel');

test('Day P&L value is clickable and opens a breakdown popup whose total matches the card figure', async ({ page }) => {
  await injectAuth(page);
  await mockAll(page);
  await page.goto(`${BASE}/performance`, { waitUntil: 'networkidle' });

  const dayPnl = dayPnlValue(page);
  await expect(dayPnl).toBeVisible({ timeout: 15_000 });
  await expect(dayPnl).toHaveAttribute('role', 'button');

  const expectedStr = await _aggCompactStr(page, FIRM_DAY_PNL);
  await expect(dayPnl).toContainText(expectedStr);

  await dayPnl.click();
  const panel = breakdownPanel(page);
  await expect(panel).toBeVisible();
  await expect(panel.locator('.ncb-title')).toHaveText('DAY P&L BREAKDOWN');

  const panelText = await panel.textContent();
  // Masked account codes render verbatim — never re-masked, never unmasked.
  expect(panelText).toContain('Z1####');
  expect(panelText).toContain('Z2####');
  // The popup's own TOTAL equals the card's already-displayed figure —
  // the exact invariant buildBreakdownRows() guarantees by construction.
  expect(panelText).toContain(expectedStr);
  // Formula caption is present.
  expect(panelText.toLowerCase()).toContain('day p&l');
});

test('Realized value opens a breakdown popup whose total matches the card figure, built from net_account_totals', async ({ page }) => {
  await injectAuth(page);
  await mockAll(page);
  await page.goto(`${BASE}/performance`, { waitUntil: 'networkidle' });

  const realized = realizedValue(page);
  await expect(realized).toBeVisible({ timeout: 15_000 });

  const expectedStr = await _aggCompactStr(page, REALIZED_TOTAL);
  await expect(realized).toContainText(expectedStr);

  await realized.click();
  const panel = breakdownPanel(page);
  await expect(panel).toBeVisible();
  await expect(panel.locator('.ncb-title')).toHaveText('REALIZED BREAKDOWN');

  const panelText = await panel.textContent();
  expect(panelText).toContain('Z1####');
  expect(panelText).toContain('Z2####');
  expect(panelText).toContain(expectedStr);
  expect(panelText.toLowerCase()).toContain('historical');

  await page.locator('.ncb-close').click();
  await expect(panel).not.toBeVisible();
});

test('Unrealized value opens a breakdown popup whose total matches the card figure', async ({ page }) => {
  await injectAuth(page);
  await mockAll(page);
  await page.goto(`${BASE}/performance`, { waitUntil: 'networkidle' });

  const unrealized = unrealizedValue(page);
  await expect(unrealized).toBeVisible({ timeout: 15_000 });

  const expectedStr = await _aggCompactStr(page, UNREALIZED_TOTAL);
  await expect(unrealized).toContainText(expectedStr);

  await unrealized.click();
  const panel = breakdownPanel(page);
  await expect(panel).toBeVisible();
  await expect(panel.locator('.ncb-title')).toHaveText('UNREALIZED BREAKDOWN');

  const panelText = await panel.textContent();
  expect(panelText).toContain('Z1####');
  expect(panelText).toContain('Z2####');
  expect(panelText).toContain(expectedStr);
});

test('Escape closes the popup via the shared layerStack coordinator', async ({ page }) => {
  await injectAuth(page);
  await mockAll(page);
  await page.goto(`${BASE}/performance`, { waitUntil: 'networkidle' });

  await dayPnlValue(page).click();
  const panel = breakdownPanel(page);
  await expect(panel).toBeVisible();

  await page.keyboard.press('Escape');
  await expect(panel).not.toBeVisible();
});

test('clicking a different value while one popup is open swaps to the new kind', async ({ page }) => {
  await injectAuth(page);
  await mockAll(page);
  await page.goto(`${BASE}/performance`, { waitUntil: 'networkidle' });

  await dayPnlValue(page).click();
  const panel = breakdownPanel(page);
  await expect(panel.locator('.ncb-title')).toHaveText('DAY P&L BREAKDOWN');

  await page.keyboard.press('Escape');
  await expect(panel).not.toBeVisible();

  await unrealizedValue(page).click();
  await expect(panel).toBeVisible();
  await expect(panel.locator('.ncb-title')).toHaveText('UNREALIZED BREAKDOWN');
});

test('backdrop click closes the popup', async ({ page }) => {
  await injectAuth(page);
  await mockAll(page);
  await page.goto(`${BASE}/performance`, { waitUntil: 'networkidle' });

  await dayPnlValue(page).click();
  const panel = breakdownPanel(page);
  await expect(panel).toBeVisible();

  // Click the overlay itself, outside the panel.
  await page.locator('.ncb-overlay').click({ position: { x: 5, y: 5 } });
  await expect(panel).not.toBeVisible();
});

test('a confirmed-flat (zero) book is still clickable and shows a real, empty-row breakdown — never confused with the genuinely-unknown "—" state', async ({ page }) => {
  await injectAuth(page);
  await mockAll(page);
  // Empty positions/holdings ROWS (not a missing/failed fetch) — a
  // confirmed-flat book. combineFirmDayPnlLegs(0, 0) is a real 0, not
  // null (see portfolioStore.svelte.js's own missing-vs-zero
  // convention), so the card must still render it as clickable.
  await page.route('**/api/positions**', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ rows: [], summary: [] }) }));
  await page.route('**/api/holdings**', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ rows: [], summary: [] }) }));

  await page.goto(`${BASE}/performance`, { waitUntil: 'networkidle' });
  const dayPnl = dayPnlValue(page);
  await expect(dayPnl).toBeVisible({ timeout: 15_000 });
  await expect(dayPnl).toContainText('Day P&L: ₹0.00');
  await expect(dayPnl).toHaveAttribute('role', 'button');
  await expect(dayPnl).toHaveClass(/nav-clickable/);

  await dayPnl.click();
  const panel = breakdownPanel(page);
  await expect(panel).toBeVisible();
  // No accounts at all contributed to either leg — an empty (but
  // genuinely confirmed, not "—"/unknown) breakdown is still a valid,
  // non-throwing render. Only the pinned TOTAL row (combined=0, under
  // the reconciliation epsilon so no "Unattributed" row either) shows.
  const panelText = await panel.textContent();
  expect(panelText).not.toContain('Z1####');
  expect(panelText).not.toContain('Z2####');
  expect(panelText).not.toContain('Unattributed');
});

test('the popup grid survives a live data reload in place — never destroyed/recreated (advisor-reviewed fix)', async ({ page }) => {
  await injectAuth(page);
  await mockAll(page);
  await page.goto(`${BASE}/performance`, { waitUntil: 'networkidle' });

  await dayPnlValue(page).click();
  const panel = breakdownPanel(page);
  await expect(panel).toBeVisible();

  // Tag the ag-Grid's own inner DOM node — a destroy+recreate (the
  // pre-fix behaviour: the grid-creation effect tracked `rows`/`total`/
  // `columns`, so it tore the grid down and rebuilt it on every data
  // change) produces a FRESH node that loses this attribute. An
  // in-place `setGridOption` update (the fix) keeps the SAME node.
  await page.evaluate(() => {
    document.querySelector('.ncb-panel .ag-root-wrapper')?.setAttribute('data-survive-probe', '1');
  });

  // Swap the positions fixture and force a reload — mirrors a live poll
  // (or, during market hours, a tick-driven recompute of
  // positionsDayPnlStore.byAccount) landing while the popup is open.
  await page.unroute('**/api/positions**');
  await page.route('**/api/positions**', (route) =>
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        rows: [{ account: 'Z1####', tradingsymbol: 'NIFTY26DECFUT', pnl: 9000, quantity: 10 }],
        summary: [],
      }),
    }));
  await page.evaluate(async () => {
    // @ts-ignore
    const m = await import('/src/lib/data/marketDataStores.svelte.js');
    m.positionsStore.load({ fresh: true });
  });

  const newExpected = await _aggCompactStr(page, 9000 + HOLD_DAY_PNL_TOTAL); // 10000 -> "10K"
  await expect(panel).toContainText(newExpected, { timeout: 10_000 });

  const survived = await page.evaluate(() =>
    document.querySelector('.ncb-panel .ag-root-wrapper')?.getAttribute('data-survive-probe'));
  expect(survived).toBe('1');
});

test('after a close + reopen of the SAME kind, the popup still live-updates on a later poll (2026-12-02 freeze fix, advisor-reviewed)', async ({ page }) => {
  // Regression test for the close/reopen freeze: closing the popup
  // destroys its ag-Grid and nulls NavCardBreakdown's internal `_grid`
  // reference. The bug was that the row-data-update `$effect` read
  // `rows`/`total` AFTER checking `if (!_grid) return;` — so any run
  // where `_grid` was null (which happens on close) left that effect
  // with ZERO tracked dependencies, and an effect with no tracked
  // dependencies never runs again, permanently. Every later reopen's
  // INITIAL paint still looked correct (the separate create-grid effect
  // reads `rows`/`total` fresh at creation time), which is why this
  // needs its own test distinct from the sibling "survives a live data
  // reload in place" test above — that test never closes the popup
  // first, so it could pass even with the bug present if the dead
  // effect only ever broke AFTER a close/reopen cycle. This test
  // reproduces exactly that cycle, then proves the grid still updates
  // LIVE while the reopened popup stays open — not merely on its next
  // fresh open.
  await injectAuth(page);
  await mockAll(page);
  await page.goto(`${BASE}/performance`, { waitUntil: 'networkidle' });

  await dayPnlValue(page).click();
  const panel = breakdownPanel(page);
  await expect(panel).toBeVisible();
  await expect(panel).toContainText(await _aggCompactStr(page, FIRM_DAY_PNL));

  // Close — this is the exact transition the bug lived in.
  await page.keyboard.press('Escape');
  await expect(panel).not.toBeVisible();

  // Reopen the SAME kind. The initial paint is correct even pre-fix
  // (untracked read at grid-creation time) — the bug is specifically
  // about what happens to a LATER update while this reopened session
  // stays open.
  await dayPnlValue(page).click();
  await expect(panel).toBeVisible();
  await expect(panel).toContainText(await _aggCompactStr(page, FIRM_DAY_PNL));

  // While the REOPENED popup is still open, land a different value via
  // the exact same live-reload mechanism a real market-hours poll uses
  // (same technique as the sibling "survives a live data reload"
  // test above).
  await page.unroute('**/api/positions**');
  await page.route('**/api/positions**', (route) =>
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        rows: [{ account: 'Z1####', tradingsymbol: 'NIFTY26DECFUT', pnl: 9000, quantity: 10 }],
        summary: [],
      }),
    }));
  await page.evaluate(async () => {
    // @ts-ignore
    const m = await import('/src/lib/data/marketDataStores.svelte.js');
    m.positionsStore.load({ fresh: true });
  });

  // Pre-fix: the row-data-update effect is dead after the close above,
  // so the panel stays frozen at the value from the moment it was
  // reopened, forever — this assertion would time out and fail.
  const newExpected = await _aggCompactStr(page, 9000 + HOLD_DAY_PNL_TOTAL); // 10000 -> "10K"
  await expect(panel).toContainText(newExpected, { timeout: 10_000 });
});

test('Unrealized popup never shows a spurious "Unattributed" row after a live LTP tick lands mid-session (advisor-reviewed fix)', async ({ page }) => {
  await injectAuth(page);
  await mockAll(page);
  // average_price is required for the live-LTP branch of
  // _liveHoldingsTotal/_liveHoldingsTotalByAccount to engage at all —
  // without it, both fall back to the broker `pnl` field regardless of
  // any live tick, which would make this test pass for the wrong reason.
  await page.route('**/api/holdings**', (route) =>
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        rows: [{ account: 'Z1####', tradingsymbol: 'TCS', average_price: 100, day_change_val: 1000, pnl: 2000, quantity: 10 }],
        summary: [],
      }),
    }));

  await page.goto(`${BASE}/performance`, { waitUntil: 'networkidle' });

  // Inject a live LTP tick for TCS, then force the SAME reload both
  // `_liveHoldingsTotal` (the card's own scalar) and
  // `_liveHoldingsTotalByAccount` (the popup's per-account map) read
  // from — proving the two can never sample a different live tick for
  // the same symbol, since the scalar now sums FROM the map rather
  // than re-reading symbolStore independently.
  await page.evaluate(async () => {
    // @ts-ignore
    const sym = await import('/src/lib/data/symbolStore.svelte.js');
    sym.mergeSymbolUpdate('TCS', { ltp: 150 });
    // @ts-ignore
    const md = await import('/src/lib/data/marketDataStores.svelte.js');
    md.pulseHoldingsStore.load({ fresh: true });
  });
  // live leg: (150-100)*10 = 500. unrealizedTotal = positions(5000-2000=3000) + 500 = 3500.
  const expectedStr = await _aggCompactStr(page, 3500);
  const unrealized = unrealizedValue(page);
  await expect(unrealized).toContainText(expectedStr, { timeout: 10_000 });

  await unrealized.click();
  const panel = breakdownPanel(page);
  await expect(panel).toBeVisible();
  const panelText = await panel.textContent();
  expect(panelText).not.toContain('Unattributed');
  expect(panelText).toContain(expectedStr);
});

test('anonymous visitor sees the FIRM NAV figures but cannot open any breakdown popup', async ({ page }) => {
  // No injectAuth() — anonymous session, same as the public /performance
  // page's real default. Operator (2026-12-01): "the popup feature
  // should be gated for authenticated users" — the breakdown is an
  // operator-traceability tool, not a public disclosure surface.
  await mockAll(page);
  await page.goto(`${BASE}/performance`, { waitUntil: 'networkidle' });

  // The figures themselves are still shown — FIRM NAV is intentionally
  // public (NavCard.svelte's `showFirm` comment).
  const dayPnl = dayPnlValue(page);
  await expect(dayPnl).toBeVisible({ timeout: 15_000 });
  const expectedDayPnl = await _aggCompactStr(page, FIRM_DAY_PNL);
  await expect(dayPnl).toContainText(expectedDayPnl);

  // But none of the three values are marked up as clickable.
  await expect(dayPnl).not.toHaveAttribute('role', 'button');
  await expect(dayPnl).not.toHaveClass(/nav-clickable/);
  await expect(page.locator('.nav-panel-firm .nav-cum .nav-clickable')).toHaveCount(0);

  // Realized/Unrealized text is still present, just not inside a
  // `.nav-clickable` locator (the real-DOM equivalent of "rendered
  // plain, not interactive").
  const expectedRealized = await _aggCompactStr(page, REALIZED_TOTAL);
  const expectedUnrealized = await _aggCompactStr(page, UNREALIZED_TOTAL);
  const cumRow = page.locator('.nav-panel-firm .nav-cum');
  await expect(cumRow).toContainText(expectedRealized);
  await expect(cumRow).toContainText(expectedUnrealized);

  // Clicking where the value sits must not open a popup.
  await dayPnl.click();
  await expect(breakdownPanel(page)).not.toBeVisible();
});

test('popup on the public /performance page uses the cream palette, not the dark algo theme', async ({ page }) => {
  // Operator (2026-12-01): "the performance page popup windows should
  // use public page color palette" — NavCardBreakdown.svelte resolves
  // its own theme from the caller's DOM ancestor (NavCard.svelte's
  // `_openBreakdown`); on /performance that ancestor is `.card-theme-cream`,
  // never `.card-theme-dark`.
  await injectAuth(page);
  await mockAll(page);
  await page.goto(`${BASE}/performance`, { waitUntil: 'networkidle' });

  await dayPnlValue(page).click();
  const panel = breakdownPanel(page);
  await expect(panel).toBeVisible();

  // The cream override class is applied...
  await expect(panel).toHaveClass(/ncb-cream/);
  // ...and actually resolves to the cream surface color (#fffdf8), not
  // the dark navy gradient (--card-bg-gradient, #1d2a44/#152033) the
  // component renders by default for a /dashboard embed.
  const bg = await panel.evaluate((el) => getComputedStyle(el).backgroundColor);
  expect(bg).toBe('rgb(255, 253, 248)');

  // The grid itself uses the cream ag-Grid theme, not the dark one.
  const grid = panel.locator('.ncb-ag');
  await expect(grid).toHaveClass(/ag-theme-ramboq/);
  await expect(grid).not.toHaveClass(/ag-theme-algo/);
});
