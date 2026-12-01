/**
 * dropdown_visual_consistency_amber_hover_checkmark.spec.js
 *
 * Operator audit (2026-11-30): the Automation page's shared
 * `$lib/Select.svelte` dropdown — amber hover tint + amber left-edge
 * marker on `.rbq-select-option:hover`, and a green `✓` prepended to
 * `.rbq-select-option-selected` — is the reference treatment the
 * operator wants applied consistently to EVERY dropdown under the
 * `(algo)` route group.
 *
 * Full audit found every page already consumes the shared Select /
 * MultiSelect component family, so by construction they share this
 * exact CSS (no page overrode `.rbq-select-option*`/`.rbq-multi-option*`
 * color rules anywhere in the tree). Three real gaps were found and
 * fixed:
 *
 *   1. Derivatives Underlying picker (`.opt-und-row`) — a tier-colour
 *      rule set `color` directly on the option LABEL span, which
 *      always beat the `<li>`'s inherited hover/highlight colour (a
 *      direct rule on an element always wins over inheritance,
 *      regardless of selector specificity). Fixed: hover/highlight now
 *      restores the inherited amber text; the PERSISTENT selected-state
 *      tier colour is kept on purpose (flagged in CLAUDE.md as a
 *      deliberate tradeoff, not touched here).
 *   2. `$lib/SymbolSearchInput.svelte` — a bespoke search combobox
 *      (can't be migrated to Select: it filters live, Select doesn't).
 *      Ported the CSS treatment directly: hover tint bumped 0.12→0.15
 *      alpha to match, added the amber left-edge marker on hover, and
 *      added the ✓ marker to its one persistent-selection concept (the
 *      last-picked pin, `.ssi-row-active`) — ordinary search-result
 *      rows have no selected state, so they get hover only.
 *   3. Navbar execution-mode picker (`.mode-combo-*`) — a genuinely
 *      bespoke, safety-critical control (LIVE=red / SIM=green per-mode
 *      colour, documented inline as a deliberate safety signal). Ported
 *      the SAME hover tint + left-edge marker + ✓ treatment while
 *      deliberately KEEPING the per-mode text colour on hover/selected
 *      (never overridden to amber) — see the inline CSS comment this
 *      spec's assertions below are pinned against.
 *
 * Five quality dimensions:
 *   SSOT   — every "amber"/"✓" assertion below reads the Automation
 *            page's live Select as the reference, rather than
 *            hardcoding the colour literal, so a future palette change
 *            keeps this spec correct.
 *   Perf   — no unconditional long waits; each wait targets a specific
 *            element transition.
 *   Stale  — explicit, found-live inventory in the header above; no
 *            invented markup assumed.
 *   Reuse  — shared `loginAsAdmin` fixture, matches this suite's other
 *            dropdown specs (`mode_dropdown_above_modal.spec.js`,
 *            `addtopulse_symbol_search_input.spec.js`).
 *   UX     — covers desktop (1280×800) AND mobile (360×800) for every
 *            surface; dropdowns are exactly the kind of control that
 *            breaks on narrow viewports (overflow/touch targets).
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'https://dev.ramboq.com';

const VIEWPORTS = [
  { label: 'desktop', width: 1280, height: 800 },
  { label: 'mobile', width: 360, height: 800 },
];

/**
 * Open the Automation page's "Agent kind" Select (the operator's
 * praised reference) and read its hover + selected-checkmark treatment
 * LIVE from computed style. Leaves the dropdown closed on return.
 */
