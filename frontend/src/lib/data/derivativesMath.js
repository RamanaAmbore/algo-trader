/**
 * derivativesMath.js — Pure math helpers for the derivatives workspace.
 *
 * All functions are pure (no Svelte reactive state, no DOM access).
 * The $derived.by() shells in +page.svelte read reactive state, run any
 * untrack() wraps, then call into these helpers with plain values.
 *
 * Extracted from frontend/src/routes/(algo)/admin/derivatives/+page.svelte
 * to reduce cyclomatic complexity in the three hotspots:
 *   expiryCloseAnalysis (cc=126), _byUnderlyingTotals (cc=56),
 *   and the shared matcher closures repeated across 5+ $derived.by blocks.
 */

import { decomposeSymbol } from '$lib/data/decomposeSymbol.js';
import { getInstrument } from '$lib/data/instruments';

// ─────────────────────────────────────────────────────────────────────────────
// Leg display primitives — extracted VERBATIM (2026-11, no formula changes)
// from CandidateLegRow.svelte's own inline `$derived`s. This is the shared
// SSOT a column-sort accessor and the rendered cell both read, so they can
// never disagree (see the column-sort plan's Section D/5).
//
// `legLiveLtp` deliberately does NOT import `symbolStore.svelte.js` itself
// (unlike the component's own pre-refactor inline derived) — this file is a
// plain, framework-agnostic `.js` module imported transitively by nav.js /
// portfolioStore.svelte.js / pageLoad.js and exercised directly by Vitest,
// which has no Svelte-rune compiler in its toolchain (see every
// `*.svelte.js` test file's own documented constraint). A module-level
// `$state(...)` call inside `symbolStore.svelte.js` would throw
// `$state is not defined` the instant anything imports this file under
// Vitest. Callers (CandidateLegRow.svelte, +page.svelte — both already
// import `liveSnap`) resolve the live tick themselves and pass it in as
// `liveLtp`, keeping every function here genuinely pure.
// ─────────────────────────────────────────────────────────────────────────────

/**
 * True when a candidate leg's live quantity is flat (net zero) — the row
 * still renders (CLOSED split tag, realised P&L feeding TOTAL/Day P&L),
 * but its LIVE price feed is frozen (no further ticks read).
 *
 * 2026-12-03 fix: the Qty cell used to render a hardcoded literal `0`
 * for a closed leg regardless of `legDisplayQty`'s own restored entry
 * size — inconsistent with the Lots/Avg/P&L cells on the SAME row,
 * which already read that restored value. Qty now reads
 * `legDisplayQty(c)` like every sibling cell; `legIsClosed` itself is
 * unchanged — still the shared gate for `cand-closed` row dimming,
 * `isClosable` (Close-button gating), and the frozen-LTP branch above.
 * @param {any} c
 * @returns {boolean}
 */
export function legIsClosed(c) {
  return Number(c.qty || 0) === 0;
}

/**
 * Live LTP for a candidate leg. Closed legs freeze on the strategy
 * analytics (or row) LTP rather than reading a possibly-still-ticking SSE
 * snapshot (a closed position shouldn't visibly keep moving). Open legs
 * prefer the live tick, falling back to the same frozen sources.
 *
 * `liveLtp` is the caller's own `liveSnap(symbol)?.ltp` lookup — this
 * function stays pure (no `symbolStore.svelte.js` import, see the module
 * header above) and simply decides which of the three values wins.
 * @param {any} c
 * @param {any} lg - legAnalyticsBySymbol[c.symbol], or undefined
 * @param {number | null | undefined} liveLtp - caller's `liveSnap(sym)?.ltp`
 * @returns {number | null | undefined}
 */
export function legLiveLtp(c, lg, liveLtp) {
  return legIsClosed(c)
    ? (lg?.ltp ?? c.ltp)
    : (liveLtp ?? (lg?.ltp ?? c.ltp));
}

/**
 * Pure price-% change (ltp vs prev_close) — decoupled from the Day P&L
 * baseline. A symbol can move price-wise even on a flat/new position
 * where Day P&L reads ~0.
 * @param {any} c
 * @param {number | null | undefined} ltp - legLiveLtp(c, lg)
 * @returns {number | null}
 */
export function legChgPct(c, ltp) {
  const px = Number(c?.prev_close);
  if (!(px > 0) || ltp == null) return null;
  return ((ltp - px) / px) * 100;
}

/**
 * Display quantity for a candidate leg — the SAME value the Qty/Lots/
 * dir/cost/pnl cells all read (2026-12-03: the Qty cell previously showed
 * a hardcoded literal 0 for a closed leg instead of this value — fixed,
 * see `legIsClosed`'s doc). Falls back to the entry size for a closed eq
 * row (sold-today, shows opening_qty) or a closed F&O row (backend-
 * restored `c.lots`, multiplied by the instrument's own lot size to get
 * contracts).
 * @param {any} c
 * @returns {number}
 */
export function legDisplayQty(c) {
  const isClosed = legIsClosed(c);
  const eqDisplayQty = (
    c.kind === 'eq' && isClosed && Number(c.opening_qty || 0) !== 0
  ) ? Number(c.opening_qty) : null;
  const foDisplayQty = (
    c.kind !== 'eq' && isClosed && c.lots != null && Number(c.lots) !== 0
  ) ? Number(c.lots) * (Number(getInstrument(String(c.symbol || '').toUpperCase())?.ls) || 1) : null;
  return c._residualQty != null
    ? Number(c._residualQty)
    : (eqDisplayQty ?? foDisplayQty ?? Number(c.qty || 0));
}

/**
 * Avg cost for a candidate leg — row-own `avg_cost` first, falling back
 * to the strategy analytics leg's own `avg_cost`. No live-tick dependency.
 * @param {any} c
 * @param {any} lg - legAnalyticsBySymbol[c.symbol], or undefined
 * @returns {number | null}
 */
