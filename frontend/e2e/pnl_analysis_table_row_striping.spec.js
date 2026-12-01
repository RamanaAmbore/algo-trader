/**
 * pnl_analysis_table_row_striping.spec.js
 *
 * Grids/containers/header-buttons consistency sweep (2026-11-30).
 *
 * `.pnl-tbl` (PnlAnalysis.svelte — the five Range-breakdown tables on
 * /dashboard's P&L Analysis tab: Segment / Account / Symbol / Daily / the
 * CSV-upload sample preview) had no row striping at all, while every
 * sibling data table in the app alternates row background on the
 * canonical `--row-tint-odd-bg` token (`.algo-table` in app.css, used by
 * ~14 admin pages; `.pnl-table` in PnlPanel.svelte, the "By agent" table
 * mounted inside this same file). Its `td` divider was also a bespoke
 * `rgba(255,255,255,0.04)` literal instead of the shared `--sep-color`
 * token every other hand-rolled divider in the app uses.
 *
 * Part 1: static source-pattern check (no browser) — same technique as
 * wave2b_css_token_consistency.spec.js.
 * Part 2: live-browser check on /dashboard confirming the striping
 * actually paints a visibly different background on odd vs even rows.
 *
 * Run:
 *   cd frontend && npx playwright test pnl_analysis_table_row_striping
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { loginAsAdmin } from './fixtures/auth.js';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

const readFile = (relPath) => readFileSync(path.resolve(__dirname, '..', relPath), 'utf-8');

/** Extract the FIRST `.selector { ... }` rule body, or null if absent. */
function ruleBody(css, selector) {
  const re = new RegExp(
    selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '\\s*\\{([^}]*)\\}'
  );
  const m = css.match(re);
  return m ? m[1] : null;
}

const WHITE_DIVIDER_LITERAL_RE = /rgba\(\s*255,\s*255,\s*255,\s*0\.0[0-9]\s*\)/;

test.describe('.pnl-tbl (PnlAnalysis.svelte) matches .algo-table\'s row-striping + divider convention', () => {
  const content = readFile('src/lib/PnlAnalysis.svelte');

  test('tbody tr:nth-child(odd) td uses the canonical --row-tint-odd-bg token', () => {
    const body = ruleBody(content, '.pnl-tbl tbody tr:nth-child(odd) td');
    expect(body, '.pnl-tbl tbody tr:nth-child(odd) td rule must exist').not.toBeNull();
    expect(body).toMatch(/var\(--row-tint-odd-bg\)/);
  });

  test('td border-bottom uses var(--sep-color), not a bespoke white-alpha literal', () => {
    const body = ruleBody(content, '.pnl-tbl td');
    expect(body, '.pnl-tbl td rule must exist').not.toBeNull();
    expect(body).toMatch(/border-bottom:\s*1px solid var\(--sep-color\)/);
    expect(body).not.toMatch(WHITE_DIVIDER_LITERAL_RE);
  });
});

test.describe('P&L Analysis breakdown tables render visible row striping', () => {
  test('Segment breakdown table alternates row background on /dashboard', async ({ page }) => {
    test.setTimeout(60_000);
    await loginAsAdmin(page);
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });

    const perfTab = page.getByRole('tab', { name: 'Performance' }).first();
    await expect(perfTab).toBeVisible({ timeout: 20_000 });
    await perfTab.click();

    const table = page.locator('table.pnl-tbl').first();
    await expect(table).toBeVisible({ timeout: 20_000 });

    const rows = table.locator('tbody tr');
    const rowCount = await rows.count();
    // No/one row of data in range — striping can't be visually confirmed
    // here, but the CSS-source check above already pins the rule. Use a
    // real skip (not a silent early return) so this never reports a pass
    // without having checked anything.
    test.skip(rowCount < 2, 'fewer than 2 rows in range — nothing to compare');

    const row0td = rows.nth(0).locator('td').first(); // nth-child(1) — striped (odd)
    const row1td = rows.nth(1).locator('td').first(); // nth-child(2) — not striped (even)

    const bg0 = await row0td.evaluate((el) => getComputedStyle(el).backgroundColor);
    const bg1 = await row1td.evaluate((el) => getComputedStyle(el).backgroundColor);
    expect(bg0).not.toBe(bg1);

    // Hover must still visibly change an odd (striped) row's background —
    // the regression this exact fix introduced and then corrected
    // (stripe selector out-specificity-ing a `tbody`-less hover selector).
    await rows.nth(0).hover();
    const bg0Hover = await row0td.evaluate((el) => getComputedStyle(el).backgroundColor);
    expect(bg0Hover).not.toBe(bg0);
  });
});
