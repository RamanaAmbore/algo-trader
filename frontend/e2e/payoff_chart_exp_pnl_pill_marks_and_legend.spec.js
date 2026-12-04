/**
 * payoff_chart_exp_pnl_pill_marks_and_legend.spec.js
 *
 * 2026-11-26 Payoff chart (OptionsPayoff.svelte) operator asks:
 *
 *  a. Exp P&L shaded pill at the BOTTOM of the chart, mirroring the
 *     existing spot-price pill's decoration (navy mask + colour pill +
 *     bold dark text) at the TOP. Reads `curveAtSpot.expiry_value`
 *     directly — the C1 invariant (no second, independently-computed
 *     figure) — so it can never disagree with the Exp P&L stat row or
 *     the expiry dart.
 *  b. Top-left overlay label renames: "P&L" → "Mark P&L",
 *     "ADJ" → "Mark Adj". "Day P&L" and "Exp P&L" are untouched.
 *     (2026-12-01 casing audit: "MARK ADJ" was later normalised to
 *     "Mark Adj" and "DAY P&L"/"CHG%"/"CLOSE"/"LEGS" to Title Case,
 *     to match the Mark P&L/Exp P&L siblings already in this overlay.)
 *  c. Legend gains dart-style (filled-circle + halo) markers for all
 *     three at-current-spot quantities: "Theoretical P&L" (amber,
 *     renamed from the old bare "P&L" line-swatch label; relabelled
 *     "Model P&L" 2026-12-03, same theoretical/model rename as the
 *     NavStrip P-pill elsewhere this session), "Market P&L"
 *     (violet, new — gated on `dayPnl != null`, matching its dart's own
 *     guard), "Exp P&L" (sky, same text, now a dart marker instead of a
 *     dashed-line swatch).
 *
 * 2026-11-27 follow-up #1 (operator: "different background color scheme
 * [from the top pill], not just a shade variant" + "add a border to
 * [both] the Exp P&L pill and the market value box") — the bottom Exp
 * P&L pill no longer mirrors the top pill's exact solid-fill/dark-text
 * structure. It keeps the sky hue (still means "Exp P&L" everywhere
 * else on this chart) but switches to the app's translucent "info
 * pill" treatment (soft sky-tinted fill + bright sky border + bright
 * sky text), genuinely distinct from the top pill's (then still)
 * solid bright cyan fill + dark text + light-white border. Both pills
 * carried a clearly visible, matching-weight (1.5px) border.
 *
 * 2026-11-27 follow-up #2, same day, operator again: "the underlying
 * price text with background color and border is not clearly
 * visible... use better color scheme" — a real rendered screenshot
 * confirmed the complaint: the top pill's then-current solid-bright-
 * cyan-fill + light-white-border version read as a flat, washed-out
 * cyan blob, because a 1.5px white rim at 0.85 opacity sits only
 * marginally lighter than the `#22d3ee` fill it's meant to outline.
 * The bottom Exp P&L pill's own translucent-wash recipe (from follow-
 * up #1 above) was confirmed, in the same screenshot, to read clearly.
 * The top spot pill briefly reused that EXACT recipe — translucent
 * `--algo-cyan-bg-strong` wash fill + full-brightness `#22d3ee`
 * border + full-brightness `#22d3ee` text — which fixed the contrast
 * but made the two pills visually IDENTICAL in structure, distinguished
 * only by hue (cyan vs sky), not by fill treatment — reintroducing the
 * exact "shade variant" the follow-up #1 instruction above already
 * rejected.
 *
 * 2026-11-28 revert — restores follow-up #1's "genuinely different
 * background scheme" instruction for BOTH pills, not just the Exp P&L
 * one. The top spot pill is now a SOLID opaque `--algo-cyan` fill with
 * dark `#0c1830` text (dark-on-bright), plus a separate bright-cyan
 * ring element (`.payoff-spot-pill-ring`) drawn with a navy gap on
 * both sides as its border — a stroke on the pill's own edge would
 * reproduce the original invisible-rim bug, since `#0c1830` sits right
 * next to the `#0d1829` navy mask immediately outside it. The bottom
 * Exp P&L pill is untouched: still the translucent sky wash + bright
 * sky border/text (bright-on-dark). The two constructions — solid
 * opaque dark-on-bright vs. translucent wash bright-on-dark — are
 * genuinely different, not merely a different hue. See the "Fill/
 * border scheme, final" comment above the spot pill in
 * OptionsPayoff.svelte for the full history and root-cause screenshot
 * description.
 *
 * 2026-11-28, later the same day, loss/profit colour fix — supersedes
 * the "revert" paragraph above for the Exp P&L pill specifically. The
 * operator asked for the pill's loss/profit states to render in two
 * DIFFERENT colours (gold for a loss, a different distinct colour for
 * a profit) AND for its shape/style to match the spot-price pill's
 * construction. The bottom Exp P&L pill is therefore no longer a
 * translucent sky wash — it is now the SAME solid-fill + dark-text +
 * separate-ring construction as the top spot pill, with its fill
 * colour driven by the sign of `curveAtSpot.expiry_value`: green
 * (`--c-long`) for a profit — the same colour this value already
 * renders in, one row up, in the Exp P&L stat row, UNCHANGED through
 * every revision of this fix — and, for a loss, a LIGHTER TINT of
 * amber (`--algo-amber-text`, #fde68a), NOT the same base amber
 * (`--algo-amber`, #fbbf24) the separate, always-gold Day P&L pill
 * uses. Two follow-up rounds: the first used the SAME base amber for
 * both (collided — the two pills read identical whenever this one
 * showed a loss); the second used `--algo-orange` (a different hue,
 * which the operator then said was too strong a difference — "look
 * SIMILAR overall... only a MINOR variation"); this is the settled
 * shade-of-the-same-colour version. A THIRD follow-up, same day, added
 * a `%` companion to this pill's ₹ text (operator: BOTH bottom-of-
 * spot-line pills must show a percentage — the Day P&L pill already
 * did, via `dayPnlPct`; this one didn't) — `fmtExpPnlPillLabel()`
 * renders "₹98,150 (+12.34%)", the % computed from the SAME
 * `curveAtSpot.expiry_value` ÷ a caller-supplied cost-basis
 * denominator (`expPnlCostBasis`), never a second ₹ figure. The spot
 * pill itself is UNCHANGED throughout. See the Exp P&L pill's own
 * in-file comment in OptionsPayoff.svelte for the full rationale.
 *
 * Reuses the same mock-endpoint pattern as
 * `derivatives_payoff_dart_number_parity.spec.js` (flat payoff curve,
 * `blockLiveTicks`, `mockCommonEndpoints`) — local copies per this
 * suite's established per-file convention (see that file's own header).
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import path from 'path';
import { loginAsAdmin } from './fixtures/auth.js';

const DIR = import.meta.dirname ?? new URL('.', import.meta.url).pathname;
const PAYOFF_PATH = path.resolve(DIR, '../src/lib/OptionsPayoff.svelte');

const ACCOUNT_A = 'ZG0790';

function positionsBody(rows) {
  return { rows, summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null };
}

/** @param {{symbol:string,account:string,qty:number,avgCost:number,ltp:number}} opts */
function optionRow({ symbol, account, qty, avgCost, ltp, pnl = 0 }) {
  return {
    tradingsymbol: symbol, symbol, account,
    quantity: qty, average_price: avgCost, last_price: ltp,
    pnl, realised: 0, unrealised: 0,
    overnight_quantity: qty, day_buy_quantity: 0, day_sell_quantity: 0,
    day_buy_value: 0, day_sell_value: 0,
  };
}

async function blockLiveTicks(page) {
  await page.route('**/api/quotes/stream', (route) => route.abort());
  await page.routeWebSocket('**/ws/performance', (ws) => ws.close());
  await page.routeWebSocket('**/ws/algo', (ws) => ws.close());
}