export function legCost(c, lg) {
  return c.avg_cost != null ? c.avg_cost : (lg ? lg.avg_cost : null);
}

/**
 * P&L as a % of cost basis (|avg × qty|) — same ratio Pulse's
 * `_pnlPctValueGetter` computes (`pulseColumns.js`, `_cost_basis = avg ×
 * qty`), so the two surfaces agree on this formula rather than two
 * independently-derived ones that happen to share a label. Null when
 * either input is unknown, or the cost basis itself is 0 (no exposure to
 * divide against).
 * @param {number|null|undefined} pnl
 * @param {number|null|undefined} cost - legCost(c, lg)
 * @param {number|null|undefined} displayQty - legDisplayQty(c)
 * @returns {number|null}
 */
export function legPnlPct(pnl, cost, displayQty) {
  if (pnl == null || cost == null || displayQty == null) return null;
  const p = Number(pnl);
  const costBasis = Math.abs(Number(cost) * Number(displayQty));
  if (!Number.isFinite(p) || !Number.isFinite(costBasis) || costBasis === 0) return null;
  return (p / costBasis) * 100;
}

// Below this magnitude (rupees), Exp P&L is treated as "no meaningful
// theoretical payoff yet" — same epsilon convention as
// pulseColumns.js:mkCaptPctCol so the two surfaces blank the same cases.
const _CAPT_PCT_EPSILON = 1;

/**
 * Capt % — lifetime P&L as a % of theoretical Exp P&L (how much of the
 * eventual expiry payoff has already been captured). Null when either
 * input is unknown, or |expPnl| is below the epsilon (e.g. a freshly
 * opened ATM leg with ~zero theoretical payoff).
 * @param {number|null|undefined} pnl
 * @param {number|null|undefined} expPnl - _legExpPnlLive(c) / the Exp P&L cell's own value
 * @returns {number|null}
 */
export function legCaptPct(pnl, expPnl) {
  if (pnl == null || expPnl == null) return null;
  const p = Number(pnl);
  const e = Number(expPnl);
  if (!Number.isFinite(p) || !Number.isFinite(e) || Math.abs(e) < _CAPT_PCT_EPSILON) return null;
  return (p / e) * 100;
}

// ─────────────────────────────────────────────────────────────────────────────
// Shared filter factories (eliminate repeated closure boilerplate)
// ─────────────────────────────────────────────────────────────────────────────

/**
 * Build an account-match predicate from the page's selectedAccounts array.
 * Empty array = all accounts pass (fail-open / no filter).
 *
 * @param {string[]} selectedAccounts
 * @returns {(acct: string|null|undefined) => boolean}
 */
export function buildAcctMatcher(selectedAccounts) {
  const wanted = new Set(
    selectedAccounts.map(a => String(a || '').trim().toUpperCase())
  );
  if (wanted.size === 0) return () => true;
  return (acct) => wanted.has(String(acct || '').trim().toUpperCase());
}

/**
 * Build a strategy-symbol-match predicate.
 * Null strategyId = no filter (fail-open).
 * Empty openSymbols set = fail-open (still loading / empty strategy).
 *
 * @param {string|number|null|undefined} strategyId
 * @param {Set<string>} openSymbols
 * @returns {(sym: string|null|undefined) => boolean}
 */
export function buildStrategyMatcher(strategyId, openSymbols) {
  if (strategyId == null) return () => true;
  if (!openSymbols || openSymbols.size === 0) return () => true;
  return (sym) => openSymbols.has(String(sym || '').toUpperCase());
}

// ─────────────────────────────────────────────────────────────────────────────
// Expiry-band analysis (extracted inner body of expiryCloseAnalysis)
// ─────────────────────────────────────────────────────────────────────────────

const BAND_ORDER = { close: 0, netted: 1, otm: 2 };

/**
 * Annotate a set of option candidates with ITM/OTM metadata and spot.
 * Skips futures, zero-qty rows (when no expiry filter), and drafts.
 *
 * @param {{
 *   candidates: any[],
 *   spot: number | ((underlying: string) => number | null),
 *   expFilter: string[],
 *   mcxUnderlyings: Set<string>,
 *   legAnalytics: Record<string,any>,
 *   getInstrument: (sym: string) => any,
 * }} params
 * @returns {any[]} annotated rows
 */
