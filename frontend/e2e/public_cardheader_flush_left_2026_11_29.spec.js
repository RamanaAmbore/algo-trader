/**
 * public_cardheader_flush_left_2026_11_29.spec.js
 *
 * 2026-11-29 (operator: "the left vertical line before all the labels...
 * should be the leftmost with no gap before it... reduce the height").
 * The public layout's CardHeader theming (`.pub-viewport`, in
 * (public)/+layout.svelte) tightened padding to
 * `0.35rem 1rem 0.35rem 0`: top/bottom reduced, left edge removed so the
 * title's own 3px left decoration (.algo-label-decor) sits flush with the
 * header's true left edge on every public card.
 *
 * Anonymous visit to /performance (public, no auth) — the same surface the
 * operator reported against.
 */
import { test, expect } from '@playwright/test';

test.describe('Public CardHeader — flush-left title decoration (2026-11-29)', () => {
  test('every public card header has zero left padding, 0.35rem top/bottom, 1rem right', async ({ page }) => {
    await page.goto('/performance', { waitUntil: 'domcontentloaded' });
    const headers = page.locator('.pub-viewport .card-header');
    await expect(headers.first()).toBeVisible({ timeout: 20_000 });

    const count = await headers.count();
    expect(count).toBeGreaterThan(0);
    for (let i = 0; i < count; i++) {
      const pad = await headers.nth(i).evaluate((el) => {
        const cs = getComputedStyle(el);
        return { top: cs.paddingTop, right: cs.paddingRight, bottom: cs.paddingBottom, left: cs.paddingLeft };
      });
      expect(pad.left, `header ${i} left padding`).toBe('0px');
      expect(pad.top, `header ${i} top padding`).toBe('5.6px');
      expect(pad.bottom, `header ${i} bottom padding`).toBe('5.6px');
      expect(pad.right, `header ${i} right padding`).toBe('16px');
    }
  });

  test('the title decoration sits flush with the header left edge — no gap before the vertical line', async ({ page }) => {
    await page.goto('/performance', { waitUntil: 'domcontentloaded' });
    const firstHeader = page.locator('.pub-viewport .card-header').first();
    await expect(firstHeader).toBeVisible({ timeout: 20_000 });

    const gap = await firstHeader.evaluate((hdr) => {
      const title = hdr.querySelector('.ch-title');
      if (!title) return null;
      return title.getBoundingClientRect().left - hdr.getBoundingClientRect().left;
    });
    expect(gap).not.toBeNull();
    expect(Math.abs(gap)).toBeLessThan(1);
  });
});