async function readSelectReference(page) {
  await page.goto(`${BASE}/automation`, { waitUntil: 'domcontentloaded' });
  const trigger = page.locator('button[aria-label="Agent kind"]').first();
  await trigger.waitFor({ state: 'visible', timeout: 20_000 });
  await trigger.click();

  const panel = page.locator('.rbq-select-panel').first();
  await panel.waitFor({ state: 'visible', timeout: 5_000 });

  const nonSelected = panel.locator('li.rbq-select-option:not(.rbq-select-option-selected)').first();
  await nonSelected.waitFor({ state: 'visible', timeout: 5_000 });
  await nonSelected.hover();
  // Let the 0.06s background/color CSS transition finish before reading
  // computed style — sampling mid-transition yields a partial alpha
  // (e.g. 0.024 instead of the resting 0.15) and makes every comparison
  // below flaky rather than a real pass/fail signal.
  await page.waitForTimeout(150);
  const hover = await nonSelected.evaluate((el) => {
    const cs = getComputedStyle(el);
    const label = el.querySelector('.rbq-select-option-label');
    return {
      background: cs.backgroundColor,
      borderLeftColor: cs.borderLeftColor,
      labelColor: label ? getComputedStyle(label).color : cs.color,
    };
  });

  const selected = panel.locator('li.rbq-select-option-selected').first();
  const hasSelected = await selected.count();
  let checkmark = null;
  if (hasSelected) {
    checkmark = await selected.evaluate((el) => {
      const before = getComputedStyle(el, '::before');
      return { content: before.content, color: before.color };
    });
  }

  await page.keyboard.press('Escape');
  await panel.waitFor({ state: 'hidden', timeout: 5_000 }).catch(() => {});
  return { hover, checkmark };
}

