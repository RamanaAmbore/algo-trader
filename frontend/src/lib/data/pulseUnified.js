// pulseUnified.js — Pure row-building helpers for the MarketPulse
// buildUnified compositor.
//
// All functions here are side-effect-free and take explicit arguments —
// no Svelte reactive reads, no module-level state. The component passes a
// `ctx` bag containing function references that wrap any reactive reads
// (e.g. snapOf wraps `untrack(() => getSnapshot(sym))`).
//
// Section order mirrors the original buildUnified implementation so diffs
// remain readable:
//   1. mergeWatchlistRows
//   2. mergePositionRows
//   3. mergeHoldingRows
//   4. mergeUnderlyingAnchors
//   5. mergeMoverRows
//   6. tagWatchedIndices
//   7. finalizeRows
//   8. sortUnifiedRows
//   9. blankTotalsAcc / accumTotalsRow / totalsRowFor — pure TOTAL-row
//      accumulator, extracted from MarketPulse.svelte so it's unit-testable
//      without mounting the component (2026-10 Part A)
//
// Shared utilities (also exported for unit tests):
//   parseSymbolFallback, parseSymbol, fillSymbolMeta, makeRowFactory

// baseDayPnlForPosition injected via ctx bag — see mergePositionRows ctx param.

// Shared identity/qty/price shaping for a draft entry, extracted so
// PerformancePage.svelte can reuse the exact same mapping — see
// draftRowMerge.js's own docblock for the full rationale.
import { draftEntryToPositionRow } from './draftRowMerge.js';

// ── Shared constants ─────────────────────────────────────────────────────────

export const MAJOR_ORDER = { pinned: 0, watchlist: 1, positions: 2, holdings: 3, movers: 4 };

export const MAJOR_SUFFIX = {
  pinned:    '__pin',
  watchlist: '__wl',
  positions: '__pos',
  holdings:  '__hold',
  movers:    '__mov',
};

// Watched-index → underlying mapping. Used by tagWatchedIndices.
export const INDEX_TO_UNDERLYING = {
  'NIFTY 50':           'NIFTY',
  'NIFTY BANK':         'BANKNIFTY',
  'NIFTY FIN SERVICE':  'FINNIFTY',
  'NIFTY IT':           'NIFTYIT',
  'NIFTY MID SELECT':   'MIDCPNIFTY',
  'NIFTY MIDCAP 100':   'MIDCPNIFTY',
  'NIFTY MIDCAP 50':    'MIDCPNIFTY',
  'NIFTY MIDCAP 150':   'MIDCPNIFTY',
  'NIFTY NXT 50':       'NIFTYNXT50',
  'NIFTY SMLCAP 100':   'SMALLCAP',
  'NIFTY SMLCAP 250':   'SMALLCAP',
  'NIFTY SMALLCAP 100': 'SMALLCAP',
  'NIFTY SMALLCAP 50':  'SMALLCAP',
  'SENSEX':             'SENSEX',
  'BANKEX':             'BANKEX',
  'INDIA VIX':          'INDIAVIX',
};

// ── Shared pure utilities ─────────────────────────────────────────────────────

/**
 * Regex-only parser for F&O tradingsymbols when the instruments
 * cache misses (commodity options, new contracts, dev fixtures).
 *
 * @param {string} sym
 * @returns {{ underlying: string|null, kind: string|null, strike: number|null, opt_type: string|null, expiry: string|null }}
 */
export function parseSymbolFallback(sym) {
  const empty = { underlying: null, kind: null, strike: null, opt_type: null, expiry: null };
  if (!sym) return empty;
  const m = /^([A-Z][A-Z&]+?)(\d{2}[A-Z]{3})(\d+)?(CE|PE|FUT)$/.exec(sym);
  if (!m) return empty;
  const [, underlying, expiry, strikeStr, suffix] = m;
  const strike = strikeStr ? Number(strikeStr) : null;
  const opt_type = (suffix === 'CE' || suffix === 'PE') ? suffix : null;
  const kind = opt_type ? 'opt' : (suffix === 'FUT' ? 'fut' : null);
  return { underlying, kind, strike, opt_type, expiry };
}

/**
 * Parse a tradingsymbol using the instruments cache (`getInst`) where
 * available, falling back to the regex parser.
 *
 * @param {string} sym
 * @param {((s: string) => any) | null} getInst
 * @returns {{ underlying: string|null, kind: string|null, strike: number|null, opt_type: string|null, expiry: string|null }}
 */
export function parseSymbol(sym, getInst) {
  const inst = getInst ? getInst(sym) : null;
  if (inst) {
    const t = String(inst.t || '').toUpperCase();
    const k = inst.k != null ? Number(inst.k) : null;
    let optType = null;
    if (t === 'CE' || t === 'PE') optType = t;
    else if (/CE$/i.test(sym)) optType = 'CE';
    else if (/PE$/i.test(sym)) optType = 'PE';
    const kind = optType ? 'opt' : (t === 'FUT' ? 'fut' : (t === 'EQ' ? 'eq' : null));
    return { underlying: inst.u || null, kind, strike: k, opt_type: optType, expiry: inst.x || null };
  }
  return parseSymbolFallback(sym);
}

/**
 * Write symbol-metadata fields (underlying, kind, strike, opt_type, expiry)
 * onto `row` only when the field is still null (first-write wins).
 *
 * @param {Record<string, any>} row
 * @param {string} sym
 * @param {((s: string) => any) | null} getInst
 */
export function fillSymbolMeta(row, sym, getInst) {
  const p = parseSymbol(sym, getInst);
  if (row.underlying == null) row.underlying = p.underlying;
  if (row.kind       == null) row.kind       = p.kind;
  if (row.strike     == null) row.strike     = p.strike;
  if (row.opt_type   == null) row.opt_type   = p.opt_type;
  if (row.expiry     == null) row.expiry     = p.expiry;
}

/**
 * Create the `get(sym, major)` row-factory closure for a `byKey` map.
 *
 * @param {Record<string, any>} byKey
 * @returns {(sym: string, major: string) => Record<string, any>}
 */
export function makeRowFactory(byKey) {
  return function get(sym, major) {
    const key = `${sym}${MAJOR_SUFFIX[major]}`;
    if (byKey[key]) return byKey[key];
    return byKey[key] = {
      key,
      _majorGroup: major,
      _majorOrder: MAJOR_ORDER[major],
      src: { w: false, h: false, p: false, u: false, m: false },
      qty_pos: 0, qty_hold: 0,
      pnl: null, day_pnl: null,
      _avg_num: 0,
      _avg_hold_num: 0,
      // D4/D5 (2026-10-20) — dedicated prev_close accumulators, populated
      // ONLY from the backend's own r.prev_close (never a live-quote field).
      // Mirror _avg_num/_avg_hold_num's accumulate-then-consume pattern —
      // see mergePositionRows / mergeHoldingRows / finalizeRows.
      _prevCloseSsot: 0,
      _prevCloseHoldSsot: 0,
      accounts: new Set(),
    };
  };
}

// ── Internal micro-helpers (reduce duplicated branches across sections) ──────

/**
 * Copy account-level stale flags + price_source / is_animating propagation
 * from a raw broker row onto the aggregated pulse row.
 *
 * This block appears verbatim in mergePositionRows + mergeHoldingRows so it
 * lives in one place. Written for behaviour parity — no logic changes.
 *
 * @param {Record<string, any>} row  target aggregated pulse row (mutated)
 * @param {Record<string, any>} r    raw broker input row
 */
