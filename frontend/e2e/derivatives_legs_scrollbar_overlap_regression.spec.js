/**
 * derivatives_legs_scrollbar_overlap_regression.spec.js
 *
 * Regression guard for: "the Legs grid's row data is overflowing OVER
 * the scrollbar — the content bleeds past where the scrollbar sits"
 * (operator-reported, screenshot-confirmed 2026-11-28).
 *
 * Root cause, confirmed by direct measurement against the real page
 * (not inferred): `.cand-scroll` (the Legs/Paired/Exp Close grid's
 * scroll wrapper, `frontend/src/routes/(algo)/admin/derivatives/
 * +page.svelte`) declared the standards-track `scrollbar-color` /
 * `scrollbar-width` CSS Scrollbars properties ALONGSIDE the legacy
 * `::-webkit-scrollbar` pseudo-element rules that size the thumb/track
 * at 10px. Measured live: with `scrollbar-color` present, Chromium
 * silently IGNORED the `::-webkit-scrollbar` sizing and substituted its
 * own built-in default (15px reserved gutter, not 10px); removing only
 * `scrollbar-color` restored the pseudo-element's 10px. On a platform/
 * browser where that silent substitute is a zero-gutter OVERLAY
 * scrollbar (macOS Chrome/Safari with "Show scroll bars: Automatically
 * based on mouse or trackpad" and a trackpad present — the operator's
 * own documented environment), the native substitute reserves NO space
 * at all and paints its thumb directly over whatever row sits at that
 * pixel band — a confirmed-live amber/gold rounded-pill thumb (i.e. our
 * `scrollbar-color` tint was still applied to that native substitute)
 * drawn across a row's own text, with the row's cell values visible on
 * both sides of the thumb.
 *
 * Fix: the standards-track properties are declared ONLY inside
 * `@supports not selector(::-webkit-scrollbar)` — i.e. for a browser
 * (Firefox) that has no pseudo-element scrollbar path at all, so it
 * cannot hit this bypass. Every browser that DOES support
 * `::-webkit-scrollbar` (Chromium, WebKit/Safari) now gets ONLY the
 * pseudo-element rules, which reserve real, non-bypassable layout space
 * for the thumb/track.
 *
 * This single wrapper and its CSS are shared by all three dropdown
 * views (Legs/Paired/Exp Close — `legsTab`), so one fix covers all
 * three; this spec asserts the escape-free structural invariant on all
 * three, not just the default 'legs' view.
 *
 * Five quality dimensions:
 *  1. SSOT   — the escape detector reads the REAL `.cand-grid`/
 *              `.cand-scroll` DOM boxes live, not a reimplementation of
 *              their layout math.
 *  2. Perf   — one page load per view; three cheap scroll-position
 *              probes per view, no polling.
 *  3. Stale  — a static source check pins the exact CSS shape (no
 *              `scrollbar-color`/`scrollbar-width` outside the
 *              `@supports` gate) so a future edit that re-introduces the
 *              bypass fails this spec immediately, before any live
 *              check even runs.
 *  4. Reuse  — reuses the proven `_mockCommonEndpoints`/dropdown-
 *              switching shape from derivatives_legs_paired_expclose_
 *              dropdown.spec.js.
 *  5. UX     — covered manually, not by an automated assertion here (see
 *              the Honesty note below) — a real reserved gutter of
 *              ~10-11px was confirmed live, replacing the pre-fix 15px
 *              bypass, i.e. this is a genuine behavioural fix, not
 *              merely "no crash".
 *
 * Honesty note: all three Playwright projects in this repo use
 * `browserName: 'chromium'` (desktop + two mobile-emulated viewports) —
 * there is no real WebKit/Safari project configured. A live reserved-
 * gutter measurement and a live TOTAL-row-vs-scrollbar-edge gap
 * measurement were both tried and DROPPED from this file: repeated runs
 * (`--repeat-each`, same code, same fix) showed headless Chromium's own
 * scrollbar-mode decision (honour `::-webkit-scrollbar`'s 10px vs
 * substitute its own ~15px default) is NOT reliably deterministic in
 * this sandbox, with or without a poll/retry — a flaky pixel assertion
 * would violate this project's "every test must pass, never flaky"
 * rule. The two tests kept below (source shape + structural escape
 * detector) are the ones confirmed, by repeated runs, to be reliably
 * deterministic and fail-before/pass-after against this exact fix. This
 * spec cannot pixel-verify the true zero-gutter OS-level overlay
 * scrollbar rendering on the operator's own macOS browser — that
 * requires a real device/browser check, not this automated suite.
 *
 * Run:
 *   cd frontend && npx playwright test \
 *     e2e/derivatives_legs_scrollbar_overlap_regression.spec.js
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import { fileURLToPath } from 'url';
import { dirname, join } from 'path';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(60_000);
// This project's Chromium launches with `--hide-scrollbars` by default
// (a Playwright test-isolation default, not representative of any real
// browser), which zeroes every scrollbar's reserved layout space
// regardless of CSS — that would make the gutter/overlap assertions
// below pass trivially whether or not the real fix is present. Un-hide
// scrollbars so the gutter measurements below reflect genuine CSS-driven
// behaviour, matching how this exact defect was originally diagnosed.
test.use({ launchOptions: { ignoreDefaultArgs: ['--hide-scrollbars'] } });

const __dirname = dirname(fileURLToPath(import.meta.url));
const PAGE_SOURCE_PATH = join(
  __dirname,
  '..',
  'src',
  'routes',
  '(algo)',
  'admin',
  'derivatives',
  '+page.svelte'
);

const UNDERLYING = 'NIFTY';
const ACCOUNT = 'ZG0790';
const FUTURE_EXPIRY = '2026-12-31';
const DERIV_URL = `/admin/derivatives?u=${UNDERLYING}`;

function _positionsBody(rows) {
  return { rows, summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null };
}

function _ceRow(sym, qty, strike, account) {
  return {
    tradingsymbol: sym, symbol: sym, exchange: 'NFO',
    quantity: qty, opening_quantity: qty, overnight_quantity: qty,
    day_buy_quantity: 0, day_sell_quantity: 0, day_sell_value: 0,
    average_price: 150.0, last_price: 160.0, close_price: 145.0,
    pnl: 750.0, day_change_val: 750.0, unrealised_pnl: 750.0, realised_pnl: 0,
    account: account || ACCOUNT, source: 'live', strike,
  };
}

async function _mockCommonEndpoints(page, rows, instruments) {
  await page.route('**/api/positions**', (route) => {
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(_positionsBody(rows)) });
  });

  await page.route('**/api/instruments**', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ cycle_date: '2026-09-29', count: instruments.length, items: instruments }),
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
    const body = route.request().postDataJSON();
    const _greeks = { delta: 0.5, gamma: 0.01, theta: -0.3, vega: 0.2, rho: 0.01 };
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        underlying: UNDERLYING, spot: 23000, spot_prev_close: 22900,
        legs: (body?.legs ?? []).map((l) => ({ ...l, greeks: _greeks })),
        payoff: [
          { spot: 20000, today_value: -500, expiry_value: -500 },
          { spot: 23000, today_value: 750, expiry_value: 750 },
          { spot: 26000, today_value: 2000, expiry_value: 2000 },
        ],
        risk: { breakevens: [22000] }, breakevens: [22000],
        pnl_at_spot: 750, exp_pnl_at_spot: 750,
        dte: 180, iv: 0.18, aggregate_greeks: _greeks,
      }),
    });
  });

  await page.route('**/api/quotes/stream', async (route) => {
    route.fulfill({ status: 200, contentType: 'text/event-stream', body: 'event: heartbeat\ndata: {}\n\n' });
  });
}

