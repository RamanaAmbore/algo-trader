import { resolveVirtual } from './rootOf.js';

/**
 * Resolve an underlying name to a tradeable tradingsymbol + exchange.
 *
 * Mirrors the backend `derivatives.underlying_ltp_key` /
 * `is_mcx_underlying` + `findNearestFuture` chain.
 *
 *   Indices (NIFTY, BANKNIFTY, …)    → spot tradingsymbol on NSE/BSE
 *   MCX commodities (GOLD, CRUDEOIL) → nearest expiry future
 *   CDS currencies (USDINR)           → nearest expiry future
 *   Everything else                   → NSE: <name> spot
 *
 * findNearestFut is injected so the function stays pure-data (no
 * import of instruments.js from this layer — the instruments cache
 * has a loading lifecycle the caller owns).
 *
 * @param {string} name
 * @param {((u:string) => any) | null | undefined} findNearestFut
 * @returns {{
 *   tradingsymbol: string, exchange: string, quoteKey: string,
 *   underlying_group: string, kind: 'spot'|'fut'|'mcx',
 * } | null}
 */
export function resolveUnderlying(name, findNearestFut) {
  const n = String(name || '').toUpperCase();
  if (!n) return null;
  // _NEXT virtual roots (e.g. CRUDEOIL_NEXT, USDINR_NEXT) carry the bare
  // commodity/currency root in the set lookups. Strip the suffix so we
  // match MCX_COMMODITIES / CDS_CURRENCIES correctly — the sets contain
  // bare roots only (CRUDEOIL, USDINR, …).
  const isNext = n.endsWith('_NEXT');
  const root = isNext ? n.slice(0, -5) : n;
  const idx = INDEX_LTP_KEY[root];
  if (idx) {
    return {
      tradingsymbol: idx.tradingsymbol,
      exchange: idx.exchange,
      quoteKey: `${idx.exchange}:${idx.tradingsymbol}`,
      underlying_group: root,
      kind: 'spot',
    };
  }
  if (MCX_COMMODITIES.has(root)) {
    // _NEXT means back/next-month (rootOf.js / ChartWorkspace.svelte's
    // established meaning — e.g. CRUDEOIL_NEXT → CRUDEOIL26JULFUT when
    // front-month is CRUDEOIL26JUNFUT), NOT front-month. Resolve via
    // rootOf.js's seeded two-slot map (front/back), same mechanism
    // ChartWorkspace already uses for its own _NEXT historical-data path.
    if (isNext) {
      const resolved = resolveVirtual(n, 'MCX');
      if (resolved && resolved !== n) {
        return {
          tradingsymbol: resolved,
          exchange: 'MCX',
          quoteKey: `MCX:${resolved}`,
          underlying_group: root,
          kind: 'fut',
        };
      }
      // Back-month slot not yet seeded (cold instruments cache) — fall
      // through to the front-month resolution below rather than return
      // nothing; a stale-but-present quote beats none.
    }
    const fut = findNearestFut?.(root);
    if (fut?.s && fut?.e) {
      return {
        tradingsymbol: fut.s,
        exchange: fut.e,
        quoteKey: `${fut.e}:${fut.s}`,
        underlying_group: root,
        kind: 'fut',
      };
    }
    // MCX commodity with no resolvable nearest future — fall through
    // to a stub anchor (commodity name as tradingsymbol, no live
    // quote). Better than dropping the anchor entirely: GOLDM /
    // GOLDPETAL / similar mini contracts may have option positions
    // even when MCX hasn't published a matching nearest-future
    // tradingsymbol the instruments cache can find.
    return {
      tradingsymbol: root,
      exchange: 'MCX',
      quoteKey: `MCX:${root}`,   // synthetic; quote will silently miss
      underlying_group: root,
      kind: 'mcx',
    };
  }
  if (CDS_CURRENCIES.has(root)) {
    // Same _NEXT = back-month semantics as the MCX branch above.
    if (isNext) {
      const resolved = resolveVirtual(n, 'CDS');
      if (resolved && resolved !== n) {
        return {
          tradingsymbol: resolved,
          exchange: 'CDS',
          quoteKey: `CDS:${resolved}`,
          underlying_group: root,
          kind: 'fut',
        };
      }
    }
    const fut = findNearestFut?.(root);
    if (fut?.s && fut?.e) {
      return {
        tradingsymbol: fut.s,
        exchange: fut.e,
        quoteKey: `${fut.e}:${fut.s}`,
        underlying_group: root,
        kind: 'fut',
      };
    }
    return null;
  }
  return {
    tradingsymbol: n,     // keep original (RELIANCE, NIFTY26JUNFUT, etc.)
    exchange: 'NSE',
    quoteKey: `NSE:${n}`,
    underlying_group: root,
    kind: 'spot',
  };
}