function _propagateStaleAndSource(row, r) {
  if (r.account_stale === true) {
    row.account_stale = true;
    if (r.account_stale_since) row.account_stale_since = r.account_stale_since;
  }
  // baseline_stale (2026-11 Day P&L audit; 6D follow-up corrected the
  // substitute below) — a daily_book snapshot-writer gap, distinct from
  // account_stale (whole-account LKG substitution). OR-merged: one stale
  // contributor is enough to mark the aggregated row. baseDayPnlForPosition(r)
  // contributes that one raw row's own lifetime pnl (never a hard 0 — see
  // nav.js:baselineGapDayPnlSubstitute) to row.day_pnl; row.baseline_stale
  // still drives the "—" display convention (pulseColumns.js) independent
  // of that numeric value.
  if (r.baseline_stale === true) row.baseline_stale = true;
  const _rps = r.price_source ?? r.ltp_source;
  if (_rps && _rps !== 'live') {
    row.price_source = row.price_source && row.price_source !== 'live'
      ? row.price_source : _rps;
  }
  if (r.is_animating === false) row.is_animating = false;
}

/**
 * Collect the set of UPPER underlyings for every CE/PE row in `rows`.
 * Empty when `rows` is empty or all rows are non-option.
 *
 * Extracted from mergeUnderlyingAnchors where the same walk was inlined
 * twice (once for positions, once for holdings).
 *
 * @param {any[]} rows              broker rows to scan
 * @param {((s: string) => any) | null} getInst  instruments cache accessor
 * @returns {Set<string>}
 */
function _optUnderlyingSet(rows, getInst) {
  const out = new Set();
  for (const r of rows) {
    const sym = String(r.symbol || r.tradingsymbol || '').toUpperCase();
    if (!/(CE|PE)$/i.test(sym)) continue;
    const p = parseSymbol(sym, getInst);
    if (p?.underlying) out.add(String(p.underlying).toUpperCase());
  }
  return out;
}

/**
 * Apply quote fields from snap/liveQ priority chain onto a row object.
 * Returns true if ltp was written from snap or liveQ; false if neither
 * source had an ltp value and the caller must handle its own fallback.
 *
 * Module-private — not exported.
 *
 * @param {Record<string, any>} row   target aggregated pulse row (mutated)
 * @param {any}  snap                 symbolStore snapshot (may be null/undefined)
 * @param {any}  liveQ                contracts quote-bag entry (may be null/undefined)
 * @returns {boolean}
 */
function _applyQuoteFields(row, snap, liveQ) {
  const snapLtp = snap?.ltp;
  if (snapLtp != null) {
    row.ltp        = snapLtp;
    row.bid        = snap.bid        ?? liveQ?.bid        ?? row.bid        ?? null;
    row.ask        = snap.ask        ?? liveQ?.ask        ?? row.ask        ?? null;
    row.open       = snap.open       ?? liveQ?.open       ?? row.open       ?? null;
    row.close      = snap.close      ?? liveQ?.close      ?? row.close      ?? null;
    row.change     = snap.day_change     ?? liveQ?.change     ?? row.change     ?? null;
    row.change_pct = snap.day_change_pct ?? liveQ?.change_pct ?? row.change_pct ?? null;
    row.volume     = snap.volume ?? liveQ?.volume ?? row.volume ?? null;
    row.oi         = snap.oi     ?? liveQ?.oi     ?? row.oi     ?? null;
    return true;
  }
  if (liveQ?.ltp) {
    row.ltp        = liveQ.ltp;
    row.bid        = liveQ.bid        ?? row.bid        ?? null;
    row.ask        = liveQ.ask        ?? row.ask        ?? null;
    row.open       = liveQ.open       ?? row.open       ?? null;
    row.close      = liveQ.close      ?? row.close      ?? null;
    row.change     = liveQ.change     ?? row.change     ?? null;
    row.change_pct = liveQ.change_pct ?? row.change_pct ?? null;
    row.volume     = liveQ.volume     ?? row.volume     ?? null;
    row.oi         = liveQ.oi         ?? row.oi         ?? null;
    return true;
  }
  return false; // caller handles its own no-data fallback
}

// ── Section helpers ───────────────────────────────────────────────────────────

/**
 * Apply quote fields from a symbolStore `snap` onto a watchlist row.
 * Always writes all nine fields (null when snap has no value) so grid
 * cells never see `undefined`. Watchlist rows have no liveQ bag.
 *
 * @param {Record<string, any>} row   target row (mutated)
 * @param {any}  snap                 symbolStore snapshot (may be null/undefined)
 */
function _applyWatchlistQuoteFields(row, snap) {
  row.ltp        = snap?.ltp            ?? row.ltp        ?? null;
  row.bid        = snap?.bid            ?? row.bid        ?? null;
  row.ask        = snap?.ask            ?? row.ask        ?? null;
  row.open       = snap?.open           ?? row.open       ?? null;
  row.close      = snap?.close          ?? row.close      ?? null;
  row.change     = snap?.day_change     ?? row.change     ?? null;
  row.change_pct = snap?.day_change_pct ?? row.change_pct ?? null;
  row.volume     = snap?.volume         ?? row.volume     ?? null;
  row.oi         = snap?.oi             ?? row.oi         ?? null;
}

/**
 * Build the set of tradingsymbols already present in visible majors.
 * Used by mergeMoverRows to decide whether a mover symbol already has
 * a row (badge-only) vs needs a brand-new Movers-major row.
 *
 * @param {Record<string, any>} byKey
 * @param {boolean} includePos
 * @param {boolean} includeHold
 * @param {boolean} includeWatch
 * @returns {Set<string>}
 */
function _buildVisibleSymbolSet(byKey, includePos, includeHold, includeWatch) {
  const out = new Set();
  for (const row of Object.values(byKey)) {
    if (!row.tradingsymbol) continue;
    const mg = row._majorGroup;
    if (mg === 'positions' && !includePos)   continue;
    if (mg === 'holdings'  && !includeHold)  continue;
    if (mg === 'watchlist' && !includeWatch) continue;
    out.add(row.tradingsymbol);
  }
  return out;
}

/**
 * Badge every existing row for `sym` with mover metadata.
 * Applies to positions/holdings/watchlist rows that share the same symbol
 * as an incoming mover entry.
 *
 * @param {Record<string, any>} byKey
 * @param {string}              sym            UPPER tradingsymbol
 * @param {any}                 m              raw mover row
 * @param {number|null}         liveChangePct  pre-computed change_pct for this mover
 */
function _badgeExistingRowsForMover(byKey, sym, m, liveChangePct) {
  for (const row of Object.values(byKey)) {
    if (row.tradingsymbol !== sym) continue;
    row.src.m = true;
    row._mover_sticky     = m.sticky ?? row._mover_sticky     ?? false;
    row._mover_change_pct = liveChangePct ?? row._mover_change_pct ?? null;
    _propagateStaleAndSource(row, m);
  }
}

/**
 * Populate a dedicated Movers-major row from the raw mover entry + snap.
 * Caller is responsible for creating the row via `get(sym, 'movers')`.
 *
 * @param {Record<string, any>} row           target movers-major row (mutated)
 * @param {any}                 m             raw mover row
 * @param {any}                 snap          symbolStore snapshot (may be null)
 * @param {number|null}         liveLtp       pre-computed ltp for this mover
 * @param {number|null}         liveChangePct pre-computed change_pct
 * @param {number|null}         liveClose     pre-computed close price
 */
