import { decomposeSymbol, guessExpiryYmdFromSymbol } from './decomposeSymbol.js';
import { baseDayPnlForPosition, currentTotalProfit } from './nav.js';
import { getInstrument as _getInstrumentDefault, hasFNO as _hasFNODefault } from './instruments.js';
import { tradingSessionDateIST, isPastExpiryFreezeWindow, lastWeekdayIsoBefore } from '../dateFormat.js';

// Structural tail regexes mirroring decomposeSymbol's own _OPT_MONTHLY /
// _OPT_WEEKLY shapes (YY+MON+strike+CE/PE, or YY+month-code+DD+strike+
// CE/PE) but deliberately NOT anchored to a pure-letters root (unlike
// decomposeSymbol's strict regexes) — only anchored at the CE/PE suffix —
// so they still recognise real Kite symbols whose root contains digits or
// punctuation (e.g. a monthly on M&M / BAJAJ-AUTO) that decomposeSymbol's
// strict root pattern rejects.
//
// Monthly is UNAMBIGUOUS regardless of root shape: the 3-letter month code
// always separates the year from the strike, so the strike capture group
// here is safe to use directly even when decomposeSymbol itself failed.
const _OPT_MONTHLY_TAIL = /\d{2}[A-Z]{3}(\d+(?:\.\d+)?)(CE|PE)$/i;
// Weekly has NO letter separator (year+month-code+day+strike are all
// digits run together) — genuinely ambiguous on a digit-bearing root
// (see _isValidParsedDay below), so this is used only to DETECT the shape,
// never to extract a strike from it directly.
const _OPT_WEEKLY_TAIL  = /\d{2}[1-9OND]\d{2}(\d+(?:\.\d+)?)(CE|PE)$/i;

/**
 * decomposeSymbol's weekly regex has no way to know where a digit-bearing
 * root (e.g. NIFTYNXT50) ends, so on such roots it still "succeeds"
 * structurally but silently mis-splits the digit run — e.g.
 * NIFTYNXT5025624400CE parses as root="NIFTYNXT", yy="50", monCode="2",
 * dd="56" (an impossible day-of-month), strike="24400", instead of the
 * true root="NIFTYNXT50", yy="25", monCode="6", dd="24", strike="400".
 * A day outside 1-31 is a reliable tripwire for this misparse — reject
 * the primary decomposeSymbol result so the caller falls through to the
 * ambiguity check below instead of trusting the garbage split.
 * @param {{ kind: string, month: string|null }} d
 * @returns {boolean}
 */
function _isValidParsedDay(d) {
  if (d?.kind !== 'opt') return true;
  const isMonthly = /^\d{2}[A-Z]{3}$/.test(d?.month || '');
  if (isMonthly) return true; // monthly form has no day component
  const dd = Number(String(d?.month || '').slice(-2));
  return Number.isFinite(dd) && dd >= 1 && dd <= 31;
}

/**
 * Shared expiry-day P&L helper — single source of truth used by the
 * derivatives-page Snapshot Exp P&L column, the payoff overlay legs
 * TOTAL row, AND the NavStrip P pill slot 3.
 *
 * Operator 2026-07-01: "use the same number to update p 3 values in
 * navstrip." Formerly each surface had its own inline math; small
 * divergences (strike-parse regex, sign convention on shorts) drifted
 * the numbers between the three views. Consolidating the compute keeps
 * them locked.
 *
 * Contract:
 *   - Options: `(intrinsic − avg_cost) × qty` where intrinsic is the
 *     option's payoff at spot (max(0, spot − strike) for CE, mirror for PE).
 *     qty preserves its signed sense from Kite (positive long / negative short)
 *     so writing a call yields negative-qty × negative-intrinsic-delta
 *     surfaces the credit correctly.
 *   - Futures + equity: `(spot − avg_cost) × qty` — no time value to strip,
 *     P&L tracks spot 1:1.
 *
 * Returns null when the input is unusable (spot missing / non-positive,
 * qty=0, strike/opt_type unparseable for options). The caller decides how
 * to render "—" for null rows. avg_cost=0 is valid (Kite returns 0 for
 * fresh intraday fills) — full intrinsic value is profit when cost=0.
 *
 * Strike/opt_type parsing: prefers backend leg analytics when supplied,
 * else falls back to `decomposeSymbol` (the shared weekly/monthly Kite
 * tradingsymbol parser — NOT an inline regex, which misparsed weekly
 * symbols like NIFTY2592324000CE by greedily capturing the whole numeric
 * run as the strike).
 *
 * @param {{ symbol: string, qty?: number|string, quantity?: number|string, avg_cost?: number|string, average_price?: number|string, kind: 'opt'|'fut'|'eq'|string }} c
 * @param {number|null|undefined} spot   underlying spot for intrinsic calculation
 * @param {Record<string, {strike?: number, opt_type?: string}>} [legAnalyticsBySymbol]
 *   optional map of symbol → backend leg analytics (strike + opt_type
 *   from strategy-analytics response) — preferred over decomposeSymbol
 *   when available.
 * @returns {number|null}
 */
export function expiryPnl(c, spot, legAnalyticsBySymbol = {}) {
  if (spot == null || !isFinite(Number(spot)) || Number(spot) <= 0) return null;
  const qty  = Number(c?.qty  ?? c?.quantity       ?? 0);
  const cost = Number(c?.avg_cost ?? c?.average_price ?? 0);
  if (!qty) return null;
  const S = Number(spot);
  if (c?.kind === 'opt') {
    const sym = String(c?.symbol || '');
    const lg = legAnalyticsBySymbol?.[sym];
    let K = lg?.strike ?? null;
    let opt = lg?.opt_type ?? null;
    if (K == null || !opt) {
      // Primary: decomposeSymbol — the shared weekly/monthly Kite
      // tradingsymbol parser (correctly handles NIFTY2592324000CE-style
      // weekly symbols, unlike the old inline regex which greedily
      // captured the whole numeric run as the strike). _isValidParsedDay
      // rejects weekly results with an impossible day-of-month, which
      // signals a digit-bearing-root misparse (see NIFTYNXT50 above).
      const d = decomposeSymbol(sym);
      if (d.kind === 'opt' && d.strike != null && d.optType && _isValidParsedDay(d)) {
        K = d.strike; opt = d.optType;
      } else {
        // decomposeSymbol couldn't parse this symbol against its strict
        // pure-letters-root regexes (or produced a semantically-invalid
        // weekly day). Three remaining cases, tried in order:
        const monthlyTail = _OPT_MONTHLY_TAIL.exec(sym);
        const weeklyTail  = _OPT_WEEKLY_TAIL.exec(sym);
        if (monthlyTail) {
          // 1. Monthly-shaped tail (YY+3-letter-month+strike+CE/PE) — the
          //    3-letter month unambiguously separates year from strike
          //    regardless of what precedes it, so the root can contain
          //    digits/punctuation (M&M, BAJAJ-AUTO) and this is still
          //    safe to use directly.
          K = Number(monthlyTail[1]); opt = monthlyTail[2].toUpperCase();
        } else if (weeklyTail) {
          // 2. Weekly-shaped tail with no letter separator between the
          //    year/day-code and the strike — genuinely ambiguous on a
          //    digit-bearing root (can't tell where root digits end and
          //    year/day/strike digits begin). Do not guess: K/opt stay
          //    null and the function returns null below rather than risk
          //    merging the day-code and strike into one garbage number.
        } else {
          // 3. No Kite year/month encoding at all — a short synthetic /
          //    simplified symbol (unit-test fixtures, ad-hoc draft rows).
          //    Safe to use the original unconstrained bare-suffix regex.
          const m = /(\d+(?:\.\d+)?)(CE|PE)$/i.exec(sym);
          if (m) { K = Number(m[1]); opt = m[2].toUpperCase(); }
        }
      }
    }
    if (K == null || !opt) return null;
    const intrinsic = opt === 'CE' ? Math.max(0, S - K) : Math.max(0, K - S);
    return (intrinsic - cost) * qty;
  }
  // futures + equity: P&L tracks spot 1:1.
  return (S - cost) * qty;
}

