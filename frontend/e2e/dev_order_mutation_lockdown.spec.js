/**
 * dev_order_mutation_lockdown.spec.js
 *
 * Sprint 2 — Dev cannot modify/cancel/kill a live broker order.
 *
 * Dev and prod share the SAME real broker session via conn_service
 * (CLAUDE.md's broker-isolation note). Before this fix, an admin on
 * dev.ramboq.com holding a real broker order id could modify, cancel,
 * or kill a genuinely live order on prod's real account — `orders.py`'s
 * `modify_order`/`cancel_order`/`cancel_all_orders` and `kill_chase`'s
 * live branch had zero dev/prod check.
 *
 * The real guard is the backend 403 (`_refuse_broker_mutation_on_dev`);
 * this spec covers the UX-only frontend disable — OrderBook's inline
 * Modify/Cancel buttons (which ALWAYS target a real broker order, by
 * construction — `_isOpenBroker` requires `_rowOrigin === 'broker'`,
 * and a paper/sim/shadow/replay fill never reaches the real broker
 * order book) and ChaseCard's Kill button (narrower — only a
 * `mode === 'live'` row reaches a real broker.cancel_order call).
 *
 * Branch is forced deterministically by mocking `/api/charts/paper-
 * status`'s `branch` field — the SAME real frontend branch-check the
 * app already ships (see `page_recorder_payoff_auth_gating.spec.js`'s
 * header comment for the underlying mechanism this reproduces).
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(60_000);

/** Forces the (algo) layout's `algoStatus.branch` context value. */
function mockBranch(page, branch) {
  return page.route('**/api/charts/paper-status', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ enabled: branch === 'main', open_order_count: 0, branch }),
    });
  });
}

/** Forces the branch fetch to FAIL, so `algoStatus.branch` resolves to
 *  `undefined` (the layout's `pollPaper()` swallows the error, leaving
 *  `paperStatus` at its initial `{ enabled: false, open_order_count: 0 }`
 *  shape — no `branch` key at all). This is the fail-open boundary:
 *  neither `OrderBook._devLiveMutationLocked()` nor `ChaseCard._devLiveKillLocked()`
 *  may lock a control on an UNRESOLVED branch — only on a CONFIRMED
 *  non-'main' one. The real guard is always the backend 403; this
 *  proves the cosmetic disable never fails toward blocking a legitimate
 *  prod operator on a slow/broken paper-status fetch. */
function mockBranchUnresolved(page) {
  return page.route('**/api/charts/paper-status', (route) => route.abort());
}

const _NOW_ISO = '2026-09-30T04:30:00.000Z';

const _BROKER_ROW = {
  order_id: 'B7001', account: 'T1', exchange: 'NFO', tradingsymbol: 'RBQ-DEVLOCK1',
  transaction_type: 'BUY', quantity: 50, pending_quantity: 50, filled_quantity: 0,
  price: 100, trigger_price: 0, average_price: 0, status: 'OPEN',
  order_type: 'LIMIT', product: 'MIS', variety: 'regular',
  order_timestamp: '2026-09-30 09:05:00',
};

function mockOrdersEndpoints(page, { chaseRows = [] } = {}) {
  return page.route('**/api/orders/**', async (route) => {
    const req = route.request();
    if (req.method() !== 'GET') { await route.continue(); return; }
    const url = req.url();
    if (url.includes('/orders/gtts')) {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ gtts: [], count: 0 }) });
      return;
    }
    if (url.includes('/orders/chases/active')) {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(chaseRows) });
      return;
    }
    if (url.includes('/orders/algo/recent')) {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([]) });
      return;
    }
    if (/\/api\/orders\/?(\?.*)?$/.test(url)) {
      await route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ rows: [_BROKER_ROW], refreshed_at: new Date().toISOString() }),
      });
      return;
    }
    await route.continue();
  });
}

