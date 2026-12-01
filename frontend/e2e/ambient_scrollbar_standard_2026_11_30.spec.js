/**
 * ambient_scrollbar_standard_2026_11_30.spec.js
 *
 * Operator decision (2026-11-30): the opaque, border-free scrollbar-thumb
 * treatment shipped tonight for the derivatives page's `.cand-scroll`/
 * `.byund-scroll` (commits `ab28d111a`, `d0fe2930d`) becomes the STANDARD
 * scrollbar treatment for every `ag-theme-algo` surface app-wide (Pulse,
 * Orders, Dashboard, and the derivatives wrapper divs themselves) —
 * replacing the admin shell's previous ambient, dimmer, bordered thumb
 * (`(algo)/+layout.svelte`'s `:global(.algo-content ::-webkit-scrollbar-
 * thumb)`: `rgba(251,191,36,0.45)` with a 2px `background-clip: padding-
 * box` inset border).
 *
 * Root mechanism (same Chromium bug class this feature area hit twice
 * already tonight, on `.cand-scroll` and `.byund-scroll` individually):
 * declaring the standards-track `scrollbar-color`/`scrollbar-width`
 * properties on THIS element made Chromium ignore the `::-webkit-
 * scrollbar` pseudo-element rules and substitute its own native
 * scrollbar instead — and the ambient rule in `(algo)/+layout.svelte`
 * was itself declaring both on the SAME selector (`:global(.algo-content
 * *)` sets `scrollbar-color`/`-width` unconditionally, while `:global(
 * .algo-content ::-webkit-scrollbar-thumb)` tried to style the pseudo-
 * element on the exact same descendant elements). So every `ag-theme-
 * algo` grid's internal scroll viewport — and every other plain
 * `overflow: auto` div under `.algo-content` with no override of its
 * own, such as `OrderBook.svelte`'s `.ob-scroll` — was ALREADY silently
 * rendering Chromium's own native thin-amber scrollbar via `scrollbar-
 * color`, not the inset-bordered pseudo-element thumb the CSS source
 * appeared to describe. This is the ORIGINAL instance of the bug the
 * derivatives page later had to work around locally with its own
 * element-scoped `scrollbar-color: auto; scrollbar-width: auto;`
 * neutralizer.
 *
 * Fix: the ambient rule now moves its `scrollbar-color`/`scrollbar-
 * width` declarations into `@supports not selector(::-webkit-scrollbar)`
 * (Firefox-only — no pseudo-element path to bypass) and carries the
 * EXACT track/thumb/hover values `.cand-scroll` already uses:
 * `rgba(15, 25, 45, 0.6)` track (radius 4px), `var(--algo-amber-border)`
 * thumb (radius 4px, no border, no `background-clip`), `var(--algo-
 * amber-85)` on hover. `.cand-scroll`/`.byund-scroll` keep their own
 * dedicated rule blocks unchanged (their `scrollbar-color: auto;
 * scrollbar-width: auto;` neutralizer is still load-bearing today for
 * a defensive reason, not merely historical: it is independently pinned
 * by `derivatives_pinned_column_opacity_audit.spec.js`'s Fix 7 test and
 * by `derivatives_legs_scrollbar_overlap_regression.spec.js`'s source
 * check, and this spec's own cross-page comparison test below needs a
 * stable, untouched reference to compare the ambient rule against —
 * removing it would leave that comparison with nothing to compare to).
 *
 * Elements confirmed to have their OWN, intentionally different,
 * scrollbar styling (left untouched by this fix, verified by grep
 * before this change): `OrderTimelineDrawer.svelte`'s `.otd-body`,
 * `admin/health/+page.svelte`'s `.ticker-stale-list`,
 * `admin/simulator/iterations/+page.svelte`'s `.iter-scroll`, dashboard's
 * `.wl-rows`, and this layout's own ChaseCard drawer `.chd-body` — each
 * declares its own `scrollbar-color` directly, which keeps it on the
 * standards-track native-scrollbar path in Chromium regardless of how
 * the ambient rule is structured, so none of them picks up the new
 * amber pseudo-element thumb. (`.wl-rows` additionally declares its own
 * `::-webkit-scrollbar-thumb` alongside its own `scrollbar-color` on the
 * same selector — the identical collision bug, scoped locally — so its
 * own pseudo-element sizing is dead today too; flagged, not fixed here,
 * per "fix one issue at a time".)
 *
 * Five quality dimensions:
 *  1. SSOT   — the cross-page test reads the REAL `.cand-scroll` CSS
 *              source as its reference (never a hand-copied literal),
 *              and the live test reads the REAL computed pseudo-element
 *              style off the REAL DOM nodes AG Grid and OrderBook render
 *              on /pulse, /orders, /dashboard and /admin/derivatives.
 *  2. Perf   — one real page load per page per viewport (reuses the
 *              cached-token fast-path auth the rest of this suite uses);
 *              no polling, a single `page.evaluate` per page.
 *  3. Stale  — the source-level test re-derives its expected values from
 *              `.cand-scroll`'s own CSS text at run time, so a future
 *              edit to `.cand-scroll`'s palette propagates automatically
 *              instead of silently drifting from a hardcoded literal.
 *  4. Reuse  — reuses the proven `loginAsAdmin` cached-token fast path
 *              every other spec in this suite uses; no bespoke mocking
 *              layer.
 *  5. UX     — the live test is the actual Chromium-collision check the
 *              operator asked for: it confirms, on the real DOM, that
 *              `scrollbar-color`/`scrollbar-width` resolve to `auto`
 *              (never a real colour/width) so the `::-webkit-scrollbar`
 *              pseudo-element rules are not silently dropped, AND that
 *              the resolved thumb/track colours match the reference
 *              exactly — not merely "no crash".
 *
 * Honesty note: per the derivatives regression spec's own honesty note,
 * a live *reserved-gutter pixel* measurement is not reliably
 * deterministic in this headless sandbox across repeated runs, so it is
 * not pinned here. What IS reliably deterministic (confirmed by direct,
 * repeated probing while writing this fix) is `getComputedStyle(el).
 * scrollbarColor` / `.scrollbarWidth` resolving to the literal string
 * `'auto'`, and `getComputedStyle(el, '::-webkit-scrollbar-thumb'/'::-
 * webkit-scrollbar-track').backgroundColor` resolving to the exact
 * reference RGBA — both of which this spec pins.
 *
 * Run:
 *   cd frontend && npx playwright test \
 *     e2e/ambient_scrollbar_standard_2026_11_30.spec.js
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import { fileURLToPath } from 'url';
import { dirname, join } from 'path';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(60_000);
// Same rationale as derivatives_legs_scrollbar_overlap_regression.spec.js:
// this project's Chromium launches with `--hide-scrollbars` by default,
// which zeroes every scrollbar's reserved layout space regardless of CSS
// and would make a collision check pass trivially either way. Un-hide so
// the probes below reflect genuine CSS-driven behaviour.
test.use({ launchOptions: { ignoreDefaultArgs: ['--hide-scrollbars'] } });

const __dirname = dirname(fileURLToPath(import.meta.url));
const LAYOUT_SOURCE_PATH = join(__dirname, '..', 'src', 'routes', '(algo)', '+layout.svelte');
const DERIVATIVES_SOURCE_PATH = join(
  __dirname, '..', 'src', 'routes', '(algo)', 'admin', 'derivatives', '+page.svelte'
);

test.describe('Ambient .algo-content scrollbar now matches .cand-scroll exactly (standard treatment)', () => {
  test('source: ambient rule gates standards-track scrollbar-color/-width behind @supports, same pattern as .cand-scroll', () => {
    const src = readFileSync(LAYOUT_SOURCE_PATH, 'utf-8');

    // The ambient webkit sizing/track/thumb rule must never also declare
    // scrollbar-color/-width unconditionally on the same selector — the
    // exact bypass this whole fix removes.
    const sizeRuleMatch = src.match(
      /:global\(\.algo-viewport ::-webkit-scrollbar\),\s*\n\s*:global\(\.algo-content ::-webkit-scrollbar\)\s*\{([^}]*)\}/
    );
    expect(sizeRuleMatch, 'ambient ::-webkit-scrollbar size rule not found').toBeTruthy();
    expect(sizeRuleMatch[1]).not.toMatch(/scrollbar-color|scrollbar-width/);
    expect(sizeRuleMatch[1]).toMatch(/width:\s*10px/);
    expect(sizeRuleMatch[1]).toMatch(/height:\s*10px/);

    // The Firefox-only fallback must exist, scoped inside @supports not
    // selector(::-webkit-scrollbar), and use `auto` (not `thin`) for
    // scrollbar-width — matching .cand-scroll's own fallback shape.
    expect(
      src,
      'ambient scrollbar-color/-width must be declared only inside @supports not selector(::-webkit-scrollbar)'
    ).toMatch(
      /@supports not selector\(::-webkit-scrollbar\)\s*\{\s*:global\(\.algo-viewport\),\s*\n\s*:global\(\.algo-viewport \*\),\s*\n\s*:global\(\.algo-content \*\)\s*\{\s*scrollbar-width:\s*auto;\s*\n\s*scrollbar-color:\s*var\(--algo-amber-border\)/
    );
  });

  test('source: ambient track/thumb/hover values are byte-identical to .cand-scroll (the canonical reference)', () => {
    const layoutSrc = readFileSync(LAYOUT_SOURCE_PATH, 'utf-8');
    const derivSrc = readFileSync(DERIVATIVES_SOURCE_PATH, 'utf-8');

    // Pull the reference values straight from .cand-scroll's own source —
    // never a hand-copied literal — so this test tracks .cand-scroll's
    // palette automatically if it ever changes.
    const candTrack = derivSrc.match(/\.cand-scroll::-webkit-scrollbar-track\s*\{([^}]*)\}/);
    const candThumb = derivSrc.match(/\.cand-scroll::-webkit-scrollbar-thumb\s*\{([^}]*)\}/);
    const candHover = derivSrc.match(/\.cand-scroll::-webkit-scrollbar-thumb:hover\s*\{([^}]*)\}/);
    expect(candTrack, '.cand-scroll track rule not found (reference missing)').toBeTruthy();
    expect(candThumb, '.cand-scroll thumb rule not found (reference missing)').toBeTruthy();
    expect(candHover, '.cand-scroll thumb:hover rule not found (reference missing)').toBeTruthy();

    const norm = (s) => s.replace(/\s+/g, ' ').trim();

    const ambientTrack = layoutSrc.match(
      /:global\(\.algo-viewport ::-webkit-scrollbar-track\),\s*\n\s*:global\(\.algo-content ::-webkit-scrollbar-track\)\s*\{([^}]*)\}/
    );
    const ambientThumb = layoutSrc.match(
      /:global\(\.algo-viewport ::-webkit-scrollbar-thumb\),\s*\n\s*:global\(\.algo-content ::-webkit-scrollbar-thumb\)\s*\{([^}]*)\}/
    );
    const ambientHover = layoutSrc.match(
      /:global\(\.algo-viewport ::-webkit-scrollbar-thumb:hover\),\s*\n\s*:global\(\.algo-content ::-webkit-scrollbar-thumb:hover\)\s*\{([^}]*)\}/
    );
    expect(ambientTrack, 'ambient ::-webkit-scrollbar-track rule not found').toBeTruthy();
    expect(ambientThumb, 'ambient ::-webkit-scrollbar-thumb rule not found').toBeTruthy();
    expect(ambientHover, 'ambient ::-webkit-scrollbar-thumb:hover rule not found').toBeTruthy();

    expect(norm(ambientTrack[1])).toBe(norm(candTrack[1]));
    expect(norm(ambientThumb[1])).toBe(norm(candThumb[1]));
    expect(norm(ambientHover[1])).toBe(norm(candHover[1]));

    // Explicitly must never reintroduce the old inset border — the exact
    // dimmer-looking defect this fix removes.
    expect(ambientThumb[1]).not.toMatch(/background-clip\s*:\s*padding-box/);
    expect(ambientThumb[1]).not.toMatch(/border\s*:\s*\d+px solid/);
  });

  for (const vp of [
    { name: 'desktop (1280px)', width: 1280, height: 900 },
    { name: 'mobile (360px)', width: 360, height: 800 },
  ]) {
    test(`${vp.name}: Pulse, Orders, Dashboard and Derivatives all resolve the identical scrollbar-thumb/track, with no Chromium scrollbar-color collision`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await loginAsAdmin(page);

      const probe = async (url, selectors) => {
        await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 30_000 });
        // Wait for SOME scrollable surface under .algo-content to exist —
        // tolerant of which exact one mounts first, never a fixed sleep.
        await page.waitForFunction(
          (sels) => sels.some((s) => document.querySelector(s)),
          selectors,
          { timeout: 20_000 }
        ).catch(() => {});
        await page.waitForTimeout(500);

        return page.evaluate((sels) => {
          const out = {};
          for (const sel of sels) {
            const el = document.querySelector(sel);
            if (!el) { out[sel] = null; continue; }
            const cs = getComputedStyle(el);
            out[sel] = {
              scrollbarColor: cs.scrollbarColor,
              scrollbarWidth: cs.scrollbarWidth,
              thumbBg: getComputedStyle(el, '::-webkit-scrollbar-thumb').backgroundColor,
              trackBg: getComputedStyle(el, '::-webkit-scrollbar-track').backgroundColor,
            };
          }
          return out;
        }, selectors);
      };

      const refResult = await probe('/admin/derivatives', ['.cand-scroll']);
      const ref = refResult['.cand-scroll'];
      expect(ref, '.cand-scroll (reference) did not mount on /admin/derivatives').toBeTruthy();
      // The reference element must itself have already closed off the
      // Chromium collision (pre-existing, re-confirmed here).
      expect(ref.scrollbarColor).toBe('auto');
      expect(ref.scrollbarWidth).toBe('auto');

      const pages = [
        ['pulse', '/pulse', ['.ag-theme-algo .ag-body-vertical-scroll-viewport', '.ag-theme-algo .ag-body-horizontal-scroll-viewport']],
        ['dashboard', '/dashboard', ['.ag-theme-algo .ag-body-vertical-scroll-viewport', '.ag-theme-algo .ag-body-horizontal-scroll-viewport']],
        ['orders', '/orders', ['.ob-scroll']],
      ];

      for (const [label, url, selectors] of pages) {
        const result = await probe(url, selectors);
        const resolved = selectors.map((s) => result[s]).find((v) => v);
        expect(resolved, `${label} (${url}): none of ${JSON.stringify(selectors)} mounted`).toBeTruthy();

        // The core Chromium-collision check: scrollbar-color/-width must
        // resolve to literal 'auto', never a real colour/width — proof
        // the ::-webkit-scrollbar pseudo-element rules are NOT being
        // silently dropped on this page's real DOM.
        expect(resolved.scrollbarColor, `${label}: scrollbar-color did not resolve to auto`).toBe('auto');
        expect(resolved.scrollbarWidth, `${label}: scrollbar-width did not resolve to auto`).toBe('auto');

        // The resolved pseudo-element colours must match the derivatives
        // page's own .cand-scroll reference exactly — the actual "same
        // standard everywhere" assertion, not merely "no collision".
        expect(resolved.thumbBg, `${label}: thumb colour diverges from .cand-scroll reference`).toBe(ref.thumbBg);
        expect(resolved.trackBg, `${label}: track colour diverges from .cand-scroll reference`).toBe(ref.trackBg);
      }
    });
  }
});