export function annotateOptionCandidates({
  candidates, spot, expFilter, mcxUnderlyings, legAnalytics, getInstrument,
}) {
  // `spot` may be a per-underlying resolver function (expiry-close full-book
  // analysis) or a plain number (single-underlying payoff analysis).
  const resolveSpot = typeof spot === 'function' ? spot : () => spot;
  const annotated = [];
  for (const c of candidates) {
    const qty = Number(c.qty || 0);
    if (qty === 0) continue;
    if (c.source === 'draft') continue;
    const inst = getInstrument(String(c.symbol || '').toUpperCase());
    // 2026-09 Exp-close-tab fix — sibling to buildCandidatePositions'
    // `isUnresolvable` handling (derivatives/pageLoad.js), for the SAME
    // underlying cause: an expired contract Kite has already dropped from
    // the daily instruments dump (e.g. GOLDM the day after its own expiry
    // session) resolves `getInstrument()` to null. The ORIGINAL code here
    // did `if (!inst) continue`, silently DROPPING the row from this tab
    // entirely — the operator's exact bug report ("goldm symbol legs has
    // data [in the Legs tab], but not exp close [tab]"): the backend's
    // expiry-day-final freeze (backend/api/algo/expiry_freeze.py) keeps
    // the daily_book row alive and the Legs tab (buildCandidatePositions)
    // already tags-and-keeps it, but THIS tab's stricter `!inst` guard
    // still dropped it — a second, sibling instance of the identical
    // "silently vanishes once Kite purges the expired contract from its
    // instruments cache" defect, in a pipeline the original 2026-09 GOLDM
    // fix didn't reach. Fall back to the pure-JS symbol parser
    // (decomposeSymbol, mirrors backend's parse_tradingsymbol) for
    // optType/strike/underlying so the row still surfaces here too,
    // consistent with the operator's "snapshot taken at expiry — freeze
    // and keep showing it, don't blank/drop any part of it" rule.
    const decomp = inst ? null : decomposeSymbol(String(c.symbol || ''));
    const optType = inst ? inst.t : decomp?.optType;
    if (optType !== 'CE' && optType !== 'PE') continue;
    const strike = Number((inst ? inst.k : decomp?.strike) || 0);
    if (!strike) continue;
    const underlying = String((inst ? inst.u : decomp?.root) || '').toUpperCase();
    // Real expiry date is unknown once Kite has purged the contract from
    // its instruments cache (`inst` is null) — display-only field, safe
    // to leave blank; `expiry` is never used for ITM/band MATH, only shown
    // in row tooltips/labels.
    const expiry = inst ? String(inst.x || '') : '';
    const segment = mcxUnderlyings.has(underlying) ? 'commodity' : 'equity';
    const lg = legAnalytics[c.symbol];
    const theta = Number(lg?.greeks?.theta ?? 0) || 0;

    if (!inst) {
      // An expired-and-cache-purged contract's TRUE ITM/OTM status was
      // fixed at its own settlement — today's front-month spot
      // (resolveSpot(underlying) rolls FORWARD to the CURRENT contract,
      // e.g. GOLDM26OCT for a GOLDM26SEP row) is an economically
      // unrelated instrument, so computing ITM against it here would be
      // meaningless (same class of bug already fixed for Exp P&L valuation
      // in portfolioStore.svelte.js's `isExpiredHeldContract` check).
      // Force it into the actionable 'close' band unconditionally instead
      // of risking a fabricated OTM classification that would silently
      // bury an already-settled leg needing operator attention — matches
      // the "surface it, never blank it" rule for a frozen snapshot row.
      annotated.push({
        ...c,
        _strike: strike,
        _underlying: underlying,
        _expiry: expiry,
        _optType: optType,
        _segment: segment,
        _isITM: true,
        _spot: 0,
        _spotUnavailable: true,
        _qty: qty,
        _theta: theta,
        _otmDist: null,
        _expiredFrozen: true,
      });
      continue;
    }

    const candSpot = resolveSpot(underlying);
    // Spot-unavailable guard (2026-09 Commit 4): without a real spot, a
    // naive `candSpot < strike` / `candSpot > strike` comparison against
    // candSpot=0 (or NaN coerced to 0) FALSELY classifies every PE as ITM
    // (0 < any positive strike is always true) — a dangerous false
    // positive, since ITM drives the "close before expiry" action band.
    // Never mark a row ITM without a real, positive, finite spot; the row
    // still lands in the existing 'otm' band (no new band value — see
    // computeExpiryBands below) with a "Spot unavailable" reason instead
    // of a numeric OTM distance computed against a fabricated 0.
    const hasSpot = Number.isFinite(candSpot) && candSpot > 0;
    const isITM = hasSpot && (optType === 'CE' ? candSpot > strike : candSpot < strike);
    const otmDist = !hasSpot ? null
      : isITM ? 0
      : (optType === 'CE' ? strike - candSpot : candSpot - strike);
    annotated.push({
      ...c,
      _strike: strike,
      _underlying: underlying,
      _expiry: expiry,
      _optType: optType,
      _segment: segment,
      _isITM: isITM,
      _spot: candSpot,
      _spotUnavailable: !hasSpot,
      _qty: qty,
      _theta: theta,
      _otmDist: otmDist,
    });
  }
  return annotated;
}

/**
 * Check whether two annotated option rows can form a netting pair.
 * Rule 1+2: same opt type, opposite sign qty.
 * Rule 3+4: different opt type, same sign qty.
 *
 * @param {any} A
 * @param {any} B
 * @param {Map<any,number>} remaining signed qty map
 * @returns {boolean}
 */
function _canPair(A, B, remaining) {
  const aq = remaining.get(A) || 0;
  const bq = remaining.get(B) || 0;
  if (aq === 0 || bq === 0) return false;
  const aSign = Math.sign(aq);
  const bSign = Math.sign(bq);
  if (A._optType === B._optType && aSign !== bSign) return true;
  if (A._optType !== B._optType && aSign === bSign) return true;
  return false;
}

/**
 * Find the highest-|theta| eligible partner for row A in the remaining map.
 * Returns null when no valid partner exists.
 *
 * @param {any} A
 * @param {any[]} sortedAbs
 * @param {Map<any,number>} remaining
 * @returns {any|null}
 */
function _findBestPartner(A, sortedAbs, remaining) {
  let bestB = null;
  let bestT = -1;
  for (const B of sortedAbs) {
    if (B === A) continue;
    if (!_canPair(A, B, remaining)) continue;
    const t = Math.abs(B._theta || 0);
    if (t > bestT) { bestB = B; bestT = t; }
  }
  return bestB;
}

/**
 * Consume one netting step between A and B: update `remaining`, push two
 * rows into `nettedRows`, and return the new qty of A.
 *
 * @param {any} A
 * @param {any} B
 * @param {Map<any,number>} remaining
 * @param {string} pairId
 * @param {Array<{row:any,consumedQty:number,pairId:string,splitNote:string}>} nettedRows
 * @returns {number} updated qty of A after consumption
 */