function _populateMoverRow(row, m, snap, liveLtp, liveChangePct, liveClose) {
  row.src.m = true;
  row.exchange      = row.exchange || m.exchange || 'NSE';
  row.tradingsymbol = String(m.tradingsymbol || '').toUpperCase();
  if (m.quote_symbol) row.quote_symbol = m.quote_symbol;
  if (row.ltp        == null && liveLtp       != null) row.ltp        = liveLtp;
  if (row.change_pct == null && liveChangePct != null) row.change_pct = liveChangePct;
  if (row.close      == null && liveClose     != null) row.close      = liveClose;
  if (liveClose != null && row.change == null && row.ltp != null)
    row.change = row.ltp - liveClose;
  if (row.open   == null && snap?.open   != null) row.open   = snap.open;
  if (row.high   == null && snap?.high   != null) row.high   = snap.high;
  if (row.low    == null && snap?.low    != null) row.low    = snap.low;
  if (row.volume == null && snap?.volume != null) row.volume = snap.volume;
  if (row.oi     == null && snap?.oi     != null) row.oi     = snap.oi;
  row._mover_sticky     = m.sticky ?? false;
  row._mover_change_pct = liveChangePct ?? null;
  if (m._moverGroups)    row._moverGroups    = m._moverGroups;
  if (m._moverGroup)     row._moverGroup     = m._moverGroup;
  row._moverDirection = m._moverDirection || ((m.change_pct ?? m._mover_change_pct ?? 0) >= 0 ? 'winners' : 'losers');
  _propagateStaleAndSource(row, m);
}

/**
 * Remove all Movers-major rows from byKey (called when includeMovers=false).
 *
 * @param {Record<string, any>} byKey
 */
function _stripMoversMajor(byKey) {
  for (const [k, row] of Object.entries(byKey)) {
    if (row._majorGroup === 'movers') delete byKey[k];
  }
}

/**
 * Section 1 — merge watchlist rows.
 *
 * Each list carries `is_pinned`; pinned lists → 'pinned' major, others
 * → 'watchlist' major. A symbol in both a pinned list AND a user list
 * creates two rows (one per major) — by design.
 *
 * @param {Record<string, any>} byKey
 * @param {any[]} actLists
 * @param {{ snapOf: (sym: string) => any, getInst: ((s: string) => any) | null }} ctx
 */
export function mergeWatchlistRows(byKey, actLists, ctx) {
  const get = makeRowFactory(byKey);
  const { snapOf, getInst } = ctx;
  for (const list of (actLists || [])) {
    const major = list?.is_pinned ? 'pinned' : 'watchlist';
    for (const it of (list?.items || [])) {
      const sym = String(it.tradingsymbol || '').toUpperCase();
      if (!sym) continue;
      const row = get(sym, major);
      row.exchange      = row.exchange || it.exchange;
      row.tradingsymbol = sym;
      if (it.alias) row.display_name = String(it.alias);
      if (row.watchlist_item_id == null) {
        row.watchlist_item_id = it.id;
        row.watchlist_list_id = list.id;
      }
      row.src.w = true;
      if (major === 'pinned') row._fromPinnedList = true;
      const snap = snapOf(sym);
      _applyWatchlistQuoteFields(row, snap);
      fillSymbolMeta(row, sym, getInst);
      // Propagate is_animating / price_source from the symbolStore
      // snapshot (populated by publishWatchQuotes) so watchlist rows
      // don't default to animating during closed hours.
      if (snap) _propagateStaleAndSource(row, snap);
    }
  }
}

/**
 * Section 2 — merge position rows (major: 'positions').
 *
 * One display row PER (account, symbol) — 2026-10 "Part A" change.
 * Positions for the same symbol held in different accounts no longer
 * merge into a single cross-account row; this matches the Derivatives
 * Legs grid and PerformancePage.svelte, which already key by
 * account+tradingsymbol and never aggregate across accounts.
 * Includes the Day P&L recompute (poll-only — §1, no live-tick delta),
 * realised-today carry, Contract A branch, and price_source / is_animating
 * propagation.
 *
 * @param {Record<string, any>} byKey
 * @param {any[]} pos
 * @param {boolean} includePos
 * @param {Record<string, any>} cq  contracts quote map
 * @param {{
 *   snapOf: (sym: string) => any,
 *   getInst: ((s: string) => any) | null,
 *   baseDayPnlForPosition: (r: any) => number,
 * }} ctx
 */