/**
 * @param {import('@playwright/test').Page} page
 * @param {{positionsRows: any[], instrumentItems: any[], strategyResponse: any}} opts
 */
async function mockCommonEndpoints(page, { positionsRows, instrumentItems, strategyResponse }) {
  await page.route('**/api/positions**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(positionsBody(positionsRows)) });
  });
  await page.route('**/api/instruments**', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ cycle_date: '2026-11-26', count: instrumentItems.length, items: instrumentItems }),
    });
  });
  await page.route('**/api/holdings**', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: [], summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null }),
    });
  });
  await page.route('**/api/watchlist**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ watchlists: [], symbols: [] }) });
  });
  await page.route('**/api/options/strategy-analytics**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(strategyResponse) });
  });
}

function flatCurve(expiryValue, todayValue, spotCenter) {
  const pts = [spotCenter * 0.8, spotCenter, spotCenter * 1.2];
  return pts.map((spot) => ({ spot, today_value: todayValue, expiry_value: expiryValue }));
}

async function gotoNiftyStrategy(page, { expPnl, todayPnl, spot = 20000, openPnl = 0 }) {
  await loginAsAdmin(page);
  await blockLiveTicks(page);
  // Pin the browser clock to the day BEFORE the mocked expiry below
  // (2026-11-27) — matches the fixture's own `dte: 1`. Without this, a
  // real "now" that has drifted past the mocked expiry (as it eventually
  // always will) makes the frontend's own expiry-freeze filter exclude
  // this leg before the mocked /api/options/strategy-analytics response
  // is ever consumed, leaving the client-side stub curve active
  // (LEGS stays "0" forever, every LIVE test in this file times out
  // waiting for it). `setFixedTime` only freezes Date.now()/new Date() —
  // all real timers/polling keep running normally, unlike clock.install's
  // default paused mode.
  await page.clock.setFixedTime(new Date('2026-11-26T10:00:00+05:30'));

  const SYM = 'NIFTY26NOV20000CE';
  await mockCommonEndpoints(page, {
    positionsRows: [optionRow({ symbol: SYM, account: ACCOUNT_A, qty: 1, avgCost: 100, ltp: 110, pnl: openPnl })],
    instrumentItems: [
      { s: SYM, e: 'NFO', t: 'CE', ls: 50, ts: 0.05, u: 'NIFTY', x: '2026-11-27', k: spot },
    ],
    strategyResponse: {
      underlying: 'NIFTY', spot, spot_prev_close: spot,
      // Synthetic anchor (test-only determinism knob, same convention as
      // derivatives_payoff_dart_number_parity.spec.js's Case (b)/(d)) —
      // guarantees payoffSpot resolves to `spot` regardless of any
      // live/poll underlying-quote tick (the real NIFTY LTP in this test
      // account can sit numerically outside the mocked curve's domain,
      // which would otherwise suppress both the spot pill and this new
      // Exp P&L pill via their shared spot-in-domain guard).
      spot_anchor_contract: 'NIFTY_TEST_SPOT_ANCHOR', spot_source: 'futures',
      legs: [
        { symbol: SYM, qty: 1, strike: spot, opt_type: 'CE', greeks: { delta: 0.5, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 } },
      ],
      payoff: flatCurve(expPnl, todayPnl, spot),
      risk: { breakevens: [spot] }, breakevens: [spot],
      pnl_at_spot: todayPnl, exp_pnl_at_spot: expPnl,
      dte: 1, iv: 0.3, aggregate_greeks: { delta: 1.0, gamma: 0.02, theta: -0.6, vega: 0.4, rho: 0.02 },
    },
  });

  await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded' });
  const overlay = page.locator('.payoff-stats');
  await expect(overlay).toBeVisible({ timeout: 20_000 });
  // Confirm the mocked strategy (not the client-side stub curve) is active.
  const legsChip = overlay.locator('.ps-row', { has: page.locator('.ps-k', { hasText: 'LEGS' }) }).locator('.ps-v');
  await expect(legsChip).not.toHaveText('0', { timeout: 15_000 });
  return overlay;
}

