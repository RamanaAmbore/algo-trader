// NAV SSOT (2026-09 consolidation): the per-account NAV breakdown formula
// (v4) is computed EXCLUSIVELY by the backend now —
// `backend/api/algo/nav.py:compute_firm_nav()["by_account"]`, served via
// `GET /api/nav/by-account`. PerformancePage's NAV grid, NavCard's FIRM
// NAV panel (via /api/auth/firm-nav and /api/auth/me/nav), and the
// dashboard NAV chip (NavTab, via /api/auth/firm-nav) all ultimately read
// numbers derived from that one backend call — there is no parallel
// client-side NAV formula left in this file.
//
// This module used to also carry `navRowForAccount`/`navByAccount` — a
// client-side re-implementation of the v4 formula (removed 2026-09).
// That formula had already drifted from the backend's: it summed
// `unrealised` unconditionally (backend gates on qty != 0), it never
// added the `realised` leg at all (so a same-day full position exit
// silently vanished from NAV in the grid while showing correctly in
// NavCard), and it had no ticker-rescue fallback for stale/zero-LTP
// holdings rows. Eliminating the duplicate — not patching it to match —
// is the fix: any future formula revision now only touches nav.py.
//
// `navTotalRow` (below) is NOT a NAV formula — it's a pure row-summation
// helper for re-aggregating an already-server-computed per-account rows
// array into a TOTAL row after a client-side account filter is applied
// (e.g. PerformancePage's account picker). Safe to keep: summing
// already-correct numbers can't introduce drift.

import { isFOSymbol } from '$lib/data/derivativesMath.js';

// positionsPnlFiltered (below) excludes equity CNC/MIS positions so the
// P pill doesn't double-count with the H pill which covers holdings day MTM.
// Note: MIS-only equity intraday positions (bought+squared, never in holdings)
// are also excluded under this filter — acceptable for an F&O-primary book.
//
// 2026-09 R4 post-ship audit fix: classification used to be the exchange-set
// gate `FO_EXCHANGES = {NFO,MCX,CDS,BFO}` (removed — see git history if the
// exchange-based set is ever needed again), which silently excluded a
// Groww-sourced F&O row reporting `exchange:'NSE'` for an actual NFO
// contract. Now uses the shared `isFOSymbol` predicate (import above),
// same as every other F&O-classification site (Commit 7).

/**
 * Current total profit for a position row — `realised + unrealised` when
 * both are present and finite; falls back to the broker-combined `pnl`
 * field otherwise (Kite's native `pnl` is confirmed = realised+unrealised
 * per Zerodha's own forum statement, and this fallback also covers rows
 * from the persistent cache layer, closed-hours snapshots, and any
 * pre-deploy window where the split fields aren't yet populated).
 *
 * @param {{ realised?: number|null, unrealised?: number|null, pnl?: number|null }} p
 * @returns {number}
 */
export function currentTotalProfit(p) {
  const realised   = Number(p?.realised) || 0;
  const unrealised = Number(p?.unrealised) || 0;
  // Mirrors backend's resolve_realised_unrealised (pnl_math.py) EXACTLY:
  // only fall back to `pnl` when BOTH legs are exactly 0 (not split /
  // not populated). A legitimately-zero single leg (e.g. a fresh open
  // position with realised=0, unrealised>0) must NOT trigger the
  // fallback — must stay in lockstep with the backend rule or live and
  // closed-hours-served rows can silently disagree.
  if (realised || unrealised) {
    return realised + unrealised;
  }
  return Number(p?.pnl) || 0;
}

/**
 * Unrealized-only leg of a position row — the same missing-vs-zero
 * fallback rule as `currentTotalProfit` above (only fall back when
 * BOTH realised and unrealised are exactly 0), but returns just the
 * unrealized leg instead of the total.
 *
 * 2026-11-29 — built for PerformancePage.svelte's NAV card
 * Realized/Unrealized split: Historical Performance's own firm-wide
 * grand total already covers every REALIZED rupee the firm has ever
 * booked (per account+month, synced from the broker P&L ledger). Using
 * `currentTotalProfit` (realised+unrealised) here would double-count a
 * currently-open position's own `realised` leg (e.g. from an earlier
 * partial close) against that same figure once its trade date syncs
 * into Historical Performance. Only in the fallback case (split fields
 * genuinely unpopulated for this row/broker) is the whole `pnl` treated
 * as unrealized — the position is still open, so none of it can have
 * reached Historical Performance's ledger yet.
 *
 * @param {{ realised?: number|null, unrealised?: number|null, pnl?: number|null }} p
 * @returns {number}
 */