function _consumeNettingPair(A, B, remaining, pairId, nettedRows) {
  const aq = remaining.get(A) || 0;
  const bq = remaining.get(B) || 0;
  const netAmt = Math.min(Math.abs(aq), Math.abs(bq));
  const newAq = aq - netAmt * Math.sign(aq);
  const newBq = bq - netAmt * Math.sign(bq);
  remaining.set(A, newAq);
  remaining.set(B, newBq);
  nettedRows.push({
    row: A,
    consumedQty: netAmt * Math.sign(aq),
    pairId,
    splitNote: newAq !== 0 ? `split ${aq > 0 ? '+' : ''}${aq}→${netAmt * Math.sign(aq)}` : '',
  });
  nettedRows.push({
    row: B,
    consumedQty: netAmt * Math.sign(bq),
    pairId,
    splitNote: newBq !== 0 ? `split ${bq > 0 ? '+' : ''}${bq}→${netAmt * Math.sign(bq)}` : '',
  });
  return remaining.get(A) || 0;
}

/**
 * Perform greedy theta-priority netting for one (account, underlying, expiry)
 * group of ITM commodity rows. Returns netted rows with pair metadata and
 * residual (to-close) rows.
 *
 * @param {any[]} grp annotated ITM commodity rows for one key
 * @returns {{ nettedRows: Array<{row:any,consumedQty:number,pairId:string,splitNote:string}>, residuals: Array<{row:any,qty:number}> }}
 */
export function netMcxGroup(grp) {
  const sortedAbs = grp.slice().sort(
    (a, b) => Math.abs(b._theta || 0) - Math.abs(a._theta || 0)
  );

  const remaining = new Map();
  for (const r of sortedAbs) remaining.set(r, r._qty);

  /** @type {Array<{row:any, consumedQty:number, pairId:string, splitNote:string}>} */
  const nettedRows = [];
  let pairCounter = 0;

  for (const A of sortedAbs) {
    let aq = remaining.get(A) || 0;
    while (aq !== 0) {
      const bestB = _findBestPartner(A, sortedAbs, remaining);
      if (!bestB) break;
      pairCounter++;
      aq = _consumeNettingPair(A, bestB, remaining, `N${pairCounter}`, nettedRows);
    }
  }

  const residuals = [];
  for (const r of sortedAbs) {
    const q = remaining.get(r) || 0;
    if (q !== 0) residuals.push({ row: r, qty: q });
  }

  return { nettedRows, residuals };
}

/**
 * Assign pair-tint color-cycle indices (0..4) to NETTED rows in-place.
 * Adjacent pairs always get distinct tint indices.
 *
 * @param {any[]} arr array of band-annotated rows (mutates _pairTint)
 */
export function assignPairTints(arr) {
  const map = new Map();
  let cycle = 0;
  for (const r of arr) {
    if (r._band !== 'netted') continue;
    const pid = r._pairId || '';
    if (!pid) continue;
    if (!map.has(pid)) {
      map.set(pid, cycle % 5);
      cycle++;
    }
    r._pairTint = map.get(pid);
  }
}

/**
 * Comparator for band-sorted rows: BAND_ORDER first, then pairId within
 * NETTED (so N1-A and N1-B are adjacent), then account+symbol alpha.
 *
 * @param {any} a
 * @param {any} b
 * @returns {number}
 */
export function bandRowComparator(a, b) {
  const bo = (BAND_ORDER[a._band] ?? 9) - (BAND_ORDER[b._band] ?? 9);
  if (bo !== 0) return bo;
  if (a._band === 'netted' && b._band === 'netted') {
    const ap = a._pairId || '';
    const bp = b._pairId || '';
    if (ap !== bp) return ap < bp ? -1 : 1;
  }
  const ac = String(a.account || '').localeCompare(String(b.account || ''));
  if (ac !== 0) return ac;
  return String(a.symbol || '').localeCompare(String(b.symbol || ''));
}

/**
 * Compute the expiry-band analysis from an annotated option-candidate set.
 * Pure: takes annotated rows (output of annotateOptionCandidates), returns
 * the { equity, commodity } structure the page renders.
 *
 * Delegates MCX netting to netMcxGroup, pair-tinting to assignPairTints.
 *
 * @param {{ annotated: any[] }} params
 * @returns {{ equity: any[], commodity: any[] }}
 */
export function computeExpiryBands({ annotated }) {
  /** @type {{equity: any[], commodity: any[]}} */
  const result = { equity: [], commodity: [] };

  // Equity: ITM → close, OTM → otm. No netting on NFO.
  let _eqCloseCounter = 0;
  for (const r of annotated) {
    if (r._segment !== 'equity') continue;
    if (r._isITM) {
      _eqCloseCounter++;
      result.equity.push({
        ...r,
        _band: 'close',
        _closeId: `C${_eqCloseCounter}`,
        _reason: r._expiredFrozen
          ? 'Expired — frozen at last settlement'
          : 'ITM equity — physical settlement risk',
      });
    } else {
      result.equity.push({
        ...r,
        _band: 'otm',
        // Spot-unavailable guard (2026-09 Commit 4): r._otmDist is null
        // when the spot resolver couldn't produce a real value — never
        // compute a distance off a fabricated 0.
        _reason: r._spotUnavailable
          ? 'Spot unavailable'
          : `OTM by ₹${Math.round(r._otmDist).toLocaleString('en-IN')}`,
      });
    }
  }

  // Commodity OTM rows (non-ITM) emit directly.
  for (const r of annotated) {
    if (r._segment !== 'commodity' || r._isITM) continue;
    result.commodity.push({
      ...r,
      _band: 'otm',
      _reason: r._spotUnavailable
        ? 'Spot unavailable'
        : `OTM by ₹${Math.round(r._otmDist).toLocaleString('en-IN')}`,
    });
  }

  // Group ITM commodity rows by (account, underlying, expiry).
  /** @type {Record<string, any[]>} */
  const mcxGroups = {};
  for (const r of annotated) {
    if (r._segment !== 'commodity' || !r._isITM) continue;
    const key = `${r.account || ''}|${r._underlying}|${r._expiry}`;
    (mcxGroups[key] ??= []).push(r);
  }

  for (const grp of Object.values(mcxGroups)) {
    const { nettedRows, residuals } = netMcxGroup(grp);

    for (const { row, consumedQty, pairId, splitNote } of nettedRows) {
      result.commodity.push({
        ...row,
        _band: 'netted',
        _pairId: pairId,
        _residualQty: consumedQty,
        _reason: splitNote
          ? `Netted (${splitNote})`
          : `Netted — broker settles at expiry`,
      });
    }

    let closeCounter = 0;
    for (const { row, qty } of residuals) {
      closeCounter++;
      result.commodity.push({
        ...row,
        _band: 'close',
        _closeId: `C${closeCounter}`,
        _residualQty: qty,
        _reason: row._expiredFrozen
          ? 'Expired — frozen at last settlement'
          : `Unhedged ITM commodity (residual qty ${qty > 0 ? '+' : ''}${qty})`,
      });
    }
  }

  result.equity.sort(bandRowComparator);
  result.commodity.sort(bandRowComparator);
  assignPairTints(result.commodity);
  assignPairTints(result.equity);

  return result;
}