test.describe('OrderBook Modify/Cancel — disabled on a mocked dev branch', () => {
  test('a live broker order\'s Modify/Cancel buttons are disabled with the dev tooltip', async ({ page }) => {
    await loginAsAdmin(page);
    await mockBranch(page, 'dev');
    await mockOrdersEndpoints(page);
    await page.clock.setFixedTime(new Date(_NOW_ISO));

    await page.goto('/orders');
    await page.waitForLoadState('domcontentloaded');
    await page.waitForSelector('.ob-status-bar', { timeout: 15_000 });
    await page.waitForTimeout(600);

    const card = page.locator('.oc-book-grid .order-card', { hasText: 'RBQ-DEVLOCK1' });
    await expect(card).toHaveCount(1);

    const modifyBtn = card.locator('.lp-oc-modify');
    const cancelBtn = card.locator('.lp-oc-cancel');
    await expect(modifyBtn).toBeDisabled();
    await expect(cancelBtn).toBeDisabled();
    await expect(modifyBtn).toHaveAttribute('title', 'Live orders are managed from prod');
    await expect(cancelBtn).toHaveAttribute('title', 'Live orders are managed from prod');
  });

  test('on a mocked prod branch, the same buttons remain enabled', async ({ page }) => {
    await loginAsAdmin(page);
    await mockBranch(page, 'main');
    await mockOrdersEndpoints(page);
    await page.clock.setFixedTime(new Date(_NOW_ISO));

    await page.goto('/orders');
    await page.waitForLoadState('domcontentloaded');
    await page.waitForSelector('.ob-status-bar', { timeout: 15_000 });
    await page.waitForTimeout(600);

    const card = page.locator('.oc-book-grid .order-card', { hasText: 'RBQ-DEVLOCK1' });
    await expect(card).toHaveCount(1);

    await expect(card.locator('.lp-oc-modify')).toBeEnabled();
    await expect(card.locator('.lp-oc-cancel')).toBeEnabled();
  });

  test('a stale-enabled Cancel click that still reaches the backend 403 surfaces a toast, not just the inline banner', async ({ page }) => {
    // The frontend disable is UX only — this reproduces the real guard
    // (the backend 403) reaching the button via a route-mocked DELETE,
    // independent of whether the disabled-attribute race ever actually
    // happens in a real browser. Branch mocked 'main' so the button
    // itself renders enabled and clickable.
    await loginAsAdmin(page);
    await mockBranch(page, 'main');
    await mockOrdersEndpoints(page);
    await page.clock.setFixedTime(new Date(_NOW_ISO));
    await page.route('**/api/orders/B7001**', async (route) => {
      if (route.request().method() !== 'DELETE') { await route.continue(); return; }
      await route.fulfill({
        status: 403, contentType: 'application/json',
        body: JSON.stringify({
          detail: "Broker order cancellation is disabled on dev — dev shares prod's live broker session",
        }),
      });
    });

    await page.goto('/orders');
    await page.waitForLoadState('domcontentloaded');
    await page.waitForSelector('.ob-status-bar', { timeout: 15_000 });
    await page.waitForTimeout(600);

    const card = page.locator('.oc-book-grid .order-card', { hasText: 'RBQ-DEVLOCK1' });
    await expect(card).toHaveCount(1);
    const cancelBtn = card.locator('.lp-oc-cancel');
    await expect(cancelBtn).toBeEnabled();
    await cancelBtn.click();

    const toastMsg = page.locator('.rbq-toast-msg', { hasText: /disabled on dev/i });
    await expect(toastMsg).toBeVisible({ timeout: 5_000 });
  });

  test('fail-open boundary: an unresolved branch (paper-status fetch fails) leaves Modify/Cancel enabled', async ({ page }) => {
    await loginAsAdmin(page);
    await mockBranchUnresolved(page);
    await mockOrdersEndpoints(page);
    await page.clock.setFixedTime(new Date(_NOW_ISO));

    await page.goto('/orders');
    await page.waitForLoadState('domcontentloaded');
    await page.waitForSelector('.ob-status-bar', { timeout: 15_000 });
    await page.waitForTimeout(600);

    const card = page.locator('.oc-book-grid .order-card', { hasText: 'RBQ-DEVLOCK1' });
    await expect(card).toHaveCount(1);
    await expect(card.locator('.lp-oc-modify')).toBeEnabled();
    await expect(card.locator('.lp-oc-cancel')).toBeEnabled();
  });
});

