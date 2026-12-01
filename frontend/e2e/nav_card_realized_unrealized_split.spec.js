/**
 * nav_card_realized_unrealized_split.spec.js — FIRM NAV panel's
 * Realized/Unrealized split on the public /performance page
 * (NavCard.svelte, fed by PerformancePage.svelte).
 *
 * Operator (2026-11-29): "divide [the Cumulative figure] into realized
 * and unrealized gains. realized gains is historical gains from
 * historical performance" ... "go ahead. the performance page should
 * be accurate, and show the important performance numbers clearly."
 *
 * 2026-11-30 (operator: "you can show realized and unrealized in the
 * same row. you can show realized first and then unrealized next in
 * the same row") — both figures render inside ONE `.nav-cum` row, as
 * two inner spans (Realized first, Unrealized second), each keeping its
 * own independent sign-based color.
 *
 * Design (see PerformancePage.svelte's own comments on
 * `_realizedSinceInception`/`_unrealizedTotal` for the full reasoning):
 *   - Realized  = the server-computed `grand_net_total` from a SEPARATE,
 *     always-unfiltered `GET /api/admin/history/pnl-by-account-month`
 *     call (no `accounts` param) — never scoped by the page's own
 *     account-filter picker, so it stays consistent with FIRM NAV
 *     itself (also always firm-wide).
 *   - Unrealized = Σ positions.unrealised (via the shared
 *     `positionUnrealizedOnly()` fallback rule, nav.js) + Σ
 *     holdings.pnl (a CNC holding's whole pnl is unrealised by
 *     definition until sold) — also always firm-wide, from
 *     `rawPositions`/`rawHoldings`, never the account-filtered grid rows.
 *   - Fallback: while either value hasn't loaded, the single legacy
 *     line renders, relabelled "Portfolio Gain" (was "Cumulative") —
 *     it already combines positions + holdings per `auth.py`'s own
 *     `firm_cum_pnl` computation, so the old label understated what it
 *     covers.
 *
 * Five quality dimensions:
 *  1. SSOT   — the split renders only from the two server/computed
 *              sources named above; no third hand-typed total in this
 *              test that could silently drift from the real formula
 *              (the "both legs present" expected numbers are computed
 *              from the SAME mocked fixtures the page itself consumes).
 *  2. Perf   — every /api/** call is mocked; no live-backend round trip.
 *  3. Stale  — negatively asserts the bare word "Cumulative" never
 *              appears once the split (or the fallback) has rendered —
 *              the literal regression this fix replaces.
 *  4. Reuse  — exercises the real `positionUnrealizedOnly()` import
 *              (not a parallel hand-rolled sum) by constructing a
 *              position row the function's own fallback rule must
 *              resolve a specific way (split fields genuinely absent).
 *  5. UX     — the fallback-label case (grand_net_total genuinely
 *              absent) is covered too, not just the happy path.
 */

import { test, expect } from '@playwright/test';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';

// 2026-12-01 fix — Unrealized moved from this page's own page-local
// `rawPositions`/`rawHoldings` fetch into the SHARED, SWR-cached
// `portfolioAggregates.unrealizedTotal` (`$lib/data/portfolioStore.svelte.js`,
// backed by `positionsStore`/`pulseHoldingsStore` in marketDataStores.svelte.js
// — `md.positions`/`md.pulse.holdings` in localStorage, TTL 15 min,
// "aggressively refreshed on mount so the cache is only for instant-paint").
// That SWR cache survives across tests in the SAME browser context/origin,
// so test N's mocked fixture leaked into test N+1's initial paint before its
// own fresh mock resolved. Clear the relevant `md.*` keys via an init script
// (runs before ANY page script, including the store's own module-eval-time
// localStorage read) so every test starts from a clean cache, matching real
// production behavior on a genuinely fresh session.
test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    try {
      for (const k of ['md.positions', 'md.pulse.positions', 'md.pulse.holdings', 'md.holdings', 'md.funds']) {
        localStorage.removeItem(k);
      }
    } catch (_e) { /* storage unavailable (e.g. private mode) -- fine, nothing to clear */ }
  });
});

const GRAND_NET_TOTAL = 275_430.5;

const HIST_FIXTURE_UNFILTERED = {
  cells: [{ account: 'Z1####', month: '2026-10', realized_pnl: 50000 }],
  segment_cells: [],
  segment_net_cells: [],
  grand_net_total: GRAND_NET_TOTAL,
};

// Two position rows: one with real split fields (realised credit from
// an earlier partial close, plus a live unrealised leg — only the
// unrealised leg must count), one with NO split fields at all (the
// fallback case — whole `pnl` counts as unrealized since it's still
// open and can't have reached Historical Performance's ledger yet).
const POSITIONS_FIXTURE = {
  rows: [
    { account: 'Z1####', tradingsymbol: 'NIFTY26DECFUT', realised: 4000, unrealised: 1500, pnl: 5500, quantity: 50 },
    { account: 'Z2####', tradingsymbol: 'GOLD26DECFUT',  pnl: 2000, quantity: 1 }, // no realised/unrealised at all
  ],
  summary: [],
};
const EXPECTED_POSITIONS_UNREALIZED = 1500 + 2000; // 3500 — NOT 4000+1500+2000