// ─────────────────────────────────────────────────────────────────────────────
// Per-underlying rollup (extracted inner body of _byUnderlyingTotals)
// ─────────────────────────────────────────────────────────────────────────────

/**
 * Build a per-underlying snapshot rollup from positions + holdings.
 * Returns an array of group objects sorted by |pnl_with| descending.
 *
 * @param {{
 *   positions: any[],
 *   holdings: any[],
 *   wantedSource: 'live'|'sim',
 *   matchAccount: (acct: string|null|undefined) => boolean,
 *   matchStrategy: (sym: string|null|undefined) => boolean,
 *   filterQ: string,
 *   decomposeSymbol: (sym: string) => { root: string },
 *   targetsForProxy: (sym: string) => string[],
 *   getOptionUnderlyingLot: (root: string) => number,
 *   baseDayPnlForPosition: (p: any) => number,
 *   holdingsDayPnlByKey?: Record<string, number>,
 * }} params
 * @returns {Array<{
 *   underlying: string,
 *   qty_fno: number, qty_eq: number,
 *   legs_with: number, legs_without: number,
 *   pnl_with: number, pnl_without: number,
 *   day_with: number, day_without: number,
 * }>}
 */
export function rollupByUnderlying({
  positions, holdings, wantedSource,
  matchAccount, matchStrategy,
  filterQ,
  decomposeSymbol, targetsForProxy, getOptionUnderlyingLot,
  baseDayPnlForPosition,
  holdingsDayPnlByKey = {},
}) {
  const groups = new Map();
  const ensure = (root) => {
    let g = groups.get(root);
    if (!g) {
      g = {
        underlying: root,
        qty_fno: 0, qty_eq: 0,
        legs_with: 0, legs_without: 0,
        pnl_with: 0, pnl_without: 0,
        day_with: 0, day_without: 0,
      };
      groups.set(root, g);
    }
    return g;
  };

  for (const _p of positions) {
    const p = /** @type {any} */ (_p);
    if (p.source !== wantedSource) continue;
    if (!matchAccount(p.account)) continue;
    if (!matchStrategy(p.symbol || p.tradingsymbol)) continue;
    const sym = String(p.symbol || p.tradingsymbol || '').toUpperCase();
    if (!sym) continue;
    // 2026-10-23 fix (3E): was a bare `/FUT$/.test(sym) || /(CE|PE)$/.test(sym)`
    // gate — matched "ACE"/"RELIANCE"/"BAJFINANCE" (real NSE equities ending
    // in CE) as F&O, the same bug Commit 7/9 already fixed everywhere else
    // via the shared isFOSymbol predicate (see _accumulateFnOTotal in
    // +page.svelte) but missed here, so a misclassified equity position
    // produced a spurious underlying row in the Snapshot grid whose TOTAL
    // row (already on isFOSymbol) correctly excluded it.
    if (!isFOSymbol(sym)) continue;
    const root = (decomposeSymbol(sym).root || sym).toUpperCase();
    if (!root) continue;
    const g = ensure(root);
    const qty = Number(p.quantity ?? p.qty) || 0;
    const pnl = Number(p.pnl) || 0;
    const day = baseDayPnlForPosition(p);
    g.qty_fno      += qty;
    g.legs_with++;
    g.legs_without++;
    g.pnl_with     += pnl;
    g.pnl_without  += pnl;
    g.day_with     += day;
    g.day_without  += day;
  }

  for (const _h of holdings) {
    const h = /** @type {any} */ (_h);
    if (!matchAccount(h.account)) continue;
    const sym = String(h.symbol || h.tradingsymbol || '').toUpperCase();
    if (!sym) continue;
    const qty = Number(h.opening_qty ?? h.opening_quantity ?? h.quantity ?? h.qty) || 0;
    const pnl = Number(h.pnl) || 0;
    // Use holdingsDayPnlByKey[sym] if present (nullish coalescing), else fallback to day_change_val.
    const day = (holdingsDayPnlByKey[sym] ?? Number(h.day_change_val)) || 0;
    const _targets = targetsForProxy(sym);
    const credits = _targets.length ? _targets : [sym];
    for (const root of credits) {
      const g = ensure(root);
      g.qty_eq += qty;
      const _lot = getOptionUnderlyingLot(root);
      if (_lot > 0) {
        g.legs_with += qty / _lot;
        g.pnl_with  += pnl;
        g.day_with  += day;
      }
    }
  }

  if (filterQ) {
    const q = filterQ.toUpperCase();
    for (const [k] of groups) if (!k.includes(q)) groups.delete(k);
  }

  // Hide eq-only rows (no F&O on this underlying).
  for (const [k, g] of groups) {
    if (g.legs_without === 0) groups.delete(k);
  }

  return Array.from(groups.values()).sort(
    (a, b) => Math.abs(b.pnl_with) - Math.abs(a.pnl_with)
  );
}