/**
 * Resolve an underlying root to the tradeable tradingsymbol used for its
 * front-month live-quote key.
 *
 * *Amended 2026-12-01 — this is no longer the final word for a HELD
 * underlying.* The prior comment here said "always front-month, uniformly,
 * never the strategy's pricing anchor contract when they differ" — that
 * was an explicit operator decision at the time, superseded by a later
 * operator instruction ("whatever you show in payoff layover for
 * underlying price, show it in position legs of derivatives too and
 * snapshot and other places... consistent across"). Front-month was itself
 * a real but WRONG contract for GOLD/GOLDM/SILVER/SILVERM, whose futures
 * trade on a wider cycle than their options. This function is still used
 * as the FALLBACK for an underlying with no held position (browsing a
 * chain/strategy) — see `resolveDisplayUnderlyingTs`, the new shared
 * resolver that prefers a held row's real `underlying_anchor_contract`
 * over this front-month fallback, and which Snapshot/Legs-anchor/NavStrip/
 * Pulse now all call instead of this function directly.
 *
 * Thin wrapper over resolveUnderlying() that always returns a usable
 * tradingsymbol string — falls back to the bare uppercased root when
 * resolveUnderlying() can't resolve (e.g. cold instruments cache, or a
 * CDS currency with no nearest future yet).
 *
 * @param {string} root
 * @param {((u:string) => any) | null | undefined} findNearestFut
 * @returns {string}
 */
export function resolveUnderlyingTradingsymbol(root, findNearestFut) {
  return resolveUnderlying(root, findNearestFut)?.tradingsymbol ?? String(root || '').toUpperCase();
}

/**
 * Held-instruments-only P.Close basis (2026-09, Commit 8) — operator-
 * confirmed scope during planning. Per CLAUDE.md's "close_price / ltp
 * invariant," a position/holding row's own `prev_close` is ALREADY the
 * backend-corrected `daily_book.ltp` value (the most recent settlement
 * snapshot — see `_override_stale_close_from_snapshot`/
 * `_override_stale_close_for_holdings`, commit 93689676) — the frontend
 * does not need to re-derive settlement data itself. This function only
 * needs to FIND the held row (if any) whose resolved tradingsymbol matches
 * the underlying's OWN front-month resolution, and prefer its already-
 * correct `prev_close` over Kite's `ohlc.close`/`quote.prev_close` (BHAV-
 * copy-sourced, documented stale overnight — see CLAUDE.md's "Kite
 * close_price stale overnight").
 *
 * Scope (operator-confirmed): held-instruments-only. When the underlying
 * itself is NOT held as a position or holding (a pure index, or an unheld
 * front-month future), there is no `daily_book` row for it and this
 * function does NOT attempt to derive one — it falls back to the
 * EXPLICIT, clearly-labeled `kiteClose` argument (whatever the existing
 * Kite-tick/batchQuote/anchor tier chain already resolved), tagging the
 * source so callers/tests can tell which basis was actually used.
 *
 * @param {Array<{symbol?:string, tradingsymbol?:string, prev_close?:number|string|null}>} rows
 *   combined positions + holdings rows (already normalised — e.g.
 *   `buildPositionRowFromBroker`/`buildHoldingRowFromBroker` output, whose
 *   `prev_close` is the backend-corrected value)
 * @param {string} resolvedTs - the underlying's OWN resolved front-month
 *   tradingsymbol (e.g. `resolveUnderlyingTradingsymbol(root, findNearestFut)`)
 * @param {number|null|undefined} kiteClose - the explicit Kite-sourced
 *   fallback (whatever the caller's own live-tick/batchQuote/anchor tier
 *   chain already produced) — used, clearly labeled, only when no held row
 *   matches
 * @returns {{ value: number|null, source: 'held'|'kite'|'none' }}
 */
export function resolveUnderlyingPrevClose(rows, resolvedTs, kiteClose) {
  const ts = String(resolvedTs || '').toUpperCase();
  if (ts) {
    for (const r of rows || []) {
      const sym = String(r?.symbol || r?.tradingsymbol || '').toUpperCase();
      if (sym !== ts) continue;
      const pc = Number(r?.prev_close);
      if (pc > 0) return { value: pc, source: 'held' };
    }
  }
  const kc = Number(kiteClose);
  if (kc > 0) return { value: kc, source: 'kite' };
  return { value: null, source: 'none' };
}

