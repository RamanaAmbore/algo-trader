/**
 * order_timeline_per_order_view.spec.js
 *
 * Covers the per-order timeline view added to OrderBook.svelte: clicking
 * an OrderCard's body now opens a LOCAL OrderTimelineDrawer instance
 * scoped to that one order (`GET /api/orders/{id}/events`) — a
 * different concept from (algo)/+layout.svelte's navbar chase-chip
 * drawer, which shows an AGGREGATE feed across every open chase order
 * via `GET /api/orders/events/recent?status=open`
 * (order_timeline_drawer_field_fix.spec.js covers that surface).
 *
 * Also covers the additive linked-orders chip strip on
 * OrderTimelineDrawer.svelte (parent/child/basket), gated entirely on
 * the new optional `linkedOrders` prop — the navbar drawer never passes
 * it, so this is scoped to OrderBook.svelte's new wiring only.
 *
 * Four scenarios:
 *   1. Clicking a card opens the drawer with THAT order's own events —
 *      not the aggregate chase feed (which is seeded with a DIFFERENT
 *      order_id/symbol so a wrong-feed bug would be visible).
 *   2. Clicking Modify / Cancel / Reconcile does NOT also open the
 *      drawer (confirms each button's existing e.stopPropagation()
 *      still blocks the card's own onclick).
 *   3. A row with parent_order_id + child_order_ids renders the chip
 *      strip; clicking a chip re-fetches and shows THAT order's events.
 *   4. A row with none of parent_order_id/child_order_ids/basket_tag
 *      set renders no chip strip at all.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

/** A plain OPEN broker row — `_rowOrigin: 'broker'` is stamped by
 *  OrderBook's own `_loadOrders()` merge step for every row returned
 *  from `fetchOrders()` (not `fetchAlgoOrdersRecent()`), which is what
 *  gates the Modify/Cancel buttons (`_isOpenBroker`) — so this row must
 *  come back from the `/api/orders/` (plain) response, never
 *  `/api/orders/algo/recent`. */
function brokerRow(overrides = {}) {
  return {
    order_id: '201', tradingsymbol: 'NIFTY26JUN25000CE', exchange: 'NFO',
    transaction_type: 'BUY', quantity: 50, status: 'OPEN',
    order_timestamp: '2026-01-01 09:00:00', price: 100, account: 'T1',
    variety: 'regular', product: 'MIS',
    ...overrides,
  };
}

/** Mocks every /api/orders/** endpoint OrderBook.svelte + the (algo)
 *  layout's own aggregate chase feed touch when /orders is loaded.
 *    - `rows`           → GET /api/orders/ (the clicked row(s))
 *    - `aggregateEvents`→ GET /api/orders/events/recent (DELIBERATELY a
 *                         different order_id so a bug that read this
 *                         feed instead of the per-order one is visible)
 *    - `eventsById`     → GET /api/orders/{id}/events, keyed by id
 *  Cancel (DELETE) / Reconcile (POST .../reconcile) are fulfilled with
 *  a harmless response so the "doesn't open the drawer" assertion
 *  isn't flaky on whatever a real backend would do with a fixture-only
 *  order id. */
async function mockOrderBookPage(page, { rows, aggregateEvents = [], eventsById = {}, algoRows = [] }) {
  // Sprint 2 (dev order-mutation lockdown) addendum — forces the
  // resolved branch to 'main' so the Modify/Cancel buttons this spec
  // clicks are deterministically enabled, independent of how fast the
  // real (otherwise-unmocked) `/api/charts/paper-status` fetch resolves
  // against the real dev backend this suite proxies to. See
  // `dev_order_mutation_lockdown.spec.js` for the actual branch-gating
  // coverage this spec is NOT testing.
  await page.route('**/api/charts/paper-status', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ enabled: true, open_order_count: 0, branch: 'main' }),
    });
  });
  await page.route('**/api/orders/**', async (route) => {
    const req = route.request();
    const url = req.url();
    const method = req.method();

    if (method === 'GET') {
      const perOrderMatch = url.match(/\/orders\/(\d+)\/events(?:\?|$)/);
      if (perOrderMatch) {
        const id = perOrderMatch[1];
        await route.fulfill({
          status: 200, contentType: 'application/json',
          body: JSON.stringify(eventsById[id] ?? eventsById[Number(id)] ?? []),
        });
        return;
      }
      if (url.includes('/orders/events/recent')) {
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(aggregateEvents) });
        return;
      }
      if (url.includes('/orders/algo/recent')) {
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(algoRows) });
        return;
      }
      if (url.includes('/orders/gtts')) {
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ gtts: [], count: 0 }) });
        return;
      }
      if (/\/api\/orders\/?(\?.*)?$/.test(url)) {
        await route.fulfill({
          status: 200, contentType: 'application/json',
          body: JSON.stringify({ rows, refreshed_at: new Date().toISOString() }),
        });
        return;
      }
      await route.continue();
      return;
    }
    if (method === 'DELETE') {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ status: 'ok' }) });
      return;
    }
    if (method === 'POST' && url.includes('/reconcile')) {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ updated: false }) });
      return;
    }
    await route.continue();
  });
}

