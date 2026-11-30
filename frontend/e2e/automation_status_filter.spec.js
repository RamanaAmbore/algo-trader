/**
 * automation_status_filter.spec.js
 *
 * 2026-11-30 (operator): "in automation page, along with dropdown for
 * action and alert agents, and one more dropdown for active and
 * inactive. make active as default to show only active agents. it
 * should have active, inactive, all as options. the options should
 * apply to action agents or alert agents based on what is selected."
 *
 * Covers the new "Agent status" dropdown (active/inactive/all) sitting
 * alongside the existing "Agent kind" dropdown (Action agent/Alert
 * agent) on the Automation page's Agents tab:
 *   1. Default on load is "Active" — an inactive row is hidden with no
 *      click needed.
 *   2. Switching to "Inactive" shows only the inactive row, hides the
 *      active one.
 *   3. Switching to "All" shows both, regardless of status.
 *   4. The status filter applies independently of which kind-card
 *      (Action agent / Alert agent) is currently selected — switching
 *      kind re-applies the SAME status filter to the new kind's own
 *      rows, never resetting it back to the default.
 *
 * Reuses the exact mock/fixture conventions already established in
 * automation_kind_card_drilldown.spec.js (same AGENT_ROWS shape,
 * page.route('**\/api/agents/') mock, domcontentloaded not networkidle
 * due to this page's own WS-reconnect loop).
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import {
  agentKindTrigger, pickAgentKind,
  agentStatusTrigger, pickAgentStatus, AGENT_STATUS_OPTION,
} from './fixtures/agentKind.js';

test.use({ projects: ['chromium-desktop'] });

const TIMEOUT = 20_000;

function row(overrides) {
  return {
    id: overrides.id, slug: overrides.slug, name: overrides.name, long_name: null,
    description: '', conditions: { metric: 'pnl', scope: 'positions.total', op: '<=', value: -1 },
    events: overrides.kind === 'event' ? [{ channel: 'telegram', enabled: true }] : [],
    actions: [], scope: 'total', schedule: 'market_hours', cooldown_minutes: 30,
    fire_at_time: null, status: overrides.status, last_triggered_at: null, trigger_count: 0,
    last_error: null, is_system: false, lifespan_type: 'persistent', lifespan_max_fires: null,
    lifespan_expires_at: null, debounce_minutes: 0, tags: [], blackout_windows: [],
    trade_mode: 'paper', kind: overrides.kind, tier: 'medium', topic: 'general',
    group: null, cli_source: null,
  };
}

const ACTIVE_AGENT   = row({ id: 1, slug: 'running-agent-e2e', name: 'Running Agent E2E', kind: 'cycle', status: 'active' });
const COOLDOWN_AGENT = row({ id: 2, slug: 'cooling-agent-e2e', name: 'Cooling Agent E2E', kind: 'cycle', status: 'cooldown' });
const INACTIVE_AGENT = row({ id: 3, slug: 'paused-agent-e2e',  name: 'Paused Agent E2E',  kind: 'cycle', status: 'inactive' });
const ACTIVE_ALERT   = row({ id: 4, slug: 'running-alert-e2e', name: 'Running Alert E2E', kind: 'event', status: 'active' });
const INACTIVE_ALERT = row({ id: 5, slug: 'paused-alert-e2e',  name: 'Paused Alert E2E',  kind: 'event', status: 'inactive' });

const AGENT_ROWS = [ACTIVE_AGENT, COOLDOWN_AGENT, INACTIVE_AGENT, ACTIVE_ALERT, INACTIVE_ALERT];

async function mockLists(/** @type {import('@playwright/test').Page} */ page) {
  await page.route('**/api/agents/', async (route) => {
    if (route.request().method() !== 'GET') { await route.continue(); return; }
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(AGENT_ROWS) });
  });
}

test.beforeEach(async ({ page }) => {
  await loginAsAdmin(page);
  await mockLists(page);
});