const HOLDINGS_FIXTURE = {
  rows: [
    { account: 'Z1####', tradingsymbol: 'TCS', pnl: 8200, quantity: 10 },
    { account: 'Z2####', tradingsymbol: 'INFY', pnl: -900, quantity: 5 },
  ],
  summary: [],
};
const EXPECTED_HOLDINGS_UNREALIZED = 8200 - 900; // 7300

const EXPECTED_UNREALIZED_TOTAL = EXPECTED_POSITIONS_UNREALIZED + EXPECTED_HOLDINGS_UNREALIZED; // 10800

const FIRM_NAV_FIXTURE = {
  firm_nav: 21_300_000,
  firm_day_pnl: 12_345,
  firm_cum_pnl: 88_000, // deliberately != GRAND_NET_TOTAL + EXPECTED_UNREALIZED_TOTAL —
  // proves the split renders from its OWN two sources, never derived
  // from (or reconciled against) this legacy combined figure.
  as_of: '2026-11-29T12:00:00+00:00',
};

/** @param {import('@playwright/test').Page} page */
async function mockBaseline(page) {
  await page.route('**/api/**', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: [], total: 0, items: [], accounts: [] }),
    });
  });
  await page.route('**/api/positions**', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(POSITIONS_FIXTURE) }));
  await page.route('**/api/holdings**', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(HOLDINGS_FIXTURE) }));
  await page.route('**/api/auth/firm-nav**', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(FIRM_NAV_FIXTURE) }));
}

const navCum = (page) => page.locator('.nav-panel-firm .nav-cum');

test('FIRM NAV shows Realized + Unrealized, each from its own source, summing to neither firm_cum_pnl nor each other by coincidence', async ({ page }) => {
  await mockBaseline(page);
  await page.route('**/api/admin/history/pnl-by-account-month**', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(HIST_FIXTURE_UNFILTERED) }));

  await page.goto(`${BASE}/performance`, { waitUntil: 'networkidle' });

  // 2026-11-30 (operator: "you can show realized and unrealized in the
  // same row... realized first and then unrealized next") — ONE
  // `.nav-cum` row holds both figures now, each in its own inner span so
  // they can keep independent sign-based colors.
  const cum = navCum(page);
  await expect(cum).toHaveCount(1);
  await expect(cum).toBeVisible({ timeout: 15_000 });

  const rowText = await cum.textContent();

  expect(rowText).toContain('Realized:');
  expect(rowText).toContain('2.75L'); // aggCompact(275430.5)
  expect(rowText).toContain('Unrealized:');
  // Realized must appear BEFORE Unrealized in the row's own text order.
  expect(rowText.indexOf('Realized:')).toBeLessThan(rowText.indexOf('Unrealized:'));
  // EXPECTED_UNREALIZED_TOTAL = 10800 — assert via the real aggCompact
  // import rather than a hand-typed string, so this can't silently
  // drift from the formatter's own rounding rule (it rounds to the
  // nearest whole K below 1L, not a decimal — e.g. "11K", not "10.8K").
  const expectedUnrealizedStr = await page.evaluate(() => {
    // @ts-ignore — dev-only module graph import, same pattern as the
    // existing public_performance_navcard_as_of.spec.js.
    return import('/src/lib/format.js').then((m) => m.aggCompact(10800));
  });
  expect(rowText).toContain(expectedUnrealizedStr);

  // The literal regression: once the split has rendered, the old
  // single-line label must never reappear.
  expect(rowText).not.toContain('Cumulative:');
  expect(rowText).not.toContain('Portfolio Gain:');
});

test('positionUnrealizedOnly fallback rule is actually exercised, not bypassed — a split-fields-absent row counts its whole pnl', async ({ page }) => {
  await mockBaseline(page);
  await page.route('**/api/admin/history/pnl-by-account-month**', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(HIST_FIXTURE_UNFILTERED) }));

  await page.goto(`${BASE}/performance`, { waitUntil: 'networkidle' });
  const unrealizedText = await navCum(page).textContent();

  // Direct, SSOT re-derivation via the real shared helper (not a second
  // hand-typed formula) — proves the page's rendered number matches
  // calling `positionUnrealizedOnly` on the exact mocked rows.
  const recomputed = await page.evaluate(async (positionsFixture) => {
    // @ts-ignore
    const mod = await import('/src/lib/data/nav.js');
    return positionsFixture.rows.reduce((s, r) => s + mod.positionUnrealizedOnly(r), 0);
  }, POSITIONS_FIXTURE);
  expect(recomputed).toBe(EXPECTED_POSITIONS_UNREALIZED);

  const expectedTotalStr = await page.evaluate(async (total) => {
    // @ts-ignore
    const m = await import('/src/lib/format.js');
    return m.aggCompact(total);
  }, EXPECTED_UNREALIZED_TOTAL);
  expect(unrealizedText).toContain(expectedTotalStr);
});