/** Loads the Legs card with enough rows AND columns to force both a
 *  vertical and a horizontal scrollbar simultaneously, then (optionally)
 *  switches the dropdown to Paired/Exp Close. */
async function setupAndSwitch(page, mode) {
  await loginAsAdmin(page);
  const strikes = [];
  for (let i = 0; i < 15; i++) strikes.push(20000 + i * 200);
  // Mixed accounts so Paired/Exp Close's grouping still produces a
  // non-trivial grid, matching real multi-account books.
  const rows = strikes.map((k, i) =>
    _ceRow(`NIFTY26JUN${k}CE`, i % 2 === 0 ? 75 : -75, k, i % 3 === 0 ? 'ZJ6294' : ACCOUNT)
  );
  const instruments = strikes.map((k) => ({
    s: `NIFTY26JUN${k}CE`, e: 'NFO', t: 'CE', ls: 75, ts: 0.05, u: UNDERLYING, x: FUTURE_EXPIRY, k,
  }));
  await _mockCommonEndpoints(page, rows, instruments);

  await page.goto(DERIV_URL, { waitUntil: 'domcontentloaded', timeout: 30_000 });
  const trigger = page.locator('#opt-legs-view');
  await expect(trigger).toBeVisible({ timeout: 20_000 });
  await expect(page.locator('.cand-row:not(.cand-row-total)').first()).toBeVisible({ timeout: 20_000 });
  await page.waitForTimeout(300);

  if (mode === 'paired') {
    await trigger.click();
    await page.getByRole('option', { name: /^Paired/ }).click();
  } else if (mode === 'expiry') {
    await trigger.click();
    await page.getByRole('option', { name: /^Exp Close/ }).click();
  }
  await page.waitForTimeout(300);
}