// ─────────────────────────────────────────────────────────────────────────────
// Per-root reduce (extracted inner body of _perRootReduce)
// ─────────────────────────────────────────────────────────────────────────────

/**
 * Walk F&O positions and accumulate a per-root value via an accessor.
 * Equity holdings are excluded — they surface via separate _h* maps.
 *
 * @param {{
 *   positions: any[],
 *   wantedSource: 'live'|'sim',
 *   matchAccount: (acct: string|null|undefined) => boolean,
 *   matchStrategy: (sym: string|null|undefined) => boolean,
 *   decomposeSymbol: (sym: string) => { root: string },
 *   getSpot: (root: string, p: any) => number|null,
 *   accessor: (c: any, spot: number|null) => number|null|undefined,
 * }} params
 * @returns {Record<string, number>} root → summed value
 */
export function perRootReduce({
  positions, wantedSource,
  matchAccount, matchStrategy,
  decomposeSymbol, getSpot,
  accessor,
}) {
  /** @type {Record<string, number>} */
  const out = {};
  for (const _p of positions) {
    const p = /** @type {any} */ (_p);
    if (p.source !== wantedSource) continue;
    if (!matchAccount(p.account)) continue;
    if (!matchStrategy(p.symbol || p.tradingsymbol || '')) continue;
    const sym = String(p.symbol || p.tradingsymbol || '').toUpperCase();
    if (!sym) continue;
    // 2026-10-23 fix (3E) — same isFOSymbol gate swap as rollupByUnderlying
    // above. isOpt is still computed (now gated behind a confirmed real
    // F&O symbol) to classify kind — that part was never the bug.
    if (!isFOSymbol(sym)) continue;
    const isOpt = /(CE|PE)$/i.test(sym);
    const c = { ...p, kind: isOpt ? 'opt' : 'fut' };
    const root = (decomposeSymbol(sym).root || sym).toUpperCase();
    if (!root) continue;
    const spot = getSpot(root, p);
    const v = accessor(c, spot);
    if (v == null || !isFinite(Number(v))) continue;
    out[root] = (out[root] || 0) + Number(v);
  }
  return out;
}

// ─────────────────────────────────────────────────────────────────────────────
// Payoff-curve interpolation (C4 fix — see derivatives Payoff-chart plan)
// ─────────────────────────────────────────────────────────────────────────────

/**
 * Linearly interpolate a curve field at an exact x-position, instead of
 * snapping to the nearest grid point. Used by OptionsPayoff.svelte's
 * on-chart P&L/Exp-P&L readout and the expiry-dart y-position (both
 * previously "stepped" in grid increments and could visibly float the
 * dart off the drawn curve line on steep sections), and by the
 * derivatives page's `chartTheoreticalAtSpot` helper — both call sites
 * must interpolate consistently or the chart's own overlay and the
 * dashboard-alignment offset it feeds would disagree again.
 *
 * `arr` must be sorted ascending by `spot` (true of every payoff/merged
 * curve produced in this codebase — the backend's np.linspace grid and
 * the client-side stub both build ascending arrays).
 *
 * Clamps to the grid edges rather than extrapolating beyond them —
 * matches the prior nearest-point behaviour for out-of-range spots
 * (e.g. a zoomed-out view or a spot that has drifted past the ±span
 * the grid was built for).
 *
 * @param {Array<Record<string, number|null|undefined>>} arr
 * @param {number|null|undefined} x
 * @param {string} key - field to interpolate, e.g. 'today_value' | 'expiry_value'
 * @returns {number|null} null when the array is empty, x isn't finite, or
 *   the bracketing points don't both carry a real value for `key` (e.g.
 *   the client-side stub's today_value:null before real BS pricing lands).
 */
// Options: a digit must sit immediately before the CE/PE suffix (the
// strike's last digit) — this rules out a plain equity tradingsymbol that
// merely happens to END in the letters "CE"/"PE" (e.g. ACE, a real NSE
// stock, matched the old bare `/(CE|PE|FUT)$/` suffix regex). Futures:
// Kite's FUT contracts always carry a YY+3-letter-month tail immediately
// before FUT (e.g. GOLDM24SEPFUT) — requiring that shape similarly excludes
// any equity symbol that happened to end in the literal "FUT".
const _FO_SYMBOL_RE = /(\d(?:CE|PE)|\d{2}[A-Z]{3}FUT)$/i;

/**
 * Single shared F&O classification predicate (2026-09 fix) — replaces two
 * independently-drifting gates: portfolioStore.svelte.js used to gate on
 * `exchange ∈ {NFO,MCX,CDS,BFO}` while derivatives/pageLoad.js's
 * `isFOSymbol` gated on a bare `/(CE|PE|FUT)$/` symbol suffix (matched
 * "ACE", a real NSE equity). A Groww-sourced F&O row whose adapter passes
 * `exchange` through unchanged (e.g. reporting 'NSE' for an NFO contract)
 * could be excluded by the store's gate while the page's regex still
 * included it. Removing the exchange dependency entirely and requiring a
 * digit/expiry segment immediately before the CE/PE/FUT suffix makes both
 * classifications agree on any input, for any broker.
 *
 * @param {string|null|undefined} sym
 * @returns {boolean}
 */
export function isFOSymbol(sym) {
  return _FO_SYMBOL_RE.test(String(sym || ''));
}

