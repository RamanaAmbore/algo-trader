<script>
  // Options Analytics dashboard (/admin/options).
  //
  // Multi-leg options analytics workspace; auto-detects live vs sim from
  // `/api/simulator/status`. Payoff diagram, Greeks, risk metrics, POP,
  // EV. Strategy analytics auto-refreshes whenever the leg set changes.

  import { onMount, onDestroy, untrack } from 'svelte';
  import { SvelteMap } from 'svelte/reactivity';
  import { goto } from '$app/navigation';
  import { page } from '$app/state';
  import { authStore, marketAwareInterval, visibleInterval, selectedStrategyId, strategyOpenSymbols, includeHoldings, brokerHealthStore, lastRefreshAt, executionMode } from '$lib/stores';
  import AlgoTimestamp from '$lib/AlgoTimestamp.svelte';
  import StrategyPicker from '$lib/StrategyPicker.svelte';
  import PageHeaderActions from '$lib/PageHeaderActions.svelte';
  import { isNseOpen, isMcxOpen } from '$lib/marketHours';
  import { createPerformanceSocket } from '$lib/ws';
  import { bookChanged } from '$lib/data/bookChanged';
  import {
    fetchSimStatus, fetchStrategyAnalytics,
    fetchAccounts,
    fetchWatchlists, fetchWatchlist, addWatchlistItem,
    fetchPayoffClip,
  } from '$lib/api';
  import { has } from '$lib/rbac';
  import { positionsStore, pulsePositionsStore, pulseHoldingsStore } from '$lib/data/marketDataStores.svelte.js';
  import { cachedRead, cachedWrite, cachedDelete, classifyCacheEntry } from '$lib/data/persistentCache.js';
  import { holdingsDayPnlStore } from '$lib/data/holdingsDayPnlStore.svelte.js';
  import { positionsDerivedStore } from '$lib/data/positionsDerivedStore.svelte.js';
  import { loadWatchlistSymbols } from '$lib/data/watchlistSymbols.js';
  import { getProvisionalPositions, applyFill, clearFill, clearAll as clearAllProvisional } from '$lib/data/provisionalPositions.svelte.js';
  import { getDraftPositions } from '$lib/data/draftPositions.svelte.js';
  import { getSnapshot, liveSnap, symbolTickCount, tickBus } from '$lib/data/symbolStore.svelte.js';
  import OptionsPayoff from '$lib/OptionsPayoff.svelte';
  import SymbolPanel from '$lib/SymbolPanel.svelte';
  import Select        from '$lib/Select.svelte';
  import MultiSelect   from '$lib/MultiSelect.svelte';
  import InfoHint      from '$lib/InfoHint.svelte';
  import CardControls from '$lib/CardControls.svelte';
  import CardHeader from '$lib/CardHeader.svelte';
  import RefreshButton from '$lib/RefreshButton.svelte';
  import {
    loadInstruments, suggestUnderlyings,
    getInstrument, getOptionUnderlyingLot,
    findNearestFuture, hasFNO,
    instrumentsCacheVersion,
  } from '$lib/data/instruments';
  import { resolveUnderlying, resolveUnderlyingTradingsymbol, resolveUnderlyingPrevClose, resolveUnderlyingSpotTriple, buildUndLiveFallbackEntry, resolveDisplayUnderlyingTs, resolveAnchorContractSpot, pickHeldAnchorContract } from '$lib/data/resolveUnderlying';
  import { expiryPnl, expiryPnlWithRealised, resolveExpiryAnchor, legExtrinsicDisplay, expiredLegFrozenPnl } from '$lib/data/expiryPnl';
  import { createTickFlash } from '$lib/data/tickFlash.svelte.js';
  import { decomposeSymbol, formatSymbol } from '$lib/data/decomposeSymbol';
  import { rootOfLabel, formatPositionSymbol, isVirtualRootShape } from '$lib/data/rootOf.js';
  import { positionStateBadge } from '$lib/data/positionStateBadge.js';
  import { POPULAR_UNDERLYINGS } from '$lib/data/popularUnderlyings';
  import { priceFmt, pctFmt, aggCompact, fmtPctFraction, ltpDayClass } from '$lib/format';
  import { todayIST, isCurrentTradingSession } from '$lib/dateFormat.js';
  import { lotsForRow, fmtLots, legLotsValue } from '$lib/data/lotsForRow';
  import { legIsClosed, legLiveLtp, legChgPct, legDisplayQty, legCost, legPnlDisplay, legPnlPct, legCaptPct } from '$lib/data/derivativesMath.js';
  import { createColumnSort } from '$lib/data/columnSort.svelte.js';
  import { composeDisplayedCandidates } from '$lib/data/candidateRowComposition.js';
  import { mergedLegPieces } from '$lib/data/lotPairSplit.js';
  import {
    loadHedgeProxies, proxiesForTarget, targetsForProxy, getProxyRow,
  } from '$lib/data/hedgeProxies';
  import { baseDayPnlForPosition, dayChangePct } from '$lib/data/nav';
  import { portfolioStore } from '$lib/data/portfolioStore.svelte.js';
  import { exportRowsToCsv } from '$lib/utils/csvExport.js';
  import { RISK_FREE_R as _RISK_FREE_R, normCdf as _normCdf, probAbove as _probAbove, expectedValueOnCurve as _expectedValueOnCurve, multilegPopOnCurve as _multilegPopOnCurve } from '$lib/data/riskMath.js';
  import ChartModal from '$lib/ChartModal.svelte';
  import { toast } from '$lib/data/toastStore.svelte.js';
  import ConfirmModal from '$lib/ConfirmModal.svelte';
  import SymbolContextMenu from '$lib/SymbolContextMenu.svelte';
  import ActivityLogModal from '$lib/ActivityLogModal.svelte';
  import LegLabel from '$lib/LegLabel.svelte';
  import EmptyState from '$lib/EmptyState.svelte';
  import { longPress } from '$lib/actions/longPress.js';
  import { accountDisplayOrder, sortAccountsBy, getAccountOrderMap } from '$lib/data/accountSort.js';
  import {
    buildAcctMatcher, buildStrategyMatcher,
    annotateOptionCandidates, computeExpiryBands,
    rollupByUnderlying, perRootReduce, interpAt, legPnlTotal,
    equityLinearLeg, isDraftLegIncluded,
  } from '$lib/data/derivativesMath.js';
  import {
    isFOSymbol, buildExpiryMatcher, buildCandidatePositions,
    buildPositionRowFromBroker,
    splitClosedReopened, buildPagePositionRows, buildSimPositionRows,
    buildPageHoldingRows, storeRowKey, liveStoreExpPnl,
    buildCleanLegs, computeLegsKey, didUnderlyingChange, hasEnabledFOLegs,
    synthCacheKey, synthEquityOnlyStrategy, isRootPositionsTrusted,
    buildPageLegs, sumExpiredFrozenLegsPnl, resolveAnchorPollSpot,
  } from '$lib/derivatives/pageLoad.js';
  import CandidateLegRow from './CandidateLegRow.svelte';
  import { openOrderQtyBySymbol } from '$lib/data/openOrdersStore.svelte.js';
  import { payoffDrafts } from '$lib/data/payoffDrafts.svelte.js';
  import { debugLog } from '$lib/debug/debugLog.js';
  import { underlyingSpotStore, loadUnderlyingSpots as _loadUnderlyingSpotsFn, patchUnderlyingSpot, pruneUnderlyingSpotRoots, getUnderlyingSpot } from '$lib/data/underlyingSpotStore.svelte.js';
  import { rootForOptionsLink } from '$lib/data/symbolContextHelpers.js';
  import { groupPropFor } from '$lib/data/pulseDetached.svelte.js';
  import { isSymbolInWatchlist } from '$lib/data/watchlistContextActions.js';
  import { isSharedContextAction, dispatchSharedContextAction } from '$lib/data/symbolContextDispatch.js';

  // Row-level chart modal for Candidates panel rows.
  let _chartModalSym  = $state('');
  let _chartModalExch = $state('');
  function _openChart(/** @type {string} */ symbol, /** @type {string} */ exchange = '') {
    _chartModalSym  = String(symbol  || '').toUpperCase();
    _chartModalExch = String(exchange || '');
  }

  // Context menu state — right-click / long-press on any candidate symbol.
  // `candidate` (2026-10-22 unification) carries the full row so the menu's
  // draft-only actions (select-draft/promote) and currentQty/isDraft props
  // can resolve without a second lookup.
  /** @type {{ symbol: string, exchange: string, x: number, y: number, candidate?: any, watchlistInfo?: { inWatchlist: boolean } | null } | null} */
  let _ctxMenu = $state(null);
  /** @type {'place-order' | 'chart' | 'log' | null} */ let _ctxAction = $state(null);
  /** @type {string} */ let _ctxSym  = $state('');
  /** @type {string} */ let _ctxExch = $state('');

  /** Resolve watchlist membership async for the open context menu —
   *  this page has no watchlist state of its own (2026-10-22 parity). */
  function _resolveDerivCtxWatchlist(symbol) {
    isSymbolInWatchlist(symbol).then((inWatchlist) => {
      if (_ctxMenu && _ctxMenu.symbol === symbol) {
        _ctxMenu = { ..._ctxMenu, watchlistInfo: { inWatchlist } };
      }
    });
  }

  // Source card semantics (v4): no more single-vs-multi distinction.
  // Everything is multi-leg. One leg analyses fine through the strategy
  // endpoint; the operator just sees the same payoff + Greeks + risk
  // panel regardless of how many legs are checked.
  //
  // Data source is auto-detected: when a sim is running, the page works
  // off sim positions; otherwise it works off live broker positions.
  // Drafts (operator-typed hypothetical positions) layer on top in
  // either case.
  /** @type {any} */ let strategy   = $state(null);
  let strategyErr   = $state('');
  // True while `strategy` is the snapshot `_loadCache()` restored from an
  // EXPIRED cache entry (past `_CACHE_MAX_AGE_MS`, within the shared
  // persistentCache stale ceiling) and no live `loadStrategy()` response
  // has replaced it yet. Drives the `CACHED` reason on the existing
  // `.payoff-stale-badge` — see `_payoffStaleReason`. Same shared
  // stale-while-revalidate rule createDataStore's `meta.hydratedStale`
  // follows (2026-12 "UI goes blank on tab return" fix).
  let _strategyHydratedStale = $state(false);
  // Canonical account display order map — subscribed so `accountChoices`
  // re-derives whenever fetchBrokerOrder() resolves after cold load.
  let _derivOrderMap = $state(/** @type {Record<string,number>} */ ({}));
  const _unsubDerivsOrder = accountDisplayOrder.subscribe(m => { _derivOrderMap = m; });
  let _brokerWorstState = $state(/** @type {'green'|'amber'|'red'} */ ('amber'));
  const _unsubBrokerHealth = brokerHealthStore.subscribe(v => { _brokerWorstState = v?.worstState || 'amber'; });
  let loading       = $state(false);
  // Count of strategy refetches in flight (the ~5s poll included). The
  // Payoff header spinner keys off this, so it spins on every refresh
  // cycle, not only on the first load that sets `loading`. A counter, not
  // a flag: a superseded fetch's finally must not clear a newer one's state.
  let _strategyInFlight = $state(0);
  // `loading` is toggled by loadStrategy() and short-circuits on
  // its leg-cache shortcut, so RefreshButton wired to `loading`
  // never animates when the operator clicks Refresh on an unchanged
  // basket. `_refreshing` is the canonical "any of the three loads
  // is in flight" state — the three RefreshButton instances on this
  // page bind to this instead.
  let _refreshing   = $state(false);
  async function _refreshAll() {
    if (_refreshing) return;
    _refreshing = true;
    try {
      await Promise.allSettled([
        loadPositions({ fresh: true }),
        loadSimStatus(),
        loadStrategy({ force: true }),
      ]);
    } finally {
      _refreshing = false;
    }
  }
  let teardown;
  let wsTeardown;
  let quotesTeardown;
  let simTeardown;
  // Fix 1 — safety-timeout handles for the optimistic position_filled
  // apply (mirrors MarketPulse's own 60s `clearFill` fallback). Tracked
  // so onDestroy can cancel any still-pending timers instead of letting
  // a stale timer fire loadPositions()/clearFill() after the page has
  // navigated away.
  /** @type {Set<ReturnType<typeof setTimeout>>} */
  const _fillSafetyTimers = new Set();

  // Sim status — when true, the candidates panel shows sim positions
  // instead of live. Polled every few seconds.
  let simActive = $state(false);

  // Drafts — hypothetical positions the operator types in. They sit
  // beside live + sim positions in the Candidates panel and feed into
  // either single-leg or strategy analytics. `id` is a stable client-
  // side key so the panel rows don't lose their state when one is
  // removed mid-edit.
  let _draftSeq = 0;
  /** @type {Array<{id:number, symbol:string, qty:number|'', avg_cost:number|'', ltp:number|''}>} */
  let drafts = $state([]);

  // Merged draft list: local text-input drafts + OrderTicket "Add to Payoff" entries.
  // buildCandidatePositions accepts the same shape for both sources.
  // payoffDrafts entries now carry the REAL backend AlgoOrder id (a plain
  // number, 2026-10) — prefixed with 'pd_' here so it can never collide
  // with the local `drafts[]` array's own numeric `_draftSeq` ids inside
  // the single merged list the {#each} keyed block below iterates (a
  // collision would throw Svelte's each_key_duplicate). removeDraft()
  // strips the prefix before calling payoffDrafts.remove().
  const _allDrafts = $derived.by(() => {
    const pd = [...payoffDrafts.value.values()];
    return [
      ...drafts,
      ...pd.map(e => ({
        id:       `pd_${e.id}`,
        symbol:   e.symbol,
        qty:      e.qty,
        avg_cost: e.avg_cost ?? '',
        ltp:      '',
        // 2026-11-04 fix (operator: "draft position details to be used
        // to place the order") — this mapping used to drop the draft's
        // own account entirely, so `pageLoad.js`'s `buildCandidatePositions`
        // could never see it, and `executeDraft()`'s Promote-to-real flow
        // always fell back to the page's default account instead of the
        // draft's real one.
        account:  e.account ?? '',
        // Already returned by the backend's AlgoOrderInfo schema (GET/
        // POST/PATCH /drafts) — threaded through here for forward use by
        // any future draft-dating logic. Not currently read by any
        // consumer in this file.
        created_at: e.created_at ?? null,
      })),
    ];
  });

  // Non-blocking completion toast stack. Pushed by onTicketSubmit when
  // a paper/live order lands; rendered as fixed-position cards at the
  // top-right corner so the chain + drafts table behind them stay
  // fully interactive (operator can place the next order without
  // dismissing). Auto-dismiss after 5 s; click × to clear early.
  /** @type {Array<{id:number, mode:string, side:string, qty:number, symbol:string, price:string, orderId:string, status:string, ts:number}>} */
  let _orderToasts = $state([]);
  let _orderToastSeq = 0;
  /** Tracks all live auto-dismiss timer handles so onDestroy can clear them. */
  const _orderToastTimers = new Set(/** @type {ReturnType<typeof setTimeout>[]} */ ([]));
  onDestroy(() => {
    for (const t of _orderToastTimers) clearTimeout(t);
    _orderToastTimers.clear();
  });
  function _pushOrderToast(/** @type {any} */ payload) {
    const resp  = payload?.broker_response || {};
    const px    = payload.price != null
      ? `@₹${Number(payload.price).toFixed(2)}`
      : '@MKT';
    const toast = {
      id:      ++_orderToastSeq,
      mode:    String(payload.mode || '').toUpperCase(),
      side:    String(payload.side || ''),
      qty:     Number(payload.quantity || 0),
      symbol:  String(payload.symbol || ''),
      price:   px,
      orderId: String(resp.order_id || '?'),
      status:  String(resp.status || 'PLACED').toUpperCase(),
      ts:      Date.now(),
    };
    _orderToasts = [..._orderToasts, toast];
    // Auto-dismiss after 5 s. Identified by toast id rather than
    // index so concurrent dismissals don't fight each other.
    const tid = setTimeout(() => {
      _orderToastTimers.delete(tid);
      _orderToasts = _orderToasts.filter(t => t.id !== toast.id);
    }, 5000);
    _orderToastTimers.add(tid);
  }
  function _dismissOrderToast(/** @type {number} */ id) {
    _orderToasts = _orderToasts.filter(t => t.id !== id);
  }
  /** Mark a toast as FILLED in-place when the WS broadcasts a fill
   *  for an order_id we previously placed. Refreshes the auto-
   *  dismiss timer so the operator sees the FILLED status for 5 s
   *  starting NOW (not stale from the original placement). */
  function _markToastFilled(/** @type {string} */ orderId, /** @type {number} */ fillPrice) {
    const idx = _orderToasts.findIndex(t => String(t.orderId) === String(orderId));
    if (idx < 0) return false;
    const next = [..._orderToasts];
    next[idx] = {
      ...next[idx],
      status: 'FILLED',
      price: fillPrice ? `@₹${Number(fillPrice).toFixed(2)}` : next[idx].price,
      ts: Date.now(),
    };
    _orderToasts = next;
    const toastId = next[idx].id;
    const tid = setTimeout(() => {
      _orderToastTimers.delete(tid);
      _orderToasts = _orderToasts.filter(t => t.id !== toastId);
    }, 5000);
    _orderToastTimers.add(tid);
    return true;
  }
  /** Push a fresh FILLED toast when the WS reports a fill we don't
   *  have a prior placement toast for (e.g. an algo-engine fill the
   *  operator didn't manually place via the OrderTicket modal). */
  function _pushFillToast(/** @type {any} */ msg) {
    const toast = {
      id:      ++_orderToastSeq,
      mode:    'FILL',
      side:    msg.qty > 0 ? 'BUY' : msg.qty < 0 ? 'SELL' : '',
      qty:     Math.abs(Number(msg.qty || 0)),
      symbol:  String(msg.tradingsymbol || ''),
      price:   msg.fill_price ? `@₹${Number(msg.fill_price).toFixed(2)}` : '',
      orderId: String(msg.order_id || ''),
      status:  'FILLED',
      ts:      Date.now(),
    };
    _orderToasts = [..._orderToasts, toast];
    const tid = setTimeout(() => {
      _orderToastTimers.delete(tid);
      _orderToasts = _orderToasts.filter(t => t.id !== toast.id);
    }, 5000);
    _orderToastTimers.add(tid);
  }
  function addDraft() {
    drafts = [...drafts, { id: ++_draftSeq, symbol: '', qty: '', avg_cost: '', ltp: '' }];
  }
  function removeDraft(/** @type {number|string} */ id) {
    // Local text-input drafts use numeric ids.
    drafts = drafts.filter(d => d.id !== id);
    // payoffDrafts entries are prefixed 'pd_<real backend id>' in
    // _allDrafts above — strip the prefix and remove by the real
    // (numeric) backend id.
    if (typeof id === 'string' && id.startsWith('pd_')) {
      payoffDrafts.remove(Number(id.slice(3)));
    }
  }

  // ── Legs grid draft bulk-select (2026-10 round 2; gesture reversed
  // 2026-10-22 context-menu unification) ──────────────────────────────
  // Operator selects SPECIFIC draft rows via the unified context menu's
  // "Select for clear" item (long-press / right-click via
  // CandidateLegRow's existing `use:longPress` binding now OPENS THAT
  // MENU, routed through onContextMenu below, instead of toggling
  // selection directly) — and clears only those — the header button is
  // "Clear Selected Drafts (N)", never an unconditional clear-everything.
  // Ids are the same `c.draftId` value removeDraft() already accepts
  // (bare local id, or 'pd_<backend id>' for payoffDrafts entries), so
  // clearing just calls removeDraft() per selected id — reuses the exact
  // same per-item removal logic the × button uses.
  let _selectedDraftIds = $state(/** @type {Set<number|string>} */ (new Set()));
  function _toggleDraftSelected(/** @type {number|string} */ id) {
    const next = new Set(_selectedDraftIds);
    if (next.has(id)) next.delete(id); else next.add(id);
    _selectedDraftIds = next;
  }
  // De-dupe window — now vestigial but harmless. Originally guarded the
  // long-press/right-click GESTURE itself (a mobile browser could fire a
  // native `contextmenu` event AND longPress.js's own touch timer for
  // the SAME physical press, which used to toggle a draft row on then
  // immediately back off). Since 2026-10-22 the gesture only ever OPENS
  // the menu (idempotent even if fired twice); this function is reached
  // solely from the menu's "Select for clear" item — a single deliberate
  // click — so a double-fire within 800ms is no longer a realistic
  // concern. Left in place rather than stripped, since it costs nothing
  // on a single click and keeps this function's signature unchanged for
  // its one remaining caller.
  /** @type {Map<number|string, number>} */
  const _draftToggleLastAt = new Map();
  function _startDraftSelection(/** @type {number|string} */ id) {
    if (id == null) return;
    const now = Date.now();
    const prev = _draftToggleLastAt.get(id);
    if (prev != null && now - prev < 800) return;
    _draftToggleLastAt.set(id, now);
    _toggleDraftSelected(id);
  }
  function _clearSelectedDrafts() {
    const ids = [..._selectedDraftIds];
    if (!ids.length) return;
    _selectedDraftIds = new Set();
    for (const id of ids) removeDraft(id);
  }
  function _cancelDraftSelection() { _selectedDraftIds = new Set(); }
  // Prune selections that no longer correspond to a live draft (removed
  // via the per-row × button, executed as a real order, etc.) so the
  // header count never shows a stale, un-removable id.
  $effect(() => {
    const liveIds = new Set(_allDrafts.map(d => d.id));
    if (_selectedDraftIds.size === 0) return;
    let changed = false;
    const next = new Set();
    for (const id of _selectedDraftIds) {
      if (liveIds.has(id)) next.add(id);
      else changed = true;
    }
    if (changed) _selectedDraftIds = next;
  });

  // Strategy mode v2 — pick (Account, Underlying) and the matching
  // open positions appear as toggleable candidates below the chart.
  // Each candidate is an option or future on the chosen underlying
  // that exists in one of the selected accounts. Operator checks the
  // ones to include; legs[] is derived from enabled candidates plus
  // any manually-added or chain-picked rows.

  /** @type {string[]} Selected account codes; empty = all accounts */
  let selectedAccounts = $state([]);
  /** @type {Set<string>} Per-session ledger of every account we've ever
   * observed in `accountChoices`. Persisted to sessionStorage so the
   * "is this account new?" check survives tab refresh. Used by the
   * auto-union effect below to fold late-arriving broker accounts (Dhan
   * loaded via /admin/brokers AFTER the operator's selectedAccounts
   * was already restored from cache) into the active selection. Without
   * this, Dhan rows stay filtered out of the Candidates panel until
   * the operator manually opens the picker and toggles them on. */
  let _seenAccts = new Set();
  /** @type {string} Underlying name (e.g. NIFTY); '' = pick required */
  let selectedUnderlying = $state('');
  /** @type {string[]} Expiry filter (YYYY-MM-DD[]); empty = all expiries.
   *  Multi-select — operator can view candidates from multiple expiries
   *  simultaneously. The strategy endpoint now accepts cross-expiry baskets. */
  let selectedExpiries = $state([]);

  // ── URL state sync (slice AV) ─────────────────────────────────────
  // Persist (underlying, expiry) to ?u=...&e=YYYY-MM-DD,YYYY-MM-DD so the
  // operator can bookmark or share a scoped view, and jumping away then
  // back via the browser's Back button restores the same scope. Mirrors
  // the pattern in /charts (commit eaa9a91d) and addresses UX audit
  // item #7. sessionStorage is kept for the rich snapshot (the URL only
  // carries the two filter axes, not the heavy data cache).
  //
  // One-shot read on mount: seed from URL params if present. Any subsequent
  // operator change to selectedUnderlying / selectedExpiries fires the
  // sync $effect below which goto({replaceState: true}) the new URL —
  // doesn't push a history entry on every picker click.
  onMount(() => {
    // Hydrate OrderTicket-originated payoff drafts from the backend
    // (2026-10) so they survive a page refresh — see payoffDrafts.svelte.js.
    payoffDrafts.load();
    try {
      const sp = new URLSearchParams(window.location.search);
      const u = (sp.get('u') || '').toUpperCase().trim();
      if (u) {
        selectedUnderlying = u;
        // Same reasoning as the cache-restore branch below: a `?u=` seed
        // (bookmark, shared link, browser Back to a URL that still has the
        // query) is just as much an explicit pick as a dropdown click —
        // without this, the auto-select effect's one-time promote (fires
        // once positions load, if this root's qtySum is 0) would silently
        // bounce it to the largest-position underlying the moment positions
        // resolve, the same silent-discard symptom this whole fix targets.
        _autoSelectDone = true;
      } else {
        // Race fix (2026-10): peek the sessionStorage-cached pick HERE, in
        // this onMount (the first effect/onMount this component creates),
        // so `selectedUnderlying` is already set before the auto-select
        // $effect's first flush. See `_readCachedUnderlying()`'s own
        // comment (near `_loadCache`) for the full root-cause writeup.
        const cached = _readCachedUnderlying();
        if (cached) {
          selectedUnderlying = cached;
          // Treat a restored pick the same as an explicit operator pick —
          // otherwise the auto-select effect's one-time promote (fires once
          // positions load, if this pick's qtySum is 0) could still bounce
          // it to the largest-position underlying once positions resolve.
          _autoSelectDone = true;
        }
      }
      const e = (sp.get('e') || '').trim();
      if (e) selectedExpiries = e.split(',').map(x => x.trim()).filter(Boolean);
    } catch {}
  });

  // URL sync — debounced 150 ms so a flurry of picks doesn't queue N
  // goto() invocations. goto() with replaceState is still measurably
  // expensive (SvelteKit walks the route tree, fires nav lifecycle hooks
  // even when the route is unchanged). Operator: "takes much time to
  // update symbol in dropdown" — the synchronous goto() inside the pick
  // path was a multi-frame hit. Deferring releases the click-to-paint
  // budget so the dropdown closes and downstream candidatePositions /
  // loadStrategy work scheduled by the same pick proceeds without
  // racing the navigation.
  /** @type {ReturnType<typeof setTimeout> | null} */
  let _urlSyncTimer = null;
  /** @type {ReturnType<typeof setTimeout> | null} */
  let _orderUpdateTimer = null;
  $effect(() => {
    // Track both pieces of state.
    const u = selectedUnderlying;
    const es = selectedExpiries.slice();
    untrack(() => {
      if (_urlSyncTimer) clearTimeout(_urlSyncTimer);
      _urlSyncTimer = setTimeout(() => {
        _urlSyncTimer = null;
        try {
          const url = new URL(window.location.href);
          if (u) url.searchParams.set('u', u);
          else   url.searchParams.delete('u');
          if (es.length) url.searchParams.set('e', es.join(','));
          else           url.searchParams.delete('e');
          const next = url.pathname + (url.search ? url.search : '');
          if (next !== page.url.pathname + page.url.search) {
            goto(next, { replaceState: true, noScroll: true, keepFocus: true });
          }
        } catch {}
      }, 150);
    });
  });
  /** @type {Record<string, boolean>} `${account}|${symbol}` → enabled flag.
   * Composite key so the same option symbol in two broker accounts gets
   * an independent checkbox + isn't double-counted in P&L. */
  let enabledSymbols = $state({});
  /** Master toggle — when ON, enabled equity-holding legs contribute to
   *  the payoff curve + Greeks + risk metrics. When OFF, eq legs are
   *  excluded even if their row checkbox is ticked. Default OFF so the
   *  page lands on the pure-derivative payoff; operator opts in when
   *  they want the covered-call / collar / hedged-stock view layered
   *  on. Persisted to localStorage so subsequent visits remember the
   *  operator's last choice — the OFF default applies only on the
   *  very first visit. */
  // Sync to shared `includeHoldings` store so NavStrip's P slots 1 + 2
  // reflect the same toggle. Store persists to localStorage
  // (opt.includeHoldings key) + fires storage events for cross-tab sync.
  // Operator 2026-07-01: "p & l should include underlying position if
  // hold button is on... it is similar to exp p & L."
  let _includeHoldings = $state($includeHoldings);
  $effect(() => { _includeHoldings = $includeHoldings; });

  // Stable callback reference for OptionsPayoff.onToggleHoldings.
  // Hoisting it out of the JSX prevents the fresh-closure problem —
  // every parent re-render would otherwise pass a new function ref,
  // triggering OptionsPayoff to invalidate downstream $derived caches
  // even when nothing about the chart actually changed.
  function _flipHoldings() {
    // `.update()` (not `.set(!_includeHoldings)`) — computing the next
    // value off the store's OWN current value, not the local `_includeHoldings`
    // mirror, so the toggle can never get stuck: `writable.set()` no-ops
    // when the computed value already equals the store's current value,
    // which happens whenever the mirror has diverged from the store (see
    // the sessionStorage-cache fix in _saveCache/_loadCache above).
    includeHoldings.update(v => !v);
  }
  // Former showDraftInPayoff toggle (provisional (~)/draft-store (D)/
  // payoff-draft inclusion gate) REMOVED (2026-10 draft-simplification,
  // .claude/PLAN.md "Simplify draft positions to 'a real position, with
  // 3 exceptions'") — those legs counted toward the payoff curve/
  // analytics, same as any real leg, for a while.
  //
  // REINSTATED (2026-10 round 2) — scoped per-underlying this time (a
  // `SvelteMap`, not the deleted global boolean, which needed too much
  // special-casing). Keyed by the SAME canonical underlying-key form
  // `selectedUnderlying` comparisons already use elsewhere on this page
  // (`.toUpperCase()` — see `_strategyStale`'s own comparison), not a
  // fresh root-resolution helper, so button visibility and gate
  // application can never drift apart on an MCX virtual-root alias.
  // Missing key = include (default ON per operator confirmation) —
  // toggling back ON deletes the key rather than writing `true`, so the
  // map only grows with real explicit-OFF choices. Session-only: no
  // localStorage persistence, resets to ON on reload.
  /** @type {SvelteMap<string, boolean>} */
  const _draftIncludeByUnderlying = new SvelteMap();
  function _toggleDraftInclude(/** @type {string} */ key) {
    if (_draftIncludeByUnderlying.get(key) === false) {
      _draftIncludeByUnderlying.delete(key);
    } else {
      _draftIncludeByUnderlying.set(key, false);
    }
  }
  // Composite key for the enabledSymbols map. Plain symbol collided
  // across accounts: a NIFTY24DEC25000PE held in both ZG#### and
  // ZJ#### would share one checkbox, and the candidatesActualPnl
  // counter summed both rows even though only one was "checked".
  //
  // Split-piece discriminators are appended ONLY when present, never as
  // an always-there trailing `|` (2026-10-17 fix — the original
  // `${account}|${symbol}|${lot_piece_label || ''}` form always emitted
  // a trailing empty segment for every UNSPLIT row, e.g. "ZG1234|NIFTY...|",
  // silently changing every existing key's shape from the pre-fix
  // "ZG1234|NIFTY..." — `_eqMemory`'s localStorage entries were persisted
  // under the OLD shape, so every previously-checked eq leg looked up a
  // key that no longer existed and silently defaulted back to unchecked).
  // `_splitTag` ('closed'/'open' from splitClosedReopened, see
  // expiryPnl.js) disambiguates a DIFFERENT split mechanism than
  // lot_piece_label (lotPairSplit.js) — both can be set on the same piece
  // (lot-pairing runs AFTER close/reopen splitting in pageLoad.js) and
  // either alone was enough to collide two display rows onto one checkbox
  // (reported as "selecting one row selects multiple split rows").
  function enKey(c) {
    const base = `${c.account || ''}|${c.symbol || ''}`;
    const sfx = [c._splitTag, c.lot_piece_label].filter(Boolean).join('|');
    return sfx ? `${base}|${sfx}` : base;
  }

  /** Long-term memory of eq-leg checkbox choices, keyed by enKey(c).
   *  Survives across page reloads (localStorage, no TTL), so an
   *  operator who's once explicitly checked BHEL eq doesn't have to
   *  re-check it on every future visit. Only eq rows write here —
   *  derivative legs follow the default-ON rule and don't need memory.
   *  Toggling OFF removes the key entirely (no "remember off" — the
   *  default IS off, so explicit off behaves like "forget"). */
  const _EQ_MEMORY_KEY = 'ramboq:options-eq-checked';
  /** @type {Record<string, boolean>} */
  let _eqMemory = $state(_loadEqMemory());
  function _loadEqMemory() {
    if (typeof localStorage === 'undefined') return {};
    try {
      const v = JSON.parse(localStorage.getItem(_EQ_MEMORY_KEY) || '{}');
      return (v && typeof v === 'object') ? v : {};
    } catch { return {}; }
  }
  function _saveEqMemory() {
    if (typeof localStorage === 'undefined') return;
    try { localStorage.setItem(_EQ_MEMORY_KEY, JSON.stringify(_eqMemory)); }
    catch { /* quota / private mode — silent */ }
  }
  /** Record an eq-leg's explicit on/off choice. ON writes the key;
   *  OFF removes it (default IS off, so we never need to persist a
   *  "remember off" — absence == default == off). */
  function _persistEqMemory(/** @type {{account?:string, symbol?:string}} */ c, /** @type {boolean} */ checked) {
    const k = enKey(c);
    if (!k || k === '|') return;
    const next = { ..._eqMemory };
    if (checked) next[k] = true;
    else delete next[k];
    _eqMemory = next;
    _saveEqMemory();
  }

  /** The operator's own per-leg checkbox state ONLY — no draft-toggle
   *  gate folded in. This is what CandidateLegRow's checkbox `checked`
   *  attribute and `onToggleEnabled` must read/write; feeding it the
   *  COMBINED `_isLegEnabled` gate instead would make the checkbox look
   *  unchecked (and un-re-checkable, since the write path is keyed by
   *  enKey, not the draft map) whenever the per-underlying draft toggle
   *  is OFF, even though the operator never touched that leg's own
   *  checkbox. Derivative legs default ON; equity-holding legs default
   *  OFF — but eq legs also consult the long-term `_eqMemory` so a
   *  previously-checked row stays checked across page reloads / days /
   *  weeks. Session enabledSymbols state takes precedence so an explicit
   *  toggle inside the page reflects immediately.
   *
   * @param {{kind?:string, account?:string, symbol?:string, _mergedPieceKeys?: string[]}} c
   * @returns {boolean}
   */
  function _isLegChecked(c) {
    // Merged Legs-view row (consolidateLotSplitPieces, lotPairSplit.js) —
    // checked only when EVERY constituent lot-split piece this row
    // represents is itself checked. `mergedLegPieces` rebuilds each
    // constituent's own row shape (same enKey() shape the piece had
    // before consolidation), so this recurses into the ordinary
    // non-merged branch below for each one — no second, independently
    // maintained key-building logic.
    const parts = mergedLegPieces(c);
    if (parts.length) return parts.every((p) => _isLegChecked(p));

    const v = enabledSymbols[enKey(c)];
    if (c?.kind === 'eq') {
      if (v === true) return true;
      if (v === false) return false;
      return _eqMemory[enKey(c)] === true;
    }
    return v !== false;
  }

  /** Single source of truth for "is this candidate row contributing to
   *  the payoff right now?" — the ONE gate every aggregate (payoff curve,
   *  overlay stat card, Greeks, Snapshot's selected-root EV, Exp P&L /
   *  extrinsic totals) reads. Combines the operator's own per-leg
   *  checkbox (`_isLegChecked`) with the per-underlying draft-inclusion
   *  toggle (2026-10 round 2) — the latter only ever narrows a
   *  `source==='draft'` leg further, via the pure, unit-tested
   *  `isDraftLegIncluded` helper in derivativesMath.js. Drives
   *  CandidateLegRow's `cand-disabled` dimming; does NOT drive its
   *  checkbox (see `_isLegChecked` above for that).
   *
   * @param {{kind?:string, account?:string, symbol?:string, source?:string}} c
   * @returns {boolean}
   */
  function _isLegEnabled(c) {
    return _isLegChecked(c)
      && isDraftLegIncluded(c, _draftIncludeByUnderlying, selectedUnderlying.toUpperCase());
  }

  // Legs sent to the strategy endpoint — built from candidate positions
  // (live or sim, depending on simActive) plus drafts that match the
  // selected underlying, intersected with the operator's checked rows
  // in the Candidates panel.
  /** @type {Array<{symbol:string, qty:any, avg_cost:any, ltp:any, source:string, kind?:string, _expired?:boolean}>} */
  let legs = $state([]);

  // Timestamp (ms) set each time a positions poll/propagation cycle runs
  // (recency signal only, decoupled from data quality — see
  // _hasHadFreshPositionsSnapshot below for the trust signal). Used to
  // guard the strategy-wipe in loadStrategy: if positions data is stale
  // (no poll in >30s, e.g. on hibernation exit before the book poller has
  // refreshed), we do NOT wipe the strategy — doing so would show a blank
  // chart until the next poll tick. Stamped UNCONDITIONALLY (2026-09 R5
  // per-root redesign) — a poll cycle running at all, even one that turns
  // out degraded, is still evidence "we are actively polling, not
  // hibernating." Whether the DATA from that cycle is trustworthy enough
  // to act on is now a SEPARATE, root-scoped question — see
  // isRootPositionsTrusted (pageLoad.js) and its use at the strategy-wipe
  // gate below.
  let _positionsRefreshedAt = 0;
  // Latches `true` the first time `portfolioStore.positions.fresh` is
  // observed true this session — never reset back to `false`. Used by
  // isRootPositionsTrusted to resolve the ambiguous case where NO account
  // filter is active and the current root has zero candidate positions:
  // portfolioStore's SWR guard freezes `positions.rows` to the last truly
  // fresh full read on any subsequent degraded read, so an empty
  // candidate set is only a VERIFIED "nobody holds this root" fact once
  // at least one fresh read has actually landed — before that (e.g. a
  // cold start whose very first fetch fails) empty means unknown, not
  // verified-empty, and must not be trusted (prevents a cached
  // sessionStorage strategy from being wiped by a first-fetch failure
  // with no legs to even attribute the failure to). Plain `let` (not
  // $state) — same as _positionsRefreshedAt above: only read/written from
  // plain functions/effects, never depended on by Svelte's fine-grained
  // reactivity graph directly.
  let _hasHadFreshPositionsSnapshot = false;

  // Per-card fullscreen toggles — match the dashboard pattern.
  // Collapse removed 2026-10-13 (header button-group standardization) —
  // `_colPayoff`/`_colLegs`/`_colByund` (driven by the now-deleted
  // CollapseButton) retired along with their localStorage persistence.
  let _fsPayoff  = $state(false);
  let _fsLegs    = $state(false);
  let _fsByund   = $state(false);
  let _filterByund = $state('');

  // Payoff-header Greek chip tooltips — clicking the VALUE text itself
  // (not a separate visible (i) button) opens the InfoHint popover.
  // One bindable open-flag + one anchor-element ref per Greek so each
  // chip's popover opens/closes/positions independently.
  let _greekHintOpen = $state({ delta: false, gamma: false, theta: false, vega: false, rho: false });
  /** @type {Record<string, HTMLElement|undefined>} */
  let _greekHintAnchor = $state({});

  // Payoff-header EV chip tooltip — same click-the-value-text treatment
  // as the 5 Greek chips above (no separate visible (i) button).
  let _evHintOpen = $state(false);
  /** @type {HTMLElement|undefined} */
  let _evHintAnchor = $state();

  // Strategy Summary (Greeks / Risk & EV cards) kv-pair tooltips —
  // same field-as-trigger treatment, no separate chip (`.kv-k` is
  // `--fs-sm`, tight inline-flex — no room for a chip beside it).
  let _sumHintOpen = $state({
    delta: false, gamma: false, theta: false, vega: false, rho: false,
    greeksNote: false, riskNote: false,
    rr: false, ror: false, breakevens: false, pop: false, ev: false, evCost: false,
  });
  /** @type {Record<string, HTMLElement|undefined>} */
  let _sumHintAnchor = $state({});
  function _sumHintKeydown(/** @type {KeyboardEvent} */ e, /** @type {() => void} */ fn) {
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); fn(); }
  }

  // View inside the Legs card, picked via the Legs/Paired/Exp Close
  // dropdown (2026-11, replaces the old 2-option Legs/Exp-Close
  // AlgoTabs strip) — 'legs' shows the full candidate set, unpaired,
  // grouped by account only (`sortRowsByAccountOnly`, no CE/PE
  // clustering); 'paired' shows the SAME candidate set, CE/PE
  // auto-paired (`sortRowsByPairGroup` — this is the old default
  // 'legs' behavior, relabeled, not removed); 'expiry' shows positions
  // identified for close before expiry day (equity rules: every ITM
  // contract; commodity rules: only unhedged ITM legs where CE qty +
  // PE qty per (underlying, expiry) doesn't net to zero).
  /** @typedef {'legs' | 'paired' | 'expiry'} LegsTab */
  // Default stays the literal 'legs' — it now MEANS the new unpaired,
  // account-grouped view rather than the old pair-auto-grouped one.
  let legsTab = $state(/** @type {LegsTab} */ ('legs'));

  // Expiry-close analysis. Derived from candidatePositions + the
  // strategy spot price. Splits by exchange: NFO (equity) drops
  // all ITM contracts into the close list; MCX (commodity) groups
  // by (underlying, expiry) and only surfaces ITM contracts whose
  // net CE qty + net PE qty is non-zero (the broker settles
  // perfectly-hedged pairs against each other, no operator action
  // needed). Closed positions (qty 0) and drafts are skipped.
  // MCX underlyings — used to classify a position as commodity vs
  // equity from the parsed symbol's underlying name. The Kite
  // exchange field can be missing on synthesized/draft rows, and
  // some pipelines normalise GOLDM-style names without preserving
  // exchange, so detecting segment from the symbol is more robust
  // than reading c.exchange. Add new MCX names here as needed.
  const _MCX_UNDERLYINGS = new Set([
    'GOLD', 'GOLDM', 'GOLDGUINEA', 'GOLDPETAL',
    'SILVER', 'SILVERM', 'SILVERMIC',
    'CRUDEOIL', 'CRUDEOILM', 'NATURALGAS', 'NATURALGASM',
    'COPPER', 'ZINC', 'ZINCMINI', 'LEAD', 'LEADMINI',
    'ALUMINIUM', 'ALUMINI', 'NICKEL',
    'MENTHAOIL', 'COTTON', 'CASTORSEED', 'KAPAS',
  ]);

  // Hoisted — used in the {#each} template; defining inside {#if} would
  // allocate a new object on every render cycle.
  const BAND_LABELS = { close: 'ITM ON EXPIRY', netted: 'NETTED', otm: 'OUT OF THE MONEY' };

  // Band sort order — shared by both equity + commodity sort comparators.
  const expiryCloseAnalysis = $derived.by(() => {
    // Track candidatePositions + selectedExpiries reactively (this is
    // the heavy O(N²) work — we want it to re-run when positions
    // actually change, but NOT on every 5 s `strategy` repoll just
    // because spot drifted a paisa or analytics returned fresh refs).
    // Spot + leg analytics are read via `untrack` so the derive
    // captures them as of the moment of re-evaluation without
    // re-firing on every poll. Trade-off: bands won't immediately
    // re-classify on a sub-strike spot drift; the next position poll
    // (30 s) re-runs the analysis cleanly. Operator never sees stale
    // since the only way bands flip is positions adding/closing.
    const cps = candidatePositions;
    const expFilter = selectedExpiries;
    const legA = untrack(() => legAnalyticsBySymbol);
    void expFilter;
    const empty = /** @type {{equity:any[], commodity:any[]}} */ ({ equity: [], commodity: [] });
    if (!cps.length) return empty;

    // Per-underlying spot resolver (2026-09 Commit 4, single spot resolver)
    // — delegates to getUnderlyingSpot (underlyingSpotStore.svelte.js), the
    // SAME shared resolution chain NavStrip/portfolioStore's root-spot
    // cache use, instead of an independently-maintained bare-key chain.
    // Fixes a real bug the old inline resolver had: `getSnapshot(key)`
    // looked up the BARE uppercased underlying name directly (e.g.
    // "NIFTY"), which never matches Kite's actual index tick key
    // ("NIFTY 50") — every index root silently skipped straight to the
    // (correctly-keyed) batchQuote-cache tier, never getting true live-tick
    // freshness. getUnderlyingSpot resolves NIFTY→"NIFTY 50" (via
    // resolveUnderlyingTradingsymbol) before checking the tick map.
    // Wrapped in untrack() so this derived re-fires only when
    // candidatePositions changes, not on every SSE tick.
    const spotResolver = (/** @type {string} */ underlying) =>
      untrack(() => getUnderlyingSpot(underlying));

    // annotateOptionCandidates + computeExpiryBands are pure helpers in
    // derivativesMath.js. The spotResolver function is called per-row so
    // each underlying resolves its own spot independently.
    const annotated = annotateOptionCandidates({
      candidates: cps,
      spot: spotResolver,
      expFilter,
      mcxUnderlyings: _MCX_UNDERLYINGS,
      legAnalytics: legA,
      getInstrument,
    });
    return computeExpiryBands({ annotated });
  });
  // expiryCloseTotal counts only the 'close' band rows — those
  // are the ones that need operator action before expiry.
  const expiryCloseTotal = $derived(
    expiryCloseAnalysis.equity.filter(r => r._band === 'close').length +
    expiryCloseAnalysis.commodity.filter(r => r._band === 'close').length
  );

  // Rows surfaced inside the Legs card's grid. When legsTab='legs'
  // the operator sees the full candidate set in its natural order.
  // When 'expiry', we pull rows from expiryCloseAnalysis directly so
  // the theta-DESC ordering survives the trip to the rendered grid.
  // All three bands (close / netted / otm) are surfaced; _expiryStatus
  // encodes both segment and band so the CSS tint applies correctly.
  // Header symbol filter — bound by <GridSearchButton> in the Legs
  // card header. Empty = no filter; otherwise case-insensitive
  // substring match against the row's symbol field.
  let _filterLegs = $state('');
  // Measured real width of the Legs grid's scroll VIEWPORT (`.cand-scroll`'s
  // own box — never affected by its scrolled content's width, since that
  // element is `overflow-x: auto`). 2026-10-22 empty-state centering fix:
  // see `.cand-empty`'s own CSS comment for why this is needed instead of
  // the item's own intrinsic width.
  let _candScrollW = $state(0);
  // Same measurement, same reason, for the Snapshot grid's own scroll
  // viewport (2026-11-30 width-consistency fix — see `.byund-grid`'s own
  // CSS comment: it now uses the IDENTICAL intrinsic max-content column
  // policy `.cand-grid` already established, so it needs the IDENTICAL
  // `--byund-vw` empty-state centering guard `.cand-empty`/`--cand-vw`
  // already carries, for the same reason.
  let _byundScrollW = $state(0);
  // Pinned-column math (2026-11-28, operator: "pin symbol/account so they
  // don't scroll with the rest of the grid, matching pulse's pinned-column
  // look"). Checkbox (28px) and St (28px, when present) are fixed-width
  // tracks already, so their cumulative offset is a static expression —
  // only Symbol's own column is genuinely content-width (`minmax(max-
  // content, max-content)`, never a fixed px), so ONLY it needs a live
  // measurement; Account's own sticky `left` is that measured width plus
  // the static checkbox/St offset. Measured off the HEADER's Symbol cell
  // (`bind:clientWidth` below) — subgrid guarantees every row type (header/
  // anchor/leg/TOTAL) resolves the identical column width, so one
  // measurement covers all of them, the same precedent `_candScrollW`
  // above already set for `--cand-vw`.
  let _pinSymbolHeaderW = $state(0);
  const _pinLeftSymbol = $derived(legsTab === 'legs' ? 28 : 56);
  const _pinLeftAccount = $derived(_pinLeftSymbol + _pinSymbolHeaderW);
  // Legs/Candidates grid column-sort — shared SSOT (columnSort.svelte.js),
  // matching the Pulse grids' own ag-Grid 3-state click cycle. See
  // CAND_COLUMN_SPECS below (needs legAnalyticsBySymbol/_candDayPnl/
  // _legExpPnlLive to be declared first) and `displayedCandidates`'s own
  // composition-order comment for the invariant this sort must preserve.
  const candSort = createColumnSort();
  /** Header click/Enter/Space handler — inert on the Exp Close tab, whose
   *  own band/theta ordering a column sort would corrupt. */
  function _toggleCandSort(key) {
    if (legsTab === 'expiry') return;
    candSort.toggle(key);
  }
  function _candSortKeydown(e, key) {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      _toggleCandSort(key);
    }
  }
  // Holdings toggle — when OFF, hide every equity-holding row from the
  // panel + drop them from the TOTAL row sums. Operator: "when it is
  // off, legs should not show holdings rows. the totals should reflect
  // that." The chart-side gate is already in `_equityLegs`; this gate
  // keeps the visible Candidates panel + its TOTAL row in lockstep with
  // the payoff. Factored into a plain function (not its own `$derived`)
  // so `displayedCandidates`, `_filteredLegCandidateRows` and the Exp
  // Close branch all apply the EXACT SAME filter steps in the EXACT SAME
  // order — one definition, never a hand-mirrored copy that could drift.
  /** @param {any[]} rows @returns {any[]} */
  function _applyLegFilters(rows) {
    if (!_includeHoldings) {
      rows = rows.filter(c => c.kind !== 'eq');
    }
    if (_filterLegs) {
      const q = _filterLegs.toUpperCase();
      rows = rows.filter(c => String(c.symbol || '').toUpperCase().includes(q));
    }
    return rows;
  }

  /** Filtered (holdings-toggle + search-text) candidatePositions — the
   *  shared base for BOTH the 'legs' and 'paired' modes (never 'expiry',
   *  which builds its own row set from `expiryCloseAnalysis`). Reused by
   *  `displayedCandidates` itself and by `_legsViewCount`/
   *  `_pairedViewCount` below, so the dropdown's own row-count labels can
   *  never disagree with what each mode would actually render. */
  const _filteredLegCandidateRows = $derived.by(() => _applyLegFilters(candidatePositions));

  const displayedCandidates = $derived.by(() => {
    if (legsTab === 'expiry') {
      let rows = [];
      for (const r of expiryCloseAnalysis.equity)
        rows.push({ ...r, _expiryStatus: `equity-${r._band}` });
      for (const r of expiryCloseAnalysis.commodity)
        rows.push({ ...r, _expiryStatus: `commodity-${r._band}` });
      rows = _applyLegFilters(rows);
      return composeDisplayedCandidates(rows, {
        mode: 'expiry',
        sortState: { column: candSort.column, direction: candSort.direction },
        columnSpecs: CAND_COLUMN_SPECS,
      });
    }
    // Composition (column-sort plan, Section E; widened 2026-11 to the
    // 3-mode Legs/Paired/Exp Close contract) — pulled into
    // candidateRowComposition.js so the exact composition order (stamp
    // `_ord` → mode-specific-or-column-sort real+draft rows together →
    // drafts-last reshuffle) is Vitest-testable directly, not via a
    // hand-mirrored copy. CRITICAL invariant, see that module's own
    // header comment: when no column sort is active
    // (`candSort.direction == null`), 'legs'/'paired' are each
    // BYTE-IDENTICAL to their own respective pre-column-sort sort
    // function — CLAUDE.md documents two prior live incidents from
    // corrupting this exact pair-group block ordering.
    return composeDisplayedCandidates(_filteredLegCandidateRows, {
      mode: legsTab,
      sortState: { column: candSort.column, direction: candSort.direction },
      columnSpecs: CAND_COLUMN_SPECS,
    });
  });

  /** Each dropdown option's OWN row count, independent of which mode is
   *  currently active (2026-11 fix — before `consolidateLotSplitPieces`
   *  existed, 'legs' and 'paired' always produced the SAME row count, so
   *  sharing `displayedCandidates.length` between both labels was safe;
   *  now that 'legs' can genuinely consolidate rows, the inactive
   *  option's label would otherwise show the wrong count). Always
   *  computed with a null sortState — row COUNT never depends on sort
   *  order, so this never needs to read `candSort`/`CAND_COLUMN_SPECS`. */
  const _legsViewCount = $derived.by(() =>
    composeDisplayedCandidates(_filteredLegCandidateRows, {
      mode: 'legs', sortState: { column: null, direction: null }, columnSpecs: {},
    }).length
  );
  const _pairedViewCount = $derived.by(() =>
    composeDisplayedCandidates(_filteredLegCandidateRows, {
      mode: 'paired', sortState: { column: null, direction: null }, columnSpecs: {},
    }).length
  );

  /** Underlying-anchor row for the Legs grid — shows the selected
   *  underlying's own spot/LTP even though it isn't itself a held
   *  position, mirroring MarketPulse's `mergeUnderlyingAnchors` (2026-10-18,
   *  operator: "legs should be in sync with it" — positions already shows
   *  the underlying, legs data should reflect positions data). Rendered as
   *  its OWN read-only row above the leg list — deliberately NOT merged
   *  into `displayedCandidates`/`candidatePositions`, since those arrays
   *  feed the unfiltered TOTAL row, the checkbox/enabled-leg state, Exp
   *  P&L, the payoff curve's leg set, and the CSV export; a qty=0
   *  non-tradable row has no business entering any of those. Gated on at
   *  least one real CE/PE being present (same gate `mergeUnderlyingAnchors`
   *  uses) and on the non-Exp-Close views ('legs' or 'paired') — the Exp
   *  Close tab has its own expiry-band grouping. Spot/close/chg% reuse
   *  `resolveUnderlyingSpotTriple` — the SAME extracted formula the
   *  Snapshot grid's row for this exact underlying already computes
   *  (2026-12-01: including its anchor-contract resolution — see
   *  `resolveDisplayUnderlyingTs`'s own docstring — so this row now also
   *  agrees with the Payoff overlay's marker for GOLD/GOLDM/SILVER/
   *  SILVERM, whose real settlement future differs from front-month), so
   *  the two surfaces can never disagree.
   *
   *  2026-11-29 operator bug report ("gold is showing in two rows... the
   *  2nd row with account number for gold is not required"): this anchor
   *  row is NOT the duplicate — it is the legitimate underlying-spot
   *  row. The actual duplicate was a REAL held future leg rendering
   *  under the SAME bare virtual-root label ("GOLD") this anchor uses.
   *  Fixed at the source: `CandidateLegRow.svelte`'s own symbol cell no
   *  longer applies the virtual-root shortcut to a `kind === 'fut'` row
   *  — a held future now always shows its OWN full real symbol (e.g.
   *  "GOLD-27NOV26-FUT"), so it can never collide with this anchor's
   *  label again. This anchor stays unconditional (still gated only on
   *  "at least one real CE/PE present", same as before). */
  const legsUnderlyingAnchor = $derived.by(() => {
    if (legsTab === 'expiry' || !selectedUnderlying) return null;
    if (!candidatePositions.some(c => c.kind === 'opt')) return null;
    const { ltp, close, pct, resolvedTs, exchange } = resolveUnderlyingSpotTriple(selectedUnderlying, {
      positions, holdings, undLive: _undLive, underlyingQuotes: _underlyingQuotes, findNearestFuture,
      decomposeSymbol,
    });
    return { underlying: selectedUnderlying, resolvedTs, exchange, ltp, close, pct, _isUnderlyingAnchor: true };
  });

  /** Same rows as displayedCandidates, but WITHOUT the search-text filter
   *  (_filterLegs) — the base for the Legs TOTAL / Exp P&L / offset
   *  computations below, so typing in the Legs search box narrows the
   *  grid's VISIBLE rows without shifting the computed totals (§5: the
   *  curve is built from the unfiltered leg set, so totals derived from a
   *  search-filtered set could silently diverge from the curve). Still
   *  applies the legsTab (legs vs expiry) and _includeHoldings gates,
   *  since those are intentional scope changes the operator expects
   *  totals to reflect (operator: "when [holdings] is off, legs should
   *  not show holdings rows. the totals should reflect that"). */
  const _legsTotalsBase = $derived.by(() => {
    let rows;
    if (legsTab !== 'expiry') {
      rows = candidatePositions;
    } else {
      rows = [];
      for (const r of expiryCloseAnalysis.equity)
        rows.push({ ...r, _expiryStatus: `equity-${r._band}` });
      for (const r of expiryCloseAnalysis.commodity)
        rows.push({ ...r, _expiryStatus: `commodity-${r._band}` });
    }
    if (!_includeHoldings) {
      rows = rows.filter(c => c.kind !== 'eq');
    }
    return rows;
  });

  /** Whole-book snapshot grouped by parsed underlying root. Operator:
   *  "The underlying snapshot should show all totals for all
   *  underlying with no relation with root/symbol selector for
   *  derivatives. There should be one row for each root/underlying.
   *  It should be wired to account dropdown in the page. not
   *  underlying."
   *
   *  Reads raw `positions` (opt + fut) directly so the picker bar's
   *  Underlying / Expiry filters DO NOT scope this rollup. The only
   *  filter applied is the Account multi-select. Each row is one
   *  underlying root with F&O-only totals. */
  const _byUnderlyingTotals = $derived.by(() => {
    const wantedSource = simActive ? 'sim' : 'live';
    // Delegates to rollupByUnderlying in derivativesMath.js.
    // buildAcctMatcher + buildStrategyMatcher eliminate the duplicated
    // closure boilerplate that appears in _byUnderlyingExp and _perRootReduce.
    const matchAccount  = buildAcctMatcher(selectedAccounts);
    const matchStrategy = buildStrategyMatcher($selectedStrategyId, $strategyOpenSymbols);
    return rollupByUnderlying({
      positions, holdings, wantedSource,
      matchAccount, matchStrategy,
      filterQ: _filterByund,
      decomposeSymbol, targetsForProxy, getOptionUnderlyingLot,
      baseDayPnlForPosition,
      holdingsDayPnlByKey: holdingsDayPnlStore.byKey,
    });
  });

  /** Multi-source per-root spot resolver — same chain the payoff overlay
   *  uses. Operator 2026-07-01: "SUZLON, IDFIRSTB, CRUDEOIL are showing
   *  exp p&l as 0. overlay for symbol shows correct value. use ssot of
   *  overlay and keep others in sync." Previously _byUnderlyingExp used
   *  _underlyingQuotes[root]?.ltp alone; when batchQuote missed the root
   *  (equity delisted from batch response, MCX nearest-future resolution
   *  failure, or transient response error), the row silently dropped
   *  every leg and totalled 0.
   *
   *  SSOT fix (2026-09, plan item 4): delegates its first three tiers to
   *  `getUnderlyingSpot` (underlyingSpotStore.svelte.js) — the CLAUDE.md-
   *  documented SSOT fallback chain for underlying spot resolution that
   *  portfolioStore's own `_rootSpotCache` already uses (resolved
   *  front-month tradingsymbol tick → bare-root tick → batchQuote cache).
   *  Previously this function maintained a second, nearly-identical chain
   *  independently, which could drift from portfolioStore's resolution in
   *  closed-hours/no-live-tick edge cases. Fallback 4 below (scan positions/
   *  holdings for a row's own last_price) is kept as the tail — it has
   *  visibility into THIS page's own position/holding rows, which
   *  getUnderlyingSpot cannot reach.
   */
  function _rootSpot(/** @type {string} */ root) {
    const v = getUnderlyingSpot(root);
    if (v > 0) return v;
    // Fallback 4 (closed-hours-critical): scan positions + holdings for a
    // row whose tradingsymbol IS the underlying root (equity holding /
    // spot future) OR whose resolveUnderlying match hits this root. Use
    // its `last_price` as the spot. When markets are closed, batchQuote
    // is paused by marketAwareInterval and symbolStore may not have SSE
    // ticks for equity roots — but the position/holding row still has
    // the LAST session's close price which is authoritative for expiry-
    // day P&L intrinsic calculation.
    const resolved = resolveUnderlying(root, findNearestFuture);
    const targetKey = String(resolved?.tradingsymbol || root).toUpperCase();
    const targetRoot = String(root).toUpperCase();
    for (const src of [positions, holdings]) {
      for (const _row of (src ?? [])) {
        const row = /** @type {any} */ (_row);
        const rSym = String(row?.symbol || row?.tradingsymbol || '').toUpperCase();
        if (!rSym) continue;
        if (rSym === targetKey || rSym === targetRoot) {
          const lp = Number(row?.last_price || 0);
          if (lp > 0) return lp;
        }
      }
    }
    return null;
  }

  /**
   * Accumulate one F&O position into the exp-P&L map.
   * Returns false when the row should be skipped (wrong source/account/kind).
   * Mutates `out` in place via `ensure`.
   *
   * @param {any}    p            - position row
   * @param {string} wantedSource - 'sim' | 'live'
   * @param {Function} matchAccount
   * @param {Function} matchStrategy
   * @param {Function} ensure     - (root) => out[root]
   * @returns {boolean}  true if row was accumulated
   */
  // _accumulatePosExpPnl, _accumulateHoldingExpPnl, _byUnderlyingExp removed.
  // Exp P&L per root for the Snapshot grid now comes from
  // _filteredExpPnlByRoot (built via _perRootReduce below), NOT from
  // positionsDerivedStore.byRootPositions/byRootHoldings directly —
  // those read the unfiltered book with no matchAccount/matchStrategy
  // gate. _filteredExpPnlByRoot DOES apply the same filter as the rest
  // of the Snapshot row (item-4/§5 fix), uniformly for EVERY root
  // including the selected one (item-3 fix, round 4 — see
  // _rowExpPnlFor's docstring; it no longer special-cases the selected
  // underlying against the differently-filtered Legs TOTAL).

  /** Shared per-root accumulator — mirrors overlay's per-leg iteration
   *  (candidatesDayPnl / candidatesActualPnl / _legsExpPnlTotal) but
   *  groups by root so every Snapshot row consumes the SAME overlay
   *  compute rather than a divergent per-row sum.
   *
   *  Semantics locked in one place:
   *    - _isLegEnabled gate per candidate (operator's per-leg checkbox)
   *    - _includeHoldings gate for eq legs
   *    - Proxy-target routing via targetsForProxy(h.symbol) → root credits
   *    - Account + source filter (live vs sim)
   *    - Strategy filter (matchStrategy) — MUST match _byUnderlyingTotals /
   *      _byUnderlyingExp to keep the Snapshot TOTAL row consistent with
   *      per-row data.
   *
   *  Operator 2026-07-01: "day p & l should use the same calculation
   *  in overlay in payoff. ssot" + "p & l should use the same
   *  calculation of tday. exp p & l should use the same calculation as
   *  exp of overlay. reusable similar code should be used for both."
   *
   *  @param {(c: any, spot: number|null) => number|null|undefined} accessor
   *    Per-leg value function — same shape overlay uses.
   *  @param {(sym: string) => boolean} [matchStrategy]
   *    Optional strategy gate — callers build it from $selectedStrategyId /
   *    $strategyOpenSymbols so the TOTAL always sums the SAME rows that are
   *    visible above it.  Defaults to () => true (no filter).
   *  @returns {Record<string, number>} root → summed value
   */
  /** Page-local _perRootReduce wrapper — delegates to the pure helper in
   *  derivativesMath.js. Captures page-level reactive state (positions,
   *  simActive, selectedAccounts) so callers pass only accessor + matcher. */
  function _perRootReduce(accessor, /** @type {(sym: string) => boolean} */ matchStrategy = (_s) => true) {
    const wantedSource = simActive ? 'sim' : 'live';
    const matchAccount = buildAcctMatcher(selectedAccounts);
    return perRootReduce({
      positions, wantedSource,
      matchAccount, matchStrategy,
      decomposeSymbol,
      // Live-first (§4/§5): _undLive (liveSnap of the resolved front-month
      // tradingsymbol, same Tier-1 source liveSpot uses) takes priority,
      // matching the priority reversal already applied in portfolioStore's
      // exp_pnl block and _legExpPnlDisplay, then falls back to _rootSpot's
      // own multi-source chain. This tick-driven `spot` is the Exp P&L
      // DISPLAY basis (§4) — it is NOT used for Extrinsic (item-2 fix):
      // legExtrinsicDisplay reads `c.underlying_ltp` (the row's own
      // poll-time field, now carried by buildPositionRowFromBroker)
      // directly instead, so the exp-P&L and MTM terms of that
      // subtraction share one poll-time snapshot rather than mixing a
      // live tick with a poll-only price.
      getSpot: (root, p) => {
        const live = _undLive[root]?.ltp;
        if (live > 0) return live;
        return untrack(() => _rootSpot(root)) || 0;
      },
      accessor,
    });
  }

  /** Builds the same strategy-gate closure used by _byUnderlyingTotals /
   *  _byUnderlyingExp.  Call this inside a $derived.by() so reads of
   *  $selectedStrategyId + $strategyOpenSymbols are tracked.
   *  Delegates to buildStrategyMatcher in derivativesMath.js. */
  function _makeStrategyMatcher() {
    return buildStrategyMatcher($selectedStrategyId, $strategyOpenSymbols);
  }


  /** SSOT reduction (2026-09 fix, plan items 1+2): in LIVE mode, Exp P&L /
   *  Extrinsic per root now read `portfolioStore.positions.expPnlRows` —
   *  the store's own canonical per-row values, already derived via the
   *  split-aware `positionExpPnl` (expiryPnl.js), the SAME precise
   *  partial/full-close realised-P&L derivation NavStrip's unfiltered
   *  total is built from — instead of recomputing exp_pnl/extrinsic
   *  independently here via `_legExpPnlDisplay`/`legExtrinsicDisplay`.
   *  Only account/strategy FILTERING (a scope decision, not a math
   *  derivation — the operator's own framing) happens at this layer.
   *  Root-grouping mirrors `_perRootReduce`'s own accumulation exactly.
   *  @param {'exp_pnl'|'extrinsic'} field
   *  @param {(sym: string) => boolean} matchStrategy
   *  @returns {Record<string, number>}
   */
  function _reduceStoreExpRows(field, matchStrategy) {
    const matchAccount = buildAcctMatcher(selectedAccounts);
    /** @type {Record<string, number>} */
    const out = {};
    for (const r of portfolioStore.positions.expPnlRows) {
      if (!matchAccount(r.account)) continue;
      if (!matchStrategy(r.symbol)) continue;
      const v = r[field];
      if (v == null || !isFinite(Number(v))) continue;
      out[r.root] = (out[r.root] || 0) + Number(v);
    }
    return out;
  }

  // Snapshot filter consistency (§5): rows are filtered by account/strategy
  // (_byUnderlyingTotals via matchAccount/matchStrategy), but Day/P&L/Exp
  // values used to come from positionsDerivedStore.getByRoot /
  // byRootPositions — selection-independent by design, summed across ALL
  // accounts/strategies regardless of the active filter. Day P&L and
  // lifetime P&L are already correctly filtered on each _byUnderlyingTotals
  // row (g.day_without / g.pnl_without via rollupByUnderlying's own
  // matchAccount/matchStrategy) — those are used directly at each render
  // site instead of the unfiltered store. Exp P&L reads the store's
  // canonical per-row values (SSOT fix, _reduceStoreExpRows above) in live
  // mode, so filtered rows and the filtered TOTAL are internally consistent
  // by construction AND agree with NavStrip's unfiltered total. SIM mode
  // keeps the local _perRootReduce computation — sim positions never reach
  // portfolioStore (it only reflects the live broker book).
  const _filteredExpPnlByRoot = $derived.by(() => {
    const matchStrategy = _makeStrategyMatcher();
    if (simActive) {
      return _perRootReduce((c, spot) => _legExpPnlDisplay(c, spot), matchStrategy);
    }
    return _reduceStoreExpRows('exp_pnl', matchStrategy);
  });

  // Extrinsic, filtered by the same account/strategy gate as the other four
  // Snapshot columns (§4/item-4 fix). Live mode reads the store's canonical
  // per-row values (same SSOT rationale as _filteredExpPnlByRoot above —
  // the store's own extrinsic computation was already split-safe, see
  // portfolioStore.svelte.js's Tier2 comment). SIM mode keeps the local
  // _perRootReduce/legExtrinsicDisplay computation — NOT via
  // positionsDerivedStore.get() (item-2 fix, round 4): that store's
  // byKey/byRoot maps are already summed across every account for a given
  // symbol, but this reduction walks PER-ACCOUNT position rows — indexing
  // the pre-summed store from inside a per-row walk added the same
  // cross-account total once per account row it touched (2 accounts on the
  // same symbol → 2× the real number, filtering to one account still showed
  // the full cross-account sum instead of that account's own share).
  const _filteredExtrinsicByRoot = $derived.by(() => {
    const matchStrategy = _makeStrategyMatcher();
    if (simActive) {
      return _perRootReduce((c) => legExtrinsicDisplay(c, Number(c?.underlying_ltp) || 0), matchStrategy);
    }
    return _reduceStoreExpRows('extrinsic', matchStrategy);
  });

  /** Per-row Snapshot Exp P&L — uniform across EVERY root, including the
   *  currently selected one (item-3 fix, round 4). Always reads
   *  `_filteredExpPnlByRoot` — the same account/strategy-filtered
   *  reduction `_byUnderlyingTotals`' Day P&L / P&L columns are built from
   *  — so the Snapshot row's four value columns are computed on ONE
   *  consistent filter basis regardless of selection state.
   *
   *  Previously the selected root took a DIFFERENT path
   *  (`_legsExpPnlTotal`, sourced from `_legsTotalsBase` — expiry-picker
   *  filtered but NOT strategy-filtered) while every other root used
   *  `_filteredExpPnlByRoot` (strategy-filtered but NOT expiry-picker
   *  filtered). Confirmed repro: a strategy scoped to NIFTY 24500CE only,
   *  while the book also holds NIFTY 24000PE — with NIFTY selected the row
   *  showed CE+PE (unfiltered by strategy); deselecting NIFTY made the
   *  SAME row jump to CE-only (strategy-filtered) with no change to the
   *  book. Day P&L / P&L never had this problem (`g.day_without` /
   *  `g.pnl_without` are already uniformly strategy-filtered for every
   *  row) — Exp P&L was the one column that special-cased the selected
   *  root. `_legsExpPnlTotal` remains valid as its OWN thing: the
   *  Legs-tab TOTAL row, which is intentionally expiry-picker-scoped and
   *  what-if aware (leg checkboxes / drafts) — see its own docstring. It
   *  is no longer read from here. */
  function _rowExpPnlFor(/** @type {string} */ underlying) {
    return _filteredExpPnlByRoot[underlying] ?? 0;
  }

  // Snapshot TOTAL sums — sum ONLY the filtered per-root values so TOTAL
  // always equals the sum of the visible (filtered) rows above it.
  const _snapshotTotalPnl = $derived.by(() =>
    _byUnderlyingTotals.reduce((s, g) => s + (g.pnl_without ?? 0), 0)
  );
  const _snapshotTotalDay = $derived.by(() =>
    _byUnderlyingTotals.reduce((s, g) => s + (g.day_without ?? 0), 0)
  );
  const _snapshotTotalExp = $derived.by(() =>
    _byUnderlyingTotals.reduce((s, g) => s + _rowExpPnlFor(g.underlying), 0)
  );
  const _snapshotTotalExtrinsic = $derived.by(() =>
    _byUnderlyingTotals.reduce((s, g) => s + (_filteredExtrinsicByRoot[g.underlying] ?? 0), 0)
  );


  /** Per-underlying live quote map — { ROOT: { ltp, day_pct, prev_close } }.
   *  Populated by loadUnderlyingQuotes() via the shared underlyingSpotStore
   *  (one batchQuote per Snapshot poll). Drives the Spot / Day % / Prev Close
   *  columns. Missing roots render as "—". */
  /** @type {Record<string, { ltp: number, day_pct: number | null, prev_close: number }>} */
  let _underlyingQuotes = $derived(underlyingSpotStore.value);
  /** Monotonic counter incremented each time _underlyingQuotes is replaced.
   *  Used as a reactive dependency in _undLive (transitively, liveSpot) and
   *  _clientPayoffStub when the market is closed — guarantees those derived
   *  values re-run after every batchQuote refresh off-market (where
   *  _throttledTick is frozen).
   *  2026-09 Commit 4: `_activeQuoteLtp` (the old direct
   *  `_underlyingQuotes[selectedUnderlying]?.ltp` reflector, formerly
   *  liveSpot's own Tier 2) was removed — _undLive's Tier 1 now folds the
   *  same batchQuote-cache fallback in per-root, so liveSpot's dependency
   *  on this counter is transitive via _undLive rather than direct. */
  let _quoteGeneration = $state(0);

  /** Map every Snapshot underlying → { root, quoteKey } via
   *  resolveUnderlying. Indices land on the spot tradingsymbol
   *  (NSE:NIFTY 50), MCX commodities land on the nearest future,
   *  everything else lands on NSE:<root>. */
  const _underlyingQuoteKeys = $derived.by(() => {
    void instrumentsReady; // re-derive after instruments load so findNearestFuture resolves MCX contracts
    /** @type {Array<{ root: string, quoteKey: string }>} */
    const out = [];
    const seen = new Set();
    for (const g of _byUnderlyingTotals) {
      const r = resolveUnderlying(g.underlying, findNearestFuture);
      if (r?.quoteKey) { out.push({ root: g.underlying, quoteKey: r.quoteKey }); seen.add(g.underlying); }
    }
    // Include selectedUnderlying when not already covered by portfolio positions so
    // freshly-selected MCX virtual roots (e.g. GOLDM with no open positions) get
    // their front-month futures subscribed to KiteTicker via loadUnderlyingQuotes.
    if (selectedUnderlying && !seen.has(selectedUnderlying)) {
      const r = resolveUnderlying(selectedUnderlying, findNearestFuture);
      if (r?.quoteKey) out.push({ root: selectedUnderlying, quoteKey: r.quoteKey });
    }
    // Anchor contract subscription (§5): strategy.spot_anchor_contract can be
    // a DIFFERENT contract than the front-month resolution above (e.g. a
    // far-month MCX option chain whose pricing anchor isn't the front-month
    // future). Without a dedicated subscription entry here, liveSpot/
    // payoffSpot's Tier-1 anchor read (liveSnap(anchor)?.ltp) never gets a
    // batch-quote refresh or ticker subscription and can silently serve a
    // days-old localStorage-cached price. Reuses the underlying's own
    // resolved exchange (MCX/CDS anchors always share the underlying's
    // exchange) since the strategy response carries no exchange field.
    const _stratUnd = String(strategy?.underlying || '').toUpperCase();
    const _anchor    = String(strategy?.spot_anchor_contract || '').toUpperCase();
    if (_anchor && !out.some(p => p.quoteKey.endsWith(`:${_anchor}`))) {
      const r = resolveUnderlying(_stratUnd || selectedUnderlying, findNearestFuture);
      const exch = r?.exchange || 'MCX';
      out.push({ root: `${_anchor}__ANCHOR`, quoteKey: `${exch}:${_anchor}` });
    }
    // Held-position anchor subscription (2026-12-01 consistency fix): the
    // strategy-anchor entry above only covers the currently-SELECTED
    // underlying's loaded strategy. Every OTHER held underlying in the
    // Snapshot grid needs its own real anchor contract (from the backend's
    // `underlying_anchor_contract` on its position rows) subscribed too,
    // or its row keeps serving front-month forever regardless of this
    // fix — mirrors the strategy-anchor entry's own `__ANCHOR` suffix
    // convention to avoid colliding with that root's front-month entry.
    for (const g of _byUnderlyingTotals) {
      const anchor = pickHeldAnchorContract(g.underlying, [...positions, ...holdings], decomposeSymbol);
      if (!anchor || out.some(p => p.quoteKey.endsWith(`:${anchor}`))) continue;
      const r = resolveUnderlying(g.underlying, findNearestFuture);
      out.push({ root: `${anchor}__ANCHOR`, quoteKey: `${r?.exchange || 'MCX'}:${anchor}` });
    }
    return out;
  });

  // Tick-flash instance — one helper covers every directional cell in
  // the Snapshot grid. Threshold 0 (any real change triggers) because the
  // 30 s polling cadence already filters out sub-second jitter, and
  // 350 ms decay so the operator sees the pulse without it competing
  // with the next poll cycle. Keyed as `<root>:<field>` so each cell
  // has its own timer (Spot moves but Day % may not on the same tick).
  // pctThreshold intentionally left at 0 (and no longer wired to the
  // admin `ui.ltp_flash_pct` setting) — operator decision 2026-10-19:
  // flash on ANY real value change, no percentage-threshold gating.
  // The setting itself is left in place for a future UI-cleanup call.
  const flash = createTickFlash({ threshold: 0, pctThreshold: 0, durationMs: 300 });

  // Drive the flash off the polled data. Two effects — one for the
  // F&O rollup (Day / P&L / Day Net / P&L Net) and one for the live
  // quote map (Spot / Day %). Prev Close skipped: doesn't change
  // intraday, so a flash would be a false signal of "fresh data".
  //
  // NOTE — intentional deviation from the LTP-cascade pattern used on
  // PerformancePage and MarketPulse: those pages have one LTP source
  // per position row, so the cascade rule "LTP direction drives all
  // derived cells" is unambiguous. Here each by-underlying rollup
  // aggregates N legs across multiple instruments — there is no single
  // LTP event that dominates the row. Per-field poll-diff flash is
  // therefore the semantically correct choice; cascade would require an
  // arbitrary tie-break and would mislead the operator. Spot / Day %
  // cells DO use the `${root}:ltp` key, so the underlying quote flash
  // is still independent and accurate.
  $effect(() => {
    const groups = _byUnderlyingTotals;
    untrack(() => {
      for (const g of groups) {
        flash.update(`${g.underlying}:day_w`,  g.day_without ?? 0);
        flash.update(`${g.underlying}:pnl_w`,  g.pnl_without);
      }
    });
  });
  // Item 6 fix (2026-10): the poll path used to also call
  // flash.update(`${root}:ltp`, ...) here, racing the live-tick handler
  // (tickBus.subscribe below) for the same key — a poll landing with a
  // slightly-stale value right after a live tick could register a
  // spurious reverse flash. flash-tracking for `:ltp` now comes ONLY
  // from the live-tick handler; this effect had no other job, so it's
  // removed entirely rather than left as a dead no-op loop. `_underlyingQuotes`
  // itself (the display data) is still produced/read by its own producer
  // effect elsewhere — unaffected.

  // Payoff header chips — EV + Greeks (Δ Γ Θ 𝒱 ρ).
  // Shell guard: synth equity-only strategy has iv_proxy=0 and
  // days_to_expiry=0; those are placeholder zeros, not real ticks,
  // so we skip the flash update when the strategy is a shell.
  $effect(() => {
    if (!strategy || (!strategy.iv_proxy && !strategy.days_to_expiry)) return;
    const g  = _mergedGreeks ?? strategy.aggregate_greeks;
    const ev = _mergedEv;
    untrack(() => {
      flash.update('payoff:ev',    ev);
      flash.update('payoff:delta', g?.delta);
      flash.update('payoff:gamma', g?.gamma);
      flash.update('payoff:theta', g?.theta);
      flash.update('payoff:vega',  g?.vega);
      flash.update('payoff:rho',   g?.rho);
    });
  });

  // Aggregate kv-block — POP, EV, R:R (same shell guard).
  $effect(() => {
    if (!strategy || (!strategy.iv_proxy && !strategy.days_to_expiry)) return;
    const pop    = _mergedPop;
    const ev     = _mergedEv;
    const evPct  = _mergedEvPct;
    const risk   = _mergedRisk ?? strategy.risk;
    untrack(() => {
      flash.update('kv:pop',    pop);
      flash.update('kv:ev',     ev);
      flash.update('kv:ev_pct', evPct);
      flash.update('kv:max_profit', risk?.max_profit);
      flash.update('kv:max_loss',   risk?.max_loss);
    });
  });

  // Legs per-row: Day P&L, P&L, Exp P&L (keyed by account|symbol).
  $effect(() => {
    const candidates = candidatePositions;
    untrack(() => {
      // 2026-09 Commit 5: _legExpPnlLive reads `liveSpot` internally (same
      // untracked-read pattern as the removed local `spot` variable below
      // had before this change — this effect's ONLY tracked dependency
      // stays `candidatePositions`, unchanged reactivity).
      for (const c of candidates) {
        const k = `${c.account ?? ''}|${c.symbol ?? ''}`;
        flash.update(`leg:${k}:day`, positionsDerivedStore.get(c.symbol).day_pnl);
        flash.update(`leg:${k}:pnl`, c.pnl != null ? Number(c.pnl) : null);
        flash.update(`leg:${k}:exp`, _legExpPnlLive(c));
        // Item 6 fix: `leg:${k}:ltp` flash-tracking now comes ONLY from
        // the live-tick handler (tickBus.subscribe below) — the poll
        // write here raced it and could register a spurious reverse
        // flash. Item 4 fix: the separate `leg:${k}:chg` key (fed from
        // positionsDerivedStore's poll-only day-P&L-based chg_pct, a
        // DIFFERENT metric than the cell's own tick-live `_chgPct`
        // display value) is removed entirely — CandidateLegRow's Chg%
        // cell now reuses the `:ltp` key directly (mirrors Snapshot's
        // own Chg%-reuses-`:ltp` pattern), so no separate `:chg` write
        // is needed at all, from poll or live tick.
      }
    });
  });

  // Snapshot TOTAL row.
  $effect(() => {
    const pnl = _snapshotTotalPnl;
    const exp = _snapshotTotalExp;
    const day = _snapshotTotalDay;
    untrack(() => {
      flash.update('total:day', day);
      flash.update('total:pnl', pnl);
      flash.update('total:exp', exp);
    });
  });

  async function loadUnderlyingQuotes() {
    const pairs = untrack(() => _underlyingQuoteKeys);
    if (pairs.length === 0) return;
    debugLog('payoff:bq', 'request', { keys: pairs.map(p => p.quoteKey) });
    try {
      // Delegate to the shared store — batchQuote + publishPulseQuotes +
      // store update happen in one place so NavStrip and this page share
      // the same underlying spot prices without a second network call.
      await _loadUnderlyingSpotsFn(pairs);
      _quoteGeneration++;
      debugLog('payoff:bq', 'result', Object.fromEntries(
        Object.entries(underlyingSpotStore.value).map(([k, v]) => [k, v?.ltp])
      ));
    } catch (_) { /* leave previous values up — chip stays */ }
  }

  /**
   * Accumulate one F&O position into the TOTAL row accumulator.
   * Mutates `t` in place.
   * Returns false when the row should be skipped (wrong source / account / kind).
   *
   * @param {any}    p             - position row
   * @param {string} wantedSource  - 'sim' | 'live'
   * @param {Function} matchAccount
   * @param {object} t             - running totals object
   * @returns {boolean}
   */
  function _accumulateFnOTotal(p, wantedSource, matchAccount, t) {
    if (p.source !== wantedSource) return false;
    if (!matchAccount(p.account)) return false;
    const sym = String(p.symbol || p.tradingsymbol || '').toUpperCase();
    // 2026-09 Commit 9 fix: was a bare `/FUT$|(CE|PE)$/i` regex — matched
    // "ACE" (a real NSE equity) as F&O, the same bug Commit 7 fixed
    // everywhere else via the shared isFOSymbol predicate but missed here.
    if (!isFOSymbol(sym)) return false;
    const qty = Number(p.quantity ?? p.qty) || 0;
    const pnl = Number(p.pnl) || 0;
    // SSOT: baseDayPnlForPosition uses daily_book settlement as base; keeps TOTAL in sync with NavStrip P1.
    const day = baseDayPnlForPosition(p);
    t.qty_fno      += qty;
    t.legs_without++;
    t.pnl_without  += pnl;
    t.day_without  += day;
    return true;
  }

  /** TOTAL row — sums F&O positions only, optionally account-filtered.
   *  2026-09 Commit 9 correction: does NOT match the NavStrip P1 slot
   *  "exactly" as an earlier version of this docstring claimed — verified
   *  by reading PositionStrip.svelte's own P1/P2 computation
   *  (`portfolioAggregates.livePositionsPnl` / `positionsDayPnlStore`):
   *  P1 deliberately sums ALL positions with NO exchange filter (equity
   *  intraday INCLUDED alongside F&O, "matching the MarketPulse positions
   *  TOTAL row" per PositionStrip's own comment) and NO account filter.
   *  This rollup only reconciles with NavStrip P1 when BOTH (a) no account
   *  filter is active here, AND (b) there are no equity-intraday positions
   *  in the book — otherwise this F&O-only, optionally-filtered total is a
   *  DIFFERENT, narrower number by design. */
  const _byUnderlyingTotal = $derived.by(() => {
    const wantedSource = simActive ? 'sim' : 'live';
    const matchAccount = buildAcctMatcher(selectedAccounts);
    const t = { qty_fno: 0, legs_without: 0, pnl_without: 0, day_without: 0 };
    for (const _p of positions) {
      _accumulateFnOTotal(/** @type {any} */ (_p), wantedSource, matchAccount, t);
    }
    return t;
  });

  /** Per-candidate Day P&L — computed per-row using baseDayPnlForPosition
   *  (poll-only — §1, no live-tick delta).
   *
   *  positionsDayPnlStore.byKey[sym] aggregates across ALL accounts
   *  for that symbol. candidatePositions has per-account rows so using
   *  byKey would double-count when two accounts hold the same symbol
   *  (e.g. CRUDEOIL26AUGPE5400 in two accounts → byKey returns 2×).
   *  Fix: apply baseDayPnlForPosition directly using each candidate's own
   *  fields, which is exactly what the store does per-row before aggregating.
   *
   *  Equity/proxy holdings (kind==='eq') are a DIFFERENT case (2026-09
   *  Commit 6): `buildHoldingRowFromBroker` carries no
   *  `realised`/`unrealised`/`prev_settlement_pnl`, so
   *  `baseDayPnlForPosition` on an eq row silently falls back to LIFETIME
   *  `pnl` instead of a real Day P&L (confirmed bug). Reads the store's
   *  own `_storeDayPnl` (threaded onto the row by
   *  `buildPageHoldingRows` — portfolioStore.svelte.js's `_holdTier2`
   *  canonical `(ltp − prev_close) × qty` formula) instead, gated on the
   *  FIELD being present so a residual/synthetic eq-ish row without it
   *  still falls through to the F&O-oriented formula rather than
   *  silently reading `undefined`. */
  const _candDayPnl = (c) => (
    c?.kind === 'eq' && '_storeDayPnl' in c ? c._storeDayPnl : baseDayPnlForPosition(c)
  );

  /** Lookup map: symbol → backend leg analytics (greeks, iv, …) from
   *  the latest strategy response. Lets the Candidates panel show
   *  per-row IV / Δ / Θ / 𝒱 without a second endpoint. */
  const legAnalyticsBySymbol = $derived.by(() => {
    /** @type {Record<string, any>} */
    const out = {};
    if (!strategy?.legs) return out;
    for (const l of strategy.legs) out[l.symbol] = l;
    return out;
  });

  // Distinct underlyings + accounts derived from the loaded positions.
  // Falls back to the major indices when the operator hasn't loaded a
  // book yet so the dropdowns never appear empty.
  const accountChoices = $derived.by(() => {
    const accts = new Set();
    for (const p of positions) {
      if (p.account) accts.add(p.account);
    }
    // Union broker registry so chain picker / leg drops aren't blocked
    // pre-market when positions[] is empty (or holiday / weekend).
    for (const a of realAccounts) {
      if (a) accts.add(a);
    }
    // Use canonical display order (tracked via _derivOrderMap $state so the
    // derived re-fires when fetchBrokerOrder() resolves after cold load).
    return sortAccountsBy(Array.from(accts), _derivOrderMap);
  });
  /** Two roots-with-positions sets so the picker can sort + color them
   *  separately. `_rootsWithOptions` carries underlyings where the
   *  operator holds at least one CE or PE — these are the most
   *  actively-analysed roots (the page is built for option payoff
   *  analysis), so they sort to the top of the picker AND get a
   *  cyan-highlighted label. `_rootsWithFuturesOnly` carries
   *  underlyings where the only open derivative is a future — still
   *  shown without dimming but ranked second. Operator: "in the symbol
   *  dropdown, if options position exists for underlying, color code
   *  the root differently, show them first in default order." */
  // Underlying dropdown narrows to roots with a derivative position
  // in the filtered accounts — picking ZG0790 hides CRUDEOIL when
  // it's only on DH6847. Legs panel applies the same account filter
  // so the analysis stays consistent with the picker scope.
  const _accountAllow = $derived.by(() => {
    if (selectedAccounts.length === 0) return null;
    return new Set(selectedAccounts.map(String));
  });
  const _rootsWithOptions = $derived.by(() => {
    const set = new Set();
    const allow = _accountAllow;
    for (const p of positions) {
      if (allow && !allow.has(String(p.account || ''))) continue;
      if (!/(CE|PE)$/i.test(p.symbol)) continue;
      const u = p.symbol.replace(/\d.*$/, '');
      if (u) set.add(u);
    }
    return set;
  });
  const _rootsWithFuturesOnly = $derived.by(() => {
    const set = new Set();
    const allow = _accountAllow;
    for (const p of positions) {
      if (allow && !allow.has(String(p.account || ''))) continue;
      if (!/FUT$/i.test(p.symbol)) continue;
      const u = p.symbol.replace(/\d.*$/, '');
      if (u && !_rootsWithOptions.has(u)) set.add(u);
    }
    return set;
  });
  const underlyingChoicesFromBook = $derived.by(() => {
    // Order = options-first (sorted), then futures-only (sorted) — both
    // carry derivative positions; the split exists for visual coding +
    // ranking only. Each MCX variant (CRUDEOIL vs CRUDEOILM, GOLD vs
    // GOLDM vs GOLDPETAL vs GOLDTEN vs GOLDGUINEA, etc.) keeps its own
    // entry — they're separately tradable contracts with different
    // lot sizes / tick sizes and need their own payoff chart.
    const opts = [..._rootsWithOptions].sort();
    const futs = [..._rootsWithFuturesOnly].sort();
    return [...opts, ...futs];
  });

  /** F&O-eligible holdings the operator has NO derivative position
   *  in. No longer surfaced as its own picker tier (holdings now feed
   *  the picker's Tier 3 directly). Retained because the auto-check
   *  eq-leg $effect below reads it to decide "did the operator just
   *  pick a hedge stock they hold?" — in which case the matching eq
   *  row is pre-checked so the covered-call / collar payoff shape
   *  reflects the underlying position without an extra click.
   *
   *  Excludes anything already in `underlyingChoicesFromBook` so the
   *  auto-check doesn't fire when the same root also has a real
   *  derivative position (regular flow: eq leg stays default-OFF).
   *  Gated on `instrumentsReady` because getOptionUnderlyingLot
   *  requires the instruments cache. */
  const _hedgeOpportunities = $derived.by(() => {
    if (!instrumentsReady || !_positionsLoaded) return [];
    const have = new Set(underlyingChoicesFromBook);
    const set = new Set();
    for (const h of holdings) {
      const sym = String(h?.symbol || '').toUpperCase();
      if (!sym) continue;
      // (a) Direct hedge — operator holds the literal underlying, and
      //     that underlying has F&O contracts listed at Kite. Same as
      //     the original hedge-opp surface: covered-call analysis on
      //     a stock you hold.
      if (!have.has(sym) && getOptionUnderlyingLot(sym) > 0) set.add(sym);
      // (b) Proxy hedge — operator holds an ETF (GOLDBEES, NIFTYBEES
      //     etc.) whose tracked target has its own F&O book at Kite.
      //     Stage 2 mapping lives in the `hedge_proxies` DB table
      //     edited via /admin/settings. Picking the target from the
      //     dropdown auto-checks the proxy eq leg; the conversion
      //     factor (dynamic/static/beta) + correlation come from the
      //     row. Read proxyTableReady so this derived re-runs when
      //     the async load completes (otherwise the page would
      //     hydrate against an empty cache and never refresh).
      void proxyTableReady;
      for (const t of targetsForProxy(sym)) {
        if (have.has(t)) continue;          // already covered by positions tier
        set.add(t);
      }
    }
    return Array.from(set).sort();
  });

  // Auto-union late-arriving broker accounts into selectedAccounts.
  // Fires whenever accountChoices changes (positions reload or
  // realAccounts refresh). Without this, a Dhan account loaded AFTER
  // the operator's selectedAccounts was restored from sessionStorage
  // would silently filter every Dhan row out of the Candidates panel
  // and the strategy basket — even though Dhan rows are in `positions`
  // and the account dropdown shows the Dhan code in its options. Same
  // bug pattern + same fix shape as MarketPulse's stage (b) seeder.
  // No-op when selectedAccounts is empty (= show all): the operator
  // hasn't curated a subset, so there's nothing to extend.
  $effect(() => {
    const choices = accountChoices;
    if (!choices.length) return;
    const newAccts = choices.filter(a => !_seenAccts.has(a));
    if (newAccts.length === 0) return;
    if (selectedAccounts.length > 0) {
      const cur = new Set(selectedAccounts);
      for (const a of newAccts) cur.add(a);
      selectedAccounts = sortAccountsBy([...cur], _derivOrderMap);
    }
    // Mark every account in choices as seen — "has been offered to
    // the operator in the picker, they had a chance to react." If
    // they're picked into selectedAccounts later, that's the
    // operator's call. Auto-union only fires when an account appears
    // AFTER first being seen — i.e., a genuine late-arrival.
    for (const a of choices) _seenAccts.add(a);
    try {
      if (typeof sessionStorage !== 'undefined') {
        sessionStorage.setItem(
          'opt.seenAccounts', JSON.stringify([..._seenAccts]));
      }
    } catch (_) {}
  });

  /** Display labels for the Underlying picker. MCX commodity roots
   *  (CRUDEOIL / GOLDM / NATURALGAS / …) don't have a tradeable spot —
   *  the operator trades the front-month future. Show that contract's
   *  full symbol (e.g. "CRUDEOIL25JUNFUT") in the dropdown label so the
   *  picker reads as a concrete instrument instead of a placeholder
   *  category name. Indices (NIFTY / BANKNIFTY / FINNIFTY) keep the
   *  bare ticker — that IS the index spot.
   *
   *  Four-tier ordering (dedup — first occurrence wins):
   *    1. Virtual roots with OPTIONS in active positions (cyan 'options')
   *    2. Virtual roots with FUTURES in active positions ('futures')
   *    3. Roots in holdings — extracted from the equity symbol ('holdings')
   *    4. General underlyings — POPULAR_UNDERLYINGS whitelist ('popular')
   *
   *  Tiers 1-3 read from `positions` / `holdings` ($state arrays
   *  initialised to []). Tier 4 is a static hardcoded whitelist. No
   *  gate on `instrumentsReady` — the list is always available
   *  immediately on cold start so the picker + payoff card mount
   *  without waiting for the instruments cache. */
  const underlyingOptionsForPicker = $derived.by(() => {
    const seen = new Set();
    const out = [];
    // Build a position-count map for roots so that roots with more legs
    // surface first within each tier (secondary sort: alphabetical).
    const _rootQtySum = new Map();
    const _allow = _accountAllow;
    for (const p of positions) {
      if (_allow && !_allow.has(String(p.account || ''))) continue;
      const r = p.symbol.replace(/\d.*$/, '');
      if (r) _rootQtySum.set(r, (_rootQtySum.get(r) || 0) + Math.abs(Number(p.qty || 0)));
    }
    // Tier 1 — Options positions on this root. Cyan-highlighted label
    // + 'options' hint chip. Sorted by position count desc, then alpha.
    for (const u of [..._rootsWithOptions].sort((a, b) =>
      (_rootQtySum.get(b) || 0) - (_rootQtySum.get(a) || 0) || a.localeCompare(b))) {
      if (!u || seen.has(u)) continue;
      seen.add(u);
      out.push({ value: u, label: u, hint: 'options', qtySum: _rootQtySum.get(u) || 0 });
    }
    // Tier 2 — Futures positions on this root (no options). Default
    // colour, 'futures' hint chip. Sorted by position count desc, then alpha.
    for (const u of [..._rootsWithFuturesOnly].sort((a, b) =>
      (_rootQtySum.get(b) || 0) - (_rootQtySum.get(a) || 0) || a.localeCompare(b))) {
      if (!u || seen.has(u)) continue;
      seen.add(u);
      out.push({ value: u, label: u, hint: 'futures', qtySum: _rootQtySum.get(u) || 0 });
    }
    // Tier 3 — Roots present in cash-equity holdings. Extract the bare
    // symbol from each holding row (already uppercased in
    // buildHoldingRowFromBroker). Same account filter the positions
    // tiers apply so picking an account narrows this tier too.
    const _holdingsRoots = new Set();
    const allow = _accountAllow;
    for (const h of holdings) {
      if (allow && !allow.has(String(h.account || ''))) continue;
      const sym = String(h?.symbol || '').toUpperCase();
      if (sym) _holdingsRoots.add(sym);
    }
    for (const u of [..._holdingsRoots].sort()) {
      if (!u || seen.has(u)) continue;
      seen.add(u);
      out.push({ value: u, label: u, hint: 'holdings', qtySum: 0 });
    }
    // Tier 4 — Pinned watchlist F&O underlying roots. Comes before regular
    // watchlists so operator-curated pinned symbols surface above ordinary lists.
    // Populated by loadDefaultWatchlist() → _extractFOUnderlyingRoots(pinnedSyms).
    for (const u of _pinnedWatchlistRoots) {
      if (!u || seen.has(u)) continue;
      seen.add(u);
      out.push({ value: u, label: u, hint: 'pinned', qtySum: 0 });
    }
    // Tier 5 — Non-pinned watchlist F&O underlying roots. Populated from
    // regularSyms; appears after pinned watchlist and before popular fallback.
    for (const u of _regularWatchlistRoots) {
      if (!u || seen.has(u)) continue;
      seen.add(u);
      out.push({ value: u, label: u, hint: 'watchlist', qtySum: 0 });
    }
    // Tier 6 — Popular/liquid F&O underlyings (NIFTY, BANKNIFTY,
    // RELIANCE, …). Always emitted — the operator sees the popular
    // list appended below their own book so switching to any liquid
    // symbol is one click, even when they already hold positions.
    // Not gated on instrumentsReady: the list is a static hardcoded
    // whitelist so the picker + payoff card seed immediately on cold
    // start (no positions, no holdings, no instruments cache yet).
    for (const u of POPULAR_UNDERLYINGS) {
      if (!u || seen.has(u)) continue;
      seen.add(u);
      out.push({ value: u, label: u, hint: 'popular', qtySum: 0 });
    }
    // Tier 7 — provisional entry for a cached/URL-restored pick that isn't
    // in POPULAR_UNDERLYINGS and whose real tier (options/futures/holdings)
    // can't be known yet because `positions` hasn't had a confirmed load
    // attempt (`_positionsLoaded`). `positions` is seeded SYNCHRONOUSLY at
    // mount from the global `portfolioStore.positions.rows` (line ~4043),
    // which may already be warm (most visits) or cold (first page of the
    // tab / session, or a TTL lapse) — purely a timing accident unrelated
    // to whether the operator genuinely holds this root. Without this
    // tier, a cold mount makes `underlyingOptionsForPicker` momentarily
    // miss the operator's actual holding (e.g. a less-common MCX GOLD
    // variant not in the static whitelist), which (a) makes the <Select>
    // render its placeholder — "Pick underlying…" — instead of the real
    // symbol (the operator-reported "shows blank" race), and (b) makes the
    // auto-select $effect's own "not in opts → stale, reset" branch treat
    // a perfectly valid pick as stale before positions have even had a
    // chance to confirm it, bouncing the page to NIFTY/opts[0]. Gated
    // strictly on `!_positionsLoaded` — once a real load attempt completes,
    // this tier stops contributing so a GENUINELY stale pick (no longer
    // held, never a real tier-1/2/3 entry) is still correctly treated as
    // stale by that same effect. `qtySum: 0` + a dedicated 'pending' hint
    // (distinct from 'popular') keep it out of both the "best active"
    // computation and the popular-provisional promote logic. See the
    // auto-select $effect's own comment just below for the companion half
    // of this fix.
    if (!_positionsLoaded) {
      const pending = String(selectedUnderlying || '').toUpperCase();
      if (pending && !seen.has(pending)) {
        seen.add(pending);
        out.push({ value: pending, label: pending, hint: 'pending', qtySum: 0 });
      }
    }
    return out;
  });

  // Auto-select the best underlying when the page lands without a
  // cached selection. Reads the first active-position entry from the
  // picker list. Cold-start with no book AND no holdings lands on
  // POPULAR_UNDERLYINGS[0] = 'NIFTY'; when the operator has real
  // positions or holdings, those take precedence. Untracks the
  // selectedUnderlying read so operator-driven changes don't re-trigger
  // the fallback logic.
  //
  // One-time promote (Fix 1): fires once when positions first load and
  // the current provisional selection (watchlist/pinned) has no active
  // qty. _autoSelectDone guards against re-firing on every 5s refresh
  // so the operator can manually pick an inactive underlying (e.g.
  // COPPER for analysis) without being bounced back.
  $effect(() => {
    // Track EVERY upstream source explicitly. The picker's `$derived.by`
    // recomputes when any of these change, but reading only the derived
    // wasn't reliably propagating in production builds — the effect
    // fired once on mount (opts empty) and never re-fired when the
    // stores hydrated. Belt + suspenders: touch each source AND the
    // picker itself so any of them re-firing wakes the effect.
    void positions; void holdings; void _rootsWithOptions; void _rootsWithFuturesOnly;
    void _positionsLoaded; void _pinnedWatchlistRoots; void _regularWatchlistRoots;
    const opts = underlyingOptionsForPicker;
    const cur  = untrack(() => selectedUnderlying);
    // First option with active positions; fallback to opts[0]
    const firstActive = opts.find(o => (o.qtySum || 0) > 0) ?? opts[0];

    // Standard case: nothing selected yet — pick first active (skip popular if positions exist).
    if (!cur) {
      const first = (firstActive ?? opts[0])?.value;
      if (first) untrack(() => { selectedUnderlying = first; });
      return;
    }

    const curInOpts = opts.find(o => o.value === cur);
    // Defensive gate (belt + suspenders on top of Tier 7 above, which
    // already keeps `cur` present in `opts` while `!_positionsLoaded`):
    // never judge a cached/URL-restored pick "stale" before a real
    // `loadPositions()` round-trip has actually completed. Without this,
    // a cold mount (positions not yet confirmed one way or the other)
    // could bounce a genuinely-held underlying to NIFTY/opts[0] on the
    // very first effect flush — the root cause of the intermittent
    // "shows blank" default (2026-11 fix). Once `_positionsLoaded` is
    // true, a pick that's STILL absent from every real tier is genuinely
    // stale and resets as before — covered by Playwright spec
    // derivatives-payoff-default.
    if (!curInOpts && opts[0]?.value && _positionsLoaded) {
      untrack(() => {
        selectedUnderlying = opts[0].value;
        // The pick this flag was protecting just got discarded as stale —
        // clear it so a later genuine promote (branch below / a
        // subsequent late-arriving account's position) isn't blocked.
        _autoSelectDone = false;
      });
      return;
    }

    const curIsPopular = curInOpts?.hint === 'popular';
    const curHasActiveQty = (curInOpts?.qtySum || 0) > 0;
    const bestHasActiveQty = (firstActive?.qtySum || 0) > 0;

    // Promote: popular provisional → any position tier (existing logic, unchanged).
    if (curIsPopular && firstActive?.hint !== 'popular') {
      untrack(() => { selectedUnderlying = firstActive.value; });
      return;
    }

    // One-time promote: fires when positions first load and current is a non-active
    // provisional (watchlist/pinned selected before positions were available).
    // Guard: _autoSelectDone prevents re-firing on every subsequent 5s position refresh
    // so the operator can manually pick an inactive underlying (e.g. COPPER for analysis)
    // without being immediately bounced back to the active one.
    if (!untrack(() => _autoSelectDone) && _positionsLoaded && !curIsPopular && !curHasActiveQty && bestHasActiveQty) {
      untrack(() => {
        _autoSelectDone = true;
        selectedUnderlying = firstActive.value;
      });
    }
  });

  // Auto-check the eq leg when the operator picks a hedge-opportunity
  // underlying (a held stock with no existing derivative position).
  // The intent of picking from that group is clearly "model a covered-
  // call / collar against this stock I hold" — making the eq leg opt-
  // in would force a click that's already implicit in the pick. Eq
  // legs of derivative-position roots stay default-OFF (regular flow).
  $effect(() => {
    void selectedUnderlying;
    untrack(() => {
      const target = selectedUnderlying;
      if (!target) return;
      if (!_hedgeOpportunities.includes(target)) return;
      // Pre-check every matching eq row's key, BUT only when the key
      // is untouched (=== undefined). Respect explicit false — if the
      // operator unchecked the row, switched underlying, and came
      // back, the auto-check shouldn't override their choice.
      // candidatePositions may not have materialised on first pick
      // (holdings still loading), so we seed against every account
      // that holds this root — operator's holdings list is the
      // source of truth.
      const next = { ...enabledSymbols };
      let touched = false;
      // Direct hedge — operator holds the literal underlying.
      for (const h of holdings) {
        if (String(h?.symbol || '').toUpperCase() !== target.toUpperCase()) continue;
        const key = `${h.account || ''}|${target.toUpperCase()}`;
        if (next[key] === undefined) {
          next[key] = true;
          touched = true;
          _persistEqMemory({ account: h.account, symbol: target.toUpperCase() }, true);
        }
      }
      // Proxy hedge — operator holds an ETF (GOLDBEES → GOLD etc.).
      // Same opt-in semantics — the pick is the consent, the key is
      // by the proxy's actual symbol so the operator can selectively
      // un-check it without losing the memory for OTHER targets the
      // same proxy hedges.
      const _allowed = new Set(proxiesForTarget(target));
      if (_allowed.size) {
        for (const h of holdings) {
          const psym = String(h?.symbol || '').toUpperCase();
          if (!_allowed.has(psym)) continue;
          const key = `${h.account || ''}|${psym}`;
          if (next[key] === undefined) {
            next[key] = true;
            touched = true;
            _persistEqMemory({ account: h.account, symbol: psym }, true);
          }
        }
      }
      if (touched) enabledSymbols = next;
    });
  });

  // Clear strategy IMMEDIATELY on underlying change. Operator:
  // "for a brief moment, the payoff showed wrong info for spot
  // price and making payoff chart invalid". The loadStrategy
  // underlying-mismatch check inside the function already clears
  // strategy when it detects a switch — BUT the loadStrategy
  // $effect runs AFTER legs is recomputed, which happens AFTER
  // candidatePositions re-derives off selectedUnderlying. During
  // those few frames the OLD strategy (with old spot, old anchor,
  // old payoff curve) is still on screen, briefly mismatched
  // against the new underlying label. Clearing here flips the
  // chart to its loading/empty state on the SAME frame as the
  // underlying change — no transient flash of wrong-spot.
  let _lastUnderlyingForChart = $state('');
  $effect(() => {
    const u = selectedUnderlying;
    untrack(() => {
      // Do NOT null out `strategy` on underlying change — the next
      // successful loadStrategy() overwrites atomically. Blanking here
      // caused the payoff card to unmount + remount on every pick,
      // which the operator flagged as "disappearing payoff chart."
      // The brief visual mismatch (old spot marker on new-labeled card)
      // is far less disruptive than the full-card unmount.
      _lastUnderlyingForChart = u;
    });
  });

  // Immediately trigger strategy analytics whenever the operator picks
  // a different underlying. Without this, loadStrategy() only fires on
  // the 5 s marketAwareInterval tick — so switching symbols causes up
  // to 5 s of the wrong underlying's payoff being shown.
  // `untrack` prevents candidatePositions / legs reads inside
  // loadStrategy from adding reactive deps to this effect (they belong
  // to the deriveds, not this trigger).
  $effect(() => {
    void selectedUnderlying;
    untrack(() => { try { loadStrategy({ clear: true }); } catch (_) {} });
  });

  /** Distinct expiries (YYYY-MM-DD) the operator has positions /
   *  drafts on for the chosen underlying. Operator: "expiry should
   *  show only the expiry day values dropdown present in the
   *  positions." Reverted from the full-universe instruments-cache
   *  scan back to a book-only derivation so the picker reads as
   *  "what's actually in scope right now" rather than every listed
   *  contract Kite knows about. Drafts contribute too. */
  const expiryChoicesForUnderlying = $derived.by(() => {
    // Fix 3 (audit): `instrumentsReady` is a plain $state flag flipped
    // once after the FIRST successful load (line ~4997-ish) — it never
    // flips back, so it's a one-shot boolean, not a change signal. This
    // derived calls getInstrument() internally without otherwise
    // depending on anything that changes when the instruments cache is
    // refreshed/replaced later (deploy, manual reload-cache action), so a
    // cold/direct page load can freeze on empty/null instrument data the
    // first time it runs and never re-evaluate once the cache actually
    // populates. Read `$instrumentsCacheVersion` (bumped on every load,
    // not just the first) so Svelte tracks it as a real dependency —
    // same pattern as MarketPulse.svelte / OptionChainTab.svelte / etc.
    /* eslint-disable-next-line @typescript-eslint/no-unused-expressions */
    $instrumentsCacheVersion;
    if (!instrumentsReady || !selectedUnderlying) return [];
    const target = selectedUnderlying.toUpperCase();
    // Strip _NEXT suffix before building the prefix regex — a URL-restored
    // underlying like "CRUDEOIL_NEXT" must still match instrument symbols
    // that start with the bare root "CRUDEOIL".
    const base = target.replace(/_NEXT$/i, '');
    const prefixRe = new RegExp(`^${base}\\d`, 'i');
    const set = new Set();
    const consider = /** @param {string} sym */ (sym) => {
      const upper = String(sym || '').toUpperCase();
      if (!upper || !prefixRe.test(upper)) return;
      const inst = getInstrument(upper);
      if (inst?.x) set.add(inst.x);
    };
    for (const p of positions)  consider(p.symbol);
    for (const d of _allDrafts) consider(d.symbol);
    return Array.from(set).sort();
  });

  /** Drop any selected expiries that have disappeared from the list
   *  (e.g. after switching underlying). Empty = all — no auto-pick. */
  $effect(() => {
    void selectedUnderlying;
    untrack(() => {
      const list = expiryChoicesForUnderlying;
      if (!list.length) {
        if (selectedExpiries.length) selectedExpiries = [];
        return;
      }
      const still = selectedExpiries.filter(e => list.includes(e));
      if (still.length !== selectedExpiries.length) selectedExpiries = still;
    });
  });

  // Fix 1 (position_filled optimistic apply): provisional (~) entries
  // whose (symbol, account) has NO matching real F&O position row yet —
  // mirrors MarketPulse's own dedup in `scopedPositions`
  // (MarketPulse.svelte ~2975-2990). A provisional row exists to show a
  // NEW leg immediately, before the broker book has caught up; once ANY
  // real row already exists for that key (even at its stale pre-fill
  // qty), the provisional entry would otherwise double-count alongside
  // it until the next poll / `positions_refreshed` event clears the
  // whole provisional map (see the WS handler below). Suppressing it
  // here avoids that transient double-count without needing to merge a
  // delta into the real row's own qty.
  const _provisionalForCandidates = $derived.by(() => {
    const raw = getProvisionalPositions();
    if (raw.size === 0) return raw;
    const realKeys = new Set(
      positions.map(p => `${String(p.symbol || '').toUpperCase()}|${p.account}`)
    );
    let filtered = null;
    for (const [key, entry] of raw) {
      const rk = `${String(entry.tradingsymbol || '').toUpperCase()}|${entry.account}`;
      if (realKeys.has(rk)) {
        if (!filtered) filtered = new Map(raw);
        filtered.delete(key);
      }
    }
    return filtered ?? raw;
  });

  // Candidate positions matching the filter. Live + sim positions on
  // the chosen underlying held in one of the chosen accounts, plus all
  // drafts whose symbol matches the underlying prefix. Source is a
  // per-row property (badge in the panel), not a mode-level filter.
  // Three sources appear in order: real → provisional (~) → draft store (D).
  /** @type {{symbol:string,account:string,qty:number,opening_qty?:number,avg_cost:number|null,ltp:number|null,prev_close?:number|null,pnl?:number,realised?:number,unrealised?:number,day_change_val?:number,underlying_ltp?:number,source:string,kind:string,exchange?:string,draftId?:number,draft_account?:string,_expiryStatus?:string,proxy_for?:string,proxy_kind?:string,_provisional?:boolean,_draft_store?:boolean,_expired?:boolean,_expiredFrozen?:boolean}[]} */
  const candidatePositions = $derived.by(() => {
    if (!selectedUnderlying) return [];
    void instrumentsReady;  // re-derive when instruments cache warms (cold start drops MCX open positions)
    void proxyTableReady;   // re-derive when the proxy table loads
    // Reading the store Maps here registers reactive dependencies —
    // getProvisionalPositions() and getDraftPositions() return $state Maps
    // that are replaced on every applyFill / addDraftPosition call,
    // so this derived re-runs automatically on each mutation.
    return buildCandidatePositions({
      positions,
      holdings,
      drafts: _allDrafts,
      target:               selectedUnderlying.toUpperCase(),
      selectedExpiries,
      selectedAccounts,
      simActive,
      proxiesForTarget,
      getInstrument,
      hasFNO,
      provisionalPositions: _provisionalForCandidates,
      draftStorePositions:  getDraftPositions(),
    });
  });

  // ── Payoff clip (Payoff card's "Download" action, POST
  // /api/derivatives/payoff-clip — server-rendered MP4 of this
  // underlying's real position-change history, across every account
  // that holds a leg of it) ──────────────────────────────────────────
  //
  // The SAME underlying's option positions can genuinely be held across
  // two or more accounts at once — that is the normal case, not an
  // error — so the backend now accepts a non-empty `accounts: string[]`
  // and renders ONE clip combining every relevant account's legs.
  // Resolution:
  //   1. The page's own account filter (`selectedAccounts`) has one or
  //      more accounts explicitly chosen → use exactly that list.
  //   2. Otherwise (filter left at "All accounts") → derive the set of
  //      accounts from `candidatePositions` (already filtered to the
  //      current underlying + the account filter) — every distinct
  //      account that holds a leg of this underlying.
  // The only remaining "nothing to render" guard is an EMPTY result
  // (nothing holds this underlying at all) — there is no longer a
  // blocking "ambiguous" case, since 2+ accounts is exactly what this
  // feature is for.
  const _payoffClipAccounts = $derived.by(() => {
    if (selectedAccounts.length > 0) return [...new Set(selectedAccounts.map(String))];
    const accts = new Set();
    for (const c of candidatePositions) {
      if (c.account) accts.add(String(c.account));
    }
    return [...accts];
  });

  // Visible only for a real (non-anonymous) session with the
  // `view_derivatives` capability — the route itself always 401s an
  // anonymous/demo caller (strict jwt_guard, no demo fallback unlike
  // the read-only options/derivatives analytics routes) and 403s any
  // role outside designated/trader/risk, so a button that reached
  // either of those for one of those roles would be a guaranteed-
  // failure click. `$authStore.user` (not `$isDemo`) is the check —
  // same convention `activity/+page.svelte` / `(algo)/+layout.svelte`
  // already use for "is this a real logged-in session", and it is
  // correct on dev too (where the anonymous bootstrap role defaults to
  // 'partner', not 'demo' — `$isDemo` alone would miss that case).
  const _payoffClipVisible = $derived(!!$authStore.user && $has('view_derivatives'));

  let _payoffClipBusy = $state(false);

  async function _downloadPayoffClip() {
    if (_payoffClipBusy || !selectedUnderlying) return;
    const accounts = _payoffClipAccounts;
    if (!accounts.length) {
      toast.error('No positions found for this underlying.');
      return;
    }
    _payoffClipBusy = true;
    const _toastId = toast.info('Rendering payoff clip…', { timeoutMs: 0 });
    try {
      const { blob, filename } = await fetchPayoffClip({
        underlying: selectedUnderlying.toUpperCase(),
        accounts,
      });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      // Deferred revoke (not synchronous) — Safari can abort the
      // download if the blob URL is revoked before the browser's own
      // save-dialog hand-off finishes.
      setTimeout(() => URL.revokeObjectURL(url), 60_000);
      toast.success(`Payoff clip downloaded — ${selectedUnderlying.toUpperCase()}`);
    } catch (e) {
      // fetchPayoffClip() already resolves a distinct, specific message
      // per status (401 session-expired+redirect / 403 not authorised /
      // 404 no history / 422 names the frame cap / 500 render failure /
      // network timeout) — show it verbatim, never a generic fallback.
      toast.error(e?.fullMessage || e?.message || 'Clip generation failed.');
    } finally {
      toast.dismiss(_toastId);
      _payoffClipBusy = false;
    }
  }

  /** Count of opt/fut/eq rows that would have matched the underlying +
   *  expiry filter but are hidden by the account filter. Surfaces a
   *  hint chip so the operator knows the payoff is a partial view —
   *  the silent-hide bug the line 1066 comment block used to describe. */
  const hiddenByAccount = $derived.by(() => {
    if (!selectedAccounts.length || !selectedUnderlying) return { rows: 0, accts: 0 };
    const target       = selectedUnderlying.toUpperCase();
    const prefixRe     = new RegExp(`^${target}\\d`, 'i');
    const wantedSource = simActive ? 'sim' : 'live';
    const inFilter     = buildAcctMatcher(selectedAccounts);
    const inExpiry     = buildExpiryMatcher(selectedExpiries, getInstrument);
    const accts = new Set();
    let rows = 0;
    for (const p of positions) {
      if (p.source !== wantedSource) continue;
      const sym = p.symbol;
      if (!prefixRe.test(sym)) continue;
      if (!isFOSymbol(sym)) continue;
      if (!inExpiry(sym)) continue;
      if (inFilter(p.account)) continue;
      rows++; accts.add(String(p.account || ''));
    }
    const proxies = new Set(proxiesForTarget(target));
    for (const h of holdings) {
      const sym = String(h.symbol || '').toUpperCase();
      if (sym !== target && !proxies.has(sym)) continue;
      if (inFilter(h.account)) continue;
      rows++; accts.add(String(h.account || ''));
    }
    return { rows, accts: accts.size };
  });

  // Sum of broker P&L across CHECKED candidates only. The chart's
  // payoff curve is built from `legs` (also filtered by enabled
  // checkboxes), so the alignment target must use the same subset.
  // Earlier this summed every candidate — unchecking a leg dropped
  // it from the curve but kept it in the offset, so the chart's
  // TDAY didn't change visually. Now they stay in lock-step.
  // candidatePositions already enforces the expiry filter, so every
  // aggregate over it stays scoped to the selected expiry by
  // construction. P&L (realised + unrealised) from other expiries
  // is excluded at the candidate level — no per-aggregate re-gate
  // needed.
  const candidatesActualPnl = $derived.by(() => {
    let s = 0;
    for (const c of candidatePositions) {
      if (!_isLegEnabled(c)) continue;
      // Holdings toggle gate — when OFF, eq legs are excluded from
      // the chart everywhere else (`_equityLegs` returns [],
      // `displayedCandidates` filters them out). The chart offset
      // anchor MUST match that scope or the curve gets vertically
      // shifted by the broker P&L of holdings the chart isn't
      // actually showing.
      if (!_includeHoldings && c.kind === 'eq') continue;
      // 2026-09 audit fix (Defect 1/2 follow-up) — same three-way rule
      // used at the other three `_expired` sites below, applied here too
      // (an earlier draft of this fix used `Number(c.pnl||0)`
      // unconditionally for every leg here, which is inconsistent with
      // the other 3 sites' exclusion of an unresolvable-but-NOT-
      // confidently-expired leg — BFO/cold-start — and diverges from
      // Dhan/Groww where raw `pnl` isn't reliably realised+unrealised):
      //   `_expiredFrozen` → expiredLegFrozenPnl(c) (frozen basis)
      //   `_expired` (but not `_expiredFrozen`) → excluded (pre-session
      //     D4(a) behaviour — the curve/offset don't represent it, and
      //     the store won't tag it expired either, so excluding it here
      //     too keeps this surface and the other 3 sites/the store in
      //     agreement)
      //   otherwise → unchanged existing behaviour
      if (c._expiredFrozen) {
        s += expiredLegFrozenPnl(c);
      } else if (c._expired) {
        continue;
      } else {
        s += Number(c.pnl || 0);
      }
    }
    return s;
  });

  // 250ms-throttled SSE-tick mirror. liveSpot + candidatesDayPnl read
  // it as their only tracked dep (the getSnapshot calls inside them
  // are wrapped in untrack), so they re-derive at 4Hz max regardless
  // of burst rate — same pattern PositionStrip uses to keep the main
  // thread free for click handlers. Without this, getSnapshot reads
  // inside $derived.by registered per-symbol SvelteMap deps and
  // re-derived at full SSE rate (~100 ticks/sec), saturating the
  // scheduler.
  let _throttledTick = $state(0);
  /** @type {ReturnType<typeof setTimeout> | null} */
  let _tickThrottleTimer = null;
  /** @type {(() => void) | null} */
  let _tickThrottleUnsub = null;
  /** @type {(() => void) | null} */
  let _derivTickUnsub = null;
  onMount(() => {
    _tickThrottleUnsub = symbolTickCount.subscribe(() => {
      if (_tickThrottleTimer) return;
      _tickThrottleTimer = setTimeout(() => {
        _throttledTick++;
        _tickThrottleTimer = null;
      }, 250);
    });

    // Tick-bus subscription — re-arms flash.update for Spot LTP and per-leg
    // LTP cells on every SSE tick, eliminating the 30 s poll-diff lag.
    // The underlying-quotes $effect already calls flash.update(`${root}:ltp`, q?.ltp)
    // on every batch-quote poll; this runs the same call immediately on each SSE tick
    // so the Spot cell flashes within 250 ms of the real market move.
    _derivTickUnsub = tickBus.subscribe(({ sym }) => {
      const root = sym.toUpperCase();

      // 1. Spot (by-underlying) LTP cell — re-arm if this sym is a tracked underlying.
      if (root in _underlyingQuotes) {
        const snap = getSnapshot(root);
        if (snap?.ltp != null) {
          flash.update(`${root}:ltp`, Number(snap.ltp));
          // Write through the shared store so NavStrip (getUnderlyingSpot)
          // sees per-tick patches, not just 30s poll refreshes.
          patchUnderlyingSpot(root, snap.ltp);
        }
      }

      // Anchor contract tick — no longer flashes the Snapshot card's LTP
      // cell (removed, secondary-defect fix): that cell displays the
      // FRONT-MONTH price (Option B), so feeding it anchor-contract flash
      // events under the same `${root}:ltp` key corrupted
      // createTickFlash's per-key baseline whenever anchor ≠ front-month
      // (alternating anchor/front-month values registered as large
      // spurious deltas, flipping the flash direction every tick). The
      // Payoff overlay's own marker flash (`OptionsPayoff.svelte`'s
      // internal `_spotFlash`) already reacts independently to its own
      // `spot` prop (`payoffSpot`, anchor-aware) — no bridging needed
      // here. debugLog kept for diagnostics.
      const _anchor = String(strategy?.spot_anchor_contract || '').toUpperCase();
      const _stratUnd = String(strategy?.underlying || '').toUpperCase();
      if (_anchor && root === _anchor && _stratUnd && _stratUnd in _underlyingQuotes) {
        const _as = getSnapshot(root);
        if (_as?.ltp != null) {
          debugLog('payoff:anchor', 'tick', { root, stratUnd: _stratUnd, ltp: Number(_as.ltp) });
        }
      }

      // Path 3: resolved quoteKey tradingsymbol — covers MCX when spot_anchor_contract is null.
      // Fires whenever Path 1 (direct root key) missed this sym. NOTE: no longer
      // excludes root === _anchor — in the common case the strategy's anchor
      // contract IS the front-month contract (same tradingsymbol), and with
      // Path 2's store-patch removed above, this is now the ONLY path that
      // patches the store for that tick. Excluding it here would silently
      // drop the store patch back to poll-rate (~30s) for every root whose
      // anchor happens to equal its front-month contract — the common case.
      // When anchor is a genuine far-month contract (≠ front-month), this
      // loop simply finds no matching _underlyingQuoteKeys entry for it, so
      // no double-patch / race is reintroduced.
      if (!(root in _underlyingQuotes)) {
        for (const { root: und, quoteKey } of _underlyingQuoteKeys) {
          const _ts = quoteKey.includes(':') ? quoteKey.split(':')[1].toUpperCase() : '';
          if (_ts === root && und in _underlyingQuotes) {
            const _ps = getSnapshot(root);
            if (_ps?.ltp != null) {
              flash.update(`${und}:ltp`, Number(_ps.ltp));
              patchUnderlyingSpot(und, _ps.ltp);
            }
            break;
          }
        }
      }

      // 2. CandidateLegRow LTP cells — re-arm for each leg whose symbol matches.
      // Item 5 fix: skip closed (qty=0) legs — CandidateLegRow.svelte's own
      // `isClosed` freeze (Number(c.qty || 0) === 0) already stops the
      // displayed price from moving for these rows, so flashing them here
      // was visually inconsistent with the frozen price.
      // Item 4 fix: no separate `leg:${k}:chg` write — Chg% reuses the
      // `:ltp` key (see poll-effect comment above for rationale).
      for (const c of candidatePositions) {
        if (Number(c.qty || 0) === 0) continue;
        if ((c.symbol ?? '').toUpperCase() === root) {
          const k = `${c.account ?? ''}|${c.symbol ?? ''}`;
          const snap = getSnapshot(root);
          if (snap?.ltp != null) {
            flash.update(`leg:${k}:ltp`, Number(snap.ltp));
          }
        }
      }
    });
  });
  onDestroy(() => {
    if (_tickThrottleTimer) clearTimeout(_tickThrottleTimer);
    _tickThrottleUnsub?.();
    _derivTickUnsub?.();
  });

  // Sum of day_change_val across enabled candidates. Surfaced as the
  // DAY row in the OptionsPayoff overlay so the operator can reconcile
  // it with the PositionStrip's P∆ chip (= sum of day_change_val
  // across the ENTIRE position book). Subset relationship: if every
  // position in the strip belongs to the chart's underlying AND every
  // candidate is enabled, DAY equals the strip's P∆ exactly. Useful
  // for "is my chart showing what the strip says?" sanity checks.
  // Live underlying spot for the payoff chart. server-side `strategy.spot`
  // is a per-poll snapshot; overriding with the SSE-tick LTP from
  // symbolStore makes the SPOT row + TDAY / EXP / spot vertical line +
  // curveAtSpot interpolation all track the underlying live. Prefer
  // strategy.spot_anchor_contract (the actual quote symbol — for MCX
  // commodity options the "spot" anchor is the front-month future), fall
  // back to strategy.underlying, fall back to the server value.

  // liveSpot — spot price for the payoff diagram and Greeks.
  //
  // 2026-09 Commit 4 (single spot resolver): the old Tier 2
  // (_activeQuoteLtp) and Tier 3b (bare strategy-underlying liveSnap) are
  // REMOVED — _undLive's Tier 1 now folds in the exact same batchQuote-
  // cache fallback getUnderlyingSpot()/_activeQuoteLtp read (see _undLive's
  // own comment above), and getUnderlyingSpot's chain already checks both
  // the resolved-tradingsymbol tick AND the bare-root tick, superseding
  // 3b. Precondition verified before removing: loadUnderlyingQuotes() (the
  // call that fills the batchQuote-cache tier) runs immediately after
  // positions land on cold start (loadPositions()) AND again explicitly
  // for _clientPayoffStub's cold-start seed — the quote tier is not empty
  // by the time this derived is first read in practice.
  //
  // Tier 3a (anchor-contract SSE tick) is KEPT — it is a genuinely
  // different contract than _undLive's front-month resolution for MCX
  // options (the strategy's own matching-expiry future), not something
  // _undLive's per-root fallback can produce.
  //
  // Tiers (SSOT: same sources as snapshot rows so overlay and table stay in sync):
  //   1  — _undLive[selectedUnderlying]?.ltp  (live tick OR batchQuote-cache fallback, resolved tradingsymbol)
  //   2  — strategy anchor contract SSE tick (cold-start fallback for MCX options, when store not yet populated)
  const liveSpot = $derived.by(() => {
    // Tier 1: per-root map — exact same derivation as snapshot rows (_undLive[g.underlying])
    const _selLtp = _undLive[selectedUnderlying]?.ltp;
    if (_selLtp > 0) {
      untrack(() => debugLog('payoff:spot', 'resolved', { tier: '1-undLive', value: _selLtp }));
      return _selLtp;
    }

    // Tier 2: strategy anchor contract SSE tick — cold-start only, before _undLive is warm
    const stratUnd = String(strategy?.underlying || '').toUpperCase();
    if (stratUnd && stratUnd === selectedUnderlying) {
      const anchor = String(strategy?.spot_anchor_contract || '').toUpperCase();
      if (anchor) {
        const v = liveSnap(anchor)?.ltp;
        if (v > 0) {
          untrack(() => debugLog('payoff:spot', 'resolved', { tier: '2-anchor', anchor, value: v }));
          return v;
        }
      }
    }

    untrack(() => debugLog('payoff:spot', 'unresolved', { selectedUnderlying }));
    return undefined;
  });

  // payoffSpot — spot price specifically for the Payoff overlay's marker.
  // Operator decision: the payoff curve prices against the strategy's
  // actual ANCHOR contract, not front-month — chartTheoreticalAtSpot,
  // _mergedEv, _mergedPop and chainSpot all already read `strategy.spot`
  // (the backend's anchor-contract resolution, reliable since the
  // cold-start override fix above), so the marker must track the same
  // contract or it won't sit where the curve says it should. A contango
  // MCX far-month strategy would otherwise show the marker at the
  // front-month price while the curve is priced on the anchor.
  const payoffSpot = $derived.by(() => {
    const stratUnd = String(strategy?.underlying || '').toUpperCase();
    if (stratUnd && stratUnd === selectedUnderlying) {
      // Tier 1: live tick on the exact anchor contract (MCX/CDS — the
      // strategy's own matching-expiry future).
      const anchor = String(strategy?.spot_anchor_contract || '').toUpperCase();
      if (anchor) {
        // Tier 1+2 extracted (2026-12-01, operator: "whatever you show in
        // payoff layover for underlying price, show it in position legs
        // of derivatives too and snapshot and other places... consistent
        // across") into resolveAnchorContractSpot — the SAME shared
        // tier-chain the Legs anchor row / Snapshot grid / NavStrip / Pulse
        // now call via resolveUnderlyingSpotTriple/computeRootSpotCache, so
        // every surface prices an anchor contract through IDENTICAL logic.
        // Pure refactor: behaviour here is byte-for-byte unchanged from the
        // inline tier1(liveSnap)+tier2(strategy.spot) this replaces.
        const v = resolveAnchorContractSpot(anchor, strategy?.spot, (s) => liveSnap(s)?.ltp);
        if (v != null) return v;
      } else {
        // Tier 1b (C2 fix): NSE underlyings have no anchor future — the
        // backend prices strategy.spot off the cash/index ticker
        // (underlying_ltp_key: NIFTY→"NIFTY 50", stock→"NSE:<sym>"), the
        // exact same ticker `resolveUnderlyingTradingsymbol` resolves to
        // for an index/stock root (verified: both map to the SAME cash
        // ticker, not a future — the b1b946a8 basis-mismatch class does
        // NOT apply here). Reuse liveSpot's own Tier-1 lookup (`_undLive`,
        // same live-tick source, same resolved symbol) instead of
        // falling straight to the 5s-refetch-stepped strategy.spot below
        // — without this the overlay LTP/CHG% "stepped" once per 5s
        // refetch instead of ticking live like the rest of the page.
        const _selLtp = _undLive[selectedUnderlying]?.ltp;
        if (_selLtp > 0) return _selLtp;
        // Tier 2 (no-anchor fallthrough): backend's own resolved value for
        // this strategy — already anchor-priced
        // (backend/api/routes/options.py:_resolve_spot). Reached only when
        // Tier 1b has no live tick yet (cold store). Kept inline (not
        // routed through resolveAnchorContractSpot) since there's no
        // anchor symbol to try here — see that function's own docstring.
        const s = Number(strategy?.spot || 0);
        if (s > 0) return s;
      }
    }
    // Tier 3: no strategy loaded yet for this underlying (cold start) —
    // fall back to front-month so the marker isn't blank.
    return liveSpot;
  });

  // Per-underlying live {ltp, close} map for the by-underlying Snapshot
  // table AND the Payoff overlay's spot resolver (liveSpot Tier 1) — one
  // shared source so Snapshot's LTP / Chg% / P.Close trio and the Payoff
  // overlay's spot marker never diverge (secondary-defect fix: Snapshot's
  // own row used to read LTP from one source and Chg%/P.Close from
  // another).
  //
  // Iterates _underlyingQuoteKeys (NOT _byUnderlyingTotals) so a
  // freshly-selected root with zero open F&O positions/holdings (e.g.
  // GOLDM) still populates — _byUnderlyingTotals only contains roots with
  // book activity, but _underlyingQuoteKeys always includes
  // selectedUnderlying too (see its own comment).
  //
  // Each entry resolves via liveSnap (SSE tick, same SSOT as before) on
  // the DISPLAY tradingsymbol — `resolveDisplayUnderlyingTs()`.
  //
  // *Amended 2026-12-01 — reversal of the prior "always front-month"
  // decision.* This comment used to say "operator-confirmed: always
  // front-month, never the strategy's pricing anchor when they differ".
  // That was itself the bug: front-month is a real but WRONG contract for
  // GOLD/GOLDM/SILVER/SILVERM, whose futures trade on a wider cycle than
  // their options. Per the later operator instruction ("whatever you show
  // in payoff layover for underlying price, show it in position legs of
  // derivatives too and snapshot and other places... consistent across"),
  // a HELD underlying now resolves to its real `underlying_anchor_contract`
  // (via `resolveDisplayUnderlyingTs`, falling back to front-month only
  // when unheld) — the SAME resolution boundary underlyingSpotStore's
  // getUnderlyingSpot() (NavStrip/Pulse, via portfolioStore's
  // computeRootSpotCache) now uses, so Snapshot / Payoff / Legs anchor /
  // NavStrip / Pulse all track the same contract for a held underlying.
  const _undLive = $derived.by(() => {
    // Gap B (Commit 4, mirrors _clientPayoffStub's own Gap B): always
    // track _quoteGeneration so a batchQuote landing (loadUnderlyingQuotes)
    // re-derives this map even when no live tick arrives for a root in the
    // meantime — without this, a cold-start root with no SSE tick yet
    // would stay permanently absent from `m` even after its batchQuote
    // value lands, until some UNRELATED tick happened to touch this derived.
    void _quoteGeneration;
    const m = /** @type {Record<string, {ltp: number, close: number|null}>} */ ({});
    const _combinedRows = /** @type {any[]} */ ([...positions, ...holdings]);
    for (const { root } of _underlyingQuoteKeys) {
      const frontMonthTs = resolveUnderlyingTradingsymbol(root, findNearestFuture);
      const ts = resolveDisplayUnderlyingTs(root, _combinedRows, decomposeSymbol, findNearestFuture);
      const snap = liveSnap(ts);
      const v = snap?.ltp;
      if (v > 0) {
        const c = snap?.close;
        m[root] = { ltp: v, close: c > 0 ? c : null };
        continue;
      }
      // No live tick on the resolved symbol. When `ts` is a REAL anchor
      // (differs from the naive front-month symbol), try the held row's
      // own poll-frozen, already-anchor-priced `underlying_ltp` BEFORE the
      // front-month batchQuote-cache fallback below — using that cache
      // here would silently reintroduce the exact front-month-vs-anchor
      // mismatch this fix exists to close (see pickUnderlyingSpot's own
      // docstring for the identical rule on the NavStrip/Pulse side).
      if (ts !== frontMonthTs) {
        const heldRow = _combinedRows.find((r) => {
          const sym = String(r?.tradingsymbol || r?.symbol || '').toUpperCase();
          if (!sym || !r?.underlying_anchor_contract) return false;
          return String(decomposeSymbol(sym)?.root || '').toUpperCase() === root;
        });
        const heldLtp = Number(heldRow?.underlying_ltp);
        if (heldLtp > 0) {
          m[root] = { ltp: heldLtp, close: null };
          continue;
        }
        // Held underlying_ltp unusable too (rare) — fall through to the
        // front-month cold-start tier below as an absolute last resort
        // (something real beats blank) rather than leaving this root
        // missing from `m`.
      }
      {
        // Cold-start fallback (2026-09 Commit 4, single spot resolver):
        // fold in the SAME tier-3 (batchQuote cache) getUnderlyingSpot()
        // falls back to, instead of omitting the root entirely until the
        // first live tick lands — this closes the exact "9 independent
        // spot chains disagree on cold start" divergence between _undLive
        // and getUnderlyingSpot (portfolioStore's own root-spot cache,
        // NavStrip) the plan describes.
        //
        // Post-ship audit fix (D1): `close` must ALSO be filled from the
        // batchQuote cache here, not left null. Every downstream consumer
        // of this map (Snapshot row, CSV export) uses a `_live ? _live.close
        // : (_q ? _q.prev_close : null)` pattern that branches on whether
        // `m[root]` EXISTS at all, not on whether `.close` itself is
        // usable — leaving `close: null` here made `_live` truthy while
        // `.close` stayed null, permanently blocking those consumers from
        // ever reaching their OWN `_q.prev_close` fallback for any root
        // with no live tick yet (e.g. an options-only NIFTY/BANKNIFTY root,
        // especially during closed hours) — P.Close/Chg% showed "—"
        // instead of the batchQuote-cached value, violating the market-
        // close-snapshot "never blank" rule. Fixing it AT THE SOURCE here
        // (rather than patching each downstream truthy-check individually)
        // means every consumer of `_undLive` gets a correct, non-null
        // `close` whenever the batchQuote cache has one, cold-tick or not.
        const cached = untrack(() => getUnderlyingSpot(root));
        if (cached > 0) {
          const cachedClose = untrack(() => _underlyingQuotes[root]?.prev_close);
          m[root] = buildUndLiveFallbackEntry(cached, cachedClose);
        }
      }
    }
    return m;
  });

  // True for the WHOLE fetch duration between selectedUnderlying changing
  // and the new strategy analytics response landing — NOT "one render
  // frame" as an earlier version of this comment claimed (verified: the
  // window lasts as long as fetchStrategyAnalytics() takes, easily
  // multiple render frames on a slow connection; B3's audit traced the
  // ACTUAL one-frame-per-tick symptom to `_clientPayoffStub` rebuilding
  // on every 250ms tick while this stays true, not to this flag itself
  // being short-lived). liveSpot/payoffSpot recompute immediately (read
  // live ticks) while strategy still holds the old symbol's data — this
  // derived detects that stale window. Every strategy-derived overlay
  // prop routes through `payoffDisplay` (see below), which uses this
  // flag plus a last-good-per-root cache so the overlay switches
  // atomically instead of leaking the old root's data prop-by-prop.
  const _strategyStale = $derived(
    !!strategy &&
    String(strategy.underlying || '').toUpperCase() !== selectedUnderlying.toUpperCase()
  );

  // The anchor future's OWN expiry (for the "rolls in N days" chip) — NOT
  // strategy.expiry, which is the OPTIONS' expiry and can differ from the
  // anchor contract's own roll date (e.g. a monthly option chain priced
  // off a quarterly MCX future). Falls back to strategy.expiry only when
  // the instrument cache can't resolve the anchor (cold cache) so the
  // chip never goes blank.
  const _spotAnchorExpiryISO = $derived.by(() => {
    // Fix 3 (audit) — see expiryChoicesForUnderlying's own comment above:
    // this derived also calls getInstrument() internally without any
    // other dependency that changes when the instruments cache
    // (re)populates, so it can freeze on a cold cache's null lookup.
    /* eslint-disable-next-line @typescript-eslint/no-unused-expressions */
    $instrumentsCacheVersion;
    const anchor = String(strategy?.spot_anchor_contract || '').toUpperCase();
    if (!anchor) return strategy?.expiry ?? '';
    const inst = getInstrument(anchor);
    return inst?.x || strategy?.expiry || '';
  });

  // prevClose for the payoff chart — throttle-gated to prevent OptionsPayoff
  // from re-rendering on every _underlyingQuotes wholesale replacement
  // (which happens on every loadUnderlyingQuotes() call, including on tab
  // return via exitHibernation). Mirrors the same pattern as liveSpot.
  //
  // Should-fix: `selectedUnderlying` is now read OUTSIDE untrack (a real
  // reactive dependency) — previously it was read only inside the untrack
  // callback, so after a root switch this derived kept resolving the OLD
  // root's close for a few seconds until _throttledTick's next tick forced
  // a re-run.
  //
  // Tier order: front-month-first, UNLESS `sel` is held and resolves to a
  // real anchor contract (2026-12-01 amendment — see `_undLive`'s own
  // comment for the full reversal rationale; the prior "Option B: always
  // front-month, everywhere" decision treated front-month as universally
  // correct, which is wrong for GOLD/GOLDM/SILVER/SILVERM). Now that
  // loadStrategy() no longer sends a `spot` override (cold-start
  // spot-anchor fix above), `strategy.spot_prev_close` reliably carries
  // the BACKEND's resolved anchor contract's close as a last-resort
  // fallback, gated to the current underlying so a still-loading strategy
  // for a different root can't leak its close in.
  const _prevClose = $derived.by(() => {
    void _throttledTick;
    const sel = selectedUnderlying; // tracked — real reactive dependency
    // Tier 0 (2026-09 Commit 8, operator-confirmed held-instruments-only
    // basis): when the underlying itself is HELD (a position or holding
    // whose OWN resolved DISPLAY tradingsymbol matches — the real anchor
    // contract when held, front-month otherwise, 2026-12-01), its row's
    // `prev_close` is ALREADY the backend-corrected `daily_book.ltp` value
    // (CLAUDE.md's close_price/ltp invariant) — strictly more authoritative
    // than any of the Kite-tick/batchQuote/anchor tiers below, which are
    // all ultimately sourced from Kite's own stale `ohlc.close`/
    // `quote.prev_close` (documented stale overnight). Falls through to
    // those EXPLICIT, clearly-labeled tiers (kiteClose) unchanged when the
    // underlying isn't held — no attempt to synthesize a daily_book row
    // for a pure index / unheld future in this pass.
    const _resolvedTs = untrack(() => resolveDisplayUnderlyingTs(sel, [...positions, ...holdings], decomposeSymbol, findNearestFuture));
    // Tier 1: front-month live close (same source as Snapshot's P.Close column).
    const _liveClose = _undLive[sel]?.close;
    // Tier 2: front-month batchQuote-cached close.
    const _qClose = untrack(() => _underlyingQuotes[sel]?.prev_close);
    // Tier 3: backend-resolved anchor close — only when strategy is current
    // for this underlying (avoids leaking a stale root's close during a
    // root-switch window).
    const _stratUnd = String(strategy?.underlying || '').toUpperCase();
    const _stratClose = _stratUnd === String(sel).toUpperCase() ? (strategy?.spot_prev_close ?? 0) : 0;
    const kiteClose = (_liveClose != null && _liveClose > 0) ? _liveClose
      : (_qClose != null && _qClose > 0) ? _qClose
      : (_stratClose > 0) ? _stratClose
      : null;
    // `positions`/`holdings` are read as TRACKED dependencies (they're
    // page-level $state, not raw Map/getSnapshot-style reads) so this
    // derived re-fires the moment either array lands/updates — a held
    // underlying's daily_book-sourced P.Close must appear as soon as its
    // position/holding row does, not wait for the next unrelated tick.
    const { value } = resolveUnderlyingPrevClose([...positions, ...holdings], _resolvedTs, kiteClose);
    return value;
  });

  // payoffPrevClose — matches payoffSpot's contract basis (the strategy's
  // anchor contract) so the Payoff overlay's own SPOT chip Chg% isn't
  // computed by mixing an anchor-contract LTP against a front-month close.
  //
  // Tier 1b (D2 fix, 2026-09): mirrors payoffSpot's own Tier 1b exactly —
  // when there's no anchor future, use `_undLive[sel]?.close` (the SAME
  // SSOT payoffSpot's Tier 1b and the Snapshot grid's P.Close column use)
  // BEFORE falling through to `strategy.spot_prev_close`. Without this the
  // two derived were asymmetric: payoffSpot already had this tier (added
  // earlier this session) but payoffPrevClose didn't, so a real anchor-less
  // spot (e.g. a correctly D1-fixed proxy-hedge shell) could still pair
  // with a WRONG prev-close still carried on `strategy.spot_prev_close`
  // (e.g. the proxy ETF's own prev_close) — producing a nonsensical CHG%
  // even after D1 lands. Confirmed root cause of the GOLDM incident's
  // +122,012.77% CHG% alongside D1.
  const payoffPrevClose = $derived.by(() => {
    const sel = selectedUnderlying;
    const stratUnd = String(strategy?.underlying || '').toUpperCase();
    if (stratUnd === String(sel).toUpperCase()) {
      const anchor = String(strategy?.spot_anchor_contract || '').toUpperCase();
      if (anchor) {
        const c = liveSnap(anchor)?.close;
        if (c != null && c > 0) return c;
      } else {
        const _c = _undLive[sel]?.close;
        if (_c != null && _c > 0) return _c;
      }
      if ((strategy?.spot_prev_close ?? 0) > 0) return strategy.spot_prev_close;
    }
    return _prevClose;
  });

  // Live-adjusted: incorporate SSE-tick price moves on top of the broker
  // snapshot day_change_val. Without this, the DAY row in the payoff
  // overlay stayed pinned at the last poll's value while ticks were
  // flowing — operator: "I see P∆ constant while P is changing." Mirrors
  // the per-row delta pattern PositionStrip uses (BH2).
  let _lastCandidatesDayPnl = /** @type {number|null} */ (null);
  const candidatesDayPnl = $derived.by(() => {
    void _throttledTick;
    let s = 0;
    let hasLegs = false;
    for (const c of candidatePositions) {
      if (!_isLegEnabled(c)) continue;
      if (!_includeHoldings && c.kind === 'eq') continue;
      // 2026-10 simplification (.claude/PLAN.md "Simplify draft positions
      // to 'a real position, with 3 exceptions'") — the showDraftInPayoff
      // gate (provisional/draft_store/draft source exclusion) is removed.
      // The existing per-row `_isLegEnabled` checkbox above is now the
      // ONLY per-leg inclusion control, same for a draft as for a real leg.
      hasLegs = true;
      s += _candDayPnl(c);
    }
    if (hasLegs) {
      _lastCandidatesDayPnl = s;
      return s;
    }
    // candidatePositions briefly empty during 5s poll refresh — return stale value
    return _lastCandidatesDayPnl;
  });

  // Day P&L % companion to candidatesDayPnl above (2026-11-28) — feeds
  // OptionsPayoff's gold Day P&L decoration as the % half of "₹ and %".
  // Σ day P&L ÷ Σ |prev_close × qty| over the SAME enabled-leg set
  // (identical gates to candidatesDayPnl, above), via the shared
  // dayChangePct() helper (nav.js) — the one formula every other Day
  // P&L % in the app already uses (PositionStrip's P∆ chip,
  // portfolioStore.svelte.js's per-account/TOTAL rollups, Pulse's own
  // day_pnl_pct column via pulseColumns.js `_dayPnlPctValueGetter`).
  // Never re-derives the ₹ numerator — only computes the denominator
  // (previous market value) this basket doesn't have anywhere else yet.
  // `netCost` (net option premium) was considered and rejected as the
  // denominator: it excludes futures/equity legs that `dayPnl` itself
  // includes, and it's a cost basis, not a market-value basis — using
  // it here would disagree with every other Day P&L % in the app for
  // the exact same legs.
  // null when no enabled leg has a usable prev_close/qty (never a
  // fabricated 0%) — same sticky-last-value fallback as candidatesDayPnl
  // so the % doesn't flicker to null during the 5s poll gap while
  // candidatePositions is briefly empty.
  let _lastCandidatesDayPnlPct = /** @type {number|null} */ (null);
  const candidatesDayPnlPct = $derived.by(() => {
    void _throttledTick;
    let daySum = 0, mvSum = 0;
    let hasLegs = false;
    for (const c of candidatePositions) {
      if (!_isLegEnabled(c)) continue;
      if (!_includeHoldings && c.kind === 'eq') continue;
      hasLegs = true;
      daySum += _candDayPnl(c);
      const prevClose = Number(c?.prev_close) || 0;
      const qty        = Number(c?.qty) || 0;
      mvSum += Math.abs(prevClose * qty);
    }
    if (hasLegs) {
      const pct = dayChangePct(daySum, mvSum);
      _lastCandidatesDayPnlPct = pct;
      return pct;
    }
    return _lastCandidatesDayPnlPct;
  });

  // Cost-basis denominator for the Exp P&L pill's % companion
  // (2026-11-28, operator: both bottom-of-spot-line pills must show a
  // percentage, not just the ₹ amount). Σ |avg_cost × qty| over the
  // SAME enabled-leg set `candidatesDayPnl`/`candidatesDayPnlPct` use
  // (identical gates), across every leg kind — unlike `_netStrategyCost`
  // above, which deliberately restricts to options only. That
  // restriction doesn't apply here: `curveAtSpot.expiry_value` (the
  // Exp P&L pill's ₹ numerator, computed inside OptionsPayoff.svelte
  // from the backend curve) already includes futures/equity legs, so
  // the cost-basis denominator must cover the same set it's being
  // divided into, or the resulting % would be inflated relative to
  // what it's actually measuring.
  // This is ONLY the denominator — never a second, independently-
  // computed Exp P&L ₹ figure (the C1 invariant: see CLAUDE.md "Payoff
  // chart Exp P&L basis" and the 2026-10-23 dart-vs-number fix). The
  // ratio itself (₹ ÷ this) is computed inside OptionsPayoff.svelte,
  // where the real `curveAtSpot.expiry_value` already lives — mirrors
  // `legPnlPct()`'s own cost-basis formula (derivativesMath.js), the
  // same ratio Pulse's P&L% column uses, just aggregated across the
  // basket instead of per-row.
  // null when no enabled leg has a usable avg_cost/qty (never a
  // fabricated 0 basis, which would read as a nonsensical ±∞ or 0%).
  let _lastCandidatesExpCostBasis = /** @type {number|null} */ (null);
  const candidatesExpCostBasis = $derived.by(() => {
    void _throttledTick;
    let basisSum = 0;
    let hasLegs = false;
    for (const c of candidatePositions) {
      if (!_isLegEnabled(c)) continue;
      if (!_includeHoldings && c.kind === 'eq') continue;
      hasLegs = true;
      const avgCost = Number(c?.avg_cost) || 0;
      const qty     = Number(c?.qty) || 0;
      basisSum += Math.abs(avgCost * qty);
    }
    if (hasLegs) {
      _lastCandidatesExpCostBasis = basisSum;
      return basisSum;
    }
    return _lastCandidatesExpCostBasis;
  });

  // Net strategy cost — total premium paid (positive = net debit) or
  // received (negative = net credit) across all ENABLED option legs.
  // Futures and equity legs are excluded: their "cost" is the purchase
  // price which tracks spot 1:1 and doesn't have the same semantic as
  // an option premium. Rendered as a horizontal cost annotation line
  // in OptionsPayoff so the operator can see where the breakeven lives
  // relative to the entry cost without switching to the Greeks overlay.
  const _netStrategyCost = $derived.by(() => {
    let total = 0;
    for (const c of candidatePositions) {
      if (!_isLegEnabled(c)) continue;
      if (c.kind !== 'opt') continue;
      const cost = Number(c.avg_cost ?? 0);
      const qty  = Number(c.qty ?? 0);
      if (!qty) continue;
      total += cost * qty;
    }
    return total === 0 ? null : total;
  });

  // Expiry P&L per leg — what the row would settle to if every contract
  // expired RIGHT NOW at the current underlying spot. Different from
  // c.pnl (mark-to-market via LTP): option time-value is stripped and
  // only intrinsic value remains; futures + equity track spot 1:1 so
  // their MTM and expiry P&L converge to the same value. Operator: "in
  // snapshot and legs, show the profit/loss for each on expiration day
  // and updated total for the column".
  /** True when the candidate's expiry date is today (IST) or earlier.
   *  Reads expiry from instruments cache (`inst.x`) only — returns false
   *  (not expired) when the instrument can't be resolved at all (no
   *  fallback symbol-parser inference is actually implemented here,
   *  despite an earlier version of this docstring claiming one; corrected
   *  2026-09 Commit 9). Returns false for futures / equity / undated rows
   *  — those have no expiry-promotion concept.
   *
   *  Deliberately uses `<=` (today counts as expired), NOT the `<` cutoff
   *  buildCandidatePositions/buildCleanLegs use to decide whether a
   *  contract is "expired and should be tagged/excluded from the request
   *  payload" (2026-09 Commit 9 investigation — grepped both, checked
   *  they're NOT meant to agree): this function answers "is TODAY this
   *  leg's settlement/last-trading day" (drives the "Day P&L promoted to
   *  Exp P&L on expiry day" tooltip in CandidateLegRow.svelte — a contract
   *  is still very much live and tradeable ON its own expiry day). The `<`
   *  cutoff answers a different question — "has this contract's expiry
   *  date already fully passed" (a contract expiring today is NOT yet
   *  excluded/tagged by that check). Unifying the two would break one or
   *  the other's correct semantics; left as two intentionally different
   *  comparisons.
   *  @param {any} c */
  function _isLegExpired(c) {
    if (c.kind !== 'opt') return false;
    const sym = String(c.symbol || '').toUpperCase();
    const inst = getInstrument(sym);
    let expISO = inst?.x || null;
    if (!expISO) return false;
    try {
      // Compare expiry date (yyyy-mm-dd) to today's IST date.
      const today = todayIST();
      return expISO <= today;
    } catch (_) {
      return false;
    }
  }

  /**
   * EXP P&L for one leg — canonical per-candidate formula used by both
   * the legs grid and _legsExpPnlTotal so sum(rows) == TOTAL by construction.
   * - Open F&O: intrinsic at expiry + partial-close realised
   * - Closed F&O (qty=0): locked-in realised || pnl (Kite settled-option fallback)
   * - Equity / proxy hedge: beta-adjusted linear P&L via the shared
   *   `equityLinearLeg` pure function (derivativesMath.js), called FRESH
   *   with the PASSED-IN `spot` as its OWN scaling basis (2026-09 basis-
   *   consistency fix — previously read `_equityLinearLegsByKey`, pre-
   *   baked at a FIXED `strategy.spot` regardless of which spot THIS
   *   caller passed, mixing the anchor price with a different valuation
   *   spot on any contango/backwardation MCX root). See
   *   `equityLinearLeg`'s own docstring for why passing the SAME spot as
   *   both the scaling AND valuation basis makes the result
   *   spot-independent (β·MV − investment) instead of merely
   *   coincidentally correct when the two happened to agree.
   * - No spot or unparseable option: null (shows '—')
   * @param {any} c
   * @param {number|null} spot
   * @returns {number|null}
   */
  function _legExpPnlDisplay(c, spot) {
    if (c.kind === 'eq') {
      if (spot == null) return null;
      const leg = equityLinearLeg(c, spot, getProxyRow);
      return leg ? (spot - leg.cost) * leg.qty : null;
    }
    // Futures value at THEIR OWN contract's live price, not the shared
    // front-month root `spot` — these only coincide when the held future
    // IS the front-month contract (§4 futures-own-price fix). Options
    // keep using the front-month root spot passed in via `spot` (the Exp
    // P&L SSOT for options — Snapshot/Legs TOTAL convergence).
    // resolveExpiryAnchor (expiryPnl.js) is the SAME shared decision tree
    // portfolioStore.svelte.js's _posTier2 uses for this call — a single
    // pure function both sites delegate to, rather than two hand-mirrored
    // copies of the same if/else chain.
    let effSpot = spot;
    if (c.kind === 'fut') {
      const sym = String(c?.symbol || c?.tradingsymbol || '').toUpperCase();
      const ownLive = Number(liveSnap(sym)?.ltp || 0);
      effSpot = resolveExpiryAnchor({ isOpt: false, rootSpot: spot, ownLiveLtp: ownLive, ownPolledLtp: Number(c?.ltp) || 0 });
    }
    // Unified with portfolioStore's Pulse/NavStrip path via the shared
    // expiryPnlWithRealised helper (expiryPnl.js). c already carries both
    // realised and pnl (buildPositionRowFromBroker) — the pnl-fallback is
    // applied INSIDE expiryPnlWithRealised, and only on its qty===0 branch,
    // so it must not be pre-merged into realised here (would double-count
    // against unrealised on still-open legs).
    return expiryPnlWithRealised(c, effSpot, legAnalyticsBySymbol);
  }

  /**
   * Live-basis (liveSpot) Exp P&L for one leg — the Legs-grid cell/TOTAL
   * SSOT (2026-09 Commit 5). Reads the store's own per-piece value
   * (`c._storeExpPnl`, threaded through by buildPagePositionRows — see
   * pageLoad.js) when present, instead of independently recomputing via
   * `_legExpPnlDisplay`. Gated on the FIELD being present, not on
   * `c.source === 'live'` — buildCandidatePositions also tags equity
   * holdings and proxy-hedge rows `source:'live', kind:'eq'`, which never
   * carry `_storeExpPnl` (portfolioStore's expPnlRows are F&O-only), so
   * those correctly fall through to local compute regardless of source.
   * Drafts/provisional/sim rows likewise never carry the field (they
   * don't reach portfolioStore, which only reflects the live broker
   * book) and fall through the same way.
   *
   * Deliberately does NOT fall back to a locally-recomputed value when
   * the store's own value is present-but-null (e.g. a weekly symbol
   * shaped like NIFTYNXT50 that portfolioStore can't parse without
   * legAnalyticsBySymbol, which it doesn't have access to) — falling back
   * would silently mix two different derivations into one TOTAL again,
   * the exact Commit-3 class of bug. Such a row shows '—', matching what
   * Snapshot (which already reads the same store field) already shows for
   * it — a behavior change from before, not a regression, per the shared
   * SSOT.
   * @param {any} c
   * @returns {number|null}
   */
  /** Live per-piece Exp P&L map, keyed by `storeRowKey` (2026-09 D3
   *  post-ship audit fix) — re-derived from the CURRENT
   *  `portfolioStore.positions.rows` every time the store recomputes
   *  (~4Hz via `_rootSpotCache`/`_tick`), not baked once at the page's
   *  ~5s poll rebuild. `_legExpPnlLive` reads THIS map instead of the
   *  frozen `c._storeExpPnl` value `buildPagePositionRows` bakes onto
   *  each row at build time — closing the Legs-vs-Snapshot mismatch
   *  between polls (Snapshot already reads `portfolioStore.positions
   *  .expPnlRows` directly, so it was never frozen).
   *  Collision guard: if two raw rows somehow produce the SAME key
   *  (shouldn't happen — `storeRowKey` includes product, closing the
   *  NRML/MIS collision Commit 5 found — but defensively), the map
   *  stores `null` for that key rather than letting one silently
   *  overwrite the other. */
  const _storeExpPiecesByKey = $derived.by(() => {
    /** @type {Record<string, any[]|null>} */
    const m = {};
    const seen = new Set();
    for (const r of portfolioStore.positions.rows) {
      const key = storeRowKey(r);
      if (seen.has(key)) { m[key] = null; continue; }
      seen.add(key);
      m[key] = Array.isArray(r._exp_pnl_pieces) ? r._exp_pnl_pieces : null;
    }
    return m;
  });
  function _legExpPnlLive(c) {
    return '_storeExpPnl' in c
      ? liveStoreExpPnl(c, _storeExpPiecesByKey)
      : _legExpPnlDisplay(c, liveSpot ?? null);
  }

  /** Shared live-LTP resolver for the column-sort accessors below — the
   *  SAME resolution CandidateLegRow.svelte's own `ltp` derived uses
   *  (legLiveLtp from derivativesMath.js), so a sort by LTP/Chg%/P&L can
   *  never disagree with what the cell itself shows. */
  function _candSortLtp(c) {
    const lg = legAnalyticsBySymbol[c.symbol];
    return legLiveLtp(c, lg, liveSnap(String(c.symbol || '').toUpperCase())?.ltp);
  }

  /** Column-sort SSOT for the Legs/Candidates grid (column-sort plan,
   *  Section D) — one accessor per sortable column, reading the exact
   *  same shared functions (derivativesMath.js/lotsForRow.js/
   *  expiryPnl.js) CandidateLegRow.svelte and the Day/Exp P&L cells
   *  already use, so a column sort can never disagree with the rendered
   *  cell. checkbox / St / EV are not sortable — EV is a hardcoded '—'
   *  placeholder today (no real per-leg data to sort). Built once here
   *  (not a static module) because several accessors close over
   *  page-level reactive state (legAnalyticsBySymbol, strategy,
   *  liveSpot via _legExpPnlLive) — see columnSort.js's own `ColumnSpec`
   *  type for the {type, accessor} shape `applyColumnSort` expects. */
  /** @type {Record<string, import('$lib/data/columnSort.js').ColumnSpec>} */
  const CAND_COLUMN_SPECS = {
    symbol: { type: 'text', accessor: (c) => c.symbol },
    ltp: { type: 'number', accessor: (c) => _candSortLtp(c) },
    chg: { type: 'number', accessor: (c) => legChgPct(c, _candSortLtp(c)) },
    lots: {
      type: 'number',
      accessor: (c) => legLotsValue(c, strategy, c.proxy_for ? getProxyRow(c.symbol, c.proxy_for) : null),
    },
    qty: { type: 'number', accessor: (c) => (legIsClosed(c) ? 0 : legDisplayQty(c)) },
    onQty: { type: 'number', accessor: (c) => (c.overnight_quantity || c.opening_qty || 0) || null },
    avg: { type: 'number', accessor: (c) => legCost(c, legAnalyticsBySymbol[c.symbol]) },
    pclose: { type: 'number', accessor: (c) => (c.prev_close != null ? Number(c.prev_close) : null) },
    // modelPrice (2026-12-03) — raw per-leg model-derived fair value
    // (`PositionRow.model_price`, backend/api/schemas.py), mirroring
    // `pclose`'s own null-preserving accessor shape.
    modelPrice: { type: 'number', accessor: (c) => (c.model_price != null ? Number(c.model_price) : null) },
    dayPnl: { type: 'number', accessor: (c) => _candDayPnl(c) },
    pnl: {
      type: 'number',
      accessor: (c) => {
        const lg = legAnalyticsBySymbol[c.symbol];
        const ltp = _candSortLtp(c);
        const cost = legCost(c, lg);
        const qty = legIsClosed(c) ? 0 : legDisplayQty(c);
        const ltpFromFallback = !!(lg && lg.ltp_source === 'avg_cost');
        return legPnlDisplay(c, ltp, cost, qty, ltpFromFallback, c._residualQty != null);
      },
    },
    // pnlPct/captPct reuse the exact same pnl/cost/qty accessor chain the
    // `pnl`/`expPnl` keys above build — see CandidateLegRow.svelte's own
    // `pnlPct`/`captPct` $derived for the identical accessor-cell pairing
    // (legPnlPct/legCaptPct in derivativesMath.js are the shared SSOT).
    pnlPct: {
      type: 'number',
      accessor: (c) => {
        const lg = legAnalyticsBySymbol[c.symbol];
        const ltp = _candSortLtp(c);
        const cost = legCost(c, lg);
        const qty = legIsClosed(c) ? 0 : legDisplayQty(c);
        const ltpFromFallback = !!(lg && lg.ltp_source === 'avg_cost');
        const pnl = legPnlDisplay(c, ltp, cost, qty, ltpFromFallback, c._residualQty != null);
        return legPnlPct(pnl, cost, qty);
      },
    },
    expPnl: { type: 'number', accessor: (c) => _legExpPnlLive(c) },
    captPct: {
      type: 'number',
      accessor: (c) => {
        const lg = legAnalyticsBySymbol[c.symbol];
        const ltp = _candSortLtp(c);
        const cost = legCost(c, lg);
        const qty = legIsClosed(c) ? 0 : legDisplayQty(c);
        const ltpFromFallback = !!(lg && lg.ltp_source === 'avg_cost');
        const pnl = legPnlDisplay(c, ltp, cost, qty, ltpFromFallback, c._residualQty != null);
        return legCaptPct(pnl, _legExpPnlLive(c));
      },
    },
    extrinsic: { type: 'number', accessor: (c) => legExtrinsicDisplay(c, Number(c?.underlying_ltp) || 0) },
    acct: { type: 'text', accessor: (c) => c.account },
    iv: { type: 'number', accessor: (c) => legAnalyticsBySymbol[c.symbol]?.iv ?? null },
    delta: { type: 'number', accessor: (c) => legAnalyticsBySymbol[c.symbol]?.greeks?.delta ?? null },
    gamma: { type: 'number', accessor: (c) => legAnalyticsBySymbol[c.symbol]?.greeks?.gamma ?? null },
    theta: { type: 'number', accessor: (c) => legAnalyticsBySymbol[c.symbol]?.greeks?.theta ?? null },
    vega: { type: 'number', accessor: (c) => legAnalyticsBySymbol[c.symbol]?.greeks?.vega ?? null },
  };

  /** Day P&L TOTAL for the currently selected underlying across all enabled
   *  F&O legs — script-level SSOT shared by the Legs TOTAL row AND the
   *  Snapshot row for the selected underlying. Excludes equity (kind === 'eq').
   *  Reads _legsTotalsBase (unaffected by the Legs search box — see its
   *  own comment) rather than displayedCandidates. */
  const _legsDayPnlTotal = $derived.by(() =>
    _legsTotalsBase
      .filter(c => _isLegEnabled(c) && c.kind !== 'eq')
      .reduce((s, c) => s + _candDayPnl(c), 0)
  );

  /** Exp P&L total for the CURRENTLY SELECTED underlying across all
   *  enabled, displayed candidate legs — the Legs-tab TOTAL row's own
   *  SSOT. Expiry-picker filtered (via `_legsTotalsBase`), what-if aware
   *  (`_isLegEnabled` gate — the only per-leg inclusion control since the
   *  2026-10 draft-simplification removed the separate showDraftInPayoff
   *  gate), scoped to `selectedUnderlying` only.
   *
   *  NOT read by the Snapshot grid (item-3 fix, round 4) — every Snapshot
   *  row, including the one for `selectedUnderlying`, reads
   *  `_filteredExpPnlByRoot` via `_rowExpPnlFor` instead (account/strategy
   *  filtered, NOT expiry-picker filtered, no leg-toggle awareness — see
   *  `_rowExpPnlFor`'s docstring for why mixing the two filter bases
   *  produced an inconsistent Snapshot row that changed value purely from
   *  (de)selecting the root). This TOTAL and the Snapshot row for the
   *  same underlying can legitimately differ whenever the expiry picker,
   *  an unchecked leg, or a draft leg is in play.
   *
   *  Uses `liveSpot` rather than reading
   *  `_underlyingQuotes[selectedUnderlying]?.ltp` directly. The direct
   *  read would register a dependency on the whole `_underlyingQuotes`
   *  object — which is replaced wholesale every 30 s — causing this
   *  derived AND every downstream ($equityLegs, payoff chart, legs-grid
   *  TOTAL row) to re-run at the snapshot poll cadence on top of the 4 Hz
   *  tick rate. `liveSpot` itself is tick-driven (its Tier 1/2/3 sources
   *  each track `snapTick` internally via `liveSnap`/`getSnapshot`, not
   *  `_throttledTick` — that gate belongs to a different derived further
   *  down in this file), so using it as the sole spot source keeps this
   *  cascade bounded without a separate throttle here. */
  /** Filter+sum used by _legsExpPnlTotal (the Legs-grid TOTAL row's SSOT
   *  — store-first via _legExpPnlLive, live/front-month basis). Takes a
   *  valuer function (not a bare spot number) so the per-row formula is
   *  swappable without duplicating the filter/reduce shell.
   *
   *  2026-10-23 (C1 dart-vs-number fix): this used to have a SECOND
   *  consumer, `_chartExpPnlAtSpot` — a locally-recomputed "payoffSpot
   *  basis" sum feeding the payoff chart's own on-chart Exp P&L readout.
   *  That second computation diverged from the backend payoff curve (the
   *  SAME curve the chart's expiry dart is drawn from) for three leg
   *  shapes it couldn't replicate: a multi-month MCX basket's per-leg
   *  `scale_ratio`, a calendar/diagonal spread's far-leg Black-Scholes
   *  time value, and a futures leg's own live LTP vs. the backend's
   *  scaled-spot valuation — visibly breaking the "chart value = marker
   *  position" invariant (CLAUDE.md "Payoff chart Exp P&L basis").
   *  Fix: the chart now reads `curveAtSpot.expiry_value` directly inside
   *  OptionsPayoff.svelte (interpolated from the SAME backend curve +
   *  `expiryPnlOffset` the dart uses) instead of a locally-summed
   *  approximation — `_chartExpPnlAtSpot` is deleted, not fixed in
   *  parallel, so there is exactly one place this value is computed. */
  function _sumEnabledLegsExpPnl(/** @type {(c:any) => number|null} */ valuer) {
    // Single pass: `valuer` is the canonical per-candidate formula for
    // this consumer, so sum(per-leg rows in the grid) == this TOTAL by
    // construction. Handles open F&O, closed F&O, equity/proxy legs, and
    // null (no-value) legs uniformly.
    // Reads _legsTotalsBase (unaffected by the Legs search box) so typing
    // in the search box narrows the grid without shifting this total or
    // diverging it from the payoff curve, which is built from the
    // unfiltered leg set (§5).
    return _legsTotalsBase
      .filter(c => _isLegEnabled(c))
      .reduce((/** @type {number} */ s, c) => {
        const v = valuer(c);
        return v == null ? s : s + v;
      }, 0);
  }
  const _legsExpPnlTotal = $derived.by(() => _sumEnabledLegsExpPnl(_legExpPnlLive));

  /** Legs-tab TOTAL row Extrinsic — same enabled/draft gate as
   *  `_legsExpPnlTotal` above, so sum(visible leg rows' Extrinsic) equals
   *  this TOTAL by construction (previously read
   *  `positionsDerivedStore.total.extrinsic`, the WHOLE-BOOK aggregate —
   *  unaffected by search box, expiry filter, OR the enabled/draft
   *  checkboxes — so it silently diverged from the per-leg cells the
   *  moment a leg was unchecked or a filter narrowed the grid). Per-leg
   *  values come from the same `legExtrinsicDisplay` (expiryPnl.js) the
   *  Snapshot row and Legs cells use — poll-time `c.underlying_ltp`, not
   *  the tick-driven `spot` used for Exp P&L (item-2 fix). */
  const _legsExtrinsicTotal = $derived.by(() =>
    _legsTotalsBase
      .filter(c => _isLegEnabled(c))
      .reduce((/** @type {number} */ s, c) => {
        const v = legExtrinsicDisplay(c, Number(c?.underlying_ltp) || 0);
        return v == null ? s : s + v;
      }, 0)
  );

  /** Realised P&L offset for the expiry curve — locked-in gains from
   *  partially/fully closed F&O legs. Unlike `chartPnlOffset` (which
   *  carries full BS-vs-broker MTM drift to align the today curve),
   *  this carries only the closed-leg realised component. BS drift has
   *  no meaning at expiry — intrinsic value is path-independent — so
   *  the expiry curve should shift only by locked-in gains, not by
   *  any mark-to-market noise from open legs.
   *  For closed legs (qty=0): use c.realised || c.pnl — Kite returns
   *  realised=0 for options settled at expiry and puts the P&L in c.pnl.
   *  For open legs: c.realised only (c.pnl includes unrealised MTM). */
  // Reads _legsTotalsBase (unaffected by the Legs search box — see its
  // own comment) so the curve's offset stays stable while the operator
  // types in the search box (§5).
  // 2026-09 audit fix (Defect 1/2 follow-up — supersedes an interim
  // design that keyed on the BROADER `_expired` tag): `_expiredFrozen`-
  // tagged legs get their OWN branch below, added via
  // `expiredLegFrozenPnl` (the FULL frozen value, not just `c.realised`).
  // A leg that's `_expired` (unresolvable in cache) but NOT confidently
  // `_expiredFrozen` (BFO, cold start) is EXCLUDED here (pre-session
  // D4(a) behaviour) — same three-way rule as the other 3 `_expired`
  // sites in this file. This offset shifts the EXPIRY CURVE itself, which
  // structurally excludes ANY `_expired` leg (`buildCleanLegs` never
  // sends them to the backend) — the curve's contribution from such a
  // leg is exactly zero at every spot, so for a CONFIDENTLY expired leg
  // the offset must supply its WHOLE value, not just a "realised/locked-
  // in" component. That distinction (realised-only for still-open legs)
  // exists because "BS drift has no meaning at expiry" for a leg the
  // curve DOES represent — an expired-and-settled leg has no more BS
  // drift concept at all (nothing left to mark), so its entire frozen
  // value belongs in the offset.
  const _expiryPnlOffset = $derived.by(() => {
    let s = 0;
    for (const c of _legsTotalsBase) {
      if (!_isLegEnabled(c) || c.kind === 'eq') continue;
      if (c._expiredFrozen) {
        s += expiredLegFrozenPnl(c);
        continue;
      }
      if (c._expired) continue;
      // Closed leg (qty=0): route through the shared SSOT instead of a
      // hand-rolled `c.realised || c.pnl` duplicate — `expiryPnlWithRealised`'s
      // qty===0 branch never reads its `spot` argument, so `null` is safe
      // here and this now also benefits from the 2026-11-27 sign-flip fix
      // in `_closedLifetimePnl` (see expiryPnl.js) for free.
      //
      // Open leg (qty!==0): deliberately NOT routed through the shared
      // function — `expiryPnlWithRealised` would return `ev + realised`
      // (the theoretical BS-curve value plus realised), and `ev` needs a
      // real spot to compute. Passing `null` here would make `ev` (and
      // therefore the whole result) null for every open leg, silently
      // DROPPING its already-realised partial-close P&L from the offset
      // — a regression, not cleanup. `c.realised` alone is intentional:
      // the curve itself already represents this leg's future theoretical
      // value, so only the locked-in realised component belongs here.
      s += Number(c.qty || 0) === 0
        ? Number(expiryPnlWithRealised(c, null) ?? 0)
        : Number(c.realised || 0);
    }
    return s;
  });

  // Master "select all" plumbing for the Legs panel header checkbox.
  // allCandidatesOn = true when every candidate is enabled in the
  // map; false when some are off. The DOM element ref drives the
  // tri-state visual: checked / unchecked / indeterminate (some on,
  // some off) — set via $effect so the indeterminate flag reflects
  // the live state without us having to manually clear it on toggle.
  let allCandidatesEl = $state(/** @type {HTMLInputElement|null} */ (null));
  // 2026-10 round 2 fix: reads `_isLegChecked` (the raw per-leg checkbox
  // state), NOT the combined `_isLegEnabled` gate. The master checkbox's
  // own job is "is every row's CHECKBOX on" — if this read the combined
  // gate, a single underlying-scoped draft toggle set to OFF would make
  // `allCandidatesOn` permanently false even when every checkbox is
  // genuinely checked, and `toggleAllCandidates()` below would then
  // always compute `target=true` and write `true` to every already-true
  // row — a no-op that makes bulk-unchecking impossible while the draft
  // toggle is OFF.
  const allCandidatesOn = $derived.by(() => {
    if (!candidatePositions.length) return false;
    return candidatePositions.every(c => _isLegChecked(c));
  });
  const someCandidatesOn = $derived.by(() => {
    if (!candidatePositions.length) return false;
    return candidatePositions.some(c => _isLegChecked(c));
  });
  /** True when every enabled non-eq leg has qty=0 (all positions closed today).
   *  Distinct from "no legs selected" (operator unchecked rows) — legs ARE
   *  enabled but there is nothing open to price. Gates the empty-state message
   *  so the operator sees a meaningful hint rather than "Tick at least one row"
   *  when the rows are already ticked. Derived off `legs` (already filtered
   *  to enabled candidates) rather than candidatePositions to avoid reading
   *  enabledSymbols again (already expressed in legs). */
  const _allEnabledLegsZeroQty = $derived.by(() => {
    const nonEq = legs.filter(l => l.kind !== 'eq');
    if (nonEq.length === 0) return false;
    return nonEq.every(l => Number(l.qty) === 0);
  });
  /** True when the only enabled candidates are equity holdings (kind==='eq')
   *  and the "Include Holdings" toggle is OFF. In this case cleanLegs is
   *  empty (backend only accepts opt/fut) and strategy stays null — not
   *  because rows are unchecked but because the master toggle hides them.
   *  Gates a dedicated empty-state branch so the operator sees an actionable
   *  hint ("flip the toggle or add F&O legs") instead of the generic
   *  "No legs selected" message that implies they need to tick checkboxes. */
  const _legsAreEqOnly = $derived.by(() => {
    if (_includeHoldings) return false;
    if (!candidatePositions.length) return false;
    // Every candidate must be eq — no opt/fut in the book for this underlying.
    return candidatePositions.every(c => c.kind === 'eq');
  });
  $effect(() => {
    if (!allCandidatesEl) return;
    // Indeterminate iff some-but-not-all are on. Browser doesn't
    // accept this as an attribute; only JS property writes work.
    allCandidatesEl.indeterminate = someCandidatesOn && !allCandidatesOn;
  });
  function toggleAllCandidates() {
    // Flip toward the opposite of the current "all-on" state. Builds
    // a fresh map so Svelte 5 picks up the change reactively. Also
    // propagates eq-leg picks to long-term memory so the master
    // toggle teaches the same "remember my choice" pattern as the
    // per-row checkbox.
    /** @type {Record<string, boolean>} */
    const next = {};
    const target = !allCandidatesOn;
    for (const c of candidatePositions) {
      next[enKey(c)] = target;
      if (c.kind === 'eq') _persistEqMemory(c, target);
    }
    enabledSymbols = next;
  }

  // C5 fix — the spot `candidatesActualPnl` was actually priced at.
  // `candidatesActualPnl` sums each enabled candidate's broker `pnl`,
  // which was computed by the backend against that candidate's own
  // poll-time `underlying_ltp` (stamped by positions.py's option-Greeks
  // enrichment pass on the SAME expiry-matching anchor contract the
  // payoff curve itself is priced on — see option_underlying_quote_key,
  // "the matching-month future, which serves as the spot proxy for
  // MCX"). Reading `c.underlying_ltp` here (frozen inside the `positions`
  // $state until the NEXT book-poll write) — rather than the live-ticking
  // `payoffSpot`/`strategy.spot` — keeps `chartTheoreticalAtSpot` and
  // `candidatesActualPnl` anchored to ONE shared clock (the book poll),
  // instead of two independent 5s timers that drift in and out of phase
  // and double-count a spot move for 0-5s before snapping back (the
  // sawtooth the plan describes). Falls back to strategy.spot for a
  // futures/equity-only basket (no option legs ⇒ no underlying_ltp
  // stamped on any row).
  //
  // 2026-10-23 fix (3F): delegates to resolveAnchorPollSpot (pageLoad.js)
  // instead of inlining "first enabled candidate wins" — on a multi-month
  // MCX basket (calendar/diagonal spread) that picked whichever leg
  // happened to be first in array order, not the leg matching the
  // backend's own curve anchor (strategy.spot_anchor_contract), making
  // TDAY-at-spot disagree with the actual P&L it's meant to match.
  const _pollSpot = $derived.by(() => resolveAnchorPollSpot(
    candidatePositions, _isLegEnabled, _includeHoldings,
    strategy?.spot_anchor_contract, strategy?.spot, decomposeSymbol,
  ));

  // Backend's BS-theoretical TDAY at the poll-clock spot (C5) — the
  // value the chart would render WITHOUT any offset. Linearly
  // interpolated (C4) rather than snapped to the nearest grid point, so
  // the offset computed below doesn't inherit a grid-step rounding error.
  const chartTheoreticalAtSpot = $derived.by(() => {
    // Read from the MERGED payoff (option strategy + any layered
    // equity-holding contribution), not strategy.payoff. Without this,
    // the chart's TDAY at current spot would double-count the eq
    // holding's P&L: candidatesActualPnl already includes the eq's
    // broker pnl, and merged_today_value(spot) also includes
    // (spot − cost) × qty for the eq leg — at spot=ltp those two
    // quantities are equal and stacked.
    const arr = _mergedPayoff;
    if (!arr || arr.length === 0) return 0;
    const targetSpot = _pollSpot || Number(strategy?.spot || 0);
    return interpAt(arr, targetSpot, 'today_value') ?? 0;
  });

  // Vertical offset applied to the chart curves so that TDAY at the
  // current spot exactly equals the dashboard's per-underlying ₹.
  // Direct alignment — no per-leg theoretical / LTP accounting; the
  // formula is the simplest expression of "make chart-at-current
  // match the candidates' broker pnl":
  //
  //     offset = candidatesActualPnl − chartTheoreticalAtSpot
  //
  // After the shift, chart_today_value(current_spot)
  //   = chart_theoretical_at_spot + offset
  //   = chart_theoretical_at_spot
  //     + (candidatesActualPnl − chart_theoretical_at_spot)
  //   = candidatesActualPnl  ← matches dashboard exactly
  //
  // Off-current spots get the same offset, so the curve SHAPE (BS
  // sensitivity to spot) is preserved. At realizedPnl=0 AND no
  // theoretical-vs-LTP drift, candidatesActualPnl ≈ chart_theoretical,
  // offset ≈ 0, no visible shift.
  const chartPnlOffset = $derived(
    candidatesActualPnl - chartTheoreticalAtSpot
  );

  // Initialize the enable-flag map when candidates change. Default:
  // every candidate enabled (operator sees their book in the payoff
  // immediately; un-checks to drop a leg).
  // ── untrack the read of `enabledSymbols` so this effect re-runs only
  //    when the candidate set itself changes; otherwise the assignment
  //    on line below would re-trigger this effect → infinite loop hang.
  $effect(() => {
    const cands = candidatePositions;
    untrack(() => {
      /** @type {Record<string, boolean>} */
      const next = {};
      let changed = false;
      const prevKeys = Object.keys(enabledSymbols);
      if (prevKeys.length !== cands.length) changed = true;
      for (const c of cands) {
        const k = enKey(c);
        if (!(k in enabledSymbols)) changed = true;
        next[k] = (k in enabledSymbols) ? enabledSymbols[k] : true;
      }
      // Skip the write entirely when nothing meaningful changed —
      // assigning a new ref would still trigger downstream effects.
      if (changed) enabledSymbols = next;
    });
  });

  // Rebuild legs from the current candidates × enabled-flag combination.
  // Drafts already live in candidatePositions (with source='draft'),
  // so this single derivation covers live + sim + draft uniformly.
  //
  // Expiry-filter integrity: candidatePositions deliberately lets
  // closed rows (qty=0) bypass the expiry filter so they stay visible
  // in the Legs panel (parity with the dashboard grid). But they MUST
  // NOT bleed into the payoff payload — sending other-expiry legs to
  // the strategy endpoint pollutes the curve with contracts the
  // operator explicitly filtered out. Re-apply the expiry gate here so
  // legs stays scoped to the picked expiries even when the panel
  // shows extra context rows.
  //
  // 2026-10 simplification (.claude/PLAN.md "Simplify draft positions to
  // 'a real position, with 3 exceptions'") — provisional (~), draft-store
  // (D), and payoffDraft legs now ALWAYS count toward the payoff curve /
  // analytics fetch, same as any real leg; the former showDraftInPayoff
  // toggle (and its gate inside buildPageLegs) is gone. `true` is passed
  // unconditionally below so buildPageLegs' own `!showDraftInPayoff &&
  // (...)` exclusion can never fire — kept as pageLoad.js's existing
  // signature rather than also touching that file for this plan's
  // narrower +page.svelte scope.
  $effect(() => {
    void candidatePositions; void enabledSymbols;
    // 2026-10 round 2 — `_isLegEnabled` also reads
    // `_draftIncludeByUnderlying` (the per-underlying draft toggle), but
    // that read happens INSIDE `untrack()` below via `buildPageLegs`.
    // Without a tracked read of the SAME key here, toggling the draft
    // button would never re-run this effect — `legs` (and everything
    // downstream: the payoff curve, Greeks, the strategy refetch gated
    // on `legs` below) would silently keep the stale, pre-toggle set.
    void _draftIncludeByUnderlying.get(selectedUnderlying.toUpperCase());
    untrack(() => {
      // 2026-09 audit fix (Defect 1, post-ship): this mapping is now the
      // SAME pure buildPageLegs (pageLoad.js) exercised directly by
      // pageLoad_expired.test.js — carries `_expired`/`_expiredFrozen` AND
      // pnl/realised/unrealised through (the last three were silently
      // stripped here before, which made expiredLegFrozenPnl always
      // fall back to 0 for every leg fed through this array — the exact
      // bug that shipped undetected in commit 07e3198a; see
      // sumExpiredFrozenLegsPnl's own call-site in _clientPayoffStub).
      legs = buildPageLegs(candidatePositions, _isLegEnabled);
    });
  });

  // Bug 1 fix: loadStrategy trigger that fires AFTER legs have been updated
  // following a symbol switch. The existing trigger effect (line ~1695) reads
  // selectedUnderlying and calls loadStrategy immediately — but it runs BEFORE
  // the legs-update $effect above (Svelte 5 runs effects in declaration order).
  // That means the first call runs with the stale previous symbol's legs,
  // hits the memo (_stratLastKey), and returns early. By the time the
  // legs-update $effect fires and writes the new symbol's legs, there is no
  // other reactive path to re-run loadStrategy until the next 5s interval tick.
  // This effect tracks `legs` (written by the update $effect above) and fires
  // loadStrategy() when the strategy is stale for the current underlying.
  //
  // Post-fill refresh fix (2026-09-30, operator report "payoff and legs
  // didn't get refreshed"): the original guard here only compared
  // `strategy.underlying` against `selectedUnderlying` — a SAME-underlying
  // fill (the common case: an existing leg's quantity changes, or a new
  // leg is added on the already-selected root) left `stratUnd === sel`
  // true, so this effect skipped loadStrategy() entirely regardless of
  // whether `legs` itself had actually changed. The WS `position_filled`
  // handler's own synchronous loadStrategy() call races the (not-yet-
  // updated) `legs` state and hits the SAME memo as a no-op, and the
  // `positions_refreshed` handler (below) didn't call loadStrategy() at
  // all — so neither event-driven path ever reached the backend for a
  // same-underlying fill; only the next 5s marketAwareInterval tick could
  // catch it. Fix: also refetch whenever the current legs signature no
  // longer matches what was last actually sent to the backend
  // (`_stratLastKey`, the same memo key loadStrategy() itself maintains) —
  // this is the correct "did the inputs change" check, independent of
  // whether the underlying switched.
  $effect(() => {
    void legs;
    const sel = selectedUnderlying;
    const stratUnd = String(strategy?.underlying || '').toUpperCase();
    if (!legs.length) return;
    const _legsChanged = computeLegsKey(buildCleanLegs(legs, getInstrument)) !== _stratLastKey;
    if (stratUnd && stratUnd === sel.toUpperCase() && !_legsChanged) return; // strategy already matches current inputs — skip
    untrack(() => { try { loadStrategy(); } catch (_) {} });
  });

  // Enabled equity-holding legs of the underlying — held out of the
  // strategy-analytics POST (backend only accepts opt/fut) and layered
  // onto the rendered payoff in the chart instead. Two contribution
  // shapes:
  //   qty > 0       → linear  (S − avg_cost) × qty   (still held)
  //   qty = 0, opening_qty > 0 → flat realized pnl   (sold today —
  //                              profit locked in, applied as a
  //                              constant offset regardless of spot)
  const _equityLegs = $derived(
    !_includeHoldings
      ? []
      : candidatePositions.filter(c => {
          if (c.kind !== 'eq') return false;
          if (!_isLegEnabled(c)) return false;
          const qty = Number(c.qty || 0);
          const opq = Number(c.opening_qty || 0);
          return qty !== 0 || opq !== 0;
        })
  );
  /** Backend payoff with the equity-holding contribution layered on
   *  per-spot. Operator: "include underlying from holdings in legs.
   *  show the cost price on it profit to offset option return in
   *  payoff graph."
   *
   *  When an eq leg is ENABLED it always contributes linearly:
   *    payoff_add(spot) = (spot − avg_cost) × effective_qty
   *  where effective_qty = current qty if still held, else
   *  opening_qty if the row was fully sold today. Both today AND
   *  expiry curves shift by the same amount (stock value doesn't
   *  decay).
   *
   *  Treating sold-today rows the same as held rows when enabled is
   *  a deliberate "what-if-still-held" simulation — the operator's
   *  opt-in is the signal that they want the underlying's full
   *  exposure reflected in the combined view. At the current spot
   *  the linear contribution ≈ the realised P&L (cost basis + sale
   *  near current LTP); at distant spots it shows the slope of
   *  having maintained the position. This is what makes the
   *  combined Δ chip change when the eq leg is checked.
   *
   *  Pass-through when no equity legs are enabled (preserves
   *  strategy.payoff identity for OptionsPayoff $derived caches). */
  /** Shared linear-leg computation — every consumer
   *  (`_mergedPayoff` / `_mergedGreeks` / `_mergedRisk`) needs to
   *  know each eq leg's effective (qty, cost) after proxy-β scaling.
   *  Pulled into one derived so the proxy lookup + math run ONCE per
   *  state change, not three times. ETF case (β=null) → β=1.0 implicit;
   *  Stage 3 stock-vs-index uses the regression slope. Skips legs
   *  whose proxy price or target spot is unusable. */
  const _equityLinearLegs = $derived.by(() => {
    const eqs = _equityLegs;
    /** @type {Array<{qty:number,cost:number,key:string}>} */
    const out = [];
    if (!eqs.length) return out;
    // Curve consumers (_mergedPayoff/Greeks/Risk below) keep scaling at
    // strategy.spot, unchanged — a payoff CURVE's shape/slope is a
    // property of the strategy's own anchor basis, not of any particular
    // downstream valuation spot. Delegates the per-leg math to the shared
    // pure `equityLinearLeg` (derivativesMath.js) — see _legExpPnlDisplay's
    // eq branch below for the OTHER consumer, which passes ITS OWN spot
    // instead of this fixed one (the 2026-09 basis-consistency fix).
    const targetSpot = Number(strategy?.spot) || 0;
    for (const eq of eqs) {
      const leg = equityLinearLeg(eq, targetSpot, getProxyRow);
      if (leg) out.push({ ...leg, key: enKey(eq) });
    }
    return out;
  });

  // _equityLinearLegsByKey removed (2026-09, basis-consistency fix): it
  // pre-baked each leg's effective (qty, cost) at a FIXED `strategy.spot`
  // (D3's own fix — an improvement over the even older hardwired-liveSpot
  // bug — but still not basis-consistent with whatever spot the CALLER
  // actually valued at). `_legExpPnlDisplay`'s eq branch now calls
  // `equityLinearLeg(c, spot, getProxyRow)` FRESH with its OWN `spot`
  // argument instead of reading a pre-baked map — see that function's
  // docstring (derivativesMath.js) for why passing the SAME spot as both
  // the scaling and valuation basis is what actually fixes the mixed-basis
  // bug, not just where the lookup happens.

  /** Payoff chart's "leg composition" identity — the signal OptionsPayoff
   *  uses to distinguish "same strategy, new data landed on the routine
   *  5s refetch" from "the operator actually changed the basket" (B1 fix).
   *  NOT `computeLegsKey(cleanLegs)` — that memo key embeds `ltp` for
   *  sim/draft/provisional legs (buildCleanLegs inlines it so the backend
   *  can price legs it can't fetch from a broker), so it would change on
   *  every sim/draft price tick and pulse the chart continuously in sim
   *  mode, the exact bug this fix is meant to remove.
   *
   *  Built from content (symbol:qty), not object identity, so a routine
   *  refetch — which always reassigns `strategy` to a brand-new object
   *  with the SAME leg composition — produces an IDENTICAL string and
   *  therefore does not change this derived's value (Svelte 5 skips
   *  downstream reactions when a primitive $derived's value is
   *  unchanged). Only a genuine add/remove/qty-change leg, an
   *  underlying switch, or a holdings toggle flip changes it — the
   *  former draft-toggle term is gone along with showDraftInPayoff
   *  itself (2026-10 draft-simplification). */
  const _legSignature = $derived.by(() => {
    const optLegs = (strategy?.legs || [])
      .map(/** @param {{symbol:string, qty:number}} l */ l => `${l.symbol}:${l.qty}`)
      .sort()
      .join(',');
    const eqLegs = _equityLinearLegs
      .map(l => `${l.key}:${l.qty.toFixed(2)}`)
      .sort()
      .join(',');
    return `${selectedUnderlying}|${optLegs}|${eqLegs}|H${_includeHoldings ? 1 : 0}`;
  });

  // _eqExpPnlByKey / _equityLinearLegsByKey both removed (see the
  // basis-consistency fix comment above) — `_legExpPnlDisplay`'s eq
  // branch now calls `equityLinearLeg` fresh with its own passed `spot`.
  const _mergedPayoff = $derived.by(() => {
    const base = strategy?.payoff;
    if (!Array.isArray(base) || base.length === 0) {
      const result = base || [];
      untrack(() => debugLog('payoff:merge', 'computed', {
        length: result?.length ?? 0,
        spotMin: result?.[0]?.spot,
        spotMax: result?.at?.(-1)?.spot,
      }));
      return result;
    }
    const linearLegs = _equityLinearLegs;
    if (linearLegs.length === 0) {
      untrack(() => debugLog('payoff:merge', 'computed', {
        length: base.length,
        spotMin: base[0]?.spot,
        spotMax: base.at(-1)?.spot,
      }));
      return base;
    }
    const result = base.map(/** @param {{spot:number,today_value:number,expiry_value:number}} pt */ pt => {
      let add = 0;
      for (const l of linearLegs) add += (pt.spot - l.cost) * l.qty;
      return {
        ...pt,
        today_value:  pt.today_value  + add,
        expiry_value: pt.expiry_value + add,
      };
    });
    untrack(() => debugLog('payoff:merge', 'computed', {
      length: result?.length ?? 0,
      spotMin: result?.[0]?.spot,
      spotMax: result?.at?.(-1)?.spot,
    }));
    return result;
  });

  /** Client-side intrinsic payoff stub — rendered immediately when legs
   *  are available but strategy (backend BS response) hasn't arrived yet.
   *  Uses the same `expiryPnl()` SSOT as the Legs grid's Exp P&L column:
   *    CE: (max(0, spot − K) − cost) × qty
   *    PE: (max(0, K − spot) − cost) × qty
   *    FUT/EQ: (spot − cost) × qty
   *  `today_value` is set to null so OptionsPayoff suppresses the amber today
   *  curve until the backend BS response arrives. `expiry_value` is set to the
   *  intrinsic sum — the sky-blue dashed expiry curve renders immediately.
   *
   *  Empty-legs case (cold start, no positions yet): returns a flat
   *  41-point grid at y=0 across the ±20 % spot range. This lets the
   *  payoff card render its axes + spot marker immediately when the
   *  operator picks a symbol, before any legs land — a valid and
   *  useful display (shows what the chart will look like, primes the
   *  operator to add legs).
   *
   *  Spot resolution: mirrors liveSpot's 4-tier chain but reads strategy
   *  as null (strategy hasn't loaded yet), so only tiers 3-4 matter:
   *    1. _underlyingQuotes batchQuote snapshot (30 s cadence)
   *    2. getSnapshot SSE tick for selectedUnderlying (sub-second)
   *  Both reads are wrapped in untrack() so this derived stays at the
   *  250 ms _throttledTick gate and doesn't bypass it.
   *
   *  Returns [] when spot ≤ 0 (no price data at all). Empty legs or
   *  legs with no computable payoff with a valid spot return a flat
   *  y=0 grid rather than []. Never returns null. */
  const _clientPayoffStub = $derived.by(() => {
    void _throttledTick;
    // Only the non-eq enabled legs (eq contribution needs _includeHoldings).
    // `_expired`-tagged legs (the BROADER, cache-resolvability signal —
    // see buildCandidatePositions' own comment on why it's kept separate
    // from `_expiredFrozen`) are excluded from the SPOT-DEPENDENT part of
    // the curve (they have no forward BS/intrinsic shape to compute —
    // strike/optType can't be resolved), same as before D2/D4(a). 2026-09
    // audit fix (Defect 1/2 follow-up): the NARROWER `_expiredFrozen`-
    // tagged legs' frozen value is summed separately via the shared,
    // directly-tested `sumExpiredFrozenLegsPnl` (pageLoad.js — also folds
    // in the realised portion of any leg closed earlier today) and folded
    // into EVERY grid point as a constant shift, so a root whose ENTIRE
    // F&O book is expired-but-held (this stub IS the active render path
    // for that exact scenario — `strategy` correctly wipes to null via
    // D2's fix) shows its real, non-zero exposure instead of a flat 0
    // line — OptionsPayoff always reads its Exp P&L readout directly off
    // THIS curve's `expiry_value` at the marker (2026-10-23 C1 fix, see
    // `curveAtSpot` in OptionsPayoff.svelte). A leg that's `_expired`
    // but NOT `_expiredFrozen` (BFO, cold start) contributes nothing here
    // either — excluded from BOTH `activeLegs` and the constant, matching
    // the store's own treatment of that same symbol (no new divergence).
    const activeLegs = legs.filter(l => {
      if (l._expired) return false;
      if (l.kind === 'eq') return _includeHoldings;
      return true;
    });
    const _expiredConstant = sumExpiredFrozenLegsPnl(legs);

    // Spot resolution — strategy is null at this point.
    // 2026-09 Commit 4 (single spot resolver): reads `_undLive` — the SAME
    // per-root live-tick-or-batchQuote-cache map every other Snapshot/
    // Payoff/liveSpot consumer reads — instead of independently
    // re-deriving via a third, separately-maintained batchQuote-cache +
    // getSnapshot() chain. `_undLive` itself already folds in the
    // batchQuote-cache fallback (its own Gap-B-equivalent `void
    // _quoteGeneration` read), so this stub picks up cold-start values the
    // same way _undLive does.
    // Gap A: capture selectedUnderlying BEFORE any untrack() so a symbol
    //        switch always triggers re-derive — if the lookup were inside
    //        untrack, selectedUnderlying would never be tracked.
    // Gap B: always track _quoteGeneration regardless of market state so
    //        batchQuote updates (MCX pre-open, post-open) re-trigger this
    //        derived even when _throttledTick is sparse. Kept here too
    //        (in addition to _undLive's own) since `legs`/`activeLegs`
    //        above are the derived's OTHER reactive dependency and this
    //        preserves the exact prior re-derive cadence.
    const spot = (() => {
      void _quoteGeneration;            // Gap B: always track
      const _sel = selectedUnderlying;  // Gap A: capture before untrack
      return untrack(() => Number(_undLive[_sel]?.ltp)) || 0;
    })();
    untrack(() => debugLog('payoff:stub', 'spot', { spot, legs: activeLegs?.length ?? 0, selectedUnderlying }));
    if (spot <= 0) return [];

    // 41-point grid from 80 % to 120 % of spot.
    const lo = spot * 0.80;
    const hi = spot * 1.20;
    const n  = 41;
    const step = (hi - lo) / (n - 1);
    /** @type {Array<{spot: number, today_value: number|null, expiry_value: number}>} */
    const out = [];

    // Empty legs → flat line at y=0 (or at `_expiredConstant`, when this
    // root's ENTIRE F&O book is expired-but-held — the GOLD/GOLDM case;
    // legs.length>0 but activeLegs.length===0). Valid + useful display:
    // axes + spot marker + P&L line at the real value. Once live legs
    // land the derived recomputes into the intrinsic curve without a
    // card unmount. `today_value` also carries `_expiredConstant` (not
    // just `expiry_value`) — an expired-and-settled contract has no more
    // time decay, so "today" and "at expiry" are the SAME frozen number.
    if (activeLegs.length === 0) {
      for (let i = 0; i < n; i++) {
        out.push({ spot: lo + i * step, today_value: _expiredConstant, expiry_value: _expiredConstant });
      }
      return out;
    }

    for (let i = 0; i < n; i++) {
      const s = lo + i * step;
      let sum = _expiredConstant;
      let anyValid = _expiredConstant !== 0;
      for (const l of activeLegs) {
        const v = expiryPnl({ ...l, kind: l.kind ?? 'fut' }, s);
        if (v != null) { sum += v; anyValid = true; }
      }
      if (!anyValid) { out.push({ spot: s, today_value: 0, expiry_value: 0 }); continue; }
      out.push({ spot: s, today_value: null, expiry_value: sum });
    }
    return out;
  });

  /** Risk overlay values — recomputed from the merged curve when eq
   *  legs are present so MAX P / MAX L / breakevens reflect the
   *  combined position (stock + option) instead of the backend's
   *  option-only numbers. When no eq legs are enabled this is a thin
   *  pass-through of `strategy.risk` so behaviour for pure-option
   *  baskets is unchanged. */
  const _mergedRisk = $derived.by(() => {
    const baseRisk = strategy?.risk;
    if (!baseRisk) return null;
    if (_equityLegs.length === 0) return baseRisk;
    const curve = _mergedPayoff;
    if (!curve.length) return baseRisk;
    // Walk the expiry curve over the displayed range.
    let maxP = -Infinity, maxL = Infinity;
    for (const pt of curve) {
      const v = pt.expiry_value;
      if (v > maxP) maxP = v;
      if (v < maxL) maxL = v;
    }
    // Breakevens: linear-interpolate every zero-crossing along the
    // expiry curve. Stable for monotonic and piecewise-linear segments.
    const breakevens = [];
    for (let i = 1; i < curve.length; i++) {
      const a = curve[i - 1], b = curve[i];
      const av = a.expiry_value, bv = b.expiry_value;
      if ((av <= 0 && bv >= 0) || (av >= 0 && bv <= 0)) {
        if (av === bv) continue;
        const t = -av / (bv - av);
        breakevens.push(a.spot + t * (b.spot - a.spot));
      }
    }
    return { ...baseRisk, max_profit: maxP, max_loss: maxL, breakevens };
  });

  // Guard-zero vs genuinely-computed-zero (EV/Greeks chips, operator
  // audit): `_gbs_greeks()`/`expected_value()` (backend/api/algo/
  // derivatives.py) return a literal 0.0 for gamma/theta/vega/rho/EV
  // whenever T<=0 — a mathematical GUARD for "nothing left to decay",
  // never a real computation. Delta is the one exception: it keeps a
  // real intrinsic-direction value (+1/-1/0) at T=0, which is still
  // meaningful. Before this, that guard-0.0 rendered identically to a
  // genuinely-computed exact zero, which is misleading — an operator
  // can't tell "this position is Greeks-neutral" from "the backend
  // didn't compute real Greeks for this leg". Gated on
  // `strategy.days_to_expiry` (already in the payload — the same
  // strategy-level DTE value the MCX-close-time-aware freeze logic
  // elsewhere in this app reads), not a frontend clock, and with no
  // backend contract change: `OptionGreeks`/`StrategyRisk.ev` are
  // plain non-nullable `float` in the schema and feed other consumers
  // (positions.py's per-position Greeks enrichment, the option-chain
  // snapshot IV/Greeks) that must keep getting real numbers — scoped
  // narrowly to this one display path only.
  //
  // Known simplification: a multi-expiry basket's `days_to_expiry`
  // reflects only the min/shared OPTION expiry, so a still-live
  // later-expiry leg would also read '—' here. `expected_value()`'s
  // own backend computation already has this same simplification (one
  // shared `T_yrs_shared` for the whole curve), so this introduces no
  // new imprecision beyond what EV's real number already carries.
  const _allLegsAtExpiry = $derived(!!strategy && Number(strategy.days_to_expiry ?? NaN) <= 0);
  /** `strategy.aggregate_greeks` with the directionless Greeks (never
   *  delta) nulled once every leg has reached T<=0. Feeds `_mergedGreeks`
   *  below, so every consumer (the header chip row, the Risk & EV /
   *  Greeks cards, and the Legs-grid TOTAL row's Σ Δ/Γ/Θ/𝒱 columns —
   *  all three read `_mergedGreeks` already) gets the fix from this one
   *  source. */
  const _baseGreeksDisplay = $derived.by(() => {
    const g = strategy?.aggregate_greeks;
    if (!g || !_allLegsAtExpiry) return g;
    return { ...g, gamma: null, theta: null, vega: null, rho: null };
  });
  /** `strategy.risk.ev` / `.ev_pct` nulled once every leg has reached
   *  T<=0 — same guard-zero distinction as `_baseGreeksDisplay` above.
   *  Feed `_mergedEv` / `_mergedEvPct` below (both already fall back to
   *  these bases whenever `dte<=0` short-circuits their own merged-curve
   *  recompute, so no second check is needed there). */
  const _baseEvDisplay = $derived(_allLegsAtExpiry ? null : (strategy?.risk?.ev ?? null));
  const _baseEvPctDisplay = $derived(_allLegsAtExpiry ? null : (strategy?.risk?.ev_pct ?? null));

  // Sprint D fix (audit cross-symbol #1): re-derive EV + POP over the
  // MERGED curve when proxy/equity legs are layered. Pre-fix the chart
  // displayed `strategy.risk.pop` and `strategy.risk.ev` directly from
  // the backend, which only saw the option legs — so a GOLDBEES proxy
  // hedged short straddle showed option-only POP/EV unchanged after
  // the equity leg shifted the payoff curve.
  //
  // Math mirrors backend/api/algo/derivatives.py — JS port:
  //   _normCdf  — Abramowitz & Stegun 7.1.26 approximation
  //   _probAbove(S, K, T, σ) — P(S_T ≥ K) under risk-neutral lognormal
  //   _expectedValueOnCurve — trapezoid ∫ expiry_value × pdf
  //   _multilegPopOnCurve — sum over contiguous profit segments
  /** EV recomputed over the merged curve. Falls back to the backend's
   *  strategy.risk.ev when no eq legs are present (zero overhead) or
   *  when prereqs are missing. */
  const _mergedEv = $derived.by(() => {
    const baseEv = _baseEvDisplay;
    if (_equityLegs.length === 0) return baseEv;
    const S     = Number(strategy?.spot || 0);
    const dte   = Number(strategy?.days_to_expiry || 0);
    const sigma = Number(strategy?.iv_proxy || 0);
    if (S <= 0 || dte <= 0 || sigma <= 0) return baseEv;
    const T = dte / 365.0;
    const ev = _expectedValueOnCurve(_mergedPayoff, S, T, sigma);
    return Number.isFinite(ev) ? ev : baseEv;
  });
  /** POP recomputed over the merged curve. Same fallback shape as EV. */
  const _mergedPop = $derived.by(() => {
    const basePop = strategy?.risk?.pop ?? null;
    if (_equityLegs.length === 0) return basePop;
    const S     = Number(strategy?.spot || 0);
    const dte   = Number(strategy?.days_to_expiry || 0);
    const sigma = Number(strategy?.iv_proxy || 0);
    if (S <= 0 || dte <= 0 || sigma <= 0) return basePop;
    const T = dte / 365.0;
    const pop = _multilegPopOnCurve(_mergedPayoff, S, T, sigma);
    return pop !== null && Number.isFinite(pop) ? pop : basePop;
  });
  /** EV-as-pct-of-cost when eq legs are layered. Back-derives the
   *  underlying |cost| basis from the backend's
   *  `base.ev_pct = base.ev / |cost| × 100` identity, then rescales
   *  with the merged EV. Returns null when prereqs are absent or the
   *  base values can't be inverted (ev=0). */
  const _mergedEvPct = $derived.by(() => {
    const baseEvPct = _baseEvPctDisplay;
    if (_equityLegs.length === 0 || baseEvPct == null) return baseEvPct;
    const baseEv = Number(strategy?.risk?.ev ?? 0);
    const mergedEv = _mergedEv;
    if (!baseEv || mergedEv == null) return baseEvPct;
    return mergedEv * baseEvPct / baseEv;
  });

  /** Aggregate Greeks with the equity-holding contribution layered on.
   *  Long stock has delta = +1 per share, gamma/theta/vega/rho = 0
   *  (linear payoff, no convexity, no decay, no IV/rate sensitivity).
   *  Short stock contributes -1 per share. Sold-today rows contribute
   *  ZERO across all Greeks — the realised P&L is locked in, there's
   *  no go-forward position to risk-manage.
   *
   *  Pass-through when no eq legs are enabled (preserves
   *  strategy.aggregate_greeks identity). */
  const _mergedGreeks = $derived.by(() => {
    const base = _baseGreeksDisplay;
    if (!base) return null;
    const linearLegs = _equityLinearLegs;
    if (linearLegs.length === 0) return base;
    let extraDelta = 0;
    for (const l of linearLegs) extraDelta += l.qty;
    if (extraDelta === 0) return base;
    return { ...base, delta: Number(base.delta || 0) + extraDelta };
  });

  // Auto-trigger strategy analytics whenever the leg set changes — no
  // explicit Analyze button needed. Also re-runs when the Holdings
  // toggle flips so the equity-only synth path (or its absence)
  // takes effect immediately.
  $effect(() => {
    void legs;
    void _includeHoldings;
    untrack(() => loadStrategy());
  });

  // ── Option-chain picker (Strategy mode) ───────────────────────────
  // Lets the operator browse strikes for a given underlying + expiry
  // and add legs by clicking CE / PE buttons next to each strike. Pulls
  // the contract universe from the instruments cache (already loaded
  // for /console autocomplete) — no extra API round-trips.
  let instrumentsReady = $state(false);
  // True once the hedge-proxy table has resolved on mount. The proxy
  // derivations (_hedgeOpportunities, candidatePositions eq merge) read
  // this so they re-trigger after the async fetch lands; without it,
  // the page would render with an empty proxy cache and never refresh.
  let proxyTableReady  = $state(false);

  // `_quickKeyOpt`/`_quickKeyFut` build the dedupe/toast key for a
  // basket leg; `_mergeIntoBasket` is the shared bump-lots-on-dupe
  // helper. The only caller left is SymbolPanel's `onAddToBasket`
  // callback further down this file.
  function _quickKeyOpt(strike, optType) { return `o:${strike}:${optType}`; }
  function _quickKeyFut(sym)             { return `f:${sym}`; }

  /** Merge an incoming leg into the existing basket if a leg with
   *  the same symbol AND same side already exists — bump its lots
   *  rather than appending a duplicate pill. Returns true when a
   *  merge happened (caller flashes the dedupe toast on the
   *  existing cell), false otherwise. */
  function _mergeIntoBasket(/** @type {{sym:string, side:'BUY'|'SELL', lots:number}} */ incoming) {
    const idx = chainBasket.findIndex(b =>
      b.sym === incoming.sym && b.side === incoming.side);
    if (idx < 0) return false;
    chainBasket = chainBasket.map((b, i) =>
      i === idx ? { ...b, lots: (b.lots || 0) + (incoming.lots || 1) } : b);
    return true;
  }

  // ── Chain basket — staged legs awaiting one-shot submit ───────────
  // Each leg carries its OWN chase aggressiveness, surfaced on the
  // pill as C[L|M|H]. Defaults to 'low' for quick-adds; OrderTicket
  // submissions through "+ Basket" pass the operator's picked agg.
  /** @type {Array<{
   *   key: string,
   *   side: 'BUY'|'SELL',
   *   sym: string,
   *   exchange: string,
   *   lots: number,
   *   lotSize: number,
   *   product: string,
   *   limit: number,
   *   chaseAgg: 'low'|'med'|'high',
   * }>} */
  let chainBasket    = $state([]);
  let basketError    = $state('');
  // basketPlacing / basketProgress / basketJustDone — removed 2026-11-27
  // (audit finding, dead code). They existed ONLY to support this
  // page's own local `placeBasket()`, which had ZERO callers anywhere
  // in this file (confirmed via grep — not exported, not referenced
  // from any `onclick`/markup) and, separately, carried a real
  // money-safety bug: `quantity: leg.lots * leg.lotSize` sent CONTRACTS
  // to `/api/orders/ticket`, which expects LOTS for F&O — had this ever
  // been wired to a button, every leg would have placed at `lotSize`×
  // the intended size. Real basket submission on this page goes through
  // `<SymbolPanel>`'s own submit flow (see `ticketProps`/`onSubmit`
  // below); `chainBasket`/`basketError` stay — they're written by the
  // SEPARATE `onAddToBasket` callback further down and read by the
  // basket-pill rendering, both unrelated to the deleted function.

  /** Underlyings the chain picker offers, in priority order:
   *  1. The page's currently-selected underlying (the operator's
   *     anchor — first thing they see).
   *  2. Underlyings already on the operator's loaded book (positions
   *     and holdings).
   *  3. Common indices + MCX commodities — quick-access bucket so
   *     the operator can pivot to a new instrument without typing.
   *  4. Everything else from the instruments cache, alphabetical.
   *  Re-derives whenever the page's selectedUnderlying, positions,
   *  or instrumentsReady changes — the chain picker always reflects
   *  the freshest book without a manual refresh. */
  const _COMMON_INDICES_AND_COMMODITIES = POPULAR_UNDERLYINGS;
  // Static slice of the chain-picker universe — common indices /
  // commodities + every underlying from the instruments cache. Depends
  // only on `instrumentsReady`, so the ~5 k-entry universe scan runs
  // ONCE after the cache warms, not on every 30 s positions poll
  // (which was the prior cost — re-scanning the full Kite dump just to
  // surface a dropdown the operator isn't even looking at).
  const _staticUnderlyingChoices = $derived.by(() => {
    if (!instrumentsReady) return /** @type {string[]} */ ([]);
    const seen = new Set();
    /** @type {string[]} */
    const out = [];
    for (const u of _COMMON_INDICES_AND_COMMODITIES) {
      const k = String(u || '').toUpperCase();
      if (k && !seen.has(k)) { seen.add(k); out.push(k); }
    }
    for (const u of suggestUnderlyings('', 100000)) {
      const k = String(u || '').toUpperCase();
      if (k && !seen.has(k)) { seen.add(k); out.push(k); }
    }
    return out;
  });
  // Dynamic prefix — currently-selected underlying + everything held.
  // Cheap to rebuild on each positions poll.
  const underlyingChoices = $derived.by(() => {
    if (!instrumentsReady) return [];
    const seen = new Set();
    /** @type {string[]} */
    const out = [];
    const push = (/** @type {string|null|undefined} */ u) => {
      if (!u) return;
      const k = String(u).toUpperCase();
      if (seen.has(k)) return;
      seen.add(k);
      out.push(k);
    };
    push(selectedUnderlying);
    for (const p of positions) {
      push(String(p.symbol || '').replace(/\d.*$/, ''));
    }
    for (const u of _staticUnderlyingChoices) push(u);
    return out;
  });

  // Order-ticket state — chain clicks open the reusable
  // <SymbolPanel> modal; on DRAFT submit we append to drafts.
  /** @type {any} */
  let ticketProps = $state(null);
  function openTicket(/** @type {any} */ p) { ticketProps = { defaultTab: 'ticket', ...p }; }

  function closeTicket() { ticketProps = null; }

  // Chain "+" handlers — open the OrderTicket pre-filled. The ticket
  // routes back here via onSubmit when the operator confirms; in
  // DRAFT mode we just push onto the drafts array (the existing
  // strategy auto-recompute picks it up).
  // Account hand-off: pre-select when the operator filtered to one
  // account; otherwise leave blank and let the ticket force a pick.
  // The ticket itself owns the dropdown UI, so pages just pass the
  // candidate list + an optional default.
  /** Account name "looks real" — i.e. it's not the masked `ZG####`
   *  form that non-admin sessions see on positions/holdings. The
   *  OrderTicket needs the real account_id to route correctly, so
   *  we filter masked entries out of any default-pick logic. */
  function _isRealAccount(/** @type {string|null|undefined} */ a) {
    return !!(a && !String(a).includes('#'));
  }
  function _ticketAccountDefault() {
    // Filter is a leg filter, not an order-routing hint. Only seed when
    // the choice is unambiguous: exactly one real account is on the
    // page, or the operator's filter picks exactly one. Otherwise
    // leave blank so the OrderTicket modal's own picker forces a
    // deliberate choice.
    if (selectedAccounts.length === 1 && _isRealAccount(selectedAccounts[0])) {
      return selectedAccounts[0];
    }
    if (realAccounts.length === 1) return realAccounts[0];
    return '';
  }
  /** Pre-fill account when the row already names one. Falls back
   *  to the page-level default. Masked (`ZG####`) values get
   *  filtered so the ticket never seeds with an unroutable
   *  account. */
  function _rowTicketAccount(/** @type {{account?: string}} */ c) {
    const fromRow = String(c.account || '').trim();
    if (_isRealAccount(fromRow)) return fromRow;
    return _ticketAccountDefault();
  }

  /** Click-on-row handler — opens the OrderTicket pre-filled to
   *  close the row's position. Skipped for drafts (no real
   *  exposure to close) and zero-qty rows (already closed —
   *  sorted to end of list, included for visibility). The
   *  checkbox inside the row stops propagation so its toggle
   *  doesn't double-fire as a close. */
  async function closePosition(/** @type {any} */ c) {
    if (!c?.symbol || c.source === 'draft') return;
    // Effective qty for the close ticket. When the row came from the
    // Close tab's netting pass, `_residualQty` carries the un-netted
    // remainder — that's what actually needs closing, not the gross
    // position. Falls back to c.qty for ordinary Legs-tab rows.
    const effectiveSignedQty = c._residualQty != null
      ? Number(c._residualQty)
      : Number(c.qty || 0);
    const qty = Math.abs(effectiveSignedQty);
    if (!qty) return;       // already closed (or fully netted)
    // D2 fix (2026-09): loadInstruments() is memoized (see
    // frontend/src/lib/data/instruments.js) so this is a no-op once the
    // cache is warm, but rescues a close click that lands before the
    // cache has loaded — without it, `inst` resolves to null, lot size
    // falls back to a bogus 1, and OrderTicket sends the raw contract
    // count as if it were lots (a many-times oversize CLOSE order).
    await loadInstruments().catch(() => {});
    const inst = getInstrument(String(c.symbol).toUpperCase());
    const lot  = Number(inst?.ls) || 0;
    openTicket({
      symbol:   c.symbol,
      exchange: inst?.e || 'NFO',
      side:     effectiveSignedQty < 0 ? 'BUY' : 'SELL',   // opposite of held
      action:   'close',
      qty,
      lotSize:  lot,
      // Pass signed qty so the OrderTicket can label the side toggle
      // as ADD / CLOSE (instead of BUY / SELL) — operator thinks in
      // "I want to close this position" terms when clicking on a
      // current position row.
      currentQty: effectiveSignedQty,
      accounts: ticketAccounts,
      account:  _rowTicketAccount(c),
      // 2026-11 real-money audit fix — pass the row's own REAL product
      // (MIS/NRML/CNC) so the close ticket targets the SAME product the
      // position is actually held in. `c.product` comes from
      // `buildPositionRowFromBroker`; `undefined` falls back to
      // OrderTicket's own default when genuinely unknown.
      product:  c.product || undefined,
    });
  }

  /** Click handler for draft rows — opens OrderTicket pre-filled in
   *  PAPER mode (LIVE pill available too) so the operator can
   *  convert a draft into a real order. The draft's id is stashed
   *  on ticketProps; onTicketSubmit removes the draft from drafts[]
   *  on a successful PAPER / LIVE submit, so the operator doesn't
   *  end up with both a draft AND a real position for the same leg. */
  async function executeDraft(/** @type {any} */ c) {
    if (c.source !== 'draft' || !c.symbol) return;
    // Await the instruments cache before resolving lot size / exchange
    // (2026-10-23 fix — this function never awaited `loadInstruments()`,
    // unlike its close-path sibling `handleCloseFromRow` a few lines up,
    // so a click landing before the cache warmed always missed and fell
    // to the hardcoded 'NFO' default below). No-op once the cache is
    // already warm.
    await loadInstruments().catch(() => {});
    const sym  = String(c.symbol).toUpperCase();
    const inst = getInstrument(sym);
    const lot  = Number(inst?.ls || 1);
    // 2026-11-04 fix (operator: "basically the draft position details
    // to be used to place the order in the same direction") — this used
    // to always default to 1 lot regardless of the draft's recorded
    // size. Now carries over the draft's own unsigned contract qty
    // (same units `OrderTicket`'s `qty` prop expects — raw contracts,
    // not lots; `payoffDrafts` entries store signed contracts, same
    // convention as MarketPulse's mirror of this flow,
    // `_openTicketFromDraftRow`). Falls back to one lot only when the
    // draft's own qty is missing/zero.
    const qty  = Math.abs(Number(c.qty) || 0) || lot;
    const side = Number(c.qty || 0) < 0 ? 'SELL' : 'BUY';
    // 2026-11-04 fix — prefer the draft's OWN account (threaded through
    // via `draft_account`, see `pageLoad.js`'s draft-candidate push)
    // over the page's default. Falls back to the page default when the
    // draft was never assigned a specific account.
    const acct = (c.draft_account && String(c.draft_account).trim())
                   || _ticketAccountDefault();
    // Exchange resolution (2026-10-23 fix, live incident: a hardcoded
    // 'NFO' default here reached OrderTicket as a misleading hint on an
    // instruments-cache miss — an MCX GOLD option showed the generic
    // "Market closed" warning while MCX was genuinely open). OrderTicket
    // itself now does a root-based rescue as a last resort before
    // trusting this hint, but resolve it here too so the hint is never
    // actively wrong when the cache IS warm for the contract's root
    // future even though the option row itself missed.
    const _draftRoot = sym.match(/^([A-Z]+)/)?.[1] || '';
    const _draftRootFut = _draftRoot ? findNearestFuture(_draftRoot) : null;
    openTicket({
      symbol:    sym,
      exchange:  inst?.e || _draftRootFut?.e || 'NFO',
      side,
      action:    'open',
      qty,
      lotSize:   lot,
      price:     c.avg_cost != null && c.avg_cost !== ''
                   ? Number(c.avg_cost) : undefined,
      accounts:  ticketAccounts,
      account:   acct,
      // defaultMode + availableModes removed (Wave C); navbar's
      // executionMode store decides mode for the modal.
      _draftId:  c.draftId,
      // Draft → real promotion (2026-10, addendum 4): only Ticket/Chart
      // may be active — Chain and CLI don't apply to a single-leg
      // what-if promotion. SymbolPanel falls back to allowedTabs[0]
      // ('ticket') for any unresolved default, which is exactly what
      // this flow wants.
      allowedTabs: ['ticket', 'chart'],
    });
  }

  /** True when `anchor.resolvedTs` is a genuinely resolved, tradable
   *  MCX/CDS dated future — the ONLY case this click affordance targets
   *  (operator: trading the underlying future from a virtual-root cell).
   *  Deliberately scoped to MCX/CDS only, excluding every other
   *  exchange outright — an NSE/NFO index underlying (e.g. NIFTY, whose
   *  resolved symbol is a spot index ticker, not a cash-tradable
   *  instrument) or a plain NSE equity underlying is NOT a "virtual
   *  root" in the first place and is out of scope for this fix; see
   *  `isVirtualRootShape`'s own doc for why the exchange check must
   *  come first.
   *
   *  False for the cold-cache/unresolvable stub case where
   *  `resolveUnderlying()` (resolveUnderlying.js) falls back to the
   *  bare commodity/currency root as `tradingsymbol` (no nearest future
   *  found yet) — `isVirtualRootShape()` (rootOf.js) is the shared
   *  "still a bare virtual root, not a real dated contract" test,
   *  also used by MarketPulse.svelte's own ticket-open guard
   *  (`_resolveRowTicketSymbol`). A real dated contract (e.g.
   *  "GOLD26DECFUT") always carries digits, so this never
   *  false-rejects one. A CDS root with no nearest future resolves to
   *  `exchange: ''` (resolveUnderlying.js returns `null` for that
   *  case), which the exchange check above also correctly excludes. */
  function _anchorIsTradable(/** @type {any} */ anchor) {
    if (!anchor?.resolvedTs) return false;
    const exch = String(anchor.exchange || '').toUpperCase();
    if (exch !== 'MCX' && exch !== 'CDS') return false;
    return !isVirtualRootShape(anchor.resolvedTs, exch);
  }

  /** Click/keyboard handler for the Legs-grid underlying-anchor row
   *  (`legsUnderlyingAnchor` — the virtual-root underlying-spot row,
   *  e.g. "GOLD" standing in for the real dated contract
   *  "GOLD26DECFUT"). Opens the OrderTicket on the resolved REAL
   *  contract so the operator can trade the underlying future
   *  directly, same affordance a held leg row already gives (operator:
   *  clicking a virtual-root symbol cell should open the order panel
   *  the same way a real symbol already does). No-op when there's no
   *  real tradable contract to open yet — see `_anchorIsTradable`.
   *
   *  D2-lesson guard (same class of bug as `closePosition`/
   *  `executeDraft` above): awaits the instruments cache and confirms a
   *  real `getInstrument()` hit before opening, passing the resolved
   *  `lotSize` through — a resolved-but-still-uncached contract (rare,
   *  a genuine edge beyond the cold-cache stub `_anchorIsTradable`
   *  already rejects) skips rather than opens with an unknown lot size. */
  async function openAnchorTicket(/** @type {any} */ anchor) {
    if (!_anchorIsTradable(anchor)) return;
    await loadInstruments().catch(() => {});
    const sym = String(anchor.resolvedTs).toUpperCase();
    const inst = getInstrument(sym);
    if (!inst) return;
    openTicket({
      symbol:     sym,
      exchange:   anchor.exchange,
      defaultTab: 'ticket',
      lotSize:    Number(inst.ls) || 0,
      accounts:   ticketAccounts,
      account:    _ticketAccountDefault(),
    });
  }

  // Ticket → drafts: signed qty (BUY = +qty, SELL = −qty) so the
  // existing payoff math keeps working. Auto-aligns the page
  // underlying so the new draft surfaces in candidates immediately.
  // PAPER / LIVE submits when ticketProps carries _draftId clear the
  // matching draft so the operator doesn't end up with both.
  function onTicketSubmit(/** @type {any} */ payload) {
    if (payload.mode === 'paper' || payload.mode === 'live') {
      const did = ticketProps?._draftId;
      if (did != null) {
        // Fixed 2026-10 (same batch as MarketPulse's new click-to-convert
        // entry point) — this used to filter ONLY the local drafts[]
        // array by numeric id, which silently no-ops for a payoffDrafts-
        // origin draft (did is the string 'pd_<backend id>' set by
        // executeDraft() from _allDrafts). A draft added via OrderTicket's
        // "Add to Payoff" button, then promoted to a real order from
        // THIS page's own executeDraft() flow, never got cleaned up.
        // removeDraft() already handles both id shapes (see its own
        // docstring) — reuse it instead of duplicating the branch here.
        removeDraft(did);
      }
      // Non-blocking completion notification — surfaces order_id +
      // status without making the operator close the OrderTicket modal
      // or lose their place in the chain. Auto-dismisses in 5 s;
      // operator can click to dismiss earlier.
      _pushOrderToast(payload);
      return;
    }
    if (payload.mode !== 'draft') return;
    const signedQty = payload.side === 'BUY'
      ? Math.abs(Number(payload.quantity || 0))
      : -Math.abs(Number(payload.quantity || 0));
    drafts = [...drafts, {
      id:       ++_draftSeq,
      symbol:   String(payload.symbol),
      qty:      signedQty,
      avg_cost: payload.price != null ? Number(payload.price) : '',
      ltp:      '',
    }];
    // Fallback target when no underlying is selected yet — same value
    // the removed `chainUnderlying` mirror used to hold one tick later
    // (`underlyingChoices[0]` already is "selectedUnderlying when set,
    // else the operator's first book underlying, else a static choice";
    // already uppercased by `underlyingChoices`'s own `push()`).
    if (!selectedUnderlying && underlyingChoices[0]) {
      selectedUnderlying = underlyingChoices[0].toUpperCase();
    }
  }

  // Position lists for the picker. Carries avg_cost + ltp so that
  // the strategy leg-builder can ship them inline (sim legs need this
  // because the backend can't fetch their ltp from the broker).
  //
  // 2026-09 Commit 2 completion (single row-source unification): seeded
  // synchronously from `portfolioStore.positions.rows` at component-init
  // time (not `$state([])`) — positionsStore's Tier-2 localStorage cache
  // is hydrated synchronously at MODULE-EVALUATION time (dataStore.svelte.js
  // `_initFromCache()`, well before this component mounts), so this already
  // paints real data on a cold tab reopen without needing the page's own
  // sessionStorage restore of `positions` (see _loadCache() below, which no
  // longer restores this field). buildPagePositionRows/buildSimPositionRows
  // (pageLoad.js) are the single shared transform used here, in the
  // book-poller propagation effect below, and in loadPositions().
  /** @type {Array<{symbol:string, account:string, qty:number, source:string, avg_cost:number|null, ltp:number|null, prev_close:number|null, pnl:number, day_change_val:number, overnight_quantity:number, realised:number, day_buy_quantity:number, day_sell_quantity:number, day_buy_value:number, day_sell_value:number, prev_settlement_pnl?:number|null}>} */
  let positions = $state(buildPagePositionRows(portfolioStore.positions.rows, []));

  /** Per-row "EV" column value (§5 EV fix) — real merged EV for the
   *  currently-selected underlying when a strategy is loaded (matches the
   *  Payoff overlay's EV chip), Exp P&L as a proxy for every other root
   *  (no per-underlying EV without a loaded strategy for that root).
   *  Shared by the row template AND _snapshotTotalEvFull below so TOTAL
   *  equals the sum of the visible rows BY CONSTRUCTION — matches what
   *  the column tooltip claims. (Previously _snapshotTotalEvFull computed
   *  `base − _legsExpPnlTotal + mergedEv`, where `base` no longer
   *  contained exactly `_legsExpPnlTotal` for the selected underlying
   *  after the §5 filtered-per-root Exp P&L fix, leaving a residual
   *  error term — and it added mergedEv even when the selected
   *  underlying wasn't among the displayed rows.) */
  function _rowEvFor(/** @type {string} */ underlying) {
    // _strategyStale gate (same pattern as the OptionsPayoff overlay's
    // `payoffDisplay`): for the WHOLE fetch duration between
    // selectedUnderlying changing and loadStrategy({clear:true}) landing
    // (not "one render frame" — see _strategyStale's own comment),
    // `strategy` (and therefore _mergedEv) still holds the PREVIOUS
    // root's data. Without this gate that stale EV briefly displays on
    // the NEW root's row (and sums into TOTAL) before the real fetch
    // completes.
    if (underlying === selectedUnderlying && !_strategyStale && _mergedEv != null) return _mergedEv;
    // Exp P&L proxy — delegates to _rowExpPnlFor rather than indexing
    // _filteredExpPnlByRoot directly, so this fallback always matches
    // whatever the Exp P&L column itself shows for the same row.
    // _rowExpPnlFor no longer special-cases the selected underlying
    // (item-3 fix, round 4) so this is now the SAME filtered per-root
    // reduction for every row, selected or not.
    return _rowExpPnlFor(underlying);
  }

  const _snapshotTotalEvFull = $derived.by(() =>
    _byUnderlyingTotals.reduce((s, g) => s + _rowEvFor(g.underlying), 0)
  );

  /** Raw broker holdings keyed by symbol. When the operator picks an
   *  underlying that they ALSO hold the cash equity for, the holding
   *  appears as a long-equity leg in candidatePositions so the payoff
   *  curve reflects covered calls / hedges correctly.
   *
   *  2026-09 Commit 6 (single holdings source): seeded synchronously from
   *  `portfolioStore.holdings.rows` at component-init, same pattern as
   *  `positions` (Commit 2 completion) — positionsStore/pulseHoldingsStore's
   *  Tier-2 localStorage cache hydrates at module-eval time, before mount,
   *  so this already paints real data on a cold tab reopen. `_lastDervHold`
   *  (the page's own last-known-good tracker for a direct holdingsStore
   *  fetch) and its tracking effect were removed for the same reason
   *  `_lastDervPulsePos` was removed from `positions` — portfolioStore's
   *  own SWR/degraded freeze already covers it. */
  /** @type {Array<{symbol:string, account:string, qty:number, avg_cost:number|null, ltp:number|null, prev_close:number|null, pnl:number, day_change_val:number}>} */
  let holdings = $state(buildPageHoldingRows(portfolioStore.holdings.rows));
  /** Per-account totals of the rows the page FILTERS OUT of `positions`
   *  (equity intraday) and `holdings` (derivative-looking). The
   *  navbar PositionStrip sums every row from /api/positions +
   *  /api/holdings without any F&O / equity filter; the page only
   *  carries F&O rows for the per-underlying display. To keep the
   *  Snapshot TOTAL row in sync with the strip when no account
   *  filter is picked, the snapshot derivation adds these excluded
   *  totals back. Keyed by account so an account-filter still
   *  partitions correctly.
   *  Operator: "still snapshot totals not in sync with nav strip numbers." */

  /** Real (unmasked) broker account IDs from /api/accounts/. Loaded
   *  separately from positions because /positions masks the account
   *  field for non-admin signed-in users (server-side mask_column),
   *  which would leave the OrderTicket with un-tradeable "ZG####"
   *  options. The /accounts endpoint is jwt-guarded but doesn't
   *  mask, so any signed-in user gets the real account_ids and the
   *  ticket can route the order to the right Kite handle.
   *
   *  Stays empty for anonymous demo sessions — the OrderTicket
   *  routes such orders through the demo paper-engine path which
   *  doesn't need a real account anyway. */
  /** @type {string[]} */
  let realAccounts = $state([]);

  /** ID of the user's default watchlist — populated on mount so chain
   *  rows can drop a "+W" button that adds the strike to the right
   *  list with zero extra clicks. Stays null on demo / unauthenticated
   *  sessions and the button hides. */
  let defaultWatchlistId = $state(/** @type {number | null} */ (null));
  /** F&O-eligible underlying roots extracted from pinned (is_pinned / is_global)
   *  watchlists. Drives Tier 4 in the underlying picker — pinned lists come before
   *  regular lists so the operator's curated symbols appear first. Stays [] until
   *  instruments are ready (getOptionUnderlyingLot needs the instruments cache). */
  let _pinnedWatchlistRoots = $state(/** @type {string[]} */ ([]));
  /** F&O-eligible underlying roots from non-pinned operator watchlists.
   *  Drives Tier 5 in the underlying picker — appears after pinned watchlist
   *  roots and before the static POPULAR_UNDERLYINGS fallback. */
  let _regularWatchlistRoots = $state(/** @type {string[]} */ ([]));

  async function loadRealAccounts() {
    try {
      const r = await fetchAccounts();
      const list = (r?.accounts || [])
        .map(/** @param {any} a */ (a) => String(a?.account_id || ''))
        .filter(Boolean);
      realAccounts = sortAccountsBy(list, getAccountOrderMap());
    } catch (_) {
      // 401 / 403 (anonymous demo on prod) — keep realAccounts
      // empty; the ticket falls back to the masked accountChoices.
      realAccounts = [];
    }
  }

  /** Extract F&O-eligible underlying roots from a list of tradingsymbols.
   *  Bare equity/index symbols (NIFTY, RELIANCE) are checked directly via
   *  getOptionUnderlyingLot. Derivative symbols (CRUDEOIL26JUNFUT) are
   *  decomposed and their root is checked. Requires instruments cache to be
   *  warm — call only after loadInstruments() has resolved.
   * @param {string[]} syms */
  function _extractFOUnderlyingRoots(syms) {
    const roots = new Set();
    for (const sym of syms) {
      const s = sym.toUpperCase().replace(/\s+/g, '');
      if (!s) continue;
      if (getOptionUnderlyingLot(s) > 0) { roots.add(s); continue; }
      const d = decomposeSymbol(s);
      if (d?.root && getOptionUnderlyingLot(d.root) > 0) roots.add(d.root);
    }
    return Array.from(roots).sort();
  }

  async function loadDefaultWatchlist() {
    try {
      const result = await loadWatchlistSymbols();
      const lists = result.lists ?? [];
      const def = lists.find(/** @param {any} l */ (l) => l?.is_default) ?? lists[0];
      if (def) defaultWatchlistId = Number(def.id);
      _pinnedWatchlistRoots  = _extractFOUnderlyingRoots(result.pinnedSyms ?? []);
      _regularWatchlistRoots = _extractFOUnderlyingRoots(result.regularSyms ?? []);
    } catch (_) {
      // Demo / unauthenticated — leave null; the "+W" button hides.
      defaultWatchlistId = null;
    }
  }

  /** Generic "add this symbol to the default watchlist" — used by
   *  the SymbolActions component on the Candidates rows. Doesn't
   *  need a strike/optType because it acts on a resolved
   *  tradingsymbol directly. */
  async function addSymbolToWatchlist(
    /** @type {string} */ sym,
    /** @type {string|undefined} */ exchange,
  ) {
    if (defaultWatchlistId == null) throw new Error('No default watchlist');
    await addWatchlistItem(defaultWatchlistId, String(sym), exchange || 'NFO');
  }

  /** Account list to feed the OrderTicket — prefers the unmasked
   *  /api/accounts/ result; falls back to whatever's on the loaded
   *  positions (which may be masked for non-admin sessions). */
  const ticketAccounts = $derived(
    realAccounts.length ? realAccounts : accountChoices.map(String)
  );

  // Surface a banner when /api/positions fails so the operator sees
  // WHY the page is empty (instead of an opaque "no candidates" hint).
  // Consecutive-failure gate: mirror the _stratFails pattern — suppress
  // the banner on a single transient hiccup (page open during a brief
  // backend hiccup, race with book-poller's in-flight, etc.) and only
  // escalate after 2+ consecutive failures.
  let positionsLoadErr = $state('');
  let _posLoadFails = 0;
  // When broker health is confirmed green, the poll error is a snapshot lag
  // (not a genuine outage) — reset the failure counter and clear the error.
  // Only fires on green transitions; no else-branch so the poll loop that
  // also writes positionsLoadErr isn't fought by this effect.
  $effect(() => {
    if (_brokerWorstState === 'green') {
      _posLoadFails = 0;
      positionsLoadErr = '';
    }
  });
  // Latches to true after the first successful positions+holdings load.
  // Gates `_hedgeOpportunities` so it only appears in the underlying
  // picker AFTER we know which underlyings have actual derivative
  // positions — preventing the dropdown from briefly listing all
  // held stocks (hedge-opp tier) before positions arrive, then
  // replacing them with the correct option-root tier, which the
  // operator perceived as "sometimes showing all underlyings."
  let _positionsLoaded = $state(false);
  // Guard for the one-time promote logic in the auto-select $effect.
  // Set to true after the first promote fires (positions → active underlying)
  // so subsequent 5s position refreshes don't bounce the operator back to
  // the active underlying if they manually picked an inactive one (e.g. COPPER
  // for analysis). Reset is intentionally omitted — page reload is the only
  // way to re-trigger the one-time promote.
  let _autoSelectDone = $state(false);

  // Propagate book-poller updates into the local `positions` $state without
  // requiring a full loadPositions() call. 2026-09 Commit 2 completion:
  // the WRITE side reads `portfolioStore.positions.rows`/`.fresh` (the
  // single row-source, threaded through portfolioStore's own SWR/
  // degraded-freeze guard) instead of re-deriving from `positionsStore.
  // value` directly — the page no longer needs its own `_hasLiveRows`/
  // masked-empty guard, since a degraded or masked-failure read is already
  // frozen at last-known-good before it reaches `rows` (see
  // portfolioStore.svelte.js's `_portfolio` / `posFresh`).
  //
  // The TRIGGER (reactive dependency) is deliberately still
  // `positionsStore.value` itself, read OUTSIDE untrack, not
  // `portfolioStore.positions` — portfolioStore's positions slice
  // recomputes at ~4Hz during market hours (`_rootSpotCache`'s `void
  // _tick`, `_posTier2`'s `liveSnap()` calls for futures), not just at
  // book-poll cadence. Depending on it directly would re-run this effect
  // (and stamp `_positionsRefreshedAt`) on every tick instead of every
  // poll, defeating the whole point of that stamp (see the §5 comment
  // below — it exists specifically to distinguish a genuine poll from an
  // SSE tick on tab-hibernation-return). `portfolioStore.positions` is
  // read INSIDE untrack, right after the poll-cadence trigger fires, so it
  // still reflects the current (post-recompute) rows/fresh values — Svelte
  // deriveds are pull-based, not stale, when read this way.
  // Skips until _positionsLoaded is true (first full load sets the baseline).
  // Sim rows (source === 'sim') are preserved from the current positions
  // array since portfolioStore only reflects the live broker book.
  $effect(() => {
    const rawPos = positionsStore.value; // poll-cadence trigger, unchanged from before
    if (!rawPos || !_positionsLoaded) return;
    untrack(() => {
      const { rows: storeRows, fresh: storeFresh } = portfolioStore.positions;
      const simRows = positions.filter(r => r.source === 'sim');
      positions = buildPagePositionRows(storeRows, simRows);
      // §5: this propagation path also refreshes positions data (every 5s
      // via the book-poller cadence) — it must stamp _positionsRefreshedAt
      // too, not just loadPositions(). Without this, switching to a
      // position-less root can permanently stick the Payoff card in
      // "loading": loadStrategy()'s equity-only-synth branch gates the
      // strategy-wipe on _positionsFresh (< 30s since
      // _positionsRefreshedAt), and if this propagation effect is the
      // ONLY thing keeping positions current (loadPositions() not
      // re-invoked), _positionsRefreshedAt goes stale, _positionsFresh
      // stays false forever, strategy never nulls out for the new root,
      // and _strategyStale (strategy.underlying mismatch) never clears.
      //
      // R5 per-root redesign (2026-09, operator audit follow-up): stamped
      // UNCONDITIONALLY now — this is a pure RECENCY signal ("did a poll
      // cycle just run"), not a trust signal. The original gate here
      // (`if (storeFresh) ...`) conflated the two: gating recency itself
      // on the WHOLE BOOK being non-degraded meant a sustained partial
      // outage on ONE unrelated account (e.g. a Dhan circuit breaker)
      // could stop this stamp from ever advancing again, re-sticking the
      // Payoff card in "loading" for every OTHER root once >30s elapsed,
      // not just the affected account's own root. Trust is now a
      // SEPARATE, root-scoped question — see isRootPositionsTrusted
      // (pageLoad.js) at the strategy-wipe gate below, which intersects
      // ONLY the accounts relevant to the currently selected underlying
      // against positionsStore.meta.staleAccounts/fetchFailed.
      _positionsRefreshedAt = Date.now();
      // Latch (never un-set) the moment we've seen a genuinely fresh,
      // non-degraded full read — this is the legitimate remaining use of
      // the whole-book `storeFresh` signal: isRootPositionsTrusted needs
      // it to resolve the case where the current root has ZERO candidate
      // positions and no account filter is active (ambiguous otherwise —
      // "verified empty" vs "never successfully fetched").
      if (storeFresh) _hasHadFreshPositionsSnapshot = true;
    });
  });

  // Propagate a late-arriving/refreshed holdings fetch into the local
  // `holdings` $state (post-ship audit fix, R1) — mirrors the positions
  // propagation effect immediately above. `loadPositions()` reads
  // `portfolioStore.holdings.rows` synchronously, ONE TIME, without
  // awaiting `pulseHoldingsStore`'s own fetch (that store is loaded
  // independently by PositionStrip.svelte's poll cadence, per Commit 6's
  // single-holdings-source design). On a cold-start race — this page's
  // `onMount` → `loadPositions()` running BEFORE PositionStrip's own
  // pulseHoldingsStore.load() has resolved — `portfolioStore.holdings
  // .rows` was still empty at that ONE read, and nothing ever re-derived
  // `holdings` afterward: `loadPositions()` isn't re-invoked just because
  // holdings later arrived, so `holdings` stayed `[]` for the rest of the
  // session (equity/proxy legs silently missing from candidatePositions).
  $effect(() => {
    const rawHold = pulseHoldingsStore.value; // poll-cadence trigger
    if (!rawHold || !_positionsLoaded) return;
    untrack(() => {
      holdings = simActive ? [] : buildPageHoldingRows(portfolioStore.holdings.rows);
    });
  });

  // splitClosedReopened — imported from $lib/derivatives/pageLoad.js
  // (moved for cc reduction; see pageLoad.js for the full implementation + docs)

  async function loadPositions({ fresh = false } = {}) {
    // Live broker positions — route through positionsStore so NavStrip and
    // this page share one SSOT fetch. Independent fetchPositions() calls
    // caused symbolStore to be written twice per poll (once by positionsStore
    // parse, once by publishPulseQuotes here), which oscillated liveLtp for
    // MCX futures that appear as both a position and an underlying anchor.
    await positionsStore.load({ fresh });
    // Stale-while-error: always process portfolioStore.positions.rows even
    // when an error is set — portfolioStore's own SWR/degraded guard
    // already retains the last-good broker snapshot (see
    // portfolioStore.svelte.js's `_portfolio`), so the dropdown and legs
    // populate from cached data while a retry is pending rather than going
    // blank. Mirror the _stratFails pattern: show the banner only after 2+
    // consecutive failures so a single transient hiccup (deploy window,
    // book-poller race) doesn't flash a misleading red banner when the
    // connection chip is green.
    if (positionsStore.error) {
      _posLoadFails++;
      positionsLoadErr = _posLoadFails >= 2 ? positionsStore.error : '';
    } else {
      _posLoadFails = 0;
      positionsLoadErr = '';
    }

    // Sim positions — inline ltp so strategy endpoint can compute
    // analytics without an extra broker round-trip.
    /** @type {any[]} */
    let simRows = [];
    try {
      const s = await fetchSimStatus();
      simRows = buildSimPositionRows(s?.positions || []);
    } catch (_) { /* ignore */ }

    // Single row-source (2026-09 Commit 2 completion): read
    // portfolioStore.positions.rows (backed by the SAME positionsStore
    // fetch this call just triggered, threaded through the store's own
    // SWR/degraded freeze) instead of independently re-deriving from
    // positionsStore.value / a page-local pulse-store fallback here.
    // Also capture `.fresh` alongside `.rows` (R5 fix, below) — same
    // destructuring the book-poller propagation effect above already uses.
    const { rows: _posStoreRows, fresh: _posStoreFresh } = portfolioStore.positions;
    positions = buildPagePositionRows(_posStoreRows, simRows);
    // Seed underlying spot prices immediately after positions land —
    // avoids blank payoff chart on cold load (before the first interval fires).
    loadUnderlyingQuotes();

    // Cash-equity holdings — skipped in sim (sim doesn't model equity book).
    // Only EQ rows are kept; derivative holdings are picked up by positions.
    // 2026-09 Commit 6 (single holdings source): reads
    // portfolioStore.holdings.rows instead of the page's own independent
    // holdingsStore fetch — portfolioStore's `_holdTier1` already reads
    // pulseHoldingsStore.value, and the navbar's PositionStrip.svelte
    // (mounted in the persistent (algo)/+layout.svelte, so it's live on
    // every algo page including this one) already calls
    // pulseHoldingsStore.load()/holdingsStore.load() on its own poll
    // cadence — this page no longer needs its own fetch to keep the data
    // warm. `buildPageHoldingRows` threads the store's own per-holding
    // Day P&L onto each row as `_storeDayPnl` (see pageLoad.js).
    holdings = simActive ? [] : buildPageHoldingRows(portfolioStore.holdings.rows);

    _positionsLoaded   = true;
    // R5 per-root redesign (2026-09, operator audit follow-up): stamped
    // UNCONDITIONALLY — pure recency signal, mirrors the book-poller
    // propagation effect above (see its comment for the full rationale:
    // gating recency itself on the whole book's degraded state was too
    // broad, letting one unrelated account's outage permanently block
    // every OTHER root's strategy-wipe decision). Trust is now decided
    // separately, per-root, by isRootPositionsTrusted at the wipe gate.
    _positionsRefreshedAt = Date.now();
    // Latch (never un-set) — same legitimate remaining use of the
    // whole-book `fresh` signal as the propagation effect above.
    if (_posStoreFresh) _hasHadFreshPositionsSnapshot = true;
    // Freeze (not reset) the header "last refreshed" clock during closed
    // market hours — a completed poll cycle while both segments are
    // closed is a frozen-snapshot re-serve, not fresh data. Same
    // AND-gate shape as RefreshButton.svelte / tickStaleness.svelte.js.
    if (isNseOpen() || isMcxOpen()) {
      if (!positionsStore.error) lastRefreshAt.set(Date.now());
    }

    // Do NOT include enabledSymbols in the positions-poll snapshot —
    // the strategy-success path persists selections; polls must not
    // overwrite an unchecked state with an all-checked snapshot.
    _saveCache({ includeSelections: false });
  }

  // Consecutive-failure counter for loadStrategy. Suppresses the
  // error banner on a single transient hiccup (page reopen during
  // a backend redeploy, slow first response on a cold connection,
  // etc.) — only escalates after 2+ failures in a row so the user
  // sees the chart appear cleanly when the next poll succeeds.
  // $state (P2-A fix, 2026-11-29 audit follow-up): a plain `let` here
  // left `_payoffStaleReason`'s `_stratFails > 0` (LAST-KNOWN-GOOD)
  // branch non-reactive — it would compute once at declaration and
  // never recompute when a refetch later failed or recovered.
  let _stratFails = $state(0);
  // Generation counter — incremented at the start of every fetch so
  // a stale (slower) response that resolves after a newer request
  // has already started can detect itself as stale and discard its
  // result without overwriting the fresher data.
  let _stratGen = 0;

  // Memoize equity-only synth — every 5s poll calls loadStrategy. When
  // strategy is synthesized from eq legs, recomputing a fresh 41-point
  // payoff array (+ new strategy ref) on each tick triggers
  // `_mergedPayoff` / `_mergedRisk` / `_mergedGreeks` re-derive + the
  // entire OptionsPayoff SVG re-render. The synth output only depends
  // on (symbol, qty, avg_cost, ltp) per leg + selectedUnderlying; cache
  // the result by that signature so polls that bring no relevant
  // change return the same reference and downstream derives stay
  // memoized.
  let _synthCache = /** @type {{key: string, value: any} | null} */ (null);
  // Signature of the legs that produced the current `strategy` value
  // via the broker fetch path. Used to short-circuit duplicate
  // round-trips when nothing has changed AND a refresh isn't due yet
  // (see _stratLastFetchAt below) — the memo dedupes identical concurrent
  // requests, it must NOT suppress every periodic refresh.
  let _stratLastKey = '';
  // Timestamp (Date.now()) of the last successful fetch. buildCleanLegs
  // sends `ltp: null` for live (non-sim/draft) legs, so legsKey never
  // changes purely from price movement — without this, the legsKey memo
  // above silently blocked every 5s marketAwareInterval(loadStrategy)
  // tick once legs stopped changing, leaving `strategy.spot` (feeding
  // chartTheoreticalAtSpot/EV/POP/chainSpot) stale from whenever legs
  // last changed while candidatesActualPnl kept moving live — an implicit
  // double-count of price movement. A fetch is forced once REFRESH_MS has
  // elapsed since the last one, independent of legsKey.
  let _stratLastFetchAt = 0;
  const _STRAT_REFRESH_MS = 5000; // matches book-poll cadence
  // synthCacheKey, synthEquityOnlyStrategy — imported from $lib/derivatives/pageLoad.js
  // synthCacheKey(underlying, eqs, targetSpot?, targetPrevClose?)
  // synthEquityOnlyStrategy(eqs, underlying, targetSpot?, targetPrevClose?)
  // — targetSpot/targetPrevClose (D1 proxy-hedge fix, 2026-09) sourced from
  // _undLive[selectedUnderlying] at the call site below.

  /** @param {{ force?: boolean, clear?: boolean }} [opts] */
  async function loadStrategy(opts = {}) {
    // `clear: true` (passed by the selectedUnderlying-change $effect) force-
    // resets the legs-signature memo key. Placed FIRST, before the
    // equity-only-synth early return below, so it also covers the gap where
    // didUnderlyingChange() misses an underlying switch: the synth path
    // (no non-eq legs) returns early without ever touching _stratLastKey,
    // and didUnderlyingChange short-circuits to `false` when the CURRENT
    // strategy is a synth shell (its `legs` array is always []). Without
    // this reset, switching from an equity-only synth strategy to a real
    // option/futures strategy on the same poll cycle can hit the legsKey
    // memo and skip the fetch, leaving the stale synth payoff on screen
    // under the new underlying's label.
    if (opts?.clear) _stratLastKey = '';

    // Build clean legs (exclude eq kind, inline ltp for sim/draft, look up expiry).
    const cleanLegs = buildCleanLegs(legs, getInstrument);

    if (!cleanLegs.length) {
      // Equity-only path — synthesize a zero-baseline strategy shell so
      // _mergedPayoff can layer the linear long-stock contribution on top.
      const enabledEqs = _includeHoldings
        ? candidatePositions.filter(c => c.kind === 'eq' && _isLegEnabled(c))
        : [];
      if (enabledEqs.length > 0) {
        // Proxy-hedge fix (D1, 2026-09): pass the TARGET root's own live
        // spot/prev-close (same SSOT the Snapshot grid + payoffSpot's
        // Tier-1/1b use, `_undLive[selectedUnderlying]`) so a proxy-hedge
        // equity leg (e.g. GOLDBEES `proxy_for:'GOLDM'`) prices the shell
        // in GOLDM's own space instead of silently falling back to
        // GOLDBEES's own ~1211× smaller LTP. No effect on the non-proxy
        // case (holdings ARE the plotted underlying) — synthEquityOnlyStrategy
        // only consults these when a passed leg actually carries `proxy_for`.
        const _target = untrack(() => _undLive[selectedUnderlying]);
        // Memoize by (underlying, per-leg signature, target spot/prev-close)
        // to skip re-render when the 5s poll brings no relevant change —
        // target spot/prev-close included so the shell re-derives when the
        // HEDGED root's own price ticks, not just the proxy leg's own price.
        const key = synthCacheKey(selectedUnderlying, enabledEqs, _target?.ltp, _target?.close);
        if (!_synthCache || _synthCache.key !== key) {
          _synthCache = {
            key,
            value: synthEquityOnlyStrategy(enabledEqs, selectedUnderlying, _target?.ltp, _target?.close),
          };
        }
        if (strategy !== _synthCache.value) {
          strategy = _synthCache.value;
          debugLog('payoff:strategy', 'loaded', {
            underlying: strategy?.underlying,
            anchor: strategy?.spot_anchor_contract,
            legs: strategy?.legs?.length ?? 0,
            spot: strategy?.spot,
          });
        }
      } else {
        // Clear when no non-eq leg has a non-zero qty — closed-position-only
        // sets (all qty=0) must not keep the prior symbol's payoff chart
        // visible under the new symbol's label.
        // Guard: only wipe if positions data is fresh (<30s old). On
        // hibernation exit the marketAwareInterval edge fires loadStrategy
        // before the book poller has refreshed — stale qty=0 legs must not
        // blank the chart until the next poll tick delivers real data.
        //
        // Post-ship audit fix (D2): also exclude `_expired`-tagged legs
        // (buildCandidatePositions' tag for a held row unresolvable against
        // the instruments master — Commit 2's GOLDM fix). `legs` is the
        // PRE-filter array (still includes `_expired` rows with real
        // nonzero qty), unlike `cleanLegs` (which excludes them from the
        // backend payload). Without excluding them here, a root whose
        // ENTIRE F&O book is expired-but-held (cleanLegs.length===0, no eq
        // legs) read `_hasEnabledLegs === true` from the still-nonzero-qty
        // expired rows, so `strategy` was NEVER wiped to null,
        // `_strategyStale` stayed true forever (strategy.underlying never
        // matches the new selectedUnderlying), and the Payoff card got
        // stuck showing its loading/placeholder state permanently — in
        // the EXACT scenario (GOLDM, all legs expired) this whole plan
        // exists to fix. Once `strategy` correctly wipes to null here,
        // rendering falls through cleanly to `_clientPayoffStub` (Commit
        // 4's fix). Stale-comment correction (2026-09 GOLD/GOLDM chart-vs-
        // Snapshot divergence fix): the claim that this "renders a real,
        // non-blank curve from `legs` directly regardless of the
        // `_expired` tag" stopped being true the moment a later post-ship
        // audit fix (D4(a)) made `_clientPayoffStub` EXCLUDE `_expired`
        // legs from its spot-dependent computation too — which collapsed
        // an all-expired-legs root's curve back to a flat 0 line (the
        // exact regression this comment claims was already fixed). Fixed
        // again, and NARROWED further (2026-09 final audit, Defect 1/2):
        // `_clientPayoffStub` sums `_expiredFrozen` (not the broader
        // `_expired`) legs' frozen value (`expiredLegFrozenPnl`, via the
        // directly-tested `sumExpiredFrozenLegsPnl`) into a constant
        // folded into every grid point, so the curve is flat AT that
        // real value, not 0 — and the `legs` mapping (`buildPageLegs`,
        // pageLoad.js) now actually carries pnl/realised/unrealised
        // through, which an earlier draft of this fix silently dropped,
        // making the constant always compute to 0 for the exact
        // all-expired-legs scenario this whole fix targets.
        const _hasEnabledLegs = hasEnabledFOLegs(legs);
        const _recentEnough = _positionsRefreshedAt > 0 && (Date.now() - _positionsRefreshedAt < 30_000);
        // R5 per-root redesign (2026-09, operator audit follow-up):
        // recency (_recentEnough, above) and trust (_rootTrusted, below)
        // are now two SEPARATE checks, ANDed together — see
        // _positionsRefreshedAt's declaration comment and
        // isRootPositionsTrusted's doc (pageLoad.js) for the full
        // rationale. `candidatePositions` is already scoped to
        // `selectedUnderlying` (+ `selectedAccounts` when a filter is
        // active) via buildCandidatePositions, so its own `.account`
        // values ARE the "accounts relevant to this root" set. Filtered to
        // `source === 'live'` (excludes eq/holdings rows, sim rows, AND
        // provisional/draft_store rows — the latter carry real account
        // codes but don't come from positionsStore, so they'd add a
        // spurious "relevant account" the trust check has no data for).
        //
        // Sim short-circuit: positionsStore/portfolioStore only ever
        // reflect the LIVE broker book (buildSimPositionRows is a wholly
        // separate path — see loadPositions' own comment on simRows above).
        // In sim mode the trust check's inputs (staleAccounts/fetchFailed)
        // say nothing about sim legs, and operators often run sim
        // specifically WHILE the broker is degraded/down — if the live
        // book's fetch never lands a fresh read in that window,
        // isRootPositionsTrusted would stay false forever and reintroduce
        // D2's stuck-loading bug via sim mode. `simActive` bypasses the
        // whole check (recency still applies).
        const _rootTrusted = simActive || isRootPositionsTrusted({
          candidateAccounts: candidatePositions
            .filter(c => c.kind !== 'eq' && c.source === 'live')
            .map(c => c.account),
          selectedAccountFilter: selectedAccounts,
          staleAccounts: positionsStore.meta?.staleAccounts ?? [],
          fetchFailed: !!positionsStore.meta?.fetchFailed,
          hasHadFreshSnapshot: _hasHadFreshPositionsSnapshot,
        });
        const _positionsFresh = _recentEnough && _rootTrusted;
        if (!_hasEnabledLegs && strategy !== null && _positionsLoaded && instrumentsReady && _positionsFresh) {
          strategy = null;
          // P1 fix (2026-11-29 audit): also drop this root's cached
          // last-good payoff snapshot (`_payoffSnapshotByRoot`, declared
          // further below with `payoffDisplay`). Without this, `strategy`
          // going null here does NOT make `_strategyStale` true (it's
          // `!!strategy && ...` — false whenever strategy itself is
          // null), so `payoffDisplay` falls through to
          // `_payoffSnapshotByRoot[selectedUnderlying]` — the LAST
          // snapshot cached before the freeze, with its OLD
          // payoff/breakevens/legCount/expiryPnlOffset — instead of null/
          // `_clientPayoffStub`. That stale snapshot then gets re-
          // evaluated against the CURRENT `payoffSpot` (which, with
          // `strategy` null, falls to the live front-month tick — a
          // DIFFERENT contract for MCX roots that roll at the same 08:00
          // boundary), producing a visibly wrong number while the Legs
          // grid/Snapshot/NavStrip have already correctly switched to the
          // frozen value. Deleting the entry here is the only wipe site
          // for `strategy` (grep confirms `strategy = null` has exactly
          // one call site in this file), so one `delete` covers every
          // trigger path: the live freeze tick itself, AND a page reload
          // within the cache's 5-minute window — `_loadCache()` restores
          // the OLD `strategy` from sessionStorage, the snapshot-write
          // effect (`payoffDisplay`'s own declaration below) briefly
          // re-populates `_payoffSnapshotByRoot` for it since
          // `_strategyStale` is false (underlying matches), and the very
          // next `loadStrategy()` tick re-enters this branch and clears
          // it again — so the stale entry never survives long enough to
          // be read by `payoffDisplay`.
          if (selectedUnderlying in _payoffSnapshotByRoot) {
            const _next = { ..._payoffSnapshotByRoot };
            delete _next[selectedUnderlying];
            _payoffSnapshotByRoot = _next;
          }
        }
        _synthCache = null;
      }
      strategyErr = ''; _stratFails = 0;
      return;
    }

    // Detect underlying switch — reset memo key so the fetch fires even
    // if legs key happens to be identical across the switch.
    if (didUnderlyingChange(cleanLegs, strategy, decomposeSymbol)) {
      _stratLastKey = '';
    }

    // Legs-signature memo: skip round-trip when inputs are unchanged, a
    // chart is already rendered, AND a periodic refresh isn't due yet.
    // The `strategy &&` guard is critical: without it a single failure
    // sets the key and recovery never fires. `_dueForRefresh` is what
    // keeps this a "dedupe identical concurrent requests" memo rather
    // than a blanket suppression of the 5s periodic refetch.
    const legsKey = computeLegsKey(cleanLegs);
    // ~10% margin below the nominal cadence (item-5 fix, round 4): the
    // caller is a setInterval/visibleInterval tick that fires at
    // approximately _STRAT_REFRESH_MS, not exactly — a tick landing a few
    // ms early (timer jitter, event-loop backpressure) would otherwise
    // miss `_dueForRefresh` by a hair and silently push the refresh to
    // the NEXT tick, halving the effective cadence to ~10s.
    const _dueForRefresh = (Date.now() - _stratLastFetchAt) >= (_STRAT_REFRESH_MS - 500);
    if (!opts?.force && strategy && legsKey === _stratLastKey && !_dueForRefresh) {
      strategyErr = ''; _stratFails = 0;
      return;
    }

    const _thisGen = ++_stratGen;
    // `loading` gates OptionsPayoff's "Resolving spot…" full-chart
    // placeholder for the genuine first-load / no-data-yet window (see
    // its own `{:else if loading && (!payoff.length || spot == null)}`
    // branch) — unset on every subsequent routine refetch once a
    // strategy has already loaded once.
    if (!strategy) { loading = true; }
    // Stamp BEFORE the await (item-6 fix), not after. Stamping post-await
    // only counted (5000ms − request latency) as "elapsed" by the time the
    // next 5s interval tick checked _dueForRefresh, so the effective
    // cadence became ~10s instead of 5s. It also left the stamp stale
    // WHILE a request was in flight, letting other independent triggers
    // (legs-change effect, bookChanged, a fill event) each decide a
    // refresh was "due" and fire their own overlapping request. Stamping
    // here — once the memo/dedupe checks above have already decided this
    // call IS going to fetch — closes both gaps.
    _stratLastFetchAt = Date.now();
    try {
      // No `spot` override (cold-start spot-anchor fix): sending a nonzero
      // override made the backend's _resolve_spot short-circuit to
      // `(override, "override", None, None)` — prev_close AND anchor_contract
      // came back null on every refetch after the first. That's a one-way
      // ratchet: the frontend permanently lost the signal it needs to
      // identify the anchor contract on the NEXT refetch, and the payoff
      // curve/Greeks/EV got priced against the override (front-month) instead
      // of the contract matching the legs' modal expiry for the rest of the
      // session. Backend's own resolution (_resolve_spot, unchanged) is
      // correct as-is — this is purely "stop calling it with the corrupting
      // argument." The Payoff overlay's spot marker is unaffected — it's
      // driven independently by `liveSpot` via props, not by this value.
      _strategyInFlight += 1;
      const resp    = await fetchStrategyAnalytics(cleanLegs, {});
      if (_thisGen !== _stratGen) return;
      strategy      = resp;
      // A live response replaced whatever `_loadCache()` restored — the
      // `CACHED` stale badge no longer describes what is on screen.
      if (_strategyHydratedStale) {
        _strategyHydratedStale = false;
        debugLog('payoff:strategy', 'hydrated-stale-cleared', { underlying: resp?.underlying });
      }
      _stratLastKey = legsKey;
      // _stratLastFetchAt is stamped BEFORE the await above (item-6 fix) —
      // not re-stamped here so an overlapping/superseded response (caught
      // by the _thisGen check) can't push the timestamp forward twice.
      strategyErr   = '';
      _stratFails   = 0;
      _saveCache();
      debugLog('payoff:strategy', 'loaded', {
        underlying: strategy?.underlying,
        anchor: strategy?.spot_anchor_contract,
        legs: strategy?.legs?.length ?? 0,
        spot: strategy?.spot,
      });
    } catch (e) {
      if (_thisGen !== _stratGen) return;
      _stratFails  += 1;
      if (!strategy && _stratFails >= 2) {
        strategyErr = /** @type {any} */ (e).message || String(e);
      }
    } finally {
      // B4 fix: a superseded (stale-generation) fetch's `finally` must NOT
      // clear `loading` when a NEWER fetch is still in flight — only the
      // CURRENT generation's own finally may clear it. Previously
      // `finally` ran unconditionally (even after the early `return` on
      // a stale-gen catch/success above), so a slow superseded response
      // could clear `loading` while the real in-flight request was still
      // running, prematurely dropping the placeholder.
      _strategyInFlight -= 1;
      if (_thisGen === _stratGen) {
        loading = false;
      }
    }
  }

  async function loadSimStatus() {
    try {
      const s = await fetchSimStatus();
      simActive = !!s?.active;
    } catch (_) { /* keep last-known simActive; transient 502 shouldn't hide the badge */ }
  }

  // ── Stale-while-revalidate cache ──────────────────────────────────
  // Two-tier snapshot of the page's data + operator selections so a tab
  // reopen / SPA back-nav / hard reload comes up with the previous view
  // (chart, dropdowns, leg toggles, drafts) instead of a blank page. The
  // first fresh fetch overwrites the snapshot; entries > 5 minutes old are
  // discarded so the operator never sees a wildly stale chart.
  //
  // PLAN.md Part B, item B3 moved this from a raw per-tab `sessionStorage`
  // read/write to the shared `cachedWrite`/`cachedRead` pair
  // (`$lib/data/persistentCache.js`, localStorage-backed) so a BRAND NEW
  // tab — or a reload after a deploy, which hands the browser a fresh JS
  // bundle — paints instantly instead of a blank page. localStorage is
  // shared across every tab of the origin, which created a regression B3
  // didn't anticipate: two derivatives tabs open at once on DIFFERENT
  // underlyings each periodically call `_saveCache()`, so whichever tab
  // fetched most recently silently overwrote the other's entry — a plain
  // F5 reload of tab A could come back showing tab B's underlying.
  //
  // Fix: read/write BOTH tiers, sessionStorage first. sessionStorage is
  // genuinely per-tab (unlike localStorage), so it is this tab's own
  // authoritative "what was I just looking at" record and can never be
  // clobbered by a sibling tab's writes. localStorage is read only as a
  // FALLBACK, when this tab has no session-local copy of its own — which
  // is exactly the brand-new-tab / post-deploy-reload case B3 was written
  // for (see swr_derivatives_strategy_spot_reload_survival.spec.js's own
  // docstring: a fresh tab has empty sessionStorage by construction, so
  // it still falls through to the shared localStorage snapshot). The
  // stored payload shape, the generation guard, the "never null
  // `strategy`" behaviour, and the `legsKey`-based memoization elsewhere
  // in this file are all unchanged.
  const _CACHE_KEY = 'ramboq:options-state';
  // Same literal prefix persistentCache.js uses for localStorage (`PREFIX`
  // there), so authStore's login()/logout() wholesale `rbq.cache.*` sweep
  // (stores.js) also clears this tab-local sessionStorage copy on an
  // identity switch — it must never survive into a different operator's
  // session and show stale (possibly differently-masked) account data.
  const _SESSION_CACHE_KEY = 'rbq.cache.' + _CACHE_KEY;
  const _CACHE_MAX_AGE_MS = 5 * 60 * 1000;
  /** Read the persisted snapshot payload (raw `payload`, not the
   *  `cachedRead` wrapper), tab-local sessionStorage first, falling back
   *  to the shared localStorage tier only when this tab has no
   *  session-local copy of its own. The `d.ts` age check below is
   *  LOAD-BEARING on the sessionStorage branch — `cachedRead` never sees
   *  a raw `sessionStorage.getItem()` read, so nothing else enforces the
   *  5-minute TTL there. On the `cachedRead` branch the same check is
   *  redundant defense-in-depth: `cachedRead` already drops an expired
   *  localStorage entry internally (returns `null`), so this file's own
   *  `d.ts` compare there can never actually fire — kept anyway since
   *  the payload's own `ts` field is part of the preserved stored shape.
   *  Returns `null` when neither tier has a fresh entry. */
  //
  // Stale-while-revalidate (2026-12 "UI goes blank on tab return" fix):
  // an entry past `_CACHE_MAX_AGE_MS` is no longer DROPPED. `loadStrategy`
  // polls through `marketAwareInterval`, which is a no-op while every
  // segment is closed — so off-hours the snapshot aged past 5 minutes
  // within any short absence, and the deploy-reload that quoteStream.js
  // defers to tab-return (or a Safari background-tab eviction) came back
  // to a page with NO strategy: empty Payoff card ("Resolving spot…"),
  // empty Legs/Snapshot until the first fetch landed. Now the expired
  // snapshot (within persistentCache's shared `STALE_READ_MAX_MS`
  // ceiling) is restored and returned with `_stale: true`, so
  // `_loadCache` can flag it (`_strategyHydratedStale` → the existing
  // `.payoff-stale-badge` reads `CACHED`) while the normal refetch
  // replaces it. `_strategyStale` (underlying mismatch) still gates
  // display exactly as before, so a restored snapshot for a DIFFERENT
  // root is never drawn. Returns `null` only when neither tier has an
  // entry within the stale ceiling.
  function _readCacheEntry() {
    try {
      if (typeof sessionStorage !== 'undefined') {
        const raw = sessionStorage.getItem(_SESSION_CACHE_KEY);
        if (raw) {
          const d = JSON.parse(raw);
          const cls = classifyCacheEntry(
            d ? { refreshed_at: d.ts || 0, ttl_ms: _CACHE_MAX_AGE_MS } : null, Date.now());
          if (cls === 'fresh') return { ...d, _stale: false };
          if (cls === 'stale') return { ...d, _stale: true };
          // Past the stale ceiling (or malformed) — drop it and fall
          // through to the shared tier below (a sibling tab may hold a
          // fresher one).
          try { sessionStorage.removeItem(_SESSION_CACHE_KEY); } catch {}
        }
      }
    } catch (_) { /* parse failure / private mode — fall through */ }
    try {
      const cached = cachedRead(_CACHE_KEY, { allowStale: true });
      const d = cached?.value;
      if (!d) return null;
      // `cachedRead` already classified the entry by its own stored
      // `refreshed_at`/`ttl_ms` (written by `_saveCache` with
      // `_CACHE_MAX_AGE_MS`); trust that verdict rather than re-deriving
      // from the payload's own `ts` so the two tiers can never disagree.
      return { ...d, _stale: cached.stale === true };
    } catch (_) { return null; }
  }
  /** Persist the page snapshot for stale-while-revalidate.
   *  @param {object} [opts]
   *  @param {boolean} [opts.includeSelections=true]  When false, omits
   *    `enabledSymbols` from the payload. The positions-poll path sets this
   *    false so a mid-session poll (where the operator may have unchecked rows)
   *    never overwrites a working checked state with an all-false map. The
   *    strategy-success path always includes selections so the full state is
   *    persisted after a confirmed working fetch. */
  function _saveCache(opts = { includeSelections: true }) {
    try {
      // `positions` deliberately NOT persisted here (2026-09 Commit 2
      // completion) — it's now seeded synchronously from
      // portfolioStore.positions.rows (backed by positionsStore's own
      // Tier-2 localStorage cache, hydrated at module-eval time, well
      // before this component's cache restore would run) on both cold
      // load and every book-poller cycle, so a page-local copy here
      // would just be redundant, write-only, and could drift stale.
      // `_includeHoldings` is ALSO deliberately NOT persisted here (fixed
      // 2026-09, same divergence bug as `positions` above but for the
      // canonical `includeHoldings` writable store): this cache snapshot
      // used to restore its own copy of the flag independently of
      // the store's localStorage persistence, so the two could diverge —
      // `_flipHoldings` computes off the local `_includeHoldings` mirror,
      // so a stale cached restore could make the toggle appear
      // stuck (writable.set() no-ops when the computed value already
      // equals the store's current value) or silently revert on remount.
      // The store's own localStorage persistence (`opt.includeHoldings`)
      // is the single source of truth; the `$effect` at its declaration
      // keeps `_includeHoldings` mirrored from it.
      /** @type {Record<string, any>} */
      const payload = {
        ts: Date.now(),
        strategy, drafts,
        selectedAccounts, selectedUnderlying, selectedExpiries,
      };
      if (opts.includeSelections !== false) {
        payload.enabledSymbols = enabledSymbols;
      }
      // Tab-scoped tier, written first: this tab's own authoritative
      // "what was I just looking at" record. Never clobbered by a
      // sibling tab's write to the shared tier below, and never clobbers
      // a sibling tab's own sessionStorage copy either — see the
      // "Stale-while-revalidate cache" header comment above.
      try {
        if (typeof sessionStorage !== 'undefined') {
          sessionStorage.setItem(_SESSION_CACHE_KEY, JSON.stringify(payload));
        }
      } catch (_) { /* quota / private mode — silent, matches cachedWrite's own silence */ }
      // Shared tier: survives tab close / browser restart / a post-deploy
      // reload so a brand-new tab with no session-local history of its
      // own still paints instantly instead of a blank page. Only ever
      // consulted as a FALLBACK — see _readCacheEntry().
      cachedWrite(_CACHE_KEY, payload, _CACHE_MAX_AGE_MS);
    } catch (_) { /* quota / private mode — silent */ }
  }
  function _loadCache() {
    try {
      const d = _readCacheEntry();
      if (!d) return false;
      // Restore data first, then selections — derived state (candidates,
      // legs) recomputes off the restored drafts + the store-seeded
      // `positions` (no longer restored from this cache — see _saveCache).
      if (d.strategy) {
        strategy  = d.strategy;
        // Expired-but-served snapshot — mark it so the Payoff card's
        // stale badge reads `CACHED` until the first live refetch lands
        // (cleared on loadStrategy's success path). A fresh snapshot
        // leaves the flag untouched (false).
        if (d._stale === true) {
          _strategyHydratedStale = true;
          debugLog('payoff:strategy', 'hydrated-stale', { underlying: strategy?.underlying, ts: d.ts });
        }
        debugLog('payoff:strategy', 'loaded', {
          underlying: strategy?.underlying,
          anchor: strategy?.spot_anchor_contract,
          legs: strategy?.legs?.length ?? 0,
          spot: strategy?.spot,
        });
      }
      if (Array.isArray(d.drafts))     drafts    = d.drafts;
      if (Array.isArray(d.selectedAccounts)) selectedAccounts = d.selectedAccounts;
      // URL param (set by onMount #1 which runs before this onMount #2)
      // takes precedence over the cached snapshot. Only restore the
      // cached underlying when the URL did NOT already seed one. In practice
      // `selectedUnderlying` is almost always already truthy by the time this
      // runs — onMount #1 now also peeks the cache via `_readCachedUnderlying()`
      // (see below) specifically to win the race against the auto-select
      // $effect (declared ~line 1525, which runs between onMount #1 and this
      // onMount #2). This assignment is kept as a harmless defensive fallback.
      if (typeof d.selectedUnderlying === 'string' && !selectedUnderlying) selectedUnderlying = d.selectedUnderlying;
      if (Array.isArray(d.selectedExpiries))          selectedExpiries  = d.selectedExpiries;
      if (d.enabledSymbols && typeof d.enabledSymbols === 'object') {
        enabledSymbols = d.enabledSymbols;
      }
      // `_includeHoldings` deliberately NOT restored from this cache — see
      // the comment in `_saveCache` above. Restoring a stale cached value
      // here (even without writing new ones) would still stomp the
      // store-mirrored value on a cache hit within the 5-min TTL.
      return true;
    } catch (_) { return false; }
  }
  /** Read-only peek at the cached `selectedUnderlying`, without touching any
   *  other state (strategy/drafts/etc — those still restore later via the
   *  full `_loadCache()` in onMount #2, unchanged).
   *
   *  2026-10 race fix: navigating away from this page (e.g. the navbar's
   *  bare `/admin/derivatives` link, no `?u=`) and back used to silently
   *  discard the operator's manually-picked underlying. Root cause: the
   *  auto-select `$effect` (declared ~line 1525) runs AFTER onMount #1
   *  (line ~340) but BEFORE onMount #2 (line ~4835, where the full
   *  `_loadCache()` restore used to be the only place reading this back) —
   *  Svelte's top-level effects/onMounts flush in creation order on initial
   *  mount, so the auto-select effect's `if (!cur)` branch always won,
   *  picking the largest-position underlying before the cache
   *  restore ever got a chance to run. Fix: peek the cache from onMount #1
   *  itself (before the auto-select effect's first flush) so a genuine
   *  operator pick is already in `selectedUnderlying` by the time
   *  auto-select runs — its own `curInOpts` validation (just below) still
   *  rejects a truly stale pick (e.g. a root no longer in the book) exactly
   *  as before; see derivatives_payoff_default_underlying.spec.js. */
  function _readCachedUnderlying() {
    try {
      const d = _readCacheEntry();
      if (!d) return null;
      return (typeof d.selectedUnderlying === 'string' && d.selectedUnderlying) ? d.selectedUnderlying : null;
    } catch (_) { return null; }
  }

  // Auth transition watcher — when the operator signs in (demo →
  // admin) or out, the cached `positions` array carries account
  // identifiers from the previous session: masked (Z#####) for demo,
  // unmasked for signed-in admin. Without invalidation, the 30-s
  // poll eventually replaces them but the operator briefly sees the
  // wrong shape. On every user-id transition, drop the cached snapshot
  // + refire the loaders so the page reflects the active identity
  // immediately. (B3 note: `authStore.login()`/`.logout()` already wipe
  // every `rbq.cache.*` key wholesale on auth change — this explicit
  // delete stays anyway since a same-process user-SWITCH, e.g. demo →
  // admin without an intervening logout, doesn't necessarily go through
  // either of those two functions.)
  let _lastAuthUserId = /** @type {string|null} */ (null);
  $effect(() => {
    const uid = String($authStore?.user?.id ?? $authStore?.user?.email ?? '');
    if (uid === _lastAuthUserId) return;
    const wasInitial = _lastAuthUserId === null;
    _lastAuthUserId = uid;
    if (wasInitial) return;            // first run — onMount handles the load
    untrack(() => {
      try {
        cachedDelete(_CACHE_KEY);
        if (typeof sessionStorage !== 'undefined') sessionStorage.removeItem(_SESSION_CACHE_KEY);
      } catch (_) { /* private mode / quota — ignore */ }
      // Wipe in-memory rows whose account values came from the
      // previous session. The fetches below repopulate from the
      // backend within one tick.
      positions = [];
      loadPositions({ fresh: true });
      loadRealAccounts();
    });
  });

  // book_changed bus — postback handler emits this on every terminal
  // order status. Refetch positions + strategy in lockstep so the
  // Snapshot grid + Legs + Payoff all settle on the same iteration
  // (operator's prior pain: "snapshot grid updated two iterations").
  // Bus is debounced 200ms upstream so a basket-order burst coalesces
  // into one refresh.
  //
  // Bridge the legacy `bookChanged` writable store through an explicit
  // subscribe → $state to avoid Svelte 5 runes interop stale-cache.
  // Reading `$bookChanged` directly inside `$effect` can miss updates
  // in runes-mode components (same root cause as the auth-badge
  // dual-render defect fixed via the bridge pattern). The explicit
  // subscribe fires synchronously on every increment and on initial
  // subscribe, so the effect below never races the mount lifecycle.
  let _bookChangedVal = $state(0);
  const _unsubBook = bookChanged.subscribe(n => { _bookChangedVal = n; });
  let _lastBookCounter = 0;
  $effect(() => {
    const n = _bookChangedVal;
    if (n <= _lastBookCounter) return;
    _lastBookCounter = n;
    // fresh=true bypasses the backend 30s TTL cache so the new
    // position appears in the underlying dropdown immediately rather
    // than waiting for the next cache expiry window.
    untrack(() => {
      loadPositions({ fresh: true });
      try { loadStrategy(); } catch (_) { /* strategy panel not always mounted */ }
    });
  });

  onMount(async () => {
    // Auth/redirect handled by the algo layout; demo visitors view
    // this page read-only.
    // Stale-while-revalidate: paint the previous session's view first
    // (positions populate the dropdowns, strategy renders the chart)
    // so the page never shows up empty on a tab reopen. Background
    // fetches below replace the snapshot once the broker responds.
    _loadCache();
    // Restore the "seen accounts" ledger so the auto-union effect knows
    // which broker accounts were already known last time the operator
    // was on this page. A fresh-arrival (e.g. Dhan loaded after the
    // operator's prior session) gets unioned into selectedAccounts on
    // first sighting; previously-known-and-untoggled accounts stay
    // unchanged. See `selectedAccounts` declaration block above for the
    // full rationale.
    try {
      if (typeof sessionStorage !== 'undefined') {
        const raw = sessionStorage.getItem('opt.seenAccounts');
        if (raw) {
          const parsed = JSON.parse(raw);
          if (Array.isArray(parsed)) _seenAccts = new Set(parsed.map(String));
        }
      }
    } catch (_) { _seenAccts = new Set(); }
    // PRIMARY — position book + instruments cache. The underlying-picker
    // dropdown and option-chain rendering both depend on these; nothing
    // useful paints until they land. loadPositions fires immediately
    // (no await) so it races in parallel with the instruments await below.
    // portfolioStore is the reactive SSOT and manages its own SWR TTL refresh.
    loadPositions();
    // Cold-start: seed NIFTY only when positions are not yet cached.
    // When positionsStore.value already has entries (e.g. page revisit with
    // a warm store), skip the NIFTY seed so the auto-select $effect can pick
    // the operator's actual position-derived underlying instead. After
    // loadPositions() resolves, the $effect at line 1429 re-fires (it watches
    // `positions` + `holdings` + `_rootsWithOptions`) and will overwrite the
    // NIFTY provisional seed with the correct tier-1/tier-2 entry. When the
    // store is cold, the $effect fires with an empty book and NIFTY is the
    // correct fallback — same end-state, no flash.
    if (!selectedUnderlying && !(positionsStore.value?.length) && !(pulsePositionsStore.value?.length)
        && !_pinnedWatchlistRoots.length && !_regularWatchlistRoots.length) {
      selectedUnderlying = POPULAR_UNDERLYINGS[0]; // 'NIFTY' provisional
    }
    // Load the instruments cache so the option-chain picker has data.
    // Already cached in IndexedDB after the first /console autocomplete
    // load — most operators will see this resolve from cache instantly.
    // `underlyingChoices` is a $derived that recomputes off
    // instrumentsReady + selectedUnderlying + positions, so flipping
    // the flag is enough to populate the chain picker's dropdown.
    try {
      await loadInstruments();
      instrumentsReady = true;
      loadUnderlyingQuotes(); // seed spot prices for _clientPayoffStub on cold start
    } catch (_) { /* instruments unreachable — chain picker hides */ }
    // SECONDARY — broker accounts, default watchlist, hedge-proxy table.
    // None of these gate the primary chain / payoff render:
    //   • loadRealAccounts is only needed when OrderTicket opens
    //   • loadDefaultWatchlist drives the +W button on chain rows
    //   • loadHedgeProxies overlays proxy legs on the payoff (decorative)
    // Defer one event-loop tick so the primary view paints before these
    // network requests fire. Pattern mirrors ChartWorkspace._loadGreeks
    // (Tier 1 reference).
    setTimeout(() => {
      // Real broker accounts — needed by the OrderTicket so the
      // operator can pick which Kite handle the order routes through.
      // Fetched separately from positions because /positions masks
      // the account field for non-admin signed-in users; /accounts
      // returns unmasked account_ids to any authenticated user.
      loadRealAccounts();
      // Resolve the user's default watchlist id once, so the chain rows
      // can drop a "+W" button. Demo / unauthenticated sessions just
      // leave defaultWatchlistId null and the button hides.
      loadDefaultWatchlist();
      // Load the proxy-hedge table once at mount. Failure leaves the
      // module cache empty — page degrades gracefully (no proxy legs)
      // rather than crashing. /admin/settings panel forces a reload
      // after mutations.
      loadHedgeProxies().then(() => { proxyTableReady = true; }).catch(() => {});
    }, 0);
    // Two separate cadences:
    //   - hot (5 s): analytics / strategy aggregate — Greeks + IV move
    //     intra-tick so the operator wants this fresh.
    //   - cold (30 s): the picker's position list — the broker book
    //     changes on the order of minutes; polling it every 5 s wasted
    //     a /api/positions/ + /api/simulator/status round-trip per tick
    //     for no operator-visible benefit.
    // Historical refreshes only on symbol change (daily candles don't
    // change intra-day).
    loadSimStatus();
    // Market-hours gated — outside NSE + MCX windows every poll
    // pauses. Sim status is included: when both segments are closed
    // AND no sim is running, there's nothing to refresh. Starting a
    // sim re-enters /admin/simulator (which polls on its own); the
    // status here picks up on the next mount or manual refresh.
    // Option B hybrid visibility: strategy/sim-status are analysis
    // pollers — pause on hidden. Positions + underlying-quotes are
    // critical data — throttle to 30 s on hidden so the operator
    // returns to current P&L without waiting for a cold-start cycle.
    teardown    = marketAwareInterval(loadStrategy, 5000);
    // Fix 7: timed positions poll removed — book poller (5 s) keeps
    // positionsStore fresh. Event-driven loadPositions({ fresh: true })
    // calls (fills, order updates, manual refresh) still fire as before.
    // Underlying quotes at 5s — same cadence as loadStrategy — so liveSpot
    // stays within 5s even when the underlying is not in the SSE ticker.
    quotesTeardown = visibleInterval(loadUnderlyingQuotes, 5000, 'throttle:30000');
    simTeardown    = marketAwareInterval(loadSimStatus, 30000, 30_000);

    // Real-time fill notifications — Kite postback fires a
    // `position_filled` ws event the moment an order completes.
    // Subscribe so the placement toast can transition to FILLED in-
    // place (or a fresh FILLED toast lands when the fill is from an
    // algo-engine path the operator didn't manually place here).
    // Refreshes loadPositions too so the Candidates panel reflects
    // the new fill within one ws round-trip, not on the 30 s poll.
    // Debounce handle for order_update bursts (basket fills, rapid postbacks).
    wsTeardown = createPerformanceSocket((msg) => {
      if (msg?.event === 'order_update') {
        const terminal = ['COMPLETE', 'REJECTED', 'CANCELLED'].includes(String(msg.status || '').toUpperCase());
        if (terminal) {
          // CANCELLED/REJECTED won't trigger position_filled, so we must
          // refresh positions directly so the candidates panel reconciles.
          const s = String(msg.status || '').toUpperCase();
          if (s === 'CANCELLED' || s === 'REJECTED') loadPositions({ fresh: true });
          return;
        }
        // Non-terminal: debounce to coalesce rapid postback bursts (basket fills).
        if (_orderUpdateTimer) clearTimeout(_orderUpdateTimer);
        _orderUpdateTimer = setTimeout(() => {
          _orderUpdateTimer = null;
          loadPositions({ fresh: true });
        }, 200);
        return;
      }
      if (msg?.event === 'positions_refreshed') {
        // Backend confirms the broker book is genuinely fresh (e.g. after
        // a postback fan-out or reconcile sweep) — refresh immediately
        // rather than waiting for the 5 s book-poller cycle. Mirrors
        // MarketPulse.svelte / PerformancePage.svelte's own handling of
        // this event. clearAllProvisional() drops every outstanding (~)
        // row — the broker book has caught up, so none of them should
        // still be shown alongside (or instead of) the now-fresh real rows.
        clearAllProvisional();
        loadPositions({ fresh: true });
        return;
      }
      if (msg?.event !== 'position_filled') return;
      const orderId = String(msg.order_id || '');
      const matched = orderId ? _markToastFilled(orderId, Number(msg.fill_price || 0)) : false;
      if (!matched) _pushFillToast(msg);
      // Fix 1 (optimistic apply) — insert a provisional (~) row
      // immediately from the WS payload, mirroring MarketPulse.svelte's
      // `applyFill`/`clearFill` usage (~1574-1600) so a new leg shows up
      // on the Legs grid / Payoff chart within a frame instead of
      // waiting on the fresh REST round-trip below. `_provisionalForCandidates`
      // (candidatePositions' own dedup, above) suppresses this row again
      // the moment a real position already exists for the same
      // (symbol, account) — it only ever surfaces a genuinely NEW leg.
      applyFill(msg);
      // 60 s safety — drop the provisional row even if `positions_refreshed`
      // never arrives (broker lag, Dhan/Groww's unreliable postback
      // delivery per CLAUDE.md), and force one more fresh refetch so the
      // page doesn't silently rely on the stale optimistic row forever.
      const _fillTimer = setTimeout(() => {
        _fillSafetyTimers.delete(_fillTimer);
        clearFill(msg);
        loadPositions({ fresh: true });
      }, 60_000);
      _fillSafetyTimers.add(_fillTimer);
      // fresh=true: position_filled means the broker book just changed;
      // bypass the backend 30s TTL cache to surface the new position
      // in the underlying dropdown without waiting for cache expiry.
      loadPositions({ fresh: true });
      // Refresh the payoff chart immediately after the fill so the new
      // leg appears in the strategy without waiting for the 5s interval.
      try { loadStrategy(); } catch (_) {}
    });
  });
  onDestroy(() => {
    teardown?.(); wsTeardown?.(); quotesTeardown?.(); simTeardown?.();
    flash.dispose(); _unsubBook?.(); _unsubDerivsOrder?.(); _unsubBrokerHealth?.();
    if (_orderUpdateTimer) { clearTimeout(_orderUpdateTimer); _orderUpdateTimer = null; }
    if (_urlSyncTimer) { clearTimeout(_urlSyncTimer); _urlSyncTimer = null; }
    // Fix 1 — cancel any still-pending fill-safety timers so a late
    // timer can't fire clearFill()/loadPositions() after this page has
    // been torn down.
    for (const t of _fillSafetyTimers) clearTimeout(t);
    _fillSafetyTimers.clear();
  });

  // Refresh underlying quotes whenever the Snapshot universe changes
  // (a new underlying lands in the book, an old one drops out, the
  // operator's account filter shrinks/grows the set, or a front-month
  // roll changes the quoteKey for an MCX commodity root).
  let _lastQuoteSig = '';
  /** @type {Set<string>} */
  let _prevQuoteRoots = new Set();
  $effect(() => {
    const keys = _underlyingQuoteKeys;
    const sig = keys.map(p => `${p.root}:${p.quoteKey}`).sort().join('|');
    if (sig === _lastQuoteSig) return;
    _lastQuoteSig = sig;
    // Prune roots this page stopped tracking (§5) — a previously-selected,
    // now-deselected root's stale entry can otherwise linger indefinitely
    // and be silently served by _undLive / _clientPayoffStub. Only
    // roots THIS page dropped are removed — pruneUnderlyingSpotRoots never
    // touches roots another page (e.g. PositionStrip) still tracks under a
    // different subscription cycle; any accidental cross-page removal is
    // self-healing on that page's own next poll.
    const nextRoots = new Set(keys.map(p => p.root));
    const dropped = [..._prevQuoteRoots].filter(r => !nextRoots.has(r));
    if (dropped.length) untrack(() => pruneUnderlyingSpotRoots(dropped));
    _prevQuoteRoots = nextRoots;
    if (sig) loadUnderlyingQuotes();
  });

  // ── Helpers ──────────────────────────────────────────────────────
  // Number formatters delegate to format.js — no ₹ prefix and no leading
  // `+` on positives anywhere (color carries direction; the rupee symbol
  // ate column width). `signed` retained as a flag for legacy callers
  // that wanted the +/- chip; both paths now omit the +.
  /** Money formatter for plain values — null reads as '—' (data
   *  unavailable). Use `fmtUnbounded` for max-profit / max-loss
   *  callsites where null carries the "unlimited payoff" semantic
   *  for long calls / short puts. Earlier this function returned
   *  '∞' on null and was reused for EV — uncomputed EV showed as
   *  '∞ EV' which was a false read of the data.
   */
  function fmtMoney(/** @type {number|null|undefined} */ v, /** @type {boolean} */ _signed = true) {
    if (v == null) return '—';
    return aggCompact(v);
  }
  /** Max-profit / max-loss formatter — null reads as '∞' because the
   *  backend nulls those fields on unbounded payoff legs. */
  function fmtUnbounded(/** @type {number|null|undefined} */ v, /** @type {boolean} */ _signed = true) {
    if (v == null) return '∞';
    return aggCompact(v);
  }

  /** Risk-of-ruin ratio (|max_loss| / |net_cost|). Hoisted out of an
   *  `{#if true}` wrapper in the template — that was needed to
   *  satisfy Svelte's "immediate-child-of-block" rule for `{@const}`.
   *  Cleaner as a script-level $derived. Null when the divisor is
   *  near zero or max_loss is unbounded; rendered as '—' in the UI. */
  const _ror = $derived.by(() => {
    if (!strategy) return null;
    const ml = _mergedRisk?.max_loss ?? strategy.risk?.max_loss;
    const nc = strategy.net_cost;
    if (ml == null || !Number.isFinite(ml)) return null;
    if (nc == null || Math.abs(nc) <= 1) return null;
    return Math.abs(ml) / Math.abs(nc);
  });
  /** R:R ratio recomputed from the merged risk (max_profit / |max_loss|).
   *  Falls back to the backend's strategy.risk.rr_ratio when no eq
   *  legs are layered. Returns null when either side is unbounded. */
  const _rrRatio = $derived.by(() => {
    if (!strategy) return null;
    const merged = _mergedRisk;
    if (!merged || merged === strategy.risk) return strategy.risk?.rr_ratio ?? null;
    const mp = merged.max_profit;
    const ml = merged.max_loss;
    if (mp == null || ml == null || !Number.isFinite(mp) || !Number.isFinite(ml)) return null;
    if (Math.abs(ml) < 1) return null;
    return mp / Math.abs(ml);
  });
  // Strategy R:R, intrinsic ratios, etc are returned by the API as
  // fractions (0.05 = 5%). Use the canonical *Fraction variant.
  const fmtPct = fmtPctFraction;
  function fmtNum(/** @type {number|null|undefined} */ v, /** @type {number} */ dp = 4) {
    if (v == null) return '—';
    return v.toFixed(dp);
  }

  // ── Payoff overlay snapshot (B3 + C3 combined fix) ──────────────────
  // Every strategy-derived value the OptionsPayoff overlay renders is
  // bundled into ONE object here, so the whole overlay switches
  // atomically — previously only `payoff`/`intermediateCurves` were
  // gated on `_strategyStale`; breakevens/spanSigmas/spanPct/dte/
  // ivProxy/legCount/legSymbols/spotAnchor/realizedPnl/expiryPnlOffset/
  // netCost/multiExpiry all kept reading the OLD
  // `strategy` during the stale window right after an underlying
  // switch, while `spot`/`prevClose` (payoffSpot/payoffPrevClose) had
  // ALREADY switched to the new root — briefly showing the new
  // symbol's LTP next to the old symbol's DTE/σ/legs.
  //
  // Combined with a last-good-PER-ROOT cache (B3): a routine 5s
  // refetch (strategy reassigned to a new object, same underlying)
  // never touches this — `_strategyStale` is false the whole time, so
  // `payoffDisplay` below just returns the live, freshly-computed
  // snapshot every cycle. Only a genuine underlying switch enters the
  // stale window; while stale, the cache is keyed by `selectedUnderlying`
  // (the NEW root, not the old one) — so the LAST snapshot successfully
  // computed for THIS SAME (new) root, if one was ever cached earlier
  // this session, is shown instead of blanking to the client stub. A root visited
  // for the very first time this session (no cache entry yet) is the
  // ONLY case that falls through to `_clientPayoffStub`/the "Resolving
  // spot…" placeholder — a genuine cold start, not a routine refetch.
  const _payoffSnapshot = $derived.by(() => ({
    payoff:             _mergedPayoff,
    breakevens:         _mergedRisk?.breakevens ?? strategy?.risk?.breakevens,
    intermediateCurves: strategy?.intermediate_curves || [],
    spanSigmas:         strategy?.span_sigmas,
    spanPct:            strategy?.span_pct,
    dte:                strategy?.days_to_expiry,
    ivProxy:            strategy?.iv_proxy,
    legCount:           (strategy?.legs?.length ?? 0) + _equityLegs.length,
    multiExpiry:        strategy?.multi_expiry ?? false,
    realizedPnl:        chartPnlOffset,
    expiryPnlOffset:    _expiryPnlOffset,
    legSymbols:         (strategy?.legs ?? []).map(/** @param {{symbol:string}} l */ l => l.symbol),
    spotAnchor:         strategy?.spot_anchor_contract
      ? { contract: strategy.spot_anchor_contract,
          source: strategy.spot_source || 'futures',
          expiryISO: _spotAnchorExpiryISO }
      : null,
    netCost:            _netStrategyCost,
  }));

  /** @type {Record<string, any>} */
  let _payoffSnapshotByRoot = $state({});
  // Writes the cache ONLY while `strategy` is genuinely current for
  // `selectedUnderlying` (not stale) — a write during the stale window
  // would cache the OLD root's data under the NEW root's key.
  $effect(() => {
    const snap = _payoffSnapshot;
    const root = selectedUnderlying;
    const isCurrent = !!strategy && !_strategyStale;
    untrack(() => {
      if (isCurrent && root) {
        _payoffSnapshotByRoot = { ..._payoffSnapshotByRoot, [root]: snap };
      }
    });
  });

  /** Atomic overlay data source. Live + current → the fresh snapshot.
   *  Stale (mid underlying-switch) but this root has rendered before
   *  this session → its last-good snapshot, frozen until the new fetch
   *  lands. Null — EITHER never rendered before for this root (cold
   *  start) OR `strategy` was just wiped to null for the CURRENT root
   *  because every F&O leg went expired-but-held (`loadStrategy`'s own
   *  wipe site deletes this root's cache entry at the same moment, so
   *  that case reads identically to cold-start here) — falls through to
   *  the client-side stub / cold-start placeholder. */
  const payoffDisplay = $derived.by(() => {
    if (strategy && !_strategyStale) return _payoffSnapshot;
    return _payoffSnapshotByRoot[selectedUnderlying] ?? null;
  });

  /** P2-A fix (2026-11-29 audit): a short, explicit marker whenever the
   *  Payoff chart's Mark/Exp P&L numbers are NOT priced off a fresh live
   *  fetch for the CURRENT root — mirrors this app's own "last-known-good
   *  must be shown with an explicit marker, never silently passed as
   *  current" rule (the STALE@HH:MM convention in pulseColumns.js and the
   *  TICKS STALE badge in RefreshButton.svelte — reused visually below,
   *  not reinvented). `loadStrategy`'s catch block (see its own comment)
   *  correctly keeps the last-good `strategy` on a failed refetch, but
   *  previously had no visible marker for it at all; the backend's own
   *  `spot_source`/leg `ltp_source` degradation signals were also never
   *  surfaced anywhere on this page.
   *  Null when `payoffDisplay` is null for the ordinary "no legs picked
   *  yet" cold-start case — only the frozen expired-but-held valuation
   *  (this file's own freeze logic, see loadStrategy's `_hasEnabledLegs`
   *  wipe + the P1 cache-clear fix above) is flagged there. */
  const _payoffStaleReason = $derived.by(() => {
    if (!payoffDisplay) {
      return legs.some((/** @type {any} */ l) => l._expiredFrozen) ? 'FROZEN' : null;
    }
    if (_stratFails > 0) return 'LAST-KNOWN-GOOD';
    // Cold start served an EXPIRED cache snapshot (stale-while-revalidate,
    // see `_readCacheEntry`) and no live refetch has landed yet. Checked
    // after LAST-KNOWN-GOOD so a refetch that is actively FAILING on top
    // of a cached restore reports the more actionable reason.
    if (_strategyHydratedStale) return 'CACHED';
    if (strategy?.spot_source === 'fallback') return 'FALLBACK SPOT';
    if (strategy?.spot_source === 'close-db') return 'PREV-CLOSE SPOT';
    if ((strategy?.legs ?? []).some(l => l?.ltp_source === 'avg_cost' || l?.ltp_source === 'estimated')) return 'EST LTP';
    return null;
  });
  const _payoffStaleTitle = $derived.by(() => {
    switch (_payoffStaleReason) {
      case 'FROZEN':           return 'Every leg on this underlying is held past its own expiry freeze — Mark/Exp P&L show the frozen settlement value, not a live re-price.';
      case 'LAST-KNOWN-GOOD':  return 'The latest strategy-analytics refetch failed — showing the last successfully loaded values.';
      case 'CACHED':           return 'Restored from this browser\'s last saved snapshot (older than 5 minutes) — refreshing from the backend now.';
      case 'FALLBACK SPOT':    return 'Backend could not resolve a real anchor contract for the spot price — showing a degraded (strike-derived) fallback spot.';
      case 'PREV-CLOSE SPOT':  return 'Backend resolved spot from the previous close, not a live quote.';
      case 'EST LTP':          return 'At least one leg has no live LTP — priced off its average cost instead.';
      default:                 return '';
    }
  });

</script>

<svelte:head><title>Derivatives | RamboQuant Analytics</title></svelte:head>

<div class="page-header">
  <span class="algo-title-group">
    <h1 class="page-title-chip">Derivatives</h1>
    {#if simActive}
      <span class="opt-mode-pill opt-mode-sim" title="A simulator run is active. Candidates and analytics are sourced from the sim book.">SIMULATOR</span>
    {/if}
  </span>
  <AlgoTimestamp />
  <span class="ml-auto"></span>
  <span class="page-header-actions">
    <RefreshButton onClick={_refreshAll}
                   loading={_refreshing} label="derivatives" />
    <!-- logTabHint="agent" (not "alerts", despite Alerts being
         thematically closer to risk/margin on this page): LogPanel has
         a pre-existing fallback effect that force-flips a seeded
         'alerts' defaultTab to 'agent' the instant it mounts with
         `_canViewAlerts` still false (the view_audit cap read is async
         and starts false on every fresh page load) — and never flips
         it back once the cap resolves true moments later. Seeding
         'alerts' here would deterministically race-lose to that
         one-way fallback on every cold page load. 'agent' (no cap
         gate) is immediate and still contextually relevant (agent-fire
         / risk history). See LogPanel.svelte's own `_canViewAlerts`
         fallback `$effect` if that race is ever fixed upstream. -->
    <PageHeaderActions symbol={selectedUnderlying} logTabHint="agent" />
  </span>
</div>

{#if positionsLoadErr && _brokerWorstState === 'green'}
  <div class="pos-stale-bar" title={positionsLoadErr}>
    <span class="pos-stale-dot" aria-hidden="true"></span>
    <span class="pos-stale-text">Positions delayed</span>
  </div>
{/if}

<!-- Picker bar — two dropdowns + a "+" toggle for the option-chain
     picker. Strategy auto-recomputes whenever the leg set changes;
     no Analyze button needed. -->
<!-- Picker bar — no card wrapper. Account + Underlying + Expiry sit
     directly on the page so they read as inline page-level
     controls rather than as content inside a panel. Both Account
     and Expiry are filters on the Candidates panel; empty = all. -->
<div class="opt-picker mb-3">
  <div class="opt-field opt-field-grow">
    <label class="field-label" for="opt-acct" title="Filter the Candidates / Legs panel and the Snapshot rollup to positions held in these accounts. Empty = all accounts.">Account</label>
    <!-- Plain MultiSelect (not AccountMultiSelect, which forces
         singleSelect=true). Operator: "account dropdown should support
         multi account select like expiry." -->
    <MultiSelect id="opt-acct"
      bind:value={selectedAccounts}
      options={accountChoices.map(a => ({ value: a, label: a }))}
      placeholder={accountChoices.length ? 'All accounts' : 'No accounts loaded'} />
  </div>
  <div class="opt-field opt-field-grow">
    <label class="field-label" for="opt-und">Underlying</label>
    <div class="opt-und-row">
      <Select id="opt-und"
        bind:value={selectedUnderlying}
        options={underlyingOptionsForPicker}
        placeholder={'Pick underlying…'} />
    </div>
    {#if _positionsLoaded && !underlyingChoicesFromBook.length && !holdings.length}
      <div class="opt-und-hint">
        No F&O positions — showing popular.
      </div>
    {/if}
  </div>
  <div class="opt-field">
    <label class="field-label" for="opt-exp">Expiry</label>
    <MultiSelect id="opt-exp"
      bind:value={selectedExpiries}
      options={expiryChoicesForUnderlying.map(x => ({ value: x, label: x }))}
      placeholder={expiryChoicesForUnderlying.length ? 'All expiries' : '—'} />
  </div>
</div>

{#if positionsLoadErr && _brokerWorstState !== 'green'}
  <!-- Full banner only on a genuine outage (broker health is not green).
       When broker is green, snapshot lag shows the inline chip instead.
       Short banner per ops convention (≤35 chars). Full error detail
       logged to console by api.js. -->
  <div class="mb-3 p-2 rounded bg-[var(--c-short-10)] text-[var(--c-short)] text-[0.65rem] border border-[rgba(248,113,113,0.40)]"
       title={positionsLoadErr}>
    Positions feed unavailable — candidates may be stale.
  </div>
{/if}
{#if strategyErr}
  <div class="pos-stale-bar" title={strategyErr}>
    <span class="pos-stale-dot pos-stale-dot-red" aria-hidden="true"></span>
    <span class="pos-stale-text">Strategy analytics unavailable — retry shortly.</span>
  </div>
{/if}

{#if !strategy && !strategyErr && !loading && !_allDrafts.length}
  <div class="text-[0.65rem] text-[var(--c-muted)] italic mb-3">
    {#if !selectedUnderlying}
      Pick an underlying to surface {simActive ? 'sim' : 'live'} candidates, or click
      <b>+ Add</b> to drop a draft strike into the payoff.
    {:else if candidatePositions.length === 0}
      No {simActive ? 'sim' : 'live'} positions on <b>{selectedUnderlying}</b> and no drafts yet.
      Click <b>+ Add</b> to drop a draft strike on this underlying.
    {:else if _allEnabledLegsZeroQty}
      All {simActive ? 'sim' : 'live'} positions on <b>{selectedUnderlying}</b> are closed — no open payoff to render.
      Click <b>+ Add</b> to model a hypothetical strike.
    {:else if _legsAreEqOnly}
      Only equity holdings for <b>{selectedUnderlying}</b> — no F&amp;O legs in book.
      Enable <b>Include Holdings</b> above to plot the linear stock payoff, or click
      <b>+ Add</b> to drop a derivative strike.
    {:else}
      No legs selected. Tick at least one row in the Candidates panel
      below to render the payoff.
    {/if}
  </div>
{/if}

<!-- Drafts editor — operator-typed hypothetical positions. Each row has
     editable symbol/qty/avg_cost/ltp + a delete. Drafts whose symbol
     matches the selected underlying also appear (read-only) in the
     Candidates panel below so they can be picked / checked alongside
     live + sim positions. -->
{#if drafts.length}
  <div class="algo-status-card cmd-surface p-3 mb-3 opt-drafts-card" data-status="inactive">
    <!-- 2026-10 CardHeader adoption sweep — plain title + meta text,
         no button group (nothing to preserve beyond the text itself). -->
    <CardHeader title="Drafts" showControls={false} detectOverflow={false}>
      {#snippet left()}
        <span class="opt-section-meta">({drafts.length}) — hypothetical positions; appear in Candidates when their symbol matches the underlying</span>
      {/snippet}
    </CardHeader>
    <div class="leg-grid">
      <div class="leg-headrow">
        <span>Symbol</span>
        <span>Qty</span>
        <span>Avg cost</span>
        <span>LTP</span>
        <span>Source</span>
        <!-- Blank spacer keeps this header's 6-column grid aligned with
             each draft row's trailing .leg-del column below. -->
        <span></span>
      </div>
      {#each drafts as _d, i (drafts[i].id)}
        <div class="leg-row">
          <input type="text" class="field-input"
            placeholder="NIFTY25APR22000CE"
            bind:value={drafts[i].symbol} />
          <input type="number" class="field-input"
            placeholder="±qty"
            bind:value={drafts[i].qty} />
          <input type="number" class="field-input"
            placeholder="₹"
            step="0.05"
            bind:value={drafts[i].avg_cost} />
          <input type="number" class="field-input"
            placeholder="₹ (auto from broker)"
            step="0.05"
            bind:value={drafts[i].ltp} />
          <span class="leg-source leg-source-draft">draft</span>
          <button type="button" class="leg-del"
                  title="Remove this draft"
                  onclick={() => removeDraft(drafts[i].id)}>×</button>
        </div>
      {/each}
    </div>
  </div>
{/if}

<!-- ───── Option-chain picker — opens via "+ Add" button ───────────────
     Browse strikes for the chosen underlying and click +CE / +PE / a
     futures pill to drop a draft into the Drafts panel. Drafts that
     match the page's selected underlying then auto-show in Candidates,
     re-running the strategy analytics with the new leg included. -->
<!-- In-page Option-chain panel removed — the canonical chain UI is
     the SymbolPanel modal opened by the Chain button. Earlier
     this file rendered a second chain panel inline so the operator
     saw two chains simultaneously (one with +W watchlist buttons,
     one without). Single source of truth now lives in OptionChainTab. -->

<div class="opt-payoff-legs-row">
<!-- Payoff card visibility is driven off `selectedUnderlying`, not
     strategy / stub existence. The card mounts as soon as the picker
     has a symbol pinned (POPULAR_UNDERLYINGS[0]='NIFTY' on cold start)
     so operators never see a blank workspace while positions +
     instruments + strategy resolve. When strategy is null and the
     client stub can't produce a curve (cold-start spot=0, no ticks
     yet), we pass an empty array and OptionsPayoff renders its
     "Pick legs to see payoff." placeholder inside the card frame. -->
{#if selectedUnderlying}
  <div class="opt-payoff opt-payoff-full algo-status-card cmd-surface p-3"
    class:fs-card-on={_fsPayoff}>
    <!-- Single-row header — title + EV + Greeks chips, plus the global
         fullscreen toggle. Net Dr/Cr / MAX P / MAX L chips
         removed 2026-07-01 per operator ("on payoff line show ev and
         greeks. remove other chips"); the same numbers are still available
         in the Aggregate / Risk kv-block below the chart. SPOT / TDAY /
         EXP / DTE / σ / LEGS live in the on-chart stat overlay. -->
    <CardHeader
      title="Payoff"
      loading={loading || _strategyInFlight > 0}
      bind:isFullscreen={_fsPayoff}
      label="Payoff"
      onRefresh={_refreshAll}
      bind:refreshLoading={_refreshing}
      showSearch={false}
      detectOverflow={false}
      onDownload={_payoffClipVisible ? _downloadPayoffClip : null}
      downloadLoading={_payoffClipBusy}
      downloadDisabled={!_payoffClipVisible}
      downloadTitle={_payoffClipBusy
        ? 'Rendering payoff clip…'
        : !_payoffClipVisible
          ? 'Sign in to download the payoff clip'
          : `Download payoff clip (${selectedUnderlying || 'underlying'}) as MP4`}
    >
      {#snippet middle()}
        <div class="opt-section-chips scroll-x">
          <!-- Expected value chip — probability-weighted average payoff
               under the lognormal distribution. Positive = positive
               expectancy; negative = lose money on average. Companion
               to POP for assessing trade quality (POP alone is
               misleading on asymmetric clip sizes). -->
          <span class="opt-section-tag tf-cell {(_mergedEv ?? 0) >= 0 ? 'tag-long' : 'tag-short'}">
            EV <button type="button" class="greek-val-trigger"
                bind:this={_evHintAnchor}
                aria-expanded={_evHintOpen}
                aria-controls="greek-hint-ev"
                onclick={() => { _evHintOpen = !_evHintOpen; }}
                >{fmtMoney(_mergedEv, false)}{_mergedEvPct != null ? ` (${pctFmt(_mergedEvPct)})` : ''}</button>
            <InfoHint popup hideButton id="greek-hint-ev" anchor={_evHintAnchor}
              bind:open={_evHintOpen}
              panel title="EV"
              text="Expected value — probability-weighted average payoff at expiry. ev_pct = EV / |entry cost|." />
          </span>
          <!-- Greeks chips — full Δ Γ Θ 𝒱 ρ surfaced inline in the payoff
               header so the operator sees position-level direction /
               convexity / decay / volatility / rate exposure without
               scrolling to the Greeks card below. Same `.opt-section-tag`
               chip chrome; greek-tagged variant uses a sky-cyan tint to
               read as distinct from the amber Net / Max chips. Sign-tinted
               variants on theta / vega / rho since those flip sign with
               credit vs debit structures. -->
          <!-- Null-safe access — Svelte 5 can evaluate template expressions
               inside `{#if strategy}` blocks in the same reactive flush as
               the guard's own update. When `strategy` transitions to null
               (during loadStrategy underlying-change), the inner `.delta`
               etc. access threw TypeError, poisoning the scheduler and
               freezing all downstream $state writes (instrumentsReady,
               etc.) — causing the page-wide hang. `?.` throughout so the
               expression returns undefined instead of throwing; pctFmt
               renders '—' for undefined. -->
          <span class="opt-section-tag tf-cell tag-greek">
            Δ <button type="button" class="greek-val-trigger"
                bind:this={_greekHintAnchor.delta}
                aria-expanded={_greekHintOpen.delta}
                aria-controls="greek-hint-delta"
                onclick={() => { _greekHintOpen.delta = !_greekHintOpen.delta; }}
                >{pctFmt((_mergedGreeks ?? strategy?.aggregate_greeks)?.delta)}</button>
            <InfoHint popup hideButton id="greek-hint-delta" anchor={_greekHintAnchor.delta}
              bind:open={_greekHintOpen.delta}
              panel title="Delta (Δ)"
              text="Delta — net directional exposure. +50 ≈ ₹50 gained per ₹1 spot rise. Includes +qty for enabled equity-holding legs." />
          </span>
          <span class="opt-section-tag tf-cell tag-greek">
            Γ <button type="button" class="greek-val-trigger"
                bind:this={_greekHintAnchor.gamma}
                aria-expanded={_greekHintOpen.gamma}
                aria-controls="greek-hint-gamma"
                onclick={() => { _greekHintOpen.gamma = !_greekHintOpen.gamma; }}
                >{pctFmt((_mergedGreeks ?? strategy?.aggregate_greeks)?.gamma)}</button>
            <InfoHint popup hideButton id="greek-hint-gamma" anchor={_greekHintAnchor.gamma}
              bind:open={_greekHintOpen.gamma}
              panel title="Gamma (Γ)"
              text="Gamma — rate-of-change of delta as spot moves. High Γ = position is becoming more/less directional quickly." />
          </span>
          <span class="opt-section-tag tf-cell tag-greek {((_mergedGreeks ?? strategy?.aggregate_greeks)?.theta ?? 0) < 0 ? 'tag-greek-neg' : ''}">
            Θ <button type="button" class="greek-val-trigger"
                bind:this={_greekHintAnchor.theta}
                aria-expanded={_greekHintOpen.theta}
                aria-controls="greek-hint-theta"
                onclick={() => { _greekHintOpen.theta = !_greekHintOpen.theta; }}
                >{pctFmt((_mergedGreeks ?? strategy?.aggregate_greeks)?.theta)}</button>
            <InfoHint popup hideButton id="greek-hint-theta" anchor={_greekHintAnchor.theta}
              bind:open={_greekHintOpen.theta}
              panel title="Theta (Θ)"
              text="Theta — daily decay in rupees. Positive when net short premium. A Θ of −5 = position loses ₹5/day from time decay alone." />
          </span>
          <span class="opt-section-tag tf-cell tag-greek {((_mergedGreeks ?? strategy?.aggregate_greeks)?.vega ?? 0) < 0 ? 'tag-greek-neg' : ''}">
            𝒱 <button type="button" class="greek-val-trigger"
                bind:this={_greekHintAnchor.vega}
                aria-expanded={_greekHintOpen.vega}
                aria-controls="greek-hint-vega"
                onclick={() => { _greekHintOpen.vega = !_greekHintOpen.vega; }}
                >{pctFmt((_mergedGreeks ?? strategy?.aggregate_greeks)?.vega)}</button>
            <InfoHint popup hideButton id="greek-hint-vega" anchor={_greekHintAnchor.vega}
              bind:open={_greekHintOpen.vega}
              panel title="Vega (𝒱)"
              text="Vega — P&L change per 1% IV move. Positive = long volatility (benefits from IV expansion)." />
          </span>
          <span class="opt-section-tag tf-cell tag-greek {((_mergedGreeks ?? strategy?.aggregate_greeks)?.rho ?? 0) < 0 ? 'tag-greek-neg' : ''}">
            ρ <button type="button" class="greek-val-trigger"
                bind:this={_greekHintAnchor.rho}
                aria-expanded={_greekHintOpen.rho}
                aria-controls="greek-hint-rho"
                onclick={() => { _greekHintOpen.rho = !_greekHintOpen.rho; }}
                >{pctFmt((_mergedGreeks ?? strategy?.aggregate_greeks)?.rho)}</button>
            <InfoHint popup hideButton id="greek-hint-rho" anchor={_greekHintAnchor.rho}
              bind:open={_greekHintOpen.rho}
              panel title="Rho (ρ)"
              text="Rho — sensitivity to a 1% rate change. Mostly cosmetic for short-dated index options." />
          </span>
        </div>
      {/snippet}
      {#snippet right()}
        <!-- P2-A fix (2026-11-29 audit) — degraded/frozen data marker.
             Reuses the app's existing STALE@HH:MM amber-pill convention
             (pulseColumns.js / RefreshButton.svelte's TICKS STALE badge)
             rather than inventing a new visual. -->
        {#if _payoffStaleReason}
          <span class="payoff-stale-badge" title={_payoffStaleTitle}>{_payoffStaleReason}</span>
        {/if}
        <!-- Scoped per-underlying draft-inclusion toggle (2026-10 round 2).
             Visible only when the CURRENT underlying (candidatePositions
             is already scoped to selectedUnderlying) has a draft leg —
             same `c.source === 'draft'` check the Legs-grid Clear button
             above uses, so button visibility and the gate inside
             _isLegEnabled can never disagree on what counts as a draft. -->
        {#if candidatePositions.some(c => c.source === 'draft')}
          {@const _draftKey = selectedUnderlying.toUpperCase()}
          {@const _draftOn = _draftIncludeByUnderlying.get(_draftKey) !== false}
          <button type="button" class="payoff-draft-toggle"
            class:is-on={_draftOn}
            onclick={() => _toggleDraftInclude(_draftKey)}
            title={_draftOn
              ? `Draft legs on ${selectedUnderlying} count toward payoff/Greeks/Snapshot — click to exclude`
              : `Draft legs on ${selectedUnderlying} are excluded from payoff/Greeks/Snapshot — click to include`}>
            DRAFT {_draftOn ? 'ON' : 'OFF'}
          </button>
        {/if}
      {/snippet}
    </CardHeader>
    <!--
      Stale-comment correction (P2-B fix, 2026-11-29 audit): this
      comment used to claim `spot_source==='fallback'` forced
      `loading=true` here — no such check ever existed at this call
      site (`loading` below is `!payoffDisplay && (loading ||
      _strategyStale)`, with no `spot_source` reference at all). What
      actually protects against a wrong number when the backend
      resolves a degenerate/fallback spot (e.g. CRUDEOIL future not
      found in any broker's instruments cache → strike-as-spot) is
      INSIDE OptionsPayoff.svelte: the expiry dart, the Exp P&L pill,
      AND (as of this fix) the Mark P&L/MARK ADJ/Exp P&L text readouts
      all share one `spot >= sMin && spot <= sMax` guard — when the
      live front-month spot this page passes in falls outside the
      backend curve's own grid range, all of them suppress together
      rather than `interpAt()`'s out-of-range clamp (derivativesMath.js)
      printing a real-looking but wrong edge-of-curve number. See
      OptionsPayoff.svelte's own comment at that guard for the full
      writeup. The `_payoffStaleReason` badge above (P2-A fix) is the
      separate, operator-visible marker for a degraded `spot_source`.
    -->
    <div class="card-body">
      <OptionsPayoff
        payoff={payoffDisplay ? payoffDisplay.payoff : (_clientPayoffStub ?? [])}
        spot={payoffSpot}
        prevClose={payoffPrevClose}
        breakevens={payoffDisplay?.breakevens}
        intermediateCurves={payoffDisplay?.intermediateCurves ?? []}
        spanSigmas={payoffDisplay?.spanSigmas}
        spanPct={payoffDisplay?.spanPct}
        dte={payoffDisplay?.dte}
        ivProxy={payoffDisplay?.ivProxy}
        legCount={payoffDisplay ? payoffDisplay.legCount : _equityLegs.length}
        multiExpiry={payoffDisplay?.multiExpiry ?? false}
        realizedPnl={payoffDisplay?.realizedPnl ?? 0}
        expiryPnlOffset={payoffDisplay?.expiryPnlOffset ?? 0}
        dayPnl={candidatesDayPnl}
        dayPnlPct={candidatesDayPnlPct}
        expPnlCostBasis={candidatesExpCostBasis}
        legSymbols={payoffDisplay?.legSymbols ?? []}
        spotAnchor={payoffDisplay?.spotAnchor ?? null}
        includeHoldings={_includeHoldings}
        onToggleHoldings={_flipHoldings}
        netCost={payoffDisplay?.netCost}
        loading={!payoffDisplay && (loading || _strategyStale)}
        legSignature={_legSignature}
        height={320} />
    </div>
  </div>
{/if}

<!-- Candidates — sits between the payoff chart above and the
     Aggregate / Greeks / Risk cards below. Reading order: see the
     chart → see which legs feed it → see the maths beneath. Each
     row carries position info (qty / cost / LTP / P&L) plus per-leg
     analytics (IV / Δ / Θ / 𝒱) joined from the latest strategy
     response by symbol. Horizontal + vertical overflow scrolling. -->
<!-- Card always mounted — empty-state placeholder lives inside.
     Operator: "The cards should always exist. The grids should have
     refreshed data in the cards without destroying the cards and
     grids." -->
  <div class="algo-status-card cmd-surface p-3 opt-legs-card"
    data-status="inactive"
    class:fs-card-on={_fsLegs}>
    <!-- Legs header — 2026-10 CardHeader adoption sweep; view picker
         migrated from a 2-option AlgoTabs strip to a 3-option Select
         dropdown in 2026-11 (Legs/Paired/Exp Close). The dropdown is
         still the card identifier (no `title` prop, same as the
         Payoff/Snapshot precedent elsewhere on this page), now carried
         in CardHeader's `middle` zone; the underlying chip moves to
         `prefix` (renders before it, matching its old left-most
         position); CardControls' own props map 1:1 onto CardHeader's
         forwarded props, so the full button set (search/download/
         fullscreen/refresh) is unchanged — only the wrapper
         markup changed. -->
    <CardHeader
      title="Positions"
      bind:isFullscreen={_fsLegs}
      bind:filter={_filterLegs}
      label="Legs"
      onRefresh={_refreshAll}
      bind:refreshLoading={_refreshing}
      detectOverflow={false}
      onDownload={() => exportRowsToCsv(
        displayedCandidates,
        [
          { header: 'Symbol',    key: 'symbol' },
          { header: 'Exchange',  key: 'exchange' },
          { header: 'Account',   key: 'account' },
          { header: 'Qty',       key: 'qty' },
          { header: 'Avg',       key: 'avg_cost',        format: (v) => v == null ? '' : String(v) },
          { header: 'LTP',       key: 'ltp',             format: (v) => v == null ? '' : String(v) },
          { header: 'Day P&L',   key: 'day_change_val',  format: (v) => v == null ? '' : String(v) },
          { header: 'P&L',       key: 'pnl',             format: (v) => v == null ? '' : String(v) },
          // Source column (2026-10, leakage audit) — this export previously
          // shipped draft/provisional/draft_store rows with zero visible
          // distinction from a real broker row once the data left the
          // (magenta-tinted) grid for a CSV. 'live' is the real-position
          // default (buildCandidatePositions never sets `source` to a
          // falsy value for a genuine broker row, but the fallback covers
          // it defensively).
          { header: 'Source',    key: 'source',          format: (v) => String(v || 'live').toUpperCase() },
        ],
        'legs.csv'
      )}
    >
      {#snippet middle()}
        <!-- View picker replaces the static title — operator switches
             between the unpaired leg list, the CE/PE auto-paired leg
             list, and the close-list summary. 2026-11: converted from
             a 2-option AlgoTabs strip (Legs/Exp close) to this
             3-option Select dropdown (Legs/Paired/Exp Close) — same
             `$lib/Select.svelte` component already used for the
             Underlying picker above (`id="opt-und"`), same bind:value
             convention. Each option's live row count is folded into
             its own label text (operator-confirmed) rather than a
             separate badge, since a closed dropdown can only show one
             label at a time.
             Each label reads its OWN independently-computed count
             (`_legsViewCount` / `_pairedViewCount` / `expiryCloseTotal`)
             — never `displayedCandidates.length` for Legs/Paired, which
             depends on whichever mode is CURRENTLY active. Before
             `consolidateLotSplitPieces` existed, 'legs' and 'paired'
             always produced the same row count, so sharing that one
             expression between both labels was harmless; now that
             'legs' can genuinely consolidate rows, the inactive
             option's label would otherwise show the wrong count. -->
        <div class="cand-view-select">
          <Select id="opt-legs-view"
            bind:value={legsTab}
            options={[
              { value: 'legs',   label: `Legs (${_legsViewCount})` },
              { value: 'paired', label: `Paired (${_pairedViewCount})` },
              { value: 'expiry', label: `Exp Close (${expiryCloseTotal})` },
            ]} />
        </div>
      {/snippet}
      {#snippet right()}
        <!-- 2026-10 round 2: hidden entirely at 0 selected (was: always
             rendered, disabled) — selection starts via long-press/
             right-click on a draft row, not a checkbox. Cancel/✕ sits
             alongside so the operator can exit selection without
             deleting anything. -->
        {#if candidatePositions.some(c => c.source === 'draft') && _selectedDraftIds.size > 0}
          <button type="button" class="legs-draft-cancel-btn"
            onclick={_cancelDraftSelection}
            title="Exit selection without removing anything">
            ✕
          </button>
          <button type="button" class="legs-clear-drafts-btn"
            onclick={_clearSelectedDrafts}
            title="Remove the selected draft position(s) from the Payoff store — not a real broker order">
            Clear Selected Drafts ({_selectedDraftIds.size})
          </button>
        {/if}
      {/snippet}
    </CardHeader>
      {#if hiddenByAccount.rows > 0}
        <div class="cand-hidden-hint" title="Picker scopes legs to the chosen accounts. Clear the Account filter to include these rows in the payoff.">
          Hiding {hiddenByAccount.rows} position{hiddenByAccount.rows === 1 ? '' : 's'} on {hiddenByAccount.accts} other account{hiddenByAccount.accts === 1 ? '' : 's'}
        </div>
      {/if}
      <!-- Draft/Provisional payoff toggle REMOVED (2026-10 draft-
           simplification, .claude/PLAN.md "Simplify draft positions to
           'a real position, with 3 exceptions'") — provisional (~),
           draft-store (D), and payoff draft legs now always count
           toward the payoff curve/analytics, same as any real leg. The
           existing per-row `enabledSymbols`/`_isLegEnabled` checkbox
           (the header "select all" + each leg row's own checkbox) is
           now the ONLY per-leg inclusion control. -->
      <div class="cand-scroll algo-grid-chrome fs-content-fill"
           bind:clientWidth={_candScrollW}
           style="--fs-chrome-h: 4.5rem; --cand-vw: {_candScrollW}px; --pin-left-symbol: {_pinLeftSymbol}px; --pin-left-account: {_pinLeftAccount}px;">
        <div class="cand-grid" class:cand-grid-no-state={legsTab === 'legs'}>
          <!-- Header row checkbox = master toggle. Checked when
               EVERY candidate is on; unchecked when none; the
               middle "indeterminate" state is rendered via the JS
               input.indeterminate property when some-but-not-all
               are on. Click flips every row to the opposite of the
               current "all-on" state (operator: easier than
               clicking 12 checkboxes when starting from a fresh
               page). Stops click propagation so the surrounding
               grid-row toggle handlers don't double-fire. -->
          <!-- Sort-direction glyph — rendered UNCONDITIONALLY inside every
               sortable header span (see the sort-header comment below) and
               toggled via visibility:hidden/visible (never display:none),
               so toggling which column is sorted never reflows the
               column's own width. Styled to match the ag-Grid sort-icon
               convention (app.css .ag-sort-indicator-icon). -->
          {#snippet _candSortGlyph(key)}
            <span class="cand-sort-glyph" aria-hidden="true"
                  style:visibility={candSort.column === key ? 'visible' : 'hidden'}>{candSort.glyph(key) ?? '▲'}</span>
          {/snippet}
          <div class="cand-headrow">
            <!-- Pinned-cell wrapper (2026-11-29 audit fix, P1) — mirrors
                 the leg row's identical fix (CandidateLegRow.svelte,
                 same date): a bare <input> only ever painted its own
                 ~0.9rem box, so `grid-pin-bg`'s opaque composite never
                 covered the REST of this 0px-left pinned track, leaking
                 scrolled numeric content on both sides of the checkbox
                 even in a static frame. Same structural fix the anchor
                 row's `.cand-anchor-checkbox-cell` and the TOTAL row's
                 filler `.cand-pin-cb` span already use for this exact
                 column — this header is the one row type that hadn't
                 adopted it yet. -->
            <span class="cand-pin-cb grid-pin-sticky grid-pin-bg">
              <input type="checkbox"
                     class="cand-check cand-check-master"
                     aria-label="Toggle all positions"
                     title={allCandidatesOn
                       ? 'Uncheck all positions'
                       : 'Check all positions'}
                     checked={allCandidatesOn}
                     bind:this={allCandidatesEl}
                     onclick={(e) => { e.stopPropagation(); toggleAllCandidates(); }} />
            </span>
            <!-- State column header — matches second grid-template-columns track (28px).
                 Not sortable. Removed from layout entirely (not just blanked) on the
                 unpaired 'legs' view — that view's entire point is to show positions
                 WITHOUT CE/PE pairing, so a pairing-state column there is meaningless.
                 `.cand-grid-no-state` (below) drops the matching 28px track from the
                 parent grid at the same time this header cell is removed, so the
                 remaining columns reflow with no empty gap. Stays visible on 'paired'
                 and on 'expiry' (the track stays, but each row's own cell renders
                 empty — CandidateLegRow.svelte's own decision). -->
            {#if legsTab !== 'legs'}
              <span class="cand-state-hdr grid-pin-sticky grid-pin-bg" title="Position state: GTT (green) / Paired (cyan) / Orphan (amber)">St</span>
            {/if}
            <!-- Column-sort headers (2026-11, column-sort plan) —
                 role="columnheader" (not "button" — ag-Grid's own a11y
                 convention, and avoids the "aria-sort unsupported on
                 role=button" a11y warning) + aria-sort + onclick/onkeydown
                 toggle the shared candSort (columnSort.svelte.js). Inert
                 (class:cand-hdr-disabled, no-op handlers) on the Exp Close
                 tab — its own band/theta ordering would be corrupted by a
                 column sort. The glyph span renders UNCONDITIONALLY and
                 toggles visibility (never display:none) so toggling sort
                 never reflows the column's own width. -->
            <!-- Symbol header — hyphenated form below carries the
                 expiry month inline (e.g. NIFTY-26JUN-22000-CE) so a
                 separate Expiry column would be redundant. -->
            <span class="cand-sym-acct grid-pin-sticky grid-pin-bg" role="columnheader" tabindex="0" class:cand-hdr-disabled={legsTab === 'expiry'}
                  bind:clientWidth={_pinSymbolHeaderW}
                  aria-sort={candSort.ariaSort('symbol')}
                  onclick={() => _toggleCandSort('symbol')}
                  onkeydown={(e) => _candSortKeydown(e, 'symbol')}>
              Symbol{@render _candSortGlyph('symbol')}
            </span>
            <!-- Account header — relocated here (2026-11-28, operator:
                 "add account column right after symbol, pin symbol +
                 account like pulse's fixed columns"). Was previously the
                 17th track (after Extrinsic, before IV); same header cell,
                 same `acct` sort key — only its position in the DOM/track
                 order moved, in lockstep with the leg row, underlying-
                 anchor row and TOTAL row cells below, and with BOTH
                 `.cand-grid`/`.cand-grid-no-state` track lists. -->
            <span class="cand-acct-cell grid-pin-sticky grid-pin-bg grid-pin-divider" role="columnheader" tabindex="0" class:cand-hdr-disabled={legsTab === 'expiry'}
                  aria-sort={candSort.ariaSort('acct')}
                  onclick={() => _toggleCandSort('acct')}
                  onkeydown={(e) => _candSortKeydown(e, 'acct')}>
              Acct{@render _candSortGlyph('acct')}
            </span>
            <span class="num" role="columnheader" tabindex="0" class:cand-hdr-disabled={legsTab === 'expiry'}
                  aria-sort={candSort.ariaSort('ltp')}
                  onclick={() => _toggleCandSort('ltp')}
                  onkeydown={(e) => _candSortKeydown(e, 'ltp')}>
              LTP{@render _candSortGlyph('ltp')}
            </span>
            <span class="num cand-chg-sep-hdr" role="columnheader" tabindex="0" class:cand-hdr-disabled={legsTab === 'expiry'}
                  aria-sort={candSort.ariaSort('chg')}
                  onclick={() => _toggleCandSort('chg')}
                  onkeydown={(e) => _candSortKeydown(e, 'chg')}>
              Chg %{@render _candSortGlyph('chg')}
            </span>
            <span class="num" role="columnheader" tabindex="0" class:cand-hdr-disabled={legsTab === 'expiry'}
                  title="Qty in F&O lot units. Option / futures positions use the contract's own lot; other rows show 0."
                  aria-sort={candSort.ariaSort('lots')}
                  onclick={() => _toggleCandSort('lots')}
                  onkeydown={(e) => _candSortKeydown(e, 'lots')}>
              Lots{@render _candSortGlyph('lots')}
            </span>
            <!-- Model Price (2026-12-03) — raw per-leg model-derived fair
                 value (frozen-vol Black-Scholes/Black-76 reprice), inserted
                 right after Lots per the operator-approved reorder. -->
            <span class="num" role="columnheader" tabindex="0" class:cand-hdr-disabled={legsTab === 'expiry'}
                  title="Model-derived fair value (frozen-vol Black-Scholes/Black-76 reprice) — options and futures only."
                  aria-sort={candSort.ariaSort('modelPrice')}
                  onclick={() => _toggleCandSort('modelPrice')}
                  onkeydown={(e) => _candSortKeydown(e, 'modelPrice')}>
              Model{@render _candSortGlyph('modelPrice')}
            </span>
            <span class="num" role="columnheader" tabindex="0" class:cand-hdr-disabled={legsTab === 'expiry'}
                  aria-sort={candSort.ariaSort('qty')}
                  onclick={() => _toggleCandSort('qty')}
                  onkeydown={(e) => _candSortKeydown(e, 'qty')}>
              Qty{@render _candSortGlyph('qty')}
            </span>
            <span class="num" role="columnheader" tabindex="0" class:cand-hdr-disabled={legsTab === 'expiry'}
                  title="Quantity carried overnight from yesterday's session close."
                  aria-sort={candSort.ariaSort('onQty')}
                  onclick={() => _toggleCandSort('onQty')}
                  onkeydown={(e) => _candSortKeydown(e, 'onQty')}>
              O/N Qty{@render _candSortGlyph('onQty')}
            </span>
            <span class="num" role="columnheader" tabindex="0" class:cand-hdr-disabled={legsTab === 'expiry'}
                  aria-sort={candSort.ariaSort('avg')}
                  onclick={() => _toggleCandSort('avg')}
                  onkeydown={(e) => _candSortKeydown(e, 'avg')}>
              Avg{@render _candSortGlyph('avg')}
            </span>
            <span class="num" role="columnheader" tabindex="0" class:cand-hdr-disabled={legsTab === 'expiry'}
                  aria-sort={candSort.ariaSort('pclose')}
                  onclick={() => _toggleCandSort('pclose')}
                  onkeydown={(e) => _candSortKeydown(e, 'pclose')}>
              P.Close{@render _candSortGlyph('pclose')}
            </span>
            <span class="num" role="columnheader" tabindex="0" class:cand-hdr-disabled={legsTab === 'expiry'}
                  title="Today's change in P&L (broker-agnostic split formula). Sum across all rows = strip's P∆ chip."
                  aria-sort={candSort.ariaSort('dayPnl')}
                  onclick={() => _toggleCandSort('dayPnl')}
                  onkeydown={(e) => _candSortKeydown(e, 'dayPnl')}>
              Day P&amp;L{@render _candSortGlyph('dayPnl')}
            </span>
            <span class="num" role="columnheader" tabindex="0" class:cand-hdr-disabled={legsTab === 'expiry'}
                  title="Cumulative P&L on the position (lifetime, broker-reported). Sum across all rows = strip's P chip."
                  aria-sort={candSort.ariaSort('pnl')}
                  onclick={() => _toggleCandSort('pnl')}
                  onkeydown={(e) => _candSortKeydown(e, 'pnl')}>
              P&amp;L{@render _candSortGlyph('pnl')}
            </span>
            <span class="num" role="columnheader" tabindex="0" class:cand-hdr-disabled={legsTab === 'expiry'}
                  title="P&L as a % of cost basis (avg × qty)."
                  aria-sort={candSort.ariaSort('pnlPct')}
                  onclick={() => _toggleCandSort('pnlPct')}
                  onkeydown={(e) => _candSortKeydown(e, 'pnlPct')}>
              P&amp;L %{@render _candSortGlyph('pnlPct')}
            </span>
            <span class="num" role="columnheader" tabindex="0" class:cand-hdr-disabled={legsTab === 'expiry'}
                  title="P&L if every contract expired RIGHT NOW at the current underlying spot — intrinsic value minus cost basis. Futures + equity track spot 1:1, so this matches their P&L. Options strip out time value and show only intrinsic settlement."
                  aria-sort={candSort.ariaSort('expPnl')}
                  onclick={() => _toggleCandSort('expPnl')}
                  onkeydown={(e) => _candSortKeydown(e, 'expPnl')}>
              Exp P&amp;L{@render _candSortGlyph('expPnl')}
            </span>
            <!-- Extrinsic/Capt % swapped (2026-12-03) — Exp P&L -> Extrinsic
                 -> Capt % now matches MarketPulse's own column order exactly
                 (that surface's cluster was already Extrinsic before Capt %;
                 this grid previously had the reverse). -->
            <span class="num" role="columnheader" tabindex="0" class:cand-hdr-disabled={legsTab === 'expiry'}
                  title="Extrinsic value in P&L terms — Exp P&amp;L minus (ltp−avg)×qty. Positive = time value still in the option premium."
                  aria-sort={candSort.ariaSort('extrinsic')}
                  onclick={() => _toggleCandSort('extrinsic')}
                  onkeydown={(e) => _candSortKeydown(e, 'extrinsic')}>
              Extrinsic{@render _candSortGlyph('extrinsic')}
            </span>
            <span class="num" role="columnheader" tabindex="0" class:cand-hdr-disabled={legsTab === 'expiry'}
                  title="Lifetime P&L as a % of theoretical Exp P&L — how much of the eventual payoff has been captured so far."
                  aria-sort={candSort.ariaSort('captPct')}
                  onclick={() => _toggleCandSort('captPct')}
                  onkeydown={(e) => _candSortKeydown(e, 'captPct')}>
              Capt %{@render _candSortGlyph('captPct')}
            </span>
            <span class="num" role="columnheader" tabindex="0" class:cand-hdr-disabled={legsTab === 'expiry'}
                  aria-sort={candSort.ariaSort('iv')}
                  onclick={() => _toggleCandSort('iv')}
                  onkeydown={(e) => _candSortKeydown(e, 'iv')}>
              IV{@render _candSortGlyph('iv')}
            </span>
            <span class="num" role="columnheader" tabindex="0" class:cand-hdr-disabled={legsTab === 'expiry'}
                  aria-sort={candSort.ariaSort('delta')}
                  onclick={() => _toggleCandSort('delta')}
                  onkeydown={(e) => _candSortKeydown(e, 'delta')}>
              Δ{@render _candSortGlyph('delta')}
            </span>
            <span class="num" role="columnheader" tabindex="0" class:cand-hdr-disabled={legsTab === 'expiry'}
                  aria-sort={candSort.ariaSort('gamma')}
                  onclick={() => _toggleCandSort('gamma')}
                  onkeydown={(e) => _candSortKeydown(e, 'gamma')}>
              Γ{@render _candSortGlyph('gamma')}
            </span>
            <span class="num" role="columnheader" tabindex="0" class:cand-hdr-disabled={legsTab === 'expiry'}
                  aria-sort={candSort.ariaSort('theta')}
                  onclick={() => _toggleCandSort('theta')}
                  onkeydown={(e) => _candSortKeydown(e, 'theta')}>
              Θ{@render _candSortGlyph('theta')}
            </span>
            <span class="num" role="columnheader" tabindex="0" class:cand-hdr-disabled={legsTab === 'expiry'}
                  aria-sort={candSort.ariaSort('vega')}
                  onclick={() => _toggleCandSort('vega')}
                  onkeydown={(e) => _candSortKeydown(e, 'vega')}>
              𝒱{@render _candSortGlyph('vega')}
            </span>
            <span class="num"
                  title="Expected value — probability-weighted average payoff. Per-leg EV requires backend support and shows '—' today; the TOTAL footer carries the strategy-level EV.">
              EV
            </span>
          </div>
          <!-- Body wrapper — groups header-less content (leg rows +
               empty-state) into ONE grid item so fullscreen mode can
               give it a dedicated `1fr` row track and pin TOTAL to a
               trailing `auto` track below it (ag-Grid "pinned bottom
               row" idiom — see `.cand-grid`'s fs-card-on override).
               `grid-template-columns: subgrid` keeps every leg row's
               own subgrid chain resolving against the SAME outer
               `.cand-grid` column tracks as before — this wrapper adds
               a nesting level but does not own or redefine any track
               sizing itself. Non-fullscreen layout is unaffected: with
               no explicit `grid-template-rows` override, this wrapper
               still collapses to a single auto-sized row exactly like
               the flat row list did pre-wrapper. -->
          <div class="cand-body-rows">
          {#if legsUnderlyingAnchor}
            <!-- Underlying-anchor row — display-only (not itself a
                 tradable leg, never enters TOTAL/payoff/CSV), but
                 otherwise decorated like every other leg row (2026-10-18,
                 operator follow-up): St badge matches P1/P2's own
                 button-in-cell structure, row background matches
                 Positions' own `--c-underlying-bg` (the same purple
                 `row-und` treatment MarketPulse already uses — NOT the
                 gray this row first shipped with), the right-edge bar is
                 green/red by price direction vs prev close (not a flat
                 gray — "like the rest of rows in legs"), and the
                 checkbox is always checked + disabled ("protected" —
                 visually present for row-shape consistency, can't be
                 unchecked since there's nothing real to toggle). See
                 `legsUnderlyingAnchor`'s own comment above for why it's
                 still excluded from displayedCandidates/candidatePositions. -->
            {@const _anchorBadge = positionStateBadge(legsUnderlyingAnchor)}
            <!-- St-cell composite background (2026-11-29 audit fix, P1) —
                 same bug/fix as CandidateLegRow.svelte's own `_stateCellBg`
                 (leg rows): this cell's `style:background` directive used
                 to bind directly to `_anchorBadge.bg`, which REPLACED the
                 `.grid-pin-bg` class's opaque composite with the badge's
                 own low-alpha colour, instead of layering on top of it —
                 see that file's comment for the full rationale. This
                 row's badge is always truthy (its state is always
                 'anchor'), so no null-fallback branch is needed. -->
            {@const _anchorStateCellBg = `linear-gradient(${_anchorBadge.bg}, ${_anchorBadge.bg}), linear-gradient(var(--row-bg, transparent), var(--row-bg, transparent)), var(--grid-pin-bg-base, #1d2a44)`}
            {@const _anchorDir = legsUnderlyingAnchor.pct > 0 ? 'up' : legsUnderlyingAnchor.pct < 0 ? 'down' : null}
            {@const _anchorClickable = _anchorIsTradable(legsUnderlyingAnchor)}
            <!-- Clickable (2026-12-03, operator: clicking a virtual-root
                 symbol cell should open the order panel the same way a
                 real symbol already does, so the underlying future can
                 be traded directly) — same role/tabindex/onclick/onkeydown
                 activation pattern CandidateLegRow.svelte's own row uses.
                 Inert (no handlers, unchanged title) while the resolved
                 contract is still the unresolved virtual-root stub — see
                 `_anchorIsTradable`. -->
            <div class="cand-row-underlying-anchor"
                 class:cand-anchor-up={_anchorDir === 'up'}
                 class:cand-anchor-down={_anchorDir === 'down'}
                 class:cand-anchor-clickable={_anchorClickable}
                 role="button"
                 tabindex={_anchorClickable ? 0 : -1}
                 onclick={_anchorClickable ? () => openAnchorTicket(legsUnderlyingAnchor) : undefined}
                 onkeydown={_anchorClickable ? (e) => {
                   if (e.key === 'Enter' || e.key === ' ') {
                     e.preventDefault();
                     openAnchorTicket(legsUnderlyingAnchor);
                   }
                 } : undefined}
                 title={_anchorClickable
                   ? `${legsUnderlyingAnchor.underlying} — underlying spot. Click to trade ${legsUnderlyingAnchor.resolvedTs}.`
                   : `${legsUnderlyingAnchor.underlying} — underlying spot, not a held position`}>
              <span class="cand-anchor-checkbox-cell grid-pin-sticky grid-pin-bg">
                <input type="checkbox" checked disabled
                  title="Always included — underlying reference, not a strategy leg" />
              </span>
              <!-- St cell removed from layout on the unpaired 'legs' view — this
                   row never renders on 'expiry' (see `legsUnderlyingAnchor`'s own
                   gate above), so the only other mode it can appear in is
                   'paired', where the badge still shows. -->
              {#if legsTab !== 'legs'}
                <span class="cand-state-cell grid-pin-sticky grid-pin-bg"
                  style:background={_anchorStateCellBg}
                  style:color={_anchorBadge.color}>
                  <span class="cand-state-badge-btn" data-pos-state={_anchorBadge.state} title={_anchorBadge.tooltip}>{_anchorBadge.glyph}</span>
                </span>
              {/if}
              <span class="cand-anchor-label grid-pin-sticky grid-pin-bg">{formatPositionSymbol(legsUnderlyingAnchor.resolvedTs || legsUnderlyingAnchor.underlying, legsUnderlyingAnchor.exchange)}</span>
              <span class="cand-acct-cell grid-pin-sticky grid-pin-bg grid-pin-divider"></span><!-- account — not a held position, blank -->
              <span class="num tf-cell {ltpDayClass(legsUnderlyingAnchor.pct)} {flash.classOf(`${legsUnderlyingAnchor.underlying}:ltp`)}">{legsUnderlyingAnchor.ltp != null ? priceFmt(legsUnderlyingAnchor.ltp) : '—'}</span>
              <span class="num tf-cell cand-anchor-chg-sep {ltpDayClass(legsUnderlyingAnchor.pct)} {flash.classOf(`${legsUnderlyingAnchor.underlying}:ltp`)}">{legsUnderlyingAnchor.pct != null ? pctFmt(legsUnderlyingAnchor.pct) + '%' : '—'}</span>
              <span class="num"></span><!-- lots -->
              <span class="num"></span><!-- model price (2026-12-03) — not a tradable leg -->
              <span class="num"></span><!-- qty -->
              <span class="num"></span><!-- O/N qty -->
              <span class="num"></span><!-- avg -->
              <span class="num">{legsUnderlyingAnchor.close != null ? priceFmt(legsUnderlyingAnchor.close) : '—'}</span>
              <span class="num"></span><!-- day pnl -->
              <span class="num"></span><!-- pnl -->
              <span class="num"></span><!-- P&L % — not a tradable leg -->
              <span class="num"></span><!-- exp pnl -->
              <!-- Extrinsic/Capt % swapped (2026-12-03) — matches the header's new order. -->
              <span class="num"></span><!-- extrinsic -->
              <span class="num"></span><!-- Capt % — not a tradable leg -->
              <span></span><!-- iv -->
              <span class="num"></span><!-- delta -->
              <span class="num"></span><!-- gamma -->
              <span class="num"></span><!-- theta -->
              <span class="num"></span><!-- vega -->
              <span class="num"></span><!-- ev — last of the (then-22) .cand-grid-no-state
                   tracks (checkbox+symbol+account+19 numeric columns) at the time of the
                   2026-11-28 fix below — now 23 after the 2026-12-03 Model Price column
                   addition; the narrative and track-count arithmetic below are historical,
                   see the trailing invariant sentence for the current live count. 2026-11-28
                   fix: this row used to carry one extra blank numeric cell here
                   than there are column tracks — a genuine orphan element with no
                   explicit column assignment. CSS Grid auto-placement wrapped that
                   23rd item into a second, auto-sized implicit row, so the row's
                   real 26px height (`.cand-row`'s own SSOT) ended up split across
                   TWO row tracks instead of one — every real cell's content-driven
                   row track only got ~18.6px instead of the full 26px, and
                   `align-items: stretch` correctly stretched cells to fill THAT
                   smaller track, not the row's full height. That's what made this
                   row's checkbox (and every other cell) sit visibly higher/smaller
                   than a real leg row's own cells (operator bug report,
                   screenshot-confirmed: "the grid cells are using standalone
                   code" — they weren't; this was a plain orphan-element layout bug,
                   not a bypass of the shared pinned-cell mechanism, which the
                   background computed-style probe confirmed was never bypassed).
                   Track count must always equal 23 for 'legs' mode (24 with St
                   included for 'paired'/'expiry') — verify against
                   `.cand-grid`/`.cand-grid-no-state`'s own column list above before
                   adding or removing a cell here. -->
            </div>
          {/if}
          {#each displayedCandidates as c, _ci (c.source + '|' + c.account + '|' + c.symbol + '|' + (c._splitTag ?? c._ord ?? _ci) + '|' + (c.lot_piece_label ?? '') + '|' + (c._pairId ?? '') + '|' + (c._band ?? '') + '|' + (c.draftId != null ? c.draftId : (c._ord ?? _ci)))}
            <CandidateLegRow
              {c}
              ci={_ci}
              stripe={_ci % 2 === 0 ? 'row-tint-odd' : 'row-tint-even'}
              prevBand={displayedCandidates[_ci - 1]?._band ?? null}
              bandCount={displayedCandidates.filter(r => r._band === c._band && r._segment === c._segment).length}
              {legsTab}
              legAnalytics={legAnalyticsBySymbol[c.symbol]}
              pendingQty={$openOrderQtyBySymbol[c.symbol] ?? 0}
              enabled={_isLegEnabled(c)}
              checked={_isLegChecked(c)}
              dayPnl={_candDayPnl(c)}
              expPnl={_legExpPnlLive(c)}
              extrinsic={legExtrinsicDisplay(c, Number(c?.underlying_ltp) || 0)}
              legExpired={_isLegExpired(c)}
              {strategy}
              {flash}
              onToggleEnabled={(candidate, checked) => {
                const next = { ...enabledSymbols };
                // Merged Legs-view row — write EVERY constituent
                // lot-split piece's own key, so toggling the one
                // rendered row actually changes what the payoff/EV
                // aggregates compute from the unsplit candidatePositions
                // pieces (see `_isLegChecked` above for the read side).
                const parts = mergedLegPieces(candidate);
                if (parts.length) {
                  for (const p of parts) next[enKey(p)] = checked;
                } else {
                  next[enKey(candidate)] = checked;
                }
                enabledSymbols = next;
                if (candidate.kind === 'eq') _persistEqMemory(candidate, checked);
              }}
              onExecuteDraft={(candidate) => {
                // Selection mode active (2026-10 round 2, mirrors
                // MarketPulse.svelte's identical handleRowClick branch) —
                // once at least one draft is selected (long-press/right-
                // click), a plain click on ANY draft row toggles its
                // membership instead of opening the promote-to-real
                // ticket. No dedupe guard needed here — a plain click is
                // a single DOM click event, not a gesture a mobile
                // browser can double-fire the way long-press/contextmenu
                // can.
                if (_selectedDraftIds.size > 0 && candidate.draftId != null) {
                  _toggleDraftSelected(candidate.draftId);
                  return;
                }
                executeDraft(candidate);
              }}
              onClosePosition={closePosition}
              onRemoveDraft={removeDraft}
              draftSelected={c.draftId != null && _selectedDraftIds.has(c.draftId)}
              onOpenChartTicket={(candidate) => openTicket({
                symbol:    candidate.symbol,
                exchange:  'NFO',
                defaultTab:'chart',
                accounts:  ticketAccounts,
                account:   _rowTicketAccount(candidate),
              })}
              onContextMenu={(candidate, ev) => {
                // 2026-10-22 unification: long-press/right-click always
                // opens the unified SymbolContextMenu, draft rows included
                // — "Select for clear" / "Promote to real" are menu items
                // inside it now (reversing the round-2 behaviour where a
                // draft row's press toggled selection directly, mirroring
                // the same reversal in MarketPulse.svelte). The full
                // `candidate` is carried on `_ctxMenu` so the menu's
                // onAction below can resolve draft-only actions and the
                // real currentQty for Close.
                _ctxMenu = {
                  symbol: candidate.symbol,
                  exchange: candidate.exchange || 'NFO',
                  x: ev.clientX,
                  y: ev.clientY,
                  candidate,
                  watchlistInfo: null,
                };
                if (candidate.source !== 'draft') _resolveDerivCtxWatchlist(candidate.symbol);
              }}
            />
          {/each}
          {#if displayedCandidates.length === 0}
            <!-- Empty-state row — keeps the scroll wrapper + header
                 mounted across symbol switches so the card doesn't
                 visually rebuild when the operator picks a new
                 underlying. Spans the whole grid via cand-empty. -->
            <div class="cand-empty" class:cand-loading={loading || !selectedUnderlying}>
              {#if !selectedUnderlying}
                <EmptyState
                  title={instrumentsReady ? 'No underlying selected' : 'Loading underlyings…'}
                  hint={instrumentsReady ? 'Pick an underlying to surface candidates.' : 'Instruments cache is warming up.'}
                  icon="search"
                />
              {:else if loading}
                <EmptyState message="Loading candidates…" />
              {:else}
                <EmptyState
                  title="No candidates"
                  hint="No candidates for {selectedUnderlying} on the current filter."
                  icon="inbox"
                />
              {/if}
            </div>
          {/if}
          </div>
          {#if displayedCandidates.length > 0}
            <!-- TOTAL row — always the last row of the grid. Sums
                 pnl + day_change_val across the CHECKED candidates only
                 so the operator sees totals that track their selection.
                 Operator: "the legs totals should match the selection."
                 Earlier the totals walked every displayed row, which
                 conflicted with the eq-leg default-OFF + per-row
                 checkbox semantics: unchecking BHEL eq still saw it
                 contributing to the TOTAL while the payoff curve had
                 already dropped it. _isLegEnabled is the same gate
                 _mergedPayoff / _mergedGreeks already use, so the
                 TOTAL row now reconciles cell-by-cell with the chart. -->
            <!-- P&L TOTAL reads _legsTotalsBase (unaffected by the Legs
                 search box — item-7 fix), same pattern as _legsDayPnlTotal /
                 _legsExpPnlTotal above. Previously this read the
                 search-filtered `displayedCandidates`, so typing in the
                 search box moved P&L TOTAL while Day/Exp TOTAL stayed
                 fixed, and P&L TOTAL no longer equalled the sum of the
                 rows actually visible in the grid either. -->
            {@const _totalPnl = legPnlTotal(_legsTotalsBase.filter(c => _isLegEnabled(c)))}
            {@const _tg = _mergedGreeks ?? strategy?.aggregate_greeks ?? { delta: 0, gamma: 0, theta: 0, vega: 0, rho: 0 }}
            <div class="cand-row cand-row-total">
              <span class="cand-pin-cb grid-pin-sticky grid-pin-bg"></span>
              <!-- Checkbox-track filler above; this is the state-track filler —
                   removed from layout on 'legs' in lockstep with the header's
                   and every leg row's own St cell, so the TOTAL row's tracks
                   keep matching the parent grid's. -->
              {#if legsTab !== 'legs'}
                <span class="cand-pin-state grid-pin-sticky grid-pin-bg"></span>
              {/if}
              <span class="cand-total-label grid-pin-sticky grid-pin-bg">TOTAL</span>
              <span class="cand-acct-cell grid-pin-sticky grid-pin-bg grid-pin-divider"></span><!-- account — not meaningful across a mixed-account TOTAL, blank -->
              <span class="num"></span>
              <span class="num"></span><!-- chg % -->
              <span class="num"></span><!-- lots -->
              <!-- Model Price (2026-12-03) — not a meaningful sum across legs; blank, same as IV/Acct. -->
              <span class="num"></span>
              <span class="num"></span><!-- qty -->
              <span class="num"></span><!-- O/N qty -->
              <span class="num"></span>
              <span class="num"></span><!-- P.Close — was missing, caused 1-column offset -->
              <span class="num tf-cell cand-pnl {_legsDayPnlTotal > 0 ? 'cell-pos' : _legsDayPnlTotal < 0 ? 'cell-neg' : 'cell-flat'}"
                    title="Σ Day P&L across enabled F&O legs (excludes equity)">
                {aggCompact(_legsDayPnlTotal)}
              </span>
              <span class="num tf-cell cand-pnl {_totalPnl > 0 ? 'cell-pos' : _totalPnl < 0 ? 'cell-neg' : 'cell-flat'}"
                    title="Σ P&L across every enabled leg (unaffected by the search box) = strip's P chip for these accounts">
                {aggCompact(_totalPnl)}
              </span>
              <!-- P&L % — not a meaningful sum across legs with different
                   cost bases; left blank, same as IV/Acct below. Scope
                   explicitly excludes TOTAL/summary rows (see Task 2 plan). -->
              <span class="num"></span>
              <!-- This is the Legs-tab TOTAL row — expiry-picker-filtered,
                   what-if aware (leg checkboxes / drafts), scoped to
                   selectedUnderlying only. The Snapshot grid's row for this
                   same underlying does NOT read this value (item-3 fix,
                   round 4) — every Snapshot row, selected or not, uses the
                   account/strategy-filtered _filteredExpPnlByRoot instead,
                   so Snapshot stays internally consistent with its own
                   Day P&L/P&L columns regardless of which root happens to
                   be selected. This TOTAL and the Snapshot row for the same
                   root can legitimately differ whenever the expiry picker,
                   an unchecked leg, or a draft leg puts them out of scope
                   with each other — see _rowExpPnlFor's docstring. -->
              <span class="num tf-cell cand-pnl {_legsExpPnlTotal > 0 ? 'cell-pos' : _legsExpPnlTotal < 0 ? 'cell-neg' : 'cell-flat'}"
                    title="Σ Exp P&L across every selected leg — strategy expiry-day P&L at current spot.">
                {aggCompact(_legsExpPnlTotal)}
              </span>
              <!-- Extrinsic/Capt % swapped (2026-12-03) — matches the header's new order. -->
              <span class="num tf-cell cand-pnl {_legsExtrinsicTotal > 0 ? 'cell-pos' : _legsExtrinsicTotal < 0 ? 'cell-neg' : 'cell-flat'}"
                    title="Σ Extrinsic value across every selected leg — time value remaining, same scope as Exp P&L above.">
                {aggCompact(_legsExtrinsicTotal)}
              </span>
              <!-- Capt % — not a meaningful sum across legs; left blank,
                   same as P&L % above. Scope excludes TOTAL/summary rows. -->
              <span class="num"></span>
              <span class="num"></span><!-- iv — not a meaningful sum across legs -->
              <span class="num" title="Σ Δ across every selected leg (position-scaled).">{pctFmt(_tg.delta)}</span>
              <span class="num" title="Σ Γ across every selected leg (position-scaled).">{pctFmt(_tg.gamma)}</span>
              <span class="num {_tg.theta < 0 ? 'cell-neg' : 'cell-flat'}"
                    title="Σ Θ across every selected leg (position-scaled). Negative = decay eating value each day.">
                {aggCompact(_tg.theta)}
              </span>
              <span class="num" title="Σ 𝒱 across every selected leg (position-scaled).">{aggCompact(_tg.vega)}</span>
              <span class="num {(_mergedEv ?? 0) > 0 ? 'cell-pos' : (_mergedEv ?? 0) < 0 ? 'cell-neg' : 'cell-flat'}"
                    title="Strategy-level EV across every selected leg.">
                {_mergedEv != null ? aggCompact(_mergedEv) : ''}
              </span>
            </div>
          {/if}
        </div>
      </div>
  </div>
</div>

<!-- Per-underlying snapshot — totals rows grouped by parsed root, with
     P&L + Day P&L shown side-by-side for "with hold" (eq legs
     included) and "without hold" (F&O only). Lets the operator see
     at a glance whether an equity holding is carrying or dragging
     the F&O book on each underlying. Always mounted (no outer gate)
     so the chrome stays stable across symbol switches. -->
<div class="algo-status-card cmd-surface p-3 opt-byund-card mb-3"
  data-status="inactive"
  class:fs-card-on={_fsByund}>
  <CardHeader
    title="Snapshot"
    bind:isFullscreen={_fsByund}
    bind:filter={_filterByund}
    label="Snapshot"
    onRefresh={_refreshAll}
    bind:refreshLoading={_refreshing}
    detectOverflow={false}
    onDownload={() => {
      const rows = _byUnderlyingTotals.map(g => {
        // Same LTP/Chg%/Close source as the on-screen row (_undLive first,
        // _underlyingQuotes fallback, THEN the held-instruments-only P.Close
        // override — 2026-09 Commit 8) — CSV export must match the display,
        // not read a different (batch-cache-only, pre-Commit-8) source (§6).
        const _q    = _underlyingQuotes[g.underlying];
        const _live = _undLive[g.underlying];
        const _ltp   = _live ? _live.ltp   : (_q ? Number(_q.ltp) : null);
        const _kiteClose = _live ? _live.close : (_q ? Number(_q.prev_close) : null);
        // 2026-12-01: resolves to the held row's real anchor contract
        // (resolveDisplayUnderlyingTs) instead of the naive front-month
        // symbol, so the CSV export agrees with the on-screen row, the
        // Legs anchor row and the Payoff overlay for the same underlying.
        const _resolvedUndTs = resolveDisplayUnderlyingTs(g.underlying, [...positions, ...holdings], decomposeSymbol, findNearestFuture);
        const _close = resolveUnderlyingPrevClose([...positions, ...holdings], _resolvedUndTs, _kiteClose).value;
        const _pct   = (_ltp != null && _close != null && _close > 0) ? ((_ltp - _close) / _close) * 100 : null;
        // Day P&L / lifetime P&L already filtered by matchAccount/matchStrategy
        // on the _byUnderlyingTotals row; Exp P&L via _rowExpPnlFor — the
        // SAME function the on-screen row calls, so the export can never
        // diverge from the display (§6: CSV must match on-screen, same
        // pattern already applied to LTP/Chg%/Close).
        const dayVal  = g.day_without ?? 0;
        const pnlVal  = g.pnl_without ?? 0;
        const expVal  = _rowExpPnlFor(g.underlying);
        return {
          underlying:  g.underlying,
          spot:        _ltp != null ? _ltp : '',
          day_pct:     _pct != null ? _pct : '',
          prev_close:  _close != null ? _close : '',
          day_pnl:     dayVal,
          pnl:         pnlVal,
          exp_pnl:     expVal,
          legs:        g.legs_without,
          qty_fno:     g.qty_fno || '',
        };
      });
      exportRowsToCsv(
        rows,
        [
          { header: 'Underlying',   key: 'underlying' },
          { header: 'Spot',         key: 'spot',        format: (v) => v == null ? '' : String(v) },
          { header: 'Chg %',        key: 'day_pct',     format: (v) => v === '' ? '' : Number(v).toFixed(2) },
          { header: 'Close',        key: 'prev_close',  format: (v) => v == null ? '' : String(v) },
          { header: 'Day P&L',      key: 'day_pnl',     format: (v) => String(v) },
          { header: 'P&L',          key: 'pnl',         format: (v) => String(v) },
          { header: 'Exp P&L',      key: 'exp_pnl',     format: (v) => String(v) },
          { header: 'Legs',         key: 'legs',        format: (v) => String(v) },
          { header: 'F&O Qty',      key: 'qty_fno',     format: (v) => v == null ? '' : String(v) },
        ],
        'snapshot.csv'
      );
    }}
  >
    {#snippet middle()}
      <StrategyPicker label="Strategy" />
    {/snippet}
  </CardHeader>
    <div class="byund-scroll algo-grid-chrome"
         bind:clientWidth={_byundScrollW}
         style="--byund-vw: {_byundScrollW}px;">
      <div class="byund-grid">
        <div class="byund-headrow">
          <!-- Underlying — pinned identity column (2026-11-28, operator:
               "pin the Snapshot grid's Underlying column too, same
               approach as Legs"). Reuses the shared `.grid-pin-sticky`/
               `.grid-pin-divider` primitives (app.css) instead of a
               bespoke sticky rule — `.grid-pin-sticky`'s own default
               `--pin-left: 0px` is exactly right here: Underlying is
               both the first AND only pinned column in this grid (no
               checkbox/St equivalent), so no per-cell `--pin-left`
               override is needed, unlike the Legs grid's Account
               column. -->
          <span class="byund-und grid-pin-sticky grid-pin-divider">Underlying</span>
          <span class="num" title="Live underlying LTP. Indices use the spot price; MCX commodities use the nearest-future LTP (no tradeable spot).">LTP</span>
          <span class="num" title="Underlying day-change %, signed (+/-). Computed from broker `change_percent`, else (LTP - prev_close) / prev_close.">Chg %</span>
          <span class="num" title="Underlying previous-session close — daily_book.ltp settlement basis when the underlying itself is held (position/holding), else broker ohlc.close.">P.Close</span>
          <span class="num" title="Today's Day P&L for the underlying — matches the payoff overlay value for this symbol.">Day P&amp;L</span>
          <span class="num" title="Total P&L from F&O legs only. Sum of the rows shown below — matches NavStrip P slot 2 only when no account/strategy/search filter is active.">P&amp;L</span>
          <span class="num" title="F&O-only expiry P&L for this group. Sum of the rows shown below — matches NavStrip P slot 3 only when no account/strategy/search filter is active.">Exp P&amp;L</span>
          <span class="num" title="Extrinsic value in P&L terms — Exp P&L minus (ltp−avg)×qty. Positive when premium captured exceeds current mark-to-market.">Extrinsic</span>
          <span class="num">Legs</span>
          <span class="num" title="Sum of contract-qty across option + future legs.">F&amp;O qty</span>
          <span class="num"
                title="Expected value — probability-weighted average payoff at expiry. Shown for the currently-selected underlying when a strategy is loaded (uses the same merged EV as the Payoff overlay); other rows show Exp P&L as a proxy since no per-underlying EV exists without a loaded strategy for that root. TOTAL sums exactly these per-row values.">
            EV
          </span>
        </div>
        {#if _byUnderlyingTotals.length === 0}
          <div class="byund-empty">
            {#if positions.length === 0 && holdings.length === 0}
              Loading book…
            {:else if selectedAccounts.length > 0}
              No positions or holdings in the selected account(s).
            {:else}
              No positions or holdings in the book.
            {/if}
          </div>
        {/if}
        {#each _byUnderlyingTotals as g (g.underlying)}
          {@const _q = _underlyingQuotes[g.underlying]}
          {@const _live  = _undLive[g.underlying]}
          <!-- _live is treated as one atomic unit (ltp+close together) —
               falls back to the _underlyingQuotes trio (ltp+prev_close+
               day_pct) wholesale only when _live has nothing yet for
               this root. Never mixes a _live ltp with a _q-sourced
               close/day_pct — that reintroduces the exact
               internally-inconsistent-row bug this fix closes. -->
          {@const _ltp   = _live ? _live.ltp   : (_q ? Number(_q.ltp) : null)}
          {@const _kiteClose = _live ? _live.close : (_q ? Number(_q.prev_close) : null)}
          <!-- Held-instruments-only P.Close basis (2026-09 Commit 8):
               prefers the matching position/holding row's own prev_close
               (already backend-corrected to daily_book.ltp — CLAUDE.md's
               close_price/ltp invariant) over the Kite-sourced tiers
               above, falling back to them explicitly when this root isn't
               held. Chg% is ALWAYS derived from (_ltp, _close) by formula
               now — the old `_q?.day_pct` fallback (Kite's OWN change%,
               computed against ITS OWN close) is removed, since it could
               silently disagree with a now-held-instrument-sourced
               P.Close; LTP / Chg% / P.Close must stay one consistent
               triple. -->
          <!-- 2026-12-01: resolves to the held row's real anchor contract
               (resolveDisplayUnderlyingTs) instead of the naive front-month
               symbol — same resolver the Legs anchor row, the CSV export
               and the Payoff overlay's marker now share, so this row can
               never disagree with any of them for the same underlying. -->
          {@const _resolvedUndTs = resolveDisplayUnderlyingTs(g.underlying, [...positions, ...holdings], decomposeSymbol, findNearestFuture)}
          {@const _close = resolveUnderlyingPrevClose([...positions, ...holdings], _resolvedUndTs, _kiteClose).value}
          {@const _pct   = (_ltp != null && _close != null && _close > 0) ? ((_ltp - _close) / _close) * 100 : null}
          <!-- Filter consistency (§5, tightened item-3 round 4): Day P&L /
               lifetime P&L come from THIS row's own g.day_without /
               g.pnl_without — already filtered by the same
               matchAccount/matchStrategy gate that determined whether this
               row is even shown (rollupByUnderlying). Exp P&L uses
               _rowExpPnlFor, which ALWAYS reads _filteredExpPnlByRoot —
               the same account/strategy-filtered _perRootReduce
               infrastructure, for every row, selected underlying included
               (no more special-casing the selected root against the
               differently-filtered Legs-tab TOTAL — see _rowExpPnlFor's
               docstring). Extrinsic uses the same _perRootReduce
               filtered-reduction pattern via _filteredExtrinsicByRoot
               (item-4 fix), so it also respects the active
               account/strategy filter and TOTAL sums exactly these
               per-row values. -->
          {@const _dayVal  = g.day_without ?? 0}
          {@const _pnlVal  = g.pnl_without ?? 0}
          {@const _expVal  = _rowExpPnlFor(g.underlying)}
          {@const _extVal  = _filteredExtrinsicByRoot[g.underlying] ?? 0}
          <!-- Per-underlying EV: real merged EV (_mergedEv) when the current
               strategy is scoped to this exact root — matches the Payoff
               overlay's EV chip and _snapshotTotalEvFull's per-row term
               exactly. Other roots have no loaded-strategy EV to show, so
               they fall back to Exp P&L as a proxy (same fallback
               _snapshotTotalEvFull assumes for non-selected roots) rather
               than a real (but uncomputed) EV. -->
          {@const _rowEv = _rowEvFor(g.underlying)}
          <div class="byund-row {(g.qty_fno ?? 0) > 0 ? 'byund-dir-long' : (g.qty_fno ?? 0) < 0 ? 'byund-dir-short' : ''}">
            <span class="byund-und grid-pin-sticky grid-pin-divider">{g.underlying}</span>
            <span class="num {ltpDayClass(_pct)} {flash.classOf(`${g.underlying}:ltp`)}">{_ltp != null && _ltp > 0 ? priceFmt(_ltp) : '—'}</span>
            <span class="num byund-chg-sep {ltpDayClass(_pct)} {flash.classOf(`${g.underlying}:ltp`)}">{_pct != null ? `${_pct.toFixed(2)}%` : '—'}</span>
            <span class="num">{_close != null && _close > 0 ? priceFmt(_close) : '—'}</span>
            <span class="num {_dayVal > 0 ? 'cell-pos' : _dayVal < 0 ? 'cell-neg' : 'cell-flat'}">{aggCompact(_dayVal)}</span>
            <span class="num {_pnlVal > 0 ? 'cell-pos' : _pnlVal < 0 ? 'cell-neg' : 'cell-flat'}">{aggCompact(_pnlVal)}</span>
            <span class="num {_expVal > 0 ? 'cell-pos' : _expVal < 0 ? 'cell-neg' : 'cell-flat'}">{_expVal === 0 ? '—' : aggCompact(_expVal)}</span>
            <span class="num {_extVal > 0 ? 'cell-pos' : _extVal < 0 ? 'cell-neg' : 'cell-flat'}">{_extVal === 0 ? '—' : aggCompact(_extVal)}</span>
            <span class="num cell-muted">{Math.round(g.legs_without)}</span>
            <span class="num cell-muted">{g.qty_fno || '—'}</span>
            <span class="num {_rowEv > 0 ? 'cell-pos' : _rowEv < 0 ? 'cell-neg' : 'cell-muted'}">
              {_rowEv !== 0 ? aggCompact(_rowEv) : '—'}
            </span>
          </div>
        {/each}
        {#if _byUnderlyingTotals.length > 0}
          <div class="byund-row byund-row-total">
            <!-- CORRECTION (2026-11-29, audit finding #8): this comment
                 used to claim "no grid-pin-divider here... same
                 convention as the Legs grid's TOTAL row" — false. The
                 Legs TOTAL row's own last pinned column (Account,
                 `.cand-acct-cell`) DOES carry `grid-pin-divider` (see
                 its markup a few hundred lines above this file's own
                 Legs section) — the amber TOTAL stratum's top/bottom
                 border is a SEPARATE visual concern (marks the row as
                 a distinct band) from the pinned-column divider (marks
                 the boundary between the pinned and scrolling regions);
                 one doesn't substitute for the other, and Legs' own
                 TOTAL row already carries both. Underlying is this
                 grid's only pinned column (both first AND last), so it
                 gets the divider for genuine parity. `.byund-und-total`'s
                 own `box-shadow: none` override (below) is removed to
                 let it show. -->
            <span class="byund-und byund-und-total grid-pin-sticky grid-pin-divider" title="F&O positions total">TOTAL</span>
            <span class="num"></span>
            <span class="num"></span>
            <span class="num"></span>
            <span class="num tf-cell {_snapshotTotalDay > 0 ? 'cell-pos' : _snapshotTotalDay < 0 ? 'cell-neg' : 'cell-flat'}">{aggCompact(_snapshotTotalDay)}</span>
            <span class="num tf-cell {_snapshotTotalPnl > 0 ? 'cell-pos' : _snapshotTotalPnl < 0 ? 'cell-neg' : 'cell-flat'}">{aggCompact(_snapshotTotalPnl)}</span>
            <span class="num tf-cell {_snapshotTotalExp > 0 ? 'cell-pos' : _snapshotTotalExp < 0 ? 'cell-neg' : 'cell-flat'}">{aggCompact(_snapshotTotalExp)}</span>
            <span class="num tf-cell {_snapshotTotalExtrinsic > 0 ? 'cell-pos' : _snapshotTotalExtrinsic < 0 ? 'cell-neg' : 'cell-flat'}">{_snapshotTotalExtrinsic === 0 ? '' : aggCompact(_snapshotTotalExtrinsic)}</span>
            <span class="num">{Math.round(_byUnderlyingTotal.legs_without)}</span>
            <span class="num">{_byUnderlyingTotal.qty_fno || ''}</span>
            <span class="num {_snapshotTotalEvFull > 0 ? 'cell-pos' : _snapshotTotalEvFull < 0 ? 'cell-neg' : 'cell-flat'}">
              {_snapshotTotalEvFull !== 0 ? aggCompact(_snapshotTotalEvFull) : ''}
            </span>
          </div>
        {/if}
      </div>
    </div>
</div>

<!-- Aggregate / Greeks / Risk cards — three cards in a horizontal
     flex row under the candidates panel. Each card has its own
     internal kv-pair flow. -->
{#if strategy}
  <aside class="opt-side opt-side-row">

        <div class="algo-status-card cmd-surface p-3 opt-block" data-status="inactive">
          <!-- Title now goes through CardHeader's own `title` prop (same
               `.ch-title` slate/white color every other card — Snapshot,
               Payoff, Legs — uses) instead of the hand-rolled `.opt-block-h`
               amber label, which is what caused this card's heading to
               read in a different color than Snapshot's. The InfoHint
               moves to a plain visible "(i)" trigger in `left()` (no
               `hideButton`/`anchor`) since the title itself is no longer
               the clickable element — matches the convention elsewhere in
               this app: a plain-text label needs its own "(i)" icon,
               an already-interactive label doesn't. -->
          <CardHeader title="Greeks (position)" showControls={false} detectOverflow={false}>
            {#snippet left()}
              <InfoHint popup id="sum-hint-greeks-note"
                panel title="Greeks (position)" text={'Sum of every leg\'s signed-qty Greeks, including +qty per enabled equity-holding leg (long stock = +1 Δ/share). Θ / 𝒱 / Γ / ρ stay option-only since vanilla stock has zero convexity, decay, IV and rate sensitivity.'} />
            {/snippet}
            <!-- Empty middle snippet (2026-11-26 addendum) — CardHeader
                 only renders its `.ch-sep` vertical divider when a
                 `middle` snippet is passed (see CardHeader.svelte:
                 `{#if middle}<span class="ch-sep" .../>{/if}`). Snapshot
                 and Legs both get this divider for free because they
                 pass real middle content (StrategyPicker / the view
                 dropdown); Greeks/Risk had none, so they never got the
                 divider either — confirmed live via screenshot, this is
                 the actual existing convention the operator meant, not
                 a new design. An empty snippet is enough to trigger it;
                 no new CSS needed. -->
            {#snippet middle()}{/snippet}
          </CardHeader>
          <!-- Header-row + value-row grid: the 5 Greek symbols form ONE
               header row, their 5 values form ONE data row directly below,
               each value aligned under its own header. No `.kv-pair`
               wrapper is needed — `.opt-kv-greeks` uses
               `grid-template-columns: repeat(5, ...)` with no explicit
               `grid-row`, so the browser's default row-major
               auto-placement puts these 10 flat children into exactly 2
               rows: the 5 `.kv-k` labels fill row 1, the 5 `.kv-v` values
               fill row 2, each value landing in the same column track as
               its own header. -->
          <div class="opt-kv opt-kv-greeks algo-grid-chrome">
            <span class="kv-k kv-k-greek" bind:this={_sumHintAnchor.delta} role="button" tabindex="0"
                  aria-expanded={_sumHintOpen.delta}
                  onclick={() => { _sumHintOpen.delta = !_sumHintOpen.delta; }}
                  onkeydown={(e) => _sumHintKeydown(e, () => _sumHintOpen.delta = !_sumHintOpen.delta)}>Δ
              <InfoHint popup hideButton id="sum-hint-delta" anchor={_sumHintAnchor.delta} bind:open={_sumHintOpen.delta}
                panel title="Delta (Δ)" text="Delta — net directional exposure. +50 ≈ ₹50 gained per ₹1 spot rise. Includes +qty for enabled equity-holding legs." /></span>
            <span class="kv-k kv-k-greek" bind:this={_sumHintAnchor.gamma} role="button" tabindex="0"
                  aria-expanded={_sumHintOpen.gamma}
                  onclick={() => { _sumHintOpen.gamma = !_sumHintOpen.gamma; }}
                  onkeydown={(e) => _sumHintKeydown(e, () => _sumHintOpen.gamma = !_sumHintOpen.gamma)}>Γ
              <InfoHint popup hideButton id="sum-hint-gamma" anchor={_sumHintAnchor.gamma} bind:open={_sumHintOpen.gamma}
                panel title="Gamma (Γ)" text="Gamma — rate-of-change of delta as spot moves. High Γ = position is becoming more/less directional quickly." /></span>
            <span class="kv-k kv-k-greek" bind:this={_sumHintAnchor.theta} role="button" tabindex="0"
                  aria-expanded={_sumHintOpen.theta}
                  onclick={() => { _sumHintOpen.theta = !_sumHintOpen.theta; }}
                  onkeydown={(e) => _sumHintKeydown(e, () => _sumHintOpen.theta = !_sumHintOpen.theta)}>Θ
              <InfoHint popup hideButton id="sum-hint-theta" anchor={_sumHintAnchor.theta} bind:open={_sumHintOpen.theta}
                panel title="Theta (Θ)" text="Theta — daily decay in rupees. Positive when net short premium. A Θ of −5 = position loses ₹5/day from time decay alone." /></span>
            <span class="kv-k kv-k-greek" bind:this={_sumHintAnchor.vega} role="button" tabindex="0"
                  aria-expanded={_sumHintOpen.vega}
                  onclick={() => { _sumHintOpen.vega = !_sumHintOpen.vega; }}
                  onkeydown={(e) => _sumHintKeydown(e, () => _sumHintOpen.vega = !_sumHintOpen.vega)}>𝒱
              <InfoHint popup hideButton id="sum-hint-vega" anchor={_sumHintAnchor.vega} bind:open={_sumHintOpen.vega}
                panel title="Vega (𝒱)" text="Vega — P&L change per 1% IV move. Positive = long volatility (benefits from IV expansion)." /></span>
            <span class="kv-k kv-k-greek" bind:this={_sumHintAnchor.rho} role="button" tabindex="0"
                  aria-expanded={_sumHintOpen.rho}
                  onclick={() => { _sumHintOpen.rho = !_sumHintOpen.rho; }}
                  onkeydown={(e) => _sumHintKeydown(e, () => _sumHintOpen.rho = !_sumHintOpen.rho)}>ρ
              <InfoHint popup hideButton id="sum-hint-rho" anchor={_sumHintAnchor.rho} bind:open={_sumHintOpen.rho}
                panel title="Rho (ρ)" text="Rho — sensitivity to a 1% rate change. Mostly cosmetic for short-dated index options." /></span>
            <span class="kv-v tf-cell">{pctFmt((_mergedGreeks ?? strategy?.aggregate_greeks)?.delta)}</span>
            <span class="kv-v tf-cell">{pctFmt((_mergedGreeks ?? strategy?.aggregate_greeks)?.gamma)}</span>
            <span class="kv-v tf-cell {(_mergedGreeks ?? strategy?.aggregate_greeks)?.theta < 0 ? 'kv-neg' : 'kv-pos'}">{pctFmt((_mergedGreeks ?? strategy?.aggregate_greeks)?.theta)}</span>
            <span class="kv-v tf-cell {(_mergedGreeks ?? strategy?.aggregate_greeks)?.vega < 0 ? 'kv-neg' : 'kv-pos'}">{pctFmt((_mergedGreeks ?? strategy?.aggregate_greeks)?.vega)}</span>
            <span class="kv-v tf-cell">{pctFmt((_mergedGreeks ?? strategy?.aggregate_greeks)?.rho)}</span>
          </div>
        </div>

        <div class="algo-status-card cmd-surface p-3 opt-block" data-status="inactive">
          <CardHeader title="Risk &amp; expected value" showControls={false} detectOverflow={false}>
            {#snippet left()}
              <InfoHint popup id="sum-hint-risk-note"
                panel title="Risk &amp; expected value" text={'Aggregate risk + expected value across all legs. Probability-weighted outcomes integrated against the lognormal pdf of the underlying using a qty-weighted IV proxy. POP × magnitudes captures the asymmetry that POP alone misses.'} />
            {/snippet}
            <!-- Empty middle snippet — see the matching comment on the
                 Greeks CardHeader above for why this is the real,
                 existing divider convention (CardHeader's `.ch-sep`). -->
            {#snippet middle()}{/snippet}
          </CardHeader>
          <!-- Each `.kv-pair` is `display: contents` so its own label +
               value cells fall directly into the grid as one row — one
               metric per row, 6 rows (5 when EV/cost's `{#if}` guard below
               hides it). The 6 `.kv-risk-colhdr` spans below are the
               header cells for 3 metric|value pairs, laid out
               responsively: 2 pairs per row (4 tracks) below 1180px, all 3
               pairs in one row (6 tracks) at ≥1180px — the same breakpoint
               the Payoff+Legs row already uses elsewhere in this file. No
               explicit `grid-row` is needed: with the headers placed
               before the first `.kv-pair` in markup order, the browser's
               default row-major auto-placement fills row 1 with the 6
               header cells and lets the `.kv-pair`s (each `display:
               contents`) flow into the rows below. A flex-pair or
               `repeat(auto-fit, ...)` redesign was considered and
               rejected — both would have given up the `minmax(max-content,
               1fr)` overflow-safety invariant (a long value, e.g. 3
               breakevens, must force the grid to scroll, never silently
               clip — see the overflow-x:auto comment below). -->
          <div class="opt-kv opt-kv-risk algo-grid-chrome">
            <span class="kv-risk-colhdr" role="columnheader">Metric</span>
            <span class="kv-risk-colhdr" role="columnheader">Value</span>
            <span class="kv-risk-colhdr" role="columnheader">Metric</span>
            <span class="kv-risk-colhdr" role="columnheader">Value</span>
            <span class="kv-risk-colhdr" role="columnheader">Metric</span>
            <span class="kv-risk-colhdr" role="columnheader">Value</span>
            <div class="kv-pair">
              <span class="kv-k kv-k-greek" bind:this={_sumHintAnchor.rr} role="button" tabindex="0"
                    aria-expanded={_sumHintOpen.rr}
                    onclick={() => { _sumHintOpen.rr = !_sumHintOpen.rr; }}
                    onkeydown={(e) => _sumHintKeydown(e, () => _sumHintOpen.rr = !_sumHintOpen.rr)}>R:R
                <InfoHint popup hideButton id="sum-hint-rr" anchor={_sumHintAnchor.rr} bind:open={_sumHintOpen.rr}
                  panel title="R:R" text={'<b>Risk-to-reward</b> = max_profit / |max_loss|. "1 : 0.5" = risk ₹100 to make ₹50. "1 : 3" = risk ₹100 to make ₹300. <b>—</b> when one side is unbounded.'} /></span>
              <span class="kv-v">{_rrRatio == null ? '—' : `1 : ${pctFmt(_rrRatio)}`}</span>
            </div>
            <!-- Risk-of-ruin: |max_loss| / |net_cost|. How many times the
                 strategy's premium budget is consumed by a single
                 max-loss event. 1× = one max loss wipes the trade's cost
                 basis exactly; >1× = one max loss costs more than the
                 premium paid (sized too aggressively). CBOE Education +
                 every options primer surfaces this alongside R:R. —
                 when net cost is ~0 (free debit/credit) or max_loss is
                 unbounded. Wrapped in {#if} so the {@const} satisfies
                 Svelte's "immediate-child" rule. -->
            <div class="kv-pair">
              <span class="kv-k kv-k-greek" bind:this={_sumHintAnchor.ror} role="button" tabindex="0"
                    aria-expanded={_sumHintOpen.ror}
                    onclick={() => { _sumHintOpen.ror = !_sumHintOpen.ror; }}
                    onkeydown={(e) => _sumHintKeydown(e, () => _sumHintOpen.ror = !_sumHintOpen.ror)}>Risk-of-ruin
                <InfoHint popup hideButton id="sum-hint-ror" anchor={_sumHintAnchor.ror} bind:open={_sumHintOpen.ror}
                  panel title="Risk-of-ruin" text={'<b>Risk-of-ruin</b> = |max_loss| / |net_cost|. How many times the strategy\'s premium budget is consumed by a single max-loss event. <b>1.0×</b> means a single retest of max loss wipes the trade\'s cost basis exactly. <b>&gt;1×</b> means one max loss costs more than the premium paid — strategy is sized too aggressively. <b>—</b> when net cost is ~0 (free) or max loss is unbounded.'} /></span>
              <span class="kv-v">{_ror == null ? '—' : `${_ror.toFixed(2)}×`}</span>
            </div>
            <div class="kv-pair">
              <span class="kv-k kv-k-greek" bind:this={_sumHintAnchor.breakevens} role="button" tabindex="0"
                    aria-expanded={_sumHintOpen.breakevens}
                    onclick={() => { _sumHintOpen.breakevens = !_sumHintOpen.breakevens; }}
                    onkeydown={(e) => _sumHintKeydown(e, () => _sumHintOpen.breakevens = !_sumHintOpen.breakevens)}>Breakevens
                <InfoHint popup hideButton id="sum-hint-breakevens" anchor={_sumHintAnchor.breakevens} bind:open={_sumHintOpen.breakevens}
                  panel title="Breakevens" text={'<b>Breakevens</b> — spot prices at expiry where the strategy\'s P&L crosses zero. Iron condors and butterflies have 2; verticals have 1; fully ITM/OTM 0.'} /></span>
              <span class="kv-v">
                {#if ((_mergedRisk?.breakevens ?? strategy?.risk?.breakevens) ?? []).length}
                  {((_mergedRisk?.breakevens ?? strategy?.risk?.breakevens) ?? []).map(/** @param {number} b */ (b) => priceFmt(b)).join(' / ')}
                {:else}—{/if}
              </span>
            </div>
            <div class="kv-pair">
              <span class="kv-k kv-k-greek" bind:this={_sumHintAnchor.pop} role="button" tabindex="0"
                    aria-expanded={_sumHintOpen.pop}
                    onclick={() => { _sumHintOpen.pop = !_sumHintOpen.pop; }}
                    onkeydown={(e) => _sumHintKeydown(e, () => _sumHintOpen.pop = !_sumHintOpen.pop)}>POP
                <InfoHint popup hideButton id="sum-hint-pop" anchor={_sumHintAnchor.pop} bind:open={_sumHintOpen.pop}
                  panel title="POP" text={'<b>Probability of profit</b> at expiry — sum of lognormal mass over every contiguous profitable region of the payoff curve. For range strategies (iron condors), this measures "P(spot ends inside the wings)".'} /></span>
              <span class="kv-v tf-cell {(_mergedPop ?? strategy?.risk?.pop) > 0.6 ? 'kv-pos' : (_mergedPop ?? strategy?.risk?.pop) < 0.4 ? 'kv-neg' : ''}">{fmtPct(_mergedPop ?? strategy?.risk?.pop)}</span>
            </div>
            <div class="kv-pair">
              <span class="kv-k kv-k-greek" bind:this={_sumHintAnchor.ev} role="button" tabindex="0"
                    aria-expanded={_sumHintOpen.ev}
                    onclick={() => { _sumHintOpen.ev = !_sumHintOpen.ev; }}
                    onkeydown={(e) => _sumHintKeydown(e, () => _sumHintOpen.ev = !_sumHintOpen.ev)}>EV
                <InfoHint popup hideButton id="sum-hint-ev" anchor={_sumHintAnchor.ev} bind:open={_sumHintOpen.ev}
                  panel title="EV" text={'<b>Expected value</b> — POP × win-magnitude − (1−POP) × loss-magnitude, integrated against the lognormal pdf of the underlying. Positive EV = edge in expectation; negative EV = no edge, even if POP is high.'} /></span>
              <span class="kv-v tf-cell {(_mergedEv ?? strategy?.risk?.ev) > 0 ? 'kv-pos' : (_mergedEv ?? strategy?.risk?.ev) < 0 ? 'kv-neg' : ''}">{fmtMoney(_mergedEv ?? strategy?.risk?.ev)}</span>
            </div>
            {#if strategy?.risk?.ev_pct != null}
              <div class="kv-pair">
                <span class="kv-k kv-k-greek" bind:this={_sumHintAnchor.evCost} role="button" tabindex="0"
                      aria-expanded={_sumHintOpen.evCost}
                      onclick={() => { _sumHintOpen.evCost = !_sumHintOpen.evCost; }}
                      onkeydown={(e) => _sumHintKeydown(e, () => _sumHintOpen.evCost = !_sumHintOpen.evCost)}>EV / cost
                  <InfoHint popup hideButton id="sum-hint-ev-cost" anchor={_sumHintAnchor.evCost} bind:open={_sumHintOpen.evCost}
                    panel title="EV / cost" text={'<b>EV / cost</b> — EV as a percentage of |net cost|. Return-on-capital expectation. +5 % = "on average, my outlay returns 5 % of itself per cycle".'} /></span>
                <span class="kv-v tf-cell {(_mergedEvPct ?? strategy?.risk?.ev_pct) > 0 ? 'kv-pos' : (_mergedEvPct ?? strategy?.risk?.ev_pct) < 0 ? 'kv-neg' : ''}">
                  {pctFmt(_mergedEvPct ?? strategy?.risk?.ev_pct)}%
                </span>
              </div>
            {/if}
          </div>
        </div>
  </aside>
{/if}


  {#if !strategy && !strategyErr && !legs.length}
    <div class="text-[0.65rem] text-[var(--c-muted)] italic mb-3">
      No legs yet. Pick an underlying above to surface candidates, or click
      <b>+</b> to drop a draft strike into the payoff.
    </div>
  {/if}

<!-- Reusable order ticket — opens via the option-chain CE/PE/futures
     buttons. Phase 1: DRAFT mode wired (appends to local drafts on
     submit). Phase 2 / 3: PAPER + LIVE submit paths land in the
     ticket itself; this page won't need to change. -->
{#if ticketProps}
  <!-- SymbolPanel replaces the raw OrderTicket here. All ticketProps
       spread through to the Ticket tab unchanged. defaultTab is set on
       openTicket() so chain (i) buttons open on the Ticket tab; future
       callsites that want the Chain tab default can set defaultTab:'chain'. -->
  <SymbolPanel
    {...ticketProps}
    onSubmit={onTicketSubmit}
    onClose={closeTicket}
    onAddToWatchlist={defaultWatchlistId != null ? addSymbolToWatchlist : null}
    onAddToBasket={(payload) => {
      // Same shape as a quick-add chain leg so the basket pill renders
      // identically. Symbol's CE/PE/FUT suffix decides the type accent.
      const sym = String(payload.sym || '').toUpperCase();
      const sideTag = payload.side === 'BUY' ? 'BUY' : 'SELL';
      const lots = Number(payload.lots) || 1;
      if (_mergeIntoBasket({ sym, side: sideTag, lots })) {
        basketError = '';
        return;
      }
      const cellKey = /(CE|PE)$/.test(sym)
        ? _quickKeyOpt(0, /CE$/.test(sym) ? 'CE' : 'PE') + ':' + sym
        : _quickKeyFut(sym);
      chainBasket = [...chainBasket, {
        key:      `${sideTag}|${cellKey}|${Date.now()}`,
        side:     sideTag,
        sym,
        exchange: payload.exchange || 'NFO',
        lots,
        lotSize:  Number(payload.lotSize) || 1,
        product:  payload.product || 'NRML',
        limit:    Number(payload.limit) || 0,
        chaseAgg: /** @type {'low'|'med'|'high'} */
                   (payload.chaseAgg || 'low'),
      }];
      basketError = '';
    }} />
{/if}

<!-- Order-completion toast stack — fixed top-right, non-blocking.
     Pointer-events: auto only on the toasts themselves so the
     surrounding screen (chain, drafts table, OrderTicket modal that
     might still be open) stays fully interactive. Each toast shows
     mode + side + qty + symbol + price + order_id + status; auto-
     dismisses after 5 s with the option to dismiss earlier via ×. -->
{#if _orderToasts.length > 0}
  <div class="order-toast-stack" aria-live="polite" aria-atomic="false">
    {#each _orderToasts as t (t.id)}
      <div class="order-toast order-toast-{t.status.toLowerCase()}"
           role="status">
        <div class="order-toast-head">
          <span class="order-toast-mode order-toast-mode-{t.mode.toLowerCase()}">{t.mode}</span>
          <span class="order-toast-status">{t.status}</span>
          <button type="button" class="order-toast-close"
                  aria-label="Dismiss"
                  onclick={() => _dismissOrderToast(t.id)}>×</button>
        </div>
        <div class="order-toast-body">
          <span class="order-toast-side order-toast-side-{t.side.toLowerCase()}">{t.side}</span>
          <span class="order-toast-qty">{t.qty}</span>
          <span class="order-toast-sym">{formatSymbol(t.symbol)}</span>
          <span class="order-toast-px">{t.price}</span>
        </div>
        <div class="order-toast-foot">
          <span class="order-toast-oid">#{t.orderId}</span>
        </div>
      </div>
    {/each}
  </div>
{/if}

{#if _chartModalSym}
  <ChartModal
    symbol={_chartModalSym}
    exchange={_chartModalExch}
    onClose={() => { _chartModalSym = ''; _chartModalExch = ''; }} />
{/if}

{#if _ctxMenu}
  <SymbolContextMenu
    symbol={_ctxMenu?.symbol}
    exchange={_ctxMenu?.exchange}
    x={_ctxMenu?.x}
    y={_ctxMenu?.y}
    isDraft={_ctxMenu?.candidate?.source === 'draft'}
    showOpenInOptions={rootForOptionsLink(_ctxMenu?.symbol, _ctxMenu?.candidate?.underlying).toUpperCase() !== String(selectedUnderlying || '').toUpperCase()}
    showCopySymbol
    group={groupPropFor(_ctxMenu?.symbol)}
    watchlist={_ctxMenu?.watchlistInfo ?? null}
    onClose={() => { _ctxMenu = null; }}
    onAction={(action, sym, exch) => {
      if (isSharedContextAction(action)) {
        dispatchSharedContextAction(action, sym, exch);
        _ctxMenu = null;
        return;
      }
      // Draft-only actions are intercepted here — they don't map to
      // the generic `_ctxAction` modal-open pattern below (2026-10-22
      // unification; _ctxMenu.candidate carries the full row, needed
      // for both).
      const candidate = _ctxMenu?.candidate;
      if (action === 'select-draft') {
        if (candidate?.draftId != null) _startDraftSelection(candidate.draftId);
        return;
      }
      if (action === 'promote') {
        if (candidate) executeDraft(candidate);
        return;
      }
      _ctxSym  = sym;
      _ctxExch = exch;
      _ctxAction = /** @type {any} */ (action);
      _ctxMenu = null;
    }}
  />
{/if}

{#if _ctxAction === 'chart'}
  <ChartModal
    symbol={_ctxSym}
    exchange={_ctxExch}
    onClose={() => { _ctxAction = null; }}
  />
{/if}

{#if _ctxAction === 'place-order'}
  <!-- Context-action order panel (opened from snapshot row right-click).
       Routes through onTicketSubmit so it fires the same placement toast
       as the main SymbolPanel. -->
  <SymbolPanel
    symbol={_ctxSym}
    exchange={_ctxExch}
    onSubmit={onTicketSubmit}
    onClose={() => { _ctxAction = null; }}
  />
{/if}

{#if _ctxAction === 'log'}
  <ActivityLogModal onClose={() => { _ctxAction = null; }} />
{/if}

<style>
  /* Page-header title + (i) + optional SIM badge as a single inline
     group on the left, timestamp pushed right by .page-header's
     justify-content: space-between. Earlier the InfoHint and ts both
     sat as direct flex children of .page-header, which spread the (i)
     midway down the row instead of beside the title — the operator
     wanted the (i) snug to the title with the timestamp on the right. */
  /* Picker bar — Account / Underlying / Expiry / + always on a
     single row, even on narrow viewports. flex-wrap: nowrap forces
     the row; min-width: 0 on each field lets the Selects shrink to
     fit (their content scrolls / truncates inside the trigger).
     Per canonical picker rule: every field is `flex: 0 0 auto` so
     the cluster sits flush-left at natural widths and empty space
     trails on the right. */
  /* Underlying picker row — Select laid out flush-left at natural width. */
  .opt-und-row {
    display: flex;
    align-items: center;
    gap: 0.4rem;
    flex-wrap: nowrap;
    min-width: 0;
  }
  .opt-und-row :global(.rbq-select-wrap) { flex: 1 1 auto; min-width: 0; }
  /* Underlying-picker tier colour coding. Operator: "only colo coding
     for root. no chips in dropdown in derivatives page." — drop the
     hint chips entirely; the label colour alone communicates the tier
     so the dropdown rows read as clean monosymbol entries.

     Four tiers, top → bottom:
       Tier 1  data-hint='options'    cyan-400    (has CE/PE position)
       Tier 2  data-hint='futures'    default     (has FUT-only position)
       Tier 3  data-hint='holdings'   amber-400   (equity holding, F&O overlay)
       Tier 4  data-hint='popular'    muted       (popular fallback)

     The `hint` field still rides on the option object purely as the
     CSS marker that wires up `data-hint` on the label — the
     rbq-select-option-hint <span> itself is hidden inside this picker
     so no chip ever renders. */
  .opt-und-row :global(.rbq-select-option-hint) {
    display: none;
  }
  .opt-und-row :global(.rbq-select-option-label[data-hint='options']) {
    color: var(--c-info);         /* cyan-400 — actionable, matches card controls */
    font-weight: 700;
  }
  /* Futures tier uses the default label colour — no override. */
  .opt-und-row :global(.rbq-select-option-label[data-hint='holdings']) {
    color: var(--c-action);         /* amber-400 — equity holding overlay */
  }
  /* Popular/liquid tier — default colour, muted opacity so they read
     as "generic fallback, not your book". */
  .opt-und-row :global(.rbq-select-option-label[data-hint='popular']) {
    opacity: 0.72;
  }
  /* Dropdown-consistency fix (2026-11-30) — the tier-colour rules above
     set `color` directly on the label SPAN, which always beats the
     inherited `color: var(--c-action)` that Select.svelte's own
     `.rbq-select-option:hover` / `.rbq-select-option-hl` rules put on
     the parent `<li>` (a direct rule on an element always wins over an
     inherited one, regardless of selector specificity). Net effect:
     hovering/keyboard-highlighting a cyan "options"-tier row never
     turned its text amber like every other dropdown in the app, even
     though the amber background + left-edge marker (set on the `<li>`
     itself, untouched by the span override) worked fine. Restore the
     universal hover/highlight text colour here, in BOTH transient
     states, without touching the PERSISTENT selected-state colour —
     the tier colour staying visible on the selected (non-hovered) row
     is the deliberate "label colour alone communicates the tier"
     design from the comment above and is kept as-is. */
  .opt-und-row :global(.rbq-select-option:hover .rbq-select-option-label[data-hint]),
  .opt-und-row :global(.rbq-select-option-hl .rbq-select-option-label[data-hint]) {
    color: inherit;
  }
  /* Hint shown below the underlying picker when book is empty.
     Taken OUT of normal flow (2026-09-29 fix): `.opt-picker` aligns
     its `.opt-field` columns by `align-items: flex-end`, so when this
     hint rendered in-flow it grew the Underlying column's height,
     pushing its label+Select UP relative to Account/Expiry (which
     have no hint row) — visible misalignment whenever the hint
     appeared. Absolute positioning removes it from the column's
     height entirely, so alignment no longer depends on whether the
     hint is showing. */
  .opt-und-hint {
    position: absolute;
    top: 100%;
    left: 0;
    font-size: var(--fs-xs, 0.65rem);
    color: var(--c-muted);
    font-style: italic;
    margin-top: 0.2rem;
    line-height: 1.3;
  }

  .opt-picker {
    display: flex;
    flex-wrap: nowrap;
    /* Operator: "leave gap between account, underlying, expiry and
       chip". Re-spaced from the prior 1 px hairline strip back to
       a comfortable inter-field gap so each picker reads as its own
       control rather than blending into the next. */
    gap: 0.6rem;
    align-items: flex-end;
  }
  /* AccountMultiSelect wraps MultiSelect in an extra `.ams` div with
     its own min/max-width clamp. Underlying (bare Select) and Expiry
     (bare MultiSelect) don't have that wrapper, so their columns hug
     the trigger natively — there's no gap between them. Force the
     Account column to behave the same way by collapsing the `.ams`
     wrapper to `display: contents`: the wrapper produces no box of
     its own, and the inner MultiSelect lays out as a direct child of
     `.opt-field`, exactly mirroring how Underlying / Expiry sit
     inside their columns. Trades off the disabled-state title
     tooltip the `.ams` wrapper hosts — not needed here since the
     picker is always enabled on this page. */
  .opt-picker :global(.ams) {
    display: contents;
  }

  /* SIMULATOR badge — sim-active context surfaces as a pink pill
     matching the navbar's SIM pill colour family. Audit caught this
     as critical: the classes were referenced but defined nowhere,
     so the badge rendered as plain text and the sim-active context
     was invisible. */
  .opt-mode-pill {
    display: inline-flex;
    align-items: center;
    padding: 0.05rem 0.5rem;
    border-radius: 999px;
    font-size: var(--fs-xs);
    font-weight: 800;
    font-family: var(--font-numeric);
    letter-spacing: 0.08em;
    text-transform: uppercase;
    line-height: 1.4;
    flex-shrink: 0;
  }
  .opt-mode-sim {
    color: #f9a8d4;
    background: rgba(236, 72, 153, 0.18);
    border: 1px solid rgba(236, 72, 153, 0.55);
  }
  /* Slim stale-status bars — shown below the page header for positions
     lag (amber) and strategy errors (red). Replaces the old inline chip. */
  .pos-stale-bar {
    display: flex;
    align-items: center;
    gap: 0.4rem;
    margin-bottom: 0.5rem;
  }
  .pos-stale-dot {
    width: 5px;
    height: 5px;
    border-radius: 50%;
    background: var(--algo-amber-90);
    flex-shrink: 0;
    animation: pos-dot-blink 2s ease-in-out infinite;
  }
  .pos-stale-dot-red {
    background: rgba(248, 113, 113, 0.9);
  }
  .pos-stale-text {
    font-size: var(--fs-sm, 0.6rem);
    color: var(--c-muted);
    letter-spacing: 0.03em;
  }
  @keyframes pos-dot-blink {
    0%, 100% { opacity: 1; transform: scale(1); }
    50%       { opacity: 0.3; transform: scale(0.7); }
  }
  @media (prefers-reduced-motion: reduce) {
    .pos-stale-dot { animation: none; }
  }
  .opt-field {
    display: flex;
    flex-direction: column;
    gap: 0.15rem;
    min-width: 0;          /* allow shrink past content size */
    /* Positioning context for `.opt-und-hint`'s absolute placement —
       harmless for fields without an absolutely-positioned child. */
    position: relative;
  }
  /* Desktop: ALL fields LEFT-aligned at natural widths. Per the
     canonical picker-bar rule — controls cluster on the left, no
     flex-grow on any single field, empty space pushed to the right.
     Mobile retains all-grow so content-width pickers don't wrap
     awkwardly in a narrow column. */
  /* Account column: no outer min-width reservation. AccountMultiSelect
     owns its own width clamp (5.6–8.8rem desktop) so the column hugs
     the AMS trigger — no empty padding to the right of "All accounts"
     that would read as a gap between Account and Underlying. */
  .opt-field-grow { flex: 0 0 auto; }
  @media (max-width: 899px) {
    .opt-field { flex: 1 1 0; }
  }
  @media (min-width: 900px) {
    /* All fields content-sized so the row reads as one tight
       left-flush cluster: Account → Underlying → Expiry → Chain.
       Operator: "left align all the fields accounts, underlying,
       expiry and chain" — every field hugs its trigger, 1px gap
       between, empty space trails on the right.
       `flex: 0 1 auto` (not `0 0 auto`) — allow shrinking so Account/
       Underlying/Expiry/chip together can't overflow a ≥900px
       viewport that also has a sidebar. Account (`.opt-field-grow`,
       nth-of-type(1)) carries its own always-on `flex: 0 0 auto` —
       override it here too via the higher-specificity `.opt-picker
       .opt-field-grow` selector, or Account alone would stay rigid
       at every width ≥900px while Underlying/Expiry shrink. */
    .opt-picker .opt-field:nth-of-type(2),
    .opt-picker .opt-field:nth-of-type(3),
    .opt-picker .opt-field-grow {
      flex: 0 1 auto;
      min-width: 0;
    }
  }

  /* Refresh button moved onto the chart's top-right corner — see
     OptionsPayoff.svelte for its styles. */

  .opt-grid {
    display: grid;
    grid-template-columns: minmax(0, 2fr) minmax(280px, 1fr);
    gap: 0.6rem;
    margin-bottom: 0.6rem;
  }
  @media (max-width: 980px) {
    .opt-grid { grid-template-columns: 1fr; }
  }

  /* .opt-section-h retired (2026-10 CardHeader adoption sweep) — its
     one remaining user (Drafts card title) now renders via
     <CardHeader>, which already matches this same canonical
     Snapshot/Order-entry/GREEKS title typography by default. */
  /* Chips scroll container — holds EV + Greek chips in the Payoff
     header. Takes all remaining space between the title and the
     button cluster; scrolls horizontally so chips never wrap into
     the controls area on narrow viewports. Scrollbar hidden on all
     browsers; touch-momentum scrolling preserved on iOS. */
  .opt-section-chips {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    flex: 1 1 0;
    min-width: 0;
    overflow-y: visible;
  }
  .opt-section-tag {
    font-size: var(--fs-md);
    padding: 1px 5px;
    border-radius: 2px;
    border: 1px solid currentColor;
    font-weight: 700;
    white-space: nowrap;
  }
  /* Compact mobile rendering — keeps the NET DEBIT / MAX PROFIT /
     MAX LOSS chips on one line by trimming font + padding + the
     section gap so the row fits inside a ~360px viewport. */
  @media (max-width: 600px) {
    .opt-section-tag { font-size: var(--fs-sm); padding: 1px 3px; letter-spacing: 0.02em; }
  }
  /* .payoff-card-controls retired (2026-10 CardHeader adoption sweep)
     — the Legs card (its only remaining user) now renders its control
     cluster via CardHeader's own built-in CardControls, which needs
     no outer no-wrap wrapper span. */
  .tag-deriv  { color: var(--algo-sky); background: rgba(125,211,252,0.10); }
  .tag-long   { color: var(--c-long); background: var(--algo-green-bg); }
  .tag-short  { color: var(--c-short); background: var(--algo-red-bg); }
  /* Greek chips in the payoff header — distinct cyan tint so they
     read as a different category from the amber net-cost / max-PnL
     chips. Theta + Vega flip to a red variant when negative (short
     premium / long volatility carry the inverse sign convention). */
  .tag-greek      { color: #c084fc; background: rgba(192,132,252,0.10); }
  .tag-greek-neg  { color: #fda4af; background: rgba(253,164,175,0.10); }
  /* Greek chip value — the click trigger for its InfoHint popover (no
     separate visible (i) chip). Styled as plain text matching the
     surrounding chip, with only `cursor: pointer` + a hover underline
     hinting it's interactive. */
  .greek-val-trigger {
    font: inherit;
    color: inherit;
    background: none;
    border: 0;
    padding: 0;
    margin: 0;
    cursor: pointer;
  }
  .greek-val-trigger:hover,
  .greek-val-trigger:focus-visible { text-decoration: underline; }
  .opt-section-meta {
    color: var(--text-muted);
    font-weight: 400;
    font-size: var(--fs-md);
  }

  /* Default: legacy stacked aside (column of cards). Used when the
     side panel sat next to the chart. */
  .opt-side {
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
  }
  /* Row variant: the three cards (Aggregate / Greeks / Risk) sit
     side by side under the candidates panel. Each card grows
     proportionally; on narrower viewports the row wraps to a column. */
  .opt-side-row {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
    gap: 0.6rem;
    margin-bottom: 0.6rem;
  }
  /* Greeks/Risk now wrap in the same `algo-status-card cmd-surface p-3`
     + <CardHeader> pattern Snapshot/Payoff/Legs use (2026-11-03,
     operator: "greeks and risk grid labels are in different color than
     snapshot label ... enclose these two in additional container like
     snapshot") — that outer card already supplies background/border/
     radius/padding, so `.opt-block` carries NO background/border/
     padding of its own any more. The earlier version did (plus its own
     `.opt-block-h` title bar, now deleted — its only consumers were
     replaced by CardHeader's own `title` prop), which stacked the
     card's padding on top of this div's own padding: exactly the
     "whitespace is not consistent across grids" complaint from the
     same request.

     `gap: 0.5rem` below was STILL a residual of that old layout — it
     sits between this div's only two flex children, CardHeader and the
     `.opt-kv` row, so it is literally the CardHeader-to-content gap.
     Measured live (Playwright, getBoundingClientRect): Payoff/Legs/
     Snapshot all measure exactly 0px here (their content's own
     `.algo-grid-chrome`-family wrapper sets `margin-top: 0` deliberately
     so the header's bottom border and the grid's own top border read as
     ONE line — see `.byund-scroll`/`.cand-scroll` comments above). Greeks/
     Risk measured 8px (this `gap: 0.5rem`) — the exact "wasted/
     inconsistent space" the operator flagged, just one CSS property
     downstream of the already-fixed outer-padding stack. Zeroed to match
     the Legs/Snapshot reference exactly. `.opt-kv`'s own internal
     row-gap/column-gap (0.3rem/0.7rem, between kv-pairs) is untouched —
     only the header→content seam changes. */
  .opt-block {
    display: flex;
    flex-direction: column;
    gap: 0;
    min-width: 0;
  }
  /* Card padding — scoped override, not a Tailwind utility swap. An
     earlier attempt here swapped the `p-3` Tailwind class for `p-1.5`,
     matching what a padding audit reported as Pulse's own value —
     WRONG on two counts, confirmed by direct measurement
     (`getComputedStyle`), not by re-reading source: (1) `.algo-status-
     card`'s own base rule in `(algo)/+layout.svelte` hardcodes
     `padding: 0.75rem` directly — every `p-*` Tailwind utility on this
     element has always been a dead no-op, the swap measured 12px before
     AND after; (2) the real `/pulse` route doesn't even use `.algo-
     status-card` — `MarketPulse.svelte` renders it with `flat=true`
     there, which swaps to a borderless `.mp-flat-wrap` with no
     comparable per-side card padding to match at all. This rule instead
     overrides the global base directly, at higher specificity (two
     classes vs. the base rule's one), scoped to this page's own cards
     only — not a global change to every `.algo-status-card` app-wide.
     0.375rem chosen as a real, verified-compiling literal value (not a
     Tailwind decimal utility, which this build does not reliably
     generate for an unused class — also confirmed by direct
     measurement, not assumption). */
  .opt-payoff-full.algo-status-card,
  .opt-legs-card.algo-status-card,
  .opt-byund-card.algo-status-card,
  .opt-block.algo-status-card,
  .opt-drafts-card.algo-status-card {
    padding: 0.375rem;
  }
  /* Greeks/Risk title's left-border bar reads as "missing" next to
     Snapshot's — it is NOT missing; confirmed by direct measurement
     (getComputedStyle):
     `.algo-label-decor`'s `border-left: 3px solid currentColor` and its
     white color are byte-identical on both. The only real difference is
     HEIGHT: Snapshot's CardHeader has `showControls` (the default,
     true), whose button row inflates `.card-header` to 23.4px;
     Greeks/Risk pass `showControls={false}` (nothing to control), so
     `.card-header` collapses to the bare title's own 15.4px line
     height — `.ch-left`'s `align-self: stretch` then only has that
     shorter box to stretch the border-left bar into, making it ~64% as
     tall and visually read as "thinner/absent" at a glance even though
     it is the same color and width. Fixed with an explicit min-height
     matching Snapshot's own measured value, scoped to just these two
     CardHeaders (not a global CardHeader change) via `:global()` to
     reach the child component's internal `.card-header` class. */
  .opt-block :global(.card-header) {
    min-height: 1.4625rem;
  }
  /* kv-pairs flow TWO per row, with label and value SIDE BY SIDE
     within each pair: "Underlying  CRUDE OIL", "Spot  ₹9000". Two
     pairs per row keeps the cards compact; labels and values
     align flush-left / flush-right so the eye scans cleanly across
     pairs. */
  .opt-kv {
    display: grid;
    grid-template-columns: 1fr 1fr;
    column-gap: 0.7rem;
    row-gap: 0.3rem;
    font-family: monospace;
  }
  .kv-pair {
    display: flex;
    align-items: baseline;
    gap: 0.45rem;
    min-width: 0;
  }
  .kv-k {
    color: var(--text-muted);
    display: inline-flex;
    align-items: center;
    gap: 0.25rem;
    font-size: var(--fs-sm);
    flex: 0 0 auto;
    flex-wrap: nowrap;
    cursor: pointer;
  }
  /* Fallback label treatment: dashed underline signals "tap for
     explanation" — only applies to a `.kv-k` with no `.kv-k-greek`
     companion class. The Risk & EV card's 6 labels (R:R, Risk-of-ruin,
     Breakevens, POP, EV, EV/cost) now carry `.kv-k-greek` too, same as
     the 5 Greek labels, so none of the 11 Strategy-Summary kv-pair
     labels hit this rule any more. Left in place as the general
     fallback for any future `.kv-k` that doesn't opt into the
     bigger/bolder treatment. */
  .kv-k:not(.kv-k-greek) {
    border-bottom: 1px dashed rgba(148,163,184,0.3);
    display: inline-flex;
    align-items: center;
  }
  .kv-v {
    color: var(--algo-slate);
    font-size: var(--fs-lg);
    font-weight: 600;
    /* Left-aligned by default — label-value pairs, not a numeric-grid
       column. Right-flushing broke this app's "left-align unless
       header/card-button-group" convention AND was inconsistent with
       the Greeks card's own (correct) left-aligned .kv-v override. */
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  /* Greek symbols — clean, slightly heavier than other labels but
     not oversize. The visual identity of each Greek pair without
     overpowering the value next to it. This used to set
     `color: var(--algo-slate)`, the EXACT same token `.kv-v` uses for
     the value text (both resolve to #ffffff), so a label and its value
     were visually indistinguishable by color, only by weight/size. No
     color override here now — `.kv-k`'s own `color: var(--text-muted)`
     (the correct, already-semantic "label" token) applies instead, same
     as every other non-Greek label. */
  .kv-k-greek {
    font-size: var(--fs-lg);
    font-weight: 700;
  }
  /* Greeks card — a true header-row + value-row grid instead of 5
     independent label+value flex pairs. `repeat(5, minmax(max-content,
     1fr))` gives each of the 5 Greeks its own column track, sized no
     narrower than its own widest content (header symbol OR value,
     whichever is wider) but free to grow to fill extra width — never
     shrinks below content, so a value can never get ellipsized by its
     own `.kv-v` `overflow: hidden` base rule fighting a `1fr` track for
     space. With no `grid-row` assigned, the browser's default row-major
     auto-placement fills row 1 with the first 5 children (the `.kv-k`
     headers, in markup order) and row 2 with the next 5 (the `.kv-v`
     values, in the SAME order) — each value lands in the same column
     track as its own header, so it's visually aligned underneath it
     for free, no explicit `grid-row`/`grid-column` bookkeeping needed.
     The 5 header cells and 5 value cells get real grid-header
     decoration matching this app's other grids (`.cand-headrow`,
     `.byund-headrow`): `.opt-kv-greeks .kv-k-greek` gets the full-width
     header-cell treatment (background/border-bottom via the shared
     `--grid-header-*` tokens), and `.opt-kv-greeks .kv-v` gets a
     matching full-width value-cell treatment (padding + a fainter
     bottom border) — both scoped to this grid only, so the shared base
     `.kv-k-greek` rule (also used by Risk & EV's labels) is untouched. */
  .opt-kv-greeks {
    display: grid;
    grid-template-columns: repeat(5, minmax(max-content, 1fr));
    column-gap: 0.55rem;
    row-gap: 0.3rem;
    /* Mobile (<600px): 5 real columns can't all fit a 320-375px card.
       Rather than wrap/reflow (which would break the header-row/
       value-row 2-row shape this restructure exists to create),
       scroll horizontally instead — `overflow-x: auto` is a no-op at
       desktop widths where the row already fits, and lets every Greek
       stay reachable (not clipped/hidden) at a phone viewport by
       scrolling, never by shrinking a column below its content. */
    overflow-x: auto;
    min-width: 0;
    /* `.opt-block` is a column flex (header + this grid), and the
       3-card `.opt-side-row` stretches every card to the tallest
       sibling's height, so Greeks/Risk's own short content would
       otherwise leave all its slack space below itself: the
       header-to-content gap is deliberately zero (see the padding/
       header comments above), so the rows would sit flush against the
       header with nothing pushing them down. `flex: 1` lets this grid
       claim the column's remaining height; `align-content: center`
       then centers its two rows (as a block) within that taller box.
       The grid's own TOP edge is unaffected (flex children stack with
       no gap — see `.opt-block`'s `gap: 0` — so growth happens below,
       not above), so the existing zero-gap header-to-content
       measurement (derivatives_card_spacing_consistency.spec.js) stays
       correct. */
    flex: 1;
    align-content: center;
    /* Outer grid-chrome border (2026-11-26 addendum) — `.algo-grid-chrome`
       (app.css) is the SAME class `.byund-scroll`/`.cand-scroll` carry for
       Snapshot/Legs' own grid-wrapper border; applied directly here per
       that class's own doc comment ("OR directly on the scroll/overflow
       wrapper when it IS the outermost frame"), since this grid has no
       separate scroll-wrapper div of its own. `border-top: none` +
       `margin-top: 0` mirror `.byund-scroll`'s own override so the
       CardHeader's existing bottom border (`--ch-border-bottom`, set
       globally for every CardHeader) and this grid's own top edge read as
       ONE continuous line instead of a doubled seam — same "single-line
       header/grid boundary" technique as Snapshot. The border spans this
       element's full stretched height (it's the `flex: 1` box absorbing
       `.opt-side-row`'s shared sibling height), with the two content rows
       centered inside via `align-content: center` above — a deliberate
       consequence of these two cards sitting in a stretched side-by-side
       row, unlike Snapshot/Legs' own naturally-content-sized wrappers. */
    border-top: none;
    margin-top: 0;
  }
  /* Real grid-header decoration for the 5 Greek header cells, matching
     `.cand-headrow`/`.byund-headrow`'s own treatment elsewhere in this
     file — header rows in this file carry background + border-bottom
     only, never a vertical divider (that would fragment one
     continuous header bar into separate boxed cells; see the removed
     2026-11-25 box-shadow additions, reverted 2026-11-26). Scoped to
     `.opt-kv-greeks .kv-k-greek` only — the shared base `.kv-k-greek`
     rule (also used by Risk & EV's 6 labels) is untouched, so this
     does not affect those. The background bleeds outward by half the
     column-gap via a negative margin (compensated by equal extra
     padding so the visible glyph position doesn't move) — the
     standard gapless-background-across-a-grid-gap technique, needed
     because this grid paints its background per-cell with a real
     `column-gap` between cells (0.55rem, see `.opt-kv-greeks` above) —
     without it, the row would read as 5 disconnected color blocks
     instead of one continuous band. `:first-child`/`:nth-child(5)`
     (not `:last-child` — the grid's actual last child is a `.kv-v`
     value cell, not this 5th header, since the 5 headers + 5 values
     are flat siblings under row-major auto-placement, see
     `.opt-kv-greeks`'s own comment above) stop the bleed at this
     card's own left/right edges. Δ Γ Θ 𝒱 ρ stay legible at the
     smaller `--grid-header-font-size` (0.65rem vs the base rule's
     0.72rem) — no deviation from the shared token is needed. */
  .opt-kv-greeks .kv-k-greek {
    display: flex;
    align-items: center;
    /* No explicit `width` — load-bearing for the bleed below. A grid
       item with an EXPLICIT width resolves that percentage against the
       track's own width regardless of margin, so a negative margin
       only TRANSLATES the box sideways (shifting both edges together)
       instead of expanding it — verified empirically (a translated box
       cancels out between adjacent cells, leaving the full column-gap
       visible as a seam on every pair except the very first). Leaving
       width unset lets the default grid `stretch` alignment size the
       box to (track width − margin-left − margin-right), which DOES
       expand symmetrically for a negative margin — the behavior this
       bleed technique actually depends on. Do not re-add `width: 100%`
       here. */
    box-sizing: border-box;
    min-height: var(--grid-row-height);
    background: var(--grid-header-bg);
    border-bottom: 1px solid var(--algo-amber-border-soft);
    font-size: var(--grid-header-font-size);
    font-weight: var(--grid-header-font-weight);
    letter-spacing: var(--grid-header-letter-spacing);
    text-transform: uppercase;
    color: var(--text-muted);
    margin: 0 calc(0.55rem / -2);
    /* Left-inset SSOT (2026-11-25, app.css --grid-pad-left) — ONLY the
       `0.2rem` term is swapped for the shared var; the `+ 0.55rem/2`
       compensation stays untouched on both sides. That compensation
       cancels this cell's own bleed margin above, so the cell's real
       NET inset from the grid track (not from this box's own bled
       edge) is what the var controls. Flattening the whole value to a
       bare `var(--grid-pad-left)` would drop that compensation and
       shift every header 2-5 ~4.4px left of the value row beneath it. */
    padding: 0.1rem calc(0.2rem + 0.55rem / 2) 0.15rem calc(var(--grid-pad-left) + 0.55rem / 2);
  }
  .opt-kv-greeks .kv-k-greek:first-child {
    margin-left: 0;
    padding-left: var(--grid-pad-left);
  }
  .opt-kv-greeks .kv-k-greek:nth-child(5) {
    margin-right: 0;
    padding-right: 0.2rem;
  }
  .opt-kv-greeks .kv-v {
    font-size: var(--fs-md);
    text-align: left;
    /* `.kv-v` is plain `display: block` (base rule
       above), so when the grid row's cross-axis stretches this cell
       taller than the value's own line-height (to match the Greek
       SYMBOL's own larger font-size/line-height in `.kv-k-greek`,
       e.g. 17.28px vs this cell's natural 15.6px), the text does not
       re-center within that extra box height — confirmed visually,
       the value sat visibly lower than its label. `.kv-k` already
       solves the identical problem for itself via `inline-flex` +
       `align-items: center` (see the base `.kv-k` rule); doing the
       same here is the matching fix, scoped to Greeks only (the
       shared base `.kv-v` rule is used elsewhere in this file and is
       deliberately left untouched). */
    display: inline-flex;
    align-items: center;
    /* Match the header cells' full-width treatment above so the value
       row reads as a real grid-value row, not a
       shrink-wrapped flex pair. A fainter bottom border than the
       header's (`--algo-amber-border-soft`) separates the value row
       from whatever sits below it without competing visually with the
       header's own border. */
    width: 100%;
    box-sizing: border-box;
    /* Left-inset SSOT (2026-11-25) — only the left component changes;
       right stays the pre-existing 0.35rem. */
    padding: 0.15rem 0.35rem 0.15rem var(--grid-pad-left);
    border-bottom: 1px solid var(--grid-cell-divider);
    /* Vertical divider (2026-11-25; alpha corrected 2026-11-26) — this
       cell has no bleed margin (it's `width: 100%` with no negative
       margin, unlike the header cells above), so a plain `-1px` offset
       paints exactly at the grid track's own right edge — the same
       x-position the header's own compensated offset lands at.
       `var(--sep-color)` (rgba(126,151,184,0.10)) is the SAME subtle
       whisper-hairline token `.byund-row > span`/`.cand-row > span` use
       for their own ordinary per-cell dividers (see those rules'
       comments) — the stronger 0.40 literal this used before is
       reserved in both of those grids for ONE special edge only (the
       label/account column boundary — `.byund-und`/`.cand-sym-acct`),
       not for an ordinary value-to-value divider like this one. */
    box-shadow: inset -1px 0 0 0 var(--sep-color);
  }
  /* Last column (rho's value) — no divider after it. `:nth-child(5n)`
     matches child 5 (the rho HEADER, not a `.kv-v`, so the compound
     selector below filters it out) and child 10 (rho's VALUE, the
     actual last of 10 flat children: 5 headers then 5 values, see the
     comment above `.opt-kv-greeks`). */
  .opt-kv-greeks .kv-v:nth-child(5n) {
    box-shadow: none;
  }
  /* Risk & expected value card — a responsive grid of 3 metric|value
     pairs: 2 pairs per row (4 tracks), with a real header row, below
     1180px; all 3 pairs in one row (6 tracks) at ≥1180px — the exact
     same breakpoint the Payoff+Legs row already uses elsewhere in this
     file (see `.opt-payoff-legs-row`'s own `@media (min-width:
     1180px)` block, reused rather than inventing a new number).
     `.kv-pair` stays `display: contents` at all widths, so each pair's
     own label + value cells fall straight into the grid's columns; 6
     `.kv-pair`s (5 when the `{#if strategy?.risk?.ev_pct != null}`
     guard around the EV/cost pair, further down in the markup, hides
     it — the `{#if}` drops that whole pair, not just its text, so
     there is never a blank trailing row) auto-flow into rows below the
     header. A flex-pair redesign, or `repeat(auto-fit, minmax(...))`,
     was considered and rejected for the same reason `.opt-kv-greeks`
     already rejected `auto-fit` above: either would give up the
     `minmax(max-content, 1fr)` overflow-safety invariant — a long
     value (3+ breakevens) must force the grid to scroll horizontally,
     never silently clip. `repeat(3, max-content minmax(max-content,
     1fr))` at the wide breakpoint keeps that invariant per pair. */
  .opt-kv-risk {
    display: grid;
    grid-template-columns: max-content minmax(max-content, 1fr) max-content minmax(max-content, 1fr);
    column-gap: 0.6rem;
    row-gap: 0.3rem;
    /* Same defensive overflow handling as `.opt-kv-greeks` above — the
       value column's `minmax(max-content, ...)` floor means it can
       never shrink below its own content (no silent ellipsis-clipping),
       so a worst-case long value (e.g. 3+ breakevens on an exotic
       multi-leg strategy — verified live at a forced-overflow 320px
       case) can legitimately be wider than the card. Without this, the
       app-wide body overflow-x:clip backstop would cut the
       overflow off entirely with no way to reach it; `overflow-x: auto`
       here keeps it reachable via horizontal scroll instead, same
       contract as Greeks. A no-op at normal content widths (confirmed:
       a realistic 2-breakeven value fits this card with no scrollbar
       at 320px). */
    overflow-x: auto;
    min-width: 0;
    /* Same fix as `.opt-kv-greeks` above, same reason (this card's own
       content otherwise sits flush against the zero-gap header with
       all its slack collapsed below it). Centers the full block of 6
       (or 5) stacked rows. */
    flex: 1;
    align-content: center;
    /* Outer grid-chrome border + single-line seam (2026-11-26 addendum) —
       same `.algo-grid-chrome` reuse + `border-top:none`/`margin-top:0`
       override as `.opt-kv-greeks` above. See that rule's comment for
       the full rationale. */
    border-top: none;
    margin-top: 0;
  }
  /* Widen to 6 tracks (3 metric|value pairs in one row) at the same
     ≥1180px breakpoint the Payoff+Legs row uses. */
  @media (min-width: 1180px) {
    .opt-kv-risk {
      grid-template-columns: repeat(3, max-content minmax(max-content, 1fr));
    }
  }
  .opt-kv-risk .kv-pair {
    display: contents;
  }
  /* Same per-cell fix as `.opt-kv-greeks .kv-v` above, same reason
     (plain `display: block` text doesn't re-center when the grid row
     stretches this cell taller than the value's own line-height to
     match its label's). Unconditional — applies at every viewport. */
  .opt-kv-risk .kv-v {
    display: inline-flex;
    align-items: center;
    text-align: left;
    /* Left-inset SSOT (2026-11-25, app.css --grid-pad-left) — this
       cell previously had NO left padding at all (flush with its own
       track's left edge), unlike every other grid's data cell. */
    padding-left: var(--grid-pad-left);
    /* Vertical divider — this cell carries no bleed margin (unlike
       `.kv-risk-colhdr` below), so a plain `-1px` offset paints
       exactly at the grid track's own right edge. Excluded from the
       true "last column" cell only, per breakpoint, below.
       `var(--sep-color)` (alpha corrected 2026-11-26) — see the
       matching comment on `.opt-kv-greeks .kv-v` above; this is an
       ordinary value-to-value divider, not the special label-column
       edge `.byund-und`/`.cand-sym-acct` reserve the stronger 0.40 for. */
    box-shadow: inset -1px 0 0 0 var(--sep-color);
  }
  /* `.kv-k` (the Metric label cell) gets the identical left-inset +
     divider treatment as `.kv-v` above. Unlike `.kv-v`, `.kv-k` never
     lands in the grid's own last column at either breakpoint — a
     metric|value pair always contributes (label, value) in that
     fixed order, and the grid's last column is always a value column
     — so `.kv-k` needs no "last column" exclusion. */
  .opt-kv-risk .kv-k {
    padding-left: var(--grid-pad-left);
    box-shadow: inset -1px 0 0 0 var(--sep-color);
  }
  /* Last-column exclusion, below 1180px (2 pairs/row, 4 tracks) — the
     grid's DOM order is fixed regardless of breakpoint (6 header
     spans, then each pair's [.kv-k, .kv-v] in sequence), so the "last
     visible column" set is expressed as a literal nth-child formula
     anchored on that fixed order, not on a recomputed pair/column
     index. Below 1180px, column 4 (the even-indexed pair's `.kv-v`)
     is the true last column — its members are children 10, 14, 18 of
     `.opt-kv-risk` (`:nth-child(4n+2)`; the formula also matches
     children 2/6, the "Value" headers, but those are `.kv-risk-colhdr`
     elements, not `.kv-v`, so the compound selector filters them out
     for free). When the EV/cost pair is hidden (5 pairs, not 6),
     child 18 doesn't exist and child 16 (EV's own `.kv-v`, genuinely
     the LAST DOM child in that case) is left WITHOUT this exclusion —
     a deliberate, accepted cosmetic residual: a short divider segment
     sits next to the row's own empty (pair-less) cells 3/4 at that
     breakpoint. Not worth the added complexity of a pair-count-aware
     override for a cosmetic edge case the operator didn't flag. */
  .opt-kv-risk .kv-v:nth-child(4n+2) {
    box-shadow: none;
  }
  @media (min-width: 1180px) {
    /* At >=1180px (3 pairs/row, 6 tracks) the column mapping changes
       completely — re-ON the cells excluded above that are now
       internal boundaries (children 10, 14: columns 4 and 2 of the
       wide layout), then re-exclude only the NEW true-last column
       (column 6, children 12, 18 via `:nth-child(6n)`). */
    .opt-kv-risk .kv-v:nth-child(4n+2) {
      box-shadow: inset -1px 0 0 0 var(--sep-color);
    }
    .opt-kv-risk .kv-v:nth-child(6n) {
      box-shadow: none;
    }
  }
  /* The header row (`.kv-risk-colhdr`, 6 spans, 3 Metric|Value pairs,
     see the markup comment above `.opt-kv-risk`'s markup). Below
     1180px only 2 of the 3 pairs are visible per row, so
     only the first 4 header cells (pairs 1-2) should show; the 3rd
     pair's own 2 header cells (`:nth-child(5)`/`:nth-child(6)`) hide
     below that breakpoint and reveal at ≥1180px, matching the grid's
     own 4-track/6-track split above exactly. */
  .opt-kv-risk .kv-risk-colhdr:nth-child(5),
  .opt-kv-risk .kv-risk-colhdr:nth-child(6) {
    display: none;
  }
  @media (min-width: 1180px) {
    .opt-kv-risk .kv-risk-colhdr:nth-child(5),
    .opt-kv-risk .kv-risk-colhdr:nth-child(6) {
      display: flex;
    }
  }
  /* This header cell carries the shared `--grid-header-*` font tokens,
     a `min-height` matching `.cand-headrow`/`.opt-kv-greeks
     .kv-k-greek`'s shared token, canonical padding, and a
     half-column-gap background bleed — same defect/fix class as
     Greeks above, needed because this grid also paints its background
     per-cell with a real `column-gap` (0.6rem, see `.opt-kv-risk`
     above) between cells. No vertical divider on this row — header
     rows in this file (`.cand-headrow`, `.byund-headrow`) never carry
     one, only background + border-bottom (see the removed 2026-11-25
     box-shadow additions, reverted 2026-11-26 — they fragmented the
     header into separate boxed cells instead of one continuous bar).
     The "last visible cell" in this bleed differs by breakpoint —
     below 1180px only header cells 1-4 are visible (5/6 are
     `display:none`, see the rule above), so `:nth-child(4)` is the
     true last cell there; at >=1180px cells 5/6 become visible too
     and `:nth-child(6)` becomes the true last cell instead (same
     breakpoint the `display:none` rule above already uses).
     `:first-child` is unaffected by the breakpoint (child 1 is always
     the first visible header), so it needs no media query. A bare
     `:last-child` never matches any of these 6 spans at either width
     — the grid's actual last children are the final `.kv-pair`'s two
     flattened cells, same reasoning as the Greeks comment above. */
  .opt-kv-risk .kv-risk-colhdr {
    display: flex;
    align-items: center;
    /* No explicit `width` — same reason as `.opt-kv-greeks .kv-k-greek`
       above. Do not re-add `width: 100%` here; see that comment for
       the full explanation of why it breaks this bleed technique. */
    box-sizing: border-box;
    min-height: var(--grid-row-height);
    background: var(--grid-header-bg);
    border-bottom: 1px solid var(--algo-amber-border-soft);
    font-size: var(--grid-header-font-size);
    font-weight: var(--grid-header-font-weight);
    letter-spacing: var(--grid-header-letter-spacing);
    text-transform: uppercase;
    color: var(--text-muted);
    margin: 0 calc(0.6rem / -2);
    /* Left-inset SSOT (2026-11-25, app.css --grid-pad-left) — ONLY
       the `0.2rem` term is swapped for the shared var; the `+
       0.6rem/2` compensation (cancelling this cell's own bleed
       margin, same technique as `.opt-kv-greeks .kv-k-greek` above)
       stays untouched. See that rule's comment for why flattening the
       whole value would break the bleed. */
    padding: 0.1rem calc(0.2rem + 0.6rem / 2) 0.15rem calc(var(--grid-pad-left) + 0.6rem / 2);
  }
  .opt-kv-risk .kv-risk-colhdr:first-child {
    margin-left: 0;
    padding-left: var(--grid-pad-left);
  }
  .opt-kv-risk .kv-risk-colhdr:nth-child(4) {
    margin-right: 0;
    padding-right: 0.2rem;
  }
  @media (min-width: 1180px) {
    /* nth-child(4) is now a middle cell (pairs 1-2 of 3 share row 1) —
       restore its normal bleed-margin/padding instead of the "last
       cell" treatment applied by default above. */
    .opt-kv-risk .kv-risk-colhdr:nth-child(4) {
      margin-right: calc(0.6rem / -2);
      padding-right: calc(0.2rem + 0.6rem / 2);
    }
    /* nth-child(6) is now visible (see the display:none rule above) and
       is the true last header cell at this width. */
    .opt-kv-risk .kv-risk-colhdr:nth-child(6) {
      margin-right: 0;
      padding-right: 0.2rem;
    }
  }
  /* Alternating visual-row background (2026-11-27, operator: "like
     the Snapshot grid") — mirrors `.byund-row:nth-of-type(odd) >
     span` above (identical token/fallback + alpha).
     Parity: `.byund-headrow` is a <div> sibling of `.byund-row`, and
     `:nth-of-type` counts same-TAG siblings regardless of class, so
     the header shifts the count by one — the FIRST real underlying
     row lands on an even div-of-type index and stays plain; the
     SECOND real row is the first one actually striped. This grid's
     own header cells are <span>s (`.kv-risk-colhdr`), not <div>s, so
     they never share a tag-based nth-of-type count with the 6
     `.kv-pair` <div>s — pair index 1-6 below maps directly onto
     document order with no header-shift correction needed. To keep
     the SAME real parity Snapshot produces (1st row plain, 2nd row
     struck), pairs 1-2 (narrow) / 1-3 (wide) — "RowA" — stay plain,
     and pairs 3-4 (narrow) / 4-6 (wide) — "RowB" — are the first
     striped group.
     `.kv-pair` is `display: contents` (no box of its own — see the
     markup comment above `.opt-kv-risk`'s own markup), so the fill
     paints each `.kv-k`/`.kv-v` CHILD cell directly — same reasoning
     as Snapshot's own (also `display: contents`) `.byund-row`.
     Unlike `.byund-grid` (flush columns, no gap), `.opt-kv-risk` has
     a real 0.6rem `column-gap` — a plain per-cell `background-color`
     alone would leave a visible gap between adjacent cells, the exact
     "fragmented boxed cells" look the operator rejected for the
     header treatment two years' worth of commits above (the reverted
     2026-11-25 box-shadow addition, see the `.kv-risk-colhdr` comment
     above). Each striped cell therefore ALSO carries one or two
     zero-blur, zero-spread box-shadow layers offset by half the
     column-gap (0.3rem) toward its row-neighbour(s), bleeding the
     stripe color across the gutter. box-shadow is a pure paint effect
     — it never affects layout geometry, `scrollWidth`, or any
     `getBoundingClientRect()` measurement, so this cannot disturb the
     column-alignment/overflow assertions in
     derivatives_greeks_risk_restructure.spec.js. The bleed is
     one-sided at the grid's own left/right edges: the first pair in a
     striped row never bleeds left (grid edge), the TRUE last column
     (the same cells the divider-exclusion rules above already
     identify via `:nth-child(4n+2)`/`:nth-child(6n)`) never bleeds
     right and carries no divider. Each striped cell's complete
     box-shadow (divider + bleed) is restated explicitly rather than
     relying on cascade order against those exclusion rules — the
     extra `.kv-pair:nth-of-type(N)` compound gives every selector
     below strictly higher specificity ((0,4,0) vs (0,3,0)) than those
     rules, so it always wins regardless of source order.
     Literal pair numbers, not an algebraic nth-of-type formula, since
     the markup caps at exactly 6 pairs — a third striped row never
     exists today. EV/cost (pair 6) is conditionally absent (`{#if}`
     guard, see the markup comment above); these selectors then simply
     never match — no error, no blank-row artifact, same "accepted
     cosmetic residual" precedent the divider-exclusion comment above
     already establishes for this exact 5-vs-6-pair case. */
  .opt-kv-risk {
    --risk-stripe: var(--ag-odd-row-background-color, var(--grid-row-alt-bg));
  }
  /* Narrow (default, <1180px, 2 pairs/row): RowB = pairs 3-4. */
  .opt-kv-risk .kv-pair:nth-of-type(3) > .kv-k,
  .opt-kv-risk .kv-pair:nth-of-type(3) > .kv-v,
  .opt-kv-risk .kv-pair:nth-of-type(4) > .kv-k,
  .opt-kv-risk .kv-pair:nth-of-type(4) > .kv-v {
    background-color: var(--risk-stripe);
  }
  .opt-kv-risk .kv-pair:nth-of-type(3) > .kv-k {
    /* First pair of the striped row — no left bleed (grid edge);
       always bleeds right into its own value cell. */
    box-shadow: inset -1px 0 0 0 var(--sep-color),
                0.3rem 0 0 0 var(--risk-stripe);
  }
  .opt-kv-risk .kv-pair:nth-of-type(3) > .kv-v {
    /* Internal column at narrow (not the true last column) — divider
       stays; bleeds both toward its own label and toward pair 4. */
    box-shadow: inset -1px 0 0 0 var(--sep-color),
                -0.3rem 0 0 0 var(--risk-stripe),
                0.3rem 0 0 0 var(--risk-stripe);
  }
  .opt-kv-risk .kv-pair:nth-of-type(4) > .kv-k {
    /* Internal column — bleeds both toward pair 3 and its own value. */
    box-shadow: inset -1px 0 0 0 var(--sep-color),
                -0.3rem 0 0 0 var(--risk-stripe),
                0.3rem 0 0 0 var(--risk-stripe);
  }
  .opt-kv-risk .kv-pair:nth-of-type(4) > .kv-v {
    /* Last pair of the striped row AND the grid's true last column at
       narrow (matches `:nth-child(4n+2)` above) — no divider, no
       right bleed (grid edge). */
    box-shadow: -0.3rem 0 0 0 var(--risk-stripe);
  }
  @media (min-width: 1180px) {
    /* Pair 3 rejoins RowA (unstriped) in the wide 3-pairs/row
       grouping — reset back to its plain divider-only state. */
    .opt-kv-risk .kv-pair:nth-of-type(3) > .kv-k,
    .opt-kv-risk .kv-pair:nth-of-type(3) > .kv-v {
      background-color: transparent;
      box-shadow: inset -1px 0 0 0 var(--sep-color);
    }
    /* Pair 4 is now the FIRST pair of RowB (wide) — its own bleed
       side flips from "internal" (narrow) to "row-start". */
    .opt-kv-risk .kv-pair:nth-of-type(4) > .kv-k {
      box-shadow: inset -1px 0 0 0 var(--sep-color),
                  0.3rem 0 0 0 var(--risk-stripe);
    }
    .opt-kv-risk .kv-pair:nth-of-type(4) > .kv-v {
      /* Internal column at wide (col 2 of 6, restored by the
         `:nth-child(4n+2)` re-on rule above) — divider stays, bleeds
         both toward its own label and toward pair 5. */
      box-shadow: inset -1px 0 0 0 var(--sep-color),
                  -0.3rem 0 0 0 var(--risk-stripe),
                  0.3rem 0 0 0 var(--risk-stripe);
    }
    /* RowB (wide) = pairs 4-6 — pairs 5 and 6 newly join the stripe. */
    .opt-kv-risk .kv-pair:nth-of-type(5) > .kv-k,
    .opt-kv-risk .kv-pair:nth-of-type(5) > .kv-v,
    .opt-kv-risk .kv-pair:nth-of-type(6) > .kv-k,
    .opt-kv-risk .kv-pair:nth-of-type(6) > .kv-v {
      background-color: var(--risk-stripe);
    }
    .opt-kv-risk .kv-pair:nth-of-type(5) > .kv-k {
      /* Middle pair of RowB — bleeds both ways. */
      box-shadow: inset -1px 0 0 0 var(--sep-color),
                  -0.3rem 0 0 0 var(--risk-stripe),
                  0.3rem 0 0 0 var(--risk-stripe);
    }
    .opt-kv-risk .kv-pair:nth-of-type(5) > .kv-v {
      box-shadow: inset -1px 0 0 0 var(--sep-color),
                  -0.3rem 0 0 0 var(--risk-stripe),
                  0.3rem 0 0 0 var(--risk-stripe);
    }
    .opt-kv-risk .kv-pair:nth-of-type(6) > .kv-k {
      /* Internal column (col 5 of 6) — bleeds both ways. */
      box-shadow: inset -1px 0 0 0 var(--sep-color),
                  -0.3rem 0 0 0 var(--risk-stripe),
                  0.3rem 0 0 0 var(--risk-stripe);
    }
    .opt-kv-risk .kv-pair:nth-of-type(6) > .kv-v {
      /* True last column at wide (col 6, matches `:nth-child(6n)`
         above) — no divider, no right bleed (grid edge). */
      box-shadow: -0.3rem 0 0 0 var(--risk-stripe);
    }
  }
  .kv-pos { color: var(--c-long); }
  .kv-neg { color: var(--c-short); }
  .kv-sub { color: var(--text-muted); font-size: var(--fs-md); margin-left: 0.2rem; }

  .opt-payoff {
    display: flex;
    flex-direction: column;
  }

  /* Payoff + Legs side-by-side wrapper.
     Stacked column on narrow viewports; on >= 1180 px laptops the
     chart shrinks to ~1.4fr (≈ 58 %) and the legs panel slots into
     the remaining 1fr (≈ 42 %). The cand-scroll inside legs handles
     its own horizontal overflow if the column gets tight. Without the
     `:has(.opt-legs-card)` guard the lone-payoff state would also
     compress to 58 % and leave dead space on the right. */
  .opt-payoff-legs-row {
    display: flex;
    flex-direction: column;
    gap: 0.6rem;
    margin-bottom: 0.75rem;
  }
  @media (min-width: 1180px) {
    .opt-payoff-legs-row:has(.opt-legs-card) {
      display: grid;
      /* Equal-width columns — each card claims half the row width.
         Earlier this was 1.4fr / 1fr (payoff ≈ 58 %), favouring the
         chart; operator preference is 50 / 50 so the candidate list
         gets the same horizontal real estate as the chart. */
      grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
      /* Stretch the two cards to the tallest sibling's height so the
         row reads as one visual unit. The legs card's .cand-scroll
         absorbs the extra vertical space via flex (rule below). */
      align-items: stretch;
    }
    /* Legs card becomes a flex column so .cand-scroll can flex:1
       and fill the height delta between header + scroll viewport.
       min-height:0 prevents the card from escaping the grid's
       align-items:stretch constraint via its natural content height
       (without it, a tall candidate list pushes the legs card past
       the payoff card's fixed height and the two stop being equal). */
    .opt-payoff-legs-row:has(.opt-legs-card) .opt-legs-card {
      display: flex;
      flex-direction: column;
      min-height: 0;
    }
    /* flex:1 1 0 + min-height:0 lets the scroll wrapper shrink to fit
       the legs card's grid-stretched height instead of growing to its
       content height (which broke height parity with the payoff card).
       Vertical overflow scrolls internally; horizontal overflow is
       unchanged. max-height:none removed — no longer needed because
       the grid+flex chain caps the wrapper at the payoff card height. */
    .opt-payoff-legs-row:has(.opt-legs-card) .opt-legs-card .cand-scroll {
      flex: 1 1 0;
      min-height: 0;
      overflow-y: auto;
      max-height: none;
    }
  }
  /* Leg builder — compact monospace grid mirroring the simulator's
     custom-positions panel so the two read as siblings. */
  .leg-grid {
    display: flex;
    flex-direction: column;
    gap: 0.25rem;
    margin-top: 0.4rem;
  }
  .leg-headrow,
  .leg-row {
    display: grid;
    grid-template-columns: minmax(0, 2.2fr) minmax(0, 0.9fr) minmax(0, 1fr) minmax(0, 1fr) minmax(0, 0.8fr) auto;
    gap: 0.35rem;
    align-items: center;
  }
  .leg-headrow {
    font-family: monospace;
    font-size: var(--fs-md);
    color: var(--text-muted);
    text-transform: uppercase;
    letter-spacing: 0.04em;
    padding-bottom: 0.15rem;
    border-bottom: 1px solid var(--algo-amber-18);
  }
  :global(.leg-row .field-input) {
    font-size: var(--fs-sm);
    padding: 0.25rem 0.4rem;
    font-family: monospace;
  }
  .leg-source {
    font-family: monospace;
    font-size: var(--fs-md);
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--text-muted);
    text-align: center;
  }
  .leg-source-live   { color: var(--c-long); }
  .leg-source-sim    { color: var(--c-action); }
  .leg-source-manual { color: var(--algo-sky); }
  .leg-source-draft  { color: #f0abfc; }
  .leg-del {
    width: 1.4rem;
    height: 1.4rem;
    border-radius: 3px;
    border: 1px solid rgba(248,113,113,0.4);
    background: rgba(248,113,113,0.08);
    color: var(--c-short);
    font-size: var(--fs-xl);
    line-height: 1;
    cursor: pointer;
    transition: background 0.12s, border-color 0.12s;
  }
  .leg-del:hover {
    background: rgba(248,113,113,0.18);
    border-color: rgba(248,113,113,0.65);
  }

  /* Candidate position toggle list — sits immediately under the
     payoff chart. The wrapping `.cand-scroll` handles overflow:
       - horizontal: when the row is wider than the card (narrow
         viewport, long symbols), the table scrolls within the card
         instead of breaking layout
       - vertical: capped at ~16 rows; longer lists scroll inside
   */
  /* Hint chip — appears above the Legs grid when the Account filter
     is hiding rows. Grey palette so it reads as informational, not
     alarming. */
  .cand-hidden-hint {
    margin-top: 0.4rem;
    padding: 0.25rem 0.55rem;
    font-size: var(--fs-sm);
    font-weight: 600;
    letter-spacing: 0.02em;
    color: var(--text-muted);
    background: rgba(126,151,184,0.10);
    border: 1px solid rgba(126,151,184,0.30);
    border-radius: 3px;
    cursor: help;
  }

  /* .cand-draft-payoff-bar / .cand-draft-payoff-toggle / .cand-draft-
     payoff-label (the former GLOBAL showDraftInPayoff toggle) REMOVED
     (2026-10 draft-simplification). A scoped, per-underlying replacement
     (`.payoff-draft-toggle`, near the Payoff chart header) was reinstated
     in round 2 — see that button's own CSS below. */

  /* Legs grid header "Clear Selected Drafts (N)" button (2026-10, round 2:
     selection via long-press/right-click, not a checkbox) — same small
     outline-button chrome as MarketPulse's mp-clear-drafts-btn /
     HeldOrdersCard's "Release all" button. Red (--btn-sell-*) since this
     is a destructive bulk-remove action. Removes only the draft rows the
     operator selected, never every draft unconditionally. Only rendered
     once something is selected, so no :disabled state needed. */
  .legs-clear-drafts-btn {
    padding: 2px 8px;
    border: 1px solid var(--btn-sell-border);
    color: var(--btn-sell);
    background: transparent;
    border-radius: var(--btn-radius);
    cursor: pointer;
    font-size: var(--fs-sm);
    flex-shrink: 0;
    white-space: nowrap;
  }
  .legs-clear-drafts-btn:hover { background: var(--btn-sell-bg-hi); }
  /* Cancel/✕ — exits selection mode without deleting anything. Same
     neutral close-button chrome as MarketPulse's .mp-draft-cancel-btn. */
  .legs-draft-cancel-btn {
    background: var(--close-btn-neutral-bg);
    border: none;
    border-radius: 3px;
    color: var(--algo-muted);
    font-size: var(--fs-sm);
    cursor: pointer;
    line-height: 1;
    padding: 2px 6px;
    flex-shrink: 0;
  }
  .legs-draft-cancel-btn:hover { color: var(--algo-slate); background: var(--close-btn-neutral-bg-hover); }

  /* Payoff draft-inclusion toggle (2026-10 round 2) — scoped per-underlying
     replacement for the deleted global showDraftInPayoff toggle. Lives in
     the Payoff CardHeader's right() snippet, visible only when the
     current underlying has a draft leg. Amber action-palette "on" state
     (matches the app's action/amber convention for a live toggle),
     neutral/muted when off. */
  .payoff-draft-toggle {
    padding: 2px 8px;
    border: 1px solid var(--algo-amber-border, rgba(251,191,36,0.45));
    border-radius: var(--btn-radius);
    cursor: pointer;
    font-size: var(--fs-sm);
    flex-shrink: 0;
    white-space: nowrap;
    background: transparent;
    color: var(--algo-muted);
  }
  .payoff-draft-toggle.is-on {
    color: var(--c-action);
    background: var(--algo-amber-bg, rgba(251,191,36,0.14));
  }
  .payoff-draft-toggle:hover { background: var(--algo-amber-bg, rgba(251,191,36,0.14)); }

  /* Payoff degraded/frozen-data marker (P2-A, 2026-11-29 audit) — same
     amber-pill shape/palette as `.rf-tick-stale-badge` (RefreshButton
     .svelte) and the STALE@HH:MM account badge (pulseColumns.js). */
  .payoff-stale-badge {
    display: inline-flex;
    align-items: center;
    padding: 0.08rem 0.45rem;
    border-radius: 9999px;
    font-size: var(--fs-xs);
    font-weight: 700;
    letter-spacing: 0.02em;
    white-space: nowrap;
    flex-shrink: 0;
    color: var(--c-action);
    background: rgba(251, 191, 36, 0.12);
    border: 1px solid rgba(251, 191, 36, 0.4);
    cursor: default;
  }

  /* Candidate row status chips — open/closed order state indicators. */
  .cand-status-chip {
    display: inline-flex;
    align-items: center;
    padding: 0 0.3rem;
    border-radius: 3px;
    font-size: var(--fs-2xs);
    font-weight: 700;
    letter-spacing: 0.05em;
    text-transform: uppercase;
    vertical-align: middle;
    line-height: 1.5;
  }
  .cand-open-chip {
    background: rgba(74, 222, 128, 0.15);
    border: 1px solid rgba(74, 222, 128, 0.4);
    color: var(--c-long);
  }
  .cand-closed-chip {
    background: rgba(126, 151, 184, 0.12);
    border: 1px solid rgba(126, 151, 184, 0.3);
    color: var(--c-muted);
  }

  /* LTP heat encoding for .cand-grid rows moved to CandidateLegRow.svelte. */

  /* Empty-state row inside .cand-grid — spans the whole grid width
     so it reads as a single placeholder line, not a half-width cell
     in the leftmost column. Keeps the scroll wrapper + header row
     mounted across underlying switches (the grid only rebuilds its
     row contents, not its chrome).

     2026-10-22 centering fix — this item spans every one of the 21
     `max-content`-sized subgrid column tracks (grid-column: 1/-1
     below). With no row data to size those tracks off of, the grid's
     intrinsic width collapsed to THIS item's own content width instead
     — and an unwrapped sentence like "No candidates for ABLBL on the
     current filter" is wider than the sum of 21 short column-header
     labels, so the grid (and this centered placeholder along with it)
     rendered wider than the visible `.cand-scroll` viewport, shifting
     it off to the right of true center. Pinning an EXPLICIT width
     (measured off `.cand-scroll`'s own real box via `--cand-vw`, a
     `bind:clientWidth` var set on that element — never affected by its
     own scrolled CONTENT's width, since it's `overflow-x: auto`) stops
     this item contributing its content width to track sizing at all;
     `position: sticky; left: 0` then keeps it pinned to the visible
     left edge even on the rare narrow viewport where the header row
     ITSELF still forces horizontal scroll while empty. */
  .cand-empty {
    grid-column: 1 / -1;
    padding: 0.85rem 0.7rem;
    font-family: monospace;
    font-size: var(--fs-md);
    color: var(--c-muted);
    font-style: italic;
    align-self: start;
    width: var(--cand-vw, 100%);
    min-width: 0;
    box-sizing: border-box;
    position: sticky;
    left: 0;
  }
  .cand-empty.cand-loading {
    align-self: stretch;
    display: flex;
    align-items: center;
    justify-content: flex-start;
    min-height: 8rem;
  }
  /* Fullscreen vertical centering (2026-10-22) — scoped to the plain
     "No candidates" branch only (`:not(.cand-loading)` excludes both
     the "Loading candidates…" and "No underlying selected" branches,
     which keep their existing flex-start/center treatment unchanged —
     not in scope for this fix). `.cand-body-rows`'s own fullscreen
     `align-content: start` (below) deliberately keeps real LEG rows
     pinned to the top; when the body's only child is this placeholder,
     overriding back to `stretch` lets its auto-sized row track actually
     claim the full 1fr height, `align-self: stretch` lets THIS item
     fill that track, and `height: 100%` on the EmptyState's own
     `.es-rich` wrapper (rich mode; the two unaffected branches above
     use compact `.es`/message mode's different internal layout) gives
     its pre-existing `justify-content: center` a real height to center
     within — true 2-axis centering with no change to EmptyState.svelte
     itself. */
  :global(.opt-legs-card.fs-card-on) .cand-body-rows:has(.cand-empty) {
    align-content: stretch;
  }
  :global(.opt-legs-card.fs-card-on) .cand-empty:not(.cand-loading) {
    align-self: stretch;
  }
  :global(.opt-legs-card.fs-card-on) .cand-empty:not(.cand-loading) :global(.es-rich) {
    height: 100%;
  }

  /* ── Per-underlying snapshot card ────────────────────────────────
     Compact 8-column table; first column is the underlying root,
     followed by leg-count + qty + four side-by-side P&L columns
     (Hold / No-Hold for both lifetime + today). Right-aligned numeric
     cells with the standard cell-pos / cell-neg / cell-flat tinting. */
  /* Chrome delegated to .algo-grid-chrome class on the element.
     Single-line header/grid boundary (2026-10, operator: "I want the
     header bottom border and grid top border look like a single
     border line. Gap should be removed everywhere") — drops the gap
     AND .algo-grid-chrome's own top border (left/right/bottom kept),
     so the CardHeader directly above becomes the sole line at this
     seam, same fix as NavBreakdown/.nav-bd-wrap and MarketPulse's
     bucket grids. This component's own `.byund-scroll` rule (scoped,
     higher specificity than the global .algo-grid-chrome class)
     overrides it without touching .algo-grid-chrome itself, which
     other, unrelated elements still rely on for a full border. */
  .byund-scroll {
    overflow-x: auto;
    margin-top: 0;
    border-top: none;
    /* 2026-11-29 audit finding #7 — this grid has a pinned column
       (`.byund-und`), so it has the same scrollbar-overlap risk the
       Legs grid's own `.cand-scroll` fix (d7baec414) addressed, but
       never got the fix itself. That commit only removed `.cand-
       scroll`'s OWN `scrollbar-color`/`-width` declaration, assuming
       the browser default (`auto`) would then apply — but the root
       `(algo)/+layout.svelte` sets `scrollbar-color`/`-width: thin` on
       `:global(.algo-content *)`, which matches THIS element directly
       (not merely through inheritance), so removing a declaration that
       was never here in the first place changes nothing: a live
       computed-style check confirms this element still resolves
       `thin`/non-auto. In Chromium, a non-`auto` `scrollbar-color`
       disables `::-webkit-scrollbar` styling and can substitute a
       zero-gutter overlay scrollbar that paints over row content — the
       same bug class. This selector (scoped, so it compiles with this
       component's own hash class appended — 2 class-selector tokens,
       vs. the layout's `:global(...)` single class) is already higher
       specificity than that ambient rule regardless of stylesheet load
       order, confirmed by the same live check reading `auto` once this
       is added. */
    scrollbar-color: auto;
    scrollbar-width: auto;
  }
  /* Scrollbar THUMB styling (2026-11-30) — `.byund-scroll` neutralized the
     ambient `scrollbar-color`/`-width: thin` above (so Chromium stops
     substituting its own scrollbar), but never got its own
     `::-webkit-scrollbar*` pseudo-element rules, so the thumb it actually
     painted fell through to the admin shell's ambient default
     (`(algo)/+layout.svelte`'s `:global(.algo-content ::-webkit-scrollbar-
     thumb)`: `rgba(251,191,36,0.45)` with a 2px `background-clip: padding-
     box` inset border) — a dimmer, thinner-looking thumb than the Legs
     grid's own `.cand-scroll`, which already carries its own opaque,
     border-free thumb rule below this comment. Confirmed by pixel
     sampling (2026-11-29 audit finding #7 follow-up): the two grids'
     thumbs painted visibly differently even though both reserve the same
     ~11px gutter. Fix: give `.byund-scroll` the EXACT same
     track/thumb/hover values `.cand-scroll` uses (below), as a separate,
     duplicate rule block — not a combined selector list — because
     derivatives_legs_scrollbar_overlap_regression.spec.js pins
     `.cand-scroll`'s base rule, its `@supports` fallback block and its
     `::-webkit-scrollbar` size rule via regexes anchored on `.cand-scroll`
     appearing immediately before `{` with no combinator; widening any of
     those three selectors to `.cand-scroll, .byund-scroll` would silently
     fail that pinned shape. Per the same gotcha documented on
     `.cand-scroll` below and in app.css (~line 1677): never declare
     `scrollbar-color`/`scrollbar-width` on this same selector alongside
     these `::-webkit-scrollbar` rules — Chromium silently drops the
     pseudo-element sizing when both are present. The Firefox-only
     standards-track colour stays confined to the `@supports not
     selector(::-webkit-scrollbar)` fallback, matching `.cand-scroll`'s own
     pattern. */
  @supports not selector(::-webkit-scrollbar) {
    .byund-scroll {
      scrollbar-width: auto;
      scrollbar-color: var(--algo-amber-border) rgba(15, 25, 45, 0.6);
    }
  }
  .byund-scroll::-webkit-scrollbar { height: 10px; width: 10px; }
  /* Operator (2026-12-02): "the horizontal scroll bar width can be lower
     on mobile consistently" — `height` is the thickness of a horizontal
     `::-webkit-scrollbar`. Same 4px value as the admin-shell ambient rule
     ((algo)/+layout.svelte) and `.ag-theme-ramboq`'s horizontal spacers
     (app.css) at this same breakpoint, so every horizontal scrollbar in
     the app reads at one consistent mobile thickness.
     Fixed 2026-12-03 (operator-reported: "vertical scroll bar width is
     not in sync with horizontal... for some grids") — the mobile rule
     only reset `height`, so `width` (vertical thickness) fell through to
     this selector's OWN desktop rule above (10px), not the 4px ambient
     mobile value — even though `.cand-scroll`'s sibling mobile rule
     already set both. A Svelte component-scoping class makes this
     selector MORE specific than the ambient `:global(.algo-content
     ::-webkit-scrollbar)` rule, so the ambient mobile override never
     actually reached this element for the property it didn't touch.
     `width` is set here unconditionally for the same reason `.cand-
     scroll` already does: never leave a property this selector's own
     desktop rule declares unset at a narrower breakpoint, even if this
     element is not expected to show a vertical scrollbar today. */
  @media (max-width: 640px) {
    .byund-scroll::-webkit-scrollbar { height: 4px; width: 4px; }
  }
  .byund-scroll::-webkit-scrollbar-track {
    background: rgba(15, 25, 45, 0.6);
    border-radius: 4px;
  }
  .byund-scroll::-webkit-scrollbar-thumb {
    background: var(--algo-amber-border);
    border-radius: 4px;
  }
  .byund-scroll::-webkit-scrollbar-thumb:hover {
    background: var(--algo-amber-85);
  }
  /* Column sizing policy (2026-11-30, operator-reported: "positions and
     snapshot grid horizontal scroll width are not consistent") — root
     cause confirmed by direct measurement, not guessed: this grid used
     to carry `minmax(floor, Nfr)` tracks + a hardcoded `min-width:
     990px`, which is the exact `fr`-stretch-to-fill policy `.cand-grid`
     (Legs) deliberately moved AWAY from on 2026-09-28 ("lots of white
     space as columns are getting more space than required" — see that
     rule's own comment above). The two grids' real content needs are
     ~707px either way (measured by temporarily applying `.cand-grid`'s
     own max-content tracks to this grid and reading `scrollWidth`), but
     the shipped `fr`+990px-floor policy inflated the RENDERED width to
     1356px on a 1400px-wide desktop viewport (92% pure dead-space
     stretch, and consequently NO horizontal scrollbar at all — the
     overflow this grid should have had never appeared) and to 990px on
     a 360px mobile viewport (40% dead-space stretch inside a scrollbar
     that DOES appear, so the user scrolls through slack that carries no
     real column content). `.cand-grid` has neither failure mode: its
     rendered width always equals its real content width, on every
     viewport, because every track is `minmax(floor, max-content)` and
     the grid itself is `width: max-content` with no fr tracks and no
     separate `min-width` floor. Converting to the IDENTICAL policy
     (below) makes both grids' horizontal scroll distance equal to their
     own real content, consistently — the actual fix for "not
     consistent", rather than attempting to match the two grids' very
     different `scrollWidth` numbers (different column sets, so those
     numbers were never going to match, and don't need to).
     Accepted, pre-existing tradeoff (same one `.cand-grid` already
     accepted for itself, same comment): on a wide viewport this grid
     can now leave trailing whitespace inside `.byund-scroll` instead of
     stretching columns to fill it — not reported, not in scope for this
     fix; flagged for the operator. `.byund-empty`'s own `--byund-vw`
     guard (above) was added alongside this so the "no rows" placeholder
     doesn't inherit `.cand-empty`'s pre-2026-10-22 off-center bug now
     that this grid, too, sizes intrinsically. */
  .byund-grid {
    display: grid;
    /* 2026-12-01 width-fill fix (operator-reported: "snapshot grid is
       not using all available width on desktop") — `max-content` tracks
       + `width: max-content` (2026-11-30 fix above) never shrink a
       column below its real content, which fixed the scroll-width
       consistency bug, but also never let a column grow past its
       content on a WIDE viewport, so the grid stopped at its own
       content width and left the rest of the card's space unused.
       `minmax(max-content, 1fr)` keeps the same content floor (so the
       scroll-consistency fix is unaffected — this grid's rendered width
       still equals its real content on any viewport too narrow to fit
       it) but also lets every column share leftover width proportionally
       via the `1fr` max whenever the container IS wide enough to spare
       it. `width: 100%` (replacing `width: max-content`) lets the grid
       actually grow into that space; `min-width: max-content` keeps the
       pre-existing floor so it still shrinks no further than its real
       content and the horizontal scrollbar still appears exactly when
       it should. Same change applied to `.cand-grid`/`.cand-grid-no-state`
       below, for the identical reason and the identical tradeoff this
       grid's sizing was deliberately unified with on 2026-11-30. */
    grid-template-columns:
      minmax(3.5rem, max-content) /* underlying — pinned identity column, never stretches */
      minmax(max-content, 1fr) /* Spot */
      minmax(max-content, 1fr) /* Day % */
      minmax(max-content, 1fr) /* Prev Close */
      minmax(max-content, 1fr) /* Day P&L */
      minmax(max-content, 1fr) /* P&L */
      minmax(max-content, 1fr) /* Exp P&L */
      minmax(max-content, 1fr) /* Extrinsic */
      minmax(2.5rem, max-content) /* Legs — narrow integer, never stretches (2026-09-28 fix) */
      minmax(2.5rem, max-content) /* F&O qty — narrow integer, never stretches (2026-09-28 fix) */
      minmax(max-content, 1fr); /* EV */
    width: 100%;
    min-width: max-content;
    font-family: var(--font-numeric);
    font-size: var(--fs-lg);
  }
  .byund-headrow,
  .byund-row {
    display: contents;
  }
  /* --row-bg (2026-11-29 audit fix #3/#4) — a custom property cascades
     through the real DOM regardless of `display: contents` (it isn't a
     box-generation concern), so setting it here reaches every child
     span exactly like `.cand-headrow`/`.cand-row` (Legs grid) already
     do. `.byund-und`'s own composite (below) reads this instead of
     hardcoding a copy of each row state's colour, so the pinned
     Underlying cell can never drift from the row it's actually in —
     the exact mechanism the Legs grid already uses, which the Snapshot
     grid previously did NOT genuinely share (each state re-typed its
     own literal composite instead, items #3/#4 of the same audit). */
  .byund-headrow { --row-bg: var(--grid-header-bg); }
  .byund-row { --row-bg: transparent; }
  .byund-row:nth-of-type(odd) { --row-bg: var(--ag-odd-row-background-color, var(--grid-row-alt-bg)); }
  .byund-row:hover { --row-bg: rgba(34, 211, 238, 0.05); }
  /* Header row — deep-dark bg + muted-slate text + amber bottom border,
     matching .hist-table (History page) canonical header treatment.
     Standardized (2026-10 CardHeader/grid consistency pass, Part B) on
     the shared --grid-header-* variables instead of separately-
     hardcoded literals — single source of truth with .cand-headrow
     (Legs/Exp-close) and the real ag-Grid theme. Note: font-size was
     previously var(--fs-xs) (0.55rem), a genuine pre-existing mismatch
     with .cand-headrow's var(--fs-md) (0.65rem) despite both tables
     being treated as "the same reference" — this switch also closes
     that gap, a small intentional size bump on Snapshot's header only. */
  .byund-headrow > span {
    /* Left-inset SSOT (2026-11-25, app.css --grid-pad-left) — only the
       left component changes; right stays the pre-existing 0.45rem.
       `.byund-headrow` is `display: contents`, so this `> span` IS
       the real per-cell box (unlike Legs' subgrid container trick). */
    padding: 0 0.45rem 0 var(--grid-pad-left);
    /* Height SSOT (2026-10) — height + matching line-height is the
       standard single-line vertical-centering trick (kept instead of
       flex so the existing `.num { text-align: right }` rule below
       keeps working — flex items don't honor text-align the same way
       block/inline content does). Pins to the same --grid-row-height
       every other grid family now shares (2026-10-18: collapsed from a
       separate --grid-header-height token onto this single one). */
    height: var(--grid-row-height);
    line-height: var(--grid-row-height);
    box-sizing: border-box;
    border-bottom: 1px solid var(--algo-amber-border-soft);
    font-size: var(--grid-header-font-size);
    font-weight: var(--grid-header-font-weight);
    letter-spacing: var(--grid-header-letter-spacing);
    text-transform: uppercase;
    color: var(--text-muted);
  }
  /* Background split out of the rule above (2026-11-29 audit fix #3) —
     `.byund-headrow > span` carries a `span` type selector, which gives
     it HIGHER specificity than `.byund-und`'s own class-only rule
     (below) regardless of source order. When this rule also declared
     `background: var(--grid-header-bg)` (0.65 alpha, translucent) it
     silently won over `.byund-und`'s opaque composite for the header's
     pinned "Underlying" cell specifically — every OTHER header label
     (LTP, Chg %, ...) is non-sticky, so the same translucency there was
     harmless; only this one pinned cell actually scrolls content
     underneath it. Excluding `.byund-und` here (it supplies its own
     background below, now --row-bg-aware) matches the Legs grid's own
     `.cand-headrow > span` rule, which never set a background at all
     for exactly this reason. */
  .byund-headrow > span:not(.byund-und) {
    background: var(--grid-header-bg);
  }
  /* Data cells — faint slate bottom border separates rows; tabular-nums
     so digit widths don't jitter on poll updates. (This comment used to
     claim Pulse's OWN pattern was to strip vertical borders entirely —
     the same stale belief the dashboard mini-grid comment had before
     Pulse itself was restored to show the whisper vertical hairline;
     see the vertical-divider rule just below, which fixes this grid to
     match.) */
  .byund-row > span {
    /* Left-inset SSOT (2026-11-25) — only the left component changes. */
    padding: 0 0.45rem 0 var(--grid-pad-left);
    /* Height SSOT (2026-10) — same height+line-height trick as the
       header above, pinned to --grid-row-height (app.css). */
    height: var(--grid-row-height);
    line-height: var(--grid-row-height);
    box-sizing: border-box;
    border-bottom: 1px solid var(--grid-cell-divider);
    color: var(--algo-slate);
    transition: background-color 0.1s;
  }
  /* Whisper vertical hairline (2026-09 UI-polish parity fix) — matches
     the ag-Grid SSOT (`app.css` `.ag-theme-algo .ag-cell`, same
     rgba(126,151,184,0.10) via the shared `--sep-color` token, NOT a
     new literal). The Snapshot grid is hand-rolled (`.byund-grid`), so
     it never inherited the ag-Grid rule automatically.
     Exclusions — cells whose OWN right edge is already decorated by a
     different mechanism (adding this border too would double that
     line), or the true last column / TOTAL row:
       - `.byund-und` (first column, underlying — already carries its
         own 0.40-alpha edge via an inline box-shadow on its own right
         edge, same "inset -1px = right-edge" mechanism verified below).
       - `.byund-chg-sep`: its OWN right edge (the boundary going into
         P.Close) is already decorated via `inset -1px 0 0 0` box-shadow
         (verified empirically — a NEGATIVE x-offset inset box-shadow
         paints the cell's RIGHT edge, same mechanism as `.byund-und`
         above) — adding a border-right here too would double that
         line. The LTP cell immediately before it has no such
         decoration on its own right edge, so it DOES get this divider.
       - `:last-child` (EV, the true last column), matching ag-Grid's
         `.ag-column-last` exclusion.
       - `.byund-row-total` (the whole TOTAL row) — matches ag-Grid's
         own `.ag-row.totals-row` border-right:0; that row already
         reads as a distinct amber stratum via its own background/
         border-top/-bottom, so a hairline on top would compete rather
         than recede. */
  .byund-row:not(.byund-row-total) > span:not(.byund-und):not(.byund-chg-sep):not(:last-child) {
    border-right: 1px solid var(--sep-color);
  }
  .byund-row > span.num {
    text-align: right;
    font-variant-numeric: tabular-nums;
  }
  .byund-headrow > span.num {
    text-align: right;
  }
  /* Alternating row background — matches ag-theme-algo .ag-row-odd.
     `.byund-und` excluded (2026-11-29 audit finding #4/#8 follow-up,
     found during the final sanity pass): this `background-color`-only
     declaration doesn't touch `background-image`, so it never visibly
     replaced `.byund-und`'s own gradient layers — but it DOES win the
     `background-color` longhand (higher specificity: this selector
     carries an extra `span` type token), silently swapping out the
     OPAQUE FLOOR those gradients sit on top of. Both gradient layers
     are themselves semi-transparent (10% slate identity tint + the
     row's own --row-bg), so losing the opaque floor underneath them
     reopens the exact scrolled-content bleed-through this cell's own
     composite exists to prevent — confirmed live via a direct
     before/after hover `getComputedStyle` probe. `.byund-und` owns its
     own full composite (including its own row-state-aware floor via
     `--row-bg`); this generic per-span rule must never also touch it. */
  .byund-row:nth-of-type(odd) > span:not(.byund-und) {
    background-color: var(--ag-odd-row-background-color, var(--grid-row-alt-bg));
  }
  /* Row hover — cyan tint, matching History hover rgba(34,211,238,0.05).
     `.byund-und` excluded — same reason as the odd-stripe rule above. */
  .byund-row:hover > span:not(.byund-und) {
    background-color: rgba(34,211,238,0.05) !important;
  }
  /* Flat neutral tint (2026-09-30 consistency pass) — was
     `acctColor(underlying) + '1a'`, running a SYMBOL string through
     the function meant to assign per-ACCOUNT colours. That let an
     underlying coincidentally land on the exact same hue as some
     operator account, implying a meaning ("this is account X") that
     wasn't there. No dedicated per-symbol palette exists elsewhere in
     this codebase (checked OptionsPayoff.svelte, pulseColumns.js —
     neither colours chips by symbol), and at 10% alpha on a navy
     background a hash palette would leave too few distinguishable
     hues to be worth the collision-avoidance complexity. Reuses the
     same neutral slate-blue tint (`--sep-color`'s rgb triplet) already
     used for "informational, not alarming" chips elsewhere in this
     file (see `.cand-hidden-hint` above) — a flat tint that can never
     alias with the account/direction/action colour spaces. `.byund-row-total`'s
     own `!important` background wins for the TOTAL row's same-class cell. */
  .byund-und {
    font-weight: 700;
    color: var(--c-action);
    letter-spacing: 0.02em;
    font-variant-numeric: tabular-nums;
    /* Opaque, row-tint-aware composite (2026-11-28 original fix;
       REWRITTEN 2026-11-29, audit finding #4) — the original fix
       composited this cell's own 10%-slate identity tint against a
       flat `#1d2a44` via `color-mix`, which made ODD-stripe and HOVER
       states need their OWN separate, hand-duplicated override rules
       (now deleted) to stay opaque — exactly the "retyping its own
       literals instead of sharing the mechanism" the Legs grid's
       `.cand-sym-acct` had already moved away from. Same shape as that
       rule now: identity tint (top), this row's own real `--row-bg`
       (middle, set above for header/default/odd/hover — and for TOTAL,
       by the shared `.byund-row-total > span` rule further below),
       opaque floor (bottom, non-negotiable). The TOTAL row's own cell
       is still unaffected in practice — `.byund-row-total > span`'s
       `!important` amber background wins regardless of what this rule
       resolves to. */
    background:
      linear-gradient(rgba(126, 151, 184, 0.10), rgba(126, 151, 184, 0.10)),
      linear-gradient(var(--row-bg, transparent), var(--row-bg, transparent)),
      var(--grid-pin-bg-base, #1d2a44);
    /* Right-edge divider now comes from the shared `.grid-pin-divider`
       utility class (app.css, `--grid-pin-divider`) applied in markup —
       2026-11-28, pinned-identity-column fix — replacing this cell's
       previous bespoke 0.40-alpha slate box-shadow so the Snapshot
       grid's pinned-column boundary matches the Legs grid's and
       MarketPulse's ag-Grid pinned-column divider exactly, instead of
       three independently-chosen values for the same visual concept. */
  }
  .byund-row > .cell-pos { color: var(--c-long); }
  .byund-row > .cell-neg { color: var(--c-short); }
  .byund-row > .cell-flat { color: var(--c-muted); }
  /* A3 (2026-09 audit) — same root cause + fix as MarketPulse's
     .cell-muted (a stale rgba(200,216,240,α) literal from the OLD
     pre-whitening --algo-slate value); folded into the same named-token
     sweep since this is also numeric text in a .cell-muted role. This
     dims the by-underlying row from its old 0.65 alpha to the shared
     token's 0.55 — a deliberate, minor visual tightening for
     consistency across both .cell-muted surfaces (report item, not
     independently significant). */
  .byund-row > .cell-muted { color: var(--algo-slate-muted); }

  /* Tick-flash animation (2026-10-19 consolidation) — this page used to
     declare its OWN scoped `tf-pulse-up`/`tf-pulse-down` keyframes, a
     `.byund-row > .tf-up` / `.tf-down` rule pair, and a `.tf-cell` +
     `.tf-up` / `.tf-down` combined-selector rule pair here, all at a
     stronger 0.22 alpha than the global `.tf-up`/`.tf-down` (0.13) —
     so the Snapshot grid and Legs' underlying-anchor row flashed visibly
     harder than the real leg rows sitting right next to them (which fell
     through to the global rule). Deleted: the global `.tf-up`/`.tf-down`
     in app.css is now ALSO 0.22 (one alpha everywhere), and the fullscreen
     boost (`-fs` variant, 0.42) is now a global `.fs-card-on .tf-up/.tf-down`
     rule there too. The markup here is UNCHANGED — every cell still carries
     `tf-cell`/`tf-up`/`tf-down` (from `flash.classOf(...)`) and now falls
     through to app.css's global rule, which doesn't require the `tf-cell`
     marker class at all. See app.css's own comment above `.tf-up`/`.tf-down`
     for the `-webkit-text-fill-color` text-pulse mechanism. */
  /* byund TOTAL > span: amber background/border/color/font-weight from shared
     .cand-row.cand-row-total, .byund-row-total > span rule above.
     Padding inherited from .byund-row > span. Direction tints below. */
  .byund-row-total > .cell-pos  { color: var(--algo-green) !important; }
  .byund-row-total > .cell-neg  { color: var(--algo-red) !important; }
  .byund-row-total > .cell-flat { color: var(--algo-slate) !important; }
  /* Label-text color parity with the Legs grid's .cand-total-label
     (2026-11-22 fix). This span used to carry an inline
     `style="color: inherit"` that the regular (non-total) byund row's
     equivalent cell never had — nothing else in this file sets `color`
     on the row container, so it fell through to the page's default text
     color instead of the intended amber `--c-action` every other TOTAL
     label already uses. Removing the inline override let `.byund-und`'s
     own `color: var(--c-action)` apply again; this rule only bumps
     font-weight to 800 to match `.cand-total-label` exactly. */
  /* TOTAL row's own label cell carried no right-edge divider (2026-11-26
     fix, SUPERSEDED 2026-11-29 audit finding #8) — the `box-shadow:
     none` override below used to cancel a bespoke inline box-shadow
     `.byund-und` declared directly; that bespoke declaration was
     already replaced by the shared `grid-pin-divider` utility class
     (2026-11-28 pinned-identity-column fix) applied via markup, so
     this override was by then cancelling a CLASS the TOTAL label span
     didn't even carry yet — inert, not doing the thing its own
     comment described. Audit finding #8 restores genuine parity with
     the Legs grid's own TOTAL row (whose last pinned column, Account,
     carries `grid-pin-divider` unconditionally — the amber stratum's
     top/bottom border and the pinned-column divider are two separate,
     coexisting visual concerns there, not a substitute pairing) by
     giving the label span the class in markup and removing this
     now-pointless override. */
  .byund-und-total { font-weight: 800; }
  /* Empty-state centering (2026-11-30, same fix as `.cand-empty` above —
     see that rule's own comment for the full mechanism). `.byund-grid`
     now sizes itself intrinsically (`width: max-content`, see below),
     so with no row data to size its tracks off of, this placeholder's
     own content width ("No positions or holdings in the book.") would
     otherwise set the grid's intrinsic width instead, same bug class.
     Pinning this item's width to `--byund-vw` (the scroll viewport's own
     real, unscrolled box — `bind:clientWidth` on `.byund-scroll`, set
     above) stops it contributing content width to track sizing; `position:
     sticky; left: 0` keeps it pinned to the visible left edge. */
  .byund-empty {
    grid-column: 1 / -1;
    padding: 0.85rem 0.7rem;
    font-family: monospace;
    font-size: var(--fs-md);
    color: var(--c-muted);
    font-style: italic;
    width: var(--byund-vw, 100%);
    min-width: 0;
    box-sizing: border-box;
    position: sticky;
    left: 0;
  }

  /* Fullscreen fill — Legs grid (2026-10-02 fix). A stale
     `:global(.fs-card-on) .cand-scroll { max-height: calc(100vh -
     28rem) !important; }` override used to live here, predating the
     shared `.fs-content-fill` mechanism in app.css — it silently
     capped `.cand-scroll` at ~452px in a 900px-tall viewport, leaving
     a large dead gap between the TOTAL row and the bottom of the
     fullscreen card. Removed.

     `.fs-content-fill`'s calc(100vh - 4rem - var(--fs-chrome-h))
     still needs a --fs-chrome-h guess (set inline on `.cand-scroll`)
     that can't correctly account for this card's two CONDITIONALLY
     rendered chrome rows above it (`.cand-hidden-hint`,
     `.cand-draft-payoff-bar`) — a single hardcoded rem value can't be
     right for every combination of the two. Fixed with the same flex
     idiom the >=1180px side-by-side rule below already uses to size
     `.cand-scroll` against the Payoff card's height: make the
     fullscreen card a flex column and let `.cand-scroll` claim the
     remaining space via `flex: 1 1 0`. A definite flex-basis makes
     the flex-computed size win over the `height` property entirely,
     so the `--fs-chrome-h` guess and `.fs-content-fill`'s calc become
     inert (harmless, just unused) — correct no matter which chrome
     rows are present, with no measurement code needed. */
  :global(.opt-legs-card.fs-card-on) {
    display: flex;
    flex-direction: column;
    min-height: 0;
  }
  :global(.opt-legs-card.fs-card-on) .cand-scroll {
    flex: 1 1 0;
    min-height: 0;
    max-height: none;
  }
  /* `.cand-grid` itself still only grows to its own content's natural
     height inside that now-correctly-tall `.cand-scroll` — a short
     leg list leaves the TOTAL row stranded right under the last leg
     row, with the same dead-gap visual bug one box further in. Pin
     TOTAL to the bottom (ag-Grid "pinned bottom row" idiom) via a
     3-row template: header (auto) / body (1fr) / TOTAL (auto), using
     the `.cand-body-rows` wrapper (markup above) as the single grid
     item occupying the `1fr` track. `min-height: 100%` only ever adds
     a FLOOR — when there are enough rows to already exceed the
     available height, the body row naturally grows past its `1fr`
     fair share exactly as it did before this rule existed, so the
     real-overflow scroll case (and the sticky header/TOTAL pinning
     that already handles it) is unaffected. `align-content: start`
     on the body wrapper keeps every row at its natural height instead
     of CSS Grid's default `stretch` inflating them to fill the `1fr`
     track — confirmed live with a 1-leg underlying (rows stayed their
     normal height; only the free space below the last leg row grew). */
  :global(.opt-legs-card.fs-card-on) .cand-grid {
    min-height: 100%;
    grid-template-rows: auto 1fr auto;
  }
  :global(.opt-legs-card.fs-card-on) .cand-body-rows {
    align-content: start;
  }

  /* Chrome delegated to .algo-grid-chrome class on the element.
     Single-line header/grid boundary (2026-10, operator: "I want the
     header bottom border and grid top border look like a single
     border line. Gap should be removed everywhere") — same fix as
     .byund-scroll above: drops the gap AND .algo-grid-chrome's own
     top border so the CardHeader directly above becomes the sole
     line at this seam. */
  .cand-scroll {
    overflow-x: auto;
    overflow-y: auto;
    max-height: 22rem;
    margin-top: 0;
    border-top: none;
    /* 2026-11-29 audit finding #7 — d7baec414 (below) removed THIS
       element's own unconditional `scrollbar-color`/`-width`
       declaration, reasoning that the browser default (`auto`) would
       then apply. It does not: the root `(algo)/+layout.svelte` sets
       `scrollbar-color`/`-width: thin` on `:global(.algo-content *)`,
       which matches `.cand-scroll` directly (not merely through
       inheritance) — removing a declaration that was never shadowing
       that ambient rule changes nothing. A live computed-style check
       confirmed this element still resolved `thin`/non-auto after that
       fix, reopening the exact Chromium
       overlay-scrollbar-substitution risk the fix believed it closed.
       This selector is scoped (compiles with this component's own
       hash class appended, 2 class-selector tokens) — already higher
       specificity than the layout's single-class `:global(...)` rule
       regardless of load order, confirmed by the same live check
       reading `auto` once this is added. */
    scrollbar-color: auto;
    scrollbar-width: auto;
  }
  /* Scrollbar styling — operator: "add scroll bars so that newly
     added columns get the space required in legs". Bumped from
     6 px to 10 px so the horizontal track reads as a clear
     affordance ("there's more grid off-screen") instead of a
     hairline that's easy to miss.
     Fix (2026-11-28, operator-reported + screenshot-confirmed: the
     horizontal scrollbar rendered DIRECTLY ON TOP of a row's text,
     with the row's own symbol/value cells visible on both sides of
     the thumb) — root cause confirmed via direct measurement:
     declaring the standards-track `scrollbar-color`/`scrollbar-width`
     properties on THIS element made Chromium ignore the
     `::-webkit-scrollbar` pseudo-element rules below and substitute
     its own native scrollbar instead. Measured directly against this
     exact element: with `scrollbar-color` declared, the real reserved
     gutter was 15px (Chromium's own built-in default), not the 10px
     our pseudo-elements ask for; removing only `scrollbar-color`
     (confirmed via a live `getComputedStyle`/offsetWidth-clientWidth
     probe) restored the pseudo-element's 10px. On a platform/browser
     where that native substitute is a zero-gutter OVERLAY scrollbar
     (macOS Chrome/Safari with "Show scroll bars: Automatically based
     on mouse or trackpad" and a trackpad present — the operator's own
     environment, and the themed amber/gold pill look in their
     screenshot is consistent with scrollbar-color still tinting that
     native overlay), the substitute reserves NO space at all and
     paints its thumb straight over whatever row happens to sit at
     that pixel band — exactly the reported defect. `::-webkit-
     scrollbar` ALWAYS reserves real layout space for its own thumb/
     track and is never silently swapped for a platform default, so
     restricting to that path closes the gap. The standards-track
     properties are kept ONLY inside `@supports not
     selector(::-webkit-scrollbar)` — i.e. for a browser (Firefox) that
     has no pseudo-element path at all and so cannot hit this bypass;
     every browser that DOES support `::-webkit-scrollbar` (Chromium,
     WebKit/Safari) now gets ONLY the pseudo-element rules, which this
     project's own live measurement confirms are honored (and reserve
     real space) once `scrollbar-color`/`scrollbar-width` are absent.
     CORRECTION (2026-11-29, audit finding #7): "once scrollbar-color/
     scrollbar-width are absent" was never actually true for THIS
     element in Chromium — `(algo)/+layout.svelte`'s `:global(.algo-
     content *)` sets both unconditionally on every descendant,
     `.cand-scroll` included, so removing this element's OWN
     declaration (this commit) just exposed that ambient one
     underneath, confirmed by a live `getComputedStyle` probe reading
     `thin`/non-`auto` AFTER this fix shipped. The base `.cand-scroll`
     rule above now carries an explicit, unconditional `scrollbar-
     color: auto; scrollbar-width: auto;` to actually neutralize that
     ambient rule in Chromium/WebKit (Firefox still gets its own
     colored-thin override from the `@supports` block below, which
     wins there on source-order at equal specificity) — that is the
     change that actually closes this gap; this comment's own history
     is kept for the record. */
  @supports not selector(::-webkit-scrollbar) {
    .cand-scroll {
      scrollbar-width: auto;
      scrollbar-color: var(--algo-amber-border) rgba(15, 25, 45, 0.6);
    }
  }
  .cand-scroll::-webkit-scrollbar { height: 10px; width: 10px; }
  /* Operator (2026-12-02): "the horizontal scroll bar width can be lower
     on mobile consistently", followed up same day with "the vertical
     scrollbar width should be in sync with horizontal scroll bar" —
     `.cand-scroll` scrolls both directions (`overflow-y: auto` above),
     so both dimensions now match at 4px on mobile. Same value as
     `.byund-scroll` above, the admin-shell ambient rule
     ((algo)/+layout.svelte) and `.ag-theme-ramboq`'s horizontal
     spacers (app.css) at this same breakpoint. */
  @media (max-width: 640px) {
    .cand-scroll::-webkit-scrollbar { height: 4px; width: 4px; }
  }
  .cand-scroll::-webkit-scrollbar-track {
    background: rgba(15, 25, 45, 0.6);
    border-radius: 4px;
  }
  .cand-scroll::-webkit-scrollbar-thumb {
    background: var(--algo-amber-border);
    border-radius: 4px;
  }
  .cand-scroll::-webkit-scrollbar-thumb:hover {
    background: var(--algo-amber-85);
  }
  /* .legs-header-row/.legs-header retired — this card's chrome now
     renders via <CardHeader>, with a plain `title="Positions"`
     (replacing the underlying-chip prefix, so this card gets the
     standard border-left+padding label decoration every other header
     has, instead of a bespoke chip) and the Legs/Paired/Exp Close view
     picker in `middle` (see the card markup above). .legs-underlying-chip
     and .legs-header-sep (a manual divider span, removed separately) are
     both fully retired now — no remaining markup user. */

  /* Legs/Expiry AlgoTabs (2-option: Legs/Exp close) retired 2026-11 —
     replaced by the 3-option Legs/Paired/Exp Close `<Select>` dropdown
     (`.cand-view-select`, markup above). All `.legs-tab*` CSS was
     already retired when AlgoTabs itself was adopted (2026-10); its
     decoration lived entirely in `.algo-tab` (app.css), none of it
     page-local, so there is nothing further to remove here beyond the
     markup change itself. */
  /* 11rem "ideal" width so the dropdown trigger doesn't stretch across
     the whole CardHeader `.ch-middle` zone (that zone is `flex:1 1 0`,
     and Select's own trigger is `width:100%` by design, for its OTHER
     usage as a page-level picker-bar field that's SUPPOSED to fill its
     column) — but `flex: 0 1 11rem` + `min-width` (not `flex: 0 0
     auto`) so it can still SHRINK below 11rem on a narrow mobile
     header. Measured live at the project's own 360px mobile-portrait
     viewport (`playwright.config.js`): the Legs card's `.ch-middle`
     resolves to only ~170px there (title + 4 button-group icons eat
     the rest), 6px narrower than a rigid 11rem trigger — a rigid width
     either clipped the caret (the only visual cue this is a dropdown)
     or forced `.ch-middle`'s own `scroll-x` fallback to kick in for a
     control that should just fit. `min-width` stops it from shrinking
     to the point the "Exp Close (N)" label becomes unreadable;
     `.rbq-select-label`'s own `overflow:hidden; text-overflow:ellipsis;
     white-space:nowrap` (Select.svelte) ellipsizes the label text
     first, and the caret span is `flex:0 0 auto` so it never gets
     squeezed out. */
  .cand-view-select {
    flex: 0 1 7.7rem;
    min-width: 4.5rem;
  }
  /* Operator (2026-12-02): "the dropdown field background color is not
     similar to automation dropdown background... keep similar elements
     to similar colors, design using common css as much as possible" —
     this picker was rendering Select.svelte's bare default trigger
     background (the navy gradient), while automation's `.aw-kind-select`
     uses the lighter `--select-trigger-fill-dark` token so its control
     reads as a distinct "button" against its own card. Same shared
     token here, so both dropdowns match exactly. */
  .cand-view-select :global(.rbq-select-trigger) {
    background: var(--select-trigger-fill-dark);
  }

  /* Expiry tab band tints, expiry-band-header, expiry-id-chip, and
     all cand-row variant styles moved to CandidateLegRow.svelte. */

  /* Parent grid — defines column tracks once. Children (`.cand-headrow`
     and each `.cand-row`) consume the same tracks via `subgrid` so
     headers + data cells line up precisely.
     Column order (cluster rule, May 2026): checkbox · Symbol ·
     Expiry · Account · Qty · LTP · Prev · Avg · P&L · IV · Δ · Γ ·
     Θ · 𝒱. The LTP → Prev → Avg → P&L block stays contiguous (the
     codebase-wide adjacency rule); Greeks trail at the end so they
     don't break the price-action cluster.

     Track sizing — split into two policies:
       • Symbol + Account: `minmax(max-content, Nfr)`. Min stays at
         the widest cell so the F&O ticker + account code never
         truncate. These are the identifying columns; the operator
         needs to read them in full.
       • Numeric (qty / pnl / cost / ltp / iv / delta / theta / vega):
         `minmax(34px, 1fr)`. The 34 px floor is ~half the natural
         max-content for a typical numeric cell (≈ 60-70 px), per the
         operator's "halve the min width of every numeric column"
         request — lets the grid fit narrower containers without
         spawning a horizontal scrollbar. Numerics that don't fit at
         34 px ellipsis-truncate (cell-level rule below); the row's
         `title` attribute carries the full value for hover lookup.
     `min-width: max-content` removed: the grid's intrinsic minimum
     is now driven by Symbol + Account alone, not the sum of every
     column's max-content. */
  /* Alternating row backgrounds for legs grid — stripe class is passed
     from the {#each} index so band-header elements (also grid children)
     do not consume nth-child positions and corrupt the pattern.
     Two-layer opaque composite (2026-11-29 follow-up to the anchor-row
     fix below, operator bug report on that row's own cell-color
     mismatch): `.cand-scroll`/`.opt-legs-card`'s ambient background is a
     top-to-bottom GRADIENT (`rgb(39,53,82)` at the top → `rgb(29,42,68)`
     at the bottom), not the flat navy the pinned-cell `.grid-pin-bg`
     composite assumes. A plain `background-color` here (no opaque
     floor) let every row's NON-pinned cells (transparent spans) show
     through to whatever the gradient resolves to AT THAT ROW'S OWN
     vertical position, while its PINNED cells (checkbox/Symbol/Account
     — `.grid-pin-bg`) always composited against the flat `#1d2a44`
     floor regardless of position — a real, visible color mismatch
     within a single row for any row near the top of the grid, same
     defect class the anchor row below was reported for. Mirrors
     `.cand-headrow`'s and `.cand-row-total`'s own already-established
     `linear-gradient(<tint>,<tint>), #1d2a44` composite (see either
     rule's own comment for that precedent) rather than inventing a
     second formula — now every row type in this grid uses the ONE
     shared two-layer-opaque pattern. */
  :global(.cand-row.row-tint-odd):not(:global(.cand-row-total)) {
    background:
      linear-gradient(var(--row-tint-odd-bg), var(--row-tint-odd-bg)),
      var(--grid-pin-bg-base, #1d2a44);
    --row-bg: var(--row-tint-odd-bg);
  }
  :global(.cand-row.row-tint-even):not(:global(.cand-row-total)) {
    background: var(--grid-pin-bg-base, #1d2a44);
    --row-bg: transparent;
  }

  .cand-grid {
    display: grid;
    /* Operator: "lots of white space as columns are getting more
       space than required". Switched every track from `minmax(floor,
       1fr)` to `minmax(floor, max-content)` so columns only consume
       what their widest cell actually needs — no stretching to fill
       the card's remaining width. `.cand-scroll` carries the
       horizontal scrollbar when total column widths overflow the
       card. */
    /* 2026-12-01 width-fill fix (operator-reported on the sibling
       Snapshot grid, applied here too for consistency — see
       `.byund-grid`'s own comment above for the full mechanism).
       CORRECTION, same day (audit finding) — the fix as first shipped
       here used `minmax(floor-px, 1fr)` instead of `.byund-grid`'s own
       `minmax(max-content, 1fr)`. With a bare px floor, every numeric
       track gets an EQUAL fr-share once the container nears the grid's
       natural max-content width, regardless of how wide its own content
       actually is — a wide money column (prev close, avg, pnl, theta)
       could get LESS than its content needs while a narrow one (iv,
       delta) got slack it didn't need, clipping or overlapping the wide
       column's text. `minmax(max-content, 1fr)` fixes this the same way
       it fixes `.byund-grid`: each track's floor is its OWN content
       width, so no column can ever be squeezed below what it needs, and
       a wide viewport's leftover space still shares out via `1fr`
       exactly as before. Checkbox, pos-state, symbol and account are
       deliberately UNCHANGED (`max-content`, no `1fr`): checkbox/pos-
       state are small fixed UI elements that make no sense to stretch,
       and symbol/account are pinned-left sticky columns whose width is
       measured once via `bind:clientWidth` (`_pinSymbolHeaderW`, see the
       pinned-columns comment below) — letting those two grow with the
       viewport would make the sticky pin math track a moving target. */
    /* Expiry column REMOVED — the hyphenated symbol (e.g.
       NIFTY-26JUN-22000-CE) already encodes the expiry month inline
       via formatSymbol(). Operator no longer needs a separate column;
       saves ~58 px of horizontal real estate per row. */
    grid-template-columns:
      minmax(28px, max-content)            /* checkbox — fixed-ish width so
                                               justify-self:center (CandidateLegRow.svelte)
                                               has real room to center within; `auto` sized
                                               to the checkbox's own content, leaving it
                                               flush against the card's left edge instead
                                               of visually centered (operator: "each
                                               checkbox data row should be centered
                                               vertically and horizontally in legs") */
      28px                                 /* pos state (GTT / paired / orphan) — the
                                               state badge button itself is clickable
                                               (opens the pin/unpin picker, which also
                                               carries the "what does this mean" text —
                                               no separate "i" trigger) */
      minmax(max-content, max-content)     /* symbol (hyphenated, carries expiry) — pinned, never stretches */
      minmax(max-content, max-content)     /* account — relocated here 2026-11-28
                                               (operator: "add account column right
                                               after symbol, pin symbol + account
                                               like pulse's fixed columns"); was the
                                               17th track, after extrinsic. See
                                               `_pinLeftSymbol`/`_pinLeftAccount`
                                               above for the sticky-left math this
                                               move enables. Pinned, never stretches. */
      minmax(max-content, 1fr)            /* ltp */
      minmax(max-content, 1fr)            /* chg % */
      minmax(max-content, 1fr)            /* lots */
      minmax(max-content, 1fr)            /* model price (2026-12-03) — frozen-vol
                                              Black-Scholes/Black-76 reprice, raw
                                              per-leg fair value */
      minmax(max-content, 1fr)            /* qty */
      minmax(max-content, 1fr)            /* O/N qty - overnight carry */
      minmax(max-content, 1fr)            /* avg (cost basis) */
      minmax(max-content, 1fr)            /* prev close */
      minmax(max-content, 1fr)            /* day pnl - today */
      minmax(max-content, 1fr)            /* pnl - cumulative */
      minmax(max-content, 1fr)            /* pnl % - lifetime P&L as % of cost basis */
      minmax(max-content, 1fr)            /* exp pnl @ current spot */
      minmax(max-content, 1fr)            /* extrinsic (time value in P&L terms) —
                                              swapped before capt % (2026-12-03), to
                                              match MarketPulse's own column order */
      minmax(max-content, 1fr)            /* capt % - pnl as % of exp pnl */
      minmax(max-content, 1fr)            /* iv */
      minmax(max-content, 1fr)            /* delta */
      minmax(max-content, 1fr)            /* gamma */
      minmax(max-content, 1fr)            /* theta */
      minmax(max-content, 1fr)            /* vega */
      minmax(max-content, 1fr);           /* ev */
    column-gap: 0.35rem;
    width: 100%;
    min-width: max-content;
  }
  /* St-column track removed entirely on the unpaired 'legs' view — see
     `legsTab === 'legs'` guards on `.cand-state-hdr`/`.cand-state-cell`
     above. Byte-identical to `.cand-grid` above MINUS the 28px pos-state
     track — every other track keeps its exact sizing, so columns reflow
     left by one slot with no leftover gap. KEEP THIS LIST IN SYNC with
     `.cand-grid` above (one comment line removed, nothing else changed);
     the markup side of this pairing is guarded by a Playwright
     track-count assertion (derivatives_legs_paired_expclose_dropdown.spec.js). */
  .cand-grid.cand-grid-no-state {
    grid-template-columns:
      minmax(28px, max-content)            /* checkbox */
      minmax(max-content, max-content)     /* symbol (hyphenated, carries expiry) */
      minmax(max-content, max-content)     /* account — relocated here 2026-11-28,
                                               same move as `.cand-grid` above; KEEP
                                               IN SYNC with it (St track dropped,
                                               every other track unchanged). */
      minmax(max-content, 1fr)            /* ltp */
      minmax(max-content, 1fr)            /* chg % */
      minmax(max-content, 1fr)            /* lots */
      minmax(max-content, 1fr)            /* model price (2026-12-03) — see .cand-grid above */
      minmax(max-content, 1fr)            /* qty */
      minmax(max-content, 1fr)            /* O/N qty - overnight carry */
      minmax(max-content, 1fr)            /* avg (cost basis) */
      minmax(max-content, 1fr)            /* prev close */
      minmax(max-content, 1fr)            /* day pnl - today */
      minmax(max-content, 1fr)            /* pnl - cumulative */
      minmax(max-content, 1fr)            /* pnl % - lifetime P&L as % of cost basis */
      minmax(max-content, 1fr)            /* exp pnl @ current spot */
      minmax(max-content, 1fr)            /* extrinsic (time value in P&L terms) —
                                              swapped before capt % (2026-12-03), see
                                              .cand-grid above */
      minmax(max-content, 1fr)            /* capt % - pnl as % of exp pnl */
      minmax(max-content, 1fr)            /* iv */
      minmax(max-content, 1fr)            /* delta */
      minmax(max-content, 1fr)            /* gamma */
      minmax(max-content, 1fr)            /* theta */
      minmax(max-content, 1fr)            /* vega */
      minmax(max-content, 1fr);           /* ev */
  }

  /* Pinned identity columns — checkbox + St (when present) + Symbol +
     Account stay fixed while the numeric columns scroll horizontally
     underneath them (2026-11-28, operator: "pin symbol/account like
     pulse's fixed columns, off-white separator from the scrollable
     columns"). Replicates MarketPulse's ag-Grid pinned-left Symbol/St
     columns (`pulseColumns.js:mkSymColLeft/mkSymColRight`, both `pinned:
     'left'`, plus the dedicated St column, all `pinned: 'left'`) — this
     is a hand-rolled CSS-subgrid table, not ag-Grid, so `position:
     sticky` (not ag-Grid's true frozen-pane split) is the mechanism; both
     read as "fixed while the rest scrolls" to the operator.
     Checkbox and St are fixed 28px tracks, so their sticky `left` is a
     static literal. Symbol is deliberately content-width (`minmax(max-
     content, max-content)`, never a fixed px — the identifying column
     must never truncate), so its resolved width can't be known in CSS
     alone; `_pinSymbolHeaderW` (above, `bind:clientWidth` on the header's
     own Symbol cell) measures it live, and subgrid guarantees every row
     type (header/anchor/leg/TOTAL) resolves the IDENTICAL column width,
     so one measurement correctly positions Account for all of them.
     `--pin-left-symbol`/`--pin-left-account` are set on `.cand-scroll`
     itself (see that element's inline `style=` above) — CSS custom
     properties cascade through the real DOM regardless of Svelte
     component boundaries, so CandidateLegRow.svelte's own per-leg-row
     cells (a separate component, separate scoped `<style>`) read the
     same two variables with no prop needed.
     Off-white separator — replicates ag-Grid's own built-in pinned-
     column divider exactly: `.ag-cell.ag-cell-last-left-pinned { border-
     right: var(--ag-borders-critical) var(--ag-border-color); }`
     (ag-grid-community/styles/ag-grid.css) where `--ag-border-color:
     rgba(255,255,255,0.08)` is THIS app's own `.ag-theme-algo` value
     (app.css) — the exact "off-white" the operator asked to match, not a
     new invented color. Applied via `box-shadow: inset -1px 0 0 0 ...`
     (not `border-right`) to match this file's own existing convention
     for cell-edge decoration (`.cand-sym-acct`'s identical technique,
     CandidateLegRow.svelte) — an inset box-shadow doesn't add to the
     cell's own box-sizing width, so it can't perturb the lockstep
     subgrid track math the way a real border could.
     z-index lets the pinned cells paint over whatever numeric-column
     content scrolls underneath. CORRECTION, ROUND 1 (2026-11-28,
     operator bug report, screenshot-confirmed): an EARLIER version of
     this comment claimed a pinned cell's own default-transparent
     background was enough. The real, confirmed root cause was simpler:
     a transparent sticky cell lets whatever scrolls underneath it show
     through — reproduced in a static, settled frame, not only during an
     active scroll gesture. (A round-1 fix also added `isolation:
     isolate` and bumped z-index to 2, on a theory that compositing-
     layer promotion during active scrolling was the mechanism. Direct
     hit-testing during a real vertical scroll found no actual paint-
     order problem at z-index 1, and `position: sticky` combined with a
     non-`auto` z-index already creates its own stacking context on its
     own — `isolation: isolate` was inert. Both reverted; z-index is 1.)
     CORRECTION, ROUND 2, same day (operator follow-up bug report): the
     round-1 fix gave every pinned cell a single HARDCODED opaque
     colour, which fixed the transparency but ignored which row it was
     actually in — a header cell showed flat navy instead of this file's
     OWN header gradient (`--grid-header-bg`), an odd-striped or
     hovered leg row's pinned cells stayed flat navy regardless of that
     row's real tint, and the TOTAL row's cells used `var(--algo-
     amber-22)` ALONE — itself only 22% opaque on its own, so TOTAL's
     own scrolled numbers still partly showed through. Fixed, unified,
     ONE mechanism for every row type (header/anchor/leg/TOTAL — this
     is also the "one shared pattern, not per-column copies" the
     operator asked for): every row-state selector sets ONE shared
     `--row-bg` custom property to whatever its OWN real background
     already is (`.cand-headrow` → `--grid-header-bg`; `.cand-row.row-
     tint-odd`/`-even` → the stripe colour; `.cand-row:hover` → the cyan
     tint; `.cand-row.cand-row-total` → `--algo-amber-22`; `.cand-row-
     underlying-anchor` → `--c-underlying-bg`; see each selector's own
     rule for its `--row-bg` line), and EVERY pinned cell reads
     `var(--row-bg, transparent)` as the top layer of a two-layer
     composite over the opaque navy floor — never a hardcoded colour of
     its own.
     CORRECTION, ROUND 3, same day (operator reinforcement: "ALL grids
     in this app should use the SAME shared code... if the Legs grid
     currently has its OWN z-index value separate from what those shared
     classes define, that's exactly the drift being flagged"). Rounds 1
     and 2 above fixed the VALUES but still DUPLICATED the mechanism —
     `position`/`z-index`/`background` were declared again here, in this
     file's own CSS, instead of being read from the shared
     `.grid-pin-sticky`/`.grid-pin-bg` classes (app.css) the Snapshot
     grid already used via markup. Now every one of these 12 cells
     carries `grid-pin-sticky grid-pin-bg` (+ `grid-pin-divider` on
     Account, the genuinely last pinned column) directly in its markup,
     and this file supplies ONLY what's genuinely per-cell-type: which
     `--pin-left` offset each cell needs, and Symbol's own distinct
     (non-off-white) right-edge divider, below — position, z-index and
     the opaque-composite background formula now live in exactly one
     place (app.css), used by every grid with zero per-grid override. A
     future row-state addition that sets a real background but forgets
     to also set `--row-bg` still fails safe to plain navy (visibly
     flat, easy to notice), not a silent drift. */
  .cand-headrow > .cand-pin-cb,
  .cand-row-underlying-anchor > .cand-anchor-checkbox-cell,
  .cand-row-total > .cand-pin-cb {
    --pin-left: 0px;
  }
  /* Header checkbox wrapper — flex-centers the nested <input> (2026-11-29
     pinned-column fix). Mirrors `.cand-anchor-checkbox-cell` below
     exactly, the same wrapper-cell pattern for the identical column;
     `.cand-headrow > span` (further below) only supplies padding, no
     flex, so this cell needs its own display:flex. */
  .cand-headrow > .cand-pin-cb {
    display: flex;
    align-items: center;
    justify-content: center;
  }
  .cand-headrow > .cand-state-hdr,
  .cand-row-underlying-anchor > .cand-state-cell,
  .cand-row-total > .cand-pin-state {
    --pin-left: 28px;
  }
  .cand-headrow > .cand-sym-acct,
  .cand-row-underlying-anchor > .cand-anchor-label,
  .cand-row-total > .cand-total-label {
    --pin-left: var(--pin-left-symbol, 28px);
    /* Right-edge divider, matching CandidateLegRow.svelte's own
       `.cand-sym-acct` box-shadow (same rgba, same inset technique) —
       these three row types live in +page.svelte's own template, so
       that component-scoped rule can't reach them; this is the matching
       rule for this component's own instances. Deliberately NOT the
       shared `.grid-pin-divider` class/token — that's the off-white
       divider reserved for the genuinely LAST pinned column (Account,
       immediately below); Symbol sits one column before it and needs
       its own, visually distinct boundary. */
    box-shadow: inset -1px 0 0 0 rgba(126,151,184,0.40);
  }
  .cand-headrow > .cand-acct-cell,
  .cand-row-underlying-anchor > .cand-acct-cell,
  .cand-row-total > .cand-acct-cell {
    --pin-left: var(--pin-left-account, 56px);
  }
  /* Body wrapper (markup: see `.cand-body-rows` div above, between
     `.cand-headrow` and `.cand-row-total`) — a grid item of `.cand-grid`
     that subgrids the SAME column tracks so leg rows + the empty-state
     placeholder keep pixel-identical column alignment with the header
     and TOTAL row, one nesting level deeper. Unconditional (not scoped
     to fullscreen) — non-fullscreen sizing is unaffected since this
     collapses to a single auto-sized row like the flat list did before
     the wrapper existed. See the `:global(.opt-legs-card.fs-card-on)
     .cand-grid` override below for the fullscreen-only row-track split
     that actually uses this wrapper to pin TOTAL to the bottom. */
  .cand-body-rows {
    display: grid;
    grid-template-columns: subgrid;
    grid-column: 1 / -1;
  }
  /* Amber TOTAL stratum — single rule drives both Snapshot (byund-row-total > span)
     and Legs/ExpClose (cand-row-total container). The Legs TOTAL row uses a subgrid
     container that spans grid-column:1/-1, covering column-gap areas, so the amber
     lives on the container (not > span) to avoid dark column-gap gaps. */
  .cand-row.cand-row-total,
  .byund-row-total > span {
    background:
      linear-gradient(var(--algo-amber-22), var(--algo-amber-22)),
      var(--grid-pin-bg-base, #1d2a44) !important;
    /* Read by every pinned TOTAL-row identity cell below so its own
       background composite matches the REAL (already two-layer-opaque)
       amber stratum here, instead of a flat `var(--algo-amber-22)` on
       its own (which was itself only 22% opaque, doubling the amber
       tint over this already-opaque background and still not blocking
       scrolled content on its own — 2026-11-28 operator bug report). */
    --row-bg: var(--algo-amber-22);
    border-top: 2px solid var(--algo-amber-70);
    border-bottom: 1px solid var(--algo-amber-55);
    color: var(--c-action);
    font-weight: 700;
  }
  /* Legs TOTAL row — layout + positioning only (amber comes from shared rule above).
     Height SSOT fix (2026-11-22, operator: "derivatives positions and snapshot
     height and color of the text total different, make them consistent") — this
     row's markup carries `class="cand-row cand-row-total"`, which LOOKS like it
     reuses the real leg row's `.cand-row` height treatment
     (CandidateLegRow.svelte: `min-height: var(--grid-row-height); align-items:
     stretch;`), but it doesn't: that rule is Svelte-scoped to
     CandidateLegRow.svelte, and this div lives in +page.svelte, a different
     component — cross-component class reuse with no `:global()` has zero
     effect. This local rule was the ONLY one actually governing this element,
     and it had no height/min-height at all — just ad-hoc padding, unlike every
     other row in both grids (`.cand-headrow`, `.cand-row`, `.byund-headrow`,
     `.byund-row`, `.byund-row-total`), all of which pin to `--grid-row-height`.
     Now mirrors `.cand-row`'s own mechanism exactly (min-height + stretch),
     since that's the class this row was always meant to match. */
  .cand-row.cand-row-total {
    display: grid;
    grid-template-columns: subgrid;
    grid-column: 1 / -1;
    position: sticky;
    bottom: 0;
    z-index: 2;
    cursor: default;
    min-height: var(--grid-row-height);
    box-sizing: border-box;
    align-items: stretch;
  }
  /* Legs TOTAL row cell typography — font + padding + overflow on each span.
     Background/border live on the container (shared rule above). Vertical
     padding removed (was 0.32rem, part of the height bug above) — the
     container's `align-items: stretch` + `min-height` now own the row's
     height, matching `.cand-row > span`'s own 0-vertical-padding + flex-center
     convention for a stretched grid cell. */
  .cand-row.cand-row-total > span {
    /* Left-inset SSOT (2026-11-25) — this TOTAL row had its own
       independent 0.45rem left padding, a third value inside the
       SAME Legs grid alongside the real leg rows' 4px and the
       header's now-matching 4px. Right padding (0.45rem) is
       unchanged — only left is unified. */
    padding: 0 0.45rem 0 var(--grid-pad-left);
    display: flex;
    align-items: center;
    /* Matches real leg rows' font (CandidateLegRow.svelte .cand-row:
       --fs-lg / monospace) — was --fs-sm / --font-numeric, visibly
       smaller than the leg rows above it (2026-10-19 fix). */
    font-size: var(--fs-lg);
    font-family: monospace;
    font-variant-numeric: tabular-nums;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .cand-row.cand-row-total > span.num {
    text-align: right;
    /* `display: flex` on the span above (added for the height fix) makes
       plain `text-align` inert — flex layout aligns its content via
       justify-content, not text-align. Real leg rows hit this identical
       trap and already carry both properties together
       (CandidateLegRow.svelte .cand-row > span.num) — same fix here. */
    justify-content: flex-end;
  }
  /* Direction tints — lighter green/red readable against amber. */
  .cand-row.cand-row-total > .cell-pos  { color: var(--algo-green) !important; }
  .cand-row.cand-row-total > .cell-neg  { color: var(--algo-red) !important; }
  .cand-row.cand-row-total > .cell-flat { color: var(--algo-slate) !important; }
  /* Unified TOTAL-row identity-cell text treatment (2026-11-28, operator
     follow-up bug report: "the TOTAL row's Symbol/Account cells ALSO
     show a different shade compared to each other"). The Account slot
     in TOTAL is always text-empty (no meaningful cross-account sum), so
     this had zero VISIBLE effect before — but the cell's OWN font-
     weight still resolved to the row's plain 700 instead of this
     800/amber/wider-letter-spacing emphasis, a real drift even though
     invisible today, and the whole point of unifying is that it can't
     silently reappear the moment that cell ever gets real text. Same
     rule, not two copies that happen to produce the same values. */
  .cand-total-label,
  .cand-row-total > .cand-acct-cell {
    color: var(--c-action);
    font-weight: 800;
    letter-spacing: 0.08em;
  }
  /* Underlying-anchor row (Legs grid) — display-only row showing the
     selected underlying's own spot even when it isn't a held position.
     Decorated to match MarketPulse's own Positions grid treatment for
     the identical row (2026-10-18 follow-up, operator: "the background
     color of gold in legs similar to positions gold... the right side
     vertical bar color should depend on the price movement... like the
     rest of rows in legs"): background is `--c-underlying-bg` — the
     SAME purple `.ag-row.row-und` token Positions already uses for this
     exact row (see app.css) — not the gray this row first shipped with.
     LTP/Chg% use the same `ltpDayClass()` green/red convention every
     real leg's LTP/Chg% cell uses. No hover/clickable cursor — this row
     carries no onclick/role, matching every other static-text cell on
     the page. Deliberately does NOT carry the shared `.cand-row` class
     — several existing tests/selectors use `.cand-row` to mean "a real,
     checkbox-bearing leg row" (e.g. `.cand-row.first()`); this row is
     neither (its checkbox is always-checked/disabled, never part of
     the enabled-leg set), and must never be the match for those.
     CORRECTION (2026-11-29, operator bug report — "the first row has
     gold cell and account cell have different colors compared to rest
     of the cells of the same row"): a flat `background-color` here let
     this row's non-pinned cells (LTP/Chg% and every blank numeric span
     — all transparent spans with no background of their own) show
     through to `.cand-scroll`/`.opt-legs-card`'s ambient top-to-bottom
     GRADIENT (`rgb(39,53,82)` at the top → `rgb(29,42,68)` at the
     bottom), while this row's PINNED cells (checkbox/Symbol/Account —
     `.grid-pin-bg`) always composite against the FLAT `#1d2a44` floor
     regardless of scroll position. The anchor row sits directly under
     the header — the single lightest point of that gradient — so the
     mismatch was most visible exactly where the operator saw it: the
     pinned Symbol ("GOLD") and Account cells read visibly darker than
     the rest of that same row. Fixed with the identical two-layer
     composite `.cand-headrow` and `.cand-row-total` already use for
     this exact reason (see either rule's own comment) — now every
     cell in this row, pinned or not, composites against the SAME
     opaque floor. `--row-bg` (read by the pinned cells' own
     `grid-pin-bg`) is unchanged. */
  .cand-row-underlying-anchor {
    display: grid;
    grid-template-columns: subgrid;
    grid-column: 1 / -1;
    background:
      linear-gradient(var(--c-underlying-bg), var(--c-underlying-bg)),
      var(--grid-pin-bg-base, #1d2a44);
    --row-bg: var(--c-underlying-bg);
    border-bottom: 1px solid var(--sep-color);
    cursor: default;
    /* Height parity with real leg rows (2026-10-18) — matches
       CandidateLegRow.svelte's `.cand-row` height SSOT exactly so the
       anchor row is the same height as every real leg row beneath it,
       not shorter or taller (2026-10-18 follow-up — a brief attempt at
       "shorter" was reverted per operator: just match, don't shrink).
       CORRECTION (2026-11-28, operator bug report — checkbox/cell
       alignment looked off between the anchor row and a real leg row):
       measured this row resolving to 31px while a real leg row
       (CandidateLegRow.svelte's `.cand-row`, same `min-height` token)
       resolved to exactly 26px, and switched this rule from
       `min-height` to a hard `height` to force the two to match.
       SUPERSEDED same commit (8230a46b5) — the 31px WAS this row's true
       content height, not a `min-height` floor/parity problem at all:
       its markup carried one extra orphan `<span class="num">` beyond
       the 22 column tracks `.cand-grid-no-state` defines, so CSS Grid
       auto-placement silently split this row's content across TWO
       implicit row tracks instead of one. Once that orphan span was
       removed (same commit), this row is back to exactly one row
       track of content, and `min-height` alone resolves it to the
       identical 26px a real leg row gets — verified live, same as
       `.cand-row`/`.cand-row-total` (both `min-height`) and this row
       now use. REVERTED to `min-height` (2026-11-29, audit finding
       #11) to match its siblings: a hard `height` is a ceiling, not
       just a floor, so it would silently CLIP this row's own content
       under browser zoom or a larger base font-size, where `.cand-row`/
       `.cand-row-total`'s `min-height` would simply grow instead. */
    min-height: var(--grid-row-height);
    box-sizing: border-box;
    align-items: stretch;
  }
  /* Clickable override (2026-12-03) — `cursor: pointer` only once the
     anchor has resolved a real tradable contract (`_anchorClickable`),
     matching `.cand-row`'s own pointer cursor; the inert/stub case
     above keeps `cursor: default`. */
  .cand-row-underlying-anchor.cand-anchor-clickable {
    cursor: pointer;
  }
  .cand-row-underlying-anchor > span {
    padding-top: 0.2rem;
    padding-bottom: 0.2rem;
    padding-left: 4px;
    padding-right: 4px;
    /* Matches real leg rows' font (CandidateLegRow.svelte .cand-row:
       --fs-lg / monospace) — was --fs-sm / --font-numeric, visibly
       smaller than the leg rows beneath it (2026-10-19 fix). */
    font-size: var(--fs-lg);
    font-family: monospace;
    font-variant-numeric: tabular-nums;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    /* Vertical centering (2026-10-18 follow-up, operator: "gold text is
       not vertically centered") — missing from this rule is why: the
       row stretches each span to the full row height via the grid's
       `align-items: stretch`, but without flex on the span itself, a
       plain block/inline text node stays top-anchored inside that
       taller box instead of centering. CandidateLegRow.svelte's own
       `.cand-row > span` already does this (can't be reused directly,
       different component's scoped class). */
    display: flex;
    align-items: center;
  }
  .cand-row-underlying-anchor > span.num { text-align: right; justify-content: flex-end; }
  /* Checkbox cell — always-checked, disabled ("protected": visually
     present for row-shape consistency with every other leg row, but
     can't be unchecked since this row was never part of the real
     candidate set to begin with). Centering mirrors
     CandidateLegRow.svelte's own `.cand-row input[type="checkbox"]`
     rule (a different component's scoped class, so it can't be reused
     directly here). */
  .cand-anchor-checkbox-cell {
    display: flex;
    align-items: center;
    justify-content: center;
  }
  .cand-row-underlying-anchor input[type="checkbox"] {
    accent-color: var(--c-action);
    width: 0.9rem;
    height: 0.9rem;
    margin: 0;
    opacity: 0.75;
  }
  /* St-column badge cell + inner button-shaped glyph — same layout as
     CandidateLegRow.svelte's own `.cand-state-cell`/`.cand-state-badge-btn`
     (a different component's scoped class, so it can't be reused
     directly here — see that file's class list). Colors come inline
     from `positionStateBadge.js` via style:background/color in the
     markup, matching every other badge state ("make st as x, with
     similar coding like o" — the inner glyph wrapper matches P1/P2's
     own structure; not a real `<button>` since this row has no click
     behavior to offer). */
  .cand-row-underlying-anchor .cand-state-badge-btn {
    width: 100%;
    height: 100%;
    min-height: 1.2rem;
    display: flex;
    align-items: center;
    justify-content: center;
    font: inherit;
    letter-spacing: inherit;
    color: inherit;
  }
  .cand-row-underlying-anchor .cand-state-cell {
    font-size: var(--fs-xs);
    font-weight: 700;
    text-align: center;
    letter-spacing: 0.02em;
    display: flex;
    align-items: center;
    justify-content: center;
    border-radius: 2px;
    min-height: 1.2rem;
  }
  /* The bare "X" glyph visually reads lighter than real rows' two-
     character "P1"/"P2" labels at the identical font-size/weight as
     .cand-state-cell above, since it has less glyph mass filling the
     same badge width. Bump only this glyph's own weight (not the
     shared cell's font-size, which stayed byte-identical to real rows
     — a size bump there previously had an unintended knock-on visual
     effect on the row). */
  .cand-row-underlying-anchor .cand-state-badge-btn {
    font-weight: 900;
  }
  /* .cand-anchor-label — no explicit font-weight (2026-10-19 fix): real
     leg rows' symbol text (.sym-main, CandidateLegRow.svelte) has no
     weight rule of its own and renders at plain/normal weight; this
     label previously set 700 (bold), making GOLD's symbol visibly
     bolder than every real row's symbol for no documented reason.
     `position` (now `sticky`, 2026-11-28 pinned-column fix) and the
     box-shadow divider both now live on the shared pinned-column rule
     above (`.cand-row-underlying-anchor > .cand-anchor-label`) — moved
     there so Symbol's sticky `left` applies uniformly across header/
     anchor/TOTAL, instead of being set here and immediately fighting
     that rule's `position: sticky` (same specificity; source order
     would have made THIS rule win and silently revert the pin). Real
     rows layer a green/red 2px ::after bar for long/short on TOP of
     this baseline; the anchor has no long/short direction, so it layers
     a green/red bar for price UP/DOWN vs prev close instead (2026-10-18
     follow-up, operator: "the right side vertical bar color should
     depend on the price movement from prev closing price like the rest
     of rows in legs" — supersedes the first version of this row, which
     used a flat gray bar). */
  .cand-anchor-label::after {
    content: '';
    position: absolute;
    right: 0;
    top: 0;
    bottom: 0;
    width: 2px;
    pointer-events: none;
  }
  .cand-row-underlying-anchor.cand-anchor-up   .cand-anchor-label::after { background: rgba(74, 222, 128, 0.85); }
  .cand-row-underlying-anchor.cand-anchor-down .cand-anchor-label::after { background: rgba(248, 113, 113, 0.85); }
  /* Chg% column right-edge divider — every real leg row's Chg% cell
     carries this same plain gray separator (CandidateLegRow.svelte's
     own `.cand-chg-sep`; can't be reused directly here, different
     component's scoped class) marking the boundary into the Lots/Qty
     block. 2026-10-18 follow-up, operator: "in legs, after chg% there
     is a vertical bar for other rows. do the same for gold." */
  .cand-anchor-chg-sep {
    box-shadow: inset -1px 0 0 0 rgba(126,151,184,0.40);
  }
  /* cand-split-tag, cand-eq-tag, cand-proxy-tag, cand-row.cand-eq, and
     all cand-row variant styles moved to CandidateLegRow.svelte. */
  /* Cell-level truncation for the header row's numeric cells. The same
     rule for .cand-row > .num lives in CandidateLegRow.svelte. */
  .cand-headrow > .num {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  /* Single parent grid via subgrid. The headrow is scoped here;
     .cand-row display:grid+subgrid lives in CandidateLegRow.svelte.
     Consolidated from two previously-separate `.cand-headrow` blocks
     (2026-09-30 consistency pass) — they declared conflicting
     font-size values (var(--fs-sm) vs var(--fs-md)); only the LAST
     one in source order ever actually won the cascade. Verified
     live-rendered value was var(--fs-md) (0.65rem) before merging;
     the var(--fs-sm) declaration below was dead and is dropped. */
  .cand-headrow {
    display: grid;
    grid-template-columns: subgrid;
    grid-column: 1 / -1;
    /* Subgrid inherits column-gap from .cand-grid (0.6rem). Don't
       set `gap` here — that overrides the parent and decouples the
       rows' spacing from the header's. */
    /* Horizontal padding moved off the container (2026-11-25) — on a
       subgrid, container padding only insets the FIRST/LAST column
       (it shifts where the shared subgrid's own lines start/end), not
       every individual header cell's own text start. The real
       per-cell left-inset fix lives on `.cand-headrow > span` below,
       mirroring `.cand-row > span`'s own per-span padding exactly. */
    padding: 0.1rem 0 0.15rem;
    align-items: center;
    /* Standardized (2026-10 CardHeader/grid consistency pass, Part B)
       on the shared --grid-header-* variables — this table IS the
       reference the app-wide standardization is matching, so these
       values are unchanged, just now sourced from the shared variable
       instead of a separately-hardcoded literal. */
    font-size: var(--grid-header-font-size);
    font-family: monospace;
    font-variant-numeric: tabular-nums;
    font-weight: var(--grid-header-font-weight);
    color: var(--text-muted);
    text-transform: uppercase;
    letter-spacing: var(--grid-header-letter-spacing);
    border-bottom: 1px solid var(--algo-amber-border-soft);  /* amber — matches History */
    /* Height SSOT (2026-10, operator: "legs grid header height is
       small, needs to be increased") — this table's own padding-
       derived height (~15.6px measured) was the app-wide grid-height
       reference's STARTING point, but was too cramped on its own
       merits. min-height (not height — padding can still push taller
       if a wrapped title ever needs it) pins it to the same
       --grid-row-height every other grid family now shares (2026-10-18:
       collapsed from a separate --grid-header-height token onto this
       single one), instead of being whatever its padding happens to
       compute to. */
    min-height: var(--grid-row-height);
    box-sizing: border-box;
    /* Sticky header — operator scrolls data rows under it instead of
       the whole grid sliding up. Pinned to top of .cand-scroll (the
       overflow-y container); the card-bottom navy of the parent card
       gradient is reused as a solid fill so data rows don't bleed
       through, and z-index lifts the header above .cand-row hovers.
       Fixed (2026-09-30) — operator: "in legs, when you scroll, the
       rows are visible behind the header... because of transparency."
       Confirmed: the comment above claimed a "solid fill" but the
       actual value was rgba(15,23,42,0.65) — 65% alpha, not opaque —
       so scrolled .cand-row content genuinely showed through the
       sticky header. Root cause: this header copied the color choice
       from the non-sticky .byund-headrow (Snapshot grid, plain
       display:contents row — never scrolls under anything ITSELF,
       so the alpha was harmless for its own non-pinned header labels;
       CORRECTION 2026-11-29, audit finding #3: this was NOT true for
       that header's one PINNED cell, "Underlying" — fixed separately
       in that grid's own `.byund-headrow > span:not(.byund-und)` /
       `.byund-und` rules, see their own comments) without accounting
       for the fact that THIS header is actually position:sticky over
       a scrolling body. Fix: layer the same tint over an opaque base
       (matching the parent .opt-legs-card's --card-bg-gradient top
       stop and the same two-layer composition already used by
       .cand-row-total above) so the header is genuinely solid. */
    position: sticky;
    top: 0;
    z-index: 2;
    background:
      linear-gradient(var(--grid-header-bg), var(--grid-header-bg)),
      var(--grid-pin-bg-base, #1d2a44);
    /* Read by every pinned header cell below (checkbox/St/Symbol/
       Account) so their own background composite matches THIS row's
       real background instead of a hardcoded flat navy (2026-11-28,
       operator bug report — see the pinned-cell block's own comment
       for the full round-1/round-2 correction history). */
    --row-bg: var(--grid-header-bg);
  }
  /* Left-inset SSOT (2026-11-25) — each header <span> (St, Symbol,
     LTP, ...) gets its OWN per-cell inset, mirroring `.cand-row >
     span`'s per-span padding in CandidateLegRow.svelte exactly, so a
     header column's text starts at the same inset as its data column
     below it — the `.cand-headrow` container's own horizontal padding
     (above) only controls the outer edges, not this. Mirrors BOTH
     sides of `.cand-row > span` (not left-only) so a right-aligned
     `.num` header doesn't drift from its data column's own right
     inset either. The checkbox is an `<input>`, not a `<span>` —
     unaffected, it's centered via justify-self instead. */
  .cand-headrow > span {
    padding-left: var(--grid-pad-left);
    padding-right: 4px;
  }
  /* Header checkbox — centered horizontally to match the data rows'
     own checkbox. SUPERSEDED mechanism (2026-11-29): this used to be a
     direct grid/subgrid item of `.cand-headrow` (a bare replaced
     <input>, so CSS Grid's default justify-self:start applied to it
     even though every sibling header <span> fills its own track), so
     it needed its own `justify-self`/`align-self: center`. The
     pinned-column fix above wrapped it in `.cand-headrow > .cand-pin-cb`
     (display:flex; align-items:center; justify-content:center) — the
     INPUT is now a flex child, not a grid item, so `justify-self`/
     `align-self` are dead weight here and removed; the flex parent
     now owns centering on both axes. */
  .cand-check-master {
    margin: 0;
    /* Explicit sizing — without it, the browser's native/default
       checkbox box model isn't fully deterministic. .cand-row's own
       checkbox (CandidateLegRow.svelte) is sized explicitly for the
       same reason — mirrored here so both checkboxes share one
       deterministic box model and genuinely center the same way. */
    width: 0.9rem;
    height: 0.9rem;
    accent-color: var(--c-action);
  }
  /* Numeric column cells — right-aligned (industry-standard for
     trade panels) so digits in different rows line up cleanly under
     each column header. The .cand-row > .num portion moved to
     CandidateLegRow.svelte. */
  /* State column header ("St") — body cell (.cand-state-cell in
     CandidateLegRow.svelte) is flex-centered; the header label had no
     matching override so it sat left-aligned in the 28px track while
     the badge glyph below it was centered (operator: "st header also
     should be centered horizontally"). */
  .cand-state-hdr {
    text-align: center;
    justify-self: center;
  }
  .cand-headrow > .num {
    text-align: right;
    justify-self: end;
  }
  /* Column-sort headers (2026-11, column-sort plan) — every sortable
     header span gets a pointer cursor + hover tint so it reads as
     clickable, matching the ag-Grid header-hover convention. The glyph
     span is sized to never grow/shrink the column on toggle (fixed
     ~9px, visibility-only — see `_candSortGlyph` snippet's own comment). */
  .cand-headrow > [role="columnheader"] {
    cursor: pointer;
    gap: 2px;
  }
  .cand-headrow > [role="columnheader"]:hover {
    color: var(--algo-slate);
  }
  .cand-headrow > [role="columnheader"]:focus-visible {
    outline: 1px solid var(--algo-cyan-border, rgba(34, 211, 238, 0.5));
    outline-offset: -1px;
  }
  /* Exp Close tab — header clicks are inert; same visual treatment as
     every other disabled affordance in this file (reduced opacity,
     default cursor), so the operator doesn't try to click a dead header. */
  .cand-headrow > .cand-hdr-disabled {
    cursor: default;
    opacity: 0.7;
  }
  .cand-headrow > .cand-hdr-disabled:hover {
    color: inherit;
  }
  /* Sort-direction glyph — matches the ag-Grid sort-icon convention
     (app.css .ag-sort-indicator-icon: 9px, muted). Rendered unconditionally
     (see the snippet's own comment) and toggled via visibility, never
     display:none, so a column's own width never reflows on sort toggle. */
  .cand-sort-glyph {
    display: inline-block;
    margin-left: 2px;
    font-size: 9px;
    color: var(--text-muted);
    line-height: 1;
  }
  /* All .cand-row variant styles (cand-row, cand-row:hover, cand-row-long/short,
     cand-row.cand-draft/closed/eq, cand-sym, cand-draft-x, cand-pnl,
     cand-sym-acct, cand-disabled, cand-row input[type="checkbox"]) moved
     to CandidateLegRow.svelte. */
  /* Candidate row's ⋯ actions container — currently unused but kept for future. */
  .cand-actions {
    display: inline-flex;
    align-items: center;
    justify-content: flex-end;
  }
  /* .cand-kind[-fut|-opt] + .cand-row-btn + .cand-row-active +
     .cand-row-disabled + .cand-bullet retired — replaced by the
     checkbox-driven multi-select Candidates panel. */

  .leg-type-CE {
    color: var(--c-long);
    background: var(--algo-green-bg);
    border: 1px solid rgba(74,222,128,0.4);
    border-radius: 2px;
    padding: 0 4px;
    font-weight: 700;
    font-size: var(--fs-md);
  }
  .leg-type-PE {
    color: var(--c-short);
    background: var(--algo-red-bg);
    border: 1px solid rgba(248,113,113,0.4);
    border-radius: 2px;
    padding: 0 4px;
    font-weight: 700;
    font-size: var(--fs-md);
  }

  /* "Clear" button styled subtly red so the destructive action stands
     out from "+ Add row" / "Analyze" without being scary. */
  :global(.opt-clear) {
    border-color: rgba(248,113,113,0.45) !important;
    color: var(--c-short) !important;
  }
  :global(.opt-clear:hover) {
    background: var(--algo-red-bg) !important;
  }

  /* Stale-LTP / fallback-source chips — surfaced when broker live price
     wasn't available and the engine fell back (close/depth/avg_cost/
     default IV). Lets the operator know which numbers to treat with
     extra care, without burying the result. */
  .src-chip {
    margin-left: 0.5rem;
    font-family: monospace;
    font-size: var(--fs-sm);
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    padding: 1px 5px;
    border-radius: 2px;
    border: 1px solid currentColor;
  }
  .src-stale {
    color: var(--c-action);
    background: rgba(251,191,36,0.10);
  }
  .src-tag {
    margin-left: 0.3rem;
    font-family: monospace;
    font-size: var(--fs-sm);
    color: var(--text-muted);
    text-transform: uppercase;
    letter-spacing: 0.03em;
  }
  .src-warn { color: var(--c-action); font-weight: 700; }
  /* When .src-warn is paired with .src-chip (background context), give
     it the same amber-tinted background as .src-stale so the chip looks
     like a chip and not just amber text floating on the panel. */
  .src-chip.src-warn { background: var(--algo-amber-bg); }

  /* Per-leg LTP source pill — fresh = sky-blue, stale = amber. Sits in
     its own column on the breakdown table. */
  .leg-src {
    display: inline-block;
    font-family: monospace;
    font-size: var(--fs-sm);
    text-transform: uppercase;
    letter-spacing: 0.04em;
    padding: 1px 5px;
    border-radius: 2px;
    border: 1px solid currentColor;
    font-weight: 700;
  }
  .leg-src-fresh { color: var(--algo-sky); background: rgba(125,211,252,0.10); }
  .leg-src-stale { color: var(--c-action); background: rgba(251,191,36,0.10); }

  /* Option-chain picker — three-column controls (Underlying / Expiry /
     Side) above a CE-strike-PE table. Each row shows one strike with
     Add-leg buttons on either side. Capped height so the page doesn't
     scroll into oblivion when an underlying has 100+ strikes. */
  .chain-controls {
    display: grid;
    /* Underlying gets the most room (long names like CRUDEOIL),
       Expiry mid, Kind compact (2-option multi-select). All three
       on a single row on every viewport — operator wanted them
       squeezed onto one line on mobile rather than wrapping. */
    grid-template-columns:
      minmax(0, 1.2fr) minmax(0, 1fr) minmax(0, 0.8fr);
    gap: 0.4rem 0.5rem;
    margin-bottom: 0.5rem;
    align-items: end;
  }
  @media (max-width: 600px) {
    /* Mobile: still all three on one line — squeeze gap + drop the
       Underlying weighting so equal thirds maximise width per cell. */
    .chain-controls {
      grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) minmax(0, 1fr);
      gap: 0.25rem 0.3rem;
    }
    .chain-controls .field-label {
      font-size: var(--fs-xs);
    }
    .chain-controls :global(.rbq-select-trigger),
    .chain-controls :global(.rbq-multi-trigger) {
      font-size: var(--fs-sm);
      padding-left: 0.4rem;
      padding-right: 0.4rem;
    }
  }
  .chain-field {
    display: flex;
    flex-direction: column;
    gap: 0.15rem;
  }
  /* Futures section above the strike grid. One row per future,
     same `+ − i` button cluster as the strike grid. Sky-blue
     accent on the panel border so the section reads as the
     futures-specific block without competing with the green/red
     option buttons inside. */
  .chain-futures {
    display: flex;
    flex-direction: column;
    gap: 0.2rem;
    margin-bottom: 0.4rem;
    padding: 0.35rem 0.5rem;
    background: rgba(125,211,252,0.04);
    border: 1px solid rgba(125,211,252,0.20);
    border-radius: 3px;
  }
  .chain-fut-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.5rem;
    padding: 1px 0;
    font-family: monospace;
    font-size: var(--fs-md);
  }
  .chain-fut-sym {
    color: var(--algo-slate);
    font-weight: 700;
    letter-spacing: 0.04em;
    white-space: nowrap;
  }
  .chain-fut-meta {
    margin-left: 0.4rem;
    font-weight: 400;
    font-size: var(--fs-xs);
    color: var(--text-muted);
    text-transform: uppercase;
    letter-spacing: 0.04em;
  }
  .chain-grid-wrap {
    max-height: 18rem;
    overflow-y: auto;
    border: 1px solid rgba(251,191,36,0.18);
    border-radius: 3px;
    background: rgba(0,0,0,0.10);
  }
  .chain-grid {
    width: 100%;
    border-collapse: collapse;
    font-family: monospace;
    font-size: var(--fs-md);
    /* Fixed layout + explicit colgroup widths so the CE and PE
       columns are the SAME width on every row. Without this, the
       inner edges (where bid-ask quotes sit) drift across rows
       depending on per-row content width. */
    table-layout: fixed;
  }
  .chain-th-ce     { text-align: left; color: var(--c-long); }
  .chain-th-pe     { text-align: right; color: var(--c-short); }
  .chain-th-strike { text-align: center; color: var(--algo-slate); }
  /* CE / PE cells host an inner flex wrapper (chain-cell-row) so
     the cells themselves stay regular table-cells (which keeps the
     colgroup widths reliable). The wrapper distributes action +
     bid-ask quote across the cell width: action on the OUTER edge
     of the table, bid-ask on the INNER edge next to the strike. */
  .chain-td-ce      { text-align: left; }
  .chain-td-pe      { text-align: right; }
  .chain-cell-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.4rem;
    width: 100%;
  }
  .chain-td-strike  { text-align: center; color: var(--algo-slate); font-weight: 700; }
  /* ATM strike — bold amber numeral substitutes for the dropped
     "ATM" pill; the row's amber background + borders carry the rest
     of the highlight, so this stays compact (no extra width). */
  .chain-td-strike-atm {
    color: var(--c-action);
    font-weight: 800;
    letter-spacing: 0.04em;
  }
  /* Per-side bid / ask cell — top-of-book inline next to the strike
     column. Bid (green) - ask (red) reads "what I can hit if I'm
     selling - what I'd pay to buy" at a glance. Single-line layout
     keeps the row height tight; a muted hyphen separates the two
     numbers without crowding them. */
  .chain-cell-quote {
    display: inline-flex;
    flex-direction: row;
    align-items: baseline;
    min-width: 3.4rem;
    font-family: monospace;
    font-size: var(--fs-sm);
    font-weight: 600;
    white-space: nowrap;
    text-align: center;
  }
  .chain-cell-bid { color: var(--c-long); }   /* same green as CE header */
  .chain-cell-ask { color: var(--c-short); }   /* same red as PE header */
  .chain-cell-sep {
    color: var(--c-muted);
    opacity: 0.7;
    margin: 0 0.18rem;
  }
  .chain-side-action {
    display: inline-flex;
    align-items: center;
  }

  /* Chain row tinting — strikes BELOW spot are ITM-call (the call is
     in-the-money); strikes ABOVE spot are ITM-put. Subtle background
     bands so the operator sees the moneyness boundary at a glance.
     ATM row (closest to spot) gets a warm amber highlight + amber
     borders top/bottom — paired with the bolder amber strike numeral
     it identifies the row without taking extra horizontal space. */
  .chain-row-atm {
    background: rgba(251,191,36,0.18);
    border-top:    1px solid var(--algo-amber-border);
    border-bottom: 1px solid var(--algo-amber-border);
  }

  /* Chain header SPOT pill — sits next to the "Option chain" title
     when chainSpot resolves. Same amber palette as the ATM tag so
     the visual link "this number drives that highlighted row" reads
     instantly. */
  .chain-spot-pill {
    display: inline-flex;
    align-items: center;
    gap: 0.3rem;
    font-family: monospace;
    font-size: var(--fs-md);
    font-weight: 700;
    letter-spacing: 0.05em;
    padding: 1px 6px;
    border-radius: 2px;
    border: 1px solid var(--algo-amber-border);
    background: rgba(251,191,36,0.10);
    color: var(--c-action);
  }
  .chain-btn {
    font-family: monospace;
    font-size: var(--fs-md);
    font-weight: 700;
    padding: 1px 6px;
    border-radius: 2px;
    border: 1px solid currentColor;
    background: transparent;
    cursor: pointer;
    letter-spacing: 0.04em;
    transition: background 0.12s;
  }
  /* Side-by-side BUY (+) / SELL (−) pair per CE/PE cell. */
  .chain-btn-pair {
    display: inline-flex;
    gap: 3px;
  }
  /* BUY (+) — green, SELL (−) — red. Same palette as the outer
     +/− toggle so the operator's eye reads the side without
     parsing the glyph. */
  .chain-btn-buy  { color: var(--c-long); }
  .chain-btn-sell { color: var(--c-short); }
  .chain-btn-buy:hover  { background: var(--algo-green-bg); }
  .chain-btn-sell:hover { background: var(--algo-red-bg); }
  /* Info button — sky-blue, neutral. Opens the full OrderTicket
     pre-filled (advanced path, when the operator wants to edit
     qty / limit price / chase / mode before placing). */
  .chain-btn-info {
    color: var(--algo-sky);
    font-style: italic;
    padding: 1px 5px;
  }
  .chain-btn-info:hover { background: rgba(125,211,252,0.10); }
  /* Watchlist button — amber, sits next to the "i" info button.
     One click adds the contract to the user's default watchlist. */
  .chain-btn-watch {
    color: var(--c-action);
    padding: 1px 5px;
    font-weight: 700;
  }
  .chain-btn-watch:hover { background: rgba(251,191,36,0.10); }
  /* Brief "✓ added" toast that flashes alongside a strike row's
     button cluster (or a futures pill) the moment the operator's
     click landed in the basket. Auto-fades. */
  .chain-quick-toast {
    display: inline-block;
    padding: 2px 8px;
    border-radius: 2px;
    background: rgba(74,222,128,0.18);
    color: var(--c-long);
    font-family: monospace;
    font-size: var(--fs-sm);
    font-weight: 700;
    letter-spacing: 0.04em;
    margin-left: 0.3rem;
    animation: chain-quick-fade 0.9s ease-out forwards;
  }
  /* Basket bar — pinned below the chain table. Compact; one row of
     leg pills + a Clear / Place pair on the right. Pills wrap on a
     second line if the operator stages more than fits on one row. */
  .chain-basket {
    margin-top: 0.6rem;
    padding: 0.45rem 0.55rem;
    border: 1px solid rgba(251,191,36,0.32);
    border-radius: 3px;
    background: rgba(251,191,36,0.06);
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.4rem 0.6rem;
  }
  .chain-basket-legs {
    display: flex;
    flex-wrap: wrap;
    gap: 0.35rem;
    flex: 1 1 60%;
    min-width: 0;
  }
  /* Each chip is the leg's full action surface — click anywhere on
     the chip (except the inline lot stepper) to remove the leg from
     the basket. The chip is colour-coded by SIDE on the OUTLINE
     (BUY=green / SELL=red, matching the strike-row +/- buttons and
     the OrderTicket's Add/Close pills) and by OPTION TYPE via a
     subtle inner left-border accent (CE green / PE red / FUT sky)
     so the operator reads "what side am I taking?" + "is this a
     call / put / future?" at a glance without a separate text tag. */
  .chain-basket-leg {
    display: inline-flex;
    align-items: center;
    gap: 0.3rem;
    padding: 1px 6px 1px 4px;
    border-radius: 3px;
    border: 1px solid currentColor;
    border-left-width: 4px;
    font-family: monospace;
    font-size: var(--fs-sm);
    line-height: 1.5;
    cursor: pointer;
    user-select: none;
    transition: background 0.12s, transform 0.05s;
  }
  .chain-basket-leg:focus-visible {
    outline: 2px solid var(--c-action);
    outline-offset: 1px;
  }
  .chain-basket-leg:hover:not(.is-disabled) {
    background: var(--algo-red-bg);
    transform: translateY(-1px);
  }
  .chain-basket-leg:hover:not(.is-disabled) .chain-basket-sym::after {
    content: ' ✕';
    color: var(--c-short);
    margin-left: 0.15rem;
    font-weight: 700;
  }
  .chain-basket-leg.is-disabled {
    cursor: progress;
    opacity: 0.55;
  }
  /* Outline + side text colour by SIDE (chain-btn-buy / -sell green /
     red, same as the strike-row buttons). */
  .chain-basket-leg-buy  { color: var(--c-long); background: var(--algo-green-bg-soft); }
  .chain-basket-leg-sell { color: var(--c-short); background: var(--algo-red-bg-soft); }
  /* Left-border accent by TYPE (CE green / PE red / FUT sky-blue,
     matching the strike header palette + OrderTicket option-type
     pills). */
  .chain-basket-leg-type-ce  { border-left-color: var(--c-long); }
  .chain-basket-leg-type-pe  { border-left-color: var(--c-short); }
  .chain-basket-leg-type-fut { border-left-color: var(--algo-sky); }
  .chain-basket-side {
    font-weight: 800;
    letter-spacing: 0.04em;
  }
  .chain-basket-sym {
    color: var(--algo-slate);
    font-weight: 600;
  }
  .chain-basket-qty {
    color: var(--text-muted);
    font-size: var(--fs-xs);
    opacity: 0.85;
    font-variant-numeric: tabular-nums;
  }
  /* In-pill lot stepper. Same family as `.chain-btn` but slightly
     smaller (basket-pill is itself compact). Coloured with the
     pill's own side-tinted text colour so it reads as part of the
     pill, not a foreign control. */
  .chain-basket-step {
    width: 1.05rem;
    height: 1.05rem;
    padding: 0;
    border-radius: 2px;
    border: 1px solid currentColor;
    background: transparent;
    color: currentColor;
    cursor: pointer;
    font-family: monospace;
    font-size: var(--fs-lg);
    font-weight: 700;
    line-height: 1;
    display: inline-flex;
    align-items: center;
    justify-content: center;
  }
  .chain-basket-step:hover:not(:disabled) {
    background: rgba(126,151,184,0.10);
  }
  .chain-basket-step:disabled { opacity: 0.4; cursor: not-allowed; }
  .chain-basket-lots {
    min-width: 1.1rem;
    text-align: center;
    color: var(--c-action);
    font-family: monospace;
    font-weight: 700;
    font-size: var(--fs-sm);
    font-variant-numeric: tabular-nums;
  }
  /* Algo-selected limit price — static, not editable. Auto-seeded
     from chain bid/ask at add-time; shows "@MKT" when no quote was
     available so the operator knows that leg routes as MARKET. */
  .chain-basket-limit-static {
    color: var(--c-action);
    font-family: monospace;
    font-size: var(--fs-sm);
    font-weight: 700;
    font-variant-numeric: tabular-nums;
    letter-spacing: 0.02em;
  }
  /* Per-leg chase aggressiveness pill cluster — `C[L|M|H]` lives
     INSIDE each basket leg pill so every leg carries its own
     aggressiveness. Quick-adds default to L; the operator can flip
     individual legs to M/H without touching siblings. Mirrors the
     OrderTicket / chase L/M/H palette (sky / amber / green). */
  .chain-basket-chase {
    display: inline-flex;
    align-items: center;
    gap: 0.15rem;
    margin-left: 0.15rem;
  }
  .chain-basket-chase-label {
    color: var(--text-muted);
    font-family: monospace;
    font-size: var(--fs-xs);
    font-weight: 700;
    letter-spacing: 0.04em;
  }
  .chain-basket-chase-pill {
    width: 1rem;
    height: 1rem;
    padding: 0;
    border: 1px solid rgba(126,151,184,0.35);
    border-radius: 2px;
    background: transparent;
    color: var(--text-muted);
    font-family: monospace;
    font-size: var(--fs-xs);
    font-weight: 700;
    line-height: 1;
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    justify-content: center;
  }
  .chain-basket-chase-pill:hover:not(:disabled):not(.on) {
    background: rgba(126,151,184,0.10);
  }
  .chain-basket-chase-pill:disabled { opacity: 0.4; cursor: not-allowed; }
  .chain-basket-chase-pill-low.on  { background: rgba(125,211,252,0.20); color: var(--algo-sky); border-color: var(--algo-sky-border); }
  .chain-basket-chase-pill-med.on  { background: rgba(251,191,36,0.20); color: var(--c-action); border-color: var(--algo-amber-border); }
  .chain-basket-chase-pill-high.on { background: rgba(74,222,128,0.20); color: var(--c-long); border-color: var(--algo-green-border); }
  .chain-basket-actions {
    display: inline-flex;
    align-items: center;
    gap: 0.4rem;
    margin-left: auto;
    flex-wrap: wrap;
  }
  .chain-basket-clear,
  .chain-basket-place {
    height: 1.5rem;
    padding: 0 0.7rem;
    border-radius: 2px;
    border: 1px solid currentColor;
    background: transparent;
    cursor: pointer;
    font-family: monospace;
    font-size: var(--fs-sm);
    font-weight: 700;
    letter-spacing: 0.04em;
  }
  .chain-basket-clear { color: var(--text-muted); }
  .chain-basket-clear:hover { background: rgba(163,185,208,0.08); }
  .chain-basket-place { color: var(--c-action); background: rgba(251,191,36,0.10); }
  .chain-basket-place:hover    { background: rgba(251,191,36,0.20); }
  .chain-basket-place:disabled,
  .chain-basket-clear:disabled { opacity: 0.55; cursor: progress; }
  .chain-basket-err {
    flex: 1 1 100%;
    color: var(--c-short);
    font-family: monospace;
    font-size: var(--fs-sm);
    margin-top: 0.2rem;
  }
  .chain-basket-toast {
    margin-top: 0.5rem;
    padding: 0.3rem 0.5rem;
    border-radius: 2px;
    background: rgba(74,222,128,0.14);
    color: var(--c-long);
    font-family: monospace;
    font-size: var(--fs-md);
    font-weight: 700;
    animation: chain-quick-fade 2.2s ease-out forwards;
  }

  @keyframes chain-quick-fade {
    0%   { opacity: 1; }
    70%  { opacity: 1; }
    100% { opacity: 0; }
  }
  /* Lots input — match Select trigger height + border so the
     control bar reads as one consistent row. */
  .chain-lots-input {
    width: 100%;
    min-height: 1.55rem;
    padding: 0 6px;
    border-radius: 3px;
    border: 1px solid rgba(126,151,184,0.35);
    background: rgba(13,21,38,0.6);
    color: var(--algo-slate);
    font-family: monospace;
    font-size: var(--fs-md);
    box-sizing: border-box;
  }
  .chain-lots-input:focus {
    outline: none;
    border-color: var(--algo-amber-border);
    background: rgba(13,21,38,0.8);
  }
  /* "chain" source pill on legs added via the chain picker — sky-blue
     to distinguish from manual / live / sim. */
  .leg-source-chain { color: #c084fc; }

  /* ── Order-completion toast stack ─────────────────────────────────
     Fixed top-right, pointer-events: none on the wrapper so the
     chain + drafts behind the toasts stay clickable. Individual
     toasts are pointer-events: auto so × can be clicked.
     Slide-in from the right + auto-dismiss after 5 s. */
  .order-toast-stack {
    position: fixed;
    top: 4.5rem;     /* clears the navbar + any mode banners */
    right: 1rem;
    z-index: 50;
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
    pointer-events: none;
    max-width: 22rem;
  }
  @media (max-width: 720px) {
    .order-toast-stack {
      top: 4rem;
      right: 0.5rem;
      left: 0.5rem;
      max-width: none;
    }
  }
  .order-toast {
    pointer-events: auto;
    background: rgba(13,21,38,0.96);
    border: 1px solid rgba(167,139,250,0.55);
    border-left: 3px solid #a78bfa;
    border-radius: 0.35rem;
    padding: 0.45rem 0.65rem 0.4rem;
    box-shadow: 0 6px 18px rgba(0,0,0,0.45);
    font-family: var(--font-numeric);
    color: var(--text-hi);
    animation: order-toast-in 180ms ease-out;
  }
  @keyframes order-toast-in {
    from { transform: translateX(120%); opacity: 0; }
    to   { transform: translateX(0);    opacity: 1; }
  }
  /* Per-status accent — overrides the default violet for filled /
     unfilled / rejected outcomes so the operator catches errors at
     a glance without reading the text. */
  .order-toast-filled   { border-left-color: var(--c-long); border-color: var(--algo-green-border); }
  .order-toast-unfilled { border-left-color: var(--c-short); border-color: var(--algo-red-border); }
  .order-toast-rejected { border-left-color: var(--c-short); border-color: var(--algo-red-border); }

  .order-toast-head {
    display: flex; align-items: center; gap: 0.45rem;
    font-size: var(--fs-xs);
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: var(--algo-slate);
    opacity: 0.85;
    margin-bottom: 0.25rem;
  }
  .order-toast-mode {
    padding: 0.05rem 0.4rem;
    border-radius: 0.2rem;
    font-weight: 700;
    background: rgba(167,139,250,0.14);
    color: #a78bfa;
    border: 1px solid rgba(167,139,250,0.55);
  }
  .order-toast-mode-paper { background: var(--algo-sky-bg);  color: var(--algo-sky); border-color: var(--algo-sky-border); }
  .order-toast-mode-live  { background: rgba(248,113,113,0.18); color: #fca5a5; border-color: rgba(248,113,113,0.5); }
  /* FILL toast — emerald, fired when a position_filled ws event lands.
     Either replaces an in-flight placement toast (updates its status to
     FILLED in place) or pushes fresh when the fill came from an algo
     path the operator didn't manually place. */
  .order-toast-mode-fill  { background: rgba(74,222,128,0.18);  color: var(--c-long); border-color: rgba(74,222,128,0.5); }
  .order-toast-status { font-weight: 600; }
  .order-toast-close {
    margin-left: auto;
    width: 1.2rem; height: 1.2rem;
    background: transparent;
    border: 0;
    /* A3 (2026-09 audit) — stale rgba(200,216,240,α); alpha preserved. */
    color: color-mix(in srgb, var(--algo-slate) 70%, transparent);
    cursor: pointer;
    font-size: var(--fs-xl);
    line-height: 1;
    border-radius: 0.2rem;
    padding: 0;
  }
  .order-toast-close:hover { color: #fff; background: rgba(255,255,255,0.08); }

  .order-toast-body {
    display: flex; align-items: baseline; gap: 0.4rem;
    font-size: var(--fs-lg);
    font-weight: 700;
  }
  .order-toast-side-buy  { color: var(--c-long); }
  .order-toast-side-sell { color: var(--c-short); }
  .order-toast-qty { color: var(--c-action); }
  .order-toast-sym { color: var(--text-hi); }
  .order-toast-px  { color: var(--algo-slate); opacity: 0.9; }

  .order-toast-foot {
    margin-top: 0.2rem;
    font-size: var(--fs-xs);
    /* A3 (2026-09 audit) — was rgba(200,216,240,0.55); same alpha as the
       .cell-muted token, so reused directly. */
    color: var(--algo-slate-muted);
  }
  .order-toast-oid { font-family: var(--font-numeric); }
  @media (prefers-reduced-motion: reduce) {
    .chain-quick-toast { animation: none; }
    .chain-basket-toast { animation: none; }
    .order-toast { animation: none; }
  }

  /* ── Payoff fullscreen chrome — align to ChartModal canonical ────────────
     When the payoff card is in fullscreen (.fs-card-on already supplies the
     amber ring box-shadow via app.css:1785-1786) we swap the outer border to
     the same amber 1px as .canonical-modal-panel (app.css:445), and give the
     header section the same cyan gradient bg + cyan title as .cm-header in
     ChartModal.svelte.  Non-fullscreen payoff card keeps its default
     .algo-status-card white-alpha border + amber opt-section-h underline. */

  /* 1. Outer border — matches .canonical-modal-panel border exactly. */
  :global(.opt-payoff.fs-card-on) {
    border: 1px solid rgba(251, 191, 36, 0.40) !important;
  }

  /* 2. Header accent — scoped to payoff fullscreen only.
        Gradient bg + cyan title match .cm-header; hairline border-bottom
        matches app.css comment intent (low-alpha separator). */
  :global(.opt-payoff.fs-card-on) .opt-section-h {
    background: linear-gradient(180deg,
                  rgba(34, 211, 238, 0.18) 0%,
                  rgba(34, 211, 238, 0.06) 100%);
    color: #67e8f9;
    border-bottom-color: rgba(34, 211, 238, 0.40);
  }
  .byund-chg-sep {
    box-shadow: inset -1px 0 0 0 rgba(126,151,184,0.40);
  }
  .cand-chg-sep-hdr {
    box-shadow: inset -1px 0 0 0 rgba(126,151,184,0.40);
  }
  /* Vertical header hairline (2026-10, operator: "legs grid header...
     does not have vertical cell borders. that needs to be changed") —
     .cand-row's data cells already carry this (CandidateLegRow.svelte's
     `.cand-row > span:not(...)` rule), but the header row never got
     the matching one, a structural gap rather than an intentional
     omission. `.cand-chg-sep-hdr` excluded — it already carries its own
     right-edge decoration (inset box-shadow, immediately above) and a
     plain border-right here would double that line. `:last-child` (EV)
     excluded to match ag-Grid's own `.ag-column-last` convention.
     `.cand-acct-cell` excluded (2026-11-28) — its own pinned-column
     off-white divider (above) already decorates this edge. `.cand-sym-
     acct` excluded too (2026-11-28, now also used on the header's Symbol
     cell for the pinned-column treatment) — its own box-shadow divider
     (CandidateLegRow.svelte's identical rule) already marks this edge;
     this selector can't reference that component's scoped rule, but the
     visual effect (an inset 1px line in the same `--sep-color` family)
     would be redundant with it either way. */
  .cand-headrow > span:not(.cand-pin-cb):not(.cand-chg-sep-hdr):not(.cand-acct-cell):not(.cand-sym-acct):not(:last-child) {
    border-right: 1px solid var(--sep-color);
  }
  /* Strip cell-level green/red bg from totals — amber container is the signal. */
  .cand-row.cand-row-total .cand-pnl.cell-pos,
  .cand-row.cand-row-total .cand-pnl.cell-neg { background-color: transparent !important; }
</style>