export function mergePositionRows(byKey, pos, includePos, cq, ctx) {
  if (includePos === false) return;
  const get = makeRowFactory(byKey);
  const { snapOf, getInst, baseDayPnlForPosition } = ctx;
  for (const r of pos) {
    const exch = r.exchange || 'NFO';
    const sym  = String(r.symbol || r.tradingsymbol || '').toUpperCase();
    if (!sym) continue;
    // Base key is always symbol+account (2026-10 Part A — one row per
    // account, no cross-account merge). Lot-pairing split pieces
    // (splitPairedLots, lotPairSplit.js) additionally share the SAME
    // tradingsymbol+account as their sibling piece(s) — bucketing them
    // by the base key alone would merge them straight back into one
    // row, discarding the per-piece pair_group_key the split exists to
    // preserve, so a split piece appends its own `::${lot_piece_label}`
    // on top. The composite key also becomes the row's own `.key` (via
    // makeRowFactory), which pulseRowId() already prefers for ag-Grid
    // row identity — no change needed there.
    const lookupKey = r._isLotSplit
      ? `${sym}::${String(r.account ?? '')}::${r.lot_piece_label}`
      : `${sym}::${String(r.account ?? '')}`;
    const row = get(lookupKey, 'positions');
    row.exchange      = row.exchange || exch;
    row.tradingsymbol = sym;
    // quote_symbol carries the full contract key (e.g. CRUDEOIL25AUGFUT)
    // so _ltpCellClass can look up the flash Set using the same key that
    // tickBus emits, rather than falling through to tradingsymbol (which
    // for mover rows is the bare root). Position rows already use the full
    // tradingsymbol as their key — we propagate it explicitly so the field
    // is always present for consumers that prefer quote_symbol over tradingsymbol.
    if (!row.quote_symbol) row.quote_symbol = sym;
    // product (2026-11 real-money audit fix) — threaded through so a
    // "Close" click (_openTicketFromRow) can pre-fill the ticket's real
    // product (MIS/NRML/CNC) instead of silently defaulting to NRML.
    // Kite only nets a close within the SAME product, so a wrong
    // default here would open an opposite-direction order in a
    // DIFFERENT product next to the still-open position, not a close.
    // `lookupKey` is `sym::account` (no product dimension), so a
    // symbol genuinely held under two products in one account merges
    // into ONE row here. Set product only while every contributing leg
    // agrees; a disagreement leaves it null (OrderTicket then falls
    // back to its own NRML default, same as before this fix) rather
    // than guessing — this one row cannot safely represent two real
    // positions' products at once. Known gap, not fixed by this
    // change: see the handback report for why the merge key itself is
    // left unchanged.
    const _legProduct = r.product != null ? String(r.product).toUpperCase() : null;
    if (row._productSeen === undefined) {
      row.product = _legProduct;
      row._productSeen = true;
    } else if (row.product !== _legProduct) {
      row.product = null;
    }
    row.src.p = true;
    const q   = Number(r.quantity) || 0;
    const avg = Number(r.average_price) || 0;
    row.qty_pos  += q;
    row._avg_num += avg * q;
    // D4/D5 fix (2026-10-20): dedicated prev_close accumulator, populated
    // ONLY from the backend's own r.prev_close — never from any live-quote
    // field (snap/liveQ, read below via _applyQuoteFields). Mirrors
    // _avg_num's accumulate-then-consume pattern so a composite row sums
    // every contributing leg's prior-settlement value correctly, instead
    // of a single overwritten scalar. row.close itself stays live-quote
    // sourced for bid/ask/depth display — untouched by this fix.
    row._prevCloseSsot += (Number(r.prev_close) || 0) * Math.abs(q);
    // Overnight qty summed across accounts for the unified row — "O/N Qty"
    // column. Multi-account rows show the combined overnight carry.
    row.overnight_qty = (row.overnight_qty ?? 0) + (Number(r.overnight_quantity) || 0);
    if (r.account) row.accounts.add(String(r.account));
    // Position-state fields — is_orphan/pair_group_key/has_gtt are
    // per-ACCOUNT backend signals (PositionRow). Prior to
    // 2026-10 Part A, this row could be aggregated across every account
    // holding the same symbol, so these fields were only trustworthy
    // while exactly one account contributed and were reset to null the
    // moment a second account merged in (ambiguity guard). Part A made
    // every row single-account BY CONSTRUCTION (lookupKey always bakes
    // in the account — see above), so `row.accounts.size` can no longer
    // exceed 1 here and the ambiguity this guarded against is
    // structurally impossible — assign straight from the raw row,
    // unconditionally. This mirrors PerformancePage.svelte's own
    // positions grid, which has never aggregated across accounts.
    row.is_orphan      = r.is_orphan === true;
    row.pair_group_key = r.pair_group_key ?? null;
    row.has_gtt        = r.has_gtt === true;
    // lots (2026-12-03 fix) — `PositionRow.lots` (backend/api/schemas.py)
    // is the backend-restored entry lot count for a CLOSED (quantity==0)
    // F&O position (Kite zeroes `quantity`/`average_price` together once
    // net qty hits zero, so the frontend can't re-derive the entry size
    // from qty/lot_size alone any more) — `None` for every OTHER row by
    // design. Never defaulted to 0 and never set when absent: a real 0
    // here would wrongly short-circuit `lotsForRow`'s own `row.lots !=
    // null` fast-path trust-this-value check for a genuinely-open
    // position (see that function's own doc). Additive across a rare
    // same-symbol multi-product merge, same convention as `qty_pos`
    // above, though in practice at most one contributing leg carries a
    // non-null `lots` (closed positions don't span products). Previously
    // never threaded through at all — this is what made the derivatives
    // Legs grid (which reads `c.lots` directly via `legDisplayQty`/
    // `legLotsValue`) show a closed F&O leg's real entry size while
    // MarketPulse's Lots/Qty columns (`lotsForRow`/`pulseDisplayQty`,
    // pulseColumns.js) showed 0/blank for the exact same position.
    if (r.lots != null) row.lots = (row.lots ?? 0) + Number(r.lots);
    // model_price (2026-12-03) — raw per-leg model-derived fair value
    // (`PositionRow.model_price`, backend/api/schemas.py). A pure price
    // field (not amount-shaped), so it is never summed across a merged
    // multi-product row — latest non-null leg wins, matching `product`'s
    // own "never guess, take what agrees" spirit without the ambiguity
    // check (every leg of the same symbol+account prices identically).
    if (r.model_price != null) row.model_price = Number(r.model_price);
    // A composite-keyed lot-split piece is always single-account by
    // construction (account is baked into lookupKey), so the fields above
    // always take the single-account branch for it — propagate the split
    // markers too so symRenderer/_symCellBadges (MarketPulse.svelte) can
    // show the piece label.
    if (r._isLotSplit) {
      row._isLotSplit     = true;
      row.lot_piece_label = r.lot_piece_label;
    }
    // Market fields — symbolStore first, then contracts quote bag fallback.
    const snap  = snapOf(sym);
    const liveQ = cq?.[`${exch}:${sym}`];
    const _hadLtp = _applyQuoteFields(row, snap, liveQ);
    if (!_hadLtp && row.ltp == null) {
      // r.last_price is the broker-seed value (ltp_ts=0); valid fallback before first SSE tick
      row.ltp = r.last_price ?? null;
    }
    // Fallback to broker prev_close (mirrors mergeHoldingRows' fallback at
    // lines ~583-586/594-595, collapsed to one unconditional check since
    // nothing between here and there can set row.close) when close is
    // still unresolved from symbolStore/contracts-quote bag — item 2,
    // positions previously lacked this fallback entirely.
    if (row.close == null && Number(r.prev_close) > 0) row.close = Number(r.prev_close);
    // Day P&L — poll-only (§1): baseDayPnlForPosition(r) is the baseline-diff
    // formula (current_total_profit − prev_settlement_pnl), no live-tick
    // delta layered on top. Positions/holdings Day P&L is purely poll-driven;
    // roots/underlyings remain tick-driven elsewhere (unaffected by this).
    row.day_pnl = (row.day_pnl ?? 0) + baseDayPnlForPosition(r);
    // Total P&L (lifetime, not Day P&L) still recomputes live from the
    // freshest LTP available — this is a distinct metric from Day P&L and
    // is intentionally still tick-sensitive (matches the "P" lifetime pill).
    const _snapLtp   = snap?.ltp;
    const posLiveLtp = (_snapLtp != null && Number(_snapLtp) > 0) ? Number(_snapLtp)
                     : (Number(liveQ?.ltp) > 0 ? Number(liveQ.ltp) : null);
    // Total P&L live recompute.
    if (posLiveLtp != null && avg > 0 && q !== 0) {
      row.pnl = (row.pnl ?? 0) + (posLiveLtp - avg) * q + (Number(r.realised) || 0);
    } else {
      row.pnl = (row.pnl ?? 0) + (Number(r.pnl) || 0);
    }
    // Mirror broker raw values for TOTAL footer parity.
    row._broker_pnl     = (row._broker_pnl     ?? 0) + (Number(r.pnl)             || 0);
    row._broker_day_pnl = (row._broker_day_pnl ?? 0) + baseDayPnlForPosition(r);
    // Propagate provisional flag — row is _provisional only when EVERY
    // contributing account leg is provisional (i.e. no real broker row
    // has merged in yet). Once a real leg lands it clears the flag.
    if (r._provisional === true) {
      if (row._provisional === undefined) row._provisional = true;
      // flag stays true — real rows don't set r._provisional
    } else {
      row._provisional = false;
    }
    _propagateStaleAndSource(row, r);
    fillSymbolMeta(row, sym, getInst);
  }
}

/**
 * Section 2b — merge payoff-draft rows (major: 'positions', source: 'draft').
 *
 * These are NOT real broker positions — no live qty from the broker, no
 * real fill. They render on the Positions grid for VISIBILITY (2026-10
 * operator request: "draft positions visible... marked as draft") and,
 * per the 2026-10 simplification (.claude/PLAN.md "Simplify draft
 * positions to 'a real position, with 3 exceptions'"), now SUM into
 * MarketPulse's own grid-local pinned TOTAL row like any other row —
 * `accumTotalsRow`'s former dedicated `source === 'draft'` exclusion
 * guard was deliberately removed. `day_pnl`/`pnl`/`pnl_pct`/`exp_pnl` are
 * still null and `_cost_basis`/`_prev_market_value`/`qty_hold` still zero
 * here (unchanged by that plan — a draft has no real fill to derive a
 * P&L baseline from), so those specific fields still contribute nothing
 * numerically to the TOTAL — not via a guard, but because there's
 * nothing non-null/non-zero to add. `qty_pos` and (via the TOTAL's
 * separate per-symbol Exp P&L lookup) Exp P&L DO now contribute.
 * `finalizeRows` (below) still special-cases `source === 'draft'` rows so
 * its normal cost/avg recompute never overwrites these deliberately-set
 * fields with a real-looking value.
 *
 * One row per draft entry (never merged with a real position row, even
 * when they share the same tradingsymbol) — the lookup key bakes in the
 * draft's own id.
 *
 * @param {Record<string, any>} byKey
 * @param {any[]} draftEntries  snapshot of payoffDrafts.value.values()
 * @param {{ snapOf: (sym: string) => any, getInst: ((s: string) => any) | null }} ctx
 */
