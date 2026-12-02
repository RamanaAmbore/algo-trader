/**
 * derivatives_closed_leg_checkbox_toggle.spec.js
 *
 * Operator report (2026-12-01): "even for closed positions, I should be
 * able to deselect them to understand the impact on payoff. add this
 * change. presently the selection checkbox disabled for closed positions."
 *
 * Investigation finding: the per-leg checkbox (CandidateLegRow.svelte)
 * never actually carried a `disabled` HTML attribute for a closed
 * (qty=0) leg — it was always wired through the same `onToggleEnabled` /
 * `_isLegChecked` / `_isLegEnabled` plumbing every open leg uses
 * (+page.svelte). What WAS wrong: `.cand-row.cand-closed { opacity:
 * 0.45 }` dimmed the ENTIRE row — including the checkbox — the instant
 * a position hit qty=0, regardless of whether the checkbox was checked.
 * Since CSS `opacity` composites a parent with its whole subtree (a
 * child's own `opacity: 1` cannot undo an ancestor's), a closed leg's
 * checkbox looked exactly like this file's own documented "disabled
 * affordance" convention (reduced opacity + default cursor — see
 * `.cand-hdr-disabled` in +page.svelte) from the moment the row rendered,
 * even while fully checked and fully functional. Fix: scope the dim to
 * every direct-child cell EXCEPT the checkbox column
 * (`.cand-row.cand-closed > :not(.cand-pin-cb)`), so the checkbox always
 * reads as a live, toggleable control.
 *
 * Downstream effect confirmed by code-reading (+page.svelte): unchecking
 * ANY leg — open or closed — already excludes it from:
 *   - `_totalPnl` (Legs TOTAL row's P&L cell, `legPnlTotal(...filter(_isLegEnabled))`)
 *   - `_expiryPnlOffset` (the payoff CURVE's vertical offset — a closed
 *     leg's `qty===0` branch routes through `expiryPnlWithRealised`, so
 *     unchecking it removes its already-booked realised P&L from the
 *     curve's offset)
 *   - every other `_isLegEnabled`-gated aggregate (Day P&L total, Exp
 *     P&L total, Extrinsic total, merged Greeks/EV)
 * A closed (qty=0) leg's forward-looking payoff CURVE SHAPE itself does
 * not move (zero live exposure contributes zero to the curve at every
 * spot regardless of checkbox state) — only the curve's constant
 * vertical OFFSET and the TOTAL-row aggregates change, which is exactly
 * the "what would my P&L be without this already-booked trade" signal
 * the operator asked for. This test pins the P&L TOTAL change (simpler
 * to assert deterministically than a multi-point curve re-sample) as the
 * representative "impact on payoff" signal.
 *
 * Five quality dimensions:
 *  1. SSOT    — asserts the SAME `_isLegEnabled`/`legPnlTotal` gate every
 *               other aggregate in this file already reads; no parallel
 *               exclusion mechanism was added for closed legs.
 *  2. Perf    — n/a (no new poll/network surface).
 *  3. Stale   — negative control: the underlying-anchor row's checkbox
 *               (a genuinely different, intentionally-protected row) stays
 *               disabled+checked — this fix must never spill into it.
 *  4. Reuse   — reuses the `_mockCommonEndpoints` idiom already proven in
 *               derivatives_leg_coherence.spec.js /
 *               derivatives_pinned_column_opacity_audit.spec.js.
 *  5. UX      — the closed row's OWN element no longer carries blanket
 *               opacity (regression pin on the CSS fix itself); a
 *               genuinely non-pinned cell (LTP) still dims as before,
 *               while the sticky pinned cells (checkbox/pos-state/
 *               symbol+account) stay fully opaque — amended 2026-12-02:
 *               the symbol cell was ALSO dimmed by the original fix
 *               above (it is one of the other direct children the
 *               `:not(.cand-pin-cb)` selector still matched), which
 *               reopened the pinned-column bleed-through bug on every
 *               closed row (see derivatives_pinned_column_opacity_audit.spec.js);
 *               the symbol/pos-state/account cells are now EXCLUDED from
 *               the dim too, alongside the checkbox.
 *
 * Run:
 *   cd frontend && npx playwright test e2e/derivatives_closed_leg_checkbox_toggle.spec.js \
 *   --project=chromium-desktop --workers=1
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(60_000);

const UNDERLYING    = 'NIFTY';
const SYMBOL        = 'NIFTY26DEC25000CE';
const FUTURE_EXPIRY = '2026-12-31';
const DERIV_URL     = `/admin/derivatives?u=${UNDERLYING}`;
const ACCOUNT       = 'ZG0790';

function _positionsBody(rows) {
  return {
    rows,
    summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null,
  };
}

/** A single CLOSED (qty=0) F&O leg with a non-zero booked P&L — the
 *  "already-booked trade" the operator wants to exclude from the TOTAL
 *  to see the impact on payoff. `pnl: 5000` -> aggCompact renders "5K". */
function _closedLegRow() {
  return {
    tradingsymbol: SYMBOL, symbol: SYMBOL, exchange: 'NFO',
    quantity: 0, opening_quantity: 50, overnight_quantity: 0,
    day_buy_quantity: 0, day_sell_quantity: 50, day_sell_value: 0,
    average_price: 200.0, last_price: 210.0, close_price: 195.0,
    pnl: 5000.0, day_change_val: 0, unrealised_pnl: 0, realised_pnl: 5000.0,
    account: ACCOUNT, source: 'live',
  };
}