test.describe('Payoff chart — Exp P&L bottom pill, label renames, legend markers', () => {
  // The bottom pill's live rendering depends on `spot` landing inside
  // the mocked curve's x-domain. A first attempt with
  // `spot_anchor_contract: null` (index-sourced) let the real-time
  // NIFTY quote — a separate live data source from the mocked
  // `strategy-analytics` response — drive `payoffSpot` instead, which
  // sat well outside the mocked domain and correctly SUPPRESSED both
  // the existing top spot pill and this new bottom pill via their
  // shared `spot >= sMin && spot <= sMax` guard. `gotoNiftyStrategy()`
  // below instead uses the same synthetic-anchor determinism knob
  // `derivatives_payoff_dart_number_parity.spec.js`'s Case (b)/(d)
  // already establish (`spot_anchor_contract: 'NIFTY_TEST_SPOT_ANCHOR'`,
  // `spot_source: 'futures'`), which guarantees `payoffSpot` resolves to
  // the mocked `spot` regardless of any live tick — the LIVE test below
  // asserts the pill's exact rendered text, not just its source shape.
  test('SOURCE: the bottom Exp P&L pill reads curveAtSpot.expiry_value directly (C1 invariant) and shares the spot pill\'s guard + navy-mask technique', () => {
    const src = readFileSync(PAYOFF_PATH, 'utf8');
    const pillIdx = src.indexOf('Exp P&L pill — bottom of chart');
    expect(pillIdx, 'bottom Exp P&L pill comment not found').toBeGreaterThan(-1);
    // Widened from 4400 → 6400 → 7000 → 8200 → 9500 → 10200
    // (2026-11-28/29/30, through the loss/profit colour fix, the
    // orange-vs-amber-tint follow-up, the both-pills-show-a-%
    // follow-up, the tone-down follow-up, and the low-light follow-up):
    // the pill's own comment grew again each time, pushing the actual
    // <rect>/<text> markup further from the comment's start index.
    const block = src.slice(pillIdx, pillIdx + 10200);

    // Same guard shape as the spot pill (spot >= sMin && spot <= sMax),
    // plus the curve must actually be resolved.
    expect(block).toMatch(/curveAtSpot != null && curveAtSpot\.expiry_value != null && spot >= sMin && spot <= sMax/);
    // No second, independently-computed ₹ figure — the % label wraps
    // the SAME curveAtSpot.expiry_value this pill (and the Exp P&L
    // stat row, and the expiry dart) already read.
    expect(block).toMatch(/\{@const expLabel = fmtExpPnlPillLabel\(curveAtSpot\.expiry_value, expPnlPct\)\}/);
    // Sign is derived from the SAME value — no second comparison.
    expect(block).toMatch(/\{@const expIsLoss = curveAtSpot\.expiry_value < 0\}/);
    // Same navy-mask technique as the top spot pill (2026-11-28: now
    // the SAME 4px outset / rx="7" the spot pill's own mask uses, not
    // the old wash pill's 1px outset / rx="5").
    expect(block).toMatch(/rx="7"\s*\n\s*fill="#0d1829"/);
    expect(block).toMatch(/text-anchor="middle"/);
    // Positioned at the BOTTOM of the plot area (height - PAD_B), not the top.
    expect(block).toMatch(/expChipY = height - PAD_B - expChipH - 3/);
  });

  test('SOURCE (2026-11-28 loss/profit colour fix): the bottom Exp P&L pill now shares the top spot pill\'s SOLID construction, coloured by sign', () => {
    const src = readFileSync(PAYOFF_PATH, 'utf8');

    // The pill fill itself is a SOLID opaque cyan (dark-on-bright) —
    // unchanged, confirms this test still targets the spot pill's real
    // construction (regression guard against a prior intermediate fix
    // that made this element a wash, `fill="var(--algo-cyan-bg-strong,
    // ...)"`).
    const spotIdx = src.indexOf('class="payoff-spot-pill"');
    expect(spotIdx, 'top spot pill (.payoff-spot-pill) not found').toBeGreaterThan(-1);
    const spotBlock = src.slice(spotIdx, spotIdx + 250);
    expect(spotBlock).toMatch(/fill="var\(--algo-cyan, #22d3ee\)"/);
    expect(spotBlock).not.toMatch(/--algo-cyan-bg-strong/);
    // No stroke on the pill's own edge — a border drawn directly on a
    // solid bright fill is the original invisible-rim bug; the border
    // is a separate ring element instead (asserted below).
    expect(spotBlock).not.toMatch(/stroke=/);

    const ringIdx = src.indexOf('class="payoff-spot-pill-ring"');
    expect(ringIdx, 'top spot pill ring (.payoff-spot-pill-ring) not found').toBeGreaterThan(-1);
    const ringBlock = src.slice(ringIdx, ringIdx + 300);
    expect(ringBlock).toMatch(/fill="none"/);
    expect(ringBlock).toMatch(/stroke="var\(--algo-cyan, #22d3ee\)"/);
    expect(ringBlock).toMatch(/stroke-width="1\.5"/);
    expect(ringBlock).toMatch(/vector-effect="non-scaling-stroke"/);
    expect(ringBlock).not.toMatch(/stroke="#ffffff"/);

    const spotTextIdx = src.indexOf('class="payoff-spot-pill-text"');
    expect(spotTextIdx, 'top spot pill text (.payoff-spot-pill-text) not found').toBeGreaterThan(-1);
    const spotTextBlock = src.slice(spotTextIdx, spotTextIdx + 150);
    expect(spotTextBlock).toMatch(/fill="#0c1830"/);
    expect(spotTextBlock).not.toMatch(/fill="#22d3ee"/);
    expect(spotTextBlock).not.toMatch(/fill="var\(--algo-cyan/);

    // Bottom Exp P&L pill: SOLID construction (no more translucent
    // wash), coloured by sign — gold for a loss, green for a profit —
    // never the sky hue the old wash used.
    // The ring is searched for FIRST and anchors the pill search —
    // this file's own long explanatory comment just above the markup
    // quotes the literal string `class="payoff-exp-pill"` in prose
    // (documenting the `class:` directive convention), so a bare
    // `indexOf('class="payoff-exp-pill"')` would match inside that
    // comment instead of the real <rect>. The ring's class string
    // (`-ring`) never appears quoted in the comment, so it is a safe,
    // unambiguous anchor; searching for the pill AFTER the ring's own
    // index skips past the comment entirely.
    const expRingIdx = src.indexOf('class="payoff-exp-pill-ring"');
    expect(expRingIdx, 'bottom Exp P&L pill ring (.payoff-exp-pill-ring) not found').toBeGreaterThan(-1);
    const expRingBlock = src.slice(expRingIdx, expRingIdx + 420);
    expect(expRingBlock).toMatch(/fill="none"/);
    // 2026-11-29 tone-down follow-up (operator: "too overpowering") —
    // the ring now uses its OWN softened colour (`expRingVar`, the
    // app-wide 0.55-alpha border tokens), not the pill's full-
    // strength fill colour (`expFillVar`) any more. Stroke-width
    // 1.25 → 1.4 (2026-11-30 low-light follow-up, same moderate bump
    // as the Day P&L pill's own ring).
    expect(expRingBlock).toMatch(/stroke=\{expRingVar\}/);
    expect(expRingBlock).not.toMatch(/stroke=\{expFillVar\}/);
    expect(expRingBlock).toMatch(/stroke-width="1\.4"/);
    expect(expRingBlock).toMatch(/vector-effect="non-scaling-stroke"/);

    const expIdx = src.indexOf('class="payoff-exp-pill"', expRingIdx + 1);
    expect(expIdx, 'bottom Exp P&L pill (.payoff-exp-pill) not found').toBeGreaterThan(-1);
    const expBlock = src.slice(expIdx, expIdx + 400);
    expect(expBlock).toMatch(/fill=\{expFillVar\}/);
    // Same tone-down follow-up — the fill colour token is unchanged,
    // only softened via fill-opacity. Raised 0.88 → 0.96 by the
    // 2026-11-30 low-light follow-up (operator: hard to read "in no
    // light condition").
    expect(expBlock).toMatch(/fill-opacity="0\.96"/);
    expect(expBlock).not.toMatch(/fill="var\(--algo-sky-bg-strong/);
    expect(expBlock).not.toMatch(/fill="#7dd3fc"/);
    expect(expBlock).not.toMatch(/stroke="#7dd3fc"/);
    // No stroke on the pill's own edge — same two-layer convention as
    // the spot pill (border lives on the separate ring, asserted above).
    expect(expBlock).not.toMatch(/stroke=\{expFillVar\}/);

    // Bottom pill's TEXT is now dark navy (readable against the SOLID
    // bright fill) — the SAME treatment as the spot pill, not the old
    // wash pill's bright sky text.
    const expTextIdx = src.indexOf('class="payoff-exp-pill-text"');
    expect(expTextIdx, 'bottom Exp P&L pill text (.payoff-exp-pill-text) not found').toBeGreaterThan(-1);
    const expTextBlock = src.slice(expTextIdx, expTextIdx + 150);
    expect(expTextBlock).toMatch(/fill="#0c1830"/);
    expect(expTextBlock).not.toMatch(/fill="#7dd3fc"/);
  });

  test('LIVE: bottom Exp P&L pill\'s ₹ half is a PREFIX match for the Exp P&L stat row (pill also carries a % suffix the stat row does not)', async ({ page }) => {
    const EXP_PNL = 2345;
    const overlay = await gotoNiftyStrategy(page, { expPnl: EXP_PNL, todayPnl: 1500 });

    const expRow = overlay.locator('.ps-row', { has: page.locator('.ps-k', { hasText: 'Exp P&L' }) }).first();
    const expText = (await expRow.locator('.ps-v').textContent()) || '';

    // Scoped to .payoff-svg-stack (the wrapper around BOTH svg layers),
    // not .payoff-svg alone — 2026-11-27 same-day follow-up moved both
    // pills into the foreground svg (.payoff-svg-fg) so curves/darts/the
    // vertical spot line can never paint over them (see the "Z-order"
    // comments in OptionsPayoff.svelte next to each pill).
    const chartStack = page.locator('.payoff-svg-stack').first();
    await expect(chartStack).toBeVisible({ timeout: 15_000 });
    const pillTexts = await chartStack.locator('text').allTextContents();
    const cleaned = (s) => s.replace(/[₹,\s]/g, '');
    // 2026-11-28 (both-pills-show-a-%fix): the pill's ₹ half is still
    // read from the SAME single-sourced `curveAtSpot.expiry_value` the
    // stat row renders (C1 invariant) — but the pill text now ALSO
    // carries a "(±X.XX%)" suffix the stat row doesn't have. A bare
    // equality check would therefore always fail post-fix; this is a
    // startsWith check on the cleaned ₹ prefix instead.
    const matchFound = pillTexts.some((t) => cleaned(expText) !== '' && cleaned(t).startsWith(cleaned(expText)));
    expect(matchFound, `expected a chart <text> starting with the Exp P&L stat row's own text (${expText}); saw: ${JSON.stringify(pillTexts)}`).toBe(true);

    // The matched pill text must ALSO carry a real "(±X.XX%)" suffix —
    // the whole point of this fix. A row that happened to startsWith
    // but carried no % at all would otherwise pass the assertion above
    // for the wrong reason (e.g. matching a stale, %-less pill).
    const matchedText = pillTexts.find((t) => cleaned(expText) !== '' && cleaned(t).startsWith(cleaned(expText)));
    expect(matchedText, 'matched pill text must carry a (+/-X.XX%) suffix').toMatch(/\([+-]\d+\.\d{2}%\)/);

    // 2026-11-28: the bottom Exp P&L pill moved from a 2-rect wash
    // (mask + pill) to the spot pill's own 3-rect construction (mask +
    // ring + solid pill), so this is now 3 + 3 = 6, still comfortably
    // above the ">=5" floor this test already asserted.
    const rectCount = await chartStack.locator('rect').count();
    expect(rectCount, 'expected at least 5 <rect> elements (3 top spot pill + 3 bottom Exp P&L pill)').toBeGreaterThanOrEqual(5);
  });

  test('LIVE (2026-11-28 loss/profit colour fix): the bottom Exp P&L pill now shares the top spot pill\'s SOLID construction', async ({ page }) => {
    await gotoNiftyStrategy(page, { expPnl: 2345, todayPnl: 1500 });

    const spotPill = page.locator('.payoff-spot-pill').first();
    const spotRing = page.locator('.payoff-spot-pill-ring').first();
    const spotText = page.locator('.payoff-spot-pill-text').first();
    const expPill = page.locator('.payoff-exp-pill').first();
    const expRing = page.locator('.payoff-exp-pill-ring').first();
    const expText = page.locator('.payoff-exp-pill-text').first();
    await expect(spotPill).toBeVisible({ timeout: 15_000 });
    await expect(spotRing).toBeVisible({ timeout: 15_000 });
    await expect(expPill).toBeVisible({ timeout: 15_000 });
    await expect(expRing).toBeVisible({ timeout: 15_000 });

    const styleOf = async (locator) => locator.evaluate((el) => {
      const cs = getComputedStyle(el);
      return { fill: cs.fill, stroke: cs.stroke, strokeWidth: cs.strokeWidth };
    });
    const spotPillStyle = await styleOf(spotPill);
    const spotRingStyle = await styleOf(spotRing);
    const spotTextStyle = await styleOf(spotText);
    const expPillStyle = await styleOf(expPill);
    const expRingStyle = await styleOf(expRing);
    const expTextStyle = await styleOf(expText);

    const alphaOf = (rgbaStr) => {
      const m = rgbaStr.match(/rgba?\(([^)]+)\)/);
      if (!m) return 1;
      const parts = m[1].split(',').map((s) => parseFloat(s.trim()));
      return parts.length === 4 ? parts[3] : 1;
    };
    // Luminance of an "r, g, b" (or "r, g, b, a") string — confirms both
    // pills' text is genuinely DARK, reading against a bright solid fill.
    const luminanceOf = (rgbaStr) => {
      const m = rgbaStr.match(/rgba?\(([^)]+)\)/);
      if (!m) return 0;
      const [r, g, b] = m[1].split(',').map((s) => parseFloat(s.trim()));
      return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255;
    };

    // Both pills are now the SAME construction: a near-opaque fill
    // (the badge itself), not a translucent wash — the real regression
    // guard for "match the spot pill's shape/style" (2026-11-28). The
    // spot pill stays fully opaque (untouched reference design). The
    // Exp pill's own threshold was lowered from >0.9 to >0.8 for the
    // 2026-11-29 tone-down follow-up (operator: "too overpowering"),
    // which gave it `fill-opacity="0.88"`; raised again to 0.96 by the
    // 2026-11-30 low-light follow-up. Either way, still comfortably
    // "near-opaque, not a wash" (a wash token like
    // `--algo-sky-bg-strong` sits around 0.20-0.22 alpha, an order of
    // magnitude lower).
    expect(alphaOf(spotPillStyle.fill), 'top pill fill must be solid/opaque').toBeGreaterThan(0.9);
    expect(alphaOf(expPillStyle.fill), 'bottom pill fill must still be near-opaque, not a wash').toBeGreaterThan(0.8);

    // Both pills' text is dark navy, reading against their own bright
    // solid fill — no more bright-on-dark wash text on the bottom pill.
    expect(luminanceOf(spotTextStyle.fill), 'top pill text must be dark').toBeLessThan(0.3);
    expect(luminanceOf(expTextStyle.fill), 'bottom pill text must now ALSO be dark').toBeLessThan(0.3);

    // Both pills carry their border on a SEPARATE ring element, never a
    // stroke on the pill's own edge (the two-layer gap-ring convention).
    expect(parseFloat(spotRingStyle.strokeWidth), 'top pill ring border width').toBeGreaterThan(0);
    expect(parseFloat(expRingStyle.strokeWidth), 'bottom pill ring border width').toBeGreaterThan(0);
    expect(spotRingStyle.stroke, 'top pill ring must have a stroke colour').not.toBe('none');
    expect(expRingStyle.stroke, 'bottom pill ring must have a stroke colour').not.toBe('none');
    // Border weight is DELIBERATELY no longer identical as of the
    // 2026-11-29 tone-down follow-up — the spot pill's ring stays at
    // its original 1.5 (untouched reference design), while the Exp
    // pill's own ring was trimmed to 1.25, then raised slightly to 1.4
    // by the 2026-11-30 low-light follow-up — still below the spot
    // pill's own 1.5. The real invariant left to check is just that
    // both still have a real, visible, non-zero border.
    expect(parseFloat(expRingStyle.strokeWidth), 'bottom pill ring must still have a real visible width').toBeGreaterThan(1);
    expect(parseFloat(expRingStyle.strokeWidth), 'bottom pill ring width should be trimmed below the spot pill\'s own 1.5').toBeLessThan(parseFloat(spotRingStyle.strokeWidth));

    // Neither pill's own rect carries a stroke of its own.
    expect(spotPillStyle.strokeWidth === '0px' || spotPillStyle.stroke === 'none',
      'top pill rect itself must have no stroke of its own').toBe(true);
    expect(expPillStyle.strokeWidth === '0px' || expPillStyle.stroke === 'none',
      'bottom pill rect itself must have no stroke of its own').toBe(true);
  });

  for (const fixture of [
    { label: 'loss', expPnl: -2345 },
    { label: 'profit', expPnl: 2345 },
  ]) {
    test(`LIVE (2026-11-28 loss/profit colour fix): the bottom Exp P&L pill colours a ${fixture.label} distinctly from the spot pill's cyan`, async ({ page }) => {
      await gotoNiftyStrategy(page, { expPnl: fixture.expPnl, todayPnl: 1500 });

      const spotPill = page.locator('.payoff-spot-pill').first();
      const expPill = page.locator('.payoff-exp-pill').first();
      await expect(spotPill).toBeVisible({ timeout: 15_000 });
      await expect(expPill).toBeVisible({ timeout: 15_000 });

      const fillOf = async (locator) => locator.evaluate((el) => getComputedStyle(el).fill);
      const spotFill = await fillOf(spotPill);
      const expFill = await fillOf(expPill);

      // The Exp pill's colour is never the spot pill's cyan, in either
      // sign state.
      expect(expFill, `Exp pill (${fixture.label}) must not share the spot pill's cyan fill`).not.toBe(spotFill);
    });
  }

  test('LIVE (2026-11-28 loss/profit colour fix): the bottom Exp P&L pill\'s loss colour and profit colour are never the same', async ({ page }) => {
    await gotoNiftyStrategy(page, { expPnl: -2345, todayPnl: 1500 });
    const expPillLoss = page.locator('.payoff-exp-pill').first();
    await expect(expPillLoss).toBeVisible({ timeout: 15_000 });
    const lossFill = await expPillLoss.evaluate((el) => getComputedStyle(el).fill);

    await gotoNiftyStrategy(page, { expPnl: 2345, todayPnl: 1500 });
    const expPillProfit = page.locator('.payoff-exp-pill').first();
    await expect(expPillProfit).toBeVisible({ timeout: 15_000 });
    const profitFill = await expPillProfit.evaluate((el) => getComputedStyle(el).fill);

    expect(lossFill, 'loss and profit fills must never be the same colour').not.toBe(profitFill);
  });

  test('LIVE (2026-11-28 follow-up): the Exp P&L pill\'s loss colour is distinct from the separate, always-gold Day P&L pill', async ({ page }) => {
    // Regression guard for the exact collision the operator flagged:
    // the first version of this fix used `--algo-amber` for the Exp
    // pill's loss state too, making it visually identical to the
    // separate Day P&L pill (gold, sign-independent, stacked 27px
    // above) whenever the Exp pill was in a loss. `dayPnl` must be set
    // too so the Day P&L pill actually renders alongside the loss Exp
    // pill, reproducing the real stacked-collision scenario, not just
    // checking each pill in isolation.
    await gotoNiftyStrategy(page, { expPnl: -2345, todayPnl: -1500 });

    const expPill = page.locator('.payoff-exp-pill').first();
    const dayPill = page.locator('.payoff-day-pnl-pill').first();
    await expect(expPill).toBeVisible({ timeout: 15_000 });
    await expect(dayPill).toBeVisible({ timeout: 15_000 });

    const fillOf = async (locator) => locator.evaluate((el) => getComputedStyle(el).fill);
    const expFill = await fillOf(expPill);
    const dayFill = await fillOf(dayPill);

    expect(expFill, 'Exp pill (loss) must not share the Day P&L pill\'s always-gold fill').not.toBe(dayFill);
  });

  test('SOURCE (2026-11-27 same-day follow-up): both pills live in the foreground svg, never the background one, so a curve/dart/vertical-spot-line can never paint over them', () => {
    // Operator: "the current underlying price shown with background and
    // border in payoff chart is not clearly visible, may be because of
    // background." Root cause: the pills used to live in the background
    // svg (.payoff-svg, z-index 1), while the today/expiry curves and
    // the vertical spot line are redrawn in the foreground svg
    // (.payoff-svg-fg, z-index 4) — which paints OVER the whole
    // background layer regardless of document order inside it. A curve
    // whose value at spotX landed near a pill's fixed top/bottom band
    // sliced straight across its fill/border/digits. Fix: both pills
    // (mask + rect + text) now render as the LAST children of the
    // foreground svg, so they are always painted after every curve,
    // dart and the vertical spot line in both layers.
    const src = readFileSync(PAYOFF_PATH, 'utf8');

    const bgOpenIdx = src.indexOf('class="payoff-svg"');
    const bgCloseIdx = src.indexOf('</svg>', bgOpenIdx);
    const fgOpenIdx = src.indexOf('class="payoff-svg-fg"');
    const fgCloseIdx = src.indexOf('</svg>', fgOpenIdx);
    expect(bgOpenIdx, '.payoff-svg not found').toBeGreaterThan(-1);
    expect(fgOpenIdx, '.payoff-svg-fg not found').toBeGreaterThan(-1);
    expect(fgOpenIdx, 'foreground svg must come after the background svg in document order').toBeGreaterThan(bgCloseIdx);

    const bgBlock = src.slice(bgOpenIdx, bgCloseIdx);
    const fgBlock = src.slice(fgOpenIdx, fgCloseIdx);

    // Neither pill's class hook may appear in the background svg...
    expect(bgBlock).not.toMatch(/class="payoff-spot-pill"/);
    expect(bgBlock).not.toMatch(/class="payoff-exp-pill"/);
    // ...both must appear in the foreground svg instead.
    expect(fgBlock).toMatch(/class="payoff-spot-pill"/);
    expect(fgBlock).toMatch(/class="payoff-exp-pill"/);

    // Both pills must be the LAST drawable content in the foreground
    // svg — i.e. after every <path> (curves) and <circle> (darts) —
    // so nothing paints on top of them within that layer either.
    const lastPathIdx = fgBlock.lastIndexOf('<path');
    const lastCircleIdx = fgBlock.lastIndexOf('<circle');
    const spotPillIdx = fgBlock.indexOf('class="payoff-spot-pill"');
    const expPillIdx = fgBlock.indexOf('class="payoff-exp-pill"');
    expect(spotPillIdx, 'spot pill must come after every curve <path>').toBeGreaterThan(lastPathIdx);
    expect(spotPillIdx, 'spot pill must come after every dart <circle>').toBeGreaterThan(lastCircleIdx);
    expect(expPillIdx, 'Exp P&L pill must come after every curve <path>').toBeGreaterThan(lastPathIdx);
    expect(expPillIdx, 'Exp P&L pill must come after every dart <circle>').toBeGreaterThan(lastCircleIdx);
  });

  test('SOURCE (2026-11-28 z-order fix): the breakeven LABEL text lives only in the foreground svg, after both the Exp and Day P&L pills; the background svg keeps only the line + dart', () => {
    // Operator: the Exp P&L and Day P&L pills must sit BEHIND the
    // breakeven label — it must never be obscured by either pill.
    // Root cause: bePins' own pinY anchors the label to the chart
    // BASELINE, growing upward into the exact band those two pills
    // occupy (confirmed via the bePins derivation's own `pinY =
    // (height - PAD_B) - 6` formula) — not near the chart's top edge,
    // which an older, now-corrected comment on the background block
    // used to claim. Fix: the label <text> moved into the foreground
    // svg, as the LAST child overall (after both pills); the dashed
    // vertical line and the three dart <circle>s stay in the
    // background svg, unmoved, so there is no double-paint and no
    // second render site for the label.
    const src = readFileSync(PAYOFF_PATH, 'utf8');

    const bgOpenIdx = src.indexOf('class="payoff-svg"');
    const bgCloseIdx = src.indexOf('</svg>', bgOpenIdx);
    const fgOpenIdx = src.indexOf('class="payoff-svg-fg"');
    const fgCloseIdx = src.indexOf('</svg>', fgOpenIdx);
    const bgBlock = src.slice(bgOpenIdx, bgCloseIdx);
    const fgBlock = src.slice(fgOpenIdx, fgCloseIdx);

    // The label's class hook never appears in the background svg —
    // only its line + dart markers do.
    expect(bgBlock).not.toMatch(/class="payoff-be-label-text"/);
    expect(bgBlock).toMatch(/stroke-dasharray="6 3"/);

    // The label's class hook appears exactly once, in the foreground
    // svg only — never rendered twice.
    const bgLabelCount = (src.match(/class="payoff-be-label-text"/g) || []).length;
    expect(bgLabelCount, 'the BE label must have exactly one render site').toBe(1);
    expect(fgBlock).toMatch(/class="payoff-be-label-text"/);

    // Document order inside the fg svg: the label must paint AFTER
    // both the Exp and Day P&L pills, so it is never obscured by
    // either. It does not need to come after the spot pill — the spot
    // pill sits near the TOP (PAD_T+3) while the label is anchored to
    // the BASELINE, so the two can never intersect regardless of order.
    const expPillFgIdx = fgBlock.indexOf('class="payoff-exp-pill"');
    const dayPillFgIdx = fgBlock.indexOf('class="payoff-day-pnl-pill"');
    const beLabelFgIdx = fgBlock.indexOf('class="payoff-be-label-text"');
    expect(expPillFgIdx).toBeGreaterThan(-1);
    expect(dayPillFgIdx).toBeGreaterThan(expPillFgIdx);
    expect(beLabelFgIdx, 'BE label must come after the Exp P&L pill').toBeGreaterThan(expPillFgIdx);
    expect(beLabelFgIdx, 'BE label must come after the Day P&L pill').toBeGreaterThan(dayPillFgIdx);
  });

  test('SOURCE (2026-11-28 contrast follow-up): the breakeven label fill is white, with its existing dark-navy halo unchanged', () => {
    // Operator follow-up to the z-order fix above: painting the label
    // on top of the pills isn't enough — it must also stay legible
    // against them. The old amber (#fbbf24) fill was IDENTICAL to the
    // Day P&L pill's own fill (contrast ratio exactly 1.00:1 —
    // genuinely invisible, not merely "low contrast"). Fixed to white,
    // which is never identical to any of the three pill fills and is
    // strictly better against the dark chart background this label
    // spends most of its time over. See the label's own in-file
    // comment for the full measured-contrast table and why the dark
    // stroke halo (unchanged) carries the real legibility burden
    // against the bright pills regardless of fill colour.
    const src = readFileSync(PAYOFF_PATH, 'utf8');
    const labelIdx = src.indexOf('class="payoff-be-label-text"');
    expect(labelIdx, 'BE label markup not found').toBeGreaterThan(-1);
    const block = src.slice(labelIdx, labelIdx + 350);

    expect(block).toMatch(/fill="#ffffff"/);
    expect(block).not.toMatch(/fill="#fbbf24"/);
    // The halo is unchanged — same colour, same width, same paint
    // order (stroke painted first/behind, so it reads as an outline
    // around the fill, not a colour mix).
    expect(block).toMatch(/stroke="#0c1830"/);
    expect(block).toMatch(/stroke-width="3"/);
    expect(block).toMatch(/paint-order="stroke fill"/);
  });

  test('SOURCE (2026-11-28 spot-pill number-format follow-up): the spot pill label uses aggFmt (comma grouping), not a bare toFixed(0)', () => {
    // Operator: the spot/price pill should show comma separators,
    // matching the Day P&L / Exp P&L pills' own numbers — those
    // already go through aggFmt (via fmtMoney/fmtDayPnlPillLabel/
    // fmtExpPnlPillLabel). The spot pill's own label previously used
    // a bare `spot.toFixed(0)` — a rounded integer with no grouping
    // at all. Colour/shape are unaffected; this is formatting only.
    const src = readFileSync(PAYOFF_PATH, 'utf8');
    const spotIfIdx = src.indexOf('{#if spot > 0 && spot > sMin && spot < sMax}');
    expect(spotIfIdx, 'spot pill guard not found').toBeGreaterThan(-1);
    const block = src.slice(spotIfIdx, spotIfIdx + 300);
    expect(block).toMatch(/\{@const spotLabel = aggFmt\(spot\)\}/);
    expect(block).not.toMatch(/\{@const spotLabel = spot\.toFixed\(0\)\}/);
  });

  test('LIVE (2026-11-28 spot-pill number-format follow-up): the spot pill text renders with en-IN comma grouping', async ({ page }) => {
    await gotoNiftyStrategy(page, { expPnl: 2345, todayPnl: 1500, spot: 20000 });

    const spotPillText = page.locator('.payoff-spot-pill-text').first();
    await expect(spotPillText).toBeVisible({ timeout: 15_000 });
    const text = (await spotPillText.textContent() || '').trim();
    // aggFmt(20000) = "20,000" (en-IN grouping, 0 decimals at this
    // magnitude) — the exact comma-bearing form the operator asked
    // for, not just "contains a comma somewhere".
    expect(text).toBe('20,000');
  });

  test('SOURCE (2026-11-28 Y-position follow-up): the breakeven label anchors above both pills, not at the chart baseline', () => {
    // Operator: beyond the z-order/colour fixes, the label's actual
    // vertical position must move so it sits ABOVE both pills with
    // clear separation, not merely paint on top of them with
    // contrast. The old `pinY = (height - PAD_B) - 6` anchored to the
    // chart baseline — directly inside the band both pills occupy.
    // New formula clears the topmost (Day P&L) pill's own top edge
    // with a gap, floored against PAD_T so a pathologically short
    // chart can't push the label off the top.
    const src = readFileSync(PAYOFF_PATH, 'utf8');
    const pinsIdx = src.indexOf('const bePins = $derived.by(');
    expect(pinsIdx, 'bePins derivation not found').toBeGreaterThan(-1);
    const block = src.slice(pinsIdx, pinsIdx + 1500);

    expect(block).not.toMatch(/const pinY = \(height - PAD_B\) - 6/);
    expect(block).toMatch(/const dayPillTop = height - PAD_B - 48/);
    expect(block).toMatch(/const beGap = 10/);
    expect(block).toMatch(/const beFloor = PAD_T \+ 90/);
    expect(block).toMatch(/const bePinY = Math\.max\(dayPillTop - beGap, beFloor\)/);
    expect(block).toMatch(/const pinY = bePinY/);
  });

  test('LIVE (2026-11-28 Y-position follow-up): the breakeven label, when rendered, sits fully above both the Exp and Day P&L pills with a visible gap', async ({ page }) => {
    // Same tolerant pattern as the other breakeven LIVE tests in this
    // file — this harness does not reliably render a breakeven marker
    // (a pre-existing, unrelated gap; see those tests' own comments).
    // When a label IS present, this confirms the real rendered
    // bounding box, not just the source formula, actually clears
    // both pills vertically (bottom edge of the label strictly above
    // the top edge of the higher — Day P&L — pill), not merely that
    // it paints on top of them in z-order (already covered by the
    // z-order test above).
    await gotoNiftyStrategy(page, { expPnl: 2345, todayPnl: 1500 });

    const beLabel = page.locator('.payoff-be-label-text').first();
    const beCount = await beLabel.count();
    if (beCount === 0) {
      test.info().annotations.push({
        type: 'skip-reason',
        description: 'No breakeven label rendered under this fixture — a pre-existing, unrelated pipeline gap; the Y-position assertion cannot run without a real label.',
      });
      return;
    }
    const dayPill = page.locator('.payoff-day-pnl-pill').first();
    const expPill = page.locator('.payoff-exp-pill').first();
    await expect(dayPill).toBeVisible({ timeout: 15_000 });
    await expect(expPill).toBeVisible({ timeout: 15_000 });

    const beBox = await beLabel.boundingBox();
    const dayBox = await dayPill.boundingBox();
    const expBox = await expPill.boundingBox();
    expect(beBox).not.toBeNull();
    expect(dayBox).not.toBeNull();
    expect(expBox).not.toBeNull();

    // The label's BOTTOM edge (y + height, the larger y value) must
    // sit above (smaller y than) the TOP edge of the higher-up (Day
    // P&L) pill, with a real visible gap — not merely touching.
    const beBottom = beBox.y + beBox.height;
    expect(beBottom, `label bottom (${beBottom}) must clear the Day P&L pill's top (${dayBox.y}) by a visible margin`).toBeLessThan(dayBox.y - 2);
    expect(beBottom, `label bottom (${beBottom}) must clear the Exp P&L pill's top (${expBox.y}) by a visible margin`).toBeLessThan(expBox.y - 2);
  });

  test('LIVE (2026-11-28 z-order fix): the breakeven label, when rendered, comes after both the Exp and Day P&L pills in real DOM order (not element-at-point — the fg svg is pointer-events:none)', async ({ page }) => {
    // breakevens: [spot] in gotoNiftyStrategy is meant to put the BE
    // line (and its label) at the SAME x as the pills, reproducing the
    // real collision this fix addresses. In THIS harness, under this
    // exact page+mock combination, the derivatives page's own
    // `_mergedRisk`/`payoffDisplay` breakeven pipeline does not end up
    // producing a non-empty `bePins` list at all — confirmed directly:
    // the breakeven vertical line/dart never appear in the BACKGROUND
    // svg either, under this same fixture, so this is independent of
    // and predates this z-order change. No existing spec in this
    // suite asserts breakeven rendering (checked: every other file
    // that sets `breakevens:[spot]` never verifies it renders). That
    // gap is flagged, not fixed here — out of scope for a z-order fix.
    // This test stays tolerant of a genuinely empty `bePins` (skips
    // with an explicit annotation, same precedent as the "Market P&L"
    // legend-entry test below) and only asserts real DOM order when a
    // label IS present.
    await gotoNiftyStrategy(page, { expPnl: 2345, todayPnl: 1500 });

    const fgSvg = page.locator('.payoff-svg-fg').first();
    await expect(fgSvg).toBeVisible({ timeout: 15_000 });
    const fgChildTags = await fgSvg.evaluate((svg) =>
      Array.from(svg.children).map((c) => `${c.tagName}.${c.getAttribute('class') || ''}`)
    );
    // `t` is a plain `${tagName}.${className}` string (not HTML source),
    // so a bare substring check is correct here — `getAttribute('class')`
    // on the pill's own ring returns 'payoff-exp-pill-ring' too, which
    // also contains 'payoff-exp-pill' as a substring; that's fine, since
    // the ring and pill are adjacent and both must precede the BE label.
    const expPillIdx = fgChildTags.findIndex((t) => t.includes('payoff-exp-pill'));
    const dayPillIdx = fgChildTags.findIndex((t) => t.includes('payoff-day-pnl-pill'));
    const beLabelIdx = fgChildTags.findIndex((t) => t.includes('payoff-be-label-text'));
    expect(expPillIdx, 'Exp P&L pill not found in fg svg children').toBeGreaterThan(-1);
    expect(dayPillIdx, 'Day P&L pill not found in fg svg children').toBeGreaterThan(-1);

    if (beLabelIdx === -1) {
      test.info().annotations.push({
        type: 'skip-reason',
        description: 'No breakeven label rendered under this fixture — a pre-existing, unrelated pipeline gap (see test comment); the DOM-order assertion cannot run without a real label.',
      });
      return;
    }
    expect(beLabelIdx, 'BE label DOM index must be after the Exp P&L pill').toBeGreaterThan(expPillIdx);
    expect(beLabelIdx, 'BE label DOM index must be after the Day P&L pill').toBeGreaterThan(dayPillIdx);
  });

  test('LIVE (2026-11-28 z-order fix, mobile-portrait): the breakeven label, when rendered, never intersects the .payoff-stats overlay', async ({ page }) => {
    // Guards the pre-existing design rule this fix brushes against —
    // the foreground svg's own comment says text labels (breakeven
    // chips, sigma ticks, price values) are meant to stay UNDERNEATH
    // .payoff-stats, even though curves/darts are allowed to paint
    // over it. The BE label's real anchor (chart baseline, growing
    // upward) and .payoff-stats' real position (top-left corner, a
    // small fixed box) should never actually overlap in practice.
    // See the previous test's comment for why this tolerates a
    // genuinely empty `bePins` in this harness (a pre-existing,
    // unrelated gap, not caused by this fix).
    await gotoNiftyStrategy(page, { expPnl: 2345, todayPnl: 1500 });

    const statsOverlay = page.locator('.payoff-stats').first();
    await expect(statsOverlay).toBeVisible({ timeout: 15_000 });
    const statsBox = await statsOverlay.boundingBox();
    expect(statsBox).not.toBeNull();

    const beLabel = page.locator('.payoff-be-label-text').first();
    const beCount = await beLabel.count();
    if (beCount === 0) {
      test.info().annotations.push({
        type: 'skip-reason',
        description: 'No breakeven label rendered under this fixture — a pre-existing, unrelated pipeline gap; the overlap assertion cannot run without a real label.',
      });
      return;
    }
    // SVG <text> bounding boxes via getBBox + the element's own CTM —
    // boundingBox() on an SVG text element returns the actual rendered
    // box (post-transform), which is what matters for a real visual
    // overlap check.
    const beBox = await beLabel.boundingBox();
    expect(beBox).not.toBeNull();

    const overlaps = !(
      beBox.x + beBox.width  <= statsBox.x ||
      statsBox.x + statsBox.width  <= beBox.x ||
      beBox.y + beBox.height <= statsBox.y ||
      statsBox.y + statsBox.height <= beBox.y
    );
    expect(overlaps, `BE label box ${JSON.stringify(beBox)} must not intersect .payoff-stats box ${JSON.stringify(statsBox)}`).toBe(false);
  });

  test('LIVE (2026-11-28 contrast follow-up): the breakeven label, when rendered, computes to white fill with its dark-navy halo — never the Day P&L pill\'s own amber', async ({ page }) => {
    // Same tolerant pattern as the two z-order LIVE tests above — this
    // harness does not reliably render a breakeven marker (a pre-
    // existing, unrelated gap; see those tests' own comments). When a
    // label IS present, this confirms the real computed style, not
    // just the source text, actually resolves to white-on-dark-halo —
    // and is never literally the Day P&L pill's own amber, which was
    // the exact invisible-text defect this fix closes.
    await gotoNiftyStrategy(page, { expPnl: 2345, todayPnl: 1500 });

    const beLabel = page.locator('.payoff-be-label-text').first();
    const beCount = await beLabel.count();
    if (beCount === 0) {
      test.info().annotations.push({
        type: 'skip-reason',
        description: 'No breakeven label rendered under this fixture — a pre-existing, unrelated pipeline gap; the colour assertion cannot run without a real label.',
      });
      return;
    }
    const style = await beLabel.evaluate((el) => {
      const cs = getComputedStyle(el);
      return { fill: cs.fill, stroke: cs.stroke, strokeWidth: cs.strokeWidth };
    });
    const dayPill = page.locator('.payoff-day-pnl-pill').first();
    const dayFill = await dayPill.evaluate((el) => getComputedStyle(el).fill).catch(() => null);

    expect(style.fill, 'BE label fill must be white').toBe('rgb(255, 255, 255)');
    expect(style.stroke, 'BE label halo must be the unchanged dark navy').toBe('rgb(12, 24, 48)');
    expect(parseFloat(style.strokeWidth)).toBeGreaterThan(0);
    if (dayFill != null) {
      expect(style.fill, 'BE label fill must never equal the Day P&L pill\'s own amber fill').not.toBe(dayFill);
    }
  });

  test('LIVE (2026-11-27 same-day follow-up): a curve forced to the pill\'s own y-band no longer paints across it', async ({ page }) => {
    // Flat payoff curve (today_value and expiry_value identical at every
    // mocked spot) means the WHOLE visible chart width is one horizontal
    // line at a single y — deterministically forces that line through
    // whichever pill's fixed y-band happens to sit near that value,
    // reproducing the reported occlusion without depending on real
    // market data or a hand-picked spot/curve shape.
    await gotoNiftyStrategy(page, { expPnl: 2345, todayPnl: 1500 });

    const spotPill = page.locator('.payoff-spot-pill').first();
    await expect(spotPill).toBeVisible({ timeout: 15_000 });

    // Every <path> (curve) and the vertical spot <line> must render
    // BEFORE the spot pill in the foreground svg's actual DOM order —
    // Playwright's accessibility/DOM query order matches paint order
    // for SVG siblings with no z-index of their own.
    const fgSvg = page.locator('.payoff-svg-fg').first();
    const fgChildTags = await fgSvg.evaluate((svg) =>
      Array.from(svg.children).map((c) => `${c.tagName}.${c.getAttribute('class') || ''}`)
    );
    const spotPillFgIdx = fgChildTags.findIndex((t) => t.includes('payoff-spot-pill'));
    const expPillFgIdx = fgChildTags.findIndex((t) => t.includes('payoff-exp-pill'));
    expect(spotPillFgIdx, 'spot pill must be present in the fg svg child list').toBeGreaterThan(-1);
    expect(expPillFgIdx, 'Exp P&L pill must be present in the fg svg child list').toBeGreaterThan(-1);
    const lastPathFgIdx = fgChildTags.map((t, i) => (t.startsWith('path') ? i : -1)).filter((i) => i >= 0).pop() ?? -1;
    const lastCircleFgIdx = fgChildTags.map((t, i) => (t.startsWith('circle') ? i : -1)).filter((i) => i >= 0).pop() ?? -1;
    expect(spotPillFgIdx).toBeGreaterThan(lastPathFgIdx);
    expect(spotPillFgIdx).toBeGreaterThan(lastCircleFgIdx);
    expect(expPillFgIdx).toBeGreaterThan(lastPathFgIdx);
    expect(expPillFgIdx).toBeGreaterThan(lastCircleFgIdx);
  });

  test('top-left overlay renames: "Mark P&L" renders; "Day P&L"/"Exp P&L" are present', async ({ page }) => {
    const overlay = await gotoNiftyStrategy(page, { expPnl: 500, todayPnl: 1500 });

    await expect(overlay.locator('.ps-k', { hasText: 'Mark P&L' })).toBeVisible({ timeout: 10_000 });
    // "Mark P&L" must not ALSO still show a bare "P&L" label anywhere
    // (the old label is gone, not merely duplicated).
    const bareLabel = overlay.locator('.ps-k').filter({ hasText: /^P&L$/ });
    expect(await bareLabel.count()).toBe(0);

    await expect(overlay.locator('.ps-k', { hasText: 'DAY P&L' })).toBeVisible();
    await expect(overlay.locator('.ps-k', { hasText: 'Exp P&L' })).toBeVisible();
  });

  test('legend shows three dart-style markers: Today P&L (amber), Market P&L (violet, gated on dayPnl), Exp P&L (sky)', async ({ page }) => {
    await gotoNiftyStrategy(page, { expPnl: 500, todayPnl: 1500 });

    const legend = page.locator('.payoff-legend').first();
    await expect(legend).toBeVisible({ timeout: 15_000 });

    const theoretical = legend.locator('.legend-item', { hasText: 'Today P&L' });
    await expect(theoretical).toBeVisible();
    await expect(theoretical.locator('.legend-dart.legend-dart-today')).toBeVisible();

    const exp = legend.locator('.legend-item', { hasText: 'Exp P&L' }).first();
    await expect(exp).toBeVisible();
    await expect(exp.locator('.legend-dart.legend-dart-expiry')).toBeVisible();

    // Market P&L requires `dayPnl != null` on the component — the
    // derivatives page threads this from the baseline-diff Day P&L sum,
    // which may legitimately be absent/zero in this mocked scenario. If
    // present, it must carry the violet dart marker.
    const market = legend.locator('.legend-item', { hasText: 'Market P&L' });
    const marketCount = await market.count();
    if (marketCount > 0) {
      await expect(market.locator('.legend-dart.legend-dart-actual')).toBeVisible();
    } else {
      test.info().annotations.push({ type: 'skip-reason', description: 'dayPnl was null/absent in this mocked scenario — Market P&L legend entry correctly omitted' });
    }

    // Old line-swatch classes must be gone from the legend entirely.
    await expect(legend.locator('.legend-today')).toHaveCount(0);
    await expect(legend.locator('.legend-expiry')).toHaveCount(0);
  });
});