test('sub-line + Realized/Unrealized share one row when the panel is wide, stack when narrow (2026-12-01)', async ({ page }) => {
  // Operator: "these two lines can be in one row if space is available
  // on desktop or mobile." Fixture sizing mirrors the operator's own
  // quoted figures ("+₹42K today (+0.20%)" / "Realized: +₹37.27L ·
  // Unrealized: +₹43.09L") closely enough to reproduce the same
  // combined-row-width case; `firmDayPnl` is derived server-side from
  // `positionsDayPnlStore`/`holdingsDayPnlStore` (a baseline-diff
  // formula, not the raw `day_change_val` this fixture sets), so the
  // exact rendered digits are not asserted here — only that the real,
  // whatever-they-resolve-to figures for BOTH lines land on one row
  // when wide and stack when narrow, which is the actual behaviour
  // being fixed.
  await mockBaseline(page);
  await page.route('**/api/admin/history/pnl-by-account-month**', (route) =>
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        cells: [{ account: 'Z1####', month: '2026-10', realized_pnl: 50000 }],
        segment_cells: [], segment_net_cells: [],
        grand_net_total: 3727000, // -> aggCompact = "37.27L"
      }),
    }));
  await page.route('**/api/positions**', (route) =>
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        rows: [{
          account: 'Z1####', tradingsymbol: 'NIFTY26DECFUT',
          realised: 0, unrealised: 4309000, pnl: 4309000,
          quantity: 50, day_change_val: 42000,
        }],
        summary: [],
      }),
    }));
  await page.route('**/api/holdings**', (route) =>
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: [], summary: [] }),
    }));

  // ── Wide viewport (1400px) — single-panel FIRM card caps at
  //    `max-width: 28rem` (448px); figures this size fit on one row
  //    at this width. ────────────────────────────────────────────
  await page.setViewportSize({ width: 1400, height: 900 });
  await page.goto(`${BASE}/performance`, { waitUntil: 'networkidle' });
  const cumWide = navCum(page);
  await expect(cumWide).toBeVisible({ timeout: 15_000 });
  const subWide = page.locator('.nav-panel-firm .nav-sub');
  const [subBoxWide, cumBoxWide] = await Promise.all([
    subWide.boundingBox(), cumWide.boundingBox(),
  ]);
  expect(subBoxWide).not.toBeNull();
  expect(cumBoxWide).not.toBeNull();
  // Same row — the two boxes' vertical ranges overlap (`align-items:
  // baseline` offsets each box's own top by its line's ascent, so a
  // tight top-y equality check is the wrong metric; overlap is not).
  const _onSameRow = subBoxWide.y < cumBoxWide.y + cumBoxWide.height
    && cumBoxWide.y < subBoxWide.y + subBoxWide.height;
  expect(_onSameRow).toBe(true);
  const rowTextWide = (await subWide.textContent()) + (await cumWide.textContent());
  // 2026-12-01 (operator follow-up) — the bare trailing "today" word was
  // reworded to a leading "Day P&L:" label, making explicit that this
  // figure already combines positions + holdings Day P&L (confirmed
  // correct, deliberate behavior, not something this rename changes).
  expect(rowTextWide).toContain('Day P&L:');
  expect(rowTextWide).toContain('Realized:');
  expect(rowTextWide).toContain('37.27L');
  expect(rowTextWide).toContain('Unrealized:');

  // ── Narrow viewport (360px, mobile) — same content must fall back
  //    to the original stacked layout; the row must never truncate or
  //    overlap. ───────────────────────────────────────────────────
  await page.setViewportSize({ width: 360, height: 800 });
  await page.reload({ waitUntil: 'networkidle' });
  const cumNarrow = navCum(page);
  await expect(cumNarrow).toBeVisible({ timeout: 15_000 });
  const subNarrow = page.locator('.nav-panel-firm .nav-sub');
  const [subBoxNarrow, cumBoxNarrow] = await Promise.all([
    subNarrow.boundingBox(), cumNarrow.boundingBox(),
  ]);
  expect(subBoxNarrow).not.toBeNull();
  expect(cumBoxNarrow).not.toBeNull();
  // Cumulative line sits strictly BELOW the sub-line — stacked, not combined.
  expect(cumBoxNarrow.y).toBeGreaterThan(subBoxNarrow.y + subBoxNarrow.height - 2);
});

test('falls back to the single "Portfolio Gain" line (not "Cumulative") when grand_net_total is genuinely absent', async ({ page }) => {
  await mockBaseline(page);
  // No grand_net_total field at all — the "genuinely not yet available"
  // case, distinct from a real synced-zero realized total.
  await page.route('**/api/admin/history/pnl-by-account-month**', (route) =>
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ cells: [], segment_cells: [], segment_net_cells: [] }),
    }));

  await page.goto(`${BASE}/performance`, { waitUntil: 'networkidle' });

  const cum = navCum(page);
  await expect(cum.first()).toBeVisible({ timeout: 15_000 });
  await expect(cum).toHaveCount(1);
  const text = await cum.first().textContent();
  expect(text).toContain('Portfolio Gain:');
  expect(text).not.toContain('Cumulative:');
  expect(text).not.toContain('Realized:');
  expect(text).not.toContain('Unrealized:');
});