/**
 * Whether `average_price` (after a partial close) is assumed to be
 * cost-basis (unchanged entry cost) rather than breakeven-folded
 * (Kite re-averaging the remaining qty against realised P&L on the
 * closed portion). Flagged decision (plan default): cost-basis = true.
 *
 * Centralised here as the SINGLE flip point — per the operator's
 * pending empirical live-account check (buy+partial-sell same symbol,
 * inspect Kite's reported `average_price` on the remainder), change
 * this one constant if the check finds breakeven-folded instead.
 */
export const AVG_PRICE_IS_COST_BASIS = true;

/**
 * Unified expiry-projected P&L for a position, including the realised
 * portion from any same-day partial/full close — the single shared
 * implementation for both the Pulse/NavStrip/Snapshot path
 * (`portfolioStore.svelte.js`) and the Legs/Expiry-tab path
 * (`derivatives/pageLoad.js`'s `splitClosedReopened`-based split).
 *
 * Cost-basis assumption (`AVG_PRICE_IS_COST_BASIS = true`, the default):
 * `average_price` already reflects the original entry cost, unaffected
 * by any same-day partial close, so the realised P&L on the closed
 * portion must be added on top of the unrealised expiry value computed
 * from the *remaining* qty at `avg_cost`:
 *   result = expiryPnl(remaining qty @ avg_cost, spot) + realised
 *
 * Breakeven-folded assumption (flip `AVG_PRICE_IS_COST_BASIS` to false):
 * Kite has already folded the realised gain/loss into `average_price` for
 * the remainder, so adding `realised` again would double-count:
 *   result = expiryPnl(remaining qty @ avg_cost, spot)
 *
 * `realised` is read directly from the backend-provided field (reliable
 * per-row on every broker, including Groww which hardcodes
 * `overnight_quantity=0` and MCX/intraday partial closes) rather than
 * being reconstructed from `overnight_quantity`/day-buy/day-sell legs —
 * this is what makes the two formerly-diverging implementations unify
 * without re-deriving realised P&L per call site.
 *
 * The `pnl` (lifetime P&L) fallback applies ONLY on the qty===0 (fully
 * closed) branch, where pnl legitimately equals the realised total. On an
 * open leg (qty!==0), falling back to lifetime `pnl` when `realised` is
 * absent would double-count against the unrealised component already
 * baked into `expiryPnl`'s intrinsic-value calculation — callers must NOT
 * pre-merge `pnl` into `realised` before calling this function.
 *
 * @param {{ symbol: string, qty?: number|string, quantity?: number|string, avg_cost?: number|string, average_price?: number|string, kind: 'opt'|'fut'|'eq'|string, realised?: number|string|null, pnl?: number|string|null }} c
 * @param {number|null|undefined} spot
 * @param {Record<string, {strike?: number, opt_type?: string}>} [legAnalyticsBySymbol]
 * @returns {number|null}
 */
export function expiryPnlWithRealised(c, spot, legAnalyticsBySymbol = {}) {
  const qty = Number(c?.qty ?? c?.quantity ?? 0);
  const realisedField = c?.realised;
  const realised = (realisedField != null && isFinite(Number(realisedField))) ? Number(realisedField) : 0;
  if (!qty) {
    // Fully closed today (no remaining qty) — the whole expiry-day value
    // IS the realised P&L; nothing left to mark at spot.
    //
    // Trust `realised` only when it's non-zero — mirrors nav.js's
    // currentTotalProfit()/the backend's resolve_realised_unrealised
    // both-zero-fields-fall-back-to-`pnl` convention exactly. Kite is
    // documented (PULSE_SPEC.md) to ship `realised: 0` ALONGSIDE a real
    // non-zero `pnl` on settlement/full-close — treating a present-but-zero
    // `realised` as authoritative (the old behavior) silently dropped that
    // pnl and under-reported the closed leg's Exp P&L (confirmed root cause
    // of the NavStrip-vs-Snapshot divergence audit, worked example: overnight
    // short 150 NIFTY CE bought back 75 today, realised=0/pnl=3750 → old
    // code returned 0 instead of 3750).
    if (realised) return realised;
    const pnlField = c?.pnl;
    if (pnlField != null && isFinite(Number(pnlField))) return Number(pnlField);
    // Neither field usable for a real value — 0 is a legitimate answer when
    // `realised` was explicitly supplied (even as 0); null only when the row
    // carries NEITHER field at all (genuinely unusable, not "flat zero").
    return (realisedField != null && isFinite(Number(realisedField))) ? realised : null;
  }
  const ev = expiryPnl(c, spot, legAnalyticsBySymbol);
  if (ev == null) return null;
  return AVG_PRICE_IS_COST_BASIS ? ev + realised : ev;
}

// ─────────────────────────────────────────────────────────────────────────────
// splitClosedReopened + buildPositionRowFromBroker — moved here from
// derivatives/pageLoad.js (2026-09 SSOT fix) so portfolioStore.svelte.js can
// import the SAME precise partial/full-close realised-P&L derivation the
// derivatives Snapshot grid already used, without a derivatives-page
// dependency. pageLoad.js re-exports both names unchanged so existing call
// sites (+page.svelte, pageLoad.test.js) are unaffected. Logic below is
// UNCHANGED from the original — only the file it lives in moved.
// ─────────────────────────────────────────────────────────────────────────────