export function mergeDraftRows(byKey, draftEntries, ctx) {
  const get = makeRowFactory(byKey);
  const { snapOf, getInst } = ctx;
  for (const d of (draftEntries || [])) {
    // Shared identity/qty/price/live-quote shaping (draftRowMerge.js) —
    // same mapping PerformancePage.svelte uses, so the two surfaces can
    // never silently drift on how a draft entry becomes a position row.
    const shaped = draftEntryToPositionRow(d, snapOf);
    if (!shaped) continue;
    const lookupKey = `${shaped.tradingsymbol}::draft::${shaped.draftId}`;
    const row = get(lookupKey, 'positions');
    row.exchange      = shaped.exchange || row.exchange || 'NFO';
    row.tradingsymbol = shaped.tradingsymbol;
    if (!row.quote_symbol) row.quote_symbol = shaped.tradingsymbol;
    row.source  = 'draft';
    row.draftId = shaped.draftId;
    row.account = shaped.account;
    if (shaped.account) row.accounts.add(String(shaped.account));
    row.underlying = shaped.underlying || row.underlying || null;
    row.qty_pos  = shaped.qty;
    row.qty_hold = 0;
    row.avg_combined = shaped.avg_cost;
    // A draft is a real position everywhere except creation/margin/chase/
    // bracket/close (2026-10 simplification) — its P&L is computed the
    // same "new position opened today" way PerformancePage's own
    // _buildDraftPositionRows does (no prior settlement, so day_pnl ==
    // lifetime pnl), not nulled. Keeps the two surfaces from silently
    // disagreeing on whether a draft has any P&L at all.
    // shaped.ltp/avg_cost are `null` (never `0`) when genuinely unknown —
    // `Number(null) === 0` in JS, so check `!= null` BEFORE converting,
    // or a cold symbol (no live tick yet) would be misread as a
    // confirmed ltp of 0 and produce a fake, large P&L number.
    const _hasPrice = shaped.ltp != null && shaped.avg_cost != null;
    const _ltp = _hasPrice ? Number(shaped.ltp) : null;
    const _avg = _hasPrice ? Number(shaped.avg_cost) : null;
    const _qty = Number(shaped.qty) || 0;
    const _draftPnl = _hasPrice ? (_ltp - _avg) * _qty : null;
    row.day_pnl  = _draftPnl;
    row.pnl      = _draftPnl;
    row.pnl_pct  = (_hasPrice && _avg !== 0) ? ((_ltp - _avg) / _avg) * 100 : null;
    row.exp_pnl  = _draftPnl;
    row._cost_basis        = _hasPrice ? _avg * _qty : 0;
    row._prev_market_value = _hasPrice ? _avg * _qty : 0;
    row.day_pct  = row.pnl_pct;
    row.has_gtt        = null;
    row.pair_group_key = null;
    row.is_orphan       = false;
    // Live tick via symbolStore — never the stored entry's own `.ltp`
    // field (payoffDrafts.svelte.js documents it as always empty/stale).
    row.ltp        = shaped.ltp;
    row.bid        = shaped.bid;
    row.ask        = shaped.ask;
    row.open       = shaped.open;
    row.close      = shaped.close;
    row.change     = shaped.change;
    row.change_pct = shaped.change_pct;
    fillSymbolMeta(row, shaped.tradingsymbol, getInst);
  }
}

/**
 * Section 3 — merge holdings rows (major: 'holdings').
 *
 * @param {Record<string, any>} byKey
 * @param {any[]} hold
 * @param {boolean} includeHold
 * @param {Record<string, any>} cq  contracts quote map
 * @param {{
 *   snapOf: (sym: string) => any,
 *   getInst: ((s: string) => any) | null,
 *   isMarketOpen: () => boolean,
 * }} ctx
 */
export function mergeHoldingRows(byKey, hold, includeHold, cq, ctx) {
  if (includeHold === false) return;
  const get = makeRowFactory(byKey);
  const { snapOf, getInst, isMarketOpen } = ctx;  // isMarketOpen: explicit interface contract; no closed-hours gate by design (snapshot LTP is valid post-close)
  for (const r of hold) {
    const exch = r.exchange || 'NSE';
    const sym  = String(r.symbol || r.tradingsymbol || '').toUpperCase();
    if (!sym) continue;
    const row = get(sym, 'holdings');
    row.exchange      = row.exchange || exch;
    row.tradingsymbol = sym;
    // Propagate quote_symbol explicitly — same rationale as mergePositionRows.
    // Holdings use equity symbols which are identical in both fields, but
    // having quote_symbol present ensures _ltpCellClass uses the consistent
    // lookup path (quote_symbol || tradingsymbol) for all row types.
    if (!row.quote_symbol) row.quote_symbol = sym;
    row.src.h = true;
    const heldQty = Number(r.quantity) || 0; // opening_quantity is a reference field — CLAUDE.md prohibits use in P&L
    row.qty_hold += heldQty;
    row._avg_hold_num += (Number(r.average_price) || 0) * heldQty;
    // D4/D5 fix (2026-10-20) — holdings-leg counterpart of the positions
    // accumulator above; see mergePositionRows' matching comment.
    row._prevCloseHoldSsot += (Number(r.prev_close) || 0) * Math.abs(heldQty);
    if (r.account) row.accounts.add(String(r.account));
    // Market fields — symbolStore first, then contracts quote bag fallback.
    const snap  = snapOf(sym);
    const liveQ = cq?.[`${exch}:${sym}`];
    const _snapLtp = snap?.ltp;
    const _hadLtp  = _applyQuoteFields(row, snap, liveQ);
    // Holdings snap-branch: close falls back to broker r.prev_close when
    // snap.close / liveQ.close / row.close are all null (position branch
    // does NOT have this extra tail — holdings-specific). `close_price`
    // was renamed to `prev_close` (commit 933a9a88) — reading the dead
    // field here produced `Number(undefined) === NaN`, which `?? null`
    // never catches (nullish-coalescing only fires on null/undefined,
    // not NaN), silently corrupting row.close to NaN for every holding.
    // `> 0` guard (not `!= null`) matches HoldingRow.prev_close's
    // "0.0 means not yet available" convention.
    if (_snapLtp != null && row.close == null) {
      const pc = Number(r.prev_close);
      if (pc > 0) row.close = pc;
    }
    if (!_hadLtp) {
      // r.last_price is the broker-seed value (ltp_ts=0); valid fallback before first SSE tick
      if (row.ltp == null) row.ltp = r.last_price ?? null;
      if (r.day_change != null && row.change == null)
        row.change = Number(r.day_change);
      if (r.day_change_percentage != null && row.change_pct == null)
        row.change_pct = Number(r.day_change_percentage);
      if (row.close == null && Number(r.prev_close) > 0)
        row.close = Number(r.prev_close);
    }
    if (liveQ?.volume != null) row.volume = liveQ.volume;
    if (liveQ?.oi     != null) row.oi     = liveQ.oi;
    // Total P&L / LTP display — use snapshot LTP regardless of market-open state.
    const liveHold = (_snapLtp != null && Number(_snapLtp) > 0) ? Number(_snapLtp)
                   : (Number(liveQ?.ltp) > 0 ? Number(liveQ.ltp)
                   : (Number(r.last_price) > 0 ? Number(r.last_price) : null));
    // Day P&L specifically is poll-only (item-8 fix): unlike liveHold above,
    // this excludes `_snapLtp` (SSE-tick-driven) so it matches
    // portfolioStore's `_holdTier1` (NavStrip H slot — poll-only per §1),
    // which is now poll-only by design. `positionsDerivedStore`/
    // `holdingsDayPnlStore`'s setFromPulse overrides are confirmed no-op
    // dead code, so this is the only place Pulse's own holdings Day P&L is
    // computed; without this it could silently diverge from NavStrip H
    // between polls on a live price tick. liveQ (batchQuote contracts bag)
    // and r.last_price (broker poll) are both poll-sourced — only the SSE
    // tick term is excluded.
    const pollHold = (Number(liveQ?.ltp) > 0 ? Number(liveQ.ltp)
                   : (Number(r.last_price) > 0 ? Number(r.last_price) : null));
    const holdClose = Number(r.prev_close) || 0;
    const holdAvg   = Number(r.average_price) || 0;
    const holdDcv = Number(r.day_change_val) || 0;
    // Guard 1: holdClose<=0 → (ltp-0)*qty = current value, not day P&L (also guards negative previous_close).
    // Guard 2: holdClose===holdAvg → computes lifetime P&L instead of day P&L.
    // Guard 3: |pollHold-holdClose|≤0.005 → post-settlement, ltp≈close → use dcv.
    // Mirrors holdingsDayPnlStore._store formula exactly.
    // NOTE: close_price is NOT used (removed from fallback chain per CLAUDE.md fix).
    if (holdClose <= 0 || holdClose === holdAvg) {
      row.day_pnl = (row.day_pnl ?? 0) + holdDcv;
    } else if (pollHold != null && holdClose > 0 && heldQty !== 0
               && Math.abs(pollHold - holdClose) > 0.005) {
      row.day_pnl = (row.day_pnl ?? 0) + (pollHold - holdClose) * heldQty;
    } else {
      // Holdings: day_change_val is correct (no new-position overnight_qty=0 edge case — holdings don't have intraday P&L splits)
      row.day_pnl = (row.day_pnl ?? 0) + holdDcv;
    }
    if (liveHold != null && holdAvg > 0 && heldQty !== 0) {
      row.pnl = (row.pnl ?? 0) + (liveHold - holdAvg) * heldQty;
    } else {
      row.pnl = (row.pnl ?? 0) + (Number(r.pnl) || 0);
    }
    row.pnl_per_share = (liveHold != null && heldQty !== 0)
      ? (liveHold - holdAvg)
      : (Number(r.pnl_per_share) || 0);
    row._broker_pnl     = (row._broker_pnl     ?? 0) + (Number(r.pnl)             || 0);
    row._broker_day_pnl = (row._broker_day_pnl ?? 0) + (Number(r.day_change_val) || 0);
    _propagateStaleAndSource(row, r);
    fillSymbolMeta(row, sym, getInst);
  }
}

