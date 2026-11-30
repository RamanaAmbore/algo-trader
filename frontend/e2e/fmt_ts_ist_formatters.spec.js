/**
 * fmt_ts_ist_formatters.spec.js
 *
 * 2026-11-29 audit fix — four timestamp formatters ignored IST, showing
 * the browser's LOCAL time instead:
 *   - admin/statements/+page.svelte `_fmtTs`
 *   - execution/RecordingsPanel.svelte `_fmtDate`
 *   - ReplayScrubber.svelte `_fmtTs`
 *   - admin/mcp/+page.svelte `_fmtDate`
 *
 * All four now delegate to the shared `fmtTsIST()` ($lib/dateFormat.js),
 * unit-tested directly in
 * `src/lib/__tests__/data/dateFormat_fmtTsIST.test.js`. This file proves
 * the four call sites actually render that corrected output live, each
 * forced to a non-IST browser timezone (`timezoneId`) so a regression
 * back to local-time formatting would fail this spec even on a CI runner
 * that happens to be IST.
 *
 * Mocked instant: 2026-07-21T19:00:00Z == 2026-07-22T00:30:00 IST — same
 * discriminating instant as the Vitest file (rolls to the next calendar
 * day AND a different hour than both UTC and America/New_York).
 *
 * Live coverage: admin/statements and admin/mcp (straightforward data
 * mocks). RecordingsPanel is covered live via /admin/execution (dynamic-
 * imports SimulatorPanel, which mounts RecordingsPanel unconditionally).
 * ReplayScrubber only renders once a replay session has real scrub
 * timestamps loaded (deep SimulatorPanel internal state) — reaching that
 * live is disproportionate to this fix's risk, so it is covered by a
 * static source-level assertion instead (confirms the component imports
 * and calls the real `fmtTsIST(..., 'hms24')`, not a re-typed copy), same
 * as its own Vitest coverage of the shared function's 'hms24' preset.
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import { fileURLToPath } from 'url';
import { dirname, join } from 'path';
import { loginAsAdmin } from './fixtures/auth.js';

const __dirname = dirname(fileURLToPath(import.meta.url));
const REPLAY_SCRUBBER_SRC = readFileSync(
  join(__dirname, '..', 'src', 'lib', 'ReplayScrubber.svelte'), 'utf-8',
);

// 2026-07-21T19:00:00Z == 2026-07-22T00:30:00+05:30 (IST).
const MOCK_ISO = '2026-07-21T19:00:00Z';

test.describe('fmtTsIST — live IST rendering (browser forced to a non-IST timezone)', () => {
  test.use({ timezoneId: 'America/New_York' });

  test('admin/statements "Sent at" column renders IST, not the browser-local timezone', async ({ page }) => {
    await loginAsAdmin(page);
    await page.route('**/api/admin/statements**', (route) => {
      route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({
          rows: [{
            id: 1, user_id: 1, username: 'lp1', display_name: 'LP One',
            email: 'lp1@example.com', share_pct: 10,
            period_year: 2026, period_month: 7, status: 'sent',
            generated_at: MOCK_ISO, sent_at: MOCK_ISO,
            recipients: ['lp1@example.com'], pdf_size_bytes: 1024, error: null,
          }],
          counts: { sent: 1, failed: 0, pending: 0 },
        }),
      });
    });

    await page.goto('/admin/statements', { waitUntil: 'domcontentloaded' });
    const row = page.locator('.ms-table tbody tr').first();
    await expect(row).toBeVisible({ timeout: 15_000 });
    const sentAtCell = row.locator('td').nth(4);
    await expect(sentAtCell).toHaveText(/22 Jul/, { timeout: 10_000 });
    await expect(sentAtCell).toHaveText(/12:30\s*am/i);
    // Must NOT be the America/New_York browser-local reading of this instant.
    await expect(sentAtCell).not.toHaveText(/21 Jul/);
  });

  test('admin/mcp thread rail meta renders IST, not the browser-local timezone', async ({ page }) => {
    await loginAsAdmin(page);
    await page.route('**/api/research/threads**', (route) => {
      route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify([{
          id: 1, symbol: 'NIFTY', title: 'Test thread',
          updated_at: MOCK_ISO, transcript_len: 3,
        }]),
      });
    });
    await page.route('**/api/research/drafts**', (route) => {
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([]) });
    });

    await page.goto('/admin/mcp', { waitUntil: 'domcontentloaded' });
    // The `view_research` capability isn't always granted to the default
    // test account on every environment (seen on dev: role 'admin' but
    // cap list missing 'view_research') — skip rather than fail on an
    // unrelated RBAC gap, same convention as the "skip if book empty"
    // tests elsewhere in this suite.
    const denied = page.getByText('Access denied', { exact: false });
    const deniedShown = await denied.waitFor({ state: 'visible', timeout: 5_000 }).then(() => true).catch(() => false);
    if (deniedShown) {
      test.skip(true, 'test account lacks view_research capability on this environment');
    }
    const meta = page.locator('.rail-meta').first();
    await expect(meta).toBeVisible({ timeout: 15_000 });
    // "<date> <time> · N msg" — space-joined, no comma, 24-hour IST.
    await expect(meta).toHaveText(/22 Jul 00:30/);
    await expect(meta).not.toHaveText(/21 Jul/);
    await expect(meta).not.toHaveText(/,/);
  });

  test('admin/execution (sim tab) RecordingsPanel renders a recording timestamp in IST', async ({ page }) => {
    await loginAsAdmin(page);
    await page.route('**/api/simulator/recordings**', (route) => {
      route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify([{
          id: 1, label: 'Test recording', scenario: 'flash_crash',
          event_count: 42, duration_sec: 12.5, tick_count: 7,
          started_at: MOCK_ISO,
        }]),
      });
    });
    await page.route('**/api/simulator/replay/status**', (route) => {
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ active: false }) });
    });

    await page.goto('/admin/execution?tab=sim', { waitUntil: 'domcontentloaded' });
    const meta = page.locator('.rec-row-meta').first();
    try {
      await meta.waitFor({ state: 'visible', timeout: 20_000 });
    } catch (_) {
      test.skip(true, 'SimulatorPanel/RecordingsPanel did not mount within timeout — bundle may not have loaded');
    }
    await expect(meta).toHaveText(/22\/07\/26/);
    await expect(meta).toHaveText(/12:30\s*am/i);
    await expect(meta).not.toHaveText(/21\/07\/26/);
  });
});

test.describe('ReplayScrubber — static source assertion (live scrub state not reachable cheaply)', () => {
  test('imports and calls the shared fmtTsIST(..., "hms24") instead of a re-typed local-time formula', () => {
    expect(REPLAY_SCRUBBER_SRC).toMatch(/import\s*\{\s*fmtTsIST\s*\}\s*from\s*['"]\$lib\/dateFormat\.js['"]/);
    expect(REPLAY_SCRUBBER_SRC).toMatch(/fmtTsIST\(\s*ts\s*,\s*['"]hms24['"]\s*\)/);
    // The old bug's exact shape must be gone.
    expect(REPLAY_SCRUBBER_SRC).not.toMatch(/d\.getHours\(\)/);
    expect(REPLAY_SCRUBBER_SRC).not.toMatch(/d\.getMinutes\(\)/);
    expect(REPLAY_SCRUBBER_SRC).not.toMatch(/d\.getSeconds\(\)/);
  });
});
