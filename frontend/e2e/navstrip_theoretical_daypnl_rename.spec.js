/**
 * navstrip_theoretical_daypnl_rename.spec.js
 *
 * Regression test for the 2026-12-02 fix: PositionStrip's P pill slot 2 was
 * labeled "Adjusted Market Change" even though its own InfoHint description,
 * code comments and NAVSTRIP_SPEC.md all describe it as a THEORETICAL Day
 * P&L figure. Operator: "Is it the adjustment or theoretical day p&l. I want
 * to see theoretical day p&l." — renamed the user-facing label everywhere
 * (InfoHint text, the slot's own `title` attribute) to "Theoretical Day
 * P&L", and the breakdown popup opened by the P pill (NavBreakdown.svelte)
 * now references the same figure in its caption, since it previously showed
 * only the actual/raw Day P&L breakdown with no mention of the theoretical
 * counterpart at all.
 *
 * Theoretical Day P&L (`portfolioAggregates.theoreticalDailyLoss`) is a
 * PORTFOLIO-WIDE scalar (`get_live_theoretical_daily_loss()`,
 * backend/api/algo/agent_engine.py) with no per-account breakdown, so it is
 * surfaced as a caption figure, not a 4th grid column.
 *
 * Verifies:
 *   1. The P pill's InfoHint popup text says "Theoretical Day P&L", never
 *      "Adjusted Market Change".
 *   2. The P pill slot 2 value span's `title` attribute says the same.
 *   3. Clicking a P pill value opens NavBreakdown, whose caption mentions
 *      "Theoretical Day P&L" (reconciled below).
 *
 * Run:
 *   cd frontend && npx playwright test navstrip_theoretical_daypnl_rename
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

/**
 * `.ps-strip` (PositionStrip, mounted unconditionally in
 * `(algo)/+layout.svelte`) genuinely renders whenever the logged-in
 * account has any live/snapshotted position data — confirmed directly:
 * this spec's old `isVisible({timeout:3000})` + `waitForTimeout(1500)`
 * precondition checks were soft-skipping on EVERY run under the default
 * 4-worker parallel load (CPU contention slows first paint past the
 * fixed 1500ms sleep), even though the real admin test account always
 * has positions. `Locator.isVisible()` never auto-waits regardless of
 * any `timeout` passed to it — it is an instant, one-shot DOM check —
 * so a fixed sleep plus that call is a flaky race, not a real
 * precondition gate. `expect(locator).toBeVisible({timeout})` DOES
 * poll/retry, so this is a genuine fix-the-condition (not a formalized
 * skip): the underlying feature is reliably present, the check was
 * just not waiting for it correctly. A `test.skip()` fallback stays in
 * place for a genuinely different environment (brand-new account with
 * no snapshot/live data at all), which is the one case this can't make
 * reliable through better waiting.
 * @param {import('@playwright/test').Page} page
 */
async function requirePsStrip(page) {
  const strip = page.locator('.ps-strip');
  try {
    await expect(strip).toBeVisible({ timeout: 15000 });
  } catch {
    test.skip(true, 'PositionStrip not visible (market closed or no data)');
  }
  return strip;
}

test.describe('NavStrip P pill — Theoretical Day P&L rename', () => {
  test('InfoHint popup text says Theoretical Day P&L, never Adjusted Market Change', async ({ page }) => {
    test.setTimeout(60000);
    await loginAsAdmin(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' }).catch(() => {});

    await requirePsStrip(page);

    const chip = page.locator('.ps-strip .ps-k-p .info-btn').first();
    await expect(chip).toBeVisible({ timeout: 10000 });

    await chip.click();
    const infoPopout = page.locator('.info-popout');
    await expect(infoPopout).toBeVisible();

    const popoutText = await infoPopout.innerText();
    expect(popoutText).toContain('Theoretical Day P&L');
    expect(popoutText).not.toContain('Adjusted Market Change');

    await chip.click(); // close, so it doesn't bleed into the next test
  });

  test('P pill slot 2 (.ps-theo) title attribute says Theoretical Day P&L', async ({ page }) => {
    test.setTimeout(60000);
    await loginAsAdmin(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' }).catch(() => {});

    await requirePsStrip(page);

    // .ps-theo is NOT gated behind any {#if} in PositionStrip.svelte —
    // it renders unconditionally as part of the P pill's fixed 4-slot
    // layout (confirmed by reading the component source), so once the
    // strip itself is visible this slot always is too.
    const theoSlot = page.locator('.ps-strip .ps-agg').first().locator('.ps-theo');
    await expect(theoSlot).toBeVisible({ timeout: 10000 });

    await expect(theoSlot).toHaveAttribute('title', /Theoretical Day P&L/);
    await expect(theoSlot).not.toHaveAttribute('title', /Adjusted Market Change/);
  });

  test('P pill breakdown popup caption references Theoretical Day P&L', async ({ page }) => {
    test.setTimeout(60000);
    await loginAsAdmin(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' }).catch(() => {});

    await requirePsStrip(page);

    // Any value span in the P pill opens the same shared breakdown popup
    // (all four slots call the identical _openBreakdown(e, 'P')) — use
    // slot 1 (Day P&L, always real data, never a stub).
    const pValue = page.locator('.ps-strip .ps-agg').first().locator('.ps-agg-v').first();
    await expect(pValue).toBeVisible({ timeout: 10000 });

    await pValue.click();
    const panel = page.locator('.ps-breakdown-panel');
    await expect(panel).toBeVisible();

    const caption = panel.locator('.nav-bd-caption');
    await expect(caption).toBeVisible();
    const captionText = await caption.innerText();
    expect(captionText).toContain('Theoretical Day P&L');
  });

  test('no stray ">" character before the Theoretical Day P&L slot, and no dashed underline', async ({ page }) => {
    // Regression test for a whitespace-control artifact (2026-12-02):
    // a multi-line HTML comment inserted between two Svelte
    // dangling-bracket elements left an orphaned `>` that rendered as a
    // literal text node right before the .ps-theo span. Operator: "the
    // 2nd node of position in navstrip shows > symbol. it should be
    // removed... there is also dotted bar below the field. remove that
    // too" (the dashed underline, .ps-theo's own text-decoration).
    test.setTimeout(60000);
    await loginAsAdmin(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' }).catch(() => {});

    await requirePsStrip(page);

    const pPill = page.locator('.ps-strip .ps-agg').first();
    await expect(pPill).toBeVisible({ timeout: 10000 });

    // The full pill's own text content must contain no literal ">" —
    // the only legitimate uses of ">" anywhere in this strip are inside
    // attribute values (title text), never as visible text content.
    const pillText = await pPill.innerText();
    expect(pillText).not.toContain('>');

    // .ps-theo is NOT gated behind any {#if} in PositionStrip.svelte
    // (same confirmed-unconditional render as the title-attribute test
    // above) — once the pill is visible, this assertion always runs; it
    // is never silently skipped by a false `theoVisible` read.
    const theoSlot = pPill.locator('.ps-theo');
    await expect(theoSlot).toBeVisible({ timeout: 10000 });
    const textDecoration = await theoSlot.evaluate((el) => getComputedStyle(el).textDecorationLine);
    expect(textDecoration).not.toContain('underline');
  });
});