export function positionUnrealizedOnly(p) {
  const realised   = Number(p?.realised) || 0;
  const unrealised = Number(p?.unrealised) || 0;
  if (realised || unrealised) {
    return unrealised;
  }
  return Number(p?.pnl) || 0;
}

/**
 * True when a position row's `prev_settlement_pnl` is null NOT because the
 * position genuinely opened today, but because of a `daily_book` snapshot-
 * writer gap — the backend (`pnl_math.is_baseline_gap`) sets
 * `baseline_stale=true` on such a row when the broker confirms a non-zero
 * overnight carry-over (`overnight_quantity != 0`) yet no baseline row was
 * resolved. Row-level UI should render Day P&L as unavailable/stale for a
 * row where this returns true, instead of trusting `baseDayPnlForPosition`'s
 * numeric return for that row at face value — see that function's own doc
 * (and `baselineGapDayPnlSubstitute`) for what it returns on a gap.
 *
 * @param {{ baseline_stale?: boolean|null }} p
 * @returns {boolean}
 */
export function isBaselineGap(p) {
  return p?.baseline_stale === true;
}

/**
 * Day P&L contribution for a `baseline_stale` row — i.e. one where
 * `isBaselineGap(p)` is true, so the real base_pnl is genuinely unknown
 * (not a confirmed 0).
 *
 * Mirrors the backend's `pnl_math.baseline_gap_day_pnl_substitute`
 * EXACTLY (2026-11 6D audit fix, frontend mirror): a prior revision
 * short-circuited a flagged row's Day P&L contribution to a HARD 0.0 in
 * every aggregate (`baseDayPnlForPosition`, `portfolioStore.svelte.js`'s
 * rollups, the derivatives Snapshot/Legs/Payoff totals). That silently
 * collapsed a position that is genuinely losing real money today to "no
 * loss" in the very aggregate the critical-tier `loss-positions-total`
 * agent's `day_val`/`day_pct`/rate-of-change leaves read — the exact
 * direction CLAUDE.md's "Staleness indicator freeze rule" forbids ("any
 * degraded/failed fetch must freeze to last-known-good ... never
 * silently collapse to 0/blank").
 *
 * There is no genuine last-known-good DAY P&L figure for a baseline gap
 * (that is precisely what's missing) — so this uses the row's own
 * lifetime `pnl` (realised + unrealised) as a conservative, always-
 * available substitute. It is not a perfect Day P&L value (a position
 * with large prior-day gains can mask a smaller loss today), but it is
 * never silently read as "flat" the way 0.0 was, and a genuinely large
 * move — the scenario this fix exists for — still reaches the aggregate.
 * Deliberately reads the row's own `pnl` field directly (not
 * `currentTotalProfit(p)`) to match the backend's own substitution
 * EXACTLY — `pnl_math.baseline_gap_day_pnl_substitute` takes `row.pnl`,
 * never a recomputed realised+unrealised sum. `pnl` is never
 * null-coerced to a wrong zero either: a missing `pnl` still needs an
 * explicit 0.0 fallback here, since the row's real total profit is
 * unknown either way in that case.
 *
 * @param {{ pnl?: number|null }} p
 * @returns {number}
 */
export function baselineGapDayPnlSubstitute(p) {
  return Number(p?.pnl) || 0;
}