test.describe('ChaseCard Kill — mode-scoped dev lockdown', () => {
  test('a mode=live chase row\'s Kill button is disabled with the dev tooltip on a mocked dev branch', async ({ page }) => {
    const nowSec = Math.floor(Date.now() / 1000);
    const liveChase = {
      id: 9201, account: 'T1', transaction_type: 'BUY', quantity: 50,
      symbol: 'RBQ-DEVLOCKLIVE', current_limit: 102, initial_price: 100,
      attempts: 1, status: 'OPEN', next_attempt_at: nowSec + 12,
      mode: 'live', child_order_ids: [],
    };

    await loginAsAdmin(page);
    await mockBranch(page, 'dev');
    await mockOrdersEndpoints(page, { chaseRows: [liveChase] });

    await page.goto('/orders');
    await page.waitForLoadState('domcontentloaded');
    await page.waitForSelector('.cc-grid', { timeout: 15_000 });
    await page.waitForTimeout(600);

    const row = page.locator('.cc-grid .cc-row:not(.cc-row-h)', { hasText: 'RBQ-DEVLOCKLIVE' });
    await expect(row).toBeVisible({ timeout: 10_000 });

    const killBtn = row.locator('.cc-kill');
    await expect(killBtn).toBeDisabled();
    await expect(killBtn).toHaveAttribute('title', 'Live orders are managed from prod');
  });

  test('a mode=paper chase row\'s Kill button stays enabled on a mocked dev branch (never a blanket dev-wide kill block)', async ({ page }) => {
    const nowSec = Math.floor(Date.now() / 1000);
    const paperChase = {
      id: 9202, account: 'T1', transaction_type: 'SELL', quantity: 25,
      symbol: 'RBQ-DEVLOCKPAPER', current_limit: 98, initial_price: 100,
      attempts: 1, status: 'OPEN', next_attempt_at: nowSec + 12,
      mode: 'paper', child_order_ids: [],
    };

    await loginAsAdmin(page);
    await mockBranch(page, 'dev');
    await mockOrdersEndpoints(page, { chaseRows: [paperChase] });

    await page.goto('/orders');
    await page.waitForLoadState('domcontentloaded');
    await page.waitForSelector('.cc-grid', { timeout: 15_000 });
    await page.waitForTimeout(600);

    const row = page.locator('.cc-grid .cc-row:not(.cc-row-h)', { hasText: 'RBQ-DEVLOCKPAPER' });
    await expect(row).toBeVisible({ timeout: 10_000 });

    const killBtn = row.locator('.cc-kill');
    await expect(killBtn).toBeEnabled();
    await expect(killBtn).not.toHaveAttribute('title', 'Live orders are managed from prod');
  });

  test('a mode=live chase row\'s Kill button stays enabled on a mocked prod branch', async ({ page }) => {
    const nowSec = Math.floor(Date.now() / 1000);
    const liveChase = {
      id: 9203, account: 'T1', transaction_type: 'BUY', quantity: 50,
      symbol: 'RBQ-PRODLIVE', current_limit: 102, initial_price: 100,
      attempts: 1, status: 'OPEN', next_attempt_at: nowSec + 12,
      mode: 'live', child_order_ids: [],
    };

    await loginAsAdmin(page);
    await mockBranch(page, 'main');
    await mockOrdersEndpoints(page, { chaseRows: [liveChase] });

    await page.goto('/orders');
    await page.waitForLoadState('domcontentloaded');
    await page.waitForSelector('.cc-grid', { timeout: 15_000 });
    await page.waitForTimeout(600);

    const row = page.locator('.cc-grid .cc-row:not(.cc-row-h)', { hasText: 'RBQ-PRODLIVE' });
    await expect(row).toBeVisible({ timeout: 10_000 });

    await expect(row.locator('.cc-kill')).toBeEnabled();
  });

  // The navbar header mounts a SEPARATE, always-mounted ChaseCard
  // instance (the long-press/right-click drawer on the Order button —
  // see `order_header_chase_gesture.spec.js`), distinct from the
  // `/orders` page's own instance covered above. Both read the SAME
  // `algoStatus` context from the (algo) layout, but that's an
  // assumption worth confirming directly rather than assuming it
  // carries over from the /orders-page coverage above.
  test('the navbar header-drawer ChaseCard instance locks a mode=live row on a mocked dev branch too', async ({ page }) => {
    const nowSec = Math.floor(Date.now() / 1000);
    const liveChase = {
      id: 9204, account: 'T1', transaction_type: 'BUY', quantity: 50,
      symbol: 'RBQ-DRAWERLIVE', current_limit: 102, initial_price: 100,
      attempts: 1, status: 'OPEN', next_attempt_at: nowSec + 12,
      mode: 'live', child_order_ids: [],
    };

    await loginAsAdmin(page);
    await mockBranch(page, 'dev');
    await page.route('**/api/orders/**', async (route) => {
      const req = route.request();
      const url = req.url();
      if (req.method() === 'GET') {
        if (url.includes('/orders/chases/active')) {
          await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([liveChase]) });
          return;
        }
        if (url.includes('/orders/events/recent') || url.includes('/orders/algo/recent')) {
          await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([]) });
          return;
        }
        if (url.includes('/orders/gtts')) {
          await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ gtts: [], count: 0 }) });
          return;
        }
        if (/\/api\/orders\/?(\?.*)?$/.test(url)) {
          await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ rows: [], refreshed_at: new Date().toISOString() }) });
          return;
        }
      }
      await route.continue();
    });

    await page.goto('/pulse');
    await page.waitForLoadState('domcontentloaded');

    const orderBtn = page.locator('.pha-order:visible').first();
    await expect(orderBtn).toBeVisible({ timeout: 15_000 });
    await orderBtn.click({ button: 'right' });

    const row = page.locator('.chd-drawer .cc-row', { hasText: 'RBQ-DRAWERLIVE' });
    await expect(row).toBeVisible({ timeout: 10_000 });

    const killBtn = row.locator('.cc-kill');
    await expect(killBtn).toBeDisabled();
    await expect(killBtn).toHaveAttribute('title', 'Live orders are managed from prod');
  });

  test('fail-open boundary: an unresolved branch (paper-status fetch fails) leaves a mode=live Kill button enabled', async ({ page }) => {
    const nowSec = Math.floor(Date.now() / 1000);
    const liveChase = {
      id: 9205, account: 'T1', transaction_type: 'BUY', quantity: 50,
      symbol: 'RBQ-UNRESOLVEDBRANCH', current_limit: 102, initial_price: 100,
      attempts: 1, status: 'OPEN', next_attempt_at: nowSec + 12,
      mode: 'live', child_order_ids: [],
    };

    await loginAsAdmin(page);
    await mockBranchUnresolved(page);
    await mockOrdersEndpoints(page, { chaseRows: [liveChase] });

    await page.goto('/orders');
    await page.waitForLoadState('domcontentloaded');
    await page.waitForSelector('.cc-grid', { timeout: 15_000 });
    await page.waitForTimeout(600);

    const row = page.locator('.cc-grid .cc-row:not(.cc-row-h)', { hasText: 'RBQ-UNRESOLVEDBRANCH' });
    await expect(row).toBeVisible({ timeout: 10_000 });

    const killBtn = row.locator('.cc-kill');
    await expect(killBtn).toBeEnabled();
    await expect(killBtn).not.toHaveAttribute('title', 'Live orders are managed from prod');
  });
});
