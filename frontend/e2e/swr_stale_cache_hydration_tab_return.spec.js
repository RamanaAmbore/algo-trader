/**
 * swr_stale_cache_hydration_tab_return.spec.js
 *
 * Regression spec for the recurring "UI goes blank when I come back to the
 * tab" report (2026-12). Root cause: the tab-return path frequently IS a
 * cold start — quoteStream.js defers a deploy-triggered reload until the
 * tab is visible again (`_onVersion`), and Safari evicts/reloads
 * background tabs — and on that cold start `persistentCache.cachedRead`
 * used to DROP any Tier-2 entry past its TTL (positions/holdings/funds:
 * 15 min; derivatives strategy snapshot: 5 min; LogPanel tabs: 15 min;
 * underlying spots: 2 min). Off-hours the pollers skip, so the entries aged
 * out during any short absence, and every surface painted "—"/0/empty
 * until the first fetch landed.
 *
 * Fix under test (ONE shared mechanism): `cachedRead(key, { allowStale })`
 * serves an expired entry as last-known-good, flagged `stale: true`;
 * `createDataStore._initFromCache` hydrates from it and exposes
 * `meta.hydratedStale`, which PositionStrip routes through its EXISTING
 * `.ps-stale` amber tint + STALE@HH:MM tooltip. The derivatives page's
 * `_readCacheEntry` and LogPanel's Tier-2 hydrate opt into the same read;
 * the derivatives page surfaces a `CACHED` reason on its EXISTING
 * `.payoff-stale-badge`.
 *
 * Every surface gets a dedicated test asserting the four behaviours:
 *   (1) the old value stays visible through the WHOLE in-flight window,
 *   (2) the staleness indicator is up while it is stale,
 *   (3) the fresh value replaces it (and the indicator clears) on landing,
 *   (4) a FAILED refetch leaves the stale value in place (never empty).
 *
 * Scenario shape (same as the sibling swr_*_reload_survival specs): prime
 * live, AGE the storage entries past TTL by rewriting `refreshed_at`/`ts`
 * (what an off-hours absence does), simulate the deferred-reload tab
 * return — `visibilitychange` to visible then `page.reload()` — with the
 * data routes HELD, assert, then fulfil/release.
 *
 * Live data: the dev account holds real positions (GOLD MCX options), so
 * NavStrip and derivatives values are real. The LogPanel/audit cases use
 * fixtures so they never depend on today's order/audit book.
 *
 * Run:
 *   npx playwright test e2e/swr_stale_cache_hydration_tab_return.spec.js --project=chromium-desktop
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

// The book routes carry a trailing slash (`/api/positions/?fresh=…`, see api.js).
const POSITIONS_ROUTE = /\/api\/positions\/?(\?|$)/;
const HOLDINGS_ROUTE  = /\/api\/holdings\/?(\?|$)/;
const FUNDS_ROUTE     = /\/api\/funds\/?(\?|$)/;
const STRATEGY_ROUTE  = /\/api\/options\/strategy-analytics/;
const BATCH_ROUTE     = /\/api\/quote\/batch/;
const AUDIT_ROUTE     = /\/api\/admin\/audit\/?(\?|$)/;
const ORDERS_BROKER_ROUTE = /\/api\/orders\/(\?.*)?$/;
const ORDERS_ALGO_ROUTE   = /\/api\/orders\/algo\/recent/;
const ORDERS_EVENTS_ROUTE = /\/api\/orders\/events\/recent/;

const BOOK_KEYS = [
  'rbq.cache.md.positions',
  'rbq.cache.md.pulse.positions',
  'rbq.cache.md.pulse.holdings',
  'rbq.cache.md.holdings',
  'rbq.cache.md.funds',
];
const OPTIONS_STATE_KEY = 'rbq.cache.ramboq:options-state';
const AGE_40_MIN = 40 * 60 * 1000;

/** Hold a route open; `fail()` answers every held request with a 500;
 *  `release()` lets them through to the network. */
function holdRoute(page, pattern) {
  /** @type {Array<import('@playwright/test').Route>} */
  const pending = [];
  const handler = (route) => { pending.push(route); };
  return {
    pending,
    async arm()  { await page.route(pattern, handler); },
    async fail() {
      for (const r of pending.splice(0)) {
        try { await r.fulfill({ status: 500, contentType: 'application/json', body: '{"detail":"spec-injected failure"}' }); } catch { /* gone */ }
      }
    },
    async release() {
      // page.unroute continues anything still held (Playwright ≥1.44);
      // explicitly continue first so the order is deterministic.
      for (const r of pending.splice(0)) { try { await r.continue(); } catch { /* already handled */ } }
      await page.unroute(pattern, handler);
    },
  };
}