async function _mockCommonEndpoints(page, rows) {
  await page.route('**/api/positions**', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify(_positionsBody(rows)),
    });
  });

  await page.route('**/api/instruments**', (route) => {
    route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        cycle_date: '2026-09-29', count: 1,
        items: [{ s: SYMBOL, e: 'NFO', t: 'CE', ls: 50, ts: 0.05, u: UNDERLYING, x: FUTURE_EXPIRY, k: 25000 }],
      }),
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
        underlying: UNDERLYING, spot: 25100, spot_prev_close: 24900,
        legs: (body?.legs ?? []).map(l => ({ ...l, greeks: _greeks })),
        payoff: [
          { spot: 24000, today_value: -100, expiry_value: -100 },
          { spot: 25100, today_value: 500, expiry_value: 500 },
          { spot: 26000, today_value: 900, expiry_value: 900 },
        ],
        risk: { breakevens: [24800] }, breakevens: [24800],
        pnl_at_spot: 500, exp_pnl_at_spot: 500,
        dte: 15, iv: 0.18, aggregate_greeks: _greeks,
      }),
    });
  });

  await page.route('**/api/quotes/stream', async (route) => {
    route.fulfill({ status: 200, contentType: 'text/event-stream', body: 'event: heartbeat\ndata: {}\n\n' });
  });
}

test.describe('Derivatives Legs grid — closed-position checkbox is a real, toggleable control', () => {
  test('closed leg checkbox is enabled (not disabled), visually undimmed, and toggling it excludes/re-includes its realised P&L from the TOTAL', async ({ page }) => {
    await loginAsAdmin(page);
    await _mockCommonEndpoints(page, [_closedLegRow()]);

    await page.goto(DERIV_URL, { waitUntil: 'domcontentloaded' });

    const legsGrid = page.locator('.cand-grid');
    await expect(legsGrid).toBeVisible({ timeout: 15_000 });

    const closedRow = page.locator('.cand-row.cand-closed').first();
    await expect(closedRow).toBeVisible({ timeout: 15_000 });

    const checkbox = closedRow.locator('.cand-pin-cb input[type="checkbox"]');
    await expect(checkbox).toBeVisible();

    // ── 1. Not disabled, checked by default (derivative legs default ON). ──
    await expect(checkbox).toBeEnabled();
    await expect(checkbox).toBeChecked();

    // ── 2. Visual fix pin — the row's OWN opacity is no longer dimmed to
    //      0.45 (the bug); a genuinely non-pinned cell in the same row
    //      (the LTP numeric cell) still carries the intentional dim, so
    //      this isn't a blanket "closed rows aren't dimmed anymore"
    //      regression. ──
    const rowOpacity = await closedRow.evaluate((el) => getComputedStyle(el).opacity);
    expect(Number(rowOpacity)).toBeCloseTo(1, 2);

    const ltpCellOpacity = await closedRow.locator('.leg-ltp').first().evaluate((el) => getComputedStyle(el).opacity);
    expect(Number(ltpCellOpacity)).toBeCloseTo(0.45, 2);

    // ── 2b. 2026-12-02 fix (pinned-column bleed-through regression) —
    //      the symbol cell is a STICKY PINNED cell whose own composited
    //      background must stay fully opaque so a scrolled numeric cell
    //      never shows through underneath it. The original 2026-12-01
    //      fix dimmed it to 0.45 along with every other direct child
    //      (minus the checkbox), which reopened that bleed-through bug on
    //      every closed row — it must now read fully opaque, exactly
    //      like an open row's symbol cell. Checkbox/pos-state/account are
    //      the other pinned cells and get the identical treatment (see
    //      derivatives_pinned_column_opacity_audit.spec.js for the full
    //      pinned-cell opacity sweep). ──
    const symCellOpacity = await closedRow.locator('.cand-sym-acct').first().evaluate((el) => getComputedStyle(el).opacity);
    expect(Number(symCellOpacity)).toBeCloseTo(1, 2);

    // Checkbox cell itself must not be dimmed either.
    const cbCellOpacity = await closedRow.locator('.cand-pin-cb').first().evaluate((el) => getComputedStyle(el).opacity);
    expect(Number(cbCellOpacity)).toBeCloseTo(1, 2);

    // ── 3. The TOTAL P&L cell starts at this leg's booked P&L ("5K"). ──
    const totalPnlCell = page.locator('.cand-row-total .cand-pnl').nth(1);
    await expect(totalPnlCell).toHaveText('5K', { timeout: 10_000 });

    // ── 4. Unchecking a CLOSED leg is a real, functional toggle — the
    //      TOTAL drops to 0 once its realised P&L is excluded. ──
    await checkbox.click();
    await expect(checkbox).not.toBeChecked();
    await expect(totalPnlCell).toHaveText('0.00', { timeout: 10_000 });

    // ── 5. Re-checking restores it — proves this is a genuine toggle, not
    //      a one-way visual artifact. ──
    await checkbox.click();
    await expect(checkbox).toBeChecked();
    await expect(totalPnlCell).toHaveText('5K', { timeout: 10_000 });
  });

  test('regression pin — the underlying-anchor row checkbox stays disabled + checked', async ({ page }) => {
    await loginAsAdmin(page);
    await _mockCommonEndpoints(page, [_closedLegRow()]);

    await page.goto(DERIV_URL, { waitUntil: 'domcontentloaded' });

    const legsGrid = page.locator('.cand-grid');
    await expect(legsGrid).toBeVisible({ timeout: 15_000 });

    const anchorCheckbox = page.locator('.cand-row-underlying-anchor input[type="checkbox"]');
    const count = await anchorCheckbox.count();
    if (count === 0) {
      test.skip(true, 'underlying-anchor row not rendered for this fixture (no resolvable spot) — nothing to regress');
      return;
    }
    await expect(anchorCheckbox).toBeDisabled();
    await expect(anchorCheckbox).toBeChecked();
  });
});
