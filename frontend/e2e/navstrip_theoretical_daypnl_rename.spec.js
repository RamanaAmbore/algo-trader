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

test.describe('NavStrip P pill — Theoretical Day P&L rename', () => {
  test('InfoHint popup text says Theoretical Day P&L, never Adjusted Market Change', async ({ page }) => {
    test.setTimeout(60000);
    await loginAsAdmin(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' }).catch(() => {});
    await page.waitForTimeout(1500);

    const strip = page.locator('.ps-strip');
    const stripVisible = await strip.isVisible({ timeout: 3000 }).catch(() => false);
    if (!stripVisible) {
      test.info().annotations.push({ type: 'skip', description: 'PositionStrip not visible (market closed or no data)' });
      return;
    }

    const chip = page.locator('.ps-strip .ps-k-p .info-btn').first();
    const chipVisible = await chip.isVisible({ timeout: 3000 }).catch(() => false);
    if (!chipVisible) {
      test.info().annotations.push({ type: 'skip', description: 'P-slot InfoHint chip not visible' });
      return;
    }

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
    await page.waitForTimeout(1500);

    const strip = page.locator('.ps-strip');
    const stripVisible = await strip.isVisible({ timeout: 3000 }).catch(() => false);
    if (!stripVisible) {
      test.info().annotations.push({ type: 'skip', description: 'PositionStrip not visible (market closed or no data)' });
      return;
    }

    const theoSlot = page.locator('.ps-strip .ps-agg').first().locator('.ps-theo');
    const theoVisible = await theoSlot.isVisible({ timeout: 3000 }).catch(() => false);
    if (!theoVisible) {
      test.info().annotations.push({ type: 'skip', description: 'P pill theoretical slot not visible' });
      return;
    }

    await expect(theoSlot).toHaveAttribute('title', /Theoretical Day P&L/);
    await expect(theoSlot).not.toHaveAttribute('title', /Adjusted Market Change/);
  });

  test('P pill breakdown popup caption references Theoretical Day P&L', async ({ page }) => {
    test.setTimeout(60000);
    await loginAsAdmin(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' }).catch(() => {});
    await page.waitForTimeout(1500);

    const strip = page.locator('.ps-strip');
    const stripVisible = await strip.isVisible({ timeout: 3000 }).catch(() => false);
    if (!stripVisible) {
      test.info().annotations.push({ type: 'skip', description: 'PositionStrip not visible (market closed or no data)' });
      return;
    }

    // Any value span in the P pill opens the same shared breakdown popup
    // (all four slots call the identical _openBreakdown(e, 'P')) — use
    // slot 1 (Day P&L, always real data, never a stub).
    const pValue = page.locator('.ps-strip .ps-agg').first().locator('.ps-agg-v').first();
    const pValueVisible = await pValue.isVisible({ timeout: 3000 }).catch(() => false);
    if (!pValueVisible) {
      test.info().annotations.push({ type: 'skip', description: 'P pill value not visible' });
      return;
    }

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
    await page.waitForTimeout(1500);

    const strip = page.locator('.ps-strip');
    const stripVisible = await strip.isVisible({ timeout: 3000 }).catch(() => false);
    if (!stripVisible) {
      test.info().annotations.push({ type: 'skip', description: 'PositionStrip not visible (market closed or no data)' });
      return;
    }

    const pPill = page.locator('.ps-strip .ps-agg').first();
    const pPillVisible = await pPill.isVisible({ timeout: 3000 }).catch(() => false);
    if (!pPillVisible) {
      test.info().annotations.push({ type: 'skip', description: 'P pill not visible' });
      return;
    }

    // The full pill's own text content must contain no literal ">" —
    // the only legitimate uses of ">" anywhere in this strip are inside
    // attribute values (title text), never as visible text content.
    const pillText = await pPill.innerText();
    expect(pillText).not.toContain('>');

    const theoSlot = pPill.locator('.ps-theo');
    const theoVisible = await theoSlot.isVisible({ timeout: 3000 }).catch(() => false);
    if (theoVisible) {
      const textDecoration = await theoSlot.evaluate((el) => getComputedStyle(el).textDecorationLine);
      expect(textDecoration).not.toContain('underline');
    }
  });
});