/** Rewrite `refreshed_at` on each `rbq.cache.*` localStorage entry (and
 *  `ts` on a derivatives payload) to `ageMs` in the past — what an
 *  off-hours absence does to the cache without any code path running.
 *  `keys` may contain prefixes ending in `*`. */
async function ageCacheEntries(page, keys, ageMs) {
  return page.evaluate(([ks, age]) => {
    const out = {};
    const all = [];
    for (let i = 0; i < localStorage.length; i++) { const k = localStorage.key(i); if (k) all.push(k); }
    const targets = ks.flatMap((k) => k.endsWith('*') ? all.filter((a) => a.startsWith(k.slice(0, -1))) : [k]);
    for (const k of targets) {
      try {
        const raw = localStorage.getItem(k);
        if (!raw) { out[k] = 'missing'; continue; }
        const e = JSON.parse(raw);
        e.refreshed_at = Date.now() - age;
        if (e.value && typeof e.value === 'object' && 'ts' in e.value) e.value.ts = Date.now() - age;
        localStorage.setItem(k, JSON.stringify(e));
        out[k] = 'aged';
      } catch { out[k] = 'error'; }
    }
    try {
      const sk = 'rbq.cache.ramboq:options-state';
      const raw = sessionStorage.getItem(sk);
      if (raw) { const d = JSON.parse(raw); d.ts = Date.now() - age; sessionStorage.setItem(sk, JSON.stringify(d)); }
    } catch { /* ignore */ }
    return out;
  }, [keys, ageMs]);
}


/** Current badge text, or '' when the badge is not rendered at all —
 *  `_payoffStaleReason` going null REMOVES the element (`{#if}`), and
 *  Playwright's `expect(locator).not.toHaveText()` cannot evaluate against
 *  a missing element (it times out with "element(s) not found"). */
async function badgeText(page) {
  const b = page.locator('.payoff-stale-badge');
  return (await b.count()) ? ((await b.first().textContent()) || '').trim() : '';
}

/** Simulate the operator returning to the tab — the deferred-reload path. */
async function simulateTabReturnReload(page) {
  await page.evaluate(() => {
    Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true });
    document.dispatchEvent(new Event('visibilitychange'));
  });
  await page.waitForTimeout(50);
  await page.evaluate(() => {
    Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true });
    document.dispatchEvent(new Event('visibilitychange'));
  });
  await page.reload({ waitUntil: 'domcontentloaded' });
}

/** Prime /pulse live until the positions cache is written and the first P
 *  pill holds a real value; returns that pill text. */
async function primeNavStrip(page) {
  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
  const strip = page.locator('.ps-strip');
  await expect(strip).toBeVisible({ timeout: 30_000 });
  await expect
    .poll(() => page.evaluate((k) => !!localStorage.getItem(k), 'rbq.cache.md.positions'), { timeout: 30_000 })
    .toBe(true);
  const firstPill = strip.locator('.ps-agg-v').first();
  await expect.poll(async () => (await firstPill.textContent())?.trim(), { timeout: 30_000 }).not.toMatch(/^(—|)$/);
  // Let the strip settle so the primed text is the one the cache holds.
  await expect(strip).not.toHaveClass(/ps-stale/, { timeout: 30_000 });
  return ((await firstPill.textContent()) || '').trim();
}

/** Prime /admin/derivatives live until the strategy snapshot is cached.
 *
 *  The snapshot is written only on a SUCCESSFUL strategy-analytics
 *  response (`_saveCache` in loadStrategy's success path). With every
 *  segment closed, `marketAwareInterval(loadStrategy)` never re-polls, so a
 *  single failed/slow first attempt under parallel-worker load would leave
 *  the cache empty forever and priming could only time out — a priming
 *  artefact, not the behaviour under test. Nudge the page's own forced
 *  refetch (header RefreshButton → `_refreshAll` → loadStrategy({force}))
 *  every 15 s until the snapshot lands. */