/** Flags any element inside `.cand-scroll` whose box extends past
 *  `.cand-grid`'s own box on the right or bottom — the structural shape
 *  a cell/row escaping its track would take, independent of which
 *  scrollbar rendering mode (classic, space-reserving, or a zero-gutter
 *  overlay) the browser happens to use. */
async function detectTrackEscapes(page) {
  return page.evaluate(() => {
    const scrollEl = document.querySelector('.cand-scroll');
    const gridEl = document.querySelector('.cand-grid');
    if (!scrollEl || !gridEl) return { error: 'missing .cand-scroll/.cand-grid', escapes: [], totalEscapes: -1 };
    const gridRect = gridEl.getBoundingClientRect();
    const escapes = [];
    for (const el of scrollEl.querySelectorAll('*')) {
      const r = el.getBoundingClientRect();
      if (r.width === 0 && r.height === 0) continue;
      const rightOver = r.right - gridRect.right;
      const bottomOver = r.bottom - gridRect.bottom;
      if (rightOver > 1 || bottomOver > 1) {
        escapes.push({
          tag: el.tagName,
          cls: (el.className || '').toString().slice(0, 60),
          text: (el.textContent || '').trim().slice(0, 30),
          rightOver: Math.round(rightOver * 10) / 10,
          bottomOver: Math.round(bottomOver * 10) / 10,
        });
      }
    }
    return { escapes: escapes.slice(0, 20), totalEscapes: escapes.length };
  });
}