/**
 * Legs-grid per-row lifetime P&L cell (2026-09 fix, revised). Row-own
 * fields ONLY for the common (non-residual) case — NEVER
 * positionsDerivedStore, whose `.byKey[symbol].pnl` sums across every
 * account holding that symbol AND across a closed/open split's two display
 * rows, so a per-row cell reading it double- (or N-account-) counted
 * whenever more than one account held the symbol, or a CLOSED/OPEN split
 * existed for it (CandidateLegRow.svelte's old `pnl` $derived).
 *
 * The FIRST attempt at this fix (since corrected) removed the residual/
 * non-residual branch entirely and always preferred the live-price formula
 * — but the Legs TOTAL row (legPnlTotal below / `_legsTotalsBase.reduce(...,
 * Number(c.pnl ?? 0), 0)`) sums `c.pnl` directly (poll-time), so a cell that
 * always ticks live would diverge from its own TOTAL on every tick, and
 * also on Kite's documented `realised: 0`-alongside-`pnl` settlement rows.
 * Restored: non-residual rows read `c.pnl` directly (matching the TOTAL by
 * construction, same pattern as the Day P&L cell's `baseDayPnlForPosition`).
 * `_residualQty`-carrying rows (Expiry-tab MCX netting-pass synthetic rows,
 * rollupByUnderlying/netMcxGroup — NOT part of candidatePositions/the
 * ordinary Legs tab) keep the ORIGINAL live-price-formula-first behavior,
 * unchanged from before this whole fix — those rows have no reliable
 * standalone `pnl` field of their own to prefer.
 *
 * @param {{ pnl?: number|string|null, realised?: number|string|null }} c
 * @param {number|null|undefined} ltp        live/poll LTP for the row's own symbol
 * @param {number|null|undefined} cost       avg_cost / leg-analytics avg_cost
 * @param {number} displayQty                the row's own displayed qty (post-split/residual)
 * @param {boolean} [ltpFromFallback=false]  true when ltp is itself synthesised from avg_cost
 *   (no real market price yet) — formula would be tautologically ~realised, so prefer c.pnl.
 * @param {boolean} [isResidual=false]       true when `c._residualQty != null`
 *   (Expiry-tab MCX netting rows) — keeps the pre-fix live-formula-first path.
 * @returns {number|null}
 */
export function legPnlDisplay(c, ltp, cost, displayQty, ltpFromFallback = false, isResidual = false) {
  if (!isResidual && c?.pnl != null) return Number(c.pnl);
  if (ltp != null && cost != null && !ltpFromFallback) {
    return (Number(ltp) - Number(cost)) * Number(displayQty || 0) + Number(c?.realised || 0);
  }
  return c?.pnl != null ? Number(c.pnl) : null;
}

/**
 * Legs TOTAL row — same row-own `c.pnl` sum the cell now agrees with by
 * construction (legPnlDisplay above, non-residual path). Pulled into a
 * named, shared function (2026-09) instead of the previously-inline
 * `_legsTotalsBase.filter(...).reduce((s, c) => s + Number(c.pnl ?? 0), 0)`
 * expression in +page.svelte, so a test can assert Σ(cell) === TOTAL for
 * the same row set rather than each being tested against itself.
 *
 * @param {Array<{ pnl?: number|string|null }>} rows
 * @returns {number}
 */
export function legPnlTotal(rows) {
  return rows.reduce((s, c) => s + Number(c?.pnl ?? 0), 0);
}

/**
 * Effective (qty, cost) for one equity/proxy-hedge leg, after beta-scaling
 * a proxy ETF leg (e.g. GOLDBEES) into the hedged root's own price space
 * (e.g. GOLDM) — 2026-09 fix, deferred out of Commit 4, landed alongside
 * Commit 5's Exp P&L work since it's the same eq branch.
 *
 * `targetSpot` is the ONE basis this function scales against — the caller
 * MUST pass the SAME spot it intends to VALUE the returned {qty,cost} at
 * (i.e. `(spot - cost) * qty` downstream), not a different one. The old
 * code baked `effQty`/`effCost` at a FIXED `strategy.spot` (the backend's
 * anchor-priced value, refreshed only every 5s) regardless of which spot
 * basis the DOWNSTREAM valuation actually used (liveSpot for the Legs
 * TOTAL, payoffSpot for the chart) — mixing the anchor price with a
 * different valuation spot silently inflated/deflated a proxy leg's Exp
 * P&L on any contango/backwardation MCX root where strategy.spot and
 * liveSpot/payoffSpot meaningfully diverge.
 *
 * When basis matches (targetSpot === the spot the caller values at), the
 * math collapses to a spot-INDEPENDENT identity:
 *   effQty  = (beta × rawQty × proxyLtp) / targetSpot
 *   effCost = (rawQty × cost) / effQty
 *   (targetSpot − effCost) × effQty
 *     = targetSpot·effQty − effCost·effQty
 *     = targetSpot·effQty − (rawQty × cost)      [effCost·effQty ≡ investmentValue by construction]
 *     = beta × rawQty × proxyLtp − rawQty × cost
 * — i.e. "beta-scaled market value minus cost basis," independent of
 * targetSpot's actual value. This is WHY passing the caller's own spot as
 * `targetSpot` (instead of a fixed strategy.spot) fixes the bug: the
 * result becomes basis-consistent by construction, not just numerically
 * coincidentally correct when the two happened to agree.
 *
 * Non-proxy legs (plain equity holdings, no `proxy_for`) are NOT
 * beta-scaled at all — `targetSpot` is irrelevant to them; they pass
 * through at their own raw (qty, cost) unchanged, same as before.
 *
 * @param {{ qty?:number|string, opening_qty?:number|string, avg_cost?:number|string, proxy_for?:string, symbol?:string, ltp?:number|string }} eq
 * @param {number} targetSpot - the SAME spot basis the caller will value the result at
 * @param {(proxySymbol:string, targetRoot:string) => {beta?:number}|null} getProxyRow
 * @returns {{qty:number, cost:number}|null} null when the leg is unusable
 *   (no cost, zero qty, or — for a proxy leg only — no proxy LTP/target spot yet)
 */