/**
 * Resolve the canonical {ltp, close, pct, resolvedTs} triple for one
 * underlying — the SAME LTP/Chg%/P.Close derivation the derivatives
 * Snapshot grid's `{#each}` already computes inline for every row
 * (`undLive` first, `underlyingQuotes` fallback, then the
 * held-instruments-only P.Close override via `resolveUnderlyingPrevClose`).
 * Extracted as a pure, reusable function (2026-10-18, operator: "legs
 * should be in sync with [positions]... use the same reusable code based
 * for data for both positions and legs") so a second consumer — the
 * Legs grid's underlying-anchor row — can derive an identical spot/close/
 * change% triple for the selected underlying without re-deriving or
 * duplicating the tier logic. Does not mutate or read Svelte reactive
 * state itself; the caller passes already-read plain values.
 *
 * @param {string} underlying
 * @param {{
 *   positions: any[], holdings: any[],
 *   undLive: Record<string, {ltp: number, close: number|null}>,
 *   underlyingQuotes: Record<string, any>,
 *   findNearestFuture: ((u: string) => any) | null,
 *   decomposeSymbol?: ((sym: string) => { root: string|null }) | null,
 * }} opts
 * @returns {{ ltp: number|null, close: number|null, pct: number|null, resolvedTs: string, exchange: string }}
 */
export function resolveUnderlyingSpotTriple(underlying, { positions, holdings, undLive, underlyingQuotes, findNearestFuture, decomposeSymbol }) {
  const _q = underlyingQuotes?.[underlying];
  const _live = undLive?.[underlying];
  const ltp = _live ? _live.ltp : (_q ? Number(_q.ltp) : null);
  const kiteClose = _live ? _live.close : (_q ? Number(_q.prev_close) : null);
  const resolved = resolveUnderlying(underlying, findNearestFuture);
  // 2026-12-01 anchor-consistency fix (operator: "whatever you show in
  // payoff layover for underlying price, show it in position legs of
  // derivatives too and snapshot and other places... consistent
  // across") — when `decomposeSymbol` is injected AND a held position/
  // holding row for this underlying carries the backend's resolved
  // `underlying_anchor_contract` (the REAL settlement-cycle future, e.g.
  // GOLD's Feb future anchoring a Dec option — see
  // resolveDisplayUnderlyingTs's own docstring for why naive front-month/
  // same-month is wrong for GOLD/GOLDM/SILVER/SILVERM), resolve against
  // THAT contract instead of the naive front-month resolution below.
  // `decomposeSymbol` is optional (omitted callers keep the exact prior
  // front-month-only behaviour — see this function's own Vitest suite).
  const resolvedTs = decomposeSymbol
    ? resolveDisplayUnderlyingTs(underlying, [...(positions || []), ...(holdings || [])], decomposeSymbol, findNearestFuture)
    : (resolved?.tradingsymbol ?? resolveUnderlyingTradingsymbol(underlying, findNearestFuture));
  const exchange = resolved?.exchange ?? '';
  const close = resolveUnderlyingPrevClose([...(positions || []), ...(holdings || [])], resolvedTs, kiteClose).value;
  const pct = (ltp != null && close != null && close > 0) ? ((ltp - close) / close) * 100 : null;
  return { ltp, close, pct, resolvedTs, exchange };
}

/**
 * Pick the real anchor contract for a HELD underlying — "first non-null
 * anchor wins" among the underlying's own held position/holding rows.
 *
 * SIMPLIFICATION, flagged explicitly (2026-12-01): the backend's
 * `_strategy_pick_spot_anchor()` (backend/api/routes/options.py) applies a
 * modal-expiry, option-preferred, front-month tie-break when MULTIPLE held
 * rows for the same root carry genuinely different real expiries (rare —
 * e.g. two GOLD option months held simultaneously). This function does NOT
 * re-implement that tie-break; it takes the first row (in iteration order)
 * that carries a non-null `underlying_anchor_contract`. Acceptable because
 * the common case — one real expiry held per root at a time — is exact,
 * and the rare mixed-expiry case degrades to "one of the real anchors",
 * never the WRONG (naive front-month) answer the fix replaces.
 *
 * @param {string} root
 * @param {any[]} rows - combined positions + holdings rows (raw broker
 *   shape or the normalised buildPositionRowFromBroker shape — both carry
 *   `tradingsymbol`/`symbol` and `underlying_anchor_contract`)
 * @param {(sym: string) => { root: string|null }} decomposeSym
 * @returns {string|null} uppercased anchor tradingsymbol, or null when no
 *   held row for this root carries one
 */
