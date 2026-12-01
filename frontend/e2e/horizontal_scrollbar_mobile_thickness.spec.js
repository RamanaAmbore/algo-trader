/**
 * horizontal_scrollbar_mobile_thickness.spec.js
 *
 * Operator (2026-12-02): "the horizontal scroll bar width can be lower
 * on mobile consistently."
 *
 * Every app-wide horizontal `::-webkit-scrollbar` thickness rule (the
 * `height` property — `width` governs a VERTICAL scrollbar's thickness,
 * which this fix deliberately leaves untouched) gets a `@media
 * (max-width: 640px)` override to the SAME 4px value, so every
 * horizontal scroller in the app is consistently thinner on mobile:
 *   - the admin-shell ambient rule ((algo)/+layout.svelte,
 *     `.algo-viewport`/`.algo-content ::-webkit-scrollbar`)
 *   - the public /performance page's `.ag-theme-ramboq` pinned-column
 *     horizontal spacers (app.css)
 *   - the derivatives page's `.byund-scroll` and `.cand-scroll`
 *     (`+page.svelte`)
 *
 * Pure source-regex checks (same technique the sibling specs this file
 * sits next to already use: `ambient_scrollbar_standard_2026_11_30.spec.js`,
 * `performance_ag_scrollbar_consistency.spec.js`,
 * `derivatives_legs_scrollbar_overlap_regression.spec.js`) — fast,
 * deterministic, no backend/login dependency, and immune to the
 * `scrollbar-color`/`::-webkit-scrollbar` Chromium-collision class of
 * bug those other specs document (a computed-style probe for a pixel
 * SIZE, as opposed to a colour, is not actually at risk of that
 * collision, but the existing desktop-vs-mobile sizing assertions in
 * this feature area are already all source-based, so this follows the
 * same convention for consistency).
 *
 * Run:
 *   cd frontend && npx playwright test horizontal_scrollbar_mobile_thickness
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import { fileURLToPath } from 'url';
import { dirname, join } from 'path';

const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);
const APP_CSS_PATH = join(__dirname, '..', 'src', 'app.css');
const ALGO_LAYOUT_PATH = join(__dirname, '..', 'src', 'routes', '(algo)', '+layout.svelte');
const DERIVATIVES_PAGE_PATH = join(__dirname, '..', 'src', 'routes', '(algo)', 'admin', 'derivatives', '+page.svelte');

test.describe('Horizontal scrollbar — consistent thinner mobile thickness', () => {
  test('admin-shell ambient rule: height 4px under @media (max-width: 640px)', () => {
    const src = readFileSync(ALGO_LAYOUT_PATH, 'utf-8');
    const mobileBlock = src.match(
      /@media \(max-width:\s*640px\)\s*\{\s*:global\(\.algo-viewport ::-webkit-scrollbar\),\s*\n\s*:global\(\.algo-content ::-webkit-scrollbar\)\s*\{\s*height:\s*4px;\s*\}\s*\}/
    );
    expect(mobileBlock, 'mobile height:4px override not found for the ambient .algo-viewport/.algo-content rule').toBeTruthy();

    // The desktop rule's `width` (vertical scrollbar thickness) stays
    // unchanged at 10px — only the horizontal (`height`) dimension is
    // touched by this fix.
    const desktopBlock = src.match(
      /:global\(\.algo-viewport ::-webkit-scrollbar\),\s*\n\s*:global\(\.algo-content ::-webkit-scrollbar\)\s*\{([^}]*)\}/
    );
    expect(desktopBlock, 'desktop ::-webkit-scrollbar size rule not found').toBeTruthy();
    expect(desktopBlock[1]).toMatch(/width:\s*10px/);
    expect(desktopBlock[1]).toMatch(/height:\s*10px/);
  });

  test('.ag-theme-ramboq horizontal spacers (public /performance): height 4px under @media (max-width: 640px)', () => {
    const css = readFileSync(APP_CSS_PATH, 'utf-8');
    const mobileBlock = css.match(
      /@media \(max-width:\s*640px\)\s*\{\s*\.ag-theme-ramboq \.ag-horizontal-left-spacer::-webkit-scrollbar,\s*\n\s*\.ag-theme-ramboq \.ag-body-horizontal-scroll-viewport::-webkit-scrollbar,\s*\n\s*\.ag-theme-ramboq \.ag-horizontal-right-spacer::-webkit-scrollbar\s*\{\s*height:\s*4px;\s*\}\s*\}/
    );
    expect(mobileBlock, 'mobile height:4px override not found for .ag-theme-ramboq horizontal spacers').toBeTruthy();

    // Desktop stays at 8px (unchanged by this fix).
    const desktopBlock = css.match(
      /\.ag-theme-ramboq \.ag-horizontal-left-spacer::-webkit-scrollbar,\s*\n\.ag-theme-ramboq \.ag-body-horizontal-scroll-viewport::-webkit-scrollbar,\s*\n\.ag-theme-ramboq \.ag-horizontal-right-spacer::-webkit-scrollbar\s*\{([^}]*)\}/
    );
    expect(desktopBlock, 'desktop .ag-theme-ramboq size rule not found').toBeTruthy();
    expect(desktopBlock[1]).toMatch(/height:\s*8px/);
  });

  test('derivatives .byund-scroll / .cand-scroll: height 4px under @media (max-width: 640px), width untouched', () => {
    const src = readFileSync(DERIVATIVES_PAGE_PATH, 'utf-8');

    for (const cls of ['byund-scroll', 'cand-scroll']) {
      // Desktop rule is untouched — still exactly `height: 10px; width: 10px;`
      // (pinned by derivatives_legs_scrollbar_overlap_regression.spec.js
      // too — this re-confirms it from this fix's own perspective).
      const desktopRegex = new RegExp(`\\.${cls}::-webkit-scrollbar\\s*\\{\\s*height:\\s*10px;\\s*width:\\s*10px;\\s*\\}`);
      expect(src, `.${cls} desktop rule changed unexpectedly`).toMatch(desktopRegex);

      const mobileRegex = new RegExp(
        `@media \\(max-width:\\s*640px\\)\\s*\\{\\s*\\.${cls}::-webkit-scrollbar\\s*\\{\\s*height:\\s*4px;\\s*\\}\\s*\\}`
      );
      expect(src, `.${cls} mobile height:4px override not found`).toMatch(mobileRegex);
    }
  });
});