test.describe('OrderBook — per-order timeline drawer', () => {
  test.setTimeout(60_000);

  test('clicking a card opens the drawer with that order\'s own events, not the aggregate chase feed', async ({ page }) => {
    const row = brokerRow();
    await loginAsAdmin(page);
    await mockOrderBookPage(page, {
      rows: [row],
      // Aggregate feed deliberately carries a DIFFERENT order — if the
      // drawer ever read this instead of the per-order fetch, the
      // assertions below on symbol/price would fail.
      aggregateEvents: [
        { id: 90, order_id: 999, ts: '2026-01-01T00:00:00Z', kind: 'placed', message: 'wrong feed', payload_json: null },
      ],
      eventsById: {
        201: [
          { id: 1, order_id: 201, ts: '2026-01-01T09:00:00Z', kind: 'placed', message: 'x', payload_json: null },
          { id: 2, order_id: 201, ts: '2026-01-01T09:05:00Z', kind: 'chase_modify', message: 'x', payload_json: JSON.stringify({ price: 111 }) },
        ],
      },
    });

    await page.goto('/orders');
    await page.waitForLoadState('domcontentloaded');

    const card = page.locator('.order-card').filter({ hasText: /NIFTY.*25000.*CE/ });
    await expect(card).toBeVisible({ timeout: 15_000 });
    await card.click();

    const drawer = page.locator('.otd-drawer');
    await expect(drawer).toBeVisible();
    // Real per-order data: the clicked order's own symbol + price.
    await expect(drawer.locator('.otd-symbol')).toHaveText(/NIFTY.*25000.*CE/);
    await expect(drawer.locator('.otd-ev-price', { hasText: '₹111.00' })).toBeVisible();
    // Never the aggregate feed's order_id 999 / "wrong feed" row.
    await expect(drawer).not.toContainText('Order #999');
    await expect(drawer.locator('.otd-section')).toHaveCount(1);
    // No linked-orders chip strip — this row has none of
    // parent_order_id/child_order_ids/basket_tag set.
    await expect(page.locator('.otd-linked')).toHaveCount(0);
  });

  test('clicking Modify / Cancel / Reconcile does NOT also open the timeline drawer', async ({ page }) => {
    const row = brokerRow();
    await loginAsAdmin(page);
    await mockOrderBookPage(page, { rows: [row], eventsById: { 201: [] } });

    await page.goto('/orders');
    await page.waitForLoadState('domcontentloaded');

    const card = page.locator('.order-card').filter({ hasText: /NIFTY.*25000.*CE/ });
    await expect(card).toBeVisible({ timeout: 15_000 });

    const drawer = page.locator('.otd-drawer');

    await card.locator('.lp-oc-cancel').click();
    await page.waitForTimeout(300);
    await expect(drawer).not.toBeVisible();

    // Re-query the card — a cancel attempt can trigger a reload of
    // orderRows; same mocked row still comes back from the fixture.
    const cardAfterCancel = page.locator('.order-card').filter({ hasText: /NIFTY.*25000.*CE/ });
    await cardAfterCancel.locator('.lp-oc-reconcile').click();
    await page.waitForTimeout(300);
    await expect(drawer).not.toBeVisible();

    const cardAfterReconcile = page.locator('.order-card').filter({ hasText: /NIFTY.*25000.*CE/ });
    await cardAfterReconcile.locator('.lp-oc-modify').click();
    await page.waitForTimeout(300);
    await expect(drawer).not.toBeVisible();
  });

  test('parent/child linked-orders chip strip appears and switches the drawer to the clicked linked order', async ({ page }) => {
    const row = brokerRow({
      order_id: '301', tradingsymbol: 'BANKNIFTY26JUN50000PE', transaction_type: 'SELL',
      quantity: 25, order_timestamp: '2026-01-01 09:10:00',
      parent_order_id: 300, child_order_ids: [302],
    });
    await loginAsAdmin(page);
    await mockOrderBookPage(page, {
      rows: [row],
      eventsById: {
        301: [
          { id: 1, order_id: 301, ts: '2026-01-01T09:10:00Z', kind: 'placed', message: 'x', payload_json: null },
          { id: 2, order_id: 301, ts: '2026-01-01T09:11:00Z', kind: 'chase_modify', message: 'x', payload_json: JSON.stringify({ price: 211 }) },
        ],
        300: [
          { id: 3, order_id: 300, ts: '2026-01-01T08:00:00Z', kind: 'placed', message: 'y', payload_json: null },
          { id: 4, order_id: 300, ts: '2026-01-01T08:05:00Z', kind: 'fill', message: 'y', payload_json: JSON.stringify({ fill_price: 222.5 }) },
        ],
      },
    });

    await page.goto('/orders');
    await page.waitForLoadState('domcontentloaded');

    const card = page.locator('.order-card').filter({ hasText: /BANKNIFTY.*50000.*PE/ });
    await expect(card).toBeVisible({ timeout: 15_000 });
    await card.click();

    const drawer = page.locator('.otd-drawer');
    await expect(drawer).toBeVisible();
    await expect(drawer.locator('.otd-ev-price', { hasText: '₹211.00' })).toBeVisible();

    const linked = page.locator('.otd-linked');
    await expect(linked).toBeVisible();
    const parentChip = linked.locator('.otd-chip-link', { hasText: 'Parent: #300' });
    const childChip  = linked.locator('.otd-chip-link', { hasText: 'Child: #302' });
    await expect(parentChip).toBeVisible();
    await expect(childChip).toBeVisible();

    await parentChip.click();

    // Switched to order 300's own events — new price, terminal (fill).
    await expect(drawer.locator('.otd-ev-price', { hasText: '₹222.50' })).toBeVisible();
    await expect(drawer.locator('.otd-section.otd-section-terminal')).toHaveCount(1);
    // Order 300 isn't one of the loaded orderRows, so it has no resolved
    // symbol context — falls back to "Order #300" rather than a stale
    // or wrong symbol.
    await expect(drawer).toContainText('Order #300');
  });

  test('opening a second order\'s drawer never flashes the first order\'s stale events', async ({ page }) => {
    // Regression for the operator-reported "shows chase info briefly then
    // disappears" bug: `_openOrderTimeline()` used to set `_timelineOpen =
    // true` and await the new order's fetch WITHOUT first clearing
    // `_timelineOrders`, so the drawer briefly rendered whichever order it
    // last showed until the fetch resolved. Order 202's response is
    // delayed here specifically to create an observable window where the
    // stale row would appear if the reset were missing.
    const rowA = brokerRow({ order_id: '201', tradingsymbol: 'NIFTY26JUN25000CE' });
    const rowB = brokerRow({ order_id: '202', tradingsymbol: 'BANKNIFTY26JUN50000PE', transaction_type: 'SELL' });
    await loginAsAdmin(page);
    await page.route('**/api/orders/**', async (route) => {
      const url = route.request().url();
      const method = route.request().method();
      if (method !== 'GET') { await route.continue(); return; }
      const perOrderMatch = url.match(/\/orders\/(\d+)\/events(?:\?|$)/);
      if (perOrderMatch) {
        const id = perOrderMatch[1];
        if (id === '202') {
          // Deliberately long relative to a single click+DOM-read round
          // trip, so the "snapshot right after click" check below has a
          // wide, reliable margin — a short delay would let Playwright's
          // own per-action overhead eat into it and let the real (empty)
          // response land before the snapshot is taken, masking the bug.
          await new Promise((r) => setTimeout(r, 2_000));
          await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([]) });
        } else {
          await route.fulfill({
            status: 200, contentType: 'application/json',
            body: JSON.stringify([
              { id: 1, order_id: 201, ts: '2026-01-01T09:00:00Z', kind: 'placed', message: 'x', payload_json: null },
              { id: 2, order_id: 201, ts: '2026-01-01T09:05:00Z', kind: 'chase_modify', message: 'x', payload_json: JSON.stringify({ price: 111 }) },
            ]),
          });
        }
        return;
      }
      if (url.includes('/orders/events/recent')) {
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([]) });
        return;
      }
      if (url.includes('/orders/algo/recent')) {
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([]) });
        return;
      }
      if (url.includes('/orders/gtts')) {
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ gtts: [], count: 0 }) });
        return;
      }
      if (/\/api\/orders\/?(\?.*)?$/.test(url)) {
        await route.fulfill({
          status: 200, contentType: 'application/json',
          body: JSON.stringify({ rows: [rowA, rowB], refreshed_at: new Date().toISOString() }),
        });
        return;
      }
      await route.continue();
    });

    await page.goto('/orders');
    await page.waitForLoadState('domcontentloaded');

    const cardA = page.locator('.order-card').filter({ hasText: /NIFTY.*25000.*CE/ });
    await expect(cardA).toBeVisible({ timeout: 15_000 });
    await cardA.click();

    const drawer = page.locator('.otd-drawer');
    await expect(drawer).toBeVisible();
    await expect(drawer.locator('.otd-ev-price', { hasText: '₹111.00' })).toBeVisible();

    await page.locator('.otd-close').click();
    await expect(drawer).not.toBeVisible();

    const cardB = page.locator('.order-card').filter({ hasText: /BANKNIFTY.*50000.*PE/ });
    await expect(cardB).toBeVisible();
    await cardB.click();

    // A single, non-retrying snapshot read taken immediately after the
    // click — deliberately NOT an auto-retrying `expect(...).not.toContainText()`,
    // because that style of assertion only needs to become true at SOME
    // point within its polling window, which the 2s response delay above
    // would satisfy regardless of whether the bug is present (it would
    // "pass" by waiting out the delay rather than by proving no flash
    // ever happened). A plain `textContent()` read right after the click
    // captures the DOM exactly as it stood before order 202's response
    // could possibly have arrived, so it can only pass if the reset
    // actually ran synchronously on open.
    const snapshot = await drawer.textContent();
    expect(snapshot).not.toContain('₹111.00');
    expect(snapshot).not.toMatch(/NIFTY.*25000.*CE/);

    // Once order 202's own (empty) response resolves, it settles to the
    // genuine empty state.
    await expect(page.locator('.otd-empty')).toHaveText('No open chase orders', { timeout: 3_000 });
  });

  test('an actively-chasing order (broker row WITH algo backing) fetches events by the internal AlgoOrder id, not the broker order id', async ({ page }) => {
    // Regression for the operator report (2026-11-30): "Chase is active
    // for the order... the issue is chase info not getting displayed."
    //
    // A real actively-chasing order shows up in OrderBook as a
    // broker-origin row merged with its AlgoOrder counterpart
    // (marketDataStores.svelte.js:_fetchOrdersMerged), which stamps the
    // internal AlgoOrder id onto the merged row as `_algoId` — a
    // completely different id space from the broker's own big numeric
    // `order_id`. The backend's /orders/{id}/events route only ever
    // matches against the internal AlgoOrder.id, so before this fix the
    // drawer always queried the WRONG id (the broker's) and came back
    // empty for every genuinely chasing order.
    const row = brokerRow({
      order_id: '5230522000999999', // broker's own big numeric id — deliberately NOT equal to the algo id below
      tradingsymbol: 'NIFTY26JUN25000CE',
    });
    const algoRow = {
      id: 42, // the correct internal AlgoOrder id — events below are keyed on this
      broker_order_id: '5230522000999999', // what the merge matches the broker row against
      account: 'T1', symbol: 'NIFTY26JUN25000CE', exchange: 'NFO',
      transaction_type: 'BUY', quantity: 50, initial_price: 100,
      attempts: 2, status: 'OPEN', engine: 'chase', mode: 'live',
      detail: '', created_at: '2026-01-01T09:00:00Z',
    };
    await loginAsAdmin(page);
    await mockOrderBookPage(page, {
      rows: [row],
      algoRows: [algoRow],
      eventsById: {
        // Keyed on the CORRECT internal id (42) — never on the broker's
        // order_id. If the drawer ever reverts to querying by order_id,
        // this fixture would never be reached and the test would see
        // "No open chase orders" instead.
        42: [
          { id: 1, order_id: 42, ts: '2026-01-01T09:00:00Z', kind: 'placed', message: 'x', payload_json: null },
          { id: 2, order_id: 42, ts: '2026-01-01T09:05:00Z', kind: 'chase_modify', message: 'x', payload_json: JSON.stringify({ price: 181 }) },
        ],
      },
    });

    await page.goto('/orders');
    await page.waitForLoadState('domcontentloaded');

    const card = page.locator('.order-card').filter({ hasText: /NIFTY.*25000.*CE/ });
    await expect(card).toBeVisible({ timeout: 15_000 });
    await card.click();

    const drawer = page.locator('.otd-drawer');
    await expect(drawer).toBeVisible();
    // The real chase event must actually render — proving the drawer
    // fetched order 42's events, not order 5230522000999999's (which
    // this fixture never seeds, so it would show the empty state).
    await expect(drawer.locator('.otd-ev-price', { hasText: '₹181.00' })).toBeVisible();
    await expect(page.locator('.otd-empty')).toHaveCount(0);
  });

  test('a row with no parent/child/basket fields renders no linked-orders chip strip', async ({ page }) => {
    const row = brokerRow();
    await loginAsAdmin(page);
    await mockOrderBookPage(page, { rows: [row], eventsById: { 201: [] } });

    await page.goto('/orders');
    await page.waitForLoadState('domcontentloaded');

    const card = page.locator('.order-card').filter({ hasText: /NIFTY.*25000.*CE/ });
    await expect(card).toBeVisible({ timeout: 15_000 });
    await card.click();

    await expect(page.locator('.otd-drawer')).toBeVisible();
    await expect(page.locator('.otd-linked')).toHaveCount(0);
  });
});
