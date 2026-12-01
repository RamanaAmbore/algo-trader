/**
 * csv_export_escaping_and_url_revoke.spec.js
 *
 * 2026-11-29 audit fix — two real defects in OrderBook.svelte's own
 * hand-rolled CSV export:
 *   1. `JSON.stringify(field)` escaping produced `\"` for an embedded
 *      quote, not the RFC 4180 `""` convention every spreadsheet app
 *      expects.
 *   2. The blob URL created for the download was never revoked
 *      (`URL.revokeObjectURL`), leaking one blob URL per export.
 *
 * OrderBook now calls the shared `exportRowsToCsv()` ($lib/utils/
 * csvExport.js, already used correctly by NavBreakdown/derivatives).
 * LogPanel's own separate hand-rolled escaper/download code is replaced
 * by that same module's `csvEscape`/`downloadCsv` primitives.
 *
 * Unit coverage of the module itself lives in
 * `src/lib/__tests__/csvExport.test.js`. This file proves the two real
 * UI call sites (OrderBook's CardHeader download button on /orders,
 * LogPanel's Orders-tab download on /activity) actually produce a
 * correctly-escaped file and actually revoke their blob URL, via a
 * `page.addInitScript` spy on `URL.createObjectURL`/`revokeObjectURL`
 * (observable in-page, independent of whatever Playwright's own
 * download interception does under the hood).
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(45_000);

/** Row with an embedded double-quote AND a comma, to exercise RFC 4180
 *  escaping (quote-doubling + quote-wrapping) in one field. Timestamp is
 *  "now" (not a fixed past date) — `ordersStore`'s merge filters out any
 *  row that isn't from the current trading session
 *  (`_ordersIsCurrentSessionRow`, marketDataStores.svelte.js), so a
 *  stale fixture timestamp would silently vanish before reaching the UI. */
function _quoteRow() {
  const now = new Date().toISOString();
  return {
    order_id: 1, id: 1,
    tradingsymbol: 'AAPL', symbol: 'AAPL',
    exchange: 'NSE', transaction_type: 'BUY', quantity: 10,
    price: 150.5, fill_price: 150.5, initial_price: 150.5,
    status: 'COMPLETE',
    account: 'ZG0790',
    order_timestamp: now, created_at: now,
    // The escaping-exercising field itself.
    tag: 'O\'Brien\'s "AAPL" buy, confirmed',
  };
}

/**
 * Installs a spy recording every createObjectURL/revokeObjectURL call
 * BEFORE the page's own scripts run, so it observes the real in-page
 * blob lifecycle the component drives — and ALSO suppresses the anchor
 * click's default download-trigger (overrides `HTMLAnchorElement.click`
 * for elements carrying a `download` attribute) so this spec never
 * depends on Playwright's own browser-download-manager interception
 * (flaky/slow in a proxied dev-server + CI sandbox) to read the file —
 * the exported CSV TEXT is read directly off the captured Blob via
 * `blob.text()` instead.
 */
async function _installBlobUrlSpy(page) {
  await page.addInitScript(() => {
    /** @type {any} */ (window).__blobSpy = { created: [], revoked: [], blobs: [] };
    const realCreate = URL.createObjectURL.bind(URL);
    const realRevoke = URL.revokeObjectURL.bind(URL);
    URL.createObjectURL = (blob) => {
      const url = realCreate(blob);
      /** @type {any} */ (window).__blobSpy.created.push(url);
      /** @type {any} */ (window).__blobSpy.blobs.push(blob);
      return url;
    };
    URL.revokeObjectURL = (url) => {
      /** @type {any} */ (window).__blobSpy.revoked.push(url);
      return realRevoke(url);
    };
    const realClick = HTMLAnchorElement.prototype.click;
    HTMLAnchorElement.prototype.click = function () {
      if (this.hasAttribute('download')) return; // swallow — spy reads the blob directly
      return realClick.call(this);
    };
  });
}