/**
 * Section 4 — merge option-underlying anchor rows.
 *
 * Anchors group option positions/holdings under their underlying symbol.
 * Gate: only create an anchor in a major when that major's toggle is on
 * AND at least one CE/PE is present in the scoped input for that major.
 *
 * @param {Record<string, any>} byKey
 * @param {Record<string, any>} uq  underlyings quote map (from pulseQuotes)
 * @param {any[]} pos
 * @param {any[]} hold
 * @param {boolean} includePos
 * @param {boolean} includeHold
 * @param {{ getInst: ((s: string) => any) | null, snapOf: (sym: string) => any }} ctx
 */
export function mergeUnderlyingAnchors(byKey, uq, pos, hold, includePos, includeHold, ctx) {
  const get = makeRowFactory(byKey);
  const { getInst, snapOf } = ctx;
  // Scoped option-underlying sets — anchors are gated on presence of at least
  // one CE/PE within the enabled major's scoped rows.
  const posOptUnderlyings  = _optUnderlyingSet(includePos  === false ? [] : pos,  getInst);
  const holdOptUnderlyings = _optUnderlyingSet(includeHold === false ? [] : hold, getInst);
  for (const [, q] of Object.entries(uq)) {
    const info = q._resolved;
    if (!info) continue;
    // D6 fix (2026-10-20): snap/liveQ for the shared _applyQuoteFields
    // entry point every real position/holding/watchlist row already uses.
    // `q` itself IS the raw batchQuote item (same shape as the `liveQ`
    // contracts-bag entry real rows read — see buildQuoteMaps/pulseLoad.js)
    // plus a `_resolved` wrapper key _applyQuoteFields simply ignores.
    // `snap` is symbolStore's own copy of the same batchQuote item
    // (publishPulseQuotes pushes it there too), keyed by the anchor's
    // resolved tradingsymbol — same overwrite-on-fresh-snap semantics real
    // rows get, replacing the old bespoke fill-only-when-null helper.
    const snap = snapOf(info.tradingsymbol);
    const anchorMajor = info._major || 'positions';
    if (anchorMajor === 'positions' && includePos  === false) continue;
    if (anchorMajor === 'holdings'  && includeHold === false) continue;
    const _uKey = String(info.displayUnderlying || info.underlying_group || '').toUpperCase();
    if (anchorMajor === 'positions' && _uKey && !posOptUnderlyings.has(_uKey)) continue;
    if (anchorMajor === 'holdings'  && _uKey && !holdOptUnderlyings.has(_uKey)) continue;
    // 2026-10 Part A follow-up: Positions rows are now keyed
    // `${symbol}::${account}` (one row per account), never bare symbol,
    // so `get(info.tradingsymbol, 'positions')` below would no longer
    // find/merge into an existing held-position row that happens to
    // share the anchor's own tradingsymbol (e.g. an MCX option's
    // underlying anchor resolves to the SAME future contract the
    // operator also holds directly) — it would instead silently create
    // a SECOND, spot-only row for that exact symbol, duplicating it in
    // the Positions grid. Holdings anchors are unaffected (mergeHoldingRows
    // still keys by bare symbol, unchanged by Part A). When one or more
    // real position rows already carry this exact tradingsymbol, enrich
    // each of them in place and skip creating the bare-keyed row;
    // otherwise fall back to the original bare-keyed anchor-only row
    // (the common case — no position exists for this exact symbol).
    // 2026-10 fix: exclude draft rows (payoff-store, display-only — see
    // mergeDraftRows) from this match. A draft on the anchor's own exact
    // contract would otherwise get silently enriched in place (src.u,
    // underlying/kind overwritten) and the `continue` below would skip
    // creating the real anchor row entirely — suppressing the legitimate
    // underlying-anchor display whenever a draft happens to share that
    // symbol. Real held rows are unaffected by this guard.
    const existingPosRows = anchorMajor === 'positions'
      ? Object.values(byKey).filter(
          (r) => r._majorGroup === 'positions' && r.source !== 'draft'
            && r.tradingsymbol === info.tradingsymbol)
      : [];
    if (existingPosRows.length > 0) {
      for (const row of existingPosRows) {
        row.exchange   = row.exchange || info.exchange;
        row.src.u      = true;
        row.underlying = info.displayUnderlying || info.underlying_group;
        row.kind       = info.kind;
        _applyQuoteFields(row, snap, q);
      }
      continue;
    }
    const row = get(info.tradingsymbol, anchorMajor);
    row.exchange      = row.exchange || info.exchange;
    row.tradingsymbol = info.tradingsymbol;
    row.src.u = true;
    // Explicit synthetic-row marker (2026-10-18 fix) — `src.u` alone
    // isn't a safe signal for "this row isn't a real position": the
    // `existingPosRows` branch above also sets `src.u = true` on REAL
    // held rows that happen to share the anchor's tradingsymbol. This
    // row, by contrast, was just CREATED by `get()` above and carries
    // no `accounts` (the factory seeds an empty Set — see
    // `makeRowFactory`) — it is never a real position.
    row._isUnderlyingAnchor = true;
    row.underlying = info.displayUnderlying || info.underlying_group;
    row.kind       = info.kind;
    _applyQuoteFields(row, snap, q);
  }
}

/**
 * Section 5 — merge mover rows.
 *
 * Every mover symbol creates one Movers-major row (keyed via `__mov`
 * suffix) regardless of membership in other majors. Symbols already
 * in other visible majors are additionally badged `src.m = true`.
 *
 * @param {Record<string, any>} byKey
 * @param {any[]} moverRows
 * @param {boolean} includeMovers
 * @param {boolean} includePos
 * @param {boolean} includeHold
 * @param {boolean} includeWatch
 * @param {{ snapOf: (sym: string) => any }} ctx
 */