/**
 * Canonical base Day P&L for a single position row.
 *
 * Atomic formula (proven correct for any position state — new entry, full
 * exit, partial exit, re-entry, flip): `current_total_profit − base_pnl`,
 * where `base_pnl` is that position's total profit frozen at the most
 * recent trading day's close-reset snapshot (0 when none exists, e.g. a
 * position opened today). See `currentTotalProfit` for the realised+
 * unrealised (Kite-pnl-fallback) sourcing.
 *
 * Every frontend surface that renders a per-position Day P&L MUST call this
 * function (or a wrapper that calls it) instead of reading a raw broker
 * day-change field directly.
 *
 * Baseline gap (2026-11 Day P&L audit; 6D follow-up fixed the blind spot
 * below): when `isBaselineGap(p)` is true, `prev_settlement_pnl` being
 * null is NOT a confirmed base_pnl=0 — using 0 here would silently
 * render this row's full LIFETIME P&L as if it were TODAY's P&L (the
 * exact bug this guard exists to prevent). An earlier revision then
 * substituted a hard 0.0 instead — which traded one bug for another:
 * it silently collapsed a position that is genuinely losing real money
 * today to "no loss" in the critical-tier `loss-positions-total`
 * agent's own feed (mirrors the backend fix for the identical blind
 * spot — see `pnl_math.baseline_gap_day_pnl_substitute`). Returns
 * `baselineGapDayPnlSubstitute(p)` (the row's own lifetime `pnl`, a
 * conservative always-available substitute) for such a row instead —
 * never a hard 0, and never null, so every existing numeric caller of
 * this function keeps working unmodified. Row-level UI that wants to
 * show a "—"/stale indicator instead of this value must check
 * `isBaselineGap(p)` separately (e.g. `pulseColumns.js`'s Day P&L
 * column, which renders "—" for `baseline_stale` rows regardless of
 * the numeric value feeding the aggregate).
 *
 * @param {{ realised?: number|null, unrealised?: number|null, pnl?: number|null, prev_settlement_pnl?: number|null, baseline_stale?: boolean|null, tradingsymbol?: string|null, symbol?: string|null }} p
 * @returns {number}
 */
export function baseDayPnlForPosition(p) {
  if (isBaselineGap(p)) return baselineGapDayPnlSubstitute(p);
  const total    = currentTotalProfit(p);
  const basePnl  = p?.prev_settlement_pnl;
  const base     = (basePnl != null && isFinite(Number(basePnl))) ? Number(basePnl) : 0;
  return total - base;
}

/**
 * Aggregate Day P&L for a positions array — sums `baseDayPnlForPosition(r)`
 * (the atomic baseline-diff formula) across every row. SSOT for all TOTAL
 * row day_pnl calculations.
 */
export function aggregateDayPnlForPositions(rows) {
  return rows.reduce((sum, r) => sum + baseDayPnlForPosition(r), 0);
}

/**
 * Per-row contribution to the portfolio-wide model Day P&L aggregate.
 *
 * Returns the row's own `model_day_pnl` (`PositionRow.model_day_pnl`,
 * backend/api/schemas.py) when the backend's frozen-vol reprice resolved a
 * real finite number for it this cycle.
 *
 * Operator decision (2026-12-03): a row missing `model_day_pnl` for a
 * resolvable-in-principle reason — e.g. an F&O leg opened earlier today or
 * closed earlier today, where no `prev_settlement_pnl`/baseline exists yet
 * — is no longer silently dropped from the aggregate. For an F&O leg only
 * (`isFOSymbol`), this falls back to that SAME leg's own ACTUAL market Day
 * P&L via `baseDayPnlForPosition(r)` — the IDENTICAL SSOT formula/value
 * NavStrip P:1 (`positionsDayPnlStore`/`portfolioStore.svelte.js`'s
 * `_posTier2`) already sums for this exact row, never a re-derivation that
 * could drift from it. This makes P:2 "roughly reconcile" with P:1 instead
 * of silently under-reporting with no on-screen indicator — not an exact
 * match, since a row WITH a resolved model value still uses the model
 * figure (which legitimately differs from the actual market move by theta/
 * vega bleed).
 *
 * A non-F&O (equity) row has no model concept at all — slot 2's own
 * tooltip says "F&O only ... Blind to equity P&L" — so it is deliberately
 * NOT given the actual-P&L fallback; it keeps contributing nothing,
 * preserving the existing "pure-equity book renders `—`" contract (see
 * `sumModelDayPnl`'s own doc below). Giving every row a fallback would
 * make slot 2 for an equity-only book equal slot 1 exactly, silently
 * contradicting that tooltip.
 *
 * Returns `null` when the row makes no contribution at all (non-F&O with
 * no resolved model value, or a field missing entirely on an older cache/
 * in-flight deploy).
 *
 * @param {{model_day_pnl?: number|null, tradingsymbol?: string|null, symbol?: string|null, realised?: number|null, unrealised?: number|null, pnl?: number|null, prev_settlement_pnl?: number|null, baseline_stale?: boolean|null}} r
 * @returns {number|null}
 */