/**
 * Map a raw broker position row into the internal position shape.
 * Does NOT split closed-reopened rows — callers pass the result through
 * splitClosedReopened if needed.
 *
 * @param {any} p  - raw broker position object
 * @param {'live'|'sim'} source
 * @returns {object}
 */
export function buildPositionRowFromBroker(p, source) {
  const sym = String(p?.tradingsymbol || p?.symbol || '').toUpperCase();
  return {
    symbol:   sym,
    account:  String(p?.account || ''),
    // Preserved as-is (2026-09 fix) — previously dropped, so any downstream
    // consumer that needs to distinguish e.g. NFO vs MCX vs BFO vs CDS per
    // row (F&O predicate, GTT routing, exchange-specific lot handling) had
    // no way to read it back off a normalised row.
    exchange: p?.exchange != null ? String(p.exchange) : null,
    qty:      Number(p?.quantity || 0),
    // lots / lot_size — new backend fields (quantity is now always contracts).
    // lots = integer lot count for display; lot_size = contracts per lot.
    // Preserved as-is (null when absent) so lotsForRow can use the fast path.
    lots:     p?.lots     != null ? Number(p.lots)     : null,
    lot_size: p?.lot_size != null ? Number(p.lot_size) : null,
    source,
    avg_cost: p?.average_price != null ? Number(p.average_price) : null,
    ltp:      p?.last_price    != null ? Number(p.last_price)    : null,
    prev_close: Number(p?.prev_close) || null,
    // model_price (2026-12-03) — raw per-leg model-derived fair value from
    // the frozen-vol Black-Scholes/Black-76 reprice (`PositionRow.
    // model_price`, backend/api/schemas.py). Null (never fabricated) for
    // equity rows and for an F&O leg the backend's reprice couldn't
    // resolve this cycle — same missing-vs-zero convention as every other
    // field in this whitelist.
    model_price: p?.model_price != null ? Number(p.model_price) : null,
    // Poll-time underlying spot, stamped by the backend's option-Greeks
    // enrichment pass (_enrich_position_greeks, positions.py) on BOTH the
    // live-fetch and closed-hours-snapshot paths — 0.0 default when unset
    // (qty=0 rows, or futures, which the enrichment loop skips). Required
    // by the extrinsic formula's poll-consistent anchor (legExtrinsicDisplay
    // above) so the exp-P&L term and the MTM term share the same point in
    // time, not a live tick vs a stale poll.
    underlying_ltp: p?.underlying_ltp != null ? Number(p.underlying_ltp) : 0,
    // underlying_anchor_contract (2026-12-01) — the REAL settlement-cycle
    // futures tradingsymbol `underlying_ltp` above was priced against
    // (e.g. "GOLD26FEBFUT" anchoring a December GOLD option — GOLD/GOLDM/
    // SILVER/SILVERM futures trade on a wider cycle than their options).
    // Sibling field on the same backend schema/enrichment pass as
    // underlying_ltp (backend/api/schemas.py, positions.py:_compute_greeks);
    // same None-when-unresolved convention — never fabricated. Consumed by
    // resolveUnderlying.js's resolveDisplayUnderlyingTs/pickHeldAnchorContract
    // so the Legs anchor row, Snapshot grid and CSV export price off the
    // SAME contract the Payoff overlay's marker already does.
    underlying_anchor_contract: p?.underlying_anchor_contract != null
      ? String(p.underlying_anchor_contract).toUpperCase()
      : null,
    pnl:      p?.pnl != null ? Number(p.pnl) : 0,
    realised: p?.realised != null ? Number(p.realised) : 0,
    // unrealised is left undefined (not defaulted to 0) when the backend
    // doesn't ship it — currentTotalProfit()/baseDayPnlForPosition() in
    // nav.js require BOTH realised and unrealised to be present+finite
    // before preferring realised+unrealised over the pnl fallback; a
    // premature 0 default here would silently switch that formula on.
    unrealised: p?.unrealised != null ? Number(p.unrealised) : undefined,
    day_change_val: p?.day_change_val != null ? Number(p.day_change_val) : 0,
    day_pnl: p?.day_pnl != null ? Number(p.day_pnl) : null,
    chg_pct: p?.day_change_percentage != null ? Number(p.day_change_percentage) : null,
    overnight_quantity: Number(p?.overnight_quantity || 0),
    day_buy_quantity:   Number(p?.day_buy_quantity || 0),
    day_sell_quantity:  Number(p?.day_sell_quantity || 0),
    day_buy_value:      Number(p?.day_buy_value || 0),
    day_sell_value:     Number(p?.day_sell_value || 0),
    prev_settlement_pnl: p?.prev_settlement_pnl != null ? Number(p.prev_settlement_pnl) : null,
    // baseline_stale (2026-11 Day P&L audit) — True when prev_settlement_pnl
    // above is null because of a daily_book snapshot-writer gap (broker
    // confirms a non-zero overnight carry-over, no baseline resolved), not
    // a genuine new position. Must travel alongside prev_settlement_pnl so
    // nav.js's baseDayPnlForPosition/isBaselineGap see it on this
    // normalised row too — same reasoning as that field's own comment.
    baseline_stale:  p?.baseline_stale === true,
    // Position-state fields (2026-10 fix) — previously dropped by this
    // whitelist, so the derivatives Legs grid's pipeline
    // (buildCandidatePositions in pageLoad.js) never saw them even
    // though the backend has shipped them on PositionRow all along.
    // MarketPulse/PerformancePage read the SAME field names directly off
    // their own (differently-sourced) row objects — see
    // positionStateBadge.js for the shared priority/glyph logic every
    // consumer now funnels through. `pair_group_key` is the backend's
    // auto-detected lot-waterfall pairing; `has_gtt`/`is_orphan` are
    // backend-computed booleans.
    is_orphan:       p?.is_orphan === true,
    pair_group_key:  p?.pair_group_key ?? null,
    has_gtt:         p?.has_gtt === true,
    // product (2026-11 real-money audit fix) — same whitelist-drop class
    // as the fields above: previously missing entirely, so the
    // derivatives Legs grid's close-ticket opener (`closePosition` in
    // +page.svelte) had no way to pre-fill the real product (MIS/NRML/
    // CNC) and silently defaulted every close to NRML. `splitClosedReopened`
    // spreads this row verbatim, so the field survives the closed/
    // reopened split and the lot-pairing split untouched.
    product:         p?.product != null ? String(p.product).toUpperCase() : null,
  };
}