export function pickHeldAnchorContract(root, rows, decomposeSym) {
  const r = String(root || '').toUpperCase();
  if (!r || !rows || !decomposeSym) return null;
  for (const row of rows) {
    const sym = String(row?.tradingsymbol || row?.symbol || '').toUpperCase();
    if (!sym) continue;
    const anchor = row?.underlying_anchor_contract;
    if (!anchor) continue;
    const rowRoot = String(decomposeSym(sym)?.root || '').toUpperCase();
    if (rowRoot === r) return String(anchor).toUpperCase();
  }
  return null;
}

/**
 * Resolve the DISPLAY tradingsymbol for an underlying — the real anchor
 * contract when the underlying is held and the backend has resolved one
 * (`pickHeldAnchorContract`), else the existing naive front-month
 * resolution (`resolveUnderlyingTradingsymbol`) for an unheld/browsing-only
 * underlying. Shared by `resolveUnderlyingSpotTriple`, the derivatives
 * page's `_undLive`/`_prevClose`/Snapshot-row/CSV-export sites, and
 * `pulseLoad.js:collectUnderlyings` — one resolver, so every surface that
 * needs "which contract represents this underlying right now" agrees.
 *
 * @param {string} root
 * @param {any[]} rows - combined positions + holdings rows
 * @param {(sym: string) => { root: string|null }} decomposeSym
 * @param {((u:string) => any) | null | undefined} findNearestFut
 * @returns {string}
 */
export function resolveDisplayUnderlyingTs(root, rows, decomposeSym, findNearestFut) {
  const anchor = pickHeldAnchorContract(root, rows, decomposeSym);
  return anchor || resolveUnderlyingTradingsymbol(root, findNearestFut);
}

/**
 * Resolve a live-tick-first spot value for an underlying's pricing ANCHOR
 * contract — the shared Tier-1/Tier-2 core of the Payoff overlay's own
 * `payoffSpot` $derived.by (derivatives/+page.svelte). Extracted (2026-12-01,
 * operator: "whatever you show in payoff layover for underlying price, show
 * it in position legs of derivatives too and snapshot and other places...
 * consistent across") so every surface needing an anchor-priced spot — not
 * only the Payoff chart — resolves it through the IDENTICAL tier chain:
 *   Tier 1: a live SSE tick on the anchor contract itself.
 *   Tier 2: an already-anchor-priced fallback number (e.g. `strategy.spot`,
 *           or a position row's own poll-frozen `underlying_ltp`).
 * Returns null (never 0/NaN) when neither tier has anything — callers fall
 * through to their OWN Tier 3 (front-month) exactly as payoffSpot does.
 *
 * `getLiveLtp` is injected — this file never imports symbolStore.svelte.js
 * directly, matching this module's existing convention of injecting
 * `findNearestFut` (keeps this function pure and plain-Vitest-testable).
 *
 * @param {string|null|undefined} anchorContract - e.g. "GOLD26FEBFUT". When
 *   falsy (no anchor-cycle future — an NSE/index underlying that prices off
 *   its own cash ticker), only Tier 2 is tried.
 * @param {number|null|undefined} fallbackSpot - Tier 2 value.
 * @param {(sym: string) => number|null|undefined} getLiveLtp - e.g.
 *   `(s) => liveSnap(s)?.ltp`
 * @returns {number|null}
 */
export function resolveAnchorContractSpot(anchorContract, fallbackSpot, getLiveLtp) {
  const anchor = String(anchorContract || '').toUpperCase();
  if (anchor) {
    const v = Number(getLiveLtp?.(anchor));
    if (v > 0) return v;
  }
  const s = Number(fallbackSpot);
  if (s > 0) return s;
  return null;
}