export function modelDayPnlContribution(r) {
  const v = r?.model_day_pnl;
  if (typeof v === 'number' && Number.isFinite(v)) return v;
  const sym = r?.tradingsymbol || r?.symbol;
  if (!isFOSymbol(sym)) return null;
  // baseDayPnlForPosition always returns a finite number (never null/NaN —
  // every input is `Number(...) || 0`-guarded), so this branch never needs
  // its own finiteness re-check.
  return baseDayPnlForPosition(r);
}

/**
 * Portfolio-wide model Day P&L move — Σ `modelDayPnlContribution(row)`
 * across every row that makes a real contribution (see that function's own
 * doc for the F&O-scoped actual-P&L fallback, 2026-12-03).
 *
 * A row missing the field entirely (older cache, in-flight deploy) is
 * treated the same as an explicit null by `modelDayPnlContribution`.
 *
 * Returns `null`, not `0`, when ZERO rows make a contribution — e.g. a
 * pure-equity book, or an empty positions array. That is a confirmed state
 * ("no F&O leg to report"), not a gap, and callers must render it as `—`,
 * never `₹0` (same convention as `sumMarginAvail`/`sumLiveCashTotal` in
 * fundsAggregate.js). Returns the real summed `0` only when at least one
 * row contributed and the contributing values happen to net to zero.
 *
 * @param {Array<{model_day_pnl?: number|null, tradingsymbol?: string|null, symbol?: string|null}>|null|undefined} rows
 * @returns {number|null}
 */
export function sumModelDayPnl(rows) {
  let sum = 0;
  let hadAny = false;
  for (const r of (rows ?? [])) {
    const v = modelDayPnlContribution(r);
    if (typeof v === 'number' && Number.isFinite(v)) {
      sum += v;
      hadAny = true;
    }
  }
  return hadAny ? sum : null;
}

/**
 * Compute today's day P&L and lifetime P&L for F&O/derivative positions only.
 * Excludes equity (NSE/BSE) positions to avoid double-counting with the H pill.
 *
 * Applies `baseDayPnlForPosition` (the atomic baseline-diff formula:
 * `current_total_profit − base_pnl`) per row, so this total is consistent
 * with the derivatives Snapshot / Legs / Exp Close / Payoff overlay surfaces,
 * which compute their own per-leg Day P&L via the same helper.
 *
 * Classification uses the shared `isFOSymbol` predicate (2026-09 R4 fix),
 * not the `exchange` field — a Groww-sourced F&O row whose adapter passes
 * `exchange` through unchanged (e.g. reporting 'NSE' for an actual NFO
 * contract) would have been silently excluded by the old `FO_EXCHANGES`
 * gate even though every other F&O-classification site in the app (Commit 7)
 * already agreed it's F&O.
 *
 * @param {Array<{exchange?: string, tradingsymbol?: string|null, symbol?: string|null, pnl?: number, realised?: number|null, unrealised?: number|null, prev_settlement_pnl?: number|null}>} positions
 * @returns {{ pnlTotal: number, dayTotal: number }}
 */
export function positionsPnlFiltered(positions) {
  let pnlTotal = 0;
  let dayTotal  = 0;
  for (const p of (positions ?? [])) {
    const sym = p?.tradingsymbol || p?.symbol;
    if (!isFOSymbol(sym)) continue;
    pnlTotal += Number(p?.pnl || 0);
    dayTotal  += baseDayPnlForPosition(p);
  }
  return { pnlTotal, dayTotal };
}

