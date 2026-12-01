/**
 * derivatives_payoff_transition_smooth.spec.js
 *
 * Operator (2026-12-01): "can you make payoff transition smooth. it looks
 * good." — a pure cosmetic polish, no values/math changed. Before this
 * fix, every geometry attribute the chart redraws on a routine ~5s poll
 * or a live spot tick (the curve/fill `d` paths, and the today/expiry/
 * actual dart circles' `cy`) snapped instantly with no CSS transition at
 * all.
 *
 * Fix (OptionsPayoff.svelte):
 *   - `.data-path` (the curve + profit/loss-fill + intermediate-DTE
 *     paths) and `.payoff-dart-today`/`.payoff-dart-expiry`/
 *     `.payoff-dart-actual` (the three dart circle pairs, painted in
 *     BOTH the bg and fg SVG layers) get `transition: d 0.3s ease, cy
 *     0.3s ease`.
 *   - Gated behind `@supports (d: path("M0 0"))` — confirmed empirically
 *     (see this fix's own handback notes) that Chromium/Firefox animate
 *     the SVG `d` property but WebKit/Safari does not. Gating the dart's
 *     `cy` transition behind the SAME feature query (rather than letting
 *     it run unconditionally) keeps the dart and the curve it rides
 *     coherent — either both morph together, or neither does.
 *   - `cx` is deliberately NOT transitioned on any dart (it would detach
 *     sideways from the spot reference `<line>`, whose `x1`/`x2` are not
 *     CSS-animatable in any browser — also confirmed empirically).
 *   - `.payoff-snap` (applied to `.payoff-svg-stack` from a `$effect`
 *     that watches `sMin`/`sMax`/`yDomain.lo`/`yDomain.hi`/
 *     `legSignature`/`pan`) forces `transition: none` back on for ~350ms
 *     whenever the plotted DOMAIN itself moves — wheel-zoom, drag-pan, a
 *     B2 domain rescale, or a leg-signature switch — so the curve/darts
 *     never visibly lag behind an active zoom/pan gesture, and never
 *     drift out of alignment with the grid/zero-line/σ-ticks (all
 *     `<line>`/`<text>`, never CSS-animatable, so they always snap).
 *   - `prefers-reduced-motion: reduce` disables every added transition.
 *
 * Five quality dimensions:
 *  1. SSOT   — the source tests read OptionsPayoff.svelte's own CSS/
 *              markup text directly, never a hand-copied literal; the
 *              live tests read the real computed style off the real
 *              rendered chart.
 *  2. Perf   — one mocked page load per live test; no polling busy-loop.
 *  3. Stale  — pins the exact pre-fix defect (no transition declared at
 *              all) as the thing that must never come back, and the two
 *              risks this fix specifically had to avoid: a dart gliding
 *              away from its own curve in a browser that can't animate
 *              `d`, and the curve lagging behind an active zoom/pan.
 *  4. Reuse  — the live tests reuse the exact mocked-endpoint pattern
 *              `derivatives_payoff_offchart_suppression.spec.js` already
 *              uses (positions/instruments/holdings/watchlist/quote-
 *              batch/strategy-analytics), so they render a real chart
 *              deterministically instead of depending on live market data.
 *  5. UX     — confirms the operator's actual ask (a routine data update
 *              transitions smoothly) while confirming the two ways this
 *              could have silently regressed existing UX (laggy zoom/pan,
 *              detached dart) do not reproduce.
 *
 * Run:
 *   cd frontend && npx playwright test \
 *     e2e/derivatives_payoff_transition_smooth.spec.js \
 *     --project=chromium-desktop --workers=1
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import { fileURLToPath } from 'url';
import { dirname, join } from 'path';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(60_000);

const __dirname = dirname(fileURLToPath(import.meta.url));
const PAYOFF_SOURCE_PATH = join(__dirname, '..', 'src', 'lib', 'OptionsPayoff.svelte');

const ACCOUNT = 'ZG0790';
const SYM = 'NATURALGAS26JUN400CE';
const UNDERLYING = 'NATURALGAS';
const EXPIRY_ISO = '2026-06-18';
const PRE_FREEZE_ISO = '2026-06-10T10:00:00+05:30';
const SPOT = 500;

function positionsBody(rows) {
  return { rows, summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null };
}

async function blockLiveTicks(page) {
  await page.route('**/api/quotes/stream', (route) => route.abort());
  await page.routeWebSocket('**/ws/performance', (ws) => ws.close());
  await page.routeWebSocket('**/ws/algo', (ws) => ws.close());
}