export function equityLinearLeg(eq, targetSpot, getProxyRow) {
  const cost = Number(eq?.avg_cost);
  if (!Number.isFinite(cost)) return null;
  const rawQty = Number(eq?.qty) || Number(eq?.opening_qty) || 0;
  if (rawQty === 0) return null;
  if (!eq?.proxy_for) return { qty: rawQty, cost };
  const proxyLtp = Number(eq.ltp);
  if (!(proxyLtp > 0) || !(targetSpot > 0)) return null;
  const row = getProxyRow(eq.symbol, eq.proxy_for);
  const beta = row?.beta != null ? Number(row.beta) : 1.0;
  const marketValue = rawQty * proxyLtp;
  const investmentValue = rawQty * cost;
  const effQty = (beta * marketValue) / targetSpot;
  if (effQty === 0) return null;
  const effCost = investmentValue / effQty;
  return { qty: effQty, cost: effCost };
}

/**
 * Value an equity/proxy leg using the PAYOFF CURVE's own scaling basis
 * (`curveSpot`), but VALUED at a potentially different spot (`valueSpot`)
 * — 2026-09 D4(b) post-ship audit fix (the C1 invariant: "chart marker
 * position = chart number").
 *
 * `_mergedPayoff` (+page.svelte) scales every eq/proxy leg's effective
 * (qty, cost) at `strategy.spot` (S0, the curve's own anchor basis) via
 * `_equityLinearLegs`, then adds `(pt.spot − leg.cost) × leg.qty` at every
 * grid point — so the curve's value AT `pt.spot === payoffSpot` is
 * mathematically `(payoffSpot − leg.cost) × leg.qty` where `leg` was
 * computed with `targetSpot = S0`. The on-chart Exp P&L READOUT must use
 * this SAME (S0-scaled, payoffSpot-valued) formula, not
 * `equityLinearLeg(eq, payoffSpot)` (scale-and-value both at payoffSpot —
 * `_legExpPnlDisplay`'s existing, CORRECT-for-ITS-OWN-purpose behavior for
 * the Legs grid, which deliberately uses liveSpot as both bases). Using
 * the wrong pairing here reintroduces a real gap between the curve and the
 * readout — `β·MV·(payoffSpot−S0)/S0` — whenever the two spots diverge
 * (e.g. a contango MCX root where the anchor future and front-month price
 * meaningfully differ), breaking C1: the marker's on-chart NUMBER would
 * disagree with what the CURVE itself draws at that same spot.
 *
 * @param {any} eq
 * @param {number} curveSpot - the SAME spot `_equityLinearLegs`/`_mergedPayoff` scaled the leg at (strategy.spot / S0)
 * @param {number|null} valueSpot - the spot to VALUE the leg at (payoffSpot)
 * @param {(proxySymbol:string, targetRoot:string) => {beta?:number}|null} getProxyRow
 * @returns {number|null}
 */
export function curveBasisEqValue(eq, curveSpot, valueSpot, getProxyRow) {
  if (valueSpot == null) return null;
  const leg = equityLinearLeg(eq, curveSpot, getProxyRow);
  if (!leg) return null;
  return (valueSpot - leg.cost) * leg.qty;
}

// ─────────────────────────────────────────────────────────────────────────────
// Scoped per-underlying draft-inclusion gate (2026-10 round 2)
// ─────────────────────────────────────────────────────────────────────────────

/**
 * Draft-inclusion gate for the derivatives page's per-underlying payoff
 * draft toggle. Pure — extracted from `_isLegEnabled`'s inline body so it
 * has a unit-testable surface (that function also folds in the operator's
 * own per-leg checkbox state, which is page-local and not pure).
 *
 * A non-draft leg is always included — this function only ever narrows
 * `source === 'draft'` legs, never anything else. Missing map key = include
 * (default ON, per operator confirmation) — the map only ever records an
 * EXPLICIT toggle-OFF for an underlying; reverting to the default deletes
 * the key rather than writing `true`, so the map only grows with real
 * operator choices.
 *
 * `key` must be the SAME canonical underlying-key form every other
 * `selectedUnderlying` comparison in the derivatives page already uses
 * (`selectedUnderlying.toUpperCase()` — see that page's `_strategyStale`
 * derived) — deliberately not a fresh root-resolution helper, to avoid the
 * MCX virtual-root-aliasing drift the architect review flagged.
 *
 * @param {{source?: string}} c
 * @param {Map<string, boolean> | { get(k: string): boolean|undefined }} map
 * @param {string} key
 * @returns {boolean}
 */
export function isDraftLegIncluded(c, map, key) {
  if (c?.source !== 'draft') return true;
  return map?.get(key) !== false;
}

export function interpAt(arr, x, key) {
  if (!arr || arr.length === 0 || x == null || !Number.isFinite(x)) return null;
  if (arr.length === 1) {
    const v = arr[0][key];
    return v == null ? null : Number(v);
  }
  const first = arr[0], last = arr[arr.length - 1];
  if (x <= first.spot) return first[key] == null ? null : Number(first[key]);
  if (x >= last.spot)  return last[key]  == null ? null : Number(last[key]);
  for (let i = 1; i < arr.length; i++) {
    const a = arr[i - 1], b = arr[i];
    if (x >= a.spot && x <= b.spot) {
      const av = a[key], bv = b[key];
      if (av == null || bv == null) return null;
      const span = b.spot - a.spot;
      if (span === 0) return Number(av);
      const t = (x - a.spot) / span;
      return Number(av) + t * (Number(bv) - Number(av));
    }
  }
  return null;
}