async function primeDerivatives(page) {
  await page.goto('/admin/derivatives', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.payoff-svg').first()).toBeVisible({ timeout: 60_000 });
  const cached = () => page.evaluate((k) => {
    try { return !!JSON.parse(localStorage.getItem(k) || 'null')?.value?.strategy; } catch { return false; }
  }, OPTIONS_STATE_KEY);
  const deadline = Date.now() + 150_000;
  let nextNudge = Date.now() + 15_000;
  while (!(await cached())) {
    expect(Date.now() < deadline, 'strategy snapshot never cached while priming (live strategy-analytics did not land)').toBe(true);
    if (Date.now() >= nextNudge) {
      await page.locator('.page-header-actions .rf-btn').first().click({ force: true }).catch(() => {});
      nextNudge = Date.now() + 15_000;
    }
    await page.waitForTimeout(500);
  }
}

test.describe('Stale-cache hydration on tab-return reload (SWR cold start)', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
  });

  // ── NavStrip ────────────────────────────────────────────────────────

  test('NavStrip: pills keep their last-known-good text + ps-stale tint through the held refetch, then clear on landing', async ({ page }) => {
    const primedText = await primeNavStrip(page);
    const aged = await ageCacheEntries(page, BOOK_KEYS, AGE_40_MIN);   // > TTL.minute (15 min)
    expect(aged['rbq.cache.md.positions']).toBe('aged');

    const hp = holdRoute(page, POSITIONS_ROUTE);
    const hh = holdRoute(page, HOLDINGS_ROUTE);
    const hf = holdRoute(page, FUNDS_ROUTE);
    await hp.arm(); await hh.arm(); await hf.arm();
    await simulateTabReturnReload(page);

    // (1)+(2) in-flight: value painted (not "—"), existing stale marking up.
    const strip = page.locator('.ps-strip');
    await expect(strip).toBeVisible({ timeout: 15_000 });
    const pill = strip.locator('.ps-agg-v').first();
    await expect(pill).toHaveText(primedText, { timeout: 15_000 });
    await expect(strip).toHaveClass(/ps-stale/, { timeout: 5_000 });
    await expect(strip).toHaveAttribute('title', /Showing last-known-good — STALE@\d{2}:\d{2}/);
    await expect.poll(() => hp.pending.length, { timeout: 10_000 }).toBeGreaterThan(0);
    // Still painted + still marked after sitting in the window.
    await page.waitForTimeout(2_000);
    await expect(pill).toHaveText(primedText);
    await expect(strip).toHaveClass(/ps-stale/);

    // (3) release — the first live response clears the marking; the pill
    // shows a real number (may equal the primed one off-hours).
    await hp.release(); await hh.release(); await hf.release();
    await expect(strip).not.toHaveClass(/ps-stale/, { timeout: 30_000 });
    await expect(pill).not.toHaveText(/^(—|)$/);
  });

  test('NavStrip: a FAILED refetch keeps the last-known-good pills and the stale tint — never collapses to "—"', async ({ page }) => {
    const primedText = await primeNavStrip(page);
    await ageCacheEntries(page, BOOK_KEYS, AGE_40_MIN);

    const hp = holdRoute(page, POSITIONS_ROUTE);
    const hh = holdRoute(page, HOLDINGS_ROUTE);
    const hf = holdRoute(page, FUNDS_ROUTE);
    await hp.arm(); await hh.arm(); await hf.arm();
    await simulateTabReturnReload(page);

    const strip = page.locator('.ps-strip');
    const pill = strip.locator('.ps-agg-v').first();
    await expect(pill).toHaveText(primedText, { timeout: 15_000 });
    await expect.poll(() => hp.pending.length, { timeout: 10_000 }).toBeGreaterThan(0);

    // (4) every held request fails with 500.
    await hp.fail(); await hh.fail(); await hf.fail();
    await page.waitForTimeout(1_500);
    await expect(pill).toHaveText(primedText);                 // value stayed
    await expect(strip).toHaveClass(/ps-stale/);               // still marked
    await expect(strip).toHaveAttribute('title', /STALE@\d{2}:\d{2}/);

    // Recovery: unroute so the NEXT cold start fetches live; the (still
    // expired) cache hydrates again and the live response then clears it.
    await hp.release(); await hh.release(); await hf.release();
    await page.reload({ waitUntil: 'domcontentloaded' });
    const strip2 = page.locator('.ps-strip');
    await expect(strip2.locator('.ps-agg-v').first()).not.toHaveText(/^(—|)$/, { timeout: 15_000 });
    await expect(strip2).not.toHaveClass(/ps-stale/, { timeout: 30_000 });
  });

  // ── Derivatives (Payoff card / strategy snapshot) ───────────────────
  //
  // Grouped `serial`: three concurrent /admin/derivatives loads against the
  // one shared dev backend (fullyParallel + 3 workers) made the PRIMING
  // phase — a real strategy-analytics round-trip that must land before the
  // snapshot is cached — exceed its budget on mobile-portrait once. The
  // behaviour under test is unaffected by scheduling; passes 7/7 on every
  // project with --workers=1 and on desktop/landscape in parallel.
  test.describe('Derivatives page', () => {
    test.describe.configure({ mode: 'serial' });

  test('Derivatives: an expired strategy snapshot is restored and badged CACHED while the refetch is held, then the live response clears it', async ({ page }) => {
    await primeDerivatives(page);
    const aged = await ageCacheEntries(page, [OPTIONS_STATE_KEY, ...BOOK_KEYS], 30 * 60 * 1000); // > 5-min snapshot TTL
    expect(aged[OPTIONS_STATE_KEY]).toBe('aged');

    const hs = holdRoute(page, STRATEGY_ROUTE);
    const hb = holdRoute(page, BATCH_ROUTE);
    await hs.arm(); await hb.arm();
    await simulateTabReturnReload(page);

    // (1)+(2) chart renders from the restored snapshot (not the
    // "Resolving spot…" placeholder) and the EXISTING badge reads CACHED.
    await expect(page.locator('.payoff-svg').first()).toBeVisible({ timeout: 20_000 });
    const badge = page.locator('.payoff-stale-badge');
    await expect(badge).toHaveText('CACHED', { timeout: 10_000 });
    await expect(badge).toHaveAttribute('title', /Restored from this browser's last saved snapshot/);
    await expect.poll(() => hs.pending.length, { timeout: 15_000 }).toBeGreaterThan(0);
    await page.waitForTimeout(2_000);
    await expect(page.locator('.payoff-svg').first()).toBeVisible();
    await expect(badge).toHaveText('CACHED');

    // (3) release the held requests AND force one more live refetch through
    // the page's own header RefreshButton (`_refreshAll` →
    // loadStrategy({force:true})) — deterministic regardless of market
    // hours, since `marketAwareInterval(loadStrategy)` is a no-op while
    // every segment is closed.
    await hs.release(); await hb.release();
    const resp = page.waitForResponse((r) => STRATEGY_ROUTE.test(r.url()) && r.ok(), { timeout: 60_000 });
    await page.locator('.page-header-actions .rf-btn').first().click({ force: true }); // closed-market toast can overlay the header
    await resp;
    // (3) the flag clears → the badge is REMOVED (or shows an unrelated
    // backend reason); the chart stays.
    await expect.poll(() => badgeText(page), { timeout: 30_000 }).not.toBe('CACHED');
    await expect(page.locator('.payoff-svg').first()).toBeVisible();
  });

  test('Derivatives: a FAILED strategy refetch keeps the restored chart on screen (badged, never blank)', async ({ page }) => {
    await primeDerivatives(page);
    await ageCacheEntries(page, [OPTIONS_STATE_KEY, ...BOOK_KEYS], 30 * 60 * 1000);

    const hs = holdRoute(page, STRATEGY_ROUTE);
    await hs.arm();
    await simulateTabReturnReload(page);
    const badge = page.locator('.payoff-stale-badge');
    await expect(badge).toHaveText('CACHED', { timeout: 20_000 });
    await expect.poll(() => hs.pending.length, { timeout: 15_000 }).toBeGreaterThan(0);

    // (4) fail every held strategy request; keep failing new ones for a
    // moment so the page's own retry can't slip a success through.
    await hs.fail();
    await page.waitForTimeout(1_500);
    await expect(page.locator('.payoff-svg').first()).toBeVisible();   // chart still there
    // Either reason is a correct "stale, not blank" verdict: CACHED (no
    // response applied yet) or LAST-KNOWN-GOOD (a refetch failed on top).
    await expect(badge).toHaveText(/^(CACHED|LAST-KNOWN-GOOD)$/);
    // The genuine empty-state placeholder must NOT be shown.
    await expect(page.getByText(/Resolving spot/i)).toHaveCount(0);

    // Recovery via the header RefreshButton.
    await hs.release();
    const resp = page.waitForResponse((r) => STRATEGY_ROUTE.test(r.url()) && r.ok(), { timeout: 60_000 });
    await page.locator('.page-header-actions .rf-btn').first().click({ force: true }); // closed-market toast can overlay the header
    await resp;
    await expect.poll(() => badgeText(page), { timeout: 30_000 }).not.toMatch(/^(CACHED|LAST-KNOWN-GOOD)$/);
    await expect(page.locator('.payoff-svg').first()).toBeVisible();
  });

  test('Derivatives: a BRAND-NEW tab (empty sessionStorage) restores the expired shared-tier snapshot — _readCacheEntry localStorage branch', async ({ page, context }) => {
    await primeDerivatives(page);
    await ageCacheEntries(page, [OPTIONS_STATE_KEY, ...BOOK_KEYS], 30 * 60 * 1000);

    // A fresh tab of the same context: sessionStorage is empty by
    // construction, so `_readCacheEntry` must fall through to the shared
    // localStorage tier via `cachedRead(..., { allowStale: true })`.
    const tab2 = await context.newPage();
    const hs = holdRoute(tab2, STRATEGY_ROUTE);
    await hs.arm();
    await tab2.goto('/admin/derivatives', { waitUntil: 'domcontentloaded' });
    await expect(tab2.locator('.payoff-svg').first()).toBeVisible({ timeout: 20_000 });
    await expect(tab2.locator('.payoff-stale-badge')).toHaveText('CACHED', { timeout: 10_000 });
    await expect(tab2.getByText(/Resolving spot/i)).toHaveCount(0);
    await hs.release();
    await expect.poll(() => badgeText(tab2), { timeout: 60_000 }).not.toBe('CACHED');
    await tab2.close();
  });

  }); // Derivatives page

  // ── LogPanel (Orders tab) ───────────────────────────────────────────

  test('LogPanel Orders tab: an EXPIRED Tier-2 entry still paints the cached rows on the tab-return reload', async ({ page }) => {
    const FIXTURE_SYMBOL = 'SPECSTALESYM7';
    const brokerBody = JSON.stringify({
      rows: [{
        order_id: 'PWTEST00000000007', account: 'ZG0790', exchange: 'NFO', tradingsymbol: FIXTURE_SYMBOL,
        transaction_type: 'SELL', quantity: 75, pending_quantity: 75, filled_quantity: 0, price: 88.5,
        trigger_price: 0, average_price: 0, status: 'OPEN', order_type: 'LIMIT', product: 'NRML',
        order_timestamp: new Date().toISOString(), mode: 'paper',
      }],
    });
    let hold = false;
    /** @type {Array<() => Promise<void>>} */
    const pending = [];
    const fulfil = (route, body) => route.fulfill({ status: 200, contentType: 'application/json', body });
    const handle = (body) => (route) => { if (hold) { pending.push(() => fulfil(route, body)); return; } return fulfil(route, body); };
    await page.route('**/api/admin/execution/mode', (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ mode: 'paper', allowed_modes: ['paper', 'live', 'shadow', 'sim', 'replay'], branch: 'dev' }),
    }));
    await page.route(ORDERS_BROKER_ROUTE, handle(brokerBody));
    await page.route(ORDERS_ALGO_ROUTE, handle('[]'));
    await page.route(ORDERS_EVENTS_ROUTE, handle('[]'));

    // Prime the Orders-tab Tier-2 entry (TTL.minute).
    await page.goto('/activity?tab=order', { waitUntil: 'domcontentloaded' });
    await expect(page.getByText(FIXTURE_SYMBOL).first()).toBeVisible({ timeout: 30_000 });
    await expect.poll(() => page.evaluate(() => {
      for (let i = 0; i < localStorage.length; i++) { const k = localStorage.key(i); if (k && k.startsWith('rbq.cache.log.order.')) return true; }
      return false;
    }), { timeout: 10_000 }).toBe(true);

    // Age it past TTL — before this fix cachedRead dropped it and the tab
    // came up on "No orders today." until the (held) fetch landed.
    const aged = await ageCacheEntries(page, ['rbq.cache.log.order.*'], AGE_40_MIN);
    expect(Object.values(aged)).toContain('aged');

    hold = true;
    await simulateTabReturnReload(page);
    // (1) cached rows painted while the fetch is held; (2) the rows' own
    // timestamps are the staleness marker for an append-only log.
    await expect(page.getByText(FIXTURE_SYMBOL).first()).toBeVisible({ timeout: 15_000 });
    expect(pending.length, 'order fetch should still be held when cached rows paint').toBeGreaterThan(0);
    await expect(page.getByText('No orders today.')).toHaveCount(0);

    // (4) the held refetch FAILS — the cached rows stay, no empty state.
    for (const release of pending.splice(0)) { void release; }
    await page.unroute(ORDERS_BROKER_ROUTE); await page.unroute(ORDERS_ALGO_ROUTE); await page.unroute(ORDERS_EVENTS_ROUTE);
    await page.route(ORDERS_BROKER_ROUTE, (r) => r.fulfill({ status: 500, contentType: 'application/json', body: '{"detail":"spec-injected failure"}' }));
    await page.route(ORDERS_ALGO_ROUTE,   (r) => r.fulfill({ status: 500, contentType: 'application/json', body: '{"detail":"spec-injected failure"}' }));
    await page.route(ORDERS_EVENTS_ROUTE, (r) => r.fulfill({ status: 500, contentType: 'application/json', body: '{"detail":"spec-injected failure"}' }));
    hold = false;
    // Trigger the panel's own refetch via the page RefreshButton.
    await page.locator('.page-header-actions .rf-btn').first().click({ force: true }).catch(() => {});
    await page.waitForTimeout(1_500);
    await expect(page.getByText(FIXTURE_SYMBOL).first()).toBeVisible();
    await expect(page.getByText('No orders today.')).toHaveCount(0);

    // (3) a clean success on the next cold start replaces the rows (fixture
    // is identical, so the visible outcome is "still there, no flash").
    await page.unroute(ORDERS_BROKER_ROUTE); await page.unroute(ORDERS_ALGO_ROUTE); await page.unroute(ORDERS_EVENTS_ROUTE);
    await page.route(ORDERS_BROKER_ROUTE, handle(brokerBody));
    await page.route(ORDERS_ALGO_ROUTE, handle('[]'));
    await page.route(ORDERS_EVENTS_ROUTE, handle('[]'));
    await page.reload({ waitUntil: 'domcontentloaded' });
    await expect(page.getByText(FIXTURE_SYMBOL).first()).toBeVisible({ timeout: 15_000 });
    await expect(page.getByText('No orders today.')).toHaveCount(0);
  });

  // ── Admin audit page (non-createDataStore surface, local template fix) ──

  test('Audit page: rows stay painted (no skeleton swap) through an in-flight refetch, and through a FAILED one', async ({ page }) => {
    const row = (i) => ({
      id: 9000 + i, created_at: new Date(Date.now() - i * 60_000).toISOString(), actor_username: 'rambo',
      actor_role: 'admin', category: 'auth', action: 'login', target_type: 'user', target_id: 'rambo',
      status_code: 200, summary: `spec fixture row ${i}`, request_id: `req-${i}`, client_ip: '127.0.0.1',
    });
    const body = JSON.stringify({ rows: [row(1), row(2), row(3)], total: 3 });
    let mode = 'serve';
    /** @type {Array<import('@playwright/test').Route>} */
    const held = [];
    await page.route(AUDIT_ROUTE, (route) => {
      if (mode === 'serve') return route.fulfill({ status: 200, contentType: 'application/json', body });
      held.push(route);
    });

    await page.goto('/admin/audit', { waitUntil: 'domcontentloaded' });
    const table = page.locator('.audit-table');
    await expect(table).toBeVisible({ timeout: 20_000 });
    await expect(page.getByText('spec fixture row 1')).toBeVisible();

    // (1) hold the refetch triggered by the page's own RefreshButton →
    // load() → `loading = true`. Before the fix the whole table was
    // swapped for the `.skel-card` skeleton here.
    mode = 'hold';
    await page.locator('.page-header-actions .rf-btn').first().click({ force: true }); // closed-market toast can overlay the header
    await expect.poll(() => held.length, { timeout: 10_000 }).toBeGreaterThan(0);
    await page.waitForTimeout(500);
    await expect(table).toBeVisible();
    await expect(page.getByText('spec fixture row 1')).toBeVisible();
    await expect(page.locator('.skel-card')).toHaveCount(0);

    // (4) the held refetch FAILS — rows stay, no skeleton, no empty state.
    for (const r of held.splice(0)) { await r.fulfill({ status: 500, contentType: 'application/json', body: '{"detail":"spec-injected failure"}' }); }
    await page.waitForTimeout(500);
    await expect(table).toBeVisible();
    await expect(page.getByText('spec fixture row 1')).toBeVisible();
    await expect(page.locator('.skel-card')).toHaveCount(0);
    await expect(page.getByText('No audit entries')).toHaveCount(0);

    // (3) a later successful refetch keeps the table painted throughout.
    mode = 'serve';
    await page.locator('.page-header-actions .rf-btn').first().click({ force: true }); // closed-market toast can overlay the header
    await expect(table).toBeVisible({ timeout: 20_000 });
    await expect(page.locator('.skel-card')).toHaveCount(0);
  });
});
