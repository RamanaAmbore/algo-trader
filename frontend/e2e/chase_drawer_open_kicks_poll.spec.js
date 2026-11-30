/**
 * chase_drawer_open_kicks_poll.spec.js
 *
 * 2026-11-30 — operator report: opening the header chase popup/drawer
 * sometimes shows "No active chases" even though a chase is actually
 * pending. Root cause: the header's persistent `<ChaseCard>` instance
 * (mounted unconditionally in (algo)/+layout.svelte so its polling
 * never stops, see that file's own comment above the drawer markup)
 * idles its own poll down to a 15-30s cadence once it sees zero chases
 * (`_idle`, ChaseCard.svelte — a deliberate operator decision against
 * continuous background refresh on a resting page, left untouched
 * here). Opening the drawer via long-press/right-click on the Order
 * button (`chaseDrawerOpen.set(true)`, PageHeaderActions.svelte) did
 * NOT itself refresh the data — so a short-lived chase that started
 * during that idle window (e.g. an MCX option chase that fills in
 * seconds) could sit behind a stale pre-chase empty read for up to
 * ~30s after the drawer opened.
 *
 * Fix: the same `chasePollKick`/`kickChasePoll()` SSOT
 * ($lib/stores.js, documented in chase_poll_kick_wiring.spec.js) that
 * order-submit paths already bump is now also bumped from the
 * `$effect` in (algo)/+layout.svelte that opens the drawer
 * (`if ($chaseDrawerOpen) { ... kickChasePoll(); }`). Every mounted
 * ChaseCard instance (including the header's persistent one) already
 * subscribes to that store and force-polls on a bump — this fix is
 * additive only, no change to ChaseCard.svelte or to the idle/active
 * cadence itself.
 *
 * Test 1 drives this end-to-end: the mocked `/orders/chases/active`
 * fixture starts empty, the header ChaseCard settles into its idle
 * (30s) cadence, a chase then "appears" in the fixture while the
 * drawer is still closed, and opening the drawer must surface it well
 * inside that idle window (3s timeout, an order of magnitude under the
 * 15-30s cadence) — proving the open kicked an immediate poll rather
 * than waiting the idle timer out.
 *
 * Test 2 is a source-grep regression guard (same precedent as
 * chase_poll_kick_wiring.spec.js) pinning the exact call site, since a
 * future unrelated edit to that effect block could silently drop the
 * kick without any visible symptom in a fast/lucky test run.
 *
 * Run:
 *   cd frontend && npx playwright test \
 *     e2e/chase_drawer_open_kicks_poll.spec.js --project=chromium-desktop
 */
import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import path from 'path';
import { loginAsAdmin } from './fixtures/auth.js';

const DIR = import.meta.dirname ?? new URL('.', import.meta.url).pathname;
const LAYOUT_PATH = path.resolve(DIR, '../src/routes/(algo)/+layout.svelte');

const _NOW_SEC = Math.floor(Date.now() / 1000);
const _ACTIVE_CHASE = {
  id: 701, account: 'T1', transaction_type: 'BUY', quantity: 50,
  symbol: 'RBQ-DRAWERKICK', current_limit: 102, initial_price: 100,
  attempts: 1, status: 'OPEN', next_attempt_at: _NOW_SEC + 12,
  mode: 'live', child_order_ids: [],
};

/** Mocks the orders endpoints the header ChaseCard instance touches.
 *  `state.chases` is read fresh on every request, so a test can flip
 *  it mid-run (simulating a chase appearing between polls) without
 *  re-registering the route. Follows the same shape as
 *  chase_badge_live_status_drawer.spec.js's `mockChaseEndpoints`. */
async function mockChaseEndpoints(page, state) {
  await page.route('**/api/orders/**', async (route) => {
    const req = route.request();
    const url = req.url();
    if (req.method() !== 'GET') { await route.continue(); return; }
    if (url.includes('/orders/chases/active')) {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(state.chases) });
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
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ rows: [], refreshed_at: new Date().toISOString() }) });
      return;
    }
    await route.continue();
  });
}

test.describe('Chase drawer open forces an immediate ChaseCard poll', () => {
  test.setTimeout(60_000);

  test('a chase that appears while the header ChaseCard is idle still shows up promptly on drawer-open, well under the 15-30s idle cadence', async ({ page }) => {
    const state = { chases: [] };
    await loginAsAdmin(page);
    await mockChaseEndpoints(page, state);

    await page.goto('/pulse');
    await page.waitForLoadState('domcontentloaded');

    const orderBtn = page.locator('.pha-order:visible').first();
    await expect(orderBtn).toBeVisible({ timeout: 15_000 });
    // No chase yet — confirms the header instance's own initial load has
    // settled (resolved to empty, flipped into its idle cadence) before
    // this test starts relying on the drawer-open kick rather than a
    // lucky fast poll.
    await expect(orderBtn.locator('.pha-chase-dot')).toHaveCount(0);

    // Let the persistent, always-mounted ChaseCard instance finish its
    // mount-time load and settle into the slow (15-30s) idle poll —
    // simulates the drawer being opened well after page load, not
    // during the brief fast-poll window right at mount.
    await page.waitForTimeout(1500);

    // A chase starts "in the background" (operator places a live LIMIT
    // order elsewhere on the page) while the drawer is still closed and
    // the header instance is sitting in its slow idle cadence.
    state.chases = [_ACTIVE_CHASE];

    await orderBtn.click({ button: 'right' });

    const drawer = page.locator('.chd-drawer.chd-drawer-open');
    await expect(drawer).toBeVisible({ timeout: 5_000 });
    // Must appear well inside the idle cadence (15-30s) — a 3s timeout,
    // an order of magnitude under it, proves the drawer-open forced an
    // immediate poll instead of waiting out the idle timer.
    const row = drawer.locator('.cc-row', { hasText: 'RBQ-DRAWERKICK' });
    await expect(row).toBeVisible({ timeout: 3_000 });
  });

  test('source: the chaseDrawerOpen effect in (algo)/+layout.svelte calls kickChasePoll() on open', () => {
    const src = readFileSync(LAYOUT_PATH, 'utf8');
    expect(src).toMatch(/import\s*\{[^}]*kickChasePoll[^}]*\}\s*from\s*'\$lib\/stores'/);
    const effectBlock = src.match(/\$effect\(\(\)\s*=>\s*\{\s*\n\s*if\s*\(\$chaseDrawerOpen\)\s*\{[\s\S]*?\n\s*\}\s*else if[\s\S]*?\n\s*\}\);/)?.[0] ?? '';
    expect(effectBlock, 'expected the chaseDrawerOpen open-branch effect block').not.toBe('');
    expect(effectBlock).toMatch(/kickChasePoll\(\)/);
  });
});
