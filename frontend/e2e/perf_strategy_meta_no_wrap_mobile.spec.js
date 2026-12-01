// @ts-check
// Regression guard for the PerformancePage strategy card's mobile
// layout, three operator rounds on the same real screenshot
// (a meta clause wrapping mid-sentence: "...spreads, and" / "more"
// split across two lines):
//   1. "no split on mobile" (nowrap + horizontal scroll tried first)
//   2. "no scroll bar" (ruled that out)
//   3. "remove the blank space after 'more', let the text use that
//      space... dot with spaces between them" -- the fix: plain inline
//      flow (no forced per-clause `display: block`), separator kept
//      visible, at `--fs-2xs` (the smallest token in this app's scale)
//      so natural word-wrap reflows to fill blank space instead of
//      breaking at an artificial clause boundary.
//
// Five quality dimensions:
//  1. SSOT   — reads real computed styles + real scrollWidth/clientWidth,
//              never a source-text regex.
//  2. Perf   — one page load, a handful of cheap DOM reads.
//  3. Stale  — pins the font-size token AND that clauses are NOT forced
//              onto separate block lines, so a future edit reverting
//              either half of the fix is caught.
//  4. Reuse  — targets the real `.perf-strategy-meta`/`.perf-strategy-sep`
//              elements this page already renders.
//  5. UX     — the live scrollWidth-vs-clientWidth check is the real UX
//              proof: the longest single clause's own natural width
//              actually fits with no overflow, at realistic mobile widths.

import { test, expect } from '@playwright/test';

test.describe('PerformancePage — strategy meta text uses space efficiently on mobile', () => {
  test('mobile 375px — meta clauses are inline (not forced block), separator visible, font is --fs-2xs', async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 800 });
    await page.goto('/performance', { waitUntil: 'domcontentloaded' });
    await page.waitForSelector('.perf-strategy', { timeout: 20_000 });

    const metaEls = page.locator('.perf-strategy-meta');
    const count = await metaEls.count();
    expect(count, 'expected at least one .perf-strategy-meta clause to render').toBeGreaterThan(0);

    const tokenPx = await page.evaluate(() => {
      const probe = document.createElement('div');
      probe.style.fontSize = 'var(--fs-2xs)';
      document.body.appendChild(probe);
      const px = parseFloat(getComputedStyle(probe).fontSize);
      probe.remove();
      return px;
    });

    for (let i = 0; i < count; i++) {
      const el = metaEls.nth(i);
      const style = await el.evaluate((node) => ({
        display: getComputedStyle(node).display,
        fontSize: parseFloat(getComputedStyle(node).fontSize),
      }));
      // NOT forced onto its own block line anymore -- plain inline flow.
      expect(style.display, `.perf-strategy-meta[${i}] must not be display:block (that forced the artificial per-clause line break this fix removes)`).not.toBe('block');
      expect(style.fontSize, `.perf-strategy-meta[${i}] must use the --fs-2xs token`).toBeCloseTo(tokenPx, 1);
    }

    // Separator dots stay visible on mobile now (not hidden).
    const sepCount = await page.locator('.perf-strategy-sep').count();
    if (sepCount > 0) {
      const sepDisplay = await page.locator('.perf-strategy-sep').first().evaluate((n) => getComputedStyle(n).display);
      expect(sepDisplay, '.perf-strategy-sep must stay visible on mobile').not.toBe('none');
    }

    // Real UX proof: the longest single clause's own natural (unwrapped)
    // width must fit within the card's available content width at a
    // realistic mobile viewport -- the actual overflow this whole
    // back-and-forth was about.
    const fit = await page.evaluate(() => {
      const card = document.querySelector('.perf-strategy');
      const metas = [...document.querySelectorAll('.perf-strategy-meta')];
      if (!card || metas.length === 0) return null;
      const cs = getComputedStyle(card);
      const padL = parseFloat(cs.paddingLeft) || 0;
      const padR = parseFloat(cs.paddingRight) || 0;
      const available = card.clientWidth - padL - padR;
      const longest = metas.reduce((best, m) => {
        const probe = document.createElement('span');
        probe.style.whiteSpace = 'nowrap';
        probe.style.fontSize = getComputedStyle(m).fontSize;
        probe.style.fontFamily = getComputedStyle(m).fontFamily;
        probe.textContent = m.textContent || '';
        document.body.appendChild(probe);
        const w = probe.scrollWidth;
        probe.remove();
        return Math.max(best, w);
      }, 0);
      return { available, longest };
    });

    expect(fit, 'could not measure .perf-strategy / .perf-strategy-meta').not.toBeNull();
    expect(
      fit.longest,
      `longest meta clause needs ${fit.longest}px but only ${fit.available}px is available at 375px viewport`
    ).toBeLessThanOrEqual(fit.available + 2); // +2px rounding tolerance
  });
});