/**
 * Pure tier-order spot-picker — the CLAUDE.md-documented SSOT fallback
 * chain for underlying spot resolution (resolved front-month tradingsymbol
 * tick → bare-root tick → batchQuote cache). Extracted (2026-09, Commit 4)
 * from underlyingSpotStore.svelte.js's `getUnderlyingSpot` so it's testable
 * under plain Vitest (that file is a `.svelte.js` runes module and can't be
 * imported directly into the test harness).
 *
 * Callers inject `resolveTs` (usually `resolveUnderlyingTradingsymbol`),
 * `getSnap` (usually `getSnapshot` from symbolStore.svelte.js — a raw,
 * non-reactive Map lookup), and `quotes` (the batchQuote cache map, e.g.
 * underlyingSpotStore's `_quotes` or +page.svelte's `_underlyingQuotes`).
 *
 * @param {string} root - e.g. "CRUDEOIL", "NIFTY", "GOLD"
 * @param {(root: string, findNearestFut?: any) => string} resolveTs
 * @param {(sym: string) => { ltp?: number } | undefined | null} getSnap
 * @param {Record<string, { ltp?: number }>} quotes
 * @param {((u:string) => any) | null | undefined} [findNearestFut]
 * @param {string|null} [anchorTs] - 2026-12-01 anchor-consistency fix: when
 *   the caller has already resolved this root's REAL held anchor contract
 *   (e.g. via `pickHeldAnchorContract`), pass it here to price off THAT
 *   contract's own live tick exclusively — `quotes[root]`/the bare-root
 *   tick are both front-month-cached and must NOT be used as a silent
 *   fallback here (that would reintroduce the exact front-month-vs-anchor
 *   mismatch this param exists to fix). Callers fall back to the held
 *   row's own poll-frozen `underlying_ltp` themselves when this returns 0
 *   (see portfolioStore.svelte.js:computeRootSpotCache).
 * @returns {number}
 */
export function pickUnderlyingSpot(root, resolveTs, getSnap, quotes, findNearestFut, anchorTs) {
  if (anchorTs) {
    return getSnap(anchorTs)?.ltp || 0;
  }
  const ts = resolveTs(root, findNearestFut);
  return getSnap(ts)?.ltp || getSnap(root)?.ltp || quotes?.[root]?.ltp || 0;
}

/**
 * Build a `{ ltp, close }` entry for the derivatives page's `_undLive`
 * cold-start fallback (2026-09 post-ship audit fix, D1) — extracted so the
 * fix is unit-testable (`_undLive` itself is a Svelte `$derived.by` and
 * can't be imported into plain Vitest).
 *
 * Bug this closes: the ORIGINAL cold-start fallback wrote `{ ltp: cachedLtp,
 * close: null }` unconditionally whenever a batchQuote-cached LTP existed
 * but no live tick had arrived yet. Every downstream consumer of `_undLive`
 * (Snapshot P.Close/Chg% row, its CSV export) branches on whether the
 * per-root MAP ENTRY exists at all (`_live ? _live.close : (_q ?
 * _q.prev_close : null)`), not on whether `.close` itself is usable — so a
 * non-null entry with `close: null` permanently blocked those consumers
 * from ever reaching their OWN `_q.prev_close` fallback, showing "—" for
 * P.Close/Chg% on any root with no live tick yet (e.g. an options-only
 * NIFTY/BANKNIFTY root, especially during closed hours) — violating the
 * market-close-snapshot "never blank" rule. Fix: fill `close` from the
 * SAME batchQuote cache the `ltp` came from, right here at the source,
 * instead of leaving every downstream truthy-check to patch around a null
 * it can no longer see past.
 *
 * @param {number} cachedLtp - getUnderlyingSpot()'s resolved value; caller
 *   only invokes this when `cachedLtp > 0`
 * @param {number|string|null|undefined} cachedClose - the SAME root's
 *   batchQuote-cached prev_close (e.g. `_underlyingQuotes[root]?.prev_close`)
 * @returns {{ ltp: number, close: number|null }}
 */
export function buildUndLiveFallbackEntry(cachedLtp, cachedClose) {
  const c = Number(cachedClose);
  return { ltp: cachedLtp, close: (c > 0) ? c : null };
}

// Mirrors the backend `derivatives.underlying_ltp_key` index map.
export const INDEX_LTP_KEY = {
  NIFTY:      { tradingsymbol: 'NIFTY 50',         exchange: 'NSE' },
  BANKNIFTY:  { tradingsymbol: 'NIFTY BANK',       exchange: 'NSE' },
  FINNIFTY:   { tradingsymbol: 'NIFTY FIN SERVICE', exchange: 'NSE' },
  MIDCPNIFTY: { tradingsymbol: 'NIFTY MID SELECT', exchange: 'NSE' },
  SENSEX:     { tradingsymbol: 'SENSEX',           exchange: 'BSE' },
  BANKEX:     { tradingsymbol: 'BANKEX',           exchange: 'BSE' },
};