export function mergeMoverRows(byKey, moverRows, includeMovers, includePos, includeHold, includeWatch, ctx) {
  const get = makeRowFactory(byKey);
  const { snapOf } = ctx;
  const existingSymbols = _buildVisibleSymbolSet(byKey, includePos, includeHold, includeWatch);
  for (const m of (moverRows || [])) {
    const sym = String(m.tradingsymbol || '').toUpperCase();
    if (!sym) continue;
    const snap = snapOf(sym);
    const liveLtp = snap?.ltp ?? m.last_price ?? null;
    // Prefer moversStore-owned change_pct over symbolStore during closed hours
    // to avoid poll-to-poll oscillation from multiple publishers.
    const liveChangePct = m.change_pct ?? snap?.day_change_pct ?? null;
    const liveClose     = snap?.close  ?? m.previous_close     ?? null;
    if (existingSymbols.has(sym)) {
      _badgeExistingRowsForMover(byKey, sym, m, liveChangePct);
    }
    // Create dedicated Movers-major row (both pure movers AND symbols
    // already in other majors get one via the __mov key).
    _populateMoverRow(get(sym, 'movers'), m, snap, liveLtp, liveChangePct, liveClose);
  }
  // Strip Movers-major rows when showMovers is off.
  if (!includeMovers) _stripMoversMajor(byKey);
}

/**
 * Section 6 — tag watched index symbols with their canonical underlying.
 *
 * Re-tags tradingsymbol → underlying so the sort groups indices with
 * their derivative chains.
 *
 * @param {Record<string, any>} byKey
 */
export function tagWatchedIndices(byKey) {
  for (const row of Object.values(byKey)) {
    const tag = INDEX_TO_UNDERLYING[String(row.tradingsymbol || '').toUpperCase()];
    if (tag) {
      row.underlying = tag;
      row.kind       = 'spot';
    }
  }
}

/**
 * Section 7 — finalize rows: weighted averages, combined avg, inv/cur
 * value, day_pct, _prev_market_value, _acctColor. Cleans up temp fields.
 *
 * @param {Record<string, any>} byKey
 * @param {{
 *   directional: (changePct: number|null, qty: number) => number|null,
 *   leadAccount: (row: any) => string|null,
 *   acctColor: (acct: string) => string|null,
 * }} ctx
 */
export function finalizeRows(byKey, ctx) {
  const { directional, leadAccount, acctColor } = ctx;
  for (const row of Object.values(byKey)) {
    if (row.source === 'draft') {
      // Draft rows are display-only (see mergeDraftRows docblock) —
      // avg_combined/_cost_basis/_prev_market_value/day_pct were already
      // set there (avg_combined from the store's own avg_cost;
      // _cost_basis/_prev_market_value pinned to 0). The normal cost/avg
      // recompute below reads `_avg_num` (always 0 for a draft row, since
      // mergeDraftRows never accumulates into it), which would silently
      // overwrite avg_combined with 0 and leave the zeroed cost/prev-value
      // fields untouched anyway — skip the recompute entirely rather than
      // relying on that coincidence. Still resolve the lead-account tint
      // for visual consistency with real rows.
      delete row._avg_num;
      delete row._avg_hold_num;
      delete row._prevCloseSsot;
      delete row._prevCloseHoldSsot;
      const _leadDraft = leadAccount(row);
      row._acctColor = _leadDraft ? acctColor(_leadDraft) : null;
      continue;
    }
    if (row.qty_pos !== 0) {
      row.avg_pos = row._avg_num / row.qty_pos;
    }
    if (row.qty_hold !== 0) {
      row.avg_hold = row._avg_hold_num / row.qty_hold;
    }
    const posCost  = Math.abs(row._avg_num);
    const holdCost = Math.abs(row._avg_hold_num);
    const denom    = Math.abs(row.qty_pos) + Math.abs(row.qty_hold);
    row.avg_combined = denom > 0 ? (posCost + holdCost) / denom : null;
    row._cost_basis  = posCost + holdCost;
    const heldAbs = Math.abs(row.qty_hold);
    const ltpNum  = Number(row.ltp);
    row.inv_val = heldAbs > 0 ? holdCost : null;
    row.cur_val = (heldAbs > 0 && Number.isFinite(ltpNum) && ltpNum > 0)
      ? ltpNum * heldAbs
      : null;
    delete row._avg_num;
    delete row._avg_hold_num;
    const netQty = (Number(row.qty_pos) || 0) + (Number(row.qty_hold) || 0);
    row.day_pct = directional(row.change_pct, netQty);
    // D4/D5 fix (2026-10-20): previous market value is derived EXCLUSIVELY
    // from the backend's own prev_close (accumulated per-leg in
    // mergePositionRows/mergeHoldingRows above), never from row.close
    // (which stays live-quote-sourced for bid/ask/depth display — see
    // _applyQuoteFields — intentionally untouched by this fix). When no
    // leg carries a prior settlement (position opened today, no prior
    // session close yet), fall back to cost basis (|avg_cost × qty|,
    // already computed above as _cost_basis) so Chg% renders a real
    // percentage instead of blanking — mirrors the backend's own
    // day_change_percentage fallback.
    const _prevCloseSum = Math.abs(Number(row._prevCloseSsot) || 0)
      + Math.abs(Number(row._prevCloseHoldSsot) || 0);
    delete row._prevCloseSsot;
    delete row._prevCloseHoldSsot;
    row._prev_market_value = _prevCloseSum > 0 ? _prevCloseSum : row._cost_basis;
    const _lead = leadAccount(row);
    row._acctColor = _lead ? acctColor(_lead) : null;
  }
}

/**
 * Section 8 — sort the unified row array.
 *
 * Sort key priority: groupBucket → manual groupOrder → localeCompare →
 * tier (spot/fut/opt) → strike ASC → CE before PE.
 *
 * @param {any[]} out  flat array from Object.values(byKey)
 * @param {Record<string, number>} groupOrder  operator manual overrides
 * @param {string[]} detachedSymbols
 * @returns {any[]}  mutates and returns out
 */
// Kind → tier rank for sortUnifiedRows. spot before fut before opt.
const _TIER_RANK = { spot: 0, fut: 1, opt: 2 };

// Opt-type rank within same-strike option pair. CE before PE, else last.
const _OPT_TYPE_RANK = { CE: 0, PE: 1 };

/**
 * Compare two rows within the SAME group (same underlying, same bucket).
 * Ordering: tier ASC → within opt: strike ASC → CE before PE → symbol alpha.
 *
 * @param {any} a
 * @param {any} b
 * @returns {number}
 */
function _compareSameGroup(a, b) {
  const ta = _TIER_RANK[a.kind] ?? 3;
  const tb = _TIER_RANK[b.kind] ?? 3;
  if (ta !== tb) return ta - tb;
  if (a.kind === 'opt' && b.kind === 'opt') {
    const sa = a.strike ?? 0, sb = b.strike ?? 0;
    if (sa !== sb) return sa - sb;
    const oa = _OPT_TYPE_RANK[a.opt_type] ?? 2;
    const ob = _OPT_TYPE_RANK[b.opt_type] ?? 2;
    return oa - ob;
  }
  return (a.tradingsymbol || '').localeCompare(b.tradingsymbol || '');
}

/**
 * Compare two DIFFERENT groups by operator manual `order` map.
 * Ordered groups win over unordered ones (which then fall back to alpha).
 *
 * @param {string} ga
 * @param {string} gb
 * @param {(g: string) => number|null} rankOf
 * @returns {number}
 */
function _compareGroups(ga, gb, rankOf) {
  const ra = rankOf(ga), rb = rankOf(gb);
  if (ra != null && rb != null && ra !== rb) return ra - rb;
  if (ra != null && rb == null) return -1;
  if (ra == null && rb != null) return  1;
  return ga.localeCompare(gb);
}

/**
 * Assign a src-based bucket rank to a row.
 *   watchlist:1, positions:2, holdings:3, other:4
 * Called per-row when building the group→minBucket map.
 *
 * @param {any} r
 * @returns {number}
 */
function _srcBucket(r) {
  if (r.src?.w) return 1;
  if (r.src?.p) return 2;
  if (r.src?.h) return 3;
  return 4;
}

