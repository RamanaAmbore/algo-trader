/**
 * automation_status_select_mobile_width_2026_11_30.spec.js
 *
 * 2026-11-30 (operator: "mobile active, inactive filter width wise small").
 * `.aw-status-select` min-width went 3.6rem -> 4.6rem because the 3.6rem
 * floor truncated "Inactive" on a 360px phone. This spec pins the widened
 * floor and proves the page never gains a horizontal scrollbar.
 *
 * 2026-12-01 audit fix: 4.6rem was STILL short — the selected "Inactive"
 * label clipped by ~5px (text 46px in a 41px label box, confirmed via
 * `label.scrollWidth` vs `label.clientWidth`, both at 360px mobile AND on
 * desktop). Root cause: the `min-width` floors the outer `.aw-status-select`
 * span, but the clip happens one level in, inside `.rbq-select-trigger`
 * (Select.svelte) — the trigger's own padding + the label/caret flex gap +
 * the caret glyph itself eat ~32.6px of the floor's 73.6px, leaving only
 * 41px for a 46px label. Widened 4.6rem -> 5rem (confirmed via real
 * `scrollWidth <= clientWidth` measurement, not a visual guess, across
 * mobile-portrait/mobile-landscape/chromium-desktop for All/Active/
 * Inactive). The clip-regression assertion below replaces the former
 * "OPEN DEFECT" note.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { agentKindTrigger, agentStatusTrigger, pickAgentStatus } from './fixtures/agentKind.js';

const TIMEOUT = 20_000;

function row(overrides) {
  return {
    id: overrides.id, slug: overrides.slug, name: overrides.name, long_name: null,
    description: '', conditions: { metric: 'pnl', scope: 'positions.total', op: '<=', value: -1 },
    events: [], actions: [], scope: 'total', schedule: 'market_hours', cooldown_minutes: 30,
    fire_at_time: null, status: overrides.status, last_triggered_at: null, trigger_count: 0,
    last_error: null, is_system: false, lifespan_type: 'persistent', lifespan_max_fires: null,
    lifespan_expires_at: null, debounce_minutes: 0, tags: [], blackout_windows: [],
    trade_mode: 'paper', kind: 'cycle', tier: 'medium', topic: 'general',
    group: null, cli_source: null,
  };
}

const AGENT_ROWS = [
  row({ id: 1, slug: 'running-agent-width-e2e', name: 'Running Agent Width E2E', status: 'active' }),
  row({ id: 3, slug: 'paused-agent-width-e2e', name: 'Paused Agent Width E2E', status: 'inactive' }),
];

test.beforeEach(async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 800 });
  await loginAsAdmin(page);
  await page.route('**/api/agents/', async (route) => {
    if (route.request().method() !== 'GET') { await route.continue(); return; }
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(AGENT_ROWS) });
  });
});

test.describe('Automation — Agent status select on a 360px phone (2026-11-30)', () => {
  test('status select min-width floor is 5rem (widened from 4.6rem on 2026-12-01 — 4.6rem still clipped)', async ({ page }) => {
    await page.goto('/automation', { waitUntil: 'domcontentloaded' });
    await expect(agentKindTrigger(page)).toBeVisible({ timeout: TIMEOUT });
    await expect(agentStatusTrigger(page)).toBeVisible({ timeout: TIMEOUT });

    const minRem = await page.locator('.aw-status-select').evaluate((el) => {
      const px = parseFloat(getComputedStyle(el).minWidth);
      const rootPx = parseFloat(getComputedStyle(document.documentElement).fontSize);
      return px / rootPx;
    });
    expect(minRem).toBeCloseTo(5, 2);

    // Selecting "Inactive" must still work at this width (the label swap
    // itself is covered by automation_status_filter.spec.js).
    await pickAgentStatus(page, 'inactive');
  });

  test('the status select never causes a horizontal page scroll at 360px', async ({ page }) => {
    await page.goto('/automation', { waitUntil: 'domcontentloaded' });
    await expect(agentStatusTrigger(page)).toBeVisible({ timeout: TIMEOUT });
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(0);
  });

  // 2026-12-01 audit fix — real-measurement regression guard. The former
  // "OPEN DEFECT" comment above this describe block measured the clip via
  // `label.scrollWidth` (46px) vs `label.clientWidth` (41px); this asserts
  // the same two integers never diverge again, for every status option,
  // not just "Inactive" (the longest label, but checking all three catches
  // a future label-text change too).
  test('selected label text is never clipped — scrollWidth never exceeds clientWidth, for every status option', async ({ page }) => {
    await page.goto('/automation', { waitUntil: 'domcontentloaded' });
    await expect(agentStatusTrigger(page)).toBeVisible({ timeout: TIMEOUT });

    for (const status of ['all', 'active', 'inactive']) {
      await pickAgentStatus(page, status);
      const { scrollWidth, clientWidth, text } = await page
        .locator('.aw-status-select .rbq-select-label')
        .evaluate((el) => ({
          scrollWidth: el.scrollWidth,
          clientWidth: el.clientWidth,
          text: el.textContent,
        }));
      expect(scrollWidth, `"${text}" label clipped (scrollWidth=${scrollWidth} > clientWidth=${clientWidth})`)
        .toBeLessThanOrEqual(clientWidth);
    }
  });
});