/** Mocks the same deterministic single-leg strategy every time this
 *  suite's live tests use, matching derivatives_payoff_offchart_suppression
 *  .spec.js's proven pattern — a flat curve centered on SPOT so the dart/
 *  curve render at known positions. */
async function mockDerivativesChart(page) {
  const row = {
    tradingsymbol: SYM, symbol: SYM, account: ACCOUNT,
    quantity: 1, average_price: 100, last_price: 120,
    pnl: 0, realised: 0, unrealised: 777,
    overnight_quantity: 1, day_buy_quantity: 0, day_sell_quantity: 0,
    day_buy_value: 0, day_sell_value: 0,
  };
  await page.route('**/api/positions**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(positionsBody([row])) });
  });
  await page.route('**/api/instruments**', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ cycle_date: '2026-06-01', count: 1, items: [{ s: SYM, e: 'MCX', t: 'CE', ls: 1, ts: 0.10, u: UNDERLYING, x: EXPIRY_ISO, k: 400 }] }),
    });
  });
  await page.route('**/api/holdings**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ rows: [], summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null }) });
  });
  await page.route('**/api/watchlist**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ watchlists: [], symbols: [] }) });
  });
  await page.route('**/api/quote/batch', async (route) => {
    let keys = [];
    try { keys = JSON.parse(route.request().postData() || '{}').keys || []; } catch { /* ignore */ }
    const items = keys.map((k) => {
      const [exchange, tradingsymbol] = String(k).split(':');
      return { exchange, tradingsymbol, ltp: SPOT, close: SPOT };
    });
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items }) });
  });
  await page.route('**/api/options/strategy-analytics**', (route) => {
    const pts = [300, 500, 700].map((spot) => ({ spot, today_value: 555, expiry_value: 555 }));
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        underlying: UNDERLYING, spot: SPOT, spot_prev_close: SPOT,
        spot_anchor_contract: `${UNDERLYING}_TEST_SPOT_ANCHOR`, spot_source: 'futures',
        legs: [{ symbol: SYM, qty: 1, strike: 400, opt_type: 'CE', greeks: { delta: 0.5, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 } }],
        payoff: pts, risk: { breakevens: [] }, breakevens: [],
        pnl_at_spot: 555, exp_pnl_at_spot: 555,
        dte: 8, iv: 0.3, aggregate_greeks: { delta: 1.0, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 },
      }),
    });
  });
}

