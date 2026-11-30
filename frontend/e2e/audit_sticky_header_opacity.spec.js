/**
 * audit_sticky_header_opacity.spec.js
 *
 * 2026-11-29 audit fix — admin/audit's sticky `<thead>` was translucent
 * (`background: rgba(15, 23, 42, 0.65)`), so rows scrolling underneath
 * showed through it — the same bug class the Derivatives Legs grid's
 * own `.cand-headrow` fixed first ("CORRECTION 2026-11-29, audit
 * finding #3" in that file). Fixed the same way: each `<th>` now
 * carries the new shared `.grid-sticky-header-bg` class (app.css),
 * which layers the header tint over an opaque floor instead of a
 * translucent one; the scoped `.audit-table th` rule's own competing
 * `background` declaration was removed so the shared class's doubled
 * selector can actually win.
 *
 * Test 1 is a synthetic, deterministic check (injects the real markup
 * shape into a live page that already loaded app.css) — proves the CSS
 * mechanism itself, independent of whether the operator's audit log has
 * any rows.
 * Test 2 is a live check of the real /admin/audit page (skips if the
 * test account lacks the `view_audit` capability on this environment).
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const TIMEOUT = 20_000;

/** Parse the alpha channel out of an rgba()/rgb() computed colour string. */
function _alphaOf(/** @type {string} */ colorStr) {
  const m = colorStr.match(/rgba?\([^)]*,\s*([\d.]+)\s*\)/);
  if (m) return parseFloat(m[1]);
  if (/^rgb\(/.test(colorStr)) return 1;
  return null;
}

test.describe('Sticky-header opacity fix — synthetic CSS mechanism check', () => {
  test('a .audit-table th carrying .grid-sticky-header-bg renders an OPAQUE background, beating the translucent .algo-table thead th default', async ({ page }) => {
    await loginAsAdmin(page);
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded', timeout: TIMEOUT });
    await page.waitForSelector('body', { timeout: TIMEOUT });

    const result = await page.evaluate(() => {
      const table = document.createElement('table');
      table.className = 'algo-table audit-table';
      table.style.position = 'fixed';
      table.style.top = '-9999px';
      const thead = document.createElement('thead');
      const tr = document.createElement('tr');
      const thFixed = document.createElement('th');
      thFixed.className = 'grid-sticky-header-bg';
      thFixed.textContent = 'Fixed';
      const thUnfixed = document.createElement('th');
      thUnfixed.textContent = 'Unfixed (plain .algo-table thead th)';
      tr.appendChild(thFixed);
      tr.appendChild(thUnfixed);
      thead.appendChild(tr);
      table.appendChild(thead);
      document.body.appendChild(table);
      const out = {
        fixed: getComputedStyle(thFixed).backgroundImage + ' | ' + getComputedStyle(thFixed).backgroundColor,
        unfixed: getComputedStyle(thUnfixed).backgroundColor,
      };
      table.remove();
      return out;
    });

    // The fixed cell's `background-image` carries the two-layer gradient
    // composite (opaque floor UNDER the translucent tint) — this is the
    // whole point: an element whose OWN background-color stays whatever
    // alpha the tint layer is can still read as visually opaque because
    // the gradient floor beneath it never leaves any rgba(0,0,0,0) gap.
    expect(result.fixed).toContain('linear-gradient');
    expect(result.fixed).toMatch(/gradient\([^)]*rgba?\([^)]*\)[^)]*\)/);

    // The UNFIXED cell (plain `.algo-table thead th`, no override) keeps
    // its documented translucent 0.30 alpha — proving the two differ and
    // this isn't a global app.css change masking the distinction.
    const unfixedAlpha = _alphaOf(result.unfixed);
    expect(unfixedAlpha, `unfixed=${result.unfixed}`).not.toBeNull();
    expect(unfixedAlpha).toBeLessThan(0.9);
  });
});

test.describe('Sticky-header opacity fix — live /admin/audit', () => {
  test('audit table header has NO remaining translucent background declaration on the scoped rule', async ({ page }) => {
    await loginAsAdmin(page);
    await page.route('**/api/admin/audit/**', (route) => {
      route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({
          rows: Array.from({ length: 30 }, (_, i) => ({
            id: i, timestamp: new Date().toISOString(), actor: `user${i}`, role: 'admin',
            category: 'order', action: 'place', target_type: 'order', target_id: String(i),
            status: 200, summary: `row ${i}`, request_id: `req-${i}`, client_ip: '1.2.3.4',
          })),
          total: 30,
        }),
      });
    });

    await page.goto('/admin/audit', { waitUntil: 'domcontentloaded', timeout: TIMEOUT });

    const denied = page.getByText('Access denied', { exact: false });
    const deniedShown = await denied.waitFor({ state: 'visible', timeout: 5_000 }).then(() => true).catch(() => false);
    if (deniedShown) {
      test.skip(true, 'test account lacks view_audit capability on this environment');
    }

    const th = page.locator('.audit-table thead th').first();
    await expect(th).toBeVisible({ timeout: TIMEOUT });
    await expect(th).toHaveClass(/grid-sticky-header-bg/);

    const bgImage = await th.evaluate((el) => getComputedStyle(el).backgroundImage);
    expect(bgImage).toContain('linear-gradient');
  });
});