export function sortUnifiedRows(out, groupOrder, detachedSymbols) {
  const detachedSet = new Set((detachedSymbols || []).map(s => s.toUpperCase()));
  const groupKey = (r) => {
    const sym = String(r.tradingsymbol || '').toUpperCase();
    if (detachedSet.has(sym)) return `__DETACHED__${sym}`;
    return r.underlying || `~~${r.tradingsymbol || ''}`;
  };
  // Group → minimum src-bucket rank. Every group inherits its most-privileged
  // member's bucket (watchlist beats positions beats holdings beats other).
  const groupBucket = {};
  for (const r of out) {
    const g = String(groupKey(r));
    const bucket = _srcBucket(r);
    if (groupBucket[g] == null || bucket < groupBucket[g]) {
      groupBucket[g] = bucket;
    }
  }
  const order = groupOrder || {};
  const rankOf = (g) => {
    const u = String(g || '').toUpperCase();
    return order[u] != null ? order[u] : null;
  };
  out.sort((a, b) => {
    const ga = String(groupKey(a)), gb = String(groupKey(b));
    const ba = groupBucket[ga] ?? 2, bb = groupBucket[gb] ?? 2;
    if (ba !== bb) return ba - bb;
    if (ga !== gb) return _compareGroups(ga, gb, rankOf);
    return _compareSameGroup(a, b);
  });
  return out;
}

/**
 * Section 8b — stable partition that moves every draft row (payoff-store,
 * display-only — see mergeDraftRows) to the bottom of `rows`, below every
 * real position. 2026-10 operator design decision (misread-risk): a
 * hypothetical row sitting among real money rows, even when correctly
 * tagged + excluded from totals, is too easy to glance past as real —
 * grouping drafts at one edge makes the separation unmistakable (matches
 * Sensibull's Draft Portfolios / thinkorswim's Simulated Trades keeping
 * hypothetical legs structurally separate from the real book).
 *
 * `Array.prototype.filter` preserves relative order, so each group keeps
 * its own existing order — this is a pure reshuffle, not a re-sort within
 * either group. Applied AFTER the normal sort (sortUnifiedRows / a
 * caller's own comparator), not instead of it.
 *
 * @param {any[]} rows
 * @returns {any[]} new array — real rows first (original relative order),
 *   then draft rows (original relative order)
 */
export function sortDraftsLast(rows) {
  if (!rows?.length) return rows ?? [];
  const real  = rows.filter(r => r.source !== 'draft');
  const draft = rows.filter(r => r.source === 'draft');
  if (draft.length === 0) return rows;
  return [...real, ...draft];
}

/**
 * Section 9 — TOTAL-row accumulator for the Positions / Holdings grids.
 * Extracted from MarketPulse.svelte (2026-10 Part A) so it's a pure,
 * Vitest-reachable function rather than a closure inside the .svelte file.
 */

/**
 * Fresh accumulator seed for accumTotalsRow/totalsRowFor.
 * `_countedExpSyms` is a per-pass dedup guard (see accumTotalsRow) — it
 * lives on the accumulator object so a fresh pass always resets it by
 * construction (no module-level state to forget to clear).
 */
export function blankTotalsAcc() {
  return {
    day_pnl: 0, pnl: 0, cost: 0, prevMktVal: 0,
    invSum: 0, curSum: 0, qty_pos: 0, qty_hold: 0,
    exp_pnl: 0,
    anyDayPnl: false, anyPnl: false, anyInv: false, anyCur: false,
    _countedExpSyms: new Set(),
  };
}

/**
 * Accumulate one display row into `acc` (mutates in place).
 *
 * `expPnlByKey` is the bare-tradingsymbol → {exp_pnl, extrinsic} map
 * (MarketPulse.svelte's `_filteredExpPnlByKey`) — already a cross-account
 * total for the currently-filtered accounts.
 *
 * 2026-10 Part A dedup guard: `mergePositionRows` now produces one row
 * PER ACCOUNT for a symbol held in multiple accounts, so this function
 * can be called N times for the same bare symbol in one `rows` pass.
 * `expPnlByKey[sym]` is already the full cross-account total — adding it
 * once per contributing row would inflate the TOTAL by N×. `_countedExpSyms`
 * tracks which bare symbols have already contributed to THIS accumulation
 * pass so each unique symbol's cross-account Exp P&L is added exactly once,
 * regardless of how many account-rows now represent it.
 *
 * @param {ReturnType<typeof blankTotalsAcc>} acc
 * @param {any} r
 * @param {Record<string, {exp_pnl: number|null, extrinsic: number|null}>} [expPnlByKey]
 */
export function accumTotalsRow(acc, r, expPnlByKey) {
  // 2026-10 simplification (see .claude/PLAN.md "Simplify draft positions
  // to 'a real position, with 3 exceptions'") — the former `source ===
  // 'draft'` early-return excluding a draft row from every TOTAL-row sum
  // is REMOVED. A draft now sums in exactly like any other row: its
  // qty_pos and (via the expPnlByKey lookup below) Exp P&L contribute to
  // MarketPulse's own grid-local pinned TOTAL. day_pnl/pnl/_cost_basis/
  // _prev_market_value still contribute nothing numerically — not via a
  // guard here, but because mergeDraftRows() (unchanged by this plan)
  // still sets those fields to null/0 for a draft row, same as before.
  const rowPnl    = r.pnl     ?? r._broker_pnl;
  const rowDayPnl = r.day_pnl ?? r._broker_day_pnl;
  if (rowDayPnl != null) { acc.day_pnl += Number(rowDayPnl) || 0; acc.anyDayPnl = true; }
  if (rowPnl    != null) { acc.pnl     += Number(rowPnl)    || 0; acc.anyPnl    = true; }
  acc.cost       += Math.abs(Number(r._cost_basis)        || 0);
  acc.prevMktVal += Math.abs(Number(r._prev_market_value) || 0);
  if (r.inv_val != null) { acc.invSum += Number(r.inv_val) || 0; acc.anyInv = true; }
  if (r.cur_val != null) { acc.curSum += Number(r.cur_val) || 0; acc.anyCur = true; }
  acc.qty_pos  += Number(r.qty_pos)  || 0;
  acc.qty_hold += Number(r.qty_hold) || 0;
  if (r.qty_pos) {
    const sym = String(r.tradingsymbol || '').toUpperCase();
    if (!acc._countedExpSyms.has(sym)) {
      acc._countedExpSyms.add(sym);
      acc.exp_pnl += Number(expPnlByKey?.[sym]?.exp_pnl) || 0;
    }
  }
}

/**
 * Build the TOTAL row for one major (positions / holdings). Wrapped in an
 * array by the caller for direct use as ag-Grid `pinnedBottomRowData`.
 *
 * @param {any[]} rows
 * @param {string} major
 * @param {string} label
 * @param {Record<string, {exp_pnl: number|null, extrinsic: number|null}>} [expPnlByKey]
 * @returns {any|null}
 */
export function totalsRowFor(rows, major, label, expPnlByKey) {
  if (!rows?.length) return null;
  const acc = blankTotalsAcc();
  for (const r of rows) accumTotalsRow(acc, r, expPnlByKey);
  return {
    key: `__total_${major}`,
    _isTotal: true,
    _majorGroup: major,
    tradingsymbol: label,
    day_pnl:  acc.anyDayPnl ? acc.day_pnl : null,
    pnl:      acc.anyPnl    ? acc.pnl     : null,
    _cost_basis: acc.cost,
    _prev_market_value: acc.prevMktVal,
    inv_val:  acc.anyInv ? acc.invSum : null,
    cur_val:  acc.anyCur ? acc.curSum : null,
    qty_pos: acc.qty_pos, qty_hold: acc.qty_hold,
    exp_pnl: acc.exp_pnl || null,
  };
}