test.describe('Payoff chart — source: transition CSS declared, scoped and reduced-motion-safe', () => {
  test('curve/fill paths and the three dart classes get a `d`/`cy` transition, gated by @supports(d:path)', () => {
    const src = readFileSync(PAYOFF_SOURCE_PATH, 'utf-8');

    expect(src, '@supports(d:path(...)) feature-query gate not found').toMatch(
      /@supports \(d: path\("M0 0"\)\)\s*\{/
    );

    // Pull the @supports block body so every assertion below is scoped
    // to it, not merely "somewhere in the file".
    const supportsMatch = src.match(/@supports \(d: path\("M0 0"\)\) \{([\s\S]*?)\n  \}\n/);
    expect(supportsMatch, '@supports block body not found').toBeTruthy();
    const supportsBody = supportsMatch[1];

    // The base rule: curve/fill paths + all three dart classes transition
    // together.
    expect(supportsBody).toMatch(
      /\.data-path,\s*\n\s*\.payoff-dart-today,\s*\n\s*\.payoff-dart-expiry,\s*\n\s*\.payoff-dart-actual\s*\{\s*\n\s*transition:\s*d\s+0\.3s\s+ease,\s*cy\s+0\.3s\s+ease;/
    );

    // The snap override: the SAME four selectors, prefixed by
    // `.payoff-snap`, forced back to no transition.
    expect(supportsBody).toMatch(
      /\.payoff-snap \.data-path,\s*\n\s*\.payoff-snap \.payoff-dart-today,\s*\n\s*\.payoff-snap \.payoff-dart-expiry,\s*\n\s*\.payoff-snap \.payoff-dart-actual\s*\{\s*\n\s*transition:\s*none;/
    );

    // Never transition `x1`/`x2`/`cx` anywhere in this file — the spot/
    // breakeven reference lines and the darts' own horizontal position
    // are not CSS-animatable (`<line>` geometry) or would detach
    // sideways from a line that can't animate (`cx`).
    expect(src).not.toMatch(/transition:\s*[^;]*\bx1\b/);
    expect(src).not.toMatch(/transition:\s*[^;]*\bcx\b/);
  });

  test('prefers-reduced-motion: reduce disables every added transition (same selectors as the @supports rule)', () => {
    const src = readFileSync(PAYOFF_SOURCE_PATH, 'utf-8');
    const reduceMatch = src.match(/@media \(prefers-reduced-motion: reduce\) \{([\s\S]*?)\n  \}\n/);
    expect(reduceMatch, 'prefers-reduced-motion block not found (must no longer be empty)').toBeTruthy();
    const body = reduceMatch[1];
    expect(body).toMatch(/\.data-path/);
    expect(body).toMatch(/\.payoff-dart-today/);
    expect(body).toMatch(/\.payoff-dart-expiry/);
    expect(body).toMatch(/\.payoff-dart-actual/);
    expect(body).toMatch(/transition:\s*none;/);
  });

  test('today/expiry dart circles are classed in BOTH the bg and fg SVG layers (4 each, matching the pre-existing actual-dart pattern)', () => {
    const src = readFileSync(PAYOFF_SOURCE_PATH, 'utf-8');
    const todayDarts = src.match(/class="payoff-dart-today"/g) || [];
    const expiryDarts = src.match(/class="payoff-dart-expiry"/g) || [];
    const actualDarts = src.match(/class="payoff-dart-actual"/g) || [];
    expect(todayDarts.length, 'expected 4 payoff-dart-today circles (ring+fill × bg+fg)').toBe(4);
    expect(expiryDarts.length, 'expected 4 payoff-dart-expiry circles (ring+fill × bg+fg)').toBe(4);
    expect(actualDarts.length, 'expected 4 payoff-dart-actual circles (pre-existing, unaffected)').toBe(4);

    // Values/math untouched — the cy expressions themselves must be
    // byte-identical to before this fix (only a class attribute added).
    const todayCy = src.match(/cy=\{yOf\(currentPnl\)\}/g) || [];
    const expiryCy = src.match(/cy=\{yOf\(curveAtSpot\.expiry_value\)\}/g) || [];
    expect(todayCy.length).toBe(4);
    expect(expiryCy.length).toBe(4);
  });

  test('pills (spot/Exp P&L/Day P&L rects) and breakeven label stay untouched — no new transition on any of them', () => {
    const src = readFileSync(PAYOFF_SOURCE_PATH, 'utf-8');
    // These pill rect/text classes must never appear inside a selector
    // list immediately preceding a `transition:` declaration this fix
    // adds — the operator's own standing decision (see the Day P&L
    // pill's "Static: no flash/pulse class and no CSS transition of its
    // own" comment already in this file) that pill values repaint
    // instantly, never glide.
    for (const cls of ['payoff-spot-pill', 'payoff-exp-pill', 'payoff-day-pnl-pill', 'payoff-be-label-text']) {
      const styleRuleRegex = new RegExp(`\\.${cls}[^{]*\\{[^}]*transition:`);
      expect(src, `${cls} must not gain a new transition declaration`).not.toMatch(styleRuleRegex);
    }
  });
});

test.describe('Payoff chart — live: transition is present, reduced-motion-safe, and snaps during interactive zoom', () => {
  test('`.data-path` and dart circles resolve a non-zero transition-duration on the real rendered chart', async ({ page }) => {
    await page.clock.install({ time: new Date(PRE_FREEZE_ISO) });
    await loginAsAdmin(page);
    await blockLiveTicks(page);
    await mockDerivativesChart(page);

    await page.goto(`/admin/derivatives?u=${UNDERLYING}`, { waitUntil: 'domcontentloaded' });
    const stack = page.locator('.payoff-svg-stack').first();
    await expect(stack).toBeVisible({ timeout: 20_000 });

    // The stub-curve → real-backend-curve swap (and any late-settling
    // instruments/holdings/quote fetch) can re-arm `.payoff-snap` once
    // more shortly after the SVG first mounts. Wait for `.payoff-snap`
    // to actually clear (never required to appear at all) before
    // sampling, rather than racing the initial settle window.
    await expect(stack).not.toHaveClass(/payoff-snap/, { timeout: 10_000 });

    const supportsDPath = await page.evaluate(() => CSS.supports('d', 'path("M0 0")'));
    console.log(`[transition-smooth] this browser supports animating SVG d: ${supportsDPath}`);

    const read = async (selector) => page.evaluate((sel) => {
      const el = document.querySelector(sel);
      if (!el) return null;
      const cs = getComputedStyle(el);
      return { property: cs.transitionProperty, duration: cs.transitionDuration };
    }, selector);

    const dataPath = await read('.payoff-svg .data-path');
    // `.payoff-dart-today` (the amber "today-curve" dart) is gated on the
    // `currentPnl` prop — confirmed, by grepping every caller in this
    // repo, that NO caller (this page included) currently wires it, so
    // it structurally never renders today. That's a pre-existing,
    // out-of-scope finding, not something this fix changes — the CSS
    // wiring for it is still covered by the source-level tests above.
    // Only assert presence for the two darts this page's real mocked
    // leg DOES render.
    const expiryDart = await read('.payoff-svg .payoff-dart-expiry');
    // `.payoff-dart-actual` depends on +page.svelte's own `candidatesDayPnl`
    // pipeline (a sum over "enabled" candidate rows with their own
    // expiry/holdings filtering) resolving non-null for this mocked leg —
    // that pipeline is independent of this fix and out of scope here, so
    // this dart is checked only when the page's own logic happens to
    // render it, never required.
    const actualDart = await read('.payoff-svg .payoff-dart-actual');

    expect(dataPath, '.data-path not found on the rendered chart').toBeTruthy();
    expect(expiryDart, '.payoff-dart-expiry not found on the rendered chart').toBeTruthy();

    const toCheck = [['data-path', dataPath], ['expiry-dart', expiryDart]];
    if (actualDart) toCheck.push(['actual-dart', actualDart]);
    else console.log('[transition-smooth] .payoff-dart-actual did not render for this mocked leg (dayPnl resolved null/0) — skipping, not required');

    if (supportsDPath) {
      // Chromium/Firefox: the @supports gate matched, so every one of
      // these resolves a real, non-zero transition.
      for (const [label, v] of toCheck) {
        expect(v.duration, `${label}: expected a non-zero transition-duration`).not.toBe('0s');
      }
    } else {
      // WebKit/Safari: @supports did not match, by design this entire
      // feature is inert — confirms the gate actually gates, not merely
      // that it's present in the source.
      for (const [label, v] of toCheck) {
        expect(v.duration, `${label}: expected NO transition in a browser without @supports(d:path) support`).toBe('0s');
      }
    }
  });

  test('prefers-reduced-motion: reduce resolves transition-duration back to 0s', async ({ page }) => {
    await page.clock.install({ time: new Date(PRE_FREEZE_ISO) });
    await loginAsAdmin(page);
    await blockLiveTicks(page);
    await mockDerivativesChart(page);
    await page.emulateMedia({ reducedMotion: 'reduce' });

    await page.goto(`/admin/derivatives?u=${UNDERLYING}`, { waitUntil: 'domcontentloaded' });
    const stack = page.locator('.payoff-svg-stack').first();
    await expect(stack).toBeVisible({ timeout: 20_000 });

    const duration = await page.evaluate(() => {
      const el = document.querySelector('.payoff-svg .data-path');
      return el ? getComputedStyle(el).transitionDuration : null;
    });
    expect(duration, 'expected 0s transition-duration under prefers-reduced-motion: reduce').toBe('0s');
  });

  test('an active wheel-zoom gesture applies `.payoff-snap` (transition: none) and releases it afterward', async ({ page }) => {
    await page.clock.install({ time: new Date(PRE_FREEZE_ISO) });
    await loginAsAdmin(page);
    await blockLiveTicks(page);
    await mockDerivativesChart(page);

    await page.goto(`/admin/derivatives?u=${UNDERLYING}`, { waitUntil: 'domcontentloaded' });
    const stack = page.locator('.payoff-svg-stack').first();
    await expect(stack).toBeVisible({ timeout: 20_000 });
    // Let the initial-mount snap window (and any stub→real-curve settle)
    // clear before dispatching the zoom gesture, so this test observes
    // the ZOOM's own snap, not a leftover one from page load.
    await expect(stack).not.toHaveClass(/payoff-snap/, { timeout: 10_000 });

    const supportsDPath = await page.evaluate(() => CSS.supports('d', 'path("M0 0")'));
    if (!supportsDPath) {
      test.skip(true, 'This browser does not support animating SVG d — the snap gate has nothing to guard here.');
      return;
    }

    const svg = page.locator('svg.payoff-svg').first();
    await svg.dispatchEvent('wheel', { deltaY: -500, clientX: 10, clientY: 10 });

    // Immediately after a domain-moving wheel event, `.payoff-snap` must
    // be present and the transition must resolve to 0s — the curve/dart
    // must snap together with the (never-animatable) grid/zero-line
    // during an active zoom, never visibly lag behind it.
    await expect(stack).toHaveClass(/payoff-snap/);
    const duringZoom = await page.evaluate(() => {
      const el = document.querySelector('.payoff-svg .data-path');
      return el ? getComputedStyle(el).transitionDuration : null;
    });
    expect(duringZoom, 'expected 0s transition-duration while .payoff-snap is active').toBe('0s');

    // After the snap window elapses, `.payoff-snap` is released and a
    // routine subsequent value update gets the smooth transition again.
    await expect(stack).not.toHaveClass(/payoff-snap/, { timeout: 5_000 });
    const afterZoom = await page.evaluate(() => {
      const el = document.querySelector('.payoff-svg .data-path');
      return el ? getComputedStyle(el).transitionDuration : null;
    });
    expect(afterZoom, 'expected the smooth transition restored once .payoff-snap clears').not.toBe('0s');
  });

  test('a live price update (the live spot moving against a stable curve) actually glides through intermediate frames, not an instant jump', async ({ page }) => {
    // This page's own initial-load fetch burst can trail up to ~16s
    // (confirmed via diagnostics); the settle-loop below budgets up to
    // 40s for it, so this test needs more than the file's default 60s.
    test.setTimeout(100_000);
    // Operator clarification (2026-12-01): "even when prices update...
    // instead of updating the chart abruptly" — the trigger to verify is
    // specifically a PRICE-DRIVEN redraw, not page load and not an
    // interactive zoom/pan. This test moves the mocked "live" spot
    // (`/api/quote/batch`'s ltp — the Tier-2 fallback this page's
    // `payoffSpot` resolution reads once SSE ticks are blocked, same
    // mechanism `derivatives_payoff_offchart_suppression.spec.js` uses)
    // against a COMPLETELY UNCHANGED `payoff` curve.
    //
    // Deliberately NOT reshaping the curve itself between polls: an
    // earlier version of this test shifted every curve point by a
    // constant and found the dart simply SNAPPED — correctly, it turned
    // out, not a bug. Tracing `yDomain`'s B2 hysteresis in
    // OptionsPayoff.svelte: `pad = max((hi-lo)*0.10, 100)` is pinned at
    // the 100-unit floor for this curve's span, so ANY constant shift
    // (either direction) pushes `rawHi`/`rawLo` past the current
    // `yDomain` bound and hits the "grow immediately" branch — which
    // `.payoff-snap`'s own `$effect` (watching `yDomain.lo`/`.hi`) is
    // SUPPOSED to catch, per the advisor-reviewed design: a y-axis
    // rescale must snap together with the (never-CSS-animatable)
    // zero-line/grid/σ-ticks that share the same scale, or the curve
    // would visibly drift relative to its own axis. Moving `spot` alone
    // re-interpolates `curveAtSpot.expiry_value` along the SAME,
    // unchanged curve (`interpAt(adjustedPayoff, spot, 'expiry_value')`)
    // — `yDomain` (computed purely from the curve's own point values)
    // never moves, so this is the clean "routine tick, same axis" case
    // that SHOULD glide.
    // `setFixedTime` (not `install`) — pins `Date.now()`/`new Date()` for
    // the leg's own not-yet-expired check, while leaving REAL timers
    // running. `install()`'s fake-timer implementation (it also replaces
    // `setTimeout`/`clearTimeout`) was confirmed, via a temporary debug
    // trace, to leave OptionsPayoff's own 350ms `.payoff-snap`-clearing
    // `setTimeout` never firing on this page (many other components'
    // timers compete on the same fake clock), permanently stuck snapping
    // from the initial-load settle and masking every later transition —
    // an artifact of this specific test technique, not a real defect.
    await page.clock.setFixedTime(new Date(PRE_FREEZE_ISO));
    await loginAsAdmin(page);
    await blockLiveTicks(page);

    const row = {
      tradingsymbol: SYM, symbol: SYM, account: ACCOUNT,
      quantity: 1, average_price: 100, last_price: 120,
      pnl: 0, realised: 0, unrealised: 777,
      overnight_quantity: 1, day_buy_quantity: 0, day_sell_quantity: 0,
      day_buy_value: 0, day_sell_value: 0,
    };
    await page.route('**/api/positions**', (route) => {
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(positionsBody([row])) });
    });
    await page.route('**/api/instruments**', (route) => {
      route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ cycle_date: '2026-06-01', count: 1, items: [{ s: SYM, e: 'MCX', t: 'CE', ls: 1, ts: 0.10, u: UNDERLYING, x: EXPIRY_ISO, k: 400 }] }),
      });
    });
    await page.route('**/api/holdings**', (route) => {
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ rows: [], summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null }) });
    });
    await page.route('**/api/watchlist**', (route) => {
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ watchlists: [], symbols: [] }) });
    });
    // Live spot mock — mutable via a plain closure variable so it can be
    // moved mid-test without unroute/reroute (that previously raced with
    // the page's own bursty initial-load fetch pattern — confirmed via
    // ad-hoc diagnostics that this page's quote/batch + strategy-
    // analytics calls fire in irregular, sometimes near-simultaneous
    // bursts, not a clean fixed 5s cadence — so this test no longer
    // depends on timing the swap against any assumed poll schedule at
    // all; it just waits for a NEW distinct cy value to show up,
    // whenever that genuinely happens).
    let liveLtp = SPOT;
    await page.route('**/api/quote/batch', async (route) => {
      let keys = [];
      try { keys = JSON.parse(route.request().postData() || '{}').keys || []; } catch { /* ignore */ }
      const items = keys.map((k) => {
        const [exchange, tradingsymbol] = String(k).split(':');
        return { exchange, tradingsymbol, ltp: liveLtp, close: SPOT };
      });
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items }) });
    });

    // Sloped, UNCHANGING curve (300→100, 500→300, 700→500) — the dart's
    // Y position is a real function of X, and `yDomain` (computed purely
    // from these fixed point values) never moves across the whole test,
    // so a spot move within [300,700] can never be mistaken for the
    // domain-rescale case `.payoff-snap` exists to catch.
    await page.route('**/api/options/strategy-analytics**', (route) => {
      route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({
          underlying: UNDERLYING, spot: SPOT, spot_prev_close: SPOT,
          spot_anchor_contract: `${UNDERLYING}_TEST_SPOT_ANCHOR`, spot_source: 'futures',
          legs: [{ symbol: SYM, qty: 1, strike: 400, opt_type: 'CE', greeks: { delta: 0.5, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 } }],
          payoff: [
            { spot: 300, today_value: 100, expiry_value: 100 },
            { spot: 500, today_value: 300, expiry_value: 300 },
            { spot: 700, today_value: 500, expiry_value: 500 },
          ],
          risk: { breakevens: [] }, breakevens: [],
          pnl_at_spot: 300, exp_pnl_at_spot: 300,
          dte: 8, iv: 0.3, aggregate_greeks: { delta: 1.0, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 },
        }),
      });
    });

    await page.goto(`/admin/derivatives?u=${UNDERLYING}`, { waitUntil: 'domcontentloaded' });
    const stack = page.locator('.payoff-svg-stack').first();
    await expect(stack).toBeVisible({ timeout: 20_000 });
    await expect(stack).not.toHaveClass(/payoff-snap/, { timeout: 10_000 });

    const expiryDartLocator = page.locator('.payoff-svg .payoff-dart-expiry').first();
    await expect(expiryDartLocator).toBeVisible({ timeout: 10_000 });

    const supportsCy = await page.evaluate(() => CSS.supports('cy', '0'));
    expect(supportsCy, 'cy must be CSS-animatable in this test browser for this check to be meaningful').toBe(true);

    // Confirm the dart is genuinely settled at the SPOT value before
    // introducing the price move. This page's own fetch pattern is
    // bursty right after mount, and that burst can resolve in STAGES a
    // couple of seconds apart (confirmed via diagnostics AND via this
    // test's own early, flaky runs — a single "two reads agree" check
    // caught a false-stable moment BETWEEN two still-incoming async
    // updates (confirmed via diagnostics: this page's own quote/batch +
    // strategy-analytics fetches can keep arriving in bursts up to ~16s
    // after navigation), which then landed on top of the intentional
    // spot move below and produced a second, unrelated `.payoff-snap`/
    // `cp-pulse` event. Requires a full run of 12 CONSECUTIVE agreeing
    // reads, 500ms apart (6s of genuine quiet across cy, the pulse class
    // AND `.payoff-snap` itself), not just one lucky pair.
    const readState = () => page.evaluate(() => {
      const el = document.querySelector('.payoff-svg .payoff-dart-expiry');
      const stack = document.querySelector('.payoff-svg-stack');
      const cls = stack?.className || '';
      return {
        cy: el?.getAttribute('cy') ?? null,
        pulsing: /cp-pulse-[ab]/.test(cls),
        snapping: /\bpayoff-snap\b/.test(cls),
      };
    });
    const QUIET_READS_NEEDED = 12;
    let stableRun = 0;
    let prev = await readState();
    for (let i = 0; i < 80 && stableRun < QUIET_READS_NEEDED; i++) {
      await page.waitForTimeout(500);
      const cur = await readState();
      if (cur.cy === prev.cy && !cur.pulsing && !prev.pulsing && !cur.snapping && !prev.snapping) stableRun += 1;
      else stableRun = 0;
      prev = cur;
    }
    expect(stableRun, 'chart never reached 6s of genuine quiet (cy + pulse/snap classes) before the price-update trigger').toBeGreaterThanOrEqual(QUIET_READS_NEEDED);
    const settledCy = prev.cy;

    // Move the live spot (the "price update") — small, in-range move
    // (500 → 560) so `spotX`/`curveAtSpot` recompute without the x-domain
    // B2 auto-repin kicking in (stays inside the pinned range's middle
    // 60% band) and WITHOUT touching the curve's own points at all.
    liveLtp = 560;

    // Start sampling immediately — long enough (20s) to comfortably
    // cover this page's observed irregular quote/batch cadence (a burst
    // within ~2s of some trigger, up to several seconds between bursts
    // in diagnostics), recording both the raw ATTRIBUTE (Svelte's own
    // target write) and the COMPUTED style (the live-interpolated,
    // actually-painted value) at ~40ms resolution, all inside one
    // page.evaluate so sampling isn't skewed by Node round-trip latency.
    const samples = await page.evaluate(async (baselineCy) => {
      const el = document.querySelector('.payoff-svg .payoff-dart-expiry');
      if (!el) return null;
      const out = [];
      const t0 = performance.now();
      while (performance.now() - t0 < 20000) {
        out.push({
          t: performance.now() - t0,
          attr: el.getAttribute('cy'),
          computed: getComputedStyle(el).cy,
          snapping: document.querySelector('.payoff-svg-stack')?.classList.contains('payoff-snap') ?? false,
          pulsing: /cp-pulse-[ab]/.test(document.querySelector('.payoff-svg-stack')?.className || ''),
        });
        // Stop early once we've observed a settled value different from
        // the baseline for a further 500ms — no need to burn the full
        // 20s once the transition has clearly completed.
        if (out.length > 15) {
          const recent = out.slice(-12);
          if (recent.every((s) => s.attr !== baselineCy && s.attr === recent[0].attr)) break;
        }
        await new Promise((r) => setTimeout(r, 40));
      }
      return out;
    }, settledCy);

    // Find the FIRST sample where the raw attribute differs from the
    // very first sample's attribute — the moment Svelte wrote the new
    // target cy value after the live spot move landed.
    expect(samples, 'sampling returned no data — .payoff-dart-expiry not found mid-test').toBeTruthy();
    console.log(`[transition-smooth] collected ${samples.length} samples; attr changes: ${
      new Set(samples.map((s) => s.attr)).size
    } distinct, computed changes: ${new Set(samples.map((s) => s.computed)).size} distinct, any snapping observed: ${
      samples.some((s) => s.snapping)
    }`);

    const _distinctAttrs = [];
    for (const s of samples) {
      if (!_distinctAttrs.length || _distinctAttrs[_distinctAttrs.length - 1].attr !== s.attr) {
        _distinctAttrs.push({ t: Math.round(s.t), attr: s.attr, snapping: s.snapping, pulsing: s.pulsing });
      }
    }
    console.log(`[transition-smooth] attr transitions: ${JSON.stringify(_distinctAttrs)}`);

    const initialAttr = samples[0].attr;
    const jumpIdx = samples.findIndex((s) => s.attr !== initialAttr);
    expect(jumpIdx, 'the live spot move never changed the dart — did not propagate to curveAtSpot').toBeGreaterThan(0);

    const finalAttr = samples[samples.length - 1].attr;
    expect(finalAttr, 'the attribute never settled on a different value').not.toBe(initialAttr);

    // `.payoff-snap` must NOT have been active during this change — this
    // is specifically the "curve unchanged, spot only" case the fix's
    // domain-rescale guard is not supposed to catch.
    const snappingDuringJump = samples.some((s) => s.t >= samples[jumpIdx].t && s.t < samples[jumpIdx].t + 400 && s.snapping);
    expect(snappingDuringJump, '.payoff-snap was active during this spot-only update — it should only guard domain-rescale events').toBe(false);

    // Look at the computed (live-interpolated) values in the ~400ms
    // window starting right at the attribute change. The abrupt-snap
    // defect this fix targets would show the computed value jump
    // straight from the old px value to the new one in a single sample;
    // a real smooth transition passes through several DISTINCT
    // intermediate computed values strictly between the two endpoints.
    const windowSamples = samples.filter((s) => s.t >= samples[jumpIdx].t && s.t < samples[jumpIdx].t + 600);
    const toPx = (v) => (v == null || v === '' ? null : parseFloat(String(v).replace('px', '')));
    const computedPx = windowSamples.map((s) => toPx(s.computed)).filter((v) => v != null && Number.isFinite(v));
    const startPx = computedPx[0];
    // Last valid numeric computed value in the TAIL of the full sample
    // set (not necessarily the literal final index, in case the very
    // last sample straddles a re-render with a transient empty style).
    const tailValidValues = samples.map((s) => toPx(s.computed)).filter((v) => v != null && Number.isFinite(v));
    const endPx = tailValidValues[tailValidValues.length - 1];
    const distinctInWindow = new Set(computedPx.map((v) => v.toFixed(2))).size;

    console.log(`[transition-smooth] jump window: ${JSON.stringify(computedPx)} (start=${startPx}, end=${endPx})`);

    expect(
      distinctInWindow,
      `expected several distinct intermediate computed cy values during the ~400ms after the price update (real smooth interpolation), got: ${JSON.stringify(computedPx)}`
    ).toBeGreaterThan(2);

    const strictlyBetween = computedPx.some((v) => {
      const lo = Math.min(startPx, endPx);
      const hi = Math.max(startPx, endPx);
      return v > lo + 0.5 && v < hi - 0.5;
    });
    expect(
      strictlyBetween,
      `expected at least one sampled computed cy value strictly between the pre- and post-update positions, got: ${JSON.stringify(computedPx)}`
    ).toBe(true);
  });
});