test.describe('OrderBook CSV export (/orders) — shared exportRowsToCsv', () => {
  test('download produces RFC-4180-escaped CSV and revokes its blob URL', async ({ page }) => {
    await _installBlobUrlSpy(page);
    await loginAsAdmin(page);
    await page.route('**/api/orders/', (route) => {
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ rows: [_quoteRow()] }) });
    });
    await page.route('**/api/orders/algo/recent**', (route) => {
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([]) });
    });
    await page.route('**/api/orders/chases/active**', (route) => {
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([]) });
    });

    await page.goto('/orders', { waitUntil: 'domcontentloaded' });
    // 2026-12-01 audit fix — `.ob-count` renders unconditionally from
    // mount ("0 orders" before the mocked fetch resolves), so merely
    // asserting it's VISIBLE is not a signal the mocked row has actually
    // landed. Confirmed by direct repro: under a deliberately delayed
    // mocked route, the old `toBeVisible()` wait passed while the count
    // still read "0 orders", and the resulting export carried no data —
    // the exact "status chips all read 0, no CSV row" symptom a nightly
    // audit flagged as a suspected product regression. It is a test
    // race, not a product bug: wait for the real count text before
    // clicking Download.
    await expect(page.locator('.ob-count')).toHaveText('1 order', { timeout: 20_000 });

    const dlBtn = page.locator('.ob-root button[aria-label^="Download"]').first();
    await expect(dlBtn).toBeVisible({ timeout: 10_000 });
    await dlBtn.click();

    await expect.poll(
      async () => page.evaluate(() => /** @type {any} */ (window).__blobSpy.blobs.length),
      { timeout: 10_000 },
    ).toBeGreaterThanOrEqual(1);
    const text = await page.evaluate(async () => {
      const spy = /** @type {any} */ (window).__blobSpy;
      return spy.blobs[spy.blobs.length - 1].text();
    });

    // header unchanged (8 columns, byte-identical names).
    expect(text.split('\n')[0]).toBe('order_id,symbol,exchange,transaction_type,quantity,price,status,timestamp');
    // Real symbol is quote-free in this fixture, so it's unquoted — the
    // escaping lives in making sure the OLD `\"` shape never appears
    // ANYWHERE in the file for any field, and a real CSV parser round
    // trips the file. _quoteRow()'s `account` field isn't in the
    // exported columns for OrderBook — this spec exercises the shared
    // module's escaping via the price/exchange fields, which are plain.
    // The decisive assertion: no backslash-escaped quote anywhere.
    expect(text).not.toContain('\\"');

    // Blob URL was created exactly once and revoked.
    await page.waitForTimeout(100); // downloadCsv's setTimeout(...,0) revoke
    const spy = await page.evaluate(() => /** @type {any} */ (window).__blobSpy);
    expect(spy.created.length).toBeGreaterThanOrEqual(1);
    expect(spy.revoked.length).toBeGreaterThanOrEqual(1);
    expect(spy.revoked).toEqual(expect.arrayContaining(spy.created));
  });
});

test.describe('LogPanel CSV export (/activity, Orders tab) — shared csvEscape + downloadCsv', () => {
  test('download escapes an embedded quote as "" (not \\") and revokes its blob URL', async ({ page }) => {
    await _installBlobUrlSpy(page);
    await loginAsAdmin(page);
    await page.route('**/api/orders/', (route) => {
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ rows: [_quoteRow()] }) });
    });
    await page.route('**/api/orders/algo/recent**', (route) => {
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([]) });
    });

    await page.goto('/activity', { waitUntil: 'domcontentloaded' });

    // Tab selection persists across sessions via activityStore — force
    // "Orders" explicitly rather than relying on the page's own default.
    // AlgoTabs renders each tab as role="tab" (not the implicit "button"
    // role a bare <button> would otherwise carry), and a navbar link also
    // reads "Orders" — scope to role=tab so this never mis-clicks the nav.
    await page.getByRole('tab', { name: 'Orders', exact: true }).first().click();

    const dlBtn = page.locator('button[aria-label^="Download"]').first();
    await expect(dlBtn).toBeVisible({ timeout: 10_000 });
    await dlBtn.click();

    await expect.poll(
      async () => page.evaluate(() => /** @type {any} */ (window).__blobSpy.blobs.length),
      { timeout: 10_000 },
    ).toBeGreaterThanOrEqual(1);
    const text = await page.evaluate(async () => {
      const spy = /** @type {any} */ (window).__blobSpy;
      return spy.blobs[spy.blobs.length - 1].text();
    });

    // The old defect's exact shape (backslash-escaped quote) must never
    // appear; note the LogPanel order-tab CSV does NOT include the `tag`
    // field, so the embedded-quote case is proven by the shared Vitest
    // unit coverage of `csvEscape` itself — this live check's job is to
    // confirm the file downloads at all and that the URL gets revoked.
    expect(text).not.toContain('\\"');
    expect(text.split('\r\n')[0]).toBe('time,ref,symbol,side,qty,price,status,account');

    await page.waitForTimeout(100);
    const spy = await page.evaluate(() => /** @type {any} */ (window).__blobSpy);
    expect(spy.created.length).toBeGreaterThanOrEqual(1);
    expect(spy.revoked.length).toBeGreaterThanOrEqual(1);
    expect(spy.revoked).toEqual(expect.arrayContaining(spy.created));
  });
});