test.describe('Agents tab — Agent status dropdown (active/inactive/all)', () => {
  test('defaults to Active on load — the inactive row is hidden with no click, the cooldown row counts as active', async ({ page }) => {
    await page.goto('/automation', { waitUntil: 'domcontentloaded' });
    await expect(agentKindTrigger(page)).toBeVisible({ timeout: TIMEOUT });

    await expect(agentStatusTrigger(page)).toBeVisible({ timeout: TIMEOUT });
    // "Active" is a case-insensitive substring of "Inactive", so a plain
    // `toContainText('Active')` would pass even if the trigger actually
    // read "Inactive" — scope to the label span and anchor the match.
    await expect(agentStatusTrigger(page).locator('.rbq-select-label'))
      .toHaveText(AGENT_STATUS_OPTION.active);

    // Default kind-card is 'agents' (Action agent) — of its three rows,
    // only the inactive one is hidden by the default status filter.
    await expect(page.locator('[role="listitem"]').filter({ hasText: 'Running Agent E2E' })).toBeVisible({ timeout: TIMEOUT });
    await expect(page.locator('[role="listitem"]').filter({ hasText: 'Cooling Agent E2E' })).toBeVisible();
    await expect(page.locator('[role="listitem"]').filter({ hasText: 'Paused Agent E2E' })).toHaveCount(0);
  });

  test('switching to Inactive shows only the inactive row', async ({ page }) => {
    await page.goto('/automation', { waitUntil: 'domcontentloaded' });
    await expect(agentKindTrigger(page)).toBeVisible({ timeout: TIMEOUT });

    await pickAgentStatus(page, 'inactive');

    await expect(page.locator('[role="listitem"]').filter({ hasText: 'Paused Agent E2E' })).toBeVisible({ timeout: TIMEOUT });
    await expect(page.locator('[role="listitem"]').filter({ hasText: 'Running Agent E2E' })).toHaveCount(0);
    await expect(page.locator('[role="listitem"]').filter({ hasText: 'Cooling Agent E2E' })).toHaveCount(0);
  });

  test('switching to All shows every row regardless of status', async ({ page }) => {
    await page.goto('/automation', { waitUntil: 'domcontentloaded' });
    await expect(agentKindTrigger(page)).toBeVisible({ timeout: TIMEOUT });

    await pickAgentStatus(page, 'all');

    await expect(page.locator('[role="listitem"]').filter({ hasText: 'Running Agent E2E' })).toBeVisible({ timeout: TIMEOUT });
    await expect(page.locator('[role="listitem"]').filter({ hasText: 'Cooling Agent E2E' })).toBeVisible();
    await expect(page.locator('[role="listitem"]').filter({ hasText: 'Paused Agent E2E' })).toBeVisible();
  });

  test('the status filter applies to whichever kind-card is selected, and survives switching kind', async ({ page }) => {
    await page.goto('/automation', { waitUntil: 'domcontentloaded' });
    await expect(agentKindTrigger(page)).toBeVisible({ timeout: TIMEOUT });

    // Still on the default Active filter — switch kind to Alert agent.
    await pickAgentKind(page, 'alerts');
    await expect(page.locator('[role="listitem"]').filter({ hasText: 'Running Alert E2E' })).toBeVisible({ timeout: TIMEOUT });
    await expect(page.locator('[role="listitem"]').filter({ hasText: 'Paused Alert E2E' })).toHaveCount(0);

    // Now switch the STATUS filter while still on the Alert kind — the
    // kind selection must not reset, and the status filter must apply
    // to the Alert rows, not silently fall back to the Agent kind's own
    // rows from before.
    await pickAgentStatus(page, 'inactive');
    await expect(agentKindTrigger(page)).toContainText('Alert agent');
    await expect(page.locator('[role="listitem"]').filter({ hasText: 'Paused Alert E2E' })).toBeVisible({ timeout: TIMEOUT });
    await expect(page.locator('[role="listitem"]').filter({ hasText: 'Running Alert E2E' })).toHaveCount(0);

    // Switch back to Action agent — the Inactive status filter must
    // still be in effect (not reset to the Active default), now showing
    // the Agent kind's own inactive row.
    await pickAgentKind(page, 'agents');
    await expect(agentStatusTrigger(page).locator('.rbq-select-label'))
      .toHaveText(AGENT_STATUS_OPTION.inactive);
    await expect(page.locator('[role="listitem"]').filter({ hasText: 'Paused Agent E2E' })).toBeVisible({ timeout: TIMEOUT });
    await expect(page.locator('[role="listitem"]').filter({ hasText: 'Running Agent E2E' })).toHaveCount(0);
    await expect(page.locator('[role="listitem"]').filter({ hasText: 'Cooling Agent E2E' })).toHaveCount(0);
  });
});