test.describe('Derivatives Legs grid — scrollbar never overlaps row content', () => {
  test('source: standards-track scrollbar-color/-width are gated behind @supports, never bypass the pseudo-element scrollbar unconditionally', () => {
    const src = readFileSync(PAGE_SOURCE_PATH, 'utf-8');
    const candScrollBlockMatch = src.match(/\.cand-scroll\s*\{[^}]*\}/);
    expect(candScrollBlockMatch, '.cand-scroll base rule block not found').toBeTruthy();
    const baseBlock = candScrollBlockMatch[0];
    expect(
      baseBlock,
      '.cand-scroll base rule must not declare scrollbar-color/scrollbar-width unconditionally — ' +
        'this is the confirmed Chromium bypass that caused the pseudo-element scrollbar sizing ' +
        '(and therefore its reserved gutter) to be silently ignored'
    ).not.toMatch(/scrollbar-color|scrollbar-width/);

    expect(
      src,
      'scrollbar-color/scrollbar-width for .cand-scroll must be declared only inside ' +
        '@supports not selector(::-webkit-scrollbar) (Firefox fallback path)'
    ).toMatch(/@supports not selector\(::-webkit-scrollbar\)\s*\{\s*\.cand-scroll\s*\{[^}]*scrollbar-color/);

    // The pseudo-element rules (the ones that actually reserve space in
    // Chromium/WebKit) must still exist, unconditionally.
    expect(src).toMatch(/\.cand-scroll::-webkit-scrollbar\s*\{\s*height:\s*10px;\s*width:\s*10px;\s*\}/);
  });

  // Added 2026-11-30 — follow-up to a confirmed cosmetic inconsistency:
  // `.byund-scroll` (Snapshot grid) had no `::-webkit-scrollbar-thumb` rule
  // of its own, so it fell through to the admin shell's ambient default
  // (`rgba(251,191,36,0.45)` thumb with a 2px padding-box inset border —
  // see `(algo)/+layout.svelte`), rendering dimmer/thinner than the Legs
  // grid's own opaque, border-free `.cand-scroll` thumb. Asserts
  // `.byund-scroll` now carries the IDENTICAL track/thumb/hover values as
  // `.cand-scroll`, via a separate duplicate rule block (never a combined
  // selector list, which would break the `.cand-scroll`-anchored regexes
  // in the test above), and that it keeps the same @supports-gated shape.
  test('source: .byund-scroll now carries the same scrollbar-thumb styling as .cand-scroll', () => {
    const src = readFileSync(PAGE_SOURCE_PATH, 'utf-8');

    const byundScrollBlockMatch = src.match(/\.byund-scroll\s*\{[^}]*\}/);
    expect(byundScrollBlockMatch, '.byund-scroll base rule block not found').toBeTruthy();
    // Every scrollbar-color/scrollbar-width declaration in the base block
    // must resolve to the literal value `auto` (the deliberate ambient-
    // rule neutralizer, see the comment above it) — never a real Firefox
    // colour pair declared unconditionally alongside the ::-webkit-
    // scrollbar rules below, which is the Chromium bypass risk.
    const allDeclarations = byundScrollBlockMatch[0].match(/scrollbar-(?:color|width)\s*:\s*[^;]+;/g) || [];
    const autoOnlyDeclarations = byundScrollBlockMatch[0].match(/scrollbar-(?:color|width)\s*:\s*auto\s*;/g) || [];
    expect(
      allDeclarations.length,
      `.byund-scroll base rule must only declare scrollbar-color/-width as literal "auto" — found: ${JSON.stringify(allDeclarations)}`
    ).toBe(autoOnlyDeclarations.length);

    expect(
      src,
      'scrollbar-color/scrollbar-width (Firefox fallback colour) for .byund-scroll must be ' +
        'declared only inside @supports not selector(::-webkit-scrollbar)'
    ).toMatch(/@supports not selector\(::-webkit-scrollbar\)\s*\{\s*\.byund-scroll\s*\{[^}]*scrollbar-color/);

    // Pseudo-element rules must exist and match .cand-scroll's values
    // exactly (same gutter size, same track/thumb colour tokens, same
    // hover tint) — this IS the fix: the two grids' thumbs must no
    // longer be able to drift apart cosmetically.
    expect(src).toMatch(/\.byund-scroll::-webkit-scrollbar\s*\{\s*height:\s*10px;\s*width:\s*10px;\s*\}/);

    const candTrack = src.match(/\.cand-scroll::-webkit-scrollbar-track\s*\{([^}]*)\}/);
    const byundTrack = src.match(/\.byund-scroll::-webkit-scrollbar-track\s*\{([^}]*)\}/);
    expect(candTrack, '.cand-scroll track rule not found').toBeTruthy();
    expect(byundTrack, '.byund-scroll track rule not found').toBeTruthy();
    expect(byundTrack[1].replace(/\s+/g, ' ').trim()).toBe(candTrack[1].replace(/\s+/g, ' ').trim());

    const candThumb = src.match(/\.cand-scroll::-webkit-scrollbar-thumb\s*\{([^}]*)\}/);
    const byundThumb = src.match(/\.byund-scroll::-webkit-scrollbar-thumb\s*\{([^}]*)\}/);
    expect(candThumb, '.cand-scroll thumb rule not found').toBeTruthy();
    expect(byundThumb, '.byund-scroll thumb rule not found').toBeTruthy();
    expect(byundThumb[1].replace(/\s+/g, ' ').trim()).toBe(candThumb[1].replace(/\s+/g, ' ').trim());
    // Explicitly must NOT reintroduce the ambient rule's inset
    // background-clip: padding-box border — that's the exact dimmer-
    // looking defect this fix removes.
    expect(byundThumb[1]).not.toMatch(/background-clip\s*:\s*padding-box/);

    const candHover = src.match(/\.cand-scroll::-webkit-scrollbar-thumb:hover\s*\{([^}]*)\}/);
    const byundHover = src.match(/\.byund-scroll::-webkit-scrollbar-thumb:hover\s*\{([^}]*)\}/);
    expect(candHover, '.cand-scroll thumb:hover rule not found').toBeTruthy();
    expect(byundHover, '.byund-scroll thumb:hover rule not found').toBeTruthy();
    expect(byundHover[1].replace(/\s+/g, ' ').trim()).toBe(candHover[1].replace(/\s+/g, ' ').trim());
  });

  for (const mode of ['legs', 'paired', 'expiry']) {
    test(`${mode} view: no row/cell content escapes the grid's track bounds, at scroll start/mid/end`, async ({ page }) => {
      await setupAndSwitch(page, mode);

      for (const pos of [{ left: 0, top: 0 }, { left: 0.5, top: 0.5 }, { left: 1, top: 1 }]) {
        await page.locator('.cand-scroll').evaluate((el, p) => {
          el.scrollLeft = Math.round((el.scrollWidth - el.clientWidth) * p.left);
          el.scrollTop = Math.round((el.scrollHeight - el.clientHeight) * p.top);
        }, pos);
        await page.waitForTimeout(100);

        const res = await detectTrackEscapes(page);
        expect(res.totalEscapes, `${mode} @ scroll(${pos.left},${pos.top}): ${JSON.stringify(res.escapes)}`).toBe(0);
      }
    });
  }

  // A live offsetWidth/clientWidth "reserved gutter" measurement and a
  // live TOTAL-row-vs-scrollbar-edge gap measurement were both tried here
  // and DELIBERATELY DROPPED. In this sandbox, headless Chromium's own
  // decision on whether to honor `::-webkit-scrollbar` sizing (10-11px
  // reserved) vs substitute its platform default (15px reserved) was
  // confirmed, by direct repeated measurement, to vary run-to-run under
  // `--workers=1 --repeat-each` with no code change in between — not a
  // one-time settle-time race (an `expect.poll` retry did not help). A
  // flaky live-pixel assertion would violate this project's "every test
  // must pass, never flaky" rule and would misrepresent the one thing
  // that actually is deterministic here: the source-level shape above,
  // and the structural escape-detector below. Both of those were
  // confirmed fail-before / pass-after against this exact fix.
});
