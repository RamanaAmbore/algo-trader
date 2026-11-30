// Shared helper for the Agents-tab "Agent kind" dropdown (Select.svelte).
// The two kinds (Brackets removed 2026-11, Track 3 T3.4, Bracket/
// Template/GTT removal) are a single custom dropdown, not card buttons.
// Each option label carries a trailing count, e.g. "Action agent (3)",
// so options are matched by label substring, never by exact name. The
// selected option's accessible name carries a leading check mark
// ("✓ Action agent (1)"), so the match must NOT be anchored to the start.
import { expect } from '@playwright/test';

export const AGENT_KIND_TIMEOUT = 20_000;

/** cardId -> option label (without the trailing count). */
export const AGENT_KIND_LABEL = {
  agents: 'Action agent',
  alerts: 'Alert agent',
};

/** cardId -> option accessible-name regex (count suffix tolerated). */
export const AGENT_KIND_OPTION = Object.fromEntries(
  Object.entries(AGENT_KIND_LABEL).map(([id, label]) => [id, new RegExp(`${label} \\(`)]),
);

/** Accessible name of the dropdown trigger (Select's aria-label). */
export function agentKindTrigger(page) {
  return page.getByRole('button', { name: 'Agent kind' });
}

/** Open the "Agent kind" dropdown and pick the option for `cardId`. */
export async function pickAgentKind(page, cardId) {
  const trigger = agentKindTrigger(page);
  await expect(trigger).toBeVisible({ timeout: AGENT_KIND_TIMEOUT });
  await trigger.click();
  await page.getByRole('option', { name: AGENT_KIND_OPTION[cardId] }).click();
  await expect(trigger).toContainText(AGENT_KIND_LABEL[cardId], { timeout: AGENT_KIND_TIMEOUT });
}

// 2026-11-30 — the second, independent "Agent status" dropdown
// (active/inactive/all) sitting alongside the kind dropdown above. No
// trailing count in its option labels, BUT "Active" is itself a
// case-insensitive substring of "Inactive" (same collision class as the
// row-name fixtures above), and a plain `toContainText` on the trigger
// has the identical problem — so every match below is anchored at both
// ends, tolerating the kind dropdown's own optional leading "✓ ".

/** statusId -> option label. */
export const AGENT_STATUS_LABEL = {
  active: 'Active',
  inactive: 'Inactive',
  all: 'All',
};

/** statusId -> option accessible-name regex, anchored so "Active" can
 *  never match the "Inactive" option (or vice versa). */
export const AGENT_STATUS_OPTION = Object.fromEntries(
  Object.entries(AGENT_STATUS_LABEL).map(([id, label]) => [id, new RegExp(`^(✓\\s*)?${label}$`)]),
);

/** Accessible name of the status-dropdown trigger (Select's aria-label). */
export function agentStatusTrigger(page) {
  return page.getByRole('button', { name: 'Agent status' });
}

/** Open the "Agent status" dropdown and pick the option for `statusId`.
 *  The trigger's own `aria-label` is the STATIC "Agent status" string
 *  (Select.svelte passes it straight through, unlike the visible label),
 *  so it can't be used to verify which option is now selected. Scope
 *  down to the trigger's inner `.rbq-select-label` span instead — that
 *  excludes the separate `.rbq-select-caret` sibling span entirely, so
 *  an exact match is safe without worrying about the caret glyph, and
 *  anchoring still guards the Active/Inactive collision on top of that. */
export async function pickAgentStatus(page, statusId) {
  const trigger = agentStatusTrigger(page);
  await expect(trigger).toBeVisible({ timeout: AGENT_KIND_TIMEOUT });
  await trigger.click();
  await page.getByRole('option', { name: AGENT_STATUS_OPTION[statusId] }).click();
  await expect(trigger.locator('.rbq-select-label'))
    .toHaveText(AGENT_STATUS_OPTION[statusId], { timeout: AGENT_KIND_TIMEOUT });
}