/**
 * Compute day-change percentage from day P&L and previous market value.
 * Returns null (not 0) when the denominator is non-positive or inputs are
 * non-finite — callers use `?? 0` when a numeric fallback is required.
 *
 * @param {number|null|undefined} dayPnl
 * @param {number|null|undefined} prevMv  - previous market value (close × qty)
 * @returns {number|null}
 */
export function dayChangePct(dayPnl, prevMv) {
  const dpnl = Number(dayPnl), mv = Number(prevMv);
  if (!Number.isFinite(dpnl) || mv <= 0) return null;
  return (dpnl / mv) * 100;
}

/**
 * Sum a list of NAV-by-account rows (as returned by `GET /api/nav/by-account`,
 * or a client-filtered subset of them) into a TOTAL row. Pure summation —
 * not a formula — so it can't drift from the server-computed inputs.
 * Returns null on empty.
 *
 * `cash`/`pos_m2m` (2026-11-30) stay purely informational aggregates —
 * see `NavByAccountRow`'s own docstring (backend/api/routes/nav.py) — and
 * no longer sum to `nav` for a Kite ("v5") row since the 2026-12-03 Kite
 * real-cash NAV fix. `nav_cash`/`nav_positions` (2026-12-04 addition) are
 * the two terms each row's own `nav` was ACTUALLY built from, broker-
 * agnostic by name — `nav_cash + nav_positions + holdings_mtm === nav`
 * holds for every row, so it holds for this TOTAL too. Missing on an
 * older-shaped row (pre-2026-12-04 fixture/cache) contributes 0, never
 * NaN, and is never backfilled from `cash`/`pos_m2m` — a silent fallback
 * there would re-display the exact wrong-for-Kite decomposition this fix
 * exists to remove.
 * @param {Array<{account: string, cash: number, pos_m2m: number, holdings_mtm: number, nav: number, nav_cash?: number, nav_positions?: number}>} rows
 */
export function navTotalRow(rows) {
  if (!rows || rows.length === 0) return null;
  return rows.reduce((acc, r) => ({
    account:       'TOTAL',
    cash:          acc.cash          + r.cash,
    pos_m2m:       acc.pos_m2m       + r.pos_m2m,
    holdings_mtm:  acc.holdings_mtm  + r.holdings_mtm,
    nav:           acc.nav           + r.nav,
    nav_cash:      acc.nav_cash      + (Number(r.nav_cash) || 0),
    nav_positions: acc.nav_positions + (Number(r.nav_positions) || 0),
  }), { account: 'TOTAL', cash: 0, pos_m2m: 0, holdings_mtm: 0, nav: 0, nav_cash: 0, nav_positions: 0 });
}

/**
 * Combine the two Day P&L legs (positions + holdings) that make up NavCard's
 * firm-level Day P&L, using the same include-not-exclude convention as
 * fundsAggregate.js's sumMarginAvail/sumMarginTotal/sumLiveCashTotal: a
 * `null` leg (no poll has ever landed for that leg this session) never
 * blanks the whole combined total — it simply contributes nothing. `null`
 * is returned only when BOTH legs are null (nothing known at all).
 *
 * Real-money fix (2026-10): `positionsDayPnlStore.total`/
 * `holdingsDayPnlStore.total` now propagate a real `null` (see those
 * shims) instead of silently coercing to `0`. A plain `a + b` would have
 * then let JS's `null → 0` coercion in `+` silently drop one leg and
 * render a confidently-wrong combined figure instead of an honest partial
 * or unknown one.
 *
 * @param {number|null|undefined} positionsDayPnl
 * @param {number|null|undefined} holdingsDayPnl
 * @returns {number|null}
 */
export function combineFirmDayPnlLegs(positionsDayPnl, holdingsDayPnl) {
  if (positionsDayPnl == null && holdingsDayPnl == null) return null;
  return (positionsDayPnl ?? 0) + (holdingsDayPnl ?? 0);
}