test.describe('Dropdown visual consistency — amber hover + ✓ checkmark', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
  });

  for (const vp of VIEWPORTS) {
    test(`Automation Select (reference) — amber hover tint + ✓ on selected [${vp.label}]`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      const ref = await readSelectReference(page);
      // Hover must carry a non-transparent amber-family tint.
      expect(ref.hover.background).toMatch(/rgba?\(251,\s*191,\s*36/);
      expect(ref.hover.borderLeftColor).not.toBe('rgba(0, 0, 0, 0)');
      if (ref.checkmark) {
        expect(ref.checkmark.content).toContain('✓');
      }
    });

    test(`Derivatives Underlying picker — tier-coloured row turns amber on hover [${vp.label}]`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      const ref = await readSelectReference(page);

      await page.goto(`${BASE}/admin/derivatives`, { waitUntil: 'domcontentloaded' });
      const trigger = page.locator('.opt-und-row button[aria-haspopup="listbox"]').first();
      await trigger.waitFor({ state: 'visible', timeout: 20_000 });
      await trigger.click();
      const panel = page.locator('.rbq-select-panel').first();
      await panel.waitFor({ state: 'visible', timeout: 5_000 });

      // At rest, a cyan "options"-tier row (if the operator's book has
      // one) must NOT already be amber — otherwise the hover assertion
      // below is vacuous.
      const optionsTierLabel = panel.locator("span.rbq-select-option-label[data-hint='options']").first();
      const tierRowCount = await optionsTierLabel.count();
      if (tierRowCount === 0) {
        test.skip(true, 'No "options"-tier underlying in this book right now — nothing to assert against.');
        return;
      }
      const restColor = await optionsTierLabel.evaluate((el) => getComputedStyle(el).color);
      // 2026-11-30 (8d8579409): the panel's keyboard-highlighted row
      // (`.rbq-select-option-hl`) also carries the amber text, by design, so
      // when the options-tier row is the highlighted one on open, its
      // "rest" colour is already the hover amber. Assert that exact state;
      // otherwise a plain resting row must stay the cyan tier colour.
      const optionRow = optionsTierLabel.locator('xpath=ancestor::li[1]');
      const isHighlighted = await optionRow.evaluate((el) => el.classList.contains('rbq-select-option-hl'));
      if (isHighlighted) {
        expect(restColor).toBe(ref.hover.labelColor);
      } else {
        expect(restColor).not.toBe(ref.hover.labelColor);
      }

      const row = optionsTierLabel.locator('xpath=ancestor::li[1]');
      await row.hover();
      await page.waitForTimeout(150);
      const hoverColor = await optionsTierLabel.evaluate((el) => getComputedStyle(el).color);
      // The fix: on hover the tier-colour label must turn the SAME
      // amber the reference Select uses — not stay cyan.
      expect(hoverColor).toBe(ref.hover.labelColor);

      await page.keyboard.press('Escape');
    });

    test(`SymbolSearchInput (AddToPulseModal) — hover tint matches reference, active pin shows ✓ [${vp.label}]`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      const ref = await readSelectReference(page);

      await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded' });
      const addBtn = page.locator('button.mp-add-btn, [aria-label="Add to watchlist"]').first();
      await addBtn.waitFor({ state: 'visible', timeout: 20_000 });
      await addBtn.click();
      const modal = page.locator('[role="dialog"][aria-label="Add to Pulse"]');
      await expect(modal).toBeVisible({ timeout: 5_000 });

      const symInput = modal.locator('input[placeholder*="Symbol"]').first();
      await expect(symInput).toBeVisible();
      await symInput.click();

      const dropRows = modal.locator('.ssi-drop .ssi-row');
      const rowCount = await dropRows.count();
      if (rowCount === 0) {
        test.skip(true, 'No pinned/result rows rendered for this account right now.');
        return;
      }
      const firstRow = dropRows.first();
      await firstRow.hover();
      await page.waitForTimeout(150);
      const hoverStyle = await firstRow.evaluate((el) => {
        const cs = getComputedStyle(el);
        return { background: cs.backgroundColor, borderLeftColor: cs.borderLeftColor };
      });
      expect(hoverStyle.background).toBe(ref.hover.background);
      expect(hoverStyle.borderLeftColor).toBe(ref.hover.borderLeftColor);

      // Active-pin ✓ marker — `.ssi-row-active` only renders live when a
      // picked pin's own label is SHORT ENOUGH to stay below `minChars`
      // on reopen (otherwise refocusing re-enters search-result mode
      // instead of the pinned-section render — a real, pre-existing UX
      // branch in SymbolSearchInput, not something this fix changes).
      // Reproducing that exact combination is flaky across accounts, so
      // verify the ✓ rule is actually shipped in the page's live
      // stylesheet instead — deterministic, and still fails if the CSS
      // regresses or never loads.
      const activeMarkerRule = await page.evaluate(() => {
        for (const sheet of document.styleSheets) {
          let rules;
          try { rules = sheet.cssRules; } catch (_) { continue; }
          for (const rule of rules || []) {
            if (rule.selectorText?.includes('ssi-row-active') && rule.selectorText.includes('::before')) {
              return rule.cssText;
            }
          }
        }
        return null;
      });
      expect(activeMarkerRule).not.toBeNull();
      expect(activeMarkerRule).toContain('✓');
    });

    test(`Navbar execution-mode picker — amber hover, ✓ on active mode, per-mode text colour kept [${vp.label}]`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      const ref = await readSelectReference(page);

      await page.goto(`${BASE}/automation`, { waitUntil: 'domcontentloaded' });
      // Both the desktop AND mobile variants of the trigger exist in the
      // DOM simultaneously (CSS media queries decide which one is
      // visible) — `.first()` alone would deterministically grab the
      // (hidden) desktop element at a mobile viewport. Filter to the
      // one actually visible at the CURRENT viewport instead.
      const trigger = page.locator('button.mode-trigger:visible').first();
      await trigger.waitFor({ state: 'visible', timeout: 20_000 });
      await trigger.click();
      const dropdown = page.locator('ul.mode-combo-dropdown').first();
      await dropdown.waitFor({ state: 'visible', timeout: 5_000 });

      const items = dropdown.locator('button.mode-combo-item');
      const count = await items.count();
      expect(count).toBeGreaterThan(0);

      // Hover a non-active item — background + left-edge marker must
      // match the reference exactly; per-mode TEXT colour must be kept
      // (never collapse to the reference's amber text).
      const nonActive = dropdown.locator('button.mode-combo-item:not(.mode-combo-item-active)').first();
      const nonActiveCount = await nonActive.count();
      if (nonActiveCount > 0) {
        const restColor = await nonActive.evaluate((el) => getComputedStyle(el).color);
        await nonActive.hover();
        await page.waitForTimeout(150);
        const hover = await nonActive.evaluate((el) => {
          const cs = getComputedStyle(el);
          return { background: cs.backgroundColor, borderLeftColor: cs.borderLeftColor, color: cs.color };
        });
        expect(hover.background).toBe(ref.hover.background);
        expect(hover.borderLeftColor).toBe(ref.hover.borderLeftColor);
        // Safety-critical per-mode colour must NOT change on hover.
        expect(hover.color).toBe(restColor);
      }

      // Active (current) mode must carry the ✓ marker.
      const active = dropdown.locator('button.mode-combo-item.mode-combo-item-active').first();
      const activeCount = await active.count();
      if (activeCount > 0) {
        const before = await active.evaluate((el) => getComputedStyle(el, '::before').content);
        expect(before).toContain('✓');
      }

      await page.keyboard.press('Escape');
    });
  }
});