/**
 * Split a broker-consolidated position into separate display rows
 * when it had intraday close/reopen activity.
 *
 * Trigger (Variant 1, with partial-reduction): `overnight ≠ 0` AND
 * (`day_buy > 0` OR `day_sell > 0`).
 *
 * The split produces:
 *   - Closed row  — qty = 0, P&L = realised on the closed portion.
 *   - Open row    — qty = current_qty, P&L = unrealised on what remains.
 *
 * Sum of the two rows' Day P&L equals the original total day change.
 *
 * @param {any} p  - normalised position row (buildPositionRowFromBroker output)
 * @returns {any[]}
 */
/**
 * Compute the weighted average exit price for the closed portion.
 * Long positions exit via sells; short positions exit via buys.
 * @param {number} oq   overnight_quantity
 * @param {number} dbq  day_buy_quantity
 * @param {number} dsq  day_sell_quantity
 * @param {number} dbv  day_buy_value
 * @param {number} dsv  day_sell_value
 * @returns {number}
 */
function _exitPrice(oq, dbq, dsq, dbv, dsv) {
  if (oq > 0) return dsq > 0 ? dsv / dsq : 0;
  return dbq > 0 ? dbv / dbq : 0;
}

/**
 * Day P&L on the closed portion.
 * Long: (exit − prev_close) × closedQty. Short: (prev_close − exit) × closedQty.
 * @param {number} oq          overnight_quantity
 * @param {number} exitPrice
 * @param {number} close       prev_close
 * @param {number} closedQty
 * @returns {number}
 */
function _closedDayPnl(oq, exitPrice, close, closedQty) {
  return oq > 0
    ? (exitPrice - close) * closedQty
    : (close - exitPrice) * closedQty;
}

/**
 * Lifetime P&L attributable to the closed (overnight) portion.
 *
 * When broker already closed the whole position (brokerQty=0) use p.pnl
 * directly — Kite's `pnl` is confirmed reliable (realised+unrealised,
 * lifetime) even though `realised` itself is routinely 0 (documented
 * Kite quirk, see expiryPnlWithRealised above).
 *
 * Sign-flip fix (2026-11-27 live incident, account/symbol masked —
 * GOLD put, overnight long carried 3 days, closed via day sells that
 * EXCEEDED the overnight quantity, flipping the position net short):
 * once today's closing-direction quantity (`dsq` for a long, `dbq` for
 * a short) EXCEEDS the overnight quantity, Kite overwrites
 * `average_price` to the blended price of ALL of today's
 * closing-direction fills — not the true original entry price of the
 * now-closed overnight batch. `exitPrice` is computed the exact same
 * way (day_sell_value / day_sell_quantity for a long), so in this
 * scenario `exitPrice` and `avgCost` become numerically IDENTICAL,
 * collapsing the plain `(exitPrice − avgCost) × closedQty` formula to
 * exactly 0 — silently erasing the entire realised loss/gain on the
 * overnight-closed portion while the position still shows as "open"
 * (brokerQty !== 0) with a small residual in the opposite direction.
 *
 * Robust path (used whenever a flip is detected, i.e. `brokerQty > 0`
 * AND the closing-direction day quantity exceeds the overnight
 * quantity): back-solve the closed portion from Kite's own lifetime
 * `pnl` (reliable through a flip — confirmed via live daily_book
 * snapshots) minus the current mark on whatever remains open, using
 * `avgCost` as THAT remainder's own entry (self-consistent with
 * Kite's own post-flip accounting — the same blended price it already
 * uses for both `average_price` and `exitPrice`).
 *
 * Confirmed mathematically equivalent to the plain arithmetic formula
 * whenever NO flip has occurred (avgCost is still the true original
 * entry): `pnl = realised_on_closed_portion + (lastPrice − avgCost) ×
 * remainingQty`, so `pnl − (lastPrice − avgCost) × remainingQty` always
 * recovers the same realised-on-closed-portion value the arithmetic
 * formula computes directly — verified against real (non-flipped)
 * daily_book snapshots (Nov24/25/26 GOLD26NOV125000PE rows) before
 * shipping. Reduces to the brokerQty===0 branch exactly when
 * remainingQty is 0.
 *
 * @param {number} brokerQty     Math.abs(p.qty)
 * @param {number} pnl           p.pnl
 * @param {number} oq             overnight_quantity
 * @param {number} exitPrice
 * @param {number} avgCost       p.avg_cost
 * @param {number} closedQty
 * @param {number} dayCloseQty   day_sell_quantity (oq>0) or day_buy_quantity (oq<0) —
 *   the full day quantity transacted in the closing direction, used only to
 *   detect a sign flip (may exceed closedQty = min(|oq|, dayCloseQty)).
 * @param {number} remainingQty  signed p.qty — the currently open residual
 *   (0 when perfectly flat, opposite sign from `oq` when flipped).
 * @param {number} lastPrice     p.ltp — current mark for the remainder.
 * @returns {number}
 */
function _closedLifetimePnl(
  brokerQty, pnl, oq, exitPrice, avgCost, closedQty,
  dayCloseQty = closedQty, remainingQty = 0, lastPrice = null,
) {
  if (brokerQty === 0) return pnl;
  const overnightAbs = Math.abs(oq);
  const flipped = dayCloseQty > overnightAbs;
  if (flipped && avgCost && lastPrice != null && isFinite(Number(lastPrice))) {
    const unrealisedOnRemainder = (Number(lastPrice) - avgCost) * remainingQty;
    return pnl - unrealisedOnRemainder;
  }
  return oq > 0
    ? (exitPrice - avgCost) * closedQty
    : (avgCost - exitPrice) * closedQty;
}

/**
 * Force `row.prev_settlement_pnl` so that `baseDayPnlForPosition(row) ===
 * targetDayPnl` exactly, regardless of whether `currentTotalProfit(row)`
 * resolves via `realised+unrealised` or the `pnl` fallback. Used for the
 * "open" half of a closed/reopened split, whose Day P&L is computed
 * independently (`open_dcv` / `baseDayPnlForPosition(p) - closed_day_pnl`)
 * and must not silently diverge depending on which total-profit field pair
 * the backend has populated on the pre-split row.
 *
 * Also clears `row.baseline_stale` (2026-11 Day P&L audit, 6D follow-up
 * fix): the caller's spread (`{...p, ...}`) carries the ORIGINAL row's
 * `baseline_stale` flag through onto this split piece. Since
 * `baseDayPnlForPosition` short-circuits on `isBaselineGap(row)` BEFORE
 * ever consulting `prev_settlement_pnl` (see nav.js), a forced row that
 * still read `baseline_stale: true` would silently defeat the very
 * baseline this function just computed — any later re-call to
 * `baseDayPnlForPosition(row)` (e.g. the derivatives page's
 * `_candDayPnl`, which runs on exactly these split pieces) would return
 * `baselineGapDayPnlSubstitute(row)` (the piece's own, already-forced
 * `pnl`) instead of `targetDayPnl`. Forcing an explicit, deliberate
 * baseline on this one derived piece genuinely resolves its gap — it is
 * no longer "unknown", so `baseline_stale` must read false here. The
 * ORIGINAL unsplit row `p` (passed to this function's caller) is never
 * mutated — only the split piece built from a spread of it.
 * @param {any} row
 * @param {number} targetDayPnl
 * @returns {any} the same row, mutated
 */
