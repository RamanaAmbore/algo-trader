/**
 * Public navbar breakpoint — the desktop bar must never overflow its header.
 *
 * Root cause this guards: the public layout switched from the hamburger to
 * the inline desktop nav at `md` (768px). The inline bar needs ~860px
 * (brand + five links + Rambo Terminal + Sign In/Out), so from 768 to ~860px
 * the Sign In/Sign Out control was pushed past the right edge and was
 * unreachable. The switch now happens at `lg` (1024px), matching the algo
 * navbar's hamburger threshold.
 *
 * Asserts, logged out and logged in:
 *   - below 1024px: the hamburger is shown and the desktop bar is hidden
 *   - at/above 1024px: the desktop bar is shown
 *   - the visible bar never overflows horizontally (scrollWidth <= clientWidth)
 *   - no page-level horizontal scroll
 *
 * Runs at a fixed set of widths (independent of the project viewport) so the
 * boundary cases are exercised on every project.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const WIDTHS = [768, 800, 900, 1023, 1024, 1100];

async function measure(page) {
  return page.evaluate(() => {
    const bar = document.querySelector('.pub-navbar > .pub-nav-inner.hidden');
    const hamburger = document.querySelector('.pub-hamburger');
    const barVisible = !!bar && bar.offsetParent !== null;
    // offsetParent is null when any ancestor is display:none (the mobile bar
    // carries the lg:hidden class), so this sees the real rendered state.
    const hamVisible = !!hamburger && hamburger.offsetParent !== null;
    return {
      barVisible,
      hamVisible,
      barOverflow: bar ? bar.scrollWidth - bar.clientWidth : null,
      docOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    };
  });
}

for (const width of WIDTHS) {
  test.describe(`public navbar @ ${width}px`, () => {
    test(`logged out — correct bar for width, no overflow`, async ({ page }) => {
      await page.setViewportSize({ width, height: 800 });
      await page.context().clearCookies();
      await page.goto('/about', { waitUntil: 'domcontentloaded' });
      await page.locator('.pub-navbar > .pub-nav-inner.hidden').waitFor({ state: 'attached' });
      const m = await measure(page);
      if (width < 1024) {
        expect(m.barVisible, 'desktop bar must be hidden below lg').toBe(false);
        expect(m.hamVisible, 'hamburger must be shown below lg').toBe(true);
      } else {
        expect(m.barVisible, 'desktop bar must be shown at lg and up').toBe(true);
        expect(m.hamVisible, 'hamburger must be hidden at lg and up').toBe(false);
      }
      if (m.barVisible) expect(m.barOverflow, 'desktop nav overflows its header').toBeLessThanOrEqual(1);
      expect(m.docOverflow, 'page scrolls horizontally').toBeLessThanOrEqual(1);
    });

    test(`logged in — correct bar for width, no overflow`, async ({ page }) => {
      await page.setViewportSize({ width, height: 800 });
      await loginAsAdmin(page);
      await page.goto('/about', { waitUntil: 'domcontentloaded' });
      await page.locator('.pub-navbar > .pub-nav-inner.hidden').waitFor({ state: 'attached' });
      const m = await measure(page);
      if (m.barVisible) expect(m.barOverflow, 'desktop nav overflows its header').toBeLessThanOrEqual(1);
      expect(m.docOverflow, 'page scrolls horizontally').toBeLessThanOrEqual(1);
      expect(m.barVisible).toBe(width >= 1024);
    });
  });
}

test('hamburger dropdown at 800x360 — last item is reachable (not clipped by the bottom accent)', async ({ page }) => {
  await page.setViewportSize({ width: 800, height: 360 });
  await page.goto('/about', { waitUntil: 'domcontentloaded' });
  const hamburger = page.locator('.pub-hamburger');
  const last = page.locator('.pub-mobile-dropdown .pub-mobile-item').last();
  // Retry the toggle until the tray is open: a click issued before Svelte
  // hydrates is a no-op, and domcontentloaded does not wait for hydration.
  await expect(async () => {
    await hamburger.click();
    await expect(last).toBeVisible({ timeout: 1_000 });
  }).toPass({ timeout: 10_000 });
  await last.scrollIntoViewIfNeeded();
  // Reachable = the topmost element at the item's centre point is the item
  // itself. A clipped item is covered by the fixed bottom accent strip, and
  // an unscrollable one sits off-screen; neither passes this check. Side-
  // effect-free, unlike clicking Sign In/Sign Out.
  const hit = await last.evaluate((el) => {
    const r = el.getBoundingClientRect();
    const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    return { inViewport: r.bottom <= innerHeight && r.top >= 0, covered: !(top === el || el.contains(top)) };
  });
  expect(hit.inViewport, 'last menu item is not fully inside the viewport after scrolling').toBe(true);
  expect(hit.covered, 'last menu item is covered by another element').toBe(false);
});