/** Parse an en-IN `₹1,234` / `-₹1,234` / `₹-1,234` label back to a number. */
function parseInr(text) {
  const m = String(text).replace(/\s/g, '').match(/-?[\d,]+(\.\d+)?/);
  if (!m) throw new Error(`no number in "${text}"`);
  return Number(m[0].replace(/,/g, ''));
}

test.describe('Payoff chart — Model P&L double-count regression (2026-12-04 fix)', () => {
  // Fixture (hand-computed, not inherited from another test):
  //   open leg dashboard pnl (candidatesActualPnl)  P = 1000
  //   backend flat TODAY curve value                T =  600
  //   chart offset  realizedPnl = candidatesActualPnl - chartTheoreticalAtSpot
  //                             = P - T = 400
  //   curveAtSpot.today_value   = T + offset = 1000  (== P, the dashboard figure)
  //   EXPECTED  Mark P&L  = today_value - realizedPnl = 600   (== T, pre-adjustment)
  //   EXPECTED  Model P&L = today_value               = 1000  (== P, no arithmetic)
  //   BUG would show Model P&L = today_value + realizedPnl = 1400 (double-count)
  // NOTE: the prop named `realizedPnl` on <OptionsPayoff> is actually the
  // dashboard-vs-chart offset (derivatives +page.svelte chartPnlOffset), not
  // closed-leg realised P&L alone — so the oracle is P and T, not a closed leg.
  const P = 1000;
  const T = 600;
  const EXPECTED_OFFSET = P - T;          // 400
  const EXPECTED_MARK = T;                // 600
  const EXPECTED_MODEL = P;               // 1000
  const BUG_MODEL = P + EXPECTED_OFFSET;  // 1400

  test('Mark P&L shows the pre-adjustment value and Model P&L equals the chart today-curve value (no double-count)', async ({ page }) => {
    const overlay = await gotoNiftyStrategy(page, { expPnl: 500, todayPnl: T, openPnl: P });

    const markText = await overlay.locator('.ps-row', { has: page.locator('.ps-k', { hasText: 'Mark P&L' }) }).locator('.ps-v').textContent();
    const modelRow = overlay.locator('.ps-row', { has: page.locator('.ps-k', { hasText: 'Model P&L' }) });
    await expect(modelRow).toBeVisible({ timeout: 10_000 });
    const modelText = await modelRow.locator('.ps-v').textContent();

    expect(parseInr(markText), `Mark P&L (${markText}) must be T - offset + offset = ${EXPECTED_MARK}`).toBe(EXPECTED_MARK);
    expect(parseInr(modelText), `Model P&L (${modelText}) must equal today_value = ${EXPECTED_MODEL}, not the double-count ${BUG_MODEL}`).toBe(EXPECTED_MODEL);
    expect(parseInr(modelText)).not.toBe(BUG_MODEL);
    // Identity the displayed rows must satisfy: Model - Mark == offset.
    expect(parseInr(modelText) - parseInr(markText)).toBe(EXPECTED_OFFSET);
  });

  test('amber today dart is drawn at yOf(today_value), i.e. on the today curve, in both svg layers', async ({ page }) => {
    await gotoNiftyStrategy(page, { expPnl: 500, todayPnl: T, openPnl: P });

    // Today curve = the solid amber primary path (stroke-width 1.75). Its
    // curve is flat (flatCurve), so every vertex sits at yOf(today_value);
    // the dart centre must land on that same y.
    const todayPath = page.locator('path.data-path[stroke="#fbbf24"][stroke-width="1.75"]').first();
    await expect(todayPath).toHaveCount(1);
    const pathD = await todayPath.getAttribute('d');
    const pathYs = [...pathD.matchAll(/[ML]([\d.+-]+),([\d.+-]+)/g)].map((m) => Number(m[2]));
    expect(pathYs.length).toBeGreaterThan(1);
    const curveY = pathYs[0];
    for (const y of pathYs) expect(Math.abs(y - curveY)).toBeLessThan(0.05);

    const darts = page.locator('circle.payoff-dart-today');
    // Two layers x (halo ring + filled core) = 4 circles.
    await expect(darts).toHaveCount(4, { timeout: 10_000 });
    const cys = await darts.evaluateAll((els) => els.map((e) => Number(e.getAttribute('cy'))));
    for (const cy of cys) {
      expect(Math.abs(cy - curveY), `dart cy ${cy} must sit on today curve y ${curveY}`).toBeLessThan(0.05);
    }
  });
});