function _forceBaseline(row, targetDayPnl) {
  row.prev_settlement_pnl = currentTotalProfit(row) - targetDayPnl;
  row.baseline_stale = false;
  return row;
}

/**
 * Entry/exit price + direction for an intraday round-trip (overnight_quantity
 * === 0, both day_buy_quantity and day_sell_quantity > 0 — the position was
 * opened AND partially/fully closed within today's session). Also the path
 * for every Groww row, which hardcodes overnight_quantity=0 regardless of
 * whether the position is actually overnight.
 * @param {number} dbq
 * @param {number} dsq
 * @param {number} dbv
 * @param {number} dsv
 * @returns {{ entry: number, exit: number, closedQty: number, dir: 1|-1 }|null}
 */
function _intradayEntryExit(dbq, dsq, dbv, dsv) {
  const closedQty = Math.min(dbq, dsq);
  if (closedQty <= 0) return null;
  const buyPrice  = dbq > 0 ? dbv / dbq : 0;
  const sellPrice = dsq > 0 ? dsv / dsq : 0;
  // dir=1: net addition was long (bought more than sold) — opened via buys,
  // closed portion exited via sells. dir=-1: net addition was short.
  const dir = /** @type {1|-1} */ (dbq >= dsq ? 1 : -1);
  return {
    entry: dir === 1 ? buyPrice  : sellPrice,
    exit:  dir === 1 ? sellPrice : buyPrice,
    closedQty,
    dir,
  };
}

export function splitClosedReopened(p) {
  const oq  = Number(p.overnight_quantity || 0);
  const dbq = Number(p.day_buy_quantity   || 0);
  const dsq = Number(p.day_sell_quantity  || 0);
  const dbv = Number(p.day_buy_value      || 0);
  const dsv = Number(p.day_sell_value     || 0);
  const close = Number(p.prev_close ?? 0);

  if (dbq === 0 && dsq === 0) return [p];

  if (oq === 0) {
    // Intraday round-trip with no overnight carry — opened and (partially
    // or fully) closed today. Covers intraday partial closes AND every
    // Groww row (overnight_quantity hardcoded to 0 by that broker). No
    // prior-session close exists, so the closed portion's day P&L IS its
    // lifetime P&L (mirrors the "new position" Case-1 convention).
    const trip = _intradayEntryExit(dbq, dsq, dbv, dsv);
    if (!trip) return [p];
    const { entry, exit, closedQty, dir } = trip;
    const closed_lifetime_pnl = dir === 1
      ? (exit - entry) * closedQty
      : (entry - exit) * closedQty;

    const brokerQty = Math.abs(Number(p.qty || 0));
    if (brokerQty === 0) {
      // Fully closed today. Do NOT size the closed row on closedQty
      // (min(dbq,dsq)) alone — Groww hardcodes overnight_quantity=0 even
      // when a position genuinely carried overnight, so a position that
      // closed BOTH a hidden overnight portion AND an intraday round-trip
      // would have the overnight portion's P&L silently dropped if we only
      // counted the round-trip-sized closedQty (min(dbq,dsq) undersizes the
      // true realized amount whenever dbq !== dsq). `currentTotalProfit(p)`
      // (realised+unrealised when both present, else the pnl fallback — the
      // same SSOT baseDayPnlForPosition itself builds on) is the
      // authoritative total realized P&L for the whole (now-flat) position
      // — safe to use directly regardless of Groww's oq mislabeling, and
      // correct even when Groww ships realised+unrealised without a
      // top-level `pnl` field. `baseDayPnlForPosition(p)` on the ORIGINAL
      // unsplit row likewise already resolves Day P&L correctly against
      // whatever prev_settlement_pnl the backend supplied for this
      // (account,symbol) — the backend baseline join is keyed by
      // account+symbol, not by Groww's (untrustworthy) overnight_quantity
      // flag — so it correctly captures any real overnight carry that oq=0
      // hides.
      const wholeLifetimePnl = currentTotalProfit(p);
      const wholeDayPnl = baseDayPnlForPosition(p);
      return [_forceBaseline({
        ...p,
        qty: 0,
        pnl: wholeLifetimePnl,
        realised: wholeLifetimePnl,
        unrealised: 0,
        day_change_val: wholeDayPnl,
        _splitTag: 'closed',
      }, wholeDayPnl)];
    }
    const closedRow = {
      ...p,
      qty: 0,
      pnl: closed_lifetime_pnl,
      // realised/unrealised forced consistent with pnl on the closed row so
      // currentTotalProfit()/baseDayPnlForPosition() agree regardless of
      // which field pair the backend has populated (realised+unrealised vs
      // pnl-only) — otherwise the whole-position realised/unrealised
      // inherited via the spread above (attributable to the FULL position,
      // not just today's closed portion) would double-count now that the
      // backend reliably populates `unrealised` on every row.
      realised: closed_lifetime_pnl,
      unrealised: 0,
      // No prior-session baseline for the closed portion — it was opened
      // AND closed today, so Day P&L IS its lifetime P&L (base=0).
      prev_settlement_pnl: 0,
      day_change_val: closed_lifetime_pnl,
      _splitTag: 'closed',
    };

    const open_dcv_intraday = baseDayPnlForPosition(p) - closed_lifetime_pnl;
    const openRow = _forceBaseline({
      ...p,
      pnl: Number(p.pnl || 0) - closed_lifetime_pnl,
      realised: 0,
      day_change_val: open_dcv_intraday,
      _splitTag: 'open',
    }, open_dcv_intraday);
    return [closedRow, openRow];
  }

  const closed_qty = oq > 0 ? Math.min(oq, dsq) : Math.min(-oq, dbq);
  if (closed_qty <= 0) return [p];

  const exit_price       = _exitPrice(oq, dbq, dsq, dbv, dsv);

  const brokerQty        = Math.abs(Number(p.qty || 0));
  const avg_cost         = Number(p.avg_cost || 0);
  // Full day quantity transacted in the closing direction — may exceed
  // closed_qty (= min(|oq|, this)) whenever the position flips sign
  // intraday. Passed through so _closedLifetimePnl can detect the flip
  // and fall back to the pnl-based reconstruction (see its docstring).
  const day_close_qty    = oq > 0 ? dsq : dbq;
  const closed_lifetime_pnl = _closedLifetimePnl(
    brokerQty, Number(p.pnl || 0), oq, exit_price, avg_cost, closed_qty,
    day_close_qty, Number(p.qty || 0), p.ltp != null ? Number(p.ltp) : null,
  );

  if (brokerQty === 0) {
    // Fully closed today. Do NOT use _closedDayPnl's (exit − close) ×
    // closed_qty here — when the position also embeds a same-day round-trip
    // (dbq>0 stacked on top of the overnight close), day_sell_value/
    // day_sell_quantity blend the overnight-closing sells with the
    // round-trip sells into one weighted-average exit price, so multiplying
    // by closed_qty (correctly SIZED via min(oq,dsq), but priced against a
    // blended average) still produces a Day P&L that diverges from the
    // canonical baseline-diff formula (CLAUDE.md "Frontend Day P&L SSOT").
    // baseDayPnlForPosition(p) computed on the UNSPLIT row is authoritative
    // regardless of any blending, and sidesteps the `prev_close <= 0`
    // sentinel problem entirely since it doesn't reference `close` at all —
    // same fix pattern already used by the oq===0 fully-closed branch above.
    const wholeDay = baseDayPnlForPosition(p);
    return [_forceBaseline({
      ...p,
      qty: 0,
      pnl: closed_lifetime_pnl,
      realised: closed_lifetime_pnl,
      unrealised: 0,
      day_change_val: wholeDay,
      _splitTag: 'closed',
    }, wholeDay)];
  }

  const closed_day_pnl   = _closedDayPnl(oq, exit_price, close, closed_qty);
  const open_dcv = baseDayPnlForPosition(p) - closed_day_pnl;

  // Forcing realised/unrealised consistent with pnl (closed portion has no
  // remaining unrealised — qty=0) and forcing prev_settlement_pnl via
  // _forceBaseline means baseDayPnlForPosition(closedRow) = closed_day_pnl
  // regardless of which total-profit field pair the backend has populated.
  const closedRow = _forceBaseline({
    ...p,
    qty: 0,
    pnl: closed_lifetime_pnl,
    realised: closed_lifetime_pnl,
    unrealised: 0,
    day_change_val: closed_day_pnl,
    _splitTag: 'closed',
  }, closed_day_pnl);

  const openRow = _forceBaseline({
    ...p,
    pnl: Number(p.pnl || 0) - closed_lifetime_pnl,
    realised: 0,
    day_change_val: open_dcv,
    _splitTag: 'open',
  }, open_dcv);
  return [closedRow, openRow];
}