export const MCX_COMMODITIES = new Set([
  'CRUDEOIL', 'CRUDEOILM', 'NATURALGAS', 'NATGASMINI',
  'GOLD', 'GOLDM', 'GOLDPETAL', 'GOLDGUINEA',
  'SILVER', 'SILVERM', 'SILVERMIC',
  'COPPER', 'ZINC', 'LEAD', 'ALUMINIUM', 'NICKEL',
  'MENTHAOIL', 'COTTON', 'CPO',
]);

// AGRI subset of MCX_COMMODITIES — trades a single 09:00-17:00 IST
// session with no evening extension (see mcxCloseTime.js's
// MCX_AGRI_CLOSE_TIME). Unlike the bullion/energy/base-metal roots in
// the same MCX_COMMODITIES set, these don't track a global dollar-
// denominated market, so MCX never extends their session into the
// evening the way it does for CRUDEOIL/GOLD/SILVER/etc. — and their
// close time therefore has no US-DST dependency either.
export const MCX_AGRI_COMMODITIES = new Set(['MENTHAOIL', 'COTTON', 'CPO']);

export const CDS_CURRENCIES = new Set(['USDINR', 'EURINR', 'GBPINR', 'JPYINR']);

// Kite spot-index quote-keys → tradeable F&O underlying root. The chart
// + order modals use the same translation so e.g. "NIFTY 50" → "NIFTY"
// → NIFTY*FUT instead of trying to place an index spot order / fetch a
// chart by the non-tradeable spot key.
export const KITE_INDEX_QUOTE_KEY_TO_ROOT = {
  'NIFTY 50':           'NIFTY',
  'NIFTY BANK':         'BANKNIFTY',
  'NIFTY FIN SERVICE':  'FINNIFTY',
  'NIFTY MID SELECT':   'MIDCPNIFTY',
  'NIFTY NEXT 50':      'NIFTYNXT50',
  'SENSEX':             'SENSEX',
  'BANKEX':             'BANKEX',
};

/**
 * Translate any anchor (Kite spot-index quote-key, MCX commodity root,
 * CDS currency root, or already-tradeable tradingsymbol) into the
 * nearest-month tradeable contract. Returns the original string when
 * the anchor doesn't need translation (e.g. RELIANCE, NIFTY26JUNFUT).
 *
 *   "NIFTY 50"      → "NIFTY26JUNFUT"
 *   "CRUDEOIL"      → "CRUDEOILM26JUNFUT"
 *   "GOLD"          → "GOLD26JUNFUT"
 *   "USDINR"        → "USDINR26JUNFUT"
 *   "RELIANCE"      → "RELIANCE"
 *   "NIFTY26JUNFUT" → "NIFTY26JUNFUT"
 *
 * Returns null when the instruments cache is cold AND the anchor needs
 * translation — caller falls back to the anchor itself.
 *
 * @param {string} anchor
 * @param {((root:string) => any) | null | undefined} findNearestFut
 * @returns {string | null}
 */
export function resolveAnchorToTradeable(anchor, findNearestFut) {
  const upper = String(anchor || '').toUpperCase();
  if (!upper) return null;
  // _NEXT virtual roots (e.g. CRUDEOIL_NEXT, USDINR_NEXT) need the bare
  // root for set lookups. Strip the suffix before checking MCX/CDS sets.
  const isNext   = upper.endsWith('_NEXT');
  const stripped = isNext ? upper.slice(0, -5) : upper;
  // Quote-key path (e.g. "NIFTY 50" → root "NIFTY"). Index quote-keys
  // never carry _NEXT, so use `upper` directly here.
  const indexRoot   = KITE_INDEX_QUOTE_KEY_TO_ROOT[upper];
  // Already-a-root path (e.g. "NIFTY", "BANKNIFTY") — when the
  // operator's setting carries the bare root the dict lookup misses,
  // so we ALSO match against INDEX_LTP_KEY whose keys ARE the roots.
  // Without this, default_symbol="NIFTY" returned "NIFTY" unchanged
  // and the modal opened on a non-tradeable underlying name.
  const isIndexRoot = !!INDEX_LTP_KEY[stripped];
  const isMcx       = MCX_COMMODITIES.has(stripped);
  const isCds       = CDS_CURRENCIES.has(stripped);
  const root        = indexRoot
                   || (isIndexRoot ? stripped : null)
                   || (isMcx || isCds ? stripped : null);
  if (!root) return upper;  // already tradeable (equity or specific contract)
  const fut = findNearestFut?.(root);
  return fut?.s ? String(fut.s) : null;
}