/**
 * Store-side SSOT wrapper: derive one raw broker position row's Exp P&L
 * using the SAME split-aware realised derivation the derivatives Snapshot
 * grid uses (splitClosedReopened → per-piece expiryPnlWithRealised, summed).
 *
 * This is the fix for the NavStrip-vs-Snapshot Exp P&L divergence: NavStrip
 * (portfolioStore.svelte.js) used to pass the raw, unsplit position straight
 * into expiryPnlWithRealised, trusting the broker's raw `realised` field —
 * which Kite documents as unreliable on same-day partial/full closes
 * (`realised: 0` alongside a real settlement `pnl`). Snapshot instead ran
 * every position through splitClosedReopened first, producing a precise
 * closed/open realised split. This function makes that same derivation
 * available to portfolioStore, computed once, so both surfaces agree.
 *
 * @param {any} rawRow  - raw broker position row (portfolioStore's `p`,
 *   still carrying its ORIGINAL Kite field names — quantity/average_price/
 *   overnight_quantity/day_buy_quantity/... — normalised internally via
 *   buildPositionRowFromBroker).
 * @param {'opt'|'fut'} kind
 * @param {number|null|undefined} anchor  underlying spot (options) or the
 *   contract's own price (futures) — see resolveExpiryAnchor. Only required
 *   when at least one split piece still carries a non-zero qty; ignored
 *   entirely for a row that split into an all-closed (qty=0) piece.
 * @returns {number|null}
 */
export function positionExpPnl(rawRow, kind, anchor) {
  const pieces = positionExpPnlPieces(rawRow, kind, anchor);
  if (pieces == null) return null;
  let sum = null;
  for (const v of pieces) {
    if (v != null && isFinite(Number(v))) sum = (sum ?? 0) + Number(v);
  }
  return sum;
}

/**
 * Per-piece variant of positionExpPnl (2026-09, Commit 5) — returns the
 * array of per-piece Exp P&L values (one entry per `splitClosedReopened`
 * output piece, IN THE SAME ORDER), instead of the pre-summed total.
 *
 * Exists so a page-level consumer that ALSO splits the same raw row via
 * `splitClosedReopened` (e.g. derivatives/pageLoad.js's
 * buildPagePositionRows) can zip its own split display rows against these
 * piece values index-for-index — both the store and the page call the
 * SAME pure `splitClosedReopened` on the SAME raw row, so piece `i` always
 * corresponds to the same display row on both sides. Matching by
 * (account, symbol) instead would be unsafe: Kite can report the same
 * symbol under the same account across two product types (NRML vs MIS),
 * which collide on that key but never split the same way.
 *
 * @param {any} rawRow
 * @param {'opt'|'fut'} kind
 * @param {number|null|undefined} anchor
 * @returns {Array<number|null>|null} null when kind is neither 'opt' nor
 *   'fut', or when at least one still-open piece needs an anchor that
 *   isn't available yet (mirrors positionExpPnl's existing null gate).
 */
export function positionExpPnlPieces(rawRow, kind, anchor) {
  if (kind !== 'opt' && kind !== 'fut') return null;
  const normRow = buildPositionRowFromBroker(rawRow, 'live');
  normRow.kind = kind;
  const pieces = splitClosedReopened(normRow);
  const needsAnchor = pieces.some(pc => Number(pc?.qty || 0) !== 0);
  if (needsAnchor && !(Number(anchor) > 0)) return null;
  return pieces.map(piece => expiryPnlWithRealised(piece, anchor));
}

/**
 * Anchor-price selection for Exp P&L / extrinsic valuation (§4 — futures
 * own-price valuation fix). Shared decision tree used by BOTH:
 *   - portfolioStore.svelte.js's _posTier2 (exp_pnl/extrinsic block)
 *   - derivatives/+page.svelte's _legExpPnlDisplay(c, spot)
 *
 * Options always value at the front-month root spot (the Exp P&L SSOT for
 * options — matches Snapshot / Legs TOTAL / the column tooltip). Futures
 * value at THEIR OWN contract's price — a future's Exp P&L only equals the
 * root's front-month spot when the held contract IS the front-month
 * future; a far-month future (e.g. CRUDEOIL in contango/backwardation)
 * must be valued on its own price, not the root's front-month resolution.
 *
 * Futures priority: own live tick > own polled LTP > root spot (last
 * resort — e.g. cold MCX cache with no tick and no polled LTP yet).
 *
 * @param {{ isOpt: boolean, rootSpot: number, ownLiveLtp?: number, ownPolledLtp?: number }} p
 * @returns {number}
 */
export function resolveExpiryAnchor({ isOpt, rootSpot, ownLiveLtp = 0, ownPolledLtp = 0 }) {
  if (isOpt) return rootSpot;
  if (ownLiveLtp > 0) return ownLiveLtp;
  if (ownPolledLtp > 0) return ownPolledLtp;
  return rootSpot;
}

// ─────────────────────────────────────────────────────────────────────────────
// Expired-but-held leg valuation (2026-09, GOLD/GOLDM chart-vs-Snapshot
// divergence fix). See derivatives/pageLoad.js's buildCandidatePositions for
// the `_expired: true` tag this predicate mirrors, and portfolioStore.svelte.js's
// _posTier2 for the Snapshot-side consumer.
// ─────────────────────────────────────────────────────────────────────────────

/**
 * True when a held (qty!==0) F&O contract has already expired.
 *
 * 2026-09 audit fix (Defect 2, post-ship): the original design treated
 * ANY instruments-cache lookup MISS as "expired" — this misclassified:
 *   - every BFO-listed instrument (SENSEX/BANKEX options) as permanently
 *     expired-and-frozen EVERYWHERE, since the backend's instruments
 *     endpoint never fetches the BFO exchange at all (see
 *     backend/api/routes/instruments.py's `_EXCHANGES` tuple) — a much
 *     WIDER blast radius than the derivatives-page-only bug this was
 *     meant to fix, since portfolioStore feeds NavStrip/Pulse/Snapshot/
 *     Legs TOTAL, not just the derivatives page.
 *   - every held F&O row app-wide during a cold-start / empty-list /
 *     one-exchange-download-failed window.
 * Fixed: a cache miss is NEVER treated as "expired" by itself. Three-
 * branch decision, in order:
 *   1. Instrument FOUND in cache → use its own precise expiry date,
 *      weekend-aware (`isPastExpiryFreezeWindow` — see that function's
 *      docstring in dateFormat.js) — the authoritative case.
 *   2. Instrument MISSING, but the cache has OTHER live F&O for this same
 *      root (`hasFNOFn(root)` true) — the relevant exchange WAS fetched,
 *      so a miss on this EXACT symbol means Kite has already dropped it
 *      from the live dump (its own documented behaviour for a settled
 *      contract). This confirms the contract's OWN expiry day has
 *      genuinely passed, but NOT by itself whether the freeze/grace
 *      window (next real weekday's 08:00 IST open) has also ended — a
 *      symbol-parsed guess (`guessExpiryYmdFromSymbol`) is month-end-
 *      biased and can wildly OVERestimate a commodity future's real
 *      (often early-month) expiry, so it's tightened down to
 *      `min(guess, lastWeekdayIsoBefore(sessionToday))` — the daily
 *      instruments refresh can only have purged a contract AFTER its own
 *      expiry day fully elapsed, so the real expiry is never later than
 *      the last real weekday before `sessionToday`. 2026-11-27 incident:
 *      without this tightening, a contract purged the very next session
 *      after a Friday expiry (GOLD26NOV, purged Saturday 08:00 IST) was
 *      unconditionally trusted as "expired" immediately — two full days
 *      before the real Monday 08:00 IST freeze-window boundary. The
 *      tightened candidate still correctly resolves "true" for a
 *      genuinely long-dead contract (e.g. GOLDM expiring on the 5th of
 *      a month, viewed weeks later) because on any WEEKDAY session the
 *      tightened `lastWeekdayIsoBefore(sessionToday)` candidate's own
 *      freeze boundary always lands exactly on `sessionToday` itself.
 *   3. Instrument MISSING and the cache has NOTHING for this root at all
 *      (BFO never fetched, cold start, or a failed download for that
 *      exchange) — the cache is NOT authoritative here, so there is no
 *      "confirmed gone" signal to tighten against. Fall back to the
 *      conservative symbol-parsed date guess (`guessExpiryYmdFromSymbol`,
 *      decomposeSymbol.js — reuses the SAME regexes already used to parse
 *      F&O symbols elsewhere, not a new mechanism), weekend-aware, instead
 *      of assuming expired. A miss now means "we don't know the lot size"
 *      or similar cache-dependent concerns, NOT "assume expired".
 *
 * Extracted here, PARAMETERIZED on both lookups (default to the real
 * `getInstrument`/`hasFNO`), so `portfolioStore.svelte.js`'s Snapshot
 * pipeline — which carries no `_expired` tag of its own (that's a page-
 * level annotation `derivatives/pageLoad.js` derives independently, via
 * this SAME function) — detects the IDENTICAL condition without
 * re-deriving a parallel, potentially-drifting version.
 *
 * @param {string} sym
 * @param {number} qty
 * @param {(sym: string) => {x?: string}|null} [getInstrumentFn]
 * @param {(root: string) => boolean} [hasFNOFn]
 * @returns {boolean}
 */
export function isExpiredHeldContract(sym, qty, getInstrumentFn = _getInstrumentDefault, hasFNOFn = _hasFNODefault) {
  if (!qty) return false;
  const inst = getInstrumentFn(sym);
  // Trading-session date (rolls over at 08:00 IST), NOT the bare calendar
  // date (see tradingSessionDateIST's own docstring for why). Operator
  // 2026-09-27: Exp P&L must stay a THEORETICAL mark-to-last-spot value
  // all the way through expiry-day close and the overnight closed window —
  // it must not collapse to the frozen actual/settled P&L (this function's
  // TRUE branch triggers exactly that collapse everywhere it's consumed:
  // the payoff chart, Legs grid, Snapshot grid, and NavStrip's P-pill) just
  // because the wall-clock calendar date ticked over at midnight, several
  // hours before the next trading session even opens. Computed ONCE and
  // passed explicitly to isPastExpiryFreezeWindow everywhere below (rather
  // than relying on that function's own default-parameter re-derivation)
  // so a test that mocks `tradingSessionDateIST()` always controls the
  // whole computation — a default-parameter expression inside
  // dateFormat.js itself would bind to the REAL (unmocked) function.
  const sessionToday = tradingSessionDateIST();
  if (inst) {
    return !!(inst.x && isPastExpiryFreezeWindow(inst.x, sessionToday));
  }
  const root = (decomposeSymbol(sym).root || '').toUpperCase();
  if (root && hasFNOFn(root)) {
    const guess = guessExpiryYmdFromSymbol(sym);
    const lastKnownWeekday = lastWeekdayIsoBefore(sessionToday);
    const candidate = guess && guess < lastKnownWeekday ? guess : lastKnownWeekday;
    return isPastExpiryFreezeWindow(candidate, sessionToday);
  }
  const guess = guessExpiryYmdFromSymbol(sym);
  return isPastExpiryFreezeWindow(guess, sessionToday);
}

/**
 * Frozen Exp P&L for an expired-but-still-held F&O leg (contract expired/
 * delisted from the instruments master but the broker hasn't squared this
 * position off yet). Its economic fate is sealed at whatever price it
 * actually settled at — re-deriving intrinsic value against a rolled-
 * FORWARD root spot (e.g. `_rootSpotCache[root]`, which resolves to the
 * CURRENT front-month future via `findNearestFuture` for MCX/CDS roots)
 * values it against an unrelated, still-moving contract instead of the
 * frozen settlement outcome.
 *
 * Uses `currentTotalProfit()` (nav.js) — the SAME canonical "current total
 * profit" primitive already used throughout this file (`_forceBaseline`)
 * and `nav.js`'s own Day P&L SSOT — rather than a raw broker `pnl` field
 * directly, per CLAUDE.md's Day P&L SSOT convention (raw `pnl` alone isn't
 * reliable across every broker; `currentTotalProfit` prefers
 * realised+unrealised and only falls back to `pnl` when both are exactly
 * zero/absent). A settled position's current total profit IS its final,
 * frozen economic outcome — nothing left to mark against any spot.
 *
 * @param {any} c row carrying (a subset of) pnl/realised/unrealised —
 *   loosely typed since callers pass several different row shapes
 *   (candidate/leg rows, raw broker rows, split pieces).
 * @returns {number}
 */
export function expiredLegFrozenPnl(c) {
  return currentTotalProfit(c);
}

/**
 * Per-piece Exp P&L for an expired-but-held raw broker row — mirrors
 * `positionExpPnlPieces`' split-then-value shape exactly (same
 * `splitClosedReopened` piece boundaries, so a page-level consumer that
 * splits the SAME raw row can still zip its own display rows against
 * these values index-for-index), but values each piece via
 * `expiredLegFrozenPnl` instead of `expiryPnlWithRealised(piece, anchor)`
 * — an expired contract has no live anchor to value against.
 * @param {any} rawRow
 * @returns {number[]}
 */
export function expiredPositionExpPnlPieces(rawRow) {
  const normRow = buildPositionRowFromBroker(rawRow, 'live');
  const pieces = splitClosedReopened(normRow);
  return pieces.map(piece => expiredLegFrozenPnl(piece));
}

/**
 * Sum of `expiredPositionExpPnlPieces` — the pre-summed total, mirroring
 * `positionExpPnl`'s relationship to `positionExpPnlPieces`.
 * @param {any} rawRow
 * @returns {number|null}
 */
export function expiredPositionExpPnl(rawRow) {
  const pieces = expiredPositionExpPnlPieces(rawRow);
  let sum = null;
  for (const v of pieces) {
    if (v != null && isFinite(Number(v))) sum = (sum ?? 0) + Number(v);
  }
  return sum;
}

/**
 * Per-leg Extrinsic value — `Exp P&L − MTM`, both terms evaluated on the
 * SAME poll-time snapshot so the subtraction isn't contaminated by a
 * tick-vs-poll skew (confirmed regression: ~₹2,000 phantom extrinsic on a
 * CRUDEOIL future from an unrelated spot tick landing between polls).
 * Single shared implementation used by BOTH:
 *   - portfolioStore.svelte.js's _posTier2 (aggregate + per-symbol/root)
 *   - derivatives/+page.svelte's _filteredExtrinsicByRoot / per-leg
 *     Extrinsic cell (Snapshot grid + Legs grid)
 * so a multi-account or multi-surface view can never double-count or
 * diverge on the same underlying data.
 *
 * §7 (operator-approved): extrinsic ("time value remaining") is an
 * options-only concept — futures and equity/proxy legs track spot 1:1
 * with no time-decay component, so `Exp P&L − MTM` is either
 * tautologically 0 (a future valued at its own price, by construction —
 * see resolveExpiryAnchor) or a meaningless root-spot-vs-own-price
 * artifact (equity/proxy hedges). Returns `null` (not-applicable, not
 * zero) for every non-option leg — same convention the EV column uses
 * for rows it can't compute, rendered as '—' by callers.
 *
 * `pollAnchor` MUST be the underlying's poll-time spot (backend's
 * `underlying_ltp` field, stamped by the same enrichment pass on both
 * the live and closed-hours-snapshot paths) — NOT a live/tick-driven
 * root spot, which is what `spot` means everywhere else in this file.
 * Passing a live spot here silently reintroduces the tick-vs-poll bug
 * this function was written to close.
 *
 * @param {{ symbol?: string, kind?: string, qty?: number|string, quantity?: number|string, avg_cost?: number|string, average_price?: number|string, ltp?: number|string|null }} c
 * @param {number|null|undefined} pollAnchor  underlying's poll-time spot (c's OWN poll-time ltp for the exp-P&L term's spot input)
 * @returns {number|null}
 */
export function legExtrinsicDisplay(c, pollAnchor) {
  if (c?.kind !== 'opt') return null;
  const qty = Number(c?.qty ?? c?.quantity ?? 0);
  if (!qty) return 0; // fully closed today — no time value remaining
  const ltp = Number(c?.ltp ?? 0);
  // Draft / provisional rows carry no real market price (ltp null/0) —
  // without this guard `expiryPnl(c, pollAnchor) - (0 - avg_cost)*qty`
  // would print a fabricated "extrinsic" number instead of '—'.
  if (!(ltp > 0)) return null;
  if (pollAnchor == null || !isFinite(Number(pollAnchor)) || Number(pollAnchor) <= 0) return null;
  const cost = Number(c?.avg_cost ?? c?.average_price ?? 0);
  const ev = expiryPnl({ symbol: String(c?.symbol || ''), qty, avg_cost: cost, kind: 'opt' }, pollAnchor);
  if (ev == null) return null;
  return ev - (ltp - cost) * qty;
}
