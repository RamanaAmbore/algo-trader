<script>
  // Unified market-pulse component shared by /pulse (default preset)
  // and /dashboard (Phase 2 preset).
  //
  // A single ag-Grid lists every symbol the operator is tracking,
  // with per-row source badges (W=watchlist, H=holding, P=position,
  // U=option-underlying) so the same symbol never appears twice.
  // The merge engine, batch-quote pipeline, symbol-cell renderer,
  // row-tint CSS, and SymbolPanel wiring all live here — pages
  // compose by toggling props:
  //
  //   enableWatchlists    — show tab strip / add row / remove ×
  //   enableSourceToggles — show "P · Positions" / "H · Holdings" pills
  //   allowOrders         — row click opens SymbolPanel

  import { onMount, onDestroy, tick, untrack } from 'svelte';
  import { createGrid, ModuleRegistry, AllCommunityModule } from 'ag-grid-community';
  import {
    fetchWatchlists, fetchWatchlist, createWatchlist,
    deleteWatchlist, renameWatchlist, addWatchlistItem, removeWatchlistItem,
    fetchPositions, fetchHoldings, fetchAccounts, batchQuote,
    fetchWatchlistQuotes,
  } from '$lib/api';
  import { visibleInterval, marketAwareInterval, withGuard, connStatus, authStore, selectedStrategyId, strategyOpenSymbols } from '$lib/stores';
  import { isMarketOpen } from '$lib/marketHours';
  import { toast } from '$lib/data/toastStore.svelte.js';
  import StrategyPicker from '$lib/StrategyPicker.svelte';
  import AlgoTabs from '$lib/AlgoTabs.svelte';
  import ModalShell from '$lib/ModalShell.svelte';
  import { mkBaseGridOpts, syncGridRowHeightVar } from '$lib/data/algoGridUtils.js';
  import { instrumentsCacheVersion } from '$lib/data/instruments';
  import { resolveVirtual, formatPositionSymbol, isVirtualRootShape } from '$lib/data/rootOf.js';
  import { displaySymbol } from '$lib/data/displaySymbol.js';
  import {
    isDetached as _pdIsDetached, detachSymbol as _pdDetachSymbol,
    reattachSymbol as _pdReattachSymbol, detachedSymbolsList, resetDetached,
  } from '$lib/data/pulseDetached.svelte.js';
  import { openInOptionsHref, copySymbolToClipboard } from '$lib/data/symbolContextHelpers.js';

  // Module-scope cache for hyphenated symbol display. The cellRenderer
  // re-runs for every row × redraw; parsing each symbol once per session
  // keeps the render hot path O(1). Invalidated when the instruments
  // cache populates (see effect below) — otherwise the first paint
  // pins the cold-cache form (no expiry day) and never picks up the
  // per-symbol day once the dump loads.
  const _pulseSymFmtCache = new Map();
  /**
   * Format a symbol for the Pulse cell renderer. Thin memoising wrapper
   * over the shared `formatPositionSymbol()` (rootOf.js) — extracted
   * 2026-10-18 so every surface that renders an underlying-anchor row
   * (Positions, derivatives Legs) uses the SAME label logic instead of
   * each maintaining its own copy.
   *
   * @param {string} s         tradingsymbol
   * @param {string} [exch]    exchange (MCX / CDS / …)
   */
  function _pulseFmtSym(s, exch = '') {
    if (!s) return '';
    const cacheKey = `${s}|${exch}`;
    if (_pulseSymFmtCache.size > 600) _pulseSymFmtCache.clear();
    let v = _pulseSymFmtCache.get(cacheKey);
    if (v === undefined) {
      v = formatPositionSymbol(s, exch);
      _pulseSymFmtCache.set(cacheKey, v);
    }
    return v;
  }
  import { fetchSettings } from '$lib/api';
  import { streamOpen } from '$lib/data/quoteStream';
  import { createTickFlash } from '$lib/data/tickFlash.svelte.js';
  import { getSnapshot, symbolStore, symbolTickCount, tickBus, drainDirtySyms, getResetGen } from '$lib/data/symbolStore.svelte.js';
  import { bookChanged } from '$lib/data/bookChanged';
  import {
    fundsStore,
    pulsePositionsStore, pulseHoldingsStore,
    moversStore, moversSnapshotAt, activeListsStore, sparklinesStore,
    publishWatchQuotes, publishPulseQuotes,
  } from '$lib/data/marketDataStores.svelte.js';
  import { positionsDayPnlStore } from '$lib/data/positionsDayPnlStore.svelte.js';
  import { positionsDerivedStore } from '$lib/data/positionsDerivedStore.svelte.js';
  import { holdingsDayPnlStore } from '$lib/data/holdingsDayPnlStore.svelte.js';
  // resolveUnderlying helpers used by loadPulse are imported via pulseLoad.js.
  import CardControls from '$lib/CardControls.svelte';
  import CardHeader from '$lib/CardHeader.svelte';
  import { createPerformanceSocket } from '$lib/ws';
  import { lastRefreshAt, formatDualTz, logTimeIst } from '$lib/stores';
  import { priceFmt, pctFmt, aggCompact, aggFmtGrid, pctFmtGrid, qtyFmt, directional, fmtPctScaled } from '$lib/format';
  import { acctColor, leadAccount } from '$lib/account';
  import SymbolPanel from '$lib/SymbolPanel.svelte';
  import MultiSelect from '$lib/MultiSelect.svelte';
  import AccountMultiSelect from '$lib/AccountMultiSelect.svelte';
  import Select      from '$lib/Select.svelte';
  import { openActivityModal } from '$lib/stores';
  import ChartModal from '$lib/ChartModal.svelte';
  import SymbolContextMenu from '$lib/SymbolContextMenu.svelte';
  import AddToPulseModal from '$lib/AddToPulseModal.svelte';
  import InfoHint from '$lib/InfoHint.svelte';
  import { accountDisplayOrder, sortAccountsBy } from '$lib/data/accountSort.js';
  import { baseDayPnlForPosition, dayChangePct } from '$lib/data/nav';
  import { getProvisionalPositions, applyFill, clearFill, clearAll as clearAllProvisional } from '$lib/data/provisionalPositions.svelte.js';
  import { lotsForRow, fmtLots } from '$lib/data/lotsForRow';
  import {
    dirCls,
    mkPnlCellClass, mkResolveCellLtp,
    mkSymColLeft, mkSymColRight, mkSparkCol,
    mkLtpCol, mkPrevCol, mkOpenCol, mkVolCol, mkOiCol, mkAcctColTrailing,
    mkLeftColDefs, mkRightColDefs,
    mkPosSummaryCols, mkHoldSummaryCols, mkFundsCols,
  } from '$lib/data/pulseColumns';
  import {
    mergeWatchlistRows, mergePositionRows, mergeHoldingRows,
    mergeDraftRows,
    mergeUnderlyingAnchors, mergeMoverRows, tagWatchedIndices,
    finalizeRows, sortUnifiedRows, sortDraftsLast,
    totalsRowFor,
  } from '$lib/data/pulseUnified';
  import {
    collectUnderlyings, assembleQuoteKeys, buildQuoteMaps, planAccountSeeding,
  } from '$lib/data/pulseLoad';
  import {
    PULSE_DEFAULT_COL_DEF, PULSE_SORTING_ORDER,
    pulseRowId, summaryRowId, postSortGroups, pairGroupPostSort,
  } from '$lib/data/pulseGridSetup';
  import { splitPairedLots } from '$lib/data/lotPairSplit';
  import { payoffDrafts } from '$lib/data/payoffDrafts.svelte.js';

  let {
    title              = 'Pulse',
    enableWatchlists   = true,
    enableMovers       = true, // gate the Movers source pill + 30s mover poll
    enablePinned       = true, // gate the Pinned source pill (indices + commodities + USDINR)
    enableSourceToggles = true,
    allowOrders        = true,
    // Phase 2 presets — dashboard mode turns these on.
    accountPicker      = false, // <select> next to the toolbar
    showSummary        = false, // small per-account summary grid above the main grid
    showFunds          = false, // small per-account funds grid below the main grid
    showSymbolsGrid    = true,  // unified symbols grid at the bottom; /dashboard passes false
    // /pulse passes `flat=true` to drop the outer .algo-status-card
    // chrome — the unified grid (with its own fixed-header scroll
    // behaviour) becomes the page's primary surface instead of being
    // boxed inside a non-scrolling navy card.
    flat               = false,
    /** Bindable — parent page can bind to receive the movers snapshot timestamp. */
    moversAsOf = $bindable(/** @type {string|null} */ (null)),
  } = $props();

  // AG Grid valueFormatter wrappers — imported from $lib/format (shared SSOT).
  // aggFmtGrid / pctFmtGrid are the canonical formatters used across every
  // algo grid. numFmt uses priceFmt for per-share tick precision.
  const numFmt     = ({ value }) => value == null ? '—' : priceFmt(value);
  const numericHdr = 'ag-right-aligned-header';

  ModuleRegistry.registerModules([AllCommunityModule]);

  let lists       = $state(/** @type {any[]} */ ([]));
  // Multi-select model — operator can include any combination of
  // their saved watchlists in the unified view. activeIds is now
  // $derived from selectedShow further down — toggling a wl: token
  // in the Show MultiSelect flips this. Fetched list contents land
  // in `activeLists` so buildUnified can iterate every selected list;
  // `watchQuotes` stays a flat itemId→quote map (item ids are
  // globally unique) populated by unioning the per-list /quotes
  // responses.
  // activeLists / watchQuotes / positions / holdings / funds / movers /
  // sparklines are now three-tier stores (slice AB). $derived reads are
  // reactive and pre-populated from localStorage on module init, so the
  // grids paint with cached data before any network fetch completes.
  let activeLists = $state(activeListsStore.value ?? []);
  $effect(() => {
    const v = activeListsStore.value;
    untrack(() => { if (v != null) activeLists = v; });
  });
  // BH4: watchQuotesStore is deleted. Per-item LTPs land in symbolStore
  // (via SSE + the inline loadQuotes() fetcher below + every other
  // market-data publisher). buildUnified reads getSnapshot(sym) directly;
  // no derived store mirror is needed.
  // "Target" list for add / rename / delete operations. Defaults to
  // the first selected list; updated when the operator clicks a tab
  // (set focus AND toggle inclusion in one click).
  let focusedListId = $state(/** @type {number | null} */ (null));
  // Bridge pulsePositionsStore / pulseHoldingsStore through $effect → $state
  // so that when loadPulse() resolves, the downstream unifiedRows $derived.by
  // (which runs buildUnified — a heavy computation) is scheduled by Svelte's
  // microtask queue rather than firing synchronously inside the same long task
  // as the store write. Without this bridge the synchronous $derived cascade
  // blocks the main thread for >100 ms, freezing the RefreshButton spinner
  // mid-animation (RAIL long-task violation).
  //
  // Hydration-race fix (Jun 2026): when the store's `.value` transiently
  // reverts to `null` (e.g. an invalidate() during a refresh-cycle mode
  // switch, or a cross-page Performance load that hadn't pushed yet),
  // the prior `positions = p ?? []` line WIPED the local copy → emptied
  // the unifiedRows derivation → grid flashed empty for one frame
  // before the next store update repopulated. Now we explicitly skip
  // the mirror when the store goes null and keep the prior local
  // snapshot — stale-while-revalidate at the bridge.
  let positions = $state(/** @type {any[]} */ (pulsePositionsStore.value ?? []));
  let holdings  = $state(/** @type {any[]} */ (pulseHoldingsStore.value  ?? []));
  $effect(() => {
    const p = pulsePositionsStore.value;
    const h = pulseHoldingsStore.value;
    untrack(() => {
      if (p != null) positions = p;
      if (h != null) holdings  = h;
    });
  });
  // Pulse quote bag — bundles BOTH option-underlying quotes (keyed
  // by logical underlying name, each value carries a `_resolved`
  // info block from resolveUnderlying) AND contract quotes (keyed
  // by `${exchange}:${tradingsymbol}`). Single $state object so a
  // single assignment in loadPulse triggers exactly one buildUnified
  // recomputation per tick.
  let pulseQuotes = $state(/** @type {{underlyings: Record<string, any>, contracts: Record<string, any>}} */ ({ underlyings: {}, contracts: {} }));
  let pulseLastUpdate  = $state(/** @type {number | null} */ (null));
  let agoTick          = $state(0);
  let refreshedAt = $state('');
  let error       = $state('');
  // True when the current user is admin or designated — those are the
  // only roles that can mutate the shared global Pinned watchlist
  // (alias edits, item add / remove, rename, item-reorder). The
  // backend gates the same way; the frontend hides affordances so
  // non-admins don't get a 403 surprise.
  const _isDesignated = $derived.by(() => {
    const r = String($authStore.user?.role || '').toLowerCase();
    return r === 'admin' || r === 'designated';
  });

  // True when the visitor is anonymous (no authenticated user). Demo
  // users can view all data but cannot mutate watchlists — the backend
  // already rejects writes with 403; the UI must not surface controls
  // that will fail so anonymous visitors don't get a confusing error.
  const isDemo = $derived(!$authStore.user);

  // Add-symbol form state.
  let symInput   = $state('');
  // Optional display name (operator's nickname for the contract). Sent
  // as `alias` to /api/watchlist/{id}/items when present. Empty means
  // the grid shows the raw tradingsymbol.
  let aliasInput = $state('');
  // Instrument-TYPE picker shown next to the symbol input. EQ → cash
  // equity, FU → future, CE / PE → option call / put. Maps to an
  // exchange in addRow() (EQ → NSE, others → NFO) when the operator
  // direct-adds without picking from the typeahead. Typeahead picks
  // override with the instrument's actual exchange.
  let typeInput  = $state(/** @type {'EQ'|'FU'|'CE'|'PE'} */ ('EQ'));
  // Target watchlist for the next add. Either an existing list id or
  // the literal 'NEW' (reveals the inline new-list name input). Seeded
  // from the user's default watchlist when the Add popup opens.
  let targetListId = $state(/** @type {number | 'NEW' | null} */ (null));
  // Search popup — opened by the magnifier button at the top of the
  // header row (and by the `/` keyboard shortcut). Houses the symbol
  // input + exchange picker + typeahead + Add button. Hiding the
  // always-on form clears ~30 px of vertical chrome from the page
  // header so the grid claims more screen real estate.
  let searchOpen = $state(false);

  // Option picker — shown inline when the operator picks an underlying
  // from the typeahead (i.e. a symbol that has CE/PE chains).
  /** @type {{ name: string, exchange: string } | null} */
  let optionPickerUnderlying = $state(null);
  let optionPickerExpiry     = $state('');
  let optionPickerSide       = $state(/** @type {'CE'|'PE'} */ ('CE'));
  let optionPickerStrike     = $state(/** @type {number|null} */ (null));
  let optionPickerExpiries   = $state(/** @type {string[]} */ ([]));
  let optionPickerStrikes    = $state(/** @type {number[]} */ ([]));

  // Reload strikes when expiry changes (side change intentionally does
  // NOT reset strike — operator may want the same strike in CE↔PE).
  $effect(() => {
    void optionPickerExpiry; void optionPickerSide;
    if (!optionPickerUnderlying || !optionPickerExpiry) {
      optionPickerStrikes = []; optionPickerStrike = null; return;
    }
    import('$lib/data/instruments').then(({ listStrikes }) => {
      const strikes = listStrikes(
        optionPickerUnderlying.name.toUpperCase(),
        optionPickerSide,
        optionPickerExpiry,
      );
      optionPickerStrikes = strikes;
      // If the current strike is still in the new list, keep it.
      if (optionPickerStrike != null && strikes.includes(optionPickerStrike)) return;
      // Otherwise default to ATM (nearest to current spot).
      const spot = pulseQuotes.underlyings[optionPickerUnderlying.name.toUpperCase()]
                     ?.last_price
                ?? pulseQuotes.underlyings[optionPickerUnderlying.name]
                     ?.last_price
                ?? null;
      if (spot != null && strikes.length) {
        let best = strikes[0], bestDiff = Math.abs(strikes[0] - spot);
        for (const k of strikes) {
          const d = Math.abs(k - spot);
          if (d < bestDiff) { best = k; bestDiff = d; }
        }
        optionPickerStrike = best;
      } else {
        optionPickerStrike = strikes[Math.floor(strikes.length / 2)] ?? null;
      }
    }).catch(() => { optionPickerStrikes = []; optionPickerStrike = null; });
  });

  async function openOptionPicker(instName, instExchange) {
    try {
      const { listExpiries } = await import('$lib/data/instruments');
      const expiries = listExpiries(instName.toUpperCase(), 'CE');
      if (!expiries.length) return false; // no option chain — direct-add
      optionPickerUnderlying = { name: instName.toUpperCase(), exchange: instExchange };
      optionPickerExpiry     = expiries[0];
      optionPickerSide       = 'CE';
      optionPickerExpiries   = expiries;
      // Strike is set reactively by the $effect above.
      return true;
    } catch { return false; }
  }

  function closeOptionPicker() {
    optionPickerUnderlying = null;
    optionPickerExpiry     = '';
    optionPickerSide       = 'CE';
    optionPickerStrike     = null;
    optionPickerExpiries   = [];
    optionPickerStrikes    = [];
  }

  /**
   * Add-to-watchlist with silent dedup against live positions + holdings.
   * If the symbol is already in either book, we skip the underlying
   * `addWatchlistItem` call entirely — the unified grid would have shown
   * it twice (once as the position/holding row, once as the watchlist
   * row), which is exactly the kind of duplication /pulse is meant to
   * eliminate. Returns true if the row was actually appended.
   */
  async function addToWatchlistDeduped(targetId, sym, exch, alias = null) {
    const needle = String(sym || '').toUpperCase();
    if (!needle) return false;
    const already = (rows) => rows.some(
      r => String(r.symbol || r.tradingsymbol || '').toUpperCase() === needle
    );
    if (already(positions) || already(holdings)) {
      return false;  // silent skip — already present in positions/holdings
    }
    const aliasArg = (alias || '').trim() || null;
    await addWatchlistItem(targetId, sym, exch, aliasArg);
    // Pre-warm the chart cache so when the operator clicks the chart
    // icon on this new row the modal opens against memory. Operator:
    // "you can prefetch all the pulse symbols. whenever, a symbol is
    // added to pulse this should happen". Fire-and-forget — failure
    // falls back to the normal load-on-open path.
    try {
      const { prefetchChartBars } = await import('$lib/ChartWorkspace.svelte');
      prefetchChartBars(sym, exch);
    } catch (_) { /* silent */ }
    return true;
  }

  async function addOptionFromPicker() {
    if (!optionPickerUnderlying || !optionPickerExpiry || optionPickerStrike == null) return;
    // Use the same target-resolution path as addRow + pickFromTypeahead.
    // The previous direct focusedListId fallback silently landed picks
    // in the default list whenever the operator had chosen "+ New
    // watchlist" (or any non-default list) from the Add popup's
    // Watchlist dropdown — and the "NEW" branch was never created at
    // all, so options chosen via the chain picker just vanished.
    const targetId = await _resolveTargetListId();
    if (targetId == null) return;
    try {
      const { findOption } = await import('$lib/data/instruments');
      const inst = findOption(
        optionPickerUnderlying.name,
        optionPickerSide,
        optionPickerStrike,
        optionPickerExpiry,
      );
      if (!inst) { error = 'Symbol not in cache — retry.'; return; }
      await addToWatchlistDeduped(targetId, inst.s, inst.e || 'NFO');
      symInput = '';
      closeOptionPicker();
      await loadActive();
    } catch (e) { error = e.message; }
  }

  async function addSpotFromPicker() {
    if (!optionPickerUnderlying) return;
    const targetId = await _resolveTargetListId();
    if (targetId == null) return;
    // Resolve the actual NSE/BSE tradingsymbol for the index/stock.
    const KEY = {
      NIFTY: 'NIFTY 50', BANKNIFTY: 'NIFTY BANK', FINNIFTY: 'NIFTY FIN SERVICE',
      MIDCPNIFTY: 'NIFTY MID SELECT', SENSEX: 'SENSEX', BANKEX: 'BANKEX',
    };
    const sym  = KEY[optionPickerUnderlying.name] ?? optionPickerUnderlying.name;
    const exch = (sym === 'SENSEX' || sym === 'BANKEX') ? 'BSE' : 'NSE';
    try {
      await addToWatchlistDeduped(targetId, sym, exch);
      symInput = '';
      closeOptionPicker();
      await loadActive();
    } catch (e) { error = e.message; }
  }

  // Detect whether the underlying in the option picker also has an
  // NSE equity listing (RELIANCE, TCS, INDIGO …). When true, the
  // "Spot" quick-add button gets relabelled "EQ" + bumped to amber
  // so the operator notices the equity affordance instead of
  // assuming the picker is options-only. Indices (NIFTY 50 / SENSEX)
  // keep the "Spot" label because they're traded as derivatives only.
  let _underlyingHasEquity = $state(false);
  $effect(() => {
    if (!optionPickerUnderlying?.name) { _underlyingHasEquity = false; return; }
    const name = optionPickerUnderlying.name.toUpperCase();
    (async () => {
      try {
        const { findEquity } = await import('$lib/data/instruments');
        _underlyingHasEquity = !!findEquity(name);
      } catch { _underlyingHasEquity = false; }
    })();
  });

  // New-list form state.
  let newListName = $state('');

  // Source toggles — driven by the MultiSelect below. The dropdown
  // only surfaces options the caller actually enabled, so consumers
  // like /dashboard (positions + holdings only — no watchlist, no
  // movers, no pinned) don't see disabled-but-listed picks. Each
  // toggle is filtered against its enable* prop; only positions and
  // holdings are unconditionally available since every embedder cares
  // about at least one of them.
  const _ALL_SOURCE_OPTIONS = [
    { value: 'pinned',    label: 'Pinned'    },  // indices + commodities + USDINR
    { value: 'watchlist', label: 'Watchlist' },
    { value: 'positions', label: 'Positions' },
    { value: 'holdings',  label: 'Holdings'  },
    // Movers was a single toggle in the legacy unified-grid era; the
    // 6-grid layout renders winners + losers as two distinct buckets,
    // so the Show filter mirrors that split — operator can show one
    // direction or both. Both toggles roll up to the same upstream
    // `enableMovers` prop because the data source (loadMovers) is one.
    { value: 'winners',   label: 'Gainers'   },
    { value: 'losers',    label: 'Losers'    },
  ];
  const _availableSourceValues = $derived(new Set([
    ...(enablePinned     ? ['pinned']    : []),
    ...(enableWatchlists ? ['watchlist'] : []),
    'positions',
    'holdings',
    ...(enableMovers     ? ['winners', 'losers'] : []),
  ]));
  // SOURCE_OPTIONS derived removed — the unified Show MultiSelect now
  // builds its options inline via _showOptions, so the legacy
  // standalone source picker constant has no remaining consumers.
  // selectedSources is now a true $derived of selectedShow (declared
  // below). Earlier we ran a $effect that wrote selectedSources from
  // selectedShow — but the indirect write didn't always propagate
  // through Svelte 5's reactivity to downstream consumers like the
  // unifiedRows derivation. Toggling Positions in the Show dropdown
  // updated the trigger label but left buildUnified's includePos flag
  // stale, so row visibility didn't change. $derived makes this a
  // single inline-computed value, so every consumer that reads
  // selectedSources subscribes directly to selectedShow.

  // ── Unified "Show" multiselect (single source of truth) ──────────────
  // Combines the source toggles AND every watchlist into one flat
  // MultiSelect. Token format:
  //   "src:<source>"  — pinned / positions / holdings / movers
  //   "wl:<id>"       — a specific user-created watchlist
  // The standalone `watchlist` source is implicit: any `wl:` token
  // selected ⇒ watchlist rows shown. Removing this duplication
  // collapses what used to be a tabs row + a separate Sources picker
  // into one control.
  //
  // Seed with EVERY default source on at mount — otherwise the
  // propagation $effect below derives selectedSources = [] which flips
  // every showXxx boolean off and the grid renders nothing while we
  // wait for loadLists() to maybe-fire-a-seed. The prune $effect strips
  // out any source the embedder doesn't actually enable (so disabling
  // movers, pinned, etc. via props still works). Watchlist tokens get
  // appended later by loadLists() once /watchlists comes back.
  let selectedShow = $state(/** @type {string[]} */ ([
    'src:pinned', 'src:positions', 'src:holdings', 'src:winners', 'src:losers',
  ]));

  // Options list rebuilds whenever the available sources or the user's
  // watchlist set changes. Sources come first (Pinned, Positions, …),
  // then watchlists in their `lists` order. Default ★ marker stays as
  // a visual hint on the label so the operator still sees which list
  // is the default add-target.
  const _showOptions = $derived.by(() => {
    const opts = [];
    for (const s of _ALL_SOURCE_OPTIONS) {
      // Drop the standalone 'watchlist' source — selecting any list
      // by name (wl:N) implicitly turns watchlist rows on.
      if (s.value === 'watchlist') continue;
      if (_availableSourceValues.has(s.value)) {
        opts.push({ value: `src:${s.value}`, label: s.label });
      }
    }
    for (const l of lists) {
      opts.push({
        value: `wl:${l.id}`,
        label: l.is_default ? `${l.name} ★` : l.name,
      });
    }
    return opts;
  });

  const selectedSources = $derived.by(() => {
    const arr = selectedShow
      .filter(v => v.startsWith('src:'))
      .map(v => v.slice(4));
    // 'watchlist' source is implicit — any wl: token selected ⇒ show
    // watchlist rows. The rest of the engine reads selectedSources for
    // that flag, so we synthesize it here.
    if (selectedShow.some(v => v.startsWith('wl:')) && !arr.includes('watchlist')) {
      arr.push('watchlist');
    }
    return arr;
  });

  const activeIds = $derived(new Set(
    selectedShow
      .filter(v => v.startsWith('wl:'))
      .map(v => Number(v.slice(3)))
      .filter(n => Number.isFinite(n))
  ));

  // Prune selectedShow when an embedder disables a source group or
  // when a watchlist is deleted out from under us — same defensive
  // pattern as the original selectedSources prune.
  $effect(() => {
    const allowedSrc = _availableSourceValues;
    const allowedWl  = new Set(lists.map(l => `wl:${l.id}`));
    const current = untrack(() => selectedShow);
    const filtered = current.filter(v =>
      v.startsWith('src:') ? allowedSrc.has(v.slice(4))
      : v.startsWith('wl:') ? allowedWl.has(v)
      : false
    );
    if (filtered.length !== current.length) selectedShow = filtered;
  });

  // Refetch watchlist contents whenever activeIds changes from any
  // source — the MultiSelect toggle was a silent gap before this:
  // the OLD pickList helper called loadActive() inline, but the new
  // Show-multiselect path leaves activeIds derived, so we need an
  // explicit effect to mirror that behaviour. Signature-compare
  // avoids redundant re-fetches when the same id set is re-assigned
  // (e.g., makeList add → loadLists rebuild).
  let _lastActiveIdsSig = '';
  $effect(() => {
    const sig = [...activeIds].sort((a, b) => a - b).join(',');
    if (sig === _lastActiveIdsSig) return;
    _lastActiveIdsSig = sig;
    if (sig === '') { activeListsStore.set([]); return; }
    loadActive();
  });

  // Keep individual booleans so buildUnified + other callsites are unchanged.
  let showWatchlist = $state(true);
  let showPinned    = $state(true);
  let showPositions = $state(true);
  let showHoldings  = $state(true);

  // Movers — top-% movers from /watchlist/movers. Polled every 30 s.
  // Failure is non-fatal: the rest of the page keeps working. Internal
  // state still uses a single `movers` array (loadMovers tags each
  // row with `_moverDirection: winners|losers`); the Show filter
  // exposes the two directions as separate toggles so the operator
  // can hide one side without losing the other.
  let movers = $state(moversStore.value ?? []);
  $effect(() => {
    const v = moversStore.value;
    untrack(() => { if (v != null) movers = v; });
  });
  let _moversWarnLast = 0;          // rate-limit movers-fetch warn to once per 60 s
  let showMovers = $state(true);  // legacy umbrella — true iff EITHER direction is on
  let showWinners = $state(true);
  let showLosers  = $state(true);

  $effect(() => {
    showPinned    = selectedSources.includes('pinned');
    showWatchlist = selectedSources.includes('watchlist');
    showPositions = selectedSources.includes('positions');
    showHoldings  = selectedSources.includes('holdings');
    showWinners   = selectedSources.includes('winners');
    showLosers    = selectedSources.includes('losers');
    showMovers    = showWinners || showLosers;
  });
  // Mover-symbol-set change trigger for sparklines.
  // When the set of winner/loser tradingsymbols rotates (new movers appear
  // every 30 s), the next scheduled _TICK_SPARK is up to 60 s away —
  // new rows show "—" for sparkline until then. This $effect computes a
  // sorted signature of EXCH:SYM keys from the current movers list and
  // calls loadSparklines() immediately when the signature changes.
  //
  // Guard: skip the very first run (identical to the mount-path call at
  // line 1342) so we don't double-fetch on initial load. untrack() wraps
  // loadSparklines so it doesn't re-subscribe to whatever stores
  // loadSparklines reads internally.
  let _moverSparkSig = /** @type {string} */ ('');
  // Previous mover rotation's sparkline pairs — kept for 1 extra cycle so
  // symbols that just left the movers list aren't immediately pruned.
  // If they re-enter within one rotation (30s), their cached sparkline
  // shows instantly without a backend round-trip.
  let _prevMoverSparkPairs = /** @type {{tradingsymbol: string, exchange: string}[]} */ ([]);
  $effect(() => {
    const sig = movers
      .filter(m => m?.tradingsymbol)
      .map(m => `${String(m?.exchange || 'NSE').toUpperCase()}:${String(m.tradingsymbol).toUpperCase()}`)
      .sort()
      .join(',');
    if (sig === _moverSparkSig) return;
    const prev = _moverSparkSig;
    _moverSparkSig = sig;
    // Skip the first assignment (component boot — mount path already fires
    // loadSparklines() after loadPulse completes).
    if (!prev) return;
    untrack(() => loadSparklines());
  });
  // Account-picker state. Now a MultiSelect — operator can scope
  // positions / holdings INPUTS to buildUnified to any subset of
  // broker accounts. EMPTY array = all accounts (no filter); the
  // sentinel here is `length === 0` rather than the old 'all' string.
  // Watchlist + option-underlying rows are not account-scoped —
  // they always show.
  //
  // Per-card account filters. Positions and Holdings each own a
  // separate picker — operator can scope Positions to ZG#### (intraday
  // book) while Holdings tracks ZJ#### (long-term holds) without one
  // filter clobbering the other. EMPTY array = "all accounts" for
  // that card. Both arrays persist to sessionStorage so the filter
  // survives a tab refresh.
  let positionsAccounts = $state(/** @type {string[]} */ ([]));
  let holdingsAccounts  = $state(/** @type {string[]} */ ([]));
  // Derived membership predicates — `true` when EITHER no filter is
  // applied for that card (length === 0) OR the given account is in
  // the chosen set. Hot-path helpers used by per-account derivations.
  //
  // IMPORTANT: read the array at derivation time (via length+map) so
  // Svelte 5's reactivity subscribes the derivation. An earlier shape
  // that returned a fresh arrow without touching the state inside
  // the derivation body never re-derived (capture trap); the same
  // pattern below for both cards.
  const _includesPosAcct = $derived.by(() => {
    const allow = positionsAccounts.length === 0
      ? null
      : new Set(positionsAccounts.map(String));
    return (/** @type {any} */ acct) =>
      allow === null || allow.has(String(acct || ''));
  });
  const _includesHoldAcct = $derived.by(() => {
    const allow = holdingsAccounts.length === 0
      ? null
      : new Set(holdingsAccounts.map(String));
    return (/** @type {any} */ acct) =>
      allow === null || allow.has(String(acct || ''));
  });
  // 2026-09-27 audit fix: Exp P&L / Extrinsic per symbol, summed ONLY
  // over the accounts currently in the positions filter (or every
  // account when unfiltered). positionsDerivedStore.byKey[sym] (the
  // pre-existing per-symbol store) is a firm-wide cross-account
  // aggregate with NO awareness of this card's own account filter — a
  // symbol held in accounts A and B always showed the SAME combined
  // value on every row for that symbol, regardless of which specific
  // account(s) were picked. This recomputes the same per-symbol totals
  // from positionsDerivedStore.expPnlRows (the per-(account,symbol) raw
  // rows), filtered exactly like scopedPositions filters the grid rows
  // themselves, so a filtered view's Exp P&L/Extrinsic agree with what
  // qty/P&L are already correctly showing.
  const _filteredExpPnlByKey = $derived.by(() => {
    const allow = positionsAccounts.length === 0
      ? null
      : new Set(positionsAccounts.map(a => String(a).toUpperCase()));
    /** @type {Record<string, {exp_pnl: number|null, extrinsic: number|null}>} */
    const map = {};
    for (const row of positionsDerivedStore.expPnlRows) {
      if (allow && !allow.has(row.account)) continue;
      const bk = (map[row.symbol] ??= { exp_pnl: null, extrinsic: null });
      if (row.exp_pnl   != null) bk.exp_pnl   = (bk.exp_pnl   ?? 0) + row.exp_pnl;
      if (row.extrinsic != null) bk.extrinsic = (bk.extrinsic ?? 0) + row.extrinsic;
    }
    return map;
  });
  // 2026-10 Part A follow-up: sibling of `_filteredExpPnlByKey`, keyed
  // `${account}|${symbol}` instead of bare symbol. After mergePositionRows
  // started producing one row PER ACCOUNT for a symbol held in 2+
  // accounts, the Exp P&L / Extrinsic cell renderers (mkExpPnlCol /
  // mkExtrinsicCol, pulseColumns.js) can no longer use the bare-symbol
  // map for ordinary per-account rows — that map is ALREADY a
  // cross-account total, so every split row would show the full combined
  // value instead of just its own account's share. `_filteredExpPnlByKey`
  // itself is still correct and still used — for the TOTAL row, which
  // genuinely wants the cross-account total.
  const _filteredExpPnlByAcctKey = $derived.by(() => {
    const allow = positionsAccounts.length === 0
      ? null
      : new Set(positionsAccounts.map(a => String(a).toUpperCase()));
    /** @type {Record<string, {exp_pnl: number|null, extrinsic: number|null}>} */
    const map = {};
    for (const row of positionsDerivedStore.expPnlRows) {
      if (allow && !allow.has(row.account)) continue;
      const key = `${row.account}|${row.symbol}`;
      const bk = (map[key] ??= { exp_pnl: null, extrinsic: null });
      if (row.exp_pnl   != null) bk.exp_pnl   = (bk.exp_pnl   ?? 0) + row.exp_pnl;
      if (row.extrinsic != null) bk.extrinsic = (bk.extrinsic ?? 0) + row.extrinsic;
    }
    return map;
  });
  // Row-aware Exp P&L/Extrinsic accessor passed to mkExpPnlCol/mkExtrinsicCol
  // (pulseColumns.js) as `getExpPnlForRow`. Resolves the row's own single
  // account (leadAccount — every positions row is single-account by
  // construction post-Part-A) and looks up the matching per-account entry;
  // falls back to the bare-symbol cross-account map for any row that
  // genuinely has no single account (defensive only — shouldn't occur for
  // real position rows).
  function _expPnlForRow(data) {
    // 2026-10 simplification (.claude/PLAN.md "Simplify draft positions
    // to 'a real position, with 3 exceptions'") — the former draft-null
    // guard here is REMOVED. A draft row now gets the same bare-symbol
    // (+account) Exp P&L/Extrinsic lookup as any real row, including the
    // case where a draft shares a tradingsymbol with a genuinely held
    // position — that's now treated as expected/desired "same symbol,
    // same book-level Exp P&L" behavior, not a leak to guard against.
    const sym = String(data?.tradingsymbol || '').toUpperCase();
    const acct = leadAccount(data);
    if (acct) {
      const hit = _filteredExpPnlByAcctKey[`${String(acct).toUpperCase()}|${sym}`];
      if (hit) return hit;
    }
    return _filteredExpPnlByKey[sym] ?? null;
  }
  // Funds strip is rendered above the two cards — it's not owned by
  // either one. Scope = UNION of both pickers (so an account selected
  // in either card surfaces in Funds). Empty + empty = show all.
  const _includesFundsAcct = $derived.by(() => {
    const hasPos = positionsAccounts.length > 0;
    const hasHold = holdingsAccounts.length > 0;
    if (!hasPos && !hasHold) return (/** @type {any} */ _a) => true;
    const allow = new Set([
      ...positionsAccounts.map(String),
      ...holdingsAccounts.map(String),
    ]);
    return (/** @type {any} */ acct) => allow.has(String(acct || ''));
  });
  let availableAccounts = $state(/** @type {string[]} */ ([]));
  // Canonical account display order — sorted union of broker accounts.
  let _mpOrderMap = $state(/** @type {Record<string,number>} */ ({}));
  const _unsubMpOrder = accountDisplayOrder.subscribe(m => { _mpOrderMap = m; });
  // Prune stale account selections that aren't in availableAccounts.
  // Without this, a persisted selection from a PRIOR session can
  // survive a role / mask-mode change — e.g., an admin session
  // persisted [ZG0790, ZJ6294]; later session is demo where accounts
  // surface as [ZG####, ZJ####]. The selection retains unmasked codes
  // while availableAccounts has the masked ones, so the trigger label
  // renders BOTH sets (real codes from the selection, masked from
  // options) → looks like 2× the accounts. Pruning keeps each card's
  // selection a strict subset of availableAccounts.
  $effect(() => {
    if (availableAccounts.length === 0) return;
    const allow = new Set(availableAccounts);
    const curP = untrack(() => positionsAccounts);
    const prunedP = curP.filter((a) => allow.has(a));
    if (prunedP.length !== curP.length) positionsAccounts = prunedP;
    const curH = untrack(() => holdingsAccounts);
    const prunedH = curH.filter((a) => allow.has(a));
    if (prunedH.length !== curH.length) holdingsAccounts = prunedH;
  });
  // Broker-registry-loaded accounts — surfaced via /api/admin/brokers
  // Broker account list sourced from the connStatus store which is
  // polled every 15 s by startConnStatusPoller (runs from the layout).
  // Eliminates the separate fetchBrokerAccounts() call on mount.
  // Empty fallback when the endpoint is admin-gated for the current session.
  let _connStatusSnap = $state($connStatus);
  $effect(() => { _connStatusSnap = $connStatus; });

  // book_changed bus — refetch on every terminal postback so cancels
  // and rejections (which don't emit `position_filled`) also trigger
  // a single-iteration update. The store is debounced 200ms upstream
  // so a basket-order burst coalesces into one loadPulse.
  // Bridge the legacy writable store through $state so Svelte 5's
  // runes scheduler sees a proper reactive dependency (avoids stale-
  // cache risk from reading a writable store directly inside $effect).
  let _bookChangedVal = $state(0);
  const _unsubBook = bookChanged.subscribe(/** @param {number} n */ n => { _bookChangedVal = n; });
  let _pulseBookCounter = 0;
  $effect(() => {
    const n = _bookChangedVal;
    if (n <= _pulseBookCounter) return;
    _pulseBookCounter = n;
    loadPulse({ force: true });
  });
  const _knownBrokerAccounts = $derived(_connStatusSnap.accounts ?? []);
  // Latches when the Account seed has firmed up after the broker
  // fetch resolved — prevents re-seeding from clobbering operator
  // toggles on later loadPulse polls.
  let _seededFromBrokers = false;
  // Per-session record of every account we've ever observed in
  // `availableAccounts`. Loaded from sessionStorage on mount so a tab
  // refresh retains the "have we seen this account before?" state.
  // Critical for late-arriving brokers (e.g. Dhan rebuilt via
  // /admin/brokers AFTER the first Kite-only Pulse load): a previously
  // unseen account is auto-unioned into BOTH positionsAccounts and
  // holdingsAccounts the first time it surfaces, even when the latch
  // (`_seededFromBrokers`) has already fired. Without this, Dhan
  // accounts stay invisible until the operator manually opens each
  // multi-select and toggles them on.
  /** @type {Set<string>} */
  let _seenAccounts = new Set();

  // Persist per-card account selections to sessionStorage on change so
  // the filters survive a tab refresh; cleared per session.
  $effect(() => {
    if (typeof sessionStorage === 'undefined') return;
    try {
      sessionStorage.setItem('mp.positionsAccounts', JSON.stringify(positionsAccounts));
    } catch (_) { /* quota / blocked — silent. */ }
  });
  $effect(() => {
    if (typeof sessionStorage === 'undefined') return;
    try {
      sessionStorage.setItem('mp.holdingsAccounts', JSON.stringify(holdingsAccounts));
    } catch (_) { /* quota / blocked — silent. */ }
  });
  // Persist the unified Show filter alongside. Without this, the
  // operator's deselected sources / watchlists reset on every refresh
  // (defaults re-seed everything ON). Same sessionStorage scope as
  // the per-card account pickers so they feel symmetric.
  $effect(() => {
    if (typeof sessionStorage === 'undefined') return;
    try {
      sessionStorage.setItem('mp.selectedShow', JSON.stringify(selectedShow));
    } catch (_) {}
  });
  // Per-source summary rows from the backend (positions / holdings
  // endpoints return precomputed per-account totals in .summary).
  // Combined into one row-set for the summary grid above the main one.
  let positionsSummary = $state(/** @type {any[]} */ ([]));
  let holdingsSummary  = $state(/** @type {any[]} */ ([]));
  // Funds (per-account margins) — loaded only when showFunds is true.
  let funds = $state(fundsStore.value ?? []);
  $effect(() => {
    const v = fundsStore.value;
    untrack(() => { if (v != null) funds = v; });
  });

  const sparklines = $derived(sparklinesStore.value ?? /** @type {Record<string, number[]>} */ ({}));
  // _firstSparkDone is now tracked inside sparklinesStore's fetcher
  // (the _firstSparkFetched module-level flag in marketDataStores).
  // BH3: snapshot of current LTPs sourced from symbolStore, refreshed
  // at 50ms (~20Hz) when symbolTickCount fires. Cell renderers + the
  // sparkline tail read _liveLtpSnap[sym] for O(1) lookups instead of
  // calling getSnapshot inside each paint. The throttle is preserved
  // because SSE ticks can land 100/sec under load — too fast for
  // ag-Grid refreshCells without coalescing. Replaces the previous
  // liveLtp.subscribe-driven mirror; the `liveLtp` writable store is
  // deleted with this slice.
  //
  // 2026-10 perf fix: `_liveLtpSnap` used to be a deep-proxied `$state`
  // object fully rebuilt (via a `symbolStore.entries()` scan of EVERY
  // symbol) on every 50ms flush while ticks flow — up to 20Hz, over the
  // whole map regardless of how many symbols actually changed. Fixed by
  // (a) `$state.raw` — this snapshot is always replaced wholesale, never
  // mutated in place, so the deep-proxy wrapping (and its per-property
  // reactive-source bookkeeping) bought nothing; (b) only touching the
  // symbols `drainDirtySyms()` reports as written since the last flush,
  // instead of rescanning the entire symbolStore map every time.
  let _liveLtpSnap = $state.raw(/** @type {Record<string, number>} */ ({}));
  let _liveLtpFlushTimer = /** @type {ReturnType<typeof setTimeout>|null} */ (null);
  // Reset-generation last observed by the incremental rebuilder — a
  // mismatch against symbolStore's current getResetGen() means
  // softReset/hardReset ran (removals, which the dirty set can't
  // represent), so the next flush must do a full rebuild instead of an
  // incremental apply.
  let _liveLtpLastGen = -1;
  // Tick-flash for P&L columns on the right grid (Positions / Holdings).
  // LTP already has its own directional flash (_ltpFlashUp/_ltpFlashDown);
  // this instance covers Day P&L, P&L, and (reinstated 2026-10-19) Chg%
  // (day_pnl_pct), whose values change on each poll cycle (broker fetch
  // every 5 s) rather than on every SSE tick.
  // Key format: tradingsymbol + ':' + field for day_pnl/pnl/change_pct
  // (pre-existing — can collide across accounts holding the same symbol,
  // out of scope for this fix); day_pnl_pct uses the row's own unique
  // `r.key` instead (see the two $effect blocks below) so it doesn't
  // introduce that same collision for the newly-wired column.
  // Threshold 0 (operator decision 2026-10-19: flash on ANY real value
  // change, no magnitude gate) — exact-dupe re-runs are already caught by
  // update()'s own `v === last` check, so a positive epsilon isn't needed
  // for that case and would otherwise swallow small-but-real percentage
  // moves (the same defect class as the GOLD LTP flash-threshold fix).
  // Alpha is 0.22 (app.css .tf-up/.tf-down — bumped from 0.13 2026-10-19,
  // consolidation with derivatives' Snapshot/Legs-anchor alpha).
  const _mpFlash = createTickFlash({ threshold: 0, durationMs: 300 });
  /** Build a `{sym: ltp}` map snapshot from symbolStore for fast cell reads.
   * Full scan — used ONLY for the initial mount seed and for a reset-
   * generation catch-up (softReset/hardReset), NOT on every flush.
   *
   * LTP flicker fix (Jun 2026): include only strictly-positive values.
   * A stored 0 (legacy entry from before the symbolStore zero-guard
   * tightened up) would otherwise propagate into _liveLtpSnap and the
   * valueGetter `?? p.data.ltp` chain would render 0 for that cell —
   * `0 ?? p.data.ltp` is 0 because nullish-coalescing only falls back
   * on null/undefined. Excluding non-positive values here lets the
   * valueGetter fall through to the polled `p.data.ltp` (which may be
   * positive even if symbolStore is cold), then to null (renders "—").
   */
  function _buildLtpSnap() {
    /** @type {Record<string, number>} */
    const out = {};
    for (const [sym, snap] of symbolStore.entries()) {
      const v = snap?.ltp;
      if (v != null && Number.isFinite(v) && v > 0) out[sym] = v;
    }
    return out;
  }
  /**
   * Incremental flush — drains the dirty-symbol set accumulated since
   * the last call and applies ONLY those symbols to a shallow copy of
   * `_liveLtpSnap`, instead of rescanning the whole symbolStore map.
   * Falls back to a full `_buildLtpSnap()` rebuild when the reset
   * generation has advanced (softReset/hardReset — removals aren't
   * representable by the dirty set). Reassigns `_liveLtpSnap` ONLY when
   * something actually changed, so the downstream paint $effect's
   * re-run is itself a reliable "something changed" signal.
   */
  function _refreshLtpSnapIncremental() {
    const { syms: dirty, gen } = drainDirtySyms();
    if (gen !== _liveLtpLastGen) {
      _liveLtpLastGen = gen;
      _liveLtpSnap = _buildLtpSnap();
      _changedSincePaint = new Set(Object.keys(_liveLtpSnap));
      return;
    }
    if (dirty.size === 0) return;
    const next = { ..._liveLtpSnap };
    let changed = false;
    for (const sym of dirty) {
      const v = symbolStore.get(sym)?.ltp;
      if (v != null && Number.isFinite(v) && v > 0) {
        if (next[sym] !== v) { next[sym] = v; changed = true; _changedSincePaint.add(sym); }
      } else if (sym in next) {
        delete next[sym];
        changed = true;
        _changedSincePaint.add(sym);
      }
    }
    if (changed) _liveLtpSnap = next;
  }
  $effect(() => {
    // Seed once on mount so a hydrated symbolStore (loaded from
    // localStorage at module init) paints into _liveLtpSnap before
    // any SSE tick fires — without this, cell renderers read empty
    // map on the first frame.
    _liveLtpLastGen = getResetGen();
    _liveLtpSnap = _buildLtpSnap();
    const unsub = symbolTickCount.subscribe(() => {
      if (_liveLtpFlushTimer) return;
      _liveLtpFlushTimer = setTimeout(() => {
        _refreshLtpSnapIncremental();
        _liveLtpFlushTimer = null;
      }, 50);
    });
    return () => {
      unsub();
      if (_liveLtpFlushTimer) { clearTimeout(_liveLtpFlushTimer); _liveLtpFlushTimer = null; }
    };
  });
  let stopWS;

  // ── Manual group order + symbol detachment (per-browser overrides) ──
  // Operator clicks ↑ / ↓ on a row → that row's underlying group moves
  // up or down within its bucket. Clicks the ⋯ menu → "Detach from
  // group" pulls the symbol out of its underlying group entirely so
  // it sorts by itself at the end of the bucket.
  //
  // Persistence: localStorage, per-browser. Backend sync would need a
  // schema migration we don't want yet. Reset clears both overrides.
  //
  // Detached-symbol state itself (2026-10-22) moved to the shared
  // `pulseDetached.svelte.js` module — LogPanel's ActivityLogModal is
  // layout-mounted on every (algo) route including /pulse and /dashboard
  // (where MarketPulse is ALSO embedded), so a detach fired from its
  // context menu must regroup this live grid immediately, and a second
  // independent `$state` copy here would race the shared module's own
  // localStorage writes. groupOrder has no other surface that needs it
  // yet, so it stays local.
  const LS_GROUP_ORDER = 'pulse:groupOrder';   // { NIFTY: 0, BANKNIFTY: 1, ... }
  let groupOrder       = $state(/** @type {Record<string, number>} */ ({}));

  function loadOverrides() {
    try {
      const g = JSON.parse(localStorage.getItem(LS_GROUP_ORDER) || '{}');
      if (g && typeof g === 'object') groupOrder = g;
    } catch (_) { /* corrupt JSON — start fresh */ }
  }

  function saveGroupOrder() {
    try { localStorage.setItem(LS_GROUP_ORDER, JSON.stringify(groupOrder)); } catch (_) {}
  }

  /** Move the row's underlying group up (-1) or down (+1) within its bucket. */
  function moveGroup(row, dir) {
    const g = String(row?.underlying || row?.tradingsymbol || '').toUpperCase();
    if (!g) return;
    // Build the visible group list at the row's bucket, sorted current.
    const myBucket = unifiedRows
      .filter(r => bucketOf(r) === bucketOf(row))
      .map(r => String(r.underlying || `~~${r.tradingsymbol || ''}`).toUpperCase());
    // Preserve order of first appearance — that's the current sort.
    const seen = new Set();
    const ordered = [];
    for (const k of myBucket) {
      if (!seen.has(k)) { seen.add(k); ordered.push(k); }
    }
    const idx = ordered.indexOf(g);
    if (idx < 0) return;
    const newIdx = idx + dir;
    if (newIdx < 0 || newIdx >= ordered.length) return;
    // Swap into the new position and persist ALL groups in the bucket
    // with the new ranks so the comparator can read them back.
    [ordered[idx], ordered[newIdx]] = [ordered[newIdx], ordered[idx]];
    const next = { ...groupOrder };
    ordered.forEach((k, i) => { next[k] = i; });
    groupOrder = next;
    saveGroupOrder();
  }

  /** True iff the symbol is currently in the detached set. */
  function isDetached(sym) {
    return _pdIsDetached(sym);
  }

  function detachSymbol(row) {
    _pdDetachSymbol(row?.tradingsymbol);
  }

  function reattachSymbol(row) {
    _pdReattachSymbol(row?.tradingsymbol);
  }

  function resetOverrides() {
    groupOrder = {};
    saveGroupOrder();
    resetDetached();
  }

  const hasOverrides = $derived(
    Object.keys(groupOrder).length > 0 || detachedSymbolsList().length > 0
  );

  // Bucket-of helper — mirrors the bucket logic inside buildUnified
  // so moveGroup can constrain its swap to the same bucket.
  // Order: watchlist → positions → holdings → everything else.
  function bucketOf(row) {
    // Prefer the row's declared major group when buildUnified set it
    // (every row in mainRows carries `_majorGroup`). This keeps the
    // postSortRows regrouping consistent with the major-divider
    // assignment — without it, anchor rows (src.u-only) fell into
    // bucket 4 here, while their `_majorGroup` was 'positions', so the
    // CRUDEOIL / GOLDM / INDIGO anchors landed AFTER the entire
    // holdings block instead of right above their option contracts.
    //
    // 5 distinct buckets so postSortRows sorts INSIDE each one
    // independently (sort by P&L within Positions does not pull a
    // pinned NIFTY row up into the Positions block). Earlier this
    // merged Pinned + Watchlist into bucket 1 — sorting by P&L
    // mixed those two majors.
    const mg = row?._majorGroup;
    if (mg === 'pinned')     return 1;
    if (mg === 'watchlist')  return 2;
    if (mg === 'positions')  return 3;
    if (mg === 'holdings')   return 4;
    if (mg === 'movers')     return 5;
    // Legacy fallback for callers that don't run through mainRows
    // (the watchlist add/remove helpers up at line ~384 hit this).
    if (row?.src?.w) return 2;
    if (row?.src?.p) return 3;
    if (row?.src?.h) return 4;
    return 5;
  }
  // Single unified ticker — replaces stopPoll / stopPulsePoll /
  // stopMoversPoll / stopSparkPoll. Tick cadence comes from the
  // pulse.tick_interval_ms setting (default 5000 ms). Heavier ops
  // piggy-back every Nth tick.
  let stopPulseTick;
  // Closed-hours sparkline safety net: fires every 5 min regardless of market
  // state. During open hours it defers to the runTick path (_TICK_SPARK every
  // 60 s) which is already running — no duplicate call is made. During closed
  // hours the marketAwareInterval suspends runTick entirely, so without this
  // poller sparklines would never refresh until next market open.
  let _stopClosedSparkPoll;
  /** @type {ReturnType<typeof setTimeout> | null} */
  let _deferredSparkTimer = null;
  let _tickMs = 5000;
  let _tickCount = 0;
  // Multipliers (relative to the base tick):
  //   quotes    — every tick when SSE is down; every 6 ticks when SSE is live
  //               (30s — OHLC / volume / watchlist fields still need polling,
  //               but LTP is served by the stream so the 5s poll is redundant)
  //   pulse+funds — every 2 ticks (positions + holdings + funds)
  //   movers    — every 6 ticks
  //   sparklines — every 12 ticks (daily-closes don't change intraday;
  //                rare refresh is fine, cosmetic only)
  //   settings   — every 12 ticks (60 s at 5s cadence). Same as sparklines;
  //                operator changes to pulse.tick_interval_ms land within a
  //                minute without a separate 60s visibleInterval.
  const _TICK_PULSE = 2;
  const _TICK_MOVERS = 6;
  const _TICK_SPARK = 12;
  const _TICK_SETTINGS = 12;
  let _tickSettings = 0;
  // When the SSE stream is healthy, loadQuotes only runs every N ticks
  // (5s × 6 = 30s). When the stream is down it runs every tick (5s)
  // so LTP freshness is maintained through the polling fallback.
  const _TICK_QUOTES_SSE = 6;
  // Bridge $store.streamOpen into a local $state variable so $derived
  // and regular JS reads work without the store subscription wrapping.
  let _liveStreamUp = $state(false);
  $effect(() => {
    const unsub = streamOpen.subscribe(v => { _liveStreamUp = v; });
    return unsub;
  });
  let _refreshing = $state(false);
  // Visibility throttle for the main tick interval — Option B hybrid.
  // Positions / holdings / funds are critical; 30 s hidden cadence keeps
  // data alive so the operator returns to current numbers on tab return.
  const _HIDDEN_TICK_MS = 30_000;
  // Read pulse.tick_interval_ms from /admin/settings. Hoisted to component
  // scope so _runTick (which fires the periodic re-read) can call it.
  async function _readTickSetting() {
    // R2: skip settings poll for anonymous / demo users — they have
    // no auth token and would generate repeated 401 responses.
    if (!$authStore.user) return _tickMs;
    try {
      const rows = await fetchSettings();
      const all = Array.isArray(rows) ? rows : (rows?.settings || []);
      const row = all.find?.(s => s?.key === 'pulse.tick_interval_ms');
      const v = Number(row?.value ?? row?.default_value);
      if (Number.isFinite(v) && v >= 500 && v <= 60000) return v;
    } catch (_) { /* keep current */ }
    return _tickMs;
  }
  async function _runTick() {
    _tickCount++;
    // When the SSE stream is live, LTP ticks arrive in real time so we
    // only poll the /watchlist/{id}/quotes endpoints at a reduced cadence
    // (every 6 ticks ≈ 30 s) to refresh OHLC, volume, and other non-LTP
    // fields. When the stream is down every tick triggers the full poll
    // so LTP freshness degrades gracefully to the 5 s polling baseline.
    const quotesDue = !_liveStreamUp || (_tickCount % _TICK_QUOTES_SSE === 0);
    if (quotesDue) await loadQuotes();
    if (_tickCount % _TICK_PULSE === 0) {
      await loadPulse();
      if (showFunds) await loadFunds();
    }
    let moversChanged = false;
    if (enableMovers && _tickCount % _TICK_MOVERS === 0) {
      // Snapshot BEFORE loadMovers() so _prevMoverSparkPairs holds the
      // outgoing rotation — the symbols that may be pruned by the next
      // loadSparklines() call. Reading movers here (pre-update) is safe
      // because moversStore.value hasn't changed yet.
      _prevMoverSparkPairs = untrack(() => movers ?? [])
        .filter(m => m?.tradingsymbol)
        .map(m => ({
          tradingsymbol: String(m.tradingsymbol).toUpperCase(),
          exchange: String(m.exchange || 'NSE').toUpperCase(),
        }));
      await loadMovers();
      moversChanged = true;
    }
    // Sparklines fire on the regular 12-tick cadence (60 s) OR
    // immediately after a movers refresh so new winners/losers
    // get their 5d column populated within the same tick instead
    // of waiting up to another 30 s. The backend's _spark_past_cache
    // + _spark_today_cache absorb the extra calls — symbols already
    // cached return instantly from the past+today layers, only
    // genuinely-new mover symbols pay a historical_data fetch (paced
    // at 3 req/sec by the endpoint).
    if (moversChanged || _tickCount % _TICK_SPARK === 0) loadSparklines();
    // Settings re-read — absorbs the separate stopTickSettingPoll interval.
    // Every 12 ticks (60 s at default 5s cadence) re-reads tick_interval_ms
    // from /admin/settings so cadence changes land without a page reload.
    if (++_tickSettings >= _TICK_SETTINGS) {
      _tickSettings = 0;
      const next = await _readTickSetting();
      if (next !== _tickMs) {
        _tickMs = next;
        stopPulseTick?.();
        stopPulseTick = marketAwareInterval(withGuard(_runTick), _tickMs, _HIDDEN_TICK_MS);
      }
    }
  }
  /** Operator-initiated "refresh everything now" — bound to the
   *  RefreshButton in the toolbar. Drains the spinner state after the
   *  heaviest op (loadPulse) settles so the button reads as busy until
   *  the grid has new rows, not just until the quote call returns.
   *
   *  Sleep audit Jun 2026: switched Promise.all → Promise.allSettled
   *  so a single hung sub-fetch (network blip, broker timeout, etc.)
   *  can't strand the spinner. Operator complaint: "even refresh gets
   *  stuck in the middle" — the spinner was tied to _refreshing, which
   *  stayed true forever if any one of the 5 awaits never resolved.
   *  allSettled guarantees `finally` runs once every fetcher has
   *  either fulfilled OR rejected, so the spinner always drains. */
  /**
   * @param {boolean} [skipLtp]  When true (RefreshButton's both-closed
   *   path), positions + holdings fetches route with `?skip_ltp=1` so the
   *   broker LTP fetch is bypassed and rows serve from the daily_book
   *   snapshot. Funds/margins still fetch fresh (broker-authoritative
   *   values that don't depend on market being open). Batched quotes +
   *   sparklines also skip because there's no live LTP to consume.
   */
  async function refreshAllNow(skipLtp = false) {
    if (_refreshing) return;
    _refreshing = true;
    try {
      // loadPulse({ force: true }) re-fetches positions + holdings even if
      // in-flight requests are already running (operator expects fresh data
      // on explicit Refresh). skipLtp=true routes positions/holdings to
      // the snapshot path AND skips the quote / sparkline pollers that
      // would otherwise fan out broker LTP fetches for the watchlist +
      // movers.
      //
      // Parallel handshake: kick off loadMovers() eagerly and stash the
      // promise in `_pendingMoversP`. loadPulse awaits it inline just
      // before the mover-add loop (see :mover-await), so positions +
      // holdings + underlying resolution + contract/watchlist batchQuote
      // key assembly all overlap with movers RTT. Funds + quotes fire
      // fully parallel — neither depends on movers.
      _pendingMoversP = (enableMovers && !skipLtp)
        ? loadMovers().catch(() => null)
        : null;
      try {
        await Promise.allSettled([
          skipLtp ? Promise.resolve() : loadQuotes(),
          showFunds ? loadFunds() : Promise.resolve(),
          _pendingMoversP || Promise.resolve(),
          loadPulse({ force: true, skipLtp }),
          skipLtp ? Promise.resolve() : loadSparklines(),
        ]);
      } finally {
        // Clear handshake so idle _runTick ticks after this refresh
        // don't await a resolved promise (harmless but noisy).
        _pendingMoversP = null;
      }
    } finally {
      _refreshing = false;
    }
  }
  // Exposed so a parent page can wire the page-header RefreshButton
  // (next to the wall-clock timestamp) into the same refresh flow the
  // per-card RefreshButtons trigger. `bind:this={pulseRef}` from the
  // page lets the page call `pulseRef.refresh()`.
  export async function refresh(skipLtp = false) { await refreshAllNow(skipLtp); }
  // Wall-clock timestamp (ms) of the last loadPulse() completion.
  // The 5 s loadQuotes poll consults this to skip ticks that land
  // within a 700 ms window of a loadPulse — the two pollers used to
  // collide on every 10 s boundary, hammering the backend with
  // /positions + /holdings + /quote/batch + N × /watchlist/{id}/quotes
  // simultaneously. Within-window skip preserves up-to-5 s freshness
  // on the watchlist while removing the thundering herd.
  let _lastPulseAt = 0;
  // 6-grid layout — one ag-Grid instance per bucket. Desktop renders
  // them in a 2 × 3 CSS-grid (Pinned + Watchlist | Positions +
  // Holdings | Winners + Losers); mobile stacks vertically. Each
  // grid scrolls independently, owns its own column set, and (for
  // Positions / Holdings) pins a TOTAL row at the bottom edge.
  let gridPinnedEl     = $state(/** @type {HTMLDivElement | null} */ (null));
  let gridWatchEl      = $state(/** @type {HTMLDivElement | null} */ (null));
  let gridPositionsEl  = $state(/** @type {HTMLDivElement | null} */ (null));
  let gridHoldingsEl   = $state(/** @type {HTMLDivElement | null} */ (null));
  let gridWinEl        = $state(/** @type {HTMLDivElement | null} */ (null));
  let gridLoseEl       = $state(/** @type {HTMLDivElement | null} */ (null));
  let positionsSummaryEl = $state(/** @type {HTMLDivElement | null} */ (null));
  let holdingsSummaryEl  = $state(/** @type {HTMLDivElement | null} */ (null));
  let fundsEl            = $state(/** @type {HTMLDivElement | null} */ (null));
  let gridPinned, gridWatch, gridPositions, gridHoldings, gridWin, gridLose;
  let positionsSummaryGrid;
  let holdingsSummaryGrid;
  let fundsGrid;
  // Pinned TOTAL row bypass fix (2026-09) — last-known totals for the
  // positions/holdings buckets, tracked outside the reactive graph
  // (plain `let`, not $state) so the grid-level `onFilterChanged`
  // listener (registered once at grid creation, fires on quick-filter
  // AND column/floating-filter changes) can re-apply the pinned row
  // using the most recent totals without needing its own reactive
  // dependency on `positionsTotalRows`/`holdingsTotalRows`.
  let _lastPositionsTotalRows = /** @type {any[]} */ ([]);
  let _lastHoldingsTotalRows  = /** @type {any[]} */ ([]);
  /** Apply pinnedBottomRowData, hiding the TOTAL row entirely whenever
   *  ANY grid filter is active (quick filter, column filter, or floating
   *  filter) — ag-Grid's pinned rows are immune to its own filtering by
   *  design, so a TOTAL computed from the full unfiltered row set would
   *  silently disagree with the visibly-filtered body rows otherwise.
   *  @param {any} gridApi
   *  @param {any[]} totalRows */
  function _applyPinnedTotal(gridApi, totalRows) {
    if (!gridApi) return;
    try {
      gridApi.setGridOption('pinnedBottomRowData', gridApi.isAnyFilterPresent() ? [] : totalRows);
    } catch (_) { /* grid destroyed mid-transition */ }
  }
  // Sentinel flags flip true once each createGrid runs so the $effect
  // that pushes filtered row data into the grid is gated on both
  // (a) the grid being mounted and (b) the derived row set having
  // populated.
  let gridPinnedReady     = $state(false);
  let gridWatchReady      = $state(false);
  let gridPositionsReady  = $state(false);
  let gridHoldingsReady   = $state(false);
  let gridWinReady        = $state(false);
  let gridLoseReady       = $state(false);

  // Instruments cache populated / rebuilt → expiry-day lookup is now
  // available. Drop the stale symbol-format cache (every entry was
  // computed pre-cache so each one is missing the day suffix) and
  // force every grid to re-paint its tradingsymbol column so the
  // operator sees the day appear without having to wait for the next
  // poll. Cheap: refreshCells is column-scoped and ag-Grid batches.
  $effect(() => {
    /* eslint-disable-next-line @typescript-eslint/no-unused-expressions */
    $instrumentsCacheVersion;
    _pulseSymFmtCache.clear();
    const cols = ['tradingsymbol'];
    for (const [g, ready] of /** @type {Array<[any, boolean]>} */ ([
      [gridPinned,    gridPinnedReady],
      [gridWatch,     gridWatchReady],
      [gridPositions, gridPositionsReady],
      [gridHoldings,  gridHoldingsReady],
      [gridWin,       gridWinReady],
      [gridLose,      gridLoseReady],
    ])) {
      if (ready && g) try { g.refreshCells({ columns: cols, force: true }); } catch (_) { /* grid not ready */ }
    }
  });

  // Top-tab is either the special 'pinned' string (the merged
  // Default + Markets feed) OR a user-watchlist id. Operator request:
  // "there should not be any watchlist tab. it should be the tab I
  // have created" — each user list becomes its own peer of Pinned.
  let topTab        = $state(/** @type {'pinned'|number} */ ('pinned'));
  // Snap back to Pinned when the operator deletes the user list out
  // from under the active tab.
  $effect(() => {
    if (typeof topTab === 'number' && !_userLists?.some(l => l.id === topTab)) {
      topTab = 'pinned';
    }
  });

  // Per-card symbol filters — bound by <GridSearchButton> in each
  // bucket header. Empty string = no filter. Each filter pipes into
  // its grid via setGridOption('quickFilterText') below.
  let _filterPinWatch  = $state('');
  let _filterWinners   = $state('');
  let _filterLosers    = $state('');
  let _filterPositions = $state('');
  let _filterHoldings  = $state('');
  $effect(() => {
    const v = _filterPinWatch;
    try { gridPinned?.setGridOption('quickFilterText', v); } catch (_) {}
    try { gridWatch?.setGridOption('quickFilterText', v); } catch (_) {}
  });
  $effect(() => {
    const v = _filterWinners;
    try { gridWin?.setGridOption('quickFilterText', v); } catch (_) {}
  });
  $effect(() => {
    const v = _filterLosers;
    try { gridLose?.setGridOption('quickFilterText', v); } catch (_) {}
  });
  $effect(() => {
    const v = _filterPositions;
    try { gridPositions?.setGridOption('quickFilterText', v); } catch (_) {}
  });
  $effect(() => {
    const v = _filterHoldings;
    try { gridHoldings?.setGridOption('quickFilterText', v); } catch (_) {}
  });
  // Per-card fullscreen toggles — pair with the existing collapse
  // toggles so every bucket gets the canonical card-control trio
  // (Fullscreen / Default / Collapse). Each card owns its own
  // `_fsXxx` state so the operator can promote any single card to
  // viewport while the others stay inline.
  let _fsPinWatch   = $state(false);
  let _fsWinners    = $state(false);
  let _fsLosers     = $state(false);
  let _fsPositions  = $state(false);
  let _fsHoldings   = $state(false);

  let positionsSummaryReady  = $state(false);
  let holdingsSummaryReady   = $state(false);
  let fundsReady             = $state(false);

  // Instrument-cache lookup functions. Loaded once at mount + cached
  // as module-scope state so buildUnified() can parse tradingsymbols
  // synchronously and loadPulse can resolve MCX commodities to their
  // near-month future without re-importing the module on every tick.
  let getInstrument     = $state(/** @type {((s: string) => any) | null} */ (null));
  let findNearestFuture = $state(/** @type {((u: string) => any) | null} */ (null));
  let listFutures       = $state(/** @type {((u: string) => any[]) | null} */ (null));
  // Resolves once the instruments cache has (re)loaded — awaited before
  // opening a CLOSE ticket so lot size is never read while the cache is
  // still cold. Mirrors PerformancePage.svelte's `_instrumentsReady`
  // pattern (D2 fix, 2026-09): without this, a close ticket opened
  // before the cache warms falls back to a bogus lot=1, and
  // OrderTicket's qty math sends a raw contract count as if it were
  // lots — a ~75x oversize order on the very first click after page
  // load or a fresh trading day.
  let _instrumentsReady = /** @type {Promise<unknown>} */ (Promise.resolve());
  // F&O underlying lot lookup — returns the contract lot size when the
  // tradingsymbol has CE/PE listed (covered-call viable), 0 otherwise.
  // Loaded alongside getInstrument so the Holdings row-class can fire
  // synchronously inside getRowClass. Memoized per-symbol because the
  // underlying lookup is stable within a session (lot sizes don't
  // change tick-to-tick) and getRowClass + symRenderer call it on
  // every visible row every refresh.
  let _fnoLotForState   = $state(/** @type {((s: string) => number) | null} */ (null));
  /** @type {Map<string, number>} */
  const _fnoLotCache = new Map();
  $effect(() => {
    // Clear the per-session memo when the upstream lookup is replaced
    // (e.g. instruments cache reload).
    void _fnoLotForState;
    _fnoLotCache.clear();
  });
  function _fnoLotFor(/** @type {string} */ s) {
    if (_fnoLotCache.has(s)) return /** @type {number} */ (_fnoLotCache.get(s));
    const v = _fnoLotForState ? _fnoLotForState(s) : 0;
    _fnoLotCache.set(s, v);
    return v;
  }

  // _lotsForUnifiedRow and _lotsFmt removed — replaced by lotsForRow / fmtLots
  // imported from $lib/data/lotsForRow (shared with PerformancePage / Dashboard).

  // Transient-error suppression. Quote-refresh polls fire every 5 s
  // and can blip on broker hiccups; one failed call shouldn't paint
  // the page red. Show the banner only after 3 consecutive failures.
  let quoteFailStreak = 0;

  // Order-ticket integration — row click opens the SymbolPanel
  // pre-filled with the row's symbol / exchange / lot size. Stays
  // null when no ticket is open. Real broker accounts (unmasked
  // account_id) fetched once on mount so the operator can pick.
  let ticketProps     = $state(/** @type {any} */ (null));
  let realAccounts    = $state(/** @type {string[]} */ ([]));

  // loadSparklines — builds the pairs list from unifiedRows and delegates
  // to sparklinesStore (slice AB). Chunking, prune, and TTL.day write-back
  // all live inside the store's fetcher. The first-call prune guard is
  // tracked via _firstSparkFetched in marketDataStores.svelte.js.
  async function loadSparklines() {
    const pairs = [];
    const seen = new Set();
    for (const row of unifiedRows) {
      if (!row.tradingsymbol) continue;
      const sym  = String(row.tradingsymbol).toUpperCase();
      const exch = String(row.exchange || 'NSE').toUpperCase();
      const key  = `${exch}:${sym}`;
      if (!seen.has(key)) {
        seen.add(key);
        pairs.push({ tradingsymbol: sym, exchange: exch });
      }
    }
    // Carry the previous mover rotation's pairs forward so their sparklines
    // survive one prune cycle (oscillating symbols show from cache).
    // _prevMoverSparkPairs is snapshotted in _runTick() before loadMovers(),
    // so it always holds the outgoing rotation regardless of who calls us.
    for (const p of _prevMoverSparkPairs) {
      const key = `${p.exchange}:${p.tradingsymbol}`;
      if (!seen.has(key)) {
        seen.add(key);
        pairs.push(p);
      }
    }
    if (!pairs.length) return;
    try {
      await sparklinesStore.load(pairs);
    } catch (_) { /* non-fatal — sparklines are cosmetic */ }
  }

  onMount(async () => {
    // Auth is enforced by the (algo) layout — no goto('/signin')
    // here so this component can also be embedded in flows that
    // intentionally allow anonymous demo viewers.
    loadOverrides();
    // Payoff drafts (2026-10) — survive a page refresh via the backend
    // /drafts CRUD endpoints (payoffDrafts.svelte.js). Fire-and-forget,
    // same convention as the derivatives/orders pages' own onMount call —
    // unifiedRows' $derived.by reads payoffDrafts.value directly so the
    // Positions grid picks these up reactively once the fetch resolves.
    payoffDrafts.load();
    // Account selection defaults to ALL ACCOUNTS on every page load.
    // Operator: "all accounts should be default for positions and
    // holdings in pulse." Previously the picker restored its
    // sessionStorage cache here, so a prior narrowing (e.g. ZJ6294
    // only) stuck across tab reopens. Now within-tab toggles still
    // persist via the auto-save $effect below — but a fresh tab
    // starts wide. The "seen accounts" ledger also resets so
    // late-arriving brokers (Dhan, Groww) are treated as new and
    // surface in the wide-default view immediately. */
    if (accountPicker) {
      positionsAccounts = [];
      holdingsAccounts  = [];
      _seenAccounts     = new Set();
    }
    // Restore the Show filter (sources + watchlists). The eager seed
    // at $state declaration acts as fallback when no persisted value
    // exists. wl: tokens whose ids no longer exist get pruned by the
    // selectedShow $effect once `lists` loads.
    try {
      const cachedShow = sessionStorage.getItem('mp.selectedShow');
      if (cachedShow) {
        const parsed = JSON.parse(cachedShow);
        if (Array.isArray(parsed) && parsed.length > 0) {
          // One-time migration: old builds stored 'src:movers' as a single
          // unified movers toggle. The 6-grid layout split this into two
          // separate 'src:winners' + 'src:losers' tokens. If the stored
          // value contains the old token, replace it with both new tokens
          // so the Winners/Losers grids don't silently disappear after
          // an upgrade (the prune $effect would strip 'src:movers' since
          // it's no longer in _availableSourceValues).
          const migrated = parsed.flatMap(v => v === 'src:movers' ? ['src:winners', 'src:losers'] : [v]);
          selectedShow = migrated;
        }
      }
    } catch (_) { /* fall through to default seed */ }
    // Cache restoration is now handled automatically by the three-tier
    // stores (slice AB). Each store pre-populates from localStorage
    // on module init (see dataStore.svelte.js _initFromCache), so
    // positions / holdings / funds / movers / activeLists / watchQuotes /
    // sparklines are already non-empty before onMount fires.
    await tick();
    mountGrid();

    // Parallel cold-mount fan-out. Previously instruments → accounts →
    // lists → loadActive → loadPulse → loadFunds → loadMovers ran
    // strictly serially, blocking first paint for 3–5 s on a cold
    // cache. None of these depend on each other except (loadLists +
    // loadActive — loadActive needs activeIds populated from lists),
    // and the heavy ones (instruments / pulse / movers) can all fire
    // concurrently. loadSparklines is cosmetic — fire and forget.
    const instrumentsP = (async () => {
      try {
        const mod = await import('$lib/data/instruments');
        await mod.loadInstruments();
        getInstrument     = mod.getInstrument;
        findNearestFuture = mod.findNearestFuture;
        listFutures       = mod.listFutures;
        _fnoLotForState   = mod.getOptionUnderlyingLot;
      } catch (_) { /* cache cold — group/sort falls back to alphabetical */ }
    })();
    // Expose the same promise so a click that lands before this
    // resolves can await it instead of reading a still-null lot size.
    // instrumentsP never rejects (errors are swallowed above), so this
    // is safe to await directly with no further try/catch.
    _instrumentsReady = instrumentsP;
    const accountsP = (async () => {
      try {
        const r = await fetchAccounts();
        realAccounts = (r?.accounts || [])
          .map(/** @param {any} a */ (a) => String(a?.account_id || ''))
          .filter(Boolean);
      } catch (_) { realAccounts = []; }
    })();
    const listsP = enableWatchlists
      ? loadLists().then(() => (activeIds.size > 0 ? loadActive() : null))
      : Promise.resolve();
    const fundsP  = showFunds ? loadFunds() : Promise.resolve();
    // Load movers BEFORE loadPulse so mover symbols are in the store when
    // loadPulse's batchQuote pass assembles allKeys. During closed hours
    // marketAwareInterval suspends _runTick so a mount race means blank
    // Winners/Losers vol/oi cells until manual refresh.
    //
    // Mount stays sequential — activeLists (from listsP) must be populated
    // before loadPulse's watchlist-add loop runs, or pinned/watchlist symbols
    // miss the same batchQuote pass. refreshAllNow uses a `_pendingMoversP`
    // handshake instead (see loadMovers block) since by refresh time both
    // instruments + activeLists are already hot.
    await Promise.allSettled([instrumentsP, accountsP, listsP, fundsP,
      enableMovers ? loadMovers() : Promise.resolve()]);
    // Now that movers (and lists/positions) are in their stores, run
    // loadPulse so the batchQuote includes mover + watchlist symbols.
    // force=true: ensure positions + holdings + batchQuote all fire on
    // first paint even if the book poller already has a value cached.
    await loadPulse({ force: true });
    // Sparkline bootstrap — ensure positions + holdings are in the store
    // before we snapshot unifiedRows for the pairs list.
    //
    // After the loadPulse-store-migration (Sprint F+, commit 50ed5e83),
    // loadPulse(force=false) no longer fetches positions on the initial
    // mount call. On a cold start (empty localStorage) pulsePositionsStore.value
    // can still be null when the Promise.allSettled above resolves because the
    // pulse stores are populated only by MarketPulse's own load() calls.
    // Without this wait, loadSparklines() reads unifiedRows with empty positions
    // → pairs list is watchlist-only → position sparkline cells show "—" until
    // the 60 s _TICK_SPARK cadence fires.
    //
    // pulsePositionsStore.load() is safe to call concurrently: createDataStore
    // deduplicates by args so if a prior load() is still in-flight we join its
    // Promise (zero extra HTTP round-trips). If already resolved we short-circuit
    // to the cached value synchronously. After the allSettled,
    // pulsePositionsStore.value + pulseHoldingsStore.value are guaranteed
    // populated (or errored — the store keeps the last-good value).
    // await tick() flushes the $effect bridge that mirrors store values into
    // the `positions` / `holdings` $state variables that unifiedRows reads.
    await Promise.allSettled([pulsePositionsStore.load(), pulseHoldingsStore.load()]);
    await tick();
    loadSparklines();
    // 2 s retry covers any remaining watchlist-quote race: loadQuotes
    // finishes its watchlist poll AFTER the Promise.allSettled above,
    // so watchlist-only symbols that weren't yet in activeLists get their
    // sparklines without waiting for the 60 s _TICK_SPARK tick.
    // The second call is cheap — createDataStore deduplicates pairs that
    // were already fetched by the first call.
    _deferredSparkTimer = setTimeout(() => { _deferredSparkTimer = null; loadSparklines(); }, 2000);

    // Unified pulse tick — one marketAwareInterval drives every refresh.
    // pulse.tick_interval_ms (default 5000) is the base cadence; heavier
    // operations piggy-back every Nth tick so the overall load stays
    // bounded. Earlier this page ran 4 independent intervals
    // (quotes 5s / pulse 10s / movers 30s / sparklines 60s) which made
    // the cadence non-obvious and impossible to tune from one knob.
    //
    // Market-aware gating: outside the combined NSE/MCX session (overnight,
    // weekend, holiday) every loadQuotes/Pulse/Movers call returns the same
    // values the page already has, so polling at 5s burns broker quota for
    // no UI change. marketAwareInterval keeps the underlying timer alive
    // (so the session-open boundary re-engages naturally) but no-ops the
    // tick body when no segment is open.
    //
    _tickMs = await _readTickSetting();
    stopPulseTick = marketAwareInterval(withGuard(_runTick), _tickMs, _HIDDEN_TICK_MS);

    // Settings re-read is now absorbed into _runTick every _TICK_SETTINGS
    // ticks (60 s at default cadence) — stopTickSettingPoll removed (Fix 9).

    // Closed-hours sparkline safety net — 60 s cadence, visible-only.
    // When the market is open, runTick already fires loadSparklines every
    // 60 s via _TICK_SPARK; bail early to avoid a duplicate fetch.
    // When the market is closed, marketAwareInterval suspends runTick so
    // this is the only path that keeps sparklines refreshed from DB.
    // The backend batch_sparkline endpoint runs in db_only mode during
    // closed hours (no broker calls), so this is cheap: Tier 1+2 only.
    // 60 s (was 5 min) so a cold ohlcv_store on a fresh deploy retries
    // within a minute rather than leaving premarket sparklines blank for
    // up to 5 min.
    _stopClosedSparkPoll = visibleInterval(() => {
      if (isMarketOpen()) return; // open-hours: runTick handles it
      loadSparklines();
    }, 60 * 1000);

    // Real-time order-fill push — Kite postback fires a WS event
    // `position_filled` the moment an order fills. Subscribe so
    // Pulse refreshes positions + holdings IMMEDIATELY
    // instead of waiting up to 10 s for the next loadPulse tick.
    // Other (non-fill) events on the same socket also trigger a
    // refresh — cheap to over-fetch, expensive to lag a fill.
    // (The wider `book_changed` bus also fires loadPulse — kept
    // here for the qty-delta optimistic patch path which only
    // emits on FILL, not on CANCELLED/REJECTED.)
    // R1: anonymous / demo users have no auth token — skip the WS
    // entirely to avoid a flood of 401/403 upgrade attempts.
    if (!isDemo) {
      stopWS = createPerformanceSocket((msg) => {
        if (msg?.event === 'position_filled') {
          // Insert a provisional row immediately so the grid shows the
          // new position within a frame, before the broker book updates.
          applyFill(msg);
          // 60 s safety — drop the provisional row even if
          // `positions_refreshed` never arrives (broker lag, etc.).
          setTimeout(() => clearFill(msg), 60_000);
          // Order just filled — refresh both books right now so the
          // grid shows the new qty within a tick. The 10 s pulse
          // poll keeps running as a backstop.
          loadPulse();
        } else if (msg?.event === 'positions_refreshed') {
          // Broker book is fully up to date — clear all provisional rows
          // (positions_refreshed has no per-symbol payload).
          clearAllProvisional();
          // Backend signals that the positions book has been refreshed
          // (e.g. after a postback fan-out or reconcile sweep) — force
          // a full re-fetch so the grid reflects the updated state
          // immediately rather than waiting for the next poll tick.
          // fresh=true: `force` only bypasses createDataStore's in-flight
          // dedup, NOT the backend's 30s route-level TTL cache — without
          // `fresh` this can still land on the same stale cached frame
          // (matches loadPositions({ fresh: true }) used elsewhere for
          // the same event in derivatives/+page.svelte).
          loadPulse({ force: true, fresh: true });
        }
      });
    }

    // Keyboard shortcuts — scoped to this wrapper only.
    document.addEventListener('keydown', handleKeydown);

    // SSE quote stream lifecycle (start/stop) belongs solely to the algo
    // layout's startMarketGatedQuoteStream()/stopMarketGatedQuoteStream()
    // (see +layout.svelte) — MarketPulse only READS the shared singleton
    // via `streamOpen` below. Fixed 2026-10-19: this component used to
    // call startQuoteStream()/stopQuoteStream() itself, which meant
    // navigating away from /pulse to ANY other page tore down the stream
    // for the whole app (nothing else ever restarted it while the market
    // stayed open), silently freezing live ticks on every other page.

    // Tick-bus subscription — drives _ltpFlashUp/Down from real SSE ticks
    // (sub-250ms per sym) instead of the poll-diffed $effect. Direction
    // comes from tickBus (computed in symbolStore._mergeSymbolWrite where
    // prev and next LTP are both available). Per-sym clearance timers
    // prevent one sym's 300ms window from wiping another sym's flash.
    //
    // No percentage-threshold gate (operator decision 2026-10-19): flash
    // on ANY real LTP change, full stop. symbolStore._mergeSymbolWrite
    // already only calls tickBus.emit() when the new LTP differs from the
    // previous one (and never on a symbol's first sample, which has no
    // baseline to diff against) — so `dir` here always reflects a genuine
    // value change and can be used directly with no further gating or
    // baseline-accumulation bookkeeping.
    _tickBusUnsub = tickBus.subscribe(({ sym, dir }) => {
      if (dir === 'up') {
        _ltpFlashUp = new Set([..._ltpFlashUp, sym]);
        _ltpFlashDown = new Set([..._ltpFlashDown].filter(s => s !== sym));
      } else if (dir === 'down') {
        _ltpFlashDown = new Set([..._ltpFlashDown, sym]);
        _ltpFlashUp = new Set([..._ltpFlashUp].filter(s => s !== sym));
      }
      // Schedule a debounced refreshCells so the LTP/cascade columns repaint
      // with flash classes. Coalesces bursts at 8-12 Hz into at most 20
      // redraws/sec instead of firing once per tick per grid instance.
      _scheduleFlashRefresh();
      // Clear existing timer for this sym (re-arm on each tick).
      const existing = _ltpFlashTimers.get(sym);
      if (existing) clearTimeout(existing);
      _ltpFlashTimers.set(sym, setTimeout(() => {
        _ltpFlashTimers.delete(sym);
        _ltpFlashUp   = new Set([..._ltpFlashUp].filter(s => s !== sym));
        _ltpFlashDown = new Set([..._ltpFlashDown].filter(s => s !== sym));
        // Repaint once more after clearing flash so cells revert to
        // their non-flash colour without waiting for the next tick.
        _scheduleFlashRefresh();
      }, 300));
    });
  });

  async function loadFunds() {
    await fundsStore.load();
  }

  // Movers fetch now delegated to moversStore (slice AB). The full
  // batchQuote + projection logic lives in marketDataStores.svelte.js
  // so any other consumer can import the same singleton.
  async function loadMovers() {
    try {
      await moversStore.load();
    } catch (e) {
      const _now = Date.now();
      if (_now - _moversWarnLast > 60_000) {
        _moversWarnLast = _now;
        console.warn('[MarketPulse] movers fetch failed:', e?.message || e);
      }
    }
  }

  // Handshake for parallel refresh: refreshAllNow / mount kick off
  // loadMovers() and stash its promise here BEFORE calling loadPulse.
  // loadPulse then runs positions + holdings + underlying resolution +
  // batchQuote key-assembly in parallel with movers, and only awaits
  // this promise immediately before the mover-add loop (:mover-await).
  // This eliminates the serialized `movers → loadPulse` chain that
  // held funds / positions / holdings hostage to the movers RTT.
  let _pendingMoversP = /** @type {Promise<any> | null} */ (null);

  // Pinned-top group — any watchlist row whose underlying is in
  // this set bypasses column sort via ag-Grid's pinnedTopRowData.
  // Display order within the pinned block is operator-meaningful:
  // broad indices first, narrowing down, then BSE, volatility,
  // currency, and finally commodities (precious → energy → base).
  // Operator can detach individual rows via the ⋯ context menu.
  const PIN_ORDER = {
    // ── Indices ── operator-preferred sequence (Nifty 50 first as
    // broad benchmark, Sensex as the BSE counterpart, then Bank Nifty
    // for financials, Nifty IT for tech, broad mid + small caps,
    // VIX last as the volatility gauge). Less-frequented indices
    // (FinNifty, Nifty Next 50, Bankex) come after the canonical 7.
    NIFTY:        1,   // Nifty 50
    SENSEX:       2,   // BSE benchmark
    BANKNIFTY:    3,   // Bank Nifty
    NIFTYIT:      4,   // Nifty IT
    MIDCPNIFTY:   5,   // Mid Cap
    SMALLCAP:     6,   // Small Cap
    INDIAVIX:     7,   // Volatility
    // Less-frequented after the operator's preferred 7
    FINNIFTY:     8,
    NIFTYNXT50:   9,
    BANKEX:      10,
    // Slot 11-12 reserved for future indices
    // ── Currencies (NSE CDS) ──
    USDINR:      13,
    // ── Commodities (MCX): precious → energy → base ──
    GOLD:        14,
    GOLDM:       15,
    SILVER:      16,
    SILVERM:     17,
    SILVERMIC:   18,
    CRUDEOIL:    19,
    CRUDEOILM:   20,
    NATURALGAS:  21,
    COPPER:      22,
  };
  const PINNED_INDEX_UNDERLYINGS = new Set(Object.keys(PIN_ORDER));
  function isPinnedIndexRow(r) {
    // Pinned membership is now DB-driven via the watchlist's is_pinned
    // flag (propagated to rows as _fromPinnedList by buildUnified). The
    // legacy PIN_ORDER hardcode survives only as a sort-rank hint for
    // visual sub-grouping inside the pinned strip (Indices → Forex →
    // Commodities). Operator-detached symbols still drop out via the
    // detach override regardless of source.
    if (isDetached(r.tradingsymbol)) return false;
    if (r?._fromPinnedList) return true;
    return false;
  }
  function pinRank(r) {
    return PIN_ORDER[String(r.underlying || '').toUpperCase()] ?? 999;
  }
  // Pinned-area sub-category for visual grouping (indices / forex /
  // commodity). Ranks 1-9 = indices (incl. VIX); rank 10 = forex
  // (USDINR); 11-19 = commodity. Each sub-group gets a thin amber
  // top-border on its first row to visually separate from the prior
  // group. Operator sees three distinct mini-sections at the top:
  //   INDICES   — NIFTY, BANKNIFTY, …, INDIA VIX
  //   FOREX     — USDINR (and any future currency pairs)
  //   COMMODITY — GOLD, SILVER, CRUDE, …
  function pinCategory(rank) {
    if (rank <= 12) return 'idx';
    if (rank === 13) return 'fx';
    if (rank <= 29) return 'commodity';
    return 'other';
  }
  // ag-Grid renders pinnedTopRowData in array order (no column-sort
  // applied), so this sorted slice IS the effective display order.
  // Each row is tagged with _pinCategory + _pinFirst so getRowClass
  // can paint a divider line at sub-group boundaries.
  const pinnedTopRows = $derived.by(() => {
    if (!showPinned) return [];
    const sorted = unifiedRows.filter(r => r._majorGroup === 'pinned' && !isDetached(r.tradingsymbol))
      .slice().sort((a, b) => {
        const ra = pinRank(a), rb = pinRank(b);
        if (ra !== rb) return ra - rb;
        return String(a.tradingsymbol || '').localeCompare(String(b.tradingsymbol || ''));
      });
    let lastCat = null;
    return sorted.map(r => {
      const cat = pinCategory(pinRank(r));
      const tagged = { ...r, _pinCategory: cat, _pinFirst: cat !== lastCat };
      lastCat = cat;
      return tagged;
    });
  });
  // mainRows hosts the Watchlist + Positions + Holdings + Movers
  // majors below the Pinned strip. Each row carries its major as
  // `_majorGroup`; the sort comparator lays them out in MAJOR_ORDER
  // sequence (watchlist 1 → positions 2 → holdings 3 → movers 4).
  // First row of each major gets `_majorFirst=true` so the row
  // styling can paint a divider above it.
  // ── mainRows sort helpers (module-level pure fns, no reactive deps) ───────
  // Extracted from the $derived.by body to reduce cyclomatic complexity
  // (sort comparator was CC 13; now mainRows derived is CC 3).

  // Sub-group order WITHIN the Movers major — underlying first
  // (most-actively-traded, F&O-eligible names), then large_cap → midcap →
  // smallcap. Unknown / null sub-groups go last.
  const _MOVER_GROUP_ORDER     = { underlying: 0, large_cap: 1, midcap: 2, smallcap: 3 };
  // Direction order: Winners first, Losers second.
  const _MOVER_DIRECTION_ORDER = { winners: 0, losers: 1 };

  function _mrUgKey(r) { return String(r.underlying || r.tradingsymbol || '').toUpperCase(); }
  function _mrTier(r) {
    if (r.kind === 'spot')                       return 0;
    if (r.kind === 'fut' || r.kind === 'mcx')    return 1;
    if (r.kind === 'opt')                        return 2;
    return 3;
  }
  function _mrMgOrder(r) {
    return r._majorGroup === 'movers' ? (_MOVER_GROUP_ORDER[r._moverGroup] ?? 9) : -1;
  }
  function _mrMdOrder(r) {
    return r._majorGroup === 'movers' ? (_MOVER_DIRECTION_ORDER[r._moverDirection] ?? 9) : -1;
  }
  // Sort: major → direction (Movers) → sub-group (Movers) → biggest
  // mover first → underlying-group → anchor-before-options → symbol.
  // Why underlying-group over alphabetic? Anchors (spot/fut stubs) carry
  // tradingsymbol that differs from underlying — sorting by underlying
  // keeps them contiguous with their options block.
  function _compareMainRows(a, b) {
    const moA = a._majorOrder ?? 99, moB = b._majorOrder ?? 99;
    if (moA !== moB) return moA - moB;
    const mdA = _mrMdOrder(a), mdB = _mrMdOrder(b);
    if (mdA !== mdB) return mdA - mdB;
    const mgA = _mrMgOrder(a), mgB = _mrMgOrder(b);
    if (mgA !== mgB) return mgA - mgB;
    if (a._majorGroup === 'movers' && b._majorGroup === 'movers') {
      const pA = Math.abs(Number(a._mover_change_pct) || Number(a.change_pct) || 0);
      const pB = Math.abs(Number(b._mover_change_pct) || Number(b.change_pct) || 0);
      if (pA !== pB) return pB - pA;
    }
    const ua = _mrUgKey(a), ub = _mrUgKey(b);
    if (ua !== ub) {
      const ra = groupOrder[ua] ?? null, rb = groupOrder[ub] ?? null;
      if (ra !== null && rb !== null) return ra - rb;
      if (ra !== null) return -1;
      if (rb !== null) return  1;
      return ua.localeCompare(ub);
    }
    const ta = _mrTier(a), tb = _mrTier(b);
    if (ta !== tb) return ta - tb;
    return String(a.tradingsymbol || '').localeCompare(String(b.tradingsymbol || ''));
  }
  // Annotate first-row divider flags (major / direction / sub-group) in-place.
  function _annotateMainRowFlags(rows) {
    let lastMajor = null, lastMoverDirection = null, lastMoverGroup = null;
    for (const r of rows) {
      r._majorFirst = (r._majorGroup !== lastMajor);
      lastMajor = r._majorGroup;
      if (r._majorGroup === 'movers') {
        r._moverDirectionFirst = (r._moverDirection !== lastMoverDirection);
        lastMoverDirection = r._moverDirection;
        // Reset sub-group tracker when direction flips so the first
        // sub-group of Losers gets its own divider.
        if (r._moverDirectionFirst) lastMoverGroup = null;
        r._moverGroupFirst = (r._moverGroup !== lastMoverGroup);
        lastMoverGroup = r._moverGroup;
      } else {
        r._moverDirectionFirst = false;
        r._moverGroupFirst = false;
      }
    }
  }

  const mainRows = $derived.by(() => {
    const rows = unifiedRows.filter(r => {
      if (r._majorGroup === 'pinned')                       return false;
      if (r._majorGroup === 'watchlist' && !showWatchlist)  return false;
      return true;
    });
    rows.sort(_compareMainRows);
    _annotateMainRowFlags(rows);
    return rows;
  });

  // 6-grid layout — derive each bucket's rows from mainRows /
  // pinnedTopRows so each ag-Grid instance receives exactly the
  // subset it renders. Pinned + Watchlist + Movers Winners + Movers
  // Losers feed the left-style monitoring grids; Positions +
  // Holdings feed the right-style book grids (with TOTAL rows
  // pinned at the bucket's bottom edge).
  const pinnedRows     = $derived(pinnedTopRows);
  // Single-pass bucketing over mainRows. The previous shape had four
  // separate `$derived(mainRows.filter(...))` chains (_allWatchRows,
  // positionsRows, holdingsRows + watchCounts iterated _allWatchRows
  // again), so every mainRows change triggered four full passes.
  // Bucketing in one pass cuts that to a single O(n) walk per
  // mainRows update — meaningful on the initial-paint hot path where
  // mainRows is 100-300 rows wide and 4 filter passes adds up to a
  // visible delay on lower-end devices.
  const _rowBuckets = $derived.by(() => {
    const watch = [];
    const positions = [];
    const holdings = [];
    /** @type {Record<number, number>} */
    const counts = {};
    for (const r of mainRows) {
      const mg = r._majorGroup;
      if (mg === 'watchlist') {
        watch.push(r);
        const id = Number(r.watchlist_list_id);
        if (Number.isFinite(id)) counts[id] = (counts[id] || 0) + 1;
      } else if (mg === 'positions') {
        positions.push(r);
      } else if (mg === 'holdings') {
        holdings.push(r);
      }
    }
    return { watch, positions, holdings, counts };
  });
  const _allWatchRows  = $derived(_rowBuckets.watch);
  // User watchlists — capped at 5 visible tabs (anything beyond can be
  // reached via the Show dropdown). Each list becomes its own top-tab.
  const _userLists = $derived((lists || []).filter(l => !l.is_pinned).slice(0, 5));
  // watchRows now reads topTab directly — when topTab is a list id,
  // filter to that list's rows; when it's 'pinned' the watch grid is
  // hidden so the filter doesn't matter (shows all user-list rows).
  const watchRows = $derived(
    typeof topTab === 'number'
      ? _allWatchRows.filter(r => r.watchlist_list_id === topTab)
      : _allWatchRows
  );
  // Per-tab row counts so the tab pill can show its denominator.
  const watchCounts = $derived(_rowBuckets.counts);
  // Draft rows (payoff-store, display-only) sort to the BOTTOM of the
  // Positions grid, below every real position — 2026-10 operator design
  // decision (misread-risk: a hypothetical row among real money rows is
  // too easy to glance past as real). Pure reshuffle via sortDraftsLast
  // (pulseUnified.js) — does not disturb the real-row order already
  // established by sortUnifiedRows/_compareMainRows above, and sits
  // ABOVE the separate pinnedBottomRowData TOTAL row mechanism (that's
  // not part of this array at all — see positionsTotalRows below).
  // NOTE: ag-Grid's own postSortRows hook (pairGroupPostSort, wired in
  // mountGrid()) re-sorts on every setGridOption call — it has its OWN
  // matching draft-last partition (pulseGridSetup.js) so it doesn't
  // silently undo this reshuffle by re-grouping a draft into its real
  // underlying's block.
  const positionsRows = $derived.by(() => {
    const sorted = sortDraftsLast(_rowBuckets.positions);
    // Re-stamp _majorFirst (2026-10 fix) — _annotateMainRowFlags set this
    // flag once, globally, over the FULL mainRows list (watch+positions+
    // holdings+movers); sortDraftsLast can relocate whichever row
    // originally held it. This array only ever contains _majorGroup ===
    // 'positions' rows, so "index 0 of THIS array" is the only correct
    // definition of "first positions row" for the amber top-border
    // divider _majorFirst drives (getRowClass). Safe to mutate directly
    // — these row objects never render in any other grid.
    for (let i = 0; i < sorted.length; i++) sorted[i]._majorFirst = (i === 0);
    return sorted;
  });
  const holdingsRows   = $derived(_rowBuckets.holdings);
  // Set of watchlist list-ids that are flagged `is_global`. Hoisted out
  // of `symRenderer` so the per-row `lists.find(l => l.id === ... &&
  // l.is_global)` linear scan becomes an O(1) `Set.has()`. With ~50
  // visible rows × multiple SSE-triggered `refreshCells` per second,
  // this turns ~50 walks/tick into one walk per `lists` change.
  const _globalListIds = $derived(
    new Set((lists || []).filter(l => l?.is_global).map(l => l.id))
  );
  // Set of underlying symbols where the operator currently has any
  // OPEN option/future position (qty != 0). Feeds the holdings lot
  // chip: amber chip → underlying already has live derivative
  // exposure (covered call / hedge / spread in play); green chip →
  // clean F&O underlying with no derivative position yet. The check
  // walks the raw `positions` array (not positionsRows, which is the
  // unified-grid view) so it sees every option/future contract the
  // operator holds, parsed via the instruments cache for the
  // underlying name.
  const _underlyingsWithActivePositions = $derived.by(() => {
    const set = new Set();
    if (!getInstrument) return set;
    for (const p of positions) {
      const qty = Number(p?.quantity ?? p?.qty_pos ?? 0);
      if (!qty) continue;
      const sym = String(p?.tradingsymbol || p?.symbol || '').toUpperCase();
      if (!sym) continue;
      const inst = getInstrument(sym);
      const u = inst?.u ? String(inst.u).toUpperCase() : '';
      if (u) set.add(u);
    }
    return set;
  });
  // Sub-group tabs on the Winners + Losers grids — each grid scopes
  // to one of five universes:
  //   underlying → major indices (NIFTY 50, BANKNIFTY, etc.)
  //   large_cap  → F&O-eligible stocks
  //   midcap     → Nifty Midcap 100
  //   smallcap   → Nifty Smallcap 100
  //   holdings   → operator's own holdings rows (only relevant when
  //                  an account is picked; otherwise empty)
  // Every tab caps at top 10 by |change_pct| so the grid stays
  // scan-tight; long-tail names trail off the visible window.
  // Holdings tab retired per operator request — Winners/Losers focus
  // on the market scan; operator's own book lives on the right column.
  const MOVER_TABS = /** @type {const} */ (['underlying', 'large_cap', 'midcap', 'smallcap']);
  /** @typedef {'underlying'|'large_cap'|'midcap'|'smallcap'} MoverTab */
  const _MOVER_TOP_N = 10;
  const MOVER_TAB_LABEL = /** @type {Record<MoverTab,string>} */ ({
    underlying: 'Underlying',
    large_cap:  'L.Cap',
    midcap:     'M.Cap',
    smallcap:   'S.Cap',
  });
  // Per-tab denominator badges. Counts mirror the full pool (NOT
  // the top-N slice) so the operator sees how many candidates
  // exist before the cap kicks in. Declared FIRST because the
  // effective-tab deriveds below reference them.
  /** @param {'winners'|'losers'} direction */
  function _tabCounts(direction) {
    const out = { underlying: 0, large_cap: 0, midcap: 0, smallcap: 0 };
    for (const r of mainRows) {
      if (r._majorGroup !== 'movers') continue;
      if (r._moverDirection !== direction) continue;
      // A symbol may belong to multiple tabs (_moverGroups is an array).
      // Increment every tab it belongs to so counts reflect true coverage.
      const gs = /** @type {string[]} */ (r._moverGroups ?? [r._moverGroup].filter(Boolean));
      for (const g of gs) {
        if (g === 'underlying' || g === 'large_cap' || g === 'midcap' || g === 'smallcap') {
          out[g]++;
        }
      }
    }
    return out;
  }
  const winnerCounts = $derived(_tabCounts('winners'));
  const loserCounts  = $derived(_tabCounts('losers'));

  // null = auto-select (system picks the tab with the most rows).
  // Once the operator clicks a tab the selection is "locked" to that tab.
  let winTab  = $state(/** @type {MoverTab|null} */ (null));
  let loseTab = $state(/** @type {MoverTab|null} */ (null));

  /** Auto-pick the tab with the highest candidate count for a direction.
   *  Falls back to 'underlying' when all counts are zero. */
  function _bestTab(counts) {
    /** @type {MoverTab} */
    let best = 'underlying';
    let max  = -1;
    for (const t of MOVER_TABS) {
      const c = counts[t] ?? 0;
      if (c > max) { max = c; best = /** @type {MoverTab} */ (t); }
    }
    return best;
  }
  const _effWinTab  = $derived(winTab  ?? _bestTab(winnerCounts));
  const _effLoseTab = $derived(loseTab ?? _bestTab(loserCounts));

  // Top-N filter for a direction × tab. All tabs draw from the
  // movers fetch (Holdings tab retired — operator's book lives
  // in the right column's Holdings card).
  /** @param {'winners'|'losers'} direction
   *  @param {MoverTab} tab */
  function _topRowsFor(direction, tab) {
    // A symbol may belong to multiple tabs. Use _moverGroups (array)
    // when available; fall back to legacy _moverGroup for old cached rows.
    const pool = mainRows.filter(r =>
      r._majorGroup === 'movers'
      && r._moverDirection === direction
      && (r._moverGroups
          ? r._moverGroups.includes(tab)
          : r._moverGroup === tab));
    return pool
      .slice()
      .sort((a, b) => {
        const pA = Math.abs(Number(a._mover_change_pct) || Number(a.change_pct) || 0);
        const pB = Math.abs(Number(b._mover_change_pct) || Number(b.change_pct) || 0);
        if (pA !== pB) return pB - pA;
        // Stable tie-break: tradingsymbol prevents row shuffling when
        // two symbols have equal |change_pct| (common during closed hours
        // when symbolStore publishers may produce subtly different
        // floating-point values across polls).
        return String(a.tradingsymbol || '').localeCompare(String(b.tradingsymbol || ''));
      })
      .slice(0, _MOVER_TOP_N);
  }
  const winRows  = $derived(_topRowsFor('winners', _effWinTab));
  const loseRows = $derived(_topRowsFor('losers',  _effLoseTab));

  // ── _totalsRowFor ────────────────────────────────────────────────
  // TOTAL row for one major (positions / holdings). Thin wrapper around
  // pulseUnified.js's pure totalsRowFor/accumTotalsRow/blankTotalsAcc
  // (extracted 2026-10 Part A so the TOTAL-row math — including the
  // per-symbol Exp P&L dedup guard, see totalsRowFor's own docstring —
  // is Vitest-reachable without mounting this component). MUST always be
  // called with `positionsRows`/`holdingsRows` (the real per-account rows).
  function _totalsRowFor(rows, major, label) {
    return totalsRowFor(rows, major, label, _filteredExpPnlByKey);
  }
  const positionsTotalRows = $derived.by(() => {
    const t = _totalsRowFor(positionsRows, 'positions', 'TOTAL Positions');
    return t ? [t] : [];
  });
  const holdingsTotalRows = $derived.by(() => {
    const t = _totalsRowFor(holdingsRows, 'holdings', 'TOTAL Holdings');
    return t ? [t] : [];
  });

  // ── Draft-row bulk selection (2026-10 round 2; gesture reversed 2026-10-22
  // context-menu unification) ───────────────────────────────────────────
  // Operator can select SPECIFIC draft rows and clear only those — NOT a
  // single unconditional "clear everything" button (payoffDrafts.clear()
  // is deliberately never called here). Ids are the real backend draft id
  // (payoffDrafts entry.id, a number) — same value carried on each draft
  // row as `draftId`.
  //
  // Selection entry point is the unified context menu's "Select for
  // clear" item — long-press (touch, see _bindDraftTouchLongPress) or
  // right-click (desktop, see the onCellContextMenu branch in
  // makeBucketGrid) on a draft row now OPENS THAT MENU, same as every
  // other row type, rather than toggling selection directly (the round-2
  // behaviour this reverses). The old per-row `.draft-select-cb` checkbox
  // is still gone. Once at least one draft is selected, a plain click on
  // ANY OTHER draft row toggles its membership too (see handleRowClick)
  // instead of opening the promote-to-real ticket, so the operator can
  // multi-select without reopening the menu per row.
  let _selectedDraftIds = $state(/** @type {Set<number>} */ (new Set()));
  const _draftRowsPresent = $derived(positionsRows.some(r => r.source === 'draft'));
  // Prune selections that no longer correspond to a live draft (removed
  // elsewhere — derivatives page's own × button, or executed as a real
  // order) so the header count never shows a stale, un-removable id.
  $effect(() => {
    const liveIds = new Set([...payoffDrafts.value.keys()]);
    if (_selectedDraftIds.size === 0) return;
    let changed = false;
    const next = new Set();
    for (const id of _selectedDraftIds) {
      if (liveIds.has(id)) next.add(id);
      else changed = true;
    }
    if (changed) _selectedDraftIds = next;
  });
  function _toggleDraftSelected(/** @type {number} */ id) {
    const next = new Set(_selectedDraftIds);
    if (next.has(id)) next.delete(id); else next.add(id);
    _selectedDraftIds = next;
  }
  async function _clearSelectedDrafts() {
    const ids = [..._selectedDraftIds];
    if (!ids.length) return;
    _selectedDraftIds = new Set();
    // Redraw immediately so the `.draft-row-selected` tint clears from
    // every row right away (getRowClass only re-evaluates on redraw, see
    // _toggleDraftSelectedAndRedraw) — without this, a draft whose
    // `remove()` below fails (network blip) stays in the grid still
    // visually "selected" even though _selectedDraftIds is now empty,
    // until some unrelated poll happens to trigger the next redraw.
    try { gridPositions?.redrawRows(); } catch (_) {}
    await Promise.all(ids.map(id => payoffDrafts.remove(id)));
  }

  // Mobile breakpoint tracker — matches the Tailwind `lg:` 1024 px
  // cutoff the rest of the app uses. Cards on desktop fill the
  // available viewport height via flex; cards on mobile collapse
  // when their bucket is empty so the operator's scroll length
  // doesn't bloat with header-only stubs before market open.
  let _isMobile = $state(false);
  if (typeof window !== 'undefined') {
    onMount(() => {
      const mq = window.matchMedia('(max-width: 1023px)');
      _isMobile = mq.matches;
      const onChange = (/** @type {MediaQueryListEvent} */ e) => { _isMobile = e.matches; };
      mq.addEventListener('change', onChange);
      return () => mq.removeEventListener('change', onChange);
    });
  }

  // Winner/loser counts kept for the per-tab badge in the card header.
  const _winnersTotal = $derived(
    winnerCounts.underlying + winnerCounts.large_cap
    + winnerCounts.midcap + winnerCounts.smallcap);
  const _losersTotal = $derived(
    loserCounts.underlying + loserCounts.large_cap
    + loserCounts.midcap + loserCounts.smallcap);

  // Desktop proportional sizing — each bucket's flex-grow is proportional
  // to its visible row count so taller buckets claim more column height.
  // Minimum of 1 keeps empty buckets from collapsing to zero; collapsed
  // buckets intentionally keep their weight (the header stays visible).
  // PinWatch shows either pinnedRows or watchRows depending on topTab.
  const _bRowsPinWatch  = $derived(Math.max(1,
    topTab === 'pinned' ? pinnedRows.length : watchRows.length));
  const _bRowsWinners   = $derived(Math.max(1, winRows.length));
  const _bRowsLosers    = $derived(Math.max(1, loseRows.length));
  // +1 for the pinned TOTAL row at the bottom of each book grid.
  const _bRowsPositions = $derived(Math.max(1, positionsRows.length + 1));
  const _bRowsHoldings  = $derived(Math.max(1, holdingsRows.length  + 1));

  // Compact "DD Mon HH:MM IST" label for the movers closed-hours snapshot.
  // Non-null only when the backend returned a persisted off-hours snapshot;
  // null during live market hours (no "as of" caveat needed).
  const _moversAsOf = $derived.by(() => {
    const ts = moversSnapshotAt.value;
    if (!ts) return null;
    try {
      const d = new Date(ts);
      if (isNaN(d.getTime())) return null;
      const datePart = d.toLocaleDateString('en-GB', {
        day: '2-digit', month: 'short', timeZone: 'Asia/Kolkata',
      });
      const timePart = logTimeIst(ts).slice(0, 5); // HH:MM only
      return `${datePart} ${timePart} IST`;
    } catch (_) { return null; }
  });
  $effect(() => { moversAsOf = _moversAsOf; });

  // One effect per grid — Svelte 5 reactivity tracks the closed-over
  // derivation so any source change automatically pushes fresh row
  // data without us having to re-bundle effects.
  $effect(() => { if (gridPinnedReady && gridPinned) {
    const rows = pinnedRows;
    untrack(() => {
      gridPinned.setGridOption('rowData', rows);
      try { gridPinned.refreshCells({ columns: ['left_change_pct'], force: true }); } catch (_) {}
      setTimeout(() => { try { gridPinned.refreshCells({ columns: ['left_change_pct'], force: true }); } catch (_) {} }, 400);
    });
  } });
  $effect(() => { if (gridWatchReady && gridWatch) {
    const rows = watchRows;
    untrack(() => {
      gridWatch.setGridOption('rowData', rows);
      try { gridWatch.refreshCells({ columns: ['left_change_pct'], force: true }); } catch (_) {}
      setTimeout(() => { try { gridWatch.refreshCells({ columns: ['left_change_pct'], force: true }); } catch (_) {} }, 400);
    });
  } });
  $effect(() => { if (gridPositionsReady && gridPositions) {
    // Read reactive deps BEFORE untrack so the effect re-fires on changes.
    const pRows      = positionsRows;
    const pTotalRows = positionsTotalRows;
    untrack(() => {
      // Tick-flash: call _mpFlash.update() for each row's P&L fields before
      // writing rowData. Wrapped in untrack() to prevent the $state write
      // inside flash.update() from registering as a dep and looping.
      for (const r of pRows) {
        if (r._isTotal) continue;
        const sym = r.tradingsymbol;
        if (!sym) continue;
        if (r.day_pnl     != null) _mpFlash.update(`${sym}:day_pnl`,     Number(r.day_pnl));
        if (r.pnl         != null) _mpFlash.update(`${sym}:pnl`,         Number(r.pnl));
        if (r.change_pct  != null) _mpFlash.update(`${sym}:change_pct`,  Number(r.change_pct));
        // Chg% flash reinstated (2026-10-19, operator: "ltp and chg% should
        // flash") — `day_pnl_pct` is never itself a row field (purely
        // grid-computed by pulseColumns.js's `_dayPnlPctValueGetter` from
        // day_pnl/_prev_market_value), so the old `r.day_pnl_pct != null`
        // check here was always false and this update() never actually
        // fired. Compute the SAME value the column displays, and key by the
        // row's own unique identity (`r.key`, e.g. "SYM::ACCT__pos") rather
        // than bare symbol — the Positions grid is one row per account
        // (2026-10-17), so two accounts holding the same symbol would
        // otherwise collide their writes onto one shared baseline.
        if (r.key) _mpFlash.update(`${r.key}:day_pnl_pct`, dayChangePct(r.day_pnl, Math.abs(Number(r._prev_market_value) || 0)));
      }
      gridPositions.setGridOption('rowData', pRows);
      _lastPositionsTotalRows = pTotalRows;
      _applyPinnedTotal(gridPositions, pTotalRows);
      // Force a refreshCells pass so cellClass callbacks re-evaluate the
      // flash state set above. Deferred 0ms so ag-Grid's own row-data
      // transaction finishes first; second refresh at +400ms clears flash.
      try { gridPositions.refreshCells({ columns: ['day_pnl', 'pnl', 'day_pnl_pct'], force: true }); } catch (_) {}
      setTimeout(() => {
        try { gridPositions.refreshCells({ columns: ['day_pnl', 'pnl', 'day_pnl_pct'], force: true }); } catch (_) {}
      }, 400);
    });
  } });
  $effect(() => { if (gridHoldingsReady && gridHoldings) {
    // Same pattern for holdings P&L flash.
    const hRows      = holdingsRows;
    const hTotalRows = holdingsTotalRows;
    untrack(() => {
      for (const r of hRows) {
        if (r._isTotal) continue;
        const sym = r.tradingsymbol;
        if (!sym) continue;
        if (r.day_pnl     != null) _mpFlash.update(`${sym}:day_pnl`,     Number(r.day_pnl));
        if (r.pnl         != null) _mpFlash.update(`${sym}:pnl`,         Number(r.pnl));
        if (r.change_pct  != null) _mpFlash.update(`${sym}:change_pct`,  Number(r.change_pct));
        // Chg% flash reinstated — same fix as the positions loop above
        // (key by r.key, compute the same value the column displays).
        // Holdings rows have no account suffix in their key, so this is
        // equivalent to the old sym-based key for this bucket — just precise.
        if (r.key) _mpFlash.update(`${r.key}:day_pnl_pct`, dayChangePct(r.day_pnl, Math.abs(Number(r._prev_market_value) || 0)));
      }
      gridHoldings.setGridOption('rowData', hRows);
      _lastHoldingsTotalRows = hTotalRows;
      _applyPinnedTotal(gridHoldings, hTotalRows);
      try { gridHoldings.refreshCells({ columns: ['day_pnl', 'pnl', 'day_pnl_pct'], force: true }); } catch (_) {}
      setTimeout(() => {
        try { gridHoldings.refreshCells({ columns: ['day_pnl', 'pnl', 'day_pnl_pct'], force: true }); } catch (_) {}
      }, 400);
    });
  } });
  $effect(() => { if (gridWinReady && gridWin) {
  const rows = winRows;
  untrack(() => {
    for (const r of rows) {
      const sym = r.tradingsymbol;
      if (!sym || r._isTotal) continue;
      if (r.change_pct != null) _mpFlash.update(`${sym}:change_pct`, Number(r.change_pct));
    }
    gridWin.setGridOption('rowData', rows);
  });
} });
  $effect(() => { if (gridLoseReady && gridLose) {
  const rows = loseRows;
  untrack(() => {
    for (const r of rows) {
      const sym = r.tradingsymbol;
      if (!sym || r._isTotal) continue;
      if (r.change_pct != null) _mpFlash.update(`${sym}:change_pct`, Number(r.change_pct));
    }
    gridLose.setGridOption('rowData', rows);
  });
} });

  // ag-Grid doesn't observe $state reads inside cell renderers, so
  // sparkline updates after the row data has stabilised won't trigger
  // a re-render on their own. Explicitly refresh the Curve column
  // whenever the sparklines map changes. Live LTP tail updates are
  // handled by the separate RAF-debounced effect below (it also
  // refreshes the sparkline column via _liveLtpSnap → sparkRenderer).
  $effect(() => {
    sparklines;
    // Refresh the Curve column only on grids that are currently visible.
    if (gridPinnedReady    && gridPinned    && topTab === 'pinned')    gridPinned.refreshCells({ columns: ['sparkline'], force: true });
    if (gridWatchReady     && gridWatch     && typeof topTab === 'number') gridWatch.refreshCells({ columns: ['sparkline'], force: true });
    if (gridPositionsReady && gridPositions && showPositions)          gridPositions.refreshCells({ columns: ['sparkline'], force: true });
    if (gridHoldingsReady  && gridHoldings  && showHoldings)           gridHoldings.refreshCells({ columns: ['sparkline'], force: true });
    if (gridWinReady       && gridWin       && showWinners)            gridWin.refreshCells({ columns: ['sparkline'], force: true });
    if (gridLoseReady      && gridLose      && showLosers)             gridLose.refreshCells({ columns: ['sparkline'], force: true });
  });

  // Refresh both the LTP column and sparkline tail whenever the SSE
  // stream delivers new tick values. Throttled to 4 Hz (250 ms minimum
  // gap) and diff-gated: if all LTP values are identical to the last
  // paint we skip the refreshCells call entirely.
  //
  // Prior approach: rAF-debounce (~60 Hz cap) fired on every $state
  // change regardless of whether any price actually changed. At ~93
  // SSE ticks/sec that was 60 × 6 = 360 refreshCells calls/sec even
  // during a flat market. The 250 ms floor caps it at 4 × 6 = 24
  // calls/sec; the diff-gate cuts it to 0 when the stream is idle.
  let _lastPaintedSnap = /** @type {Record<string, number>} */ ({});
  let _ltpPaintTimer   = /** @type {ReturnType<typeof setTimeout>|null} */ (null);
  const _LTP_PAINT_MS  = 250; // 4 Hz
  // Symbols touched by _refreshLtpSnapIncremental since the last paint —
  // a paint timer coalesces several 50ms flushes, so this accumulates
  // across all of them (cleared only at paint time) rather than losing
  // earlier flushes' changes the way a per-flush-only set would.
  let _changedSincePaint = /** @type {Set<string>} */ (new Set());
  // B1 — symbols whose LTP just changed; cleared after animation window.
  // Two sets so the LTP cell can flash GREEN on tick-up vs RED on tick-down.
  // Slice AS audit defect: the prior single-set + amber `ltp-flash` lost
  // direction information on the product's highest-frequency cell. Pro
  // terminals (Bloomberg, IBKR) always split.
  //
  // TICK-BUS MIGRATION (2026-07): _ltpFlashUp/Down are now fed by the
  // tickBus subscriber (onMount below) rather than by the $effect diff.
  // The $effect retains the shimmer + refreshCells cascade path.
  let _ltpFlashUp   = $state(/** @type {Set<string>} */ (new Set()));
  let _ltpFlashDown = $state(/** @type {Set<string>} */ (new Set()));
  // Per-sym clearance timers for tickBus-fed flash (avoids wiping the
  // whole set when one symbol clears — prevents flicker when multiple
  // symbols have staggered 300ms windows).
  const _ltpFlashTimers = /** @type {Map<string, ReturnType<typeof setTimeout>>} */ (new Map());
  let _flashRefreshTimer = /** @type {ReturnType<typeof setTimeout>|null} */ (null);
  /** @type {(() => void) | null} */
  let _tickBusUnsub = null;

  const _scheduleIdle = (cb) => {
    if (typeof window !== 'undefined'
        && typeof window.requestIdleCallback === 'function') {
      window.requestIdleCallback(cb, { timeout: 500 });
    } else {
      setTimeout(cb, 1);
    }
  };

  // Coalesces all tick-driven refreshCells calls into a single 50ms window.
  // At 8-12 Hz with 20-50 symbols, firing refreshCells immediately per tick
  // saturates the JS main thread. The debounce ensures at most 20 redraws/sec.
  function _scheduleFlashRefresh() {
    if (_flashRefreshTimer) return;
    _flashRefreshTimer = setTimeout(() => {
      _flashRefreshTimer = null;
      const cols = ['ltp', 'sparkline', 'day_pnl_pct', 'cur_val'];
      if (gridPinnedReady && gridPinned && topTab === 'pinned')
        try { gridPinned.refreshCells({ columns: ['ltp', 'sparkline'], force: true }); } catch (_) {}
      if (gridWatchReady && gridWatch && typeof topTab === 'number')
        try { gridWatch.refreshCells({ columns: ['ltp', 'sparkline'], force: true }); } catch (_) {}
      if (gridPositionsReady && gridPositions && showPositions)
        try { gridPositions.refreshCells({ columns: cols, force: true }); } catch (_) {}
      if (gridHoldingsReady && gridHoldings && showHoldings)
        try { gridHoldings.refreshCells({ columns: cols, force: true }); } catch (_) {}
      if (gridWinReady && gridWin && showWinners)
        try { gridWin.refreshCells({ columns: cols, force: true }); } catch (_) {}
      if (gridLoseReady && gridLose && showLosers)
        try { gridLose.refreshCells({ columns: cols, force: true }); } catch (_) {}
    }, 50);
  }

  $effect(() => {
    // Reactive subscribe — 2026-10 perf fix: _liveLtpSnap is now ONLY
    // reassigned by _refreshLtpSnapIncremental/_buildLtpSnap when
    // something genuinely changed (copy-on-write; see their own doc
    // comments), so this effect firing at all already IS the "changed"
    // signal — the former full Object.keys(snap) diff-scan against
    // _lastPaintedSnap on every re-run is no longer needed.
    void _liveLtpSnap;

    // Throttle: schedule one paint at most every _LTP_PAINT_MS.
    if (_ltpPaintTimer) return;
    // Schedule via requestIdleCallback so the heavy ag-Grid refreshCells
    // batch runs only when the main thread is idle. Click handlers and
    // input dispatch jump the queue ahead of this work. Timeout 500ms
    // forces the paint even on a saturated thread so cells don't go
    // stale during heavy tick bursts. Safari fallback: setTimeout with
    // a minimal delay so the work still yields one tick.
    _ltpPaintTimer = setTimeout(() => {
      _ltpPaintTimer = null;
      // Determine which symbols had an LTP change in this paint batch
      // so the cascade refresh only repaints cells that actually changed.
      // _changedSincePaint accumulates across every 50ms flush this paint
      // timer coalesced (bounded to O(dirty), not O(whole map)) — same
      // semantics as the old Object.keys(cur) scan (skip a symbol with no
      // PRIOR painted value — i.e. brand new since the last paint — same
      // as the original `p === undefined → continue`).
      const prev = _lastPaintedSnap;
      const cur  = _liveLtpSnap;
      let hasCascade = false;
      for (const k of _changedSincePaint) {
        const p = prev[k];
        if (p === undefined) continue;
        if (cur[k] !== p) { hasCascade = true; break; }
      }
      _changedSincePaint = new Set();
      // Alias, not spread: _refreshLtpSnapIncremental/_buildLtpSnap never
      // mutate an already-published _liveLtpSnap object in place — every
      // update builds a fresh object before reassigning — so it's safe
      // for _lastPaintedSnap to hold the SAME reference going forward.
      _lastPaintedSnap = cur;
      // Defer the actual ag-Grid refresh batch until the main thread
      // is idle so clicks always jump the queue. The flash class
      // assignments (now driven by tickBus subscriber) already happened
      // synchronously — only the expensive grid work runs on idle.
      // Part B cascade: when any symbol's LTP changed, also repaint
      // derived columns whose cellClass callbacks check _ltpFlashUp/Down.
      // Cascade: Day P&L + P&L (absolute). Day % and P&L % no longer flash,
      // so they are excluded from the force-repaint list.
      _scheduleIdle(() => {
        const _ltpCols = ['ltp', 'sparkline'];
        const _cascadeCols = hasCascade
          ? ['ltp', 'sparkline', 'day_pnl', 'pnl', 'cur_val']
          : _ltpCols;
        if (gridPinnedReady    && gridPinned    && topTab === 'pinned')    gridPinned.refreshCells({ columns: _ltpCols, force: true });
        if (gridWatchReady     && gridWatch     && typeof topTab === 'number') gridWatch.refreshCells({ columns: _ltpCols, force: true });
        if (gridPositionsReady && gridPositions && showPositions)          gridPositions.refreshCells({ columns: _cascadeCols, force: true });
        if (gridHoldingsReady  && gridHoldings  && showHoldings)           gridHoldings.refreshCells({ columns: _cascadeCols, force: true });
        if (gridWinReady       && gridWin       && showWinners)            gridWin.refreshCells({ columns: _ltpCols, force: true });
        if (gridLoseReady      && gridLose      && showLosers)             gridLose.refreshCells({ columns: _ltpCols, force: true });
      });
    }, _LTP_PAINT_MS);
  });

  // Per-source summary derivations for the two separate summary grids.
  // Account picker scopes the body rows; TOTAL pinned at the bottom.
  function isTotalRow(r) { return r && r.account === 'TOTAL'; }

  // Positions Summary — Day P&L + Day % + P&L per account.
  //
  // P&L (`pnl`) passes through from backend `/api/positions`'s per-account +
  // TOTAL summary rows unchanged. TOTAL is dropped when an account filter is
  // active because it reflects every account, not the filtered subset.
  //
  // Day P&L is re-sourced from portfolioStore (via positionsDayPnlStore, the
  // shim that delegates to portfolioStore.positions.byAccount/.total) so the
  // pinned per-account rows always reconcile with the pinned TOTAL row — both
  // draw from the exact same live-tick-adjusted aggregate, the same pattern
  // already used for the holdings summary below. `byAccount` keys are
  // UPPERCASE (portfolioStore normalises `String(p.account).toUpperCase()`)
  // — match that here rather than trusting the backend row's raw casing.
  // No backend day_change_val fallback: mixing sources here would
  // reintroduce the exact per-account/TOTAL mismatch this fix eliminates —
  // an account with no live position row simply has 0 Day P&L.
  // day_change_percentage is recomputed from the re-sourced day_pnl (not
  // passed through from the backend row) so it stays consistent with the
  // new Day P&L value in the same row rather than reflecting the backend's
  // now-superseded figure.
  const positionsSummaryData = $derived.by(() => {
    if (!showSummary || !selectedSources.includes('positions')) return [];
    const filterActive = positionsAccounts && positionsAccounts.length > 0;
    return positionsSummary
      .filter(r => {
        if (!r?.account) return false;
        if (r.account === 'TOTAL') return !filterActive;
        return _includesPosAcct(r.account);
      })
      .map(r => {
        const day_pnl = positionsDayPnlStore.byAccount[String(r.account).toUpperCase()] ?? 0;
        // Carry the per-account |close × qty| sum through so the
        // filtered-subset synthesised TOTAL can derive a proper
        // Day % (Σday_pnl / Σday_prev_val × 100).
        const day_prev_val = Number(r.day_prev_val) || 0;
        return {
          account: r.account,
          day_pnl,
          pnl: Number(r.pnl) || 0,
          day_change_percentage: dayChangePct(day_pnl, day_prev_val),
          day_prev_val,
        };
      });
  });

  // Holdings Summary — Day P&L + Day % + P&L + P&L % + Cur Val + Inv Val per account.
  //
  // Pass-through for the same reason as positions above: backend's
  // `day_change_percentage` uses the (cur_val − day_change_val) denominator
  // (yesterday's value), matching `PerformancePage.makeHoldingsTotals`.
  // The frontend used to divide by `inv_val` instead, which gave a
  // different number for the same column on the same screen.
  //
  // WHY `r.day_change_val` is read directly here (not via baseDayPnlForPosition):
  // `r` is a HoldingsSummaryRow — a per-account aggregate from
  // _build_holdings_summary() in backend/api/routes/holdings.py. Holdings do
  // not carry `overnight_quantity` (baseDayPnlForPosition is a positions-only
  // helper). Holdings Day P&L is broker-computed (pnl − (close − cost) × qty)
  // and arrives already correct; no backstop override is needed or applicable.
  const holdingsSummaryData = $derived.by(() => {
    if (!showSummary || !selectedSources.includes('holdings')) return [];
    const filterActive = holdingsAccounts && holdingsAccounts.length > 0;
    return holdingsSummary
      .filter(r => {
        if (!r?.account) return false;
        // Backend TOTAL is the all-accounts sum — keep when no filter
        // is active so the operator sees the firm-wide number. When a
        // filter is active, drop it and compute a filtered TOTAL below
        // (operator request: "the holdings grid should continue to
        // show total row when accounts are filtered").
        if (r.account === 'TOTAL') return !filterActive;
        return _includesHoldAcct(r.account);
      })
      .map(r => ({
        account: r.account,
        day_pnl: holdingsDayPnlStore.byAccount[r.account] ?? (Number(r.day_change_val) || 0),
        pnl:     Number(r.pnl)            || 0,
        cur_val: Number(r.cur_val)        || 0,
        inv_val: Number(r.inv_val)        || 0,
        day_change_percentage: r.day_change_percentage ?? null,
        pnl_percentage:        r.pnl_percentage        ?? null,
      }));
  });

  // Sum body rows into a synthesised TOTAL — used when an account
  // filter is active and the backend's all-accounts TOTAL row is
  // therefore irrelevant.
  //   - Holdings carry cur_val + inv_val; Day % = day_pnl/(cur_val−day_pnl),
  //     P&L % = pnl/inv_val. Matches PerformancePage + backend.
  //   - Positions carry day_prev_val (|close × qty| sum); Day % =
  //     day_pnl / day_prev_val × 100. Matches backend positions.py
  //     summary derivation cell-for-cell.
  // Missing-field branches return null so the grid renders an em-dash
  // rather than NaN.
  function _synthesiseTotalRow(/** @type {any[]} */ rows) {
    const t = {
      account: 'TOTAL',
      day_pnl: 0, pnl: 0, cur_val: 0, inv_val: 0, day_prev_val: 0,
      day_change_percentage: null, pnl_percentage: null,
    };
    for (const r of rows) {
      t.day_pnl      += Number(r.day_pnl)      || 0;
      t.pnl          += Number(r.pnl)          || 0;
      t.cur_val      += Number(r.cur_val)      || 0;
      t.inv_val      += Number(r.inv_val)      || 0;
      t.day_prev_val += Number(r.day_prev_val) || 0;
    }
    // Holdings path — cur_val / inv_val available.
    if (t.cur_val > 0 || t.inv_val > 0) {
      const yest = t.cur_val - t.day_pnl;
      t.day_change_percentage = (yest > 0) ? (t.day_pnl / yest) * 100 : null;
      t.pnl_percentage        = (t.inv_val > 0) ? (t.pnl / t.inv_val) * 100 : null;
    }
    // Positions path — day_prev_val carries the absolute-notional sum
    // backend already computed per account. Σday_pnl / Σday_prev_val is
    // exactly what backend's TOTAL row uses.
    else if (t.day_prev_val > 0) {
      t.day_change_percentage = dayChangePct(t.day_pnl, t.day_prev_val);
    }
    return t;
  }

  const positionsSummaryBody  = $derived(
    positionsSummaryData.filter(r => !isTotalRow(r) && _includesPosAcct(r.account))
  );
  const positionsSummaryTotal = $derived.by(() => {
    const filterActive = positionsAccounts && positionsAccounts.length > 0;
    // Backend TOTAL when no filter; synthesised TOTAL across the
    // filtered body when filter is active. Operator always sees a
    // TOTAL row pinned at the bottom.
    return filterActive
      ? [_synthesiseTotalRow(positionsSummaryBody)]
      : positionsSummaryData.filter(isTotalRow);
  });

  const holdingsSummaryBody  = $derived(
    holdingsSummaryData.filter(r => !isTotalRow(r) && _includesHoldAcct(r.account))
  );
  const holdingsSummaryTotal = $derived.by(() => {
    const filterActive = holdingsAccounts && holdingsAccounts.length > 0;
    return filterActive
      ? [_synthesiseTotalRow(holdingsSummaryBody)]
      : holdingsSummaryData.filter(isTotalRow);
  });

  $effect(() => {
    if (!positionsSummaryReady || !positionsSummaryGrid) return;
    positionsSummaryGrid.setGridOption('rowData', positionsSummaryBody);
    positionsSummaryGrid.setGridOption('pinnedBottomRowData', positionsSummaryTotal);
  });

  $effect(() => {
    if (!holdingsSummaryReady || !holdingsSummaryGrid) return;
    holdingsSummaryGrid.setGridOption('rowData', holdingsSummaryBody);
    holdingsSummaryGrid.setGridOption('pinnedBottomRowData', holdingsSummaryTotal);
  });

  // Per-account cash debited on currently-held long options — same
  // derivation the strip uses, but bucketed by account. For each long
  // CE/PE position row:
  //   num_lots = quantity / lot_size
  //   cash    = average_price × lot_size × num_lots
  // (mathematically equivalent to avg × qty, but explicit so the
  // formula matches the operator's mental model and stays correct
  // for any adapter that surfaces qty in lots).
  const longOptCashByAccount = $derived.by(() => {
    /** @type {Record<string, number>} */
    const m = {};
    let total = 0;
    for (const p of positions) {
      const sym = String(p?.tradingsymbol || '').toUpperCase();
      if (!(sym.endsWith('CE') || sym.endsWith('PE'))) continue;
      const rawQty = Number(p?.quantity) || 0;
      if (rawQty <= 0) continue;
      const qty = Math.abs(rawQty);
      const avg = Number(p?.average_price) || 0;
      const inst    = getInstrument?.(sym);
      const lotSize = Number(inst?.ls) || 0;
      const v = lotSize > 0
        ? avg * lotSize * (qty / lotSize)
        : avg * qty;  // fallback when instruments cache cold
      const a = String(p?.account || '');
      if (a) m[a] = (m[a] || 0) + v;
      total += v;
    }
    m.TOTAL = total;
    return m;
  });

  const scopedFunds = $derived.by(() => {
    // Funds isn't owned by either Positions or Holdings — scope by
    // the UNION of both pickers so an account selected in either
    // card shows up here. Empty + empty = all.
    const list = funds.filter(r => isTotalRow(r) || _includesFundsAcct(r.account));
    // Inject _long_opt_cash so the grid's `cash_total` valueGetter
    // can pick it up without poking back into the positions array.
    return list.map(r => ({
      ...r,
      _long_opt_cash: longOptCashByAccount[String(r.account || '')] || 0,
    }));
  });

  $effect(() => {
    if (!fundsReady || !fundsGrid) return;
    const body  = scopedFunds.filter(r => !isTotalRow(r));
    const total = scopedFunds.filter(isTotalRow);
    fundsGrid.setGridOption('rowData', body);
    fundsGrid.setGridOption('pinnedBottomRowData', total);
  });

  onDestroy(() => {
    _unsubMpOrder();
    _unsubBook();
    stopPulseTick?.(); _stopClosedSparkPoll?.(); stopWS?.();
    if (_deferredSparkTimer) { clearTimeout(_deferredSparkTimer); _deferredSparkTimer = null; }
    // SSE quote stream is NOT stopped here — see the onMount comment
    // above; the shared singleton's lifecycle is owned by the algo
    // layout, not by individual pages.
    // Clear any in-flight throttle timers so their setTimeout
    // callbacks don't fire into a destroyed component (audit-flagged
    // — the flush timer is cleaned up by the $effect's own teardown,
    // but the paint + prefetch timers weren't).
    if (_ltpPaintTimer) { clearTimeout(_ltpPaintTimer); _ltpPaintTimer = null; }
    _tickBusUnsub?.();
    if (_flashRefreshTimer) { clearTimeout(_flashRefreshTimer); _flashRefreshTimer = null; }
    for (const t of _ltpFlashTimers.values()) clearTimeout(t);
    _ltpFlashTimers.clear();
    _mpFlash.dispose();
    for (const t of _prefetchTimers) { try { clearTimeout(t); } catch { /* no-op */ } }
    _prefetchTimers.length = 0;
    document.removeEventListener('keydown', handleKeydown);
    gridPinned?.destroy?.();
    gridWatch?.destroy?.();
    gridPositions?.destroy?.();
    gridHoldings?.destroy?.();
    gridWin?.destroy?.();
    gridLose?.destroy?.();
    positionsSummaryGrid?.destroy?.();
    holdingsSummaryGrid?.destroy?.();
    fundsGrid?.destroy?.();
  });

  async function loadLists() {
    try {
      lists = await fetchWatchlists();
      if (!lists.length) return;
      // selectedShow is seeded eagerly with source tokens at declaration
      // (so the grid renders even when there are no watchlists). Append
      // every loaded watchlist's wl: token IF no wl: tokens are present
      // yet — first-time activation only, so the operator's later
      // deselections aren't clobbered by a subsequent loadLists() poll.
      const hasAnyWl = selectedShow.some(v => v.startsWith('wl:'));
      if (!hasAnyWl) {
        const wlTokens = lists.map(l => `wl:${l.id}`);
        selectedShow = [...selectedShow, ...wlTokens];
      } else {
        // Lists may have changed underneath us — drop any wl: token
        // whose id no longer exists. The pruning $effect at the top
        // does the same thing, but doing it here too means activeIds
        // is correct on the very next tick (no flicker).
        const validIds = new Set(lists.map(l => `wl:${l.id}`));
        const trimmed = selectedShow.filter(v =>
          v.startsWith('wl:') ? validIds.has(v) : true
        );
        if (trimmed.length !== selectedShow.length) selectedShow = trimmed;
      }
      // focusedListId: where new symbols added via the search popup land.
      // No tabs anymore, so the operator can't switch this from the UI —
      // default to the user's default watchlist (or the first selected).
      if (focusedListId == null || !activeIds.has(focusedListId)) {
        const def = lists.find(l => l.is_default && activeIds.has(l.id))
                 ?? lists.find(l => activeIds.has(l.id))
                 ?? lists.find(l => l.is_default)
                 ?? lists[0];
        focusedListId = def?.id ?? null;
      }
    } catch (e) { error = e.message; }
  }

  // loadActive — fetches watchlist items for the current activeIds set
  // and then triggers a per-list quote fetch that publishes directly
  // into symbolStore (BH4 — no intermediary watchQuotesStore). When
  // no lists are selected, empties activeListsStore immediately.
  async function loadActive() {
    error = '';
    const ids = [...activeIds];
    if (ids.length === 0) {
      activeListsStore.set([]);
      return;
    }
    try {
      await activeListsStore.load(ids);
      await loadQuotes();
    } catch (e) { error = e.message; }
  }

  // loadQuotes — direct per-list /watchlist/{id}/quotes fetch that
  // publishes the response into symbolStore. The 700ms thunder-herd
  // gate skips when loadPulse just ran (positions/holdings already
  // refreshed the same syms). Slice BH4 removed the watchQuotesStore
  // wrapper — its only consumer was buildUnified's wq[it.id] lookup,
  // which is gone now that symbolStore is the single market-data sink.
  async function loadQuotes() {
    const ids = [...activeIds];
    if (ids.length === 0) return;
    // De-thundering-herd: skip this tick if loadPulse just ran.
    if (Date.now() - _lastPulseAt < 700) return;
    try {
      const results = await Promise.all(
        ids.map(id => fetchWatchlistQuotes(id).catch(() => null))
      );
      /** @type {Record<number, any>} */
      const map = {};
      for (const r of results) {
        if (!r) continue;
        for (const q of (r.items || [])) map[q.item_id] = q;
      }
      publishWatchQuotes(map);
      refreshedAt = new Date().toISOString();
      if (quoteFailStreak > 0) {
        quoteFailStreak = 0;
        if (/Quote refresh/.test(error)) error = '';
      }
    } catch (e) {
      quoteFailStreak++;
      if (quoteFailStreak >= 3) {
        error = `Quote refresh: ${e.message}`;
      }
    }
  }

  /** Chunked batch-quote — 200-key chunks, parallel, 5 s per-chunk
   *  timeout so a slow Kite round-trip can't stall the next 10 s tick. */
  async function batchQuoteChunked(keys) {
    if (!keys || !keys.length) return [];
    const CHUNK = 200;
    const TIMEOUT_MS = 5000;
    const chunks = [];
    for (let i = 0; i < keys.length; i += CHUNK) chunks.push(keys.slice(i, i + CHUNK));
    const withTimeout = (p) => Promise.race([
      p,
      new Promise((_, rej) => setTimeout(() => rej(new Error('quote timeout')), TIMEOUT_MS)),
    ]);
    const results = await Promise.all(chunks.map(c =>
      withTimeout(batchQuote(c)).catch(() => ({ items: [] }))
    ));
    return results.flatMap(r => (r?.items || []));
  }

  // Part 1 — Jun 2026: loadPulse accepts a force flag.
  // force=true  → operator Refresh or mount: re-fetch positions + holdings.
  // force=false → background tick: layout poller already fetched; read values.
  // Rate impact: ~24 req/min (layout poller only) vs ~36/min pre-migration.
  //
  // Heavy logic extracted to pulseLoad.js helpers:
  //   collectUnderlyings, assembleQuoteKeys, buildQuoteMaps, planAccountSeeding.
  async function loadPulse(/** @type {{ force?: boolean, skipLtp?: boolean, fresh?: boolean }} */ { force = false, skipLtp = false, fresh = false } = {}) {
    try {
      if (force) {
        // showSummary (dashboard mode) needs raw .summary from the API response;
        // the shared store discards it. Fetch in parallel with the store loads.
        // skipLtp (Jul 2026) — RefreshButton's both-markets-closed path.
        // fresh (2026-09) — `force` only bypasses createDataStore's in-flight
        // dedup; it does NOT bust the backend's 30s route-level TTL cache
        // (that's `?fresh=1`, threaded through fetchPositions/fetchHoldings).
        // Defaults false so existing force-only callers (RefreshButton, mount,
        // bookChanged bus) keep their current behaviour unchanged.
        const summaryP = showSummary
          ? Promise.allSettled([
              fetchPositions({ skipLtp, fresh }).catch(() => null),
              fetchHoldings({ skipLtp, fresh }).catch(() => null),
            ])
          : Promise.resolve(null);

        await Promise.allSettled([
          pulsePositionsStore.load({ skipLtp, fresh }, { force: true }),
          pulseHoldingsStore.load({ skipLtp, fresh }, { force: true }),
        ]);

        if (showSummary) {
          const summaryResults = await summaryP;
          const pRaw = summaryResults?.[0]?.status === 'fulfilled' ? summaryResults[0].value : null;
          const hRaw = summaryResults?.[1]?.status === 'fulfilled' ? summaryResults[1].value : null;
          positionsSummary = (pRaw?.summary || []).slice();
          holdingsSummary  = (hRaw?.summary || []).slice();
        }
        // Stamp early: primary positions + holdings data has arrived.
        // batchQuoteChunked may take additional time; this timestamp
        // ensures the RefreshButton tooltip updates as soon as the
        // broker positions/holdings round-trip completes. The stamp
        // inside `if (allKeys.size)` will double-stamp when quotes
        // arrive — harmless; the later value is always fresher.
        pulseLastUpdate = Date.now();
        _lastPulseAt = pulseLastUpdate;
      }

      // Use the local last-known-good state (maintained via guarded $effect above)
      // rather than reading raw store values directly, which can be null mid-poll.
      const p_rows = positions;
      const h_rows = holdings;

      // ── Account-picker seeding ──────────────────────────────────────
      // Surface every account id seen across positions + holdings for the
      // account-picker dropdown. Also UNION with the broker registry
      // (loaded accounts that may have 0 positions / 0 holdings).
      if (accountPicker) {
        const accts = new Set();
        for (const r of p_rows) if (r.account) accts.add(String(r.account));
        for (const r of h_rows) if (r.account) accts.add(String(r.account));
        for (const a of _knownBrokerAccounts) accts.add(String(a));
        const sorted = sortAccountsBy([...accts], _mpOrderMap);
        availableAccounts = sorted;

        // readPersisted shim: checks sessionStorage for a non-empty array.
        const readPersisted = (/** @type {string} */ key) => {
          try {
            const raw = sessionStorage.getItem(key);
            if (raw) {
              const p = JSON.parse(raw);
              return Array.isArray(p) && p.length > 0;
            }
          } catch (_) {}
          return false;
        };

        const plan = planAccountSeeding({
          sorted,
          seenAccounts: _seenAccounts,
          positionsAccounts,
          holdingsAccounts,
          seededFromBrokers: _seededFromBrokers,
          hasKnownBrokers: _knownBrokerAccounts.length > 0,
          orderMap: _mpOrderMap,
          readPersisted,
        });
        positionsAccounts = plan.positionsAccounts;
        holdingsAccounts  = plan.holdingsAccounts;
        _seenAccounts     = plan.seenAccounts;
        _seededFromBrokers = plan.seededFromBrokers;
        if (plan.persistSeen) {
          try {
            sessionStorage.setItem('mp.seenAccounts', JSON.stringify(plan.persistSeen));
          } catch (_) {}
        }
      }

      // ── Underlying resolution + contract keys ───────────────────────
      // collectUnderlyings walks positions, holdings, and activeLists to
      // build the underlyingInfos map and contractKeys set.
      const { underlyingInfos, contractKeys } = collectUnderlyings({
        pRows: p_rows,
        hRows: h_rows,
        activeLists,
        findNearestFut: findNearestFuture,
        listFuts: listFutures,
        getInst: getInstrument,
      });

      // ── Assemble batchQuote universe ────────────────────────────────
      // :mover-await — synchronise with the parallel loadMovers() the
      // caller (refreshAllNow / mount) kicked off before invoking us.
      // Position+holding fetches, underlying resolution, and the
      // contract/watchlist batchQuote-key assembly above ran in parallel
      // with movers; we only need `movers` populated for the mover-add
      // loop below, so awaiting here (not at the top of loadPulse)
      // maximises overlap. When there's no handshake (idle _runTick
      // ticks) `_pendingMoversP` is null → the await is a no-op.
      if (_pendingMoversP) {
        try { await _pendingMoversP; } catch (_) { /* movers store logs */ }
      }

      const allKeys = assembleQuoteKeys({
        contractKeys,
        underlyingInfos,
        activeLists,
        movers,
      });

      // ── Batch quote + pulseQuotes assembly ──────────────────────────
      if (allKeys.size) {
        const items = await batchQuoteChunked([...allKeys]);
        // Stamp arrival time before any processing — reflects when data
        // arrived from the broker, not when quote maps finish building.
        // Works for both force=true (operator refresh/mount) and
        // force=false (background auto-poll tick).
        pulseLastUpdate = Date.now();
        _lastPulseAt = pulseLastUpdate;
        // BH5: publish the broker-quote snapshot for every symbol in
        // view into symbolStore. This is the last non-symbolStore data
        // sink — after this, every market-data poll on this page feeds
        // the same per-symbol cache.
        //
        // GOLD prev_close race fix: held positions with a valid
        // broker prev_close must keep `close` sourced from
        // _publishPositionsRows (daily_book.ltp basis), never from this
        // quote batch (Kite's banned ohlc.close). Build the held-symbol
        // skip-set from this tick's own p_rows before publishing.
        const _skipCloseSymbols = new Set();
        for (const r of p_rows) {
          const _s = String(r?.tradingsymbol || r?.symbol || '').toUpperCase();
          if (_s && Number(r?.prev_close) > 0) _skipCloseSymbols.add(_s);
        }
        publishPulseQuotes(items, { skipCloseSymbols: _skipCloseSymbols });
        pulseQuotes = buildQuoteMaps(items, underlyingInfos);
      } else {
        pulseQuotes = { underlyings: {}, contracts: {} };
        // No quotes requested (empty watchlist/positions) — still stamp
        // so the RefreshButton tooltip reflects the completed poll.
        pulseLastUpdate = Date.now();
        _lastPulseAt = pulseLastUpdate;
      }
    } catch (_) { /* nothing fatal */ }
  }

  // Per-card account-scoped inputs to buildUnified. Empty per-card
  // selection (default) passes the raw array straight through.
  // Otherwise filter the corresponding source to that card's chosen
  // set — watchlist items and option underlyings are not account-
  // scoped so they remain visible regardless.
  // Slice 7g — strategy filter narrows the positions + holdings
  // input to symbols with open lots in the picked strategy.
  // `selectedStrategyId == null` → no filter (every row contributes).
  // Filter happens AFTER account scoping so the operator's account
  // pick + strategy pick compose (AND). Holdings filter is the same
  // — even though equity holdings aren't strictly per-strategy, the
  // operator's intent when picking a strategy is "show me ONLY this
  // strategy's universe" — including any equity legs that strategy
  // holds.
  const _matchStrategySym = (/** @type {string} */ sym) => {
    if ($selectedStrategyId == null) return true;
    if ($strategyOpenSymbols.size === 0) return false;
    return $strategyOpenSymbols.has(String(sym || '').toUpperCase());
  };

  // Merge provisional rows (from `position_filled` WS events) that
  // have no matching real row yet. They become invisible the moment
  // `positions_refreshed` fires (clearAllProvisional) or after 60 s
  // (per-symbol clearFill safety fallback).
  const scopedPositions = $derived.by(() => {
    const real = (positionsAccounts.length === 0
      ? positions
      : positions.filter(r => _includesPosAcct(r.account))
    ).filter(r => _matchStrategySym(r.tradingsymbol || r.symbol || ''));
    const prov = getProvisionalPositions();
    if (prov.size === 0) return real;
    const realKeys = new Set(
      real.map(r => `${r.exchange}:${String(r.tradingsymbol || r.symbol || '').toUpperCase()}:${r.account}`)
    );
    const provRows = [...prov.values()].filter(p => {
      const k = `${p.exchange}:${String(p.tradingsymbol || '').toUpperCase()}:${p.account}`;
      return !realKeys.has(k) && _matchStrategySym(p.tradingsymbol || '');
    });
    return provRows.length === 0 ? real : [...real, ...provRows];
  });
  const scopedHoldings = $derived(
    (holdingsAccounts.length === 0
      ? holdings
      : holdings.filter(r => _includesHoldAcct(r.account))
    ).filter(r => _matchStrategySym(r.tradingsymbol || r.symbol || ''))
  );

  // buildUnified reads groupOrder + detachedSymbols from module scope.
  // The previous comma-operator dep-tracking trick
  //   $derived(((groupOrder, detachedSymbols), buildUnified(...)))
  // was fragile — Svelte 5's compiler doesn't always pick up state
  // reads inside a function call evaluated as a comma-expression
  // sibling. Switched to $derived.by with explicit touches so the
  // compiler unambiguously sees both reads inside the derivation body.
  // Module-scoped (per-instance) set of symbols whose chart bars
  // we've already kicked off a prefetch for. Persists across
  // unifiedRows recomputes so we don't re-fire on every poll —
  // only NEW symbols get a prefetch. The 60s backend cache + the
  // ChartWorkspace module cache absorb the result.
  /** @type {Set<string>} */
  const _prefetchedChartSyms = new Set();
  /** @type {number[]} */
  const _prefetchTimers = [];
  // Count of prefetch requests still in flight (pending timers + pending
  // fetches). Used for stagger so the delay is bounded to actually-pending
  // requests rather than the ever-growing _prefetchTimers array length.
  // After 125+ symbols the old `_prefetchTimers.length * 80` delay would
  // exceed 10s; this counter resets toward zero as each request completes.
  let _prefetchPending = $state(0);
  // _lastHoldTotal removed — the setFromPulse pulse-override path was removed
  // (Fix 3d). Holdings totals are now derived exclusively from portfolioStore.
  function _stagedPrefetch(sym, exch) {
    if (!sym || _prefetchedChartSyms.has(sym)) return;
    _prefetchedChartSyms.add(sym);
    // Stagger: 80ms per pending symbol so concurrent requests spread out
    // without accumulating indefinitely as completed slots free up.
    const t = setTimeout(() => {
      import('$lib/ChartWorkspace.svelte')
        .then(m => m.prefetchChartBars(sym, exch || ''))
        .catch(() => {})
        .finally(() => { _prefetchPending--; });
    }, _prefetchPending * 80);
    _prefetchPending++;
    _prefetchTimers.push(t);
  }

  const unifiedRows = $derived.by(() => {
    // eslint-disable-next-line no-unused-expressions
    groupOrder; detachedSymbolsList();
    // Positions + Holdings are the only account-scoped sources. Empty
    // picker = "All accounts" (default) — show every row. Non-empty
    // picker = scope to the picked accounts (filter lives in
    // scopedPositions / scopedHoldings via _includesPosAcct /
    // _includesHoldAcct). Operator: "for default all accounts, position
    // and holding all rows are not fetched. they grids are empty. fix
    // it." The previous gate `accountPicker && positionsAccounts.length
    // === 0 → HIDE` was a relic of the now-removed stage (a) seeder
    // that pre-filled the picker; with the new "All accounts" default
    // it dropped every row when no narrowing was active.
    return buildUnified(
      activeLists, scopedPositions, scopedHoldings, pulseQuotes, getInstrument,
      showPositions, showHoldings,
      movers, showMovers,
      showWatchlist,
      // Draft rows (display-only — see mergeDraftRows in pulseUnified.js).
      // Read directly here (not via untrack) so a payoffDrafts.add()/
      // remove() elsewhere (OrderTicket "Add to Payoff", derivatives page's
      // own × button) is picked up reactively by this $derived.by.
      [...payoffDrafts.value.values()],
    );
  });

  // Non-blocking chart-bar prefetch for every symbol visible in
  // /pulse. Operator: "you can prefetch all the pulse symbols.
  // whenever, a symbol is added to pulse this should happen. the
  // prefetch should non-blocking." This $effect tracks unifiedRows;
  // any NEW symbol since the last run gets queued through
  // _stagedPrefetch (setTimeout + dynamic import). The render loop
  // never blocks on a prefetch.
  $effect(() => {
    if (!unifiedRows?.length) return;
    for (const row of unifiedRows) {
      const sym = String(row?.symbol || row?.tradingsymbol || '').toUpperCase();
      if (!sym) continue;
      _stagedPrefetch(sym, row?.exchange || '');
    }
  });

  // Positions day P&L is now the sole domain of positionsDerivedStore (4 Hz
  // reactive compute from positionsStore + symbolTickCount). The Pulse
  // setFromPulse() override is removed — NavStrip P reads the store directly.

  // Holdings day P&L pulse-override removed (Fix 3d): holdings totals are now
  // derived exclusively from portfolioStore._holdAgg (4 Hz via _tick gate).
  // MarketPulse still reads holdingsDayPnlStore.byAccount for per-account rows
  // (line ~2442) which delegaes to portfolioStore.holdings.byAccount.

  // parseSymbol / parseSymbolFallback have moved to pulseUnified.js.
  // No direct callers remain in this file.
  // MAJOR_ORDER is baked into makeRowFactory in pulseUnified.js.

  // buildUnified — thin orchestrator. All logic is in pulseUnified.js helpers.
  // Called by the $derived.by(unifiedRows) derivation.
  function buildUnified(actLists, pos, hold, pq, getInst, includePos, includeHold, moverRows, includeMovers, includeWatch = true, draftEntries = []) {
    const uq = pq?.underlyings || {};
    const cq = pq?.contracts   || {};
    /** @type {Record<string, any>} */
    const byKey = {};

    // snapOf wraps the Svelte untrack() call so helpers in pulseUnified.js
    // stay pure (no reactive context required).
    const snapOf = (sym) => untrack(() => getSnapshot(sym));

    // Context bags passed to each helper.
    const wlCtx  = { snapOf, getInst };
    const posCtx = { snapOf, getInst, baseDayPnlForPosition };
    const holdCtx = { snapOf, getInst, isMarketOpen };
    const anchCtx = { getInst, snapOf };
    const movCtx  = { snapOf };
    const draftCtx = { snapOf, getInst };
    const finCtx  = { directional, leadAccount, acctColor };

    mergeWatchlistRows(byKey, actLists, wlCtx);
    // Re-derive correct lot-waterfall pair grouping client-side before the
    // merge — fixes a backend bug (positions.py:_auto_pair_positions
    // overwrites a row's pair_group_key when it spans 2+ match groups
    // instead of accumulating; see lotPairSplit.js docblock) without any
    // backend change. Split pieces carry their own unique composite key
    // (handled inside mergePositionRows) so they don't collapse back into
    // one row.
    mergePositionRows(byKey, splitPairedLots(pos), includePos, cq, posCtx);
    // Payoff-draft rows (2026-10) — display-only, never a real broker
    // position. Merged right after the real positions so they land in the
    // same 'positions' major bucket (see mergeDraftRows docblock in
    // pulseUnified.js for the full never-contribute-to-totals guarantee).
    // Gated on includePos the same way mergePositionRows is — drafts live
    // in the Positions bucket, so hiding Positions hides drafts too.
    if (includePos !== false) mergeDraftRows(byKey, draftEntries, draftCtx);
    mergeHoldingRows(byKey, hold, includeHold, cq, holdCtx);
    mergeUnderlyingAnchors(byKey, uq, pos, hold, includePos, includeHold, anchCtx);
    mergeMoverRows(byKey, moverRows, includeMovers, includePos, includeHold, includeWatch, movCtx);
    tagWatchedIndices(byKey);
    finalizeRows(byKey, finCtx);
    return sortUnifiedRows(Object.values(byKey), groupOrder, detachedSymbolsList());
  }

  // ── Add / remove ────────────────────────────────────────────────

  // Map the EQ/FU/CE/PE picker to the broker exchange used by
  // addToWatchlistDeduped. Cash equities live on NSE (BSE quotes
  // are reachable by typing the symbol explicitly via the symbol
  // search dropdown, which overrides this); every derivative variant
  // lands on NFO. MCX / CDS instruments come in via the search-pick
  // path (AddToPulseModal's `_handleSymbolPick`), which carries the
  // real exchange in inst.e.
  function _exchangeForType(t) {
    return t === 'EQ' ? 'NSE' : 'NFO';
  }

  // Resolve the target watchlist id for the next add. When the
  // operator picked 'NEW' from the watchlist dropdown, lazily create
  // the new list (using newListName), splice it into selectedShow
  // so its rows show immediately, and return its fresh id. Falls back
  // to the previously-focused list when the dropdown picker hasn't
  // been touched (e.g., direct-add via Enter on typeahead before any
  // dropdown interaction).
  async function _resolveTargetListId() {
    if (targetListId === 'NEW') {
      const name = newListName.trim();
      if (!name) return null;
      try {
        const w = await createWatchlist(name);
        newListName = '';
        targetListId = w.id;
        // CRITICAL ORDER — loadLists() FIRST, then push the wl: token
        // to selectedShow. The prune $effect (lines ~447) filters
        // selectedShow against `lists`, removing any wl: token whose
        // id isn't in the current lists set. If we push the new token
        // before loadLists() resolves, the $effect sees the old lists,
        // doesn't recognise the new id, and strips the token — the
        // operator's just-created watchlist disappears from the grid.
        // Operator: "when I create a new watchlist and select the
        // stock the panel disappears in pulse." Race fix: refresh
        // lists first so allowedWl already includes the new id.
        await loadLists();
        const newToken = `wl:${w.id}`;
        if (!selectedShow.includes(newToken)) {
          selectedShow = [...selectedShow, newToken];
        }
        focusedListId = w.id;
        return w.id;
      } catch (e) { error = e.message; return null; }
    }
    return targetListId ?? focusedListId ?? [...activeIds][0] ?? null;
  }

  async function addRow() {
    if (!symInput.trim()) return;
    const targetId = await _resolveTargetListId();
    if (targetId == null) return;
    try {
      await addToWatchlistDeduped(
        targetId,
        symInput.trim().toUpperCase(),
        _exchangeForType(typeInput),
        aliasInput.trim() || null,
      );
      symInput = ''; aliasInput = '';
      searchOpen = false;
      await loadActive();
    } catch (e) { error = e.message; }
  }

  async function pickFromTypeahead(inst) {
    // Sync the EQ/FU/CE/PE picker to whatever the operator just chose
    // — purely a UI hint; the actual exchange used below comes from
    // inst.e (the broker's authoritative value).
    const sym = String(inst.s || '').toUpperCase();
    if (sym.endsWith('CE'))       typeInput = 'CE';
    else if (sym.endsWith('PE'))  typeInput = 'PE';
    else if (sym.endsWith('FUT') || inst.virtual) typeInput = 'FU';
    else                          typeInput = 'EQ';
    // Virtual roots (GOLD, GOLD_NEXT) must be added directly — they are
    // intentionally the auto-roll watchlist entry, not a signal to open
    // the option chain picker. An unguarded openOptionPicker(inst.s, inst.e)
    // on "GOLD" would route into the CE/PE chain flow and never save the
    // virtual root row the operator actually chose.
    searchOpen = false;
    if (!inst.virtual) {
      // If the picked symbol is an underlying (has CE/PE chains), open the
      // inline option picker instead of adding directly. Close the
      // search modal first so the option picker isn't visually stacked
      // behind it.
      const opened = await openOptionPicker(inst.s, inst.e);
      if (opened) return;
    }
    // Direct-add path: equities, futures, CDS, virtual roots, and anything
    // without an option chain.
    const targetId = await _resolveTargetListId();
    if (targetId == null) return;
    try {
      await addToWatchlistDeduped(targetId, inst.s, inst.e, aliasInput.trim() || null);
      symInput = ''; aliasInput = '';
      await loadActive();
    } catch (e) { error = e.message; }
  }

  function openSearch() {
    searchOpen = true;
    // Seed the watchlist dropdown to the default list (or the
    // currently-focused list) so a fresh popup always has a sensible
    // target pre-selected. Operator can flip to "+ New watchlist" or
    // any other list from the dropdown.
    const def = lists.find(l => l.is_default);
    targetListId = focusedListId ?? def?.id ?? lists[0]?.id ?? null;
    // Focus is now managed by AddToPulseModal's $effect (tick + focus).
  }
  function closeSearch() {
    searchOpen = false;
    // Reset transient form state so the popup opens clean next time.
    newListName = '';
    aliasInput  = '';
    cancelRename();
  }

  async function makeList() {
    if (!newListName.trim()) return;
    try {
      const w = await createWatchlist(newListName.trim());
      newListName = '';
      // Race fix (mirrors `_resolveTargetListId`) — loadLists() FIRST
      // so the prune $effect's allowedWl set already contains the new
      // id by the time we push the token onto selectedShow. Otherwise
      // the effect strips the just-added wl: token and the new
      // watchlist's grid panel never appears.
      await loadLists();
      const newToken = `wl:${w.id}`;
      if (!selectedShow.includes(newToken)) {
        selectedShow = [...selectedShow, newToken];
      }
      focusedListId = w.id;
      await loadActive();
    } catch (e) { error = e.message; }
  }

  // Rename UX state — set to the list id when the operator clicks
  // ✎ Rename, then the row reveals an inline name input. Save commits
  // to /api/watchlist/{id} via renameWatchlist; cancel reverts state.
  let _renameId    = $state(/** @type {number|null} */ (null));
  let _renameName  = $state('');
  let _renameError = $state('');
  async function commitRename() {
    const id = _renameId;
    const name = _renameName.trim();
    if (id == null || !name) return;
    _renameError = '';
    try {
      await renameWatchlist(id, { name });
      _renameId = null;
      _renameName = '';
      await loadLists();
    } catch (e) {
      _renameError = e?.message || 'Rename failed';
    }
  }
  function cancelRename() {
    _renameId = null;
    _renameName = '';
    _renameError = '';
  }

  async function dropList(/** @type {number} */ id) {
    try {
      await deleteWatchlist(id);
      // Remove the token from the unified Show multiselect — activeIds
      // gets re-derived via the propagation $effect. The pruning effect
      // would also strip it once `lists` reloads, but doing it here too
      // avoids a brief frame where the deleted list still shows.
      const droppedToken = `wl:${id}`;
      selectedShow = selectedShow.filter(v => v !== droppedToken);
      if (focusedListId === id) {
        focusedListId = [...activeIds].find(x => x !== id) ?? null;
      }
      await loadLists();
      if (activeIds.size === 0 && lists.length) {
        // Re-seed onto the first remaining list so the grid never
        // sits empty when an operator just nuked their only active list.
        selectedShow = [...selectedShow, `wl:${lists[0].id}`];
        focusedListId = lists[0].id;
      }
      await loadActive();
    } catch (e) { error = e.message; }
  }

  // ── Grid setup ────────────────────────────────────────────────────

  // ── symRenderer helpers ──────────────────────────────────────────
  // Closes over module-level symbols: _fnoLotFor, _underlyingsWithActivePositions,
  // lotsForRow, fmtLots, qtyFmt, fmtPctScaled (all defined in scope).

  /**
   * Build the lot-chip and P/H/W/U/M badge cluster HTML for the symbol cell.
   * Returns { lotChip, badgeHtml } separately so symRenderer can interleave
   * aliasTail between them (matching original: sym + lotChip + aliasTail + badgeHtml).
   */
  function _symCellBadges(row) {
    let lotChip = '';
    if (row.src?.h) {
      try {
        const symStr = String(row.tradingsymbol || '').toUpperCase();
        const lot = symStr ? _fnoLotFor(symStr) : 0;
        if (lot > 0) {
          const lotsRounded = lotsForRow(row) ?? 0;
          if (lotsRounded >= 0.1) {
            const lotsStr = fmtLots(lotsRounded);
            const _hasPos = _underlyingsWithActivePositions.has(symStr);
            const _cls = _hasPos ? 'badge-fno-lot badge-fno-lot-pos' : 'badge-fno-lot';
            const _plural = lotsRounded === 1 ? '' : 's';
            const _title = _hasPos
              ? `Covered-call viable — ${lotsStr} lot${_plural} (lot size ${lot}). Underlying already has an open derivative position; review exposure before writing more.`
              : `Covered-call viable — ${lotsStr} lot${_plural} (lot size ${lot})`;
            lotChip = `<span class="sym-badge ${_cls}" title="${_title}">${lotsStr}L</span>`;
          }
        }
      } catch (_) { /* defensive */ }
    }
    const badges = [];
    if (row.src?.p) {
      const q = Number(row.qty_pos) || 0;
      const _pLots = lotsForRow(row);
      const _pLabel = (_pLots != null && _pLots !== 0) ? `${fmtLots(_pLots)}L` : qtyFmt(q);
      badges.push(`<span class="sym-badge badge-p" title="Position (${qtyFmt(q)} contracts)">P ${_pLabel}</span>`);
    }
    if (row.src?.h) {
      const q = Number(row.qty_hold) || 0;
      badges.push(`<span class="sym-badge badge-h" title="Holding">H ${qtyFmt(q)}</span>`);
    }
    if (row.src?.w) {
      badges.push(`<span class="sym-badge badge-w" title="Watchlist">W</span>`);
    }
    if (row.src?.u) {
      badges.push(`<span class="sym-badge badge-u" title="Option underlying">U</span>`);
    }
    if (row.src?.m) {
      const pct = row._mover_change_pct;
      const dir = pct != null && pct >= 0 ? 'pos' : 'neg';
      const arrow = pct != null && pct >= 0 ? '↑' : '↓';
      const sticky = row._mover_sticky ? ' (sticky)' : '';
      const label = pct != null ? fmtPctScaled(pct, 2, true) : '';
      badges.push(`<span class="sym-badge badge-m badge-m-${dir}" title="Top mover ${label}${sticky}">M${arrow}</span>`);
    }
    if (row.src?.p && row.is_orphan) {
      badges.push(`<span class="sym-badge badge-o" title="No active order tracking this position">O</span>`);
    }
    const badgeHtml = badges.length ? `<span class="sym-badges">${badges.join('')}</span>` : '';
    return { lotChip, badgeHtml };
  }

  /**
   * Return { optClass, symTitle } for the symbol span.
   * optClass: CE/PE tint class (or empty string).
   * symTitle: virtual-root title attribute string for MCX/CDS rows (or empty string).
   *
   * @param {boolean} applyOptTint - CE/PE colour treatment (A5 Phase A:
   *   `.sym-main` base colour + weight, `.sym-ce`/`.sym-pe` split) is a
   *   "first column only" decoration (2026-09 fix), same rule as the
   *   account stripe/tint. The LEFT grid's symbol column IS the first
   *   column (mkLeftColDefs) → keeps the tint. The RIGHT grid's symbol
   *   column is SECOND (after the 'St' pos-state column, mkRightColDefs)
   *   → tint suppressed there. Caller passes false for the right grid.
   */
  function _symCellClasses(row, main, applyOptTint = true) {
    const optClass = !applyOptTint ? ''
                   : row.opt_type === 'CE' ? 'sym-ce'
                   : row.opt_type === 'PE' ? 'sym-pe'
                   : '';
    const _exchU = String(row.exchange || '').toUpperCase();
    const _isMcxCds = _exchU === 'MCX' || _exchU === 'CDS';
    const _rawSym = String(row.tradingsymbol || '');
    const _resolvedContract = _isMcxCds ? resolveVirtual(_rawSym, _exchU) : _rawSym;
    const symTitle = (_isMcxCds && _resolvedContract && _resolvedContract !== main)
      ? ` title="${_resolvedContract}"`
      : '';
    return { optClass, symTitle };
  }

  // ── getRowClass helpers ──────────────────────────────────────────

  /** Returns CSS classes for Movers direction/group dividers within the movers major-group. */
  function _moverRowClasses(r) {
    const out = [];
    if (r._moverDirectionFirst && !r._majorFirst) out.push('mover-direction-divider');
    if (r._moverDirection)                        out.push(`mover-dir-row-${r._moverDirection}`);
    if (r._moverGroupFirst && !r._majorFirst && !r._moverDirectionFirst) out.push('mover-group-divider');
    if (r._moverGroup)                            out.push(`mover-${r._moverGroup}`);
    return out;
  }

  /**
   * Returns CSS classes driven by row source flags (p/h/w/u).
   * Preserves the original two-statement structure so that rows with s.p+s.u or
   * s.h+s.u receive BOTH the position/holding class AND row-und (s.u can co-fire).
   */
  function _sourceRowClasses(r, s) {
    const out = [];
    if (s.p) {
      const q = Number(r.qty_pos) || 0;
      if (q < 0) out.push('pos-short');
      else if (q > 0) out.push('pos-long');
      else out.push('row-pos');
      if (r.is_orphan) {
        out.push('row-pos-orphan');
      } else if (r.pair_group_key) {
        out.push('row-pos-paired');
      }
    } else if (s.h) {
      const pnl = Number(r.pnl);
      if (Number.isFinite(pnl) && pnl > 0) out.push('row-hold-up');
      else if (Number.isFinite(pnl) && pnl < 0) out.push('row-hold-down');
      else out.push('row-hold-flat');
      try {
        if (getInstrument) {
          const sym = String(r.tradingsymbol || '').toUpperCase();
          if (_fnoLotFor(sym) > 0) out.push('row-hold-fno');
        }
      } catch (_) { /* defensive — cache miss shouldn't break row class */ }
    }
    if (s.w && !s.p && !s.h) out.push('row-watch');
    else if (s.u) out.push('row-und');
    if ((s.p || s.h) && (r.price_source === 'snapshot_settled' || r.price_source === 'snapshot')) {
      out.push('row-snapshot');
    }
    return out;
  }

  /**
   * @param {boolean} applyOptTint - see `_symCellClasses` doc. Defaults
   * to true (LEFT grid, first-column symbol). `symRendererRight` below
   * passes false for the RIGHT grid, where symbol is not the first
   * column (2026-09 fix).
   */
  function symRenderer(params, applyOptTint = true) {
    const row = params.data || {};
    // Two alias sources can light up the cell:
    //   - row.display_name — operator-supplied nickname on the
    //     WatchlistItem (e.g. "Crude oil" for CRUDEOIL26JUNFUT). Wins
    //     over the quote-key alias when present.
    //   - row.alias — quote-key vs tradingsymbol shim ("NIFTY 50"
    //     spot keyed off "NIFTY"). Shown as a "→ raw symbol" hint.
    const opAlias = row.display_name ? String(row.display_name) : '';
    // When the row's `main` is the raw tradingsymbol (no operator alias,
    // no quote-key alias), apply the Dhan-style hyphenated transform
    // so the cell reads as NIFTY-26JUN-22000-CE not NIFTY26JUN22000CE.
    // Aliases (display_name / quote-key) are operator-visible labels —
    // those bypass the formatter.
    const main = opAlias
               || row.alias
               || _pulseFmtSym(row.tradingsymbol || '', row.exchange || '');
    // Always surface the raw tradingsymbol after the main when an alias
    // is in play so the operator can still see what the row really is.
    const aliasTail = (opAlias || row.alias)
      ? `<span class="sym-alias" title="Tradingsymbol"> → ${_pulseFmtSym(row.tradingsymbol || '', row.exchange || '')}</span>`
      : '';
    // CE/PE tint + virtual-root title attribute (MCX/CDS only).
    const { optClass, symTitle } = _symCellClasses(row, main, applyOptTint);
    // Lot-viable chip + P/H/W/U/M badge cluster.
    // lotChip sits immediately after the symbol text (before aliasTail + badgeHtml)
    // so the operator's eye lands on the actionable covered-call count first.
    const { lotChip, badgeHtml } = _symCellBadges(row);
    // Per-row remove (×) — operator can drop a watchlist row inline.
    // Hidden on the shared global Pinned row for non-admin / non-
    // designated users since the backend would 403 the delete; UI
    // shouldn't tease an affordance that won't work.
    const _isGlobalRow = _globalListIds.has(row.watchlist_list_id);
    const _canRemoveHere = (!_isGlobalRow || _isDesignated) && !isDemo;
    const removeBtn = (row.src?.w && row.watchlist_item_id != null && _canRemoveHere)
      ? `<span class="sym-remove" data-item="${row.watchlist_item_id}" data-list="${row.watchlist_list_id ?? ''}" title="Remove from watchlist">×</span>`
      : '';
    // Per-row actions menu — ⋯ opens the unified SymbolContextMenu via
    // handleRowClick → `_tryHandleRowButton`'s `.sym-actions` branch
    // (openContextMenu, same entry point right-click/long-press uses).
    // Previously ALSO hidden on draft rows (2026-10) because the old
    // menu's "Place order →" was a non-draft-aware ticket path that
    // bypassed the draftId-threaded promote flow — fixed by the 2026-10-22
    // unification (the menu is now isDraft-aware: it offers Promote to
    // real / Select for clear instead), so the ⋯ affordance is safe and
    // shown on draft rows too. Still hidden on bare-underlying placeholder
    // rows where there's no resolvable symbol to act on.
    const isDraftRow = row.source === 'draft';
    const sym = String(row.tradingsymbol || '').trim();
    const exch = String(row.exchange || '').trim();
    const actionsBtn = sym
      ? `<span class="sym-actions" data-sym="${sym}" data-exch="${exch}" data-watchitem="${row.watchlist_item_id ?? ''}" title="Symbol actions">⋯</span>`
      : '';
    // Per-row ↑/↓ buttons — move the row's whole underlying group up
    // or down within its bucket. Visible on row hover (CSS handles
    // the hover-only display); the actual move happens in
    // handleRowClick via data-attr dispatch. Hidden on draft rows —
    // they're sorted to a fixed bottom group (sortDraftsLast) and don't
    // belong to a real underlying "move group" the operator can reorder.
    const moveBtns = (sym && !isDemo && !isDraftRow)
      ? `<span class="sym-move" data-dir="-1" title="Move group up">▲</span>` +
        `<span class="sym-move" data-dir="1"  title="Move group down">▼</span>`
      : '';
    // B2 — screen-reader direction label for pos-long / pos-short rows.
    let dirLabel = '';
    if (row.src?.p) {
      const q = Number(row.qty_pos) || 0;
      if (q > 0) dirLabel = '<span class="sr-only">Long position</span>';
      else if (q < 0) dirLabel = '<span class="sr-only">Short position</span>';
    }
    // Provisional rows — fill arrived but broker book hasn't updated yet.
    // Tilde prefix + muted chip so the operator sees "pending broker confirm".
    const provChip = row._provisional
      ? '<span class="sym-provisional" title="Provisional — awaiting broker confirmation">~</span>'
      : '';
    // Draft rows (2026-10 round 2; gesture reversed 2026-10-22) — the
    // bulk-removal checkbox is gone; long-press (touch,
    // _bindDraftTouchLongPress) or right-click (desktop, onCellContextMenu
    // in makeBucketGrid) now opens the unified context menu, whose own
    // "Select for clear" item enters selection. This wrapper carries
    // `data-draft-id` so both delegated handlers can resolve the draft id
    // from the DOM without a per-row listener (ag-Grid cellRenderer output
    // is a plain HTML string that gets torn down on virtualization), and a
    // `title` tooltip for discoverability — the header "Clear Selected
    // Drafts" button stays hidden until something is selected, so this is
    // the only passive hint on the row itself.
    const draftWrapOpen = (isDraftRow && row.draftId != null)
      ? `<span class="draft-row-hit" data-draft-id="${row.draftId}" title="Click to promote to a real order. Right-click or long-press for more options.">`
      : '';
    const draftWrapClose = draftWrapOpen ? '</span>' : '';
    return `${draftWrapOpen}${provChip}<span class="sym-main ${optClass}"${symTitle}>${main}</span>${lotChip}${aliasTail}${badgeHtml}${removeBtn}${moveBtns}${actionsBtn}${dirLabel}${draftWrapClose}`;
  }

  // ag-Grid `cellRenderer` callbacks receive a single `params` arg — this
  // thin wrapper is the RIGHT grid's cellRenderer reference so its symbol
  // column (not the first column there — see symRenderer's applyOptTint
  // doc) renders without the CE/PE tint, without duplicating the whole
  // renderer body.
  function symRendererRight(params) {
    return symRenderer(params, false);
  }

  /**
   * Inline SVG sparkline for the last N daily closes.
   * ~32×14px, no axes/labels, stroke coloured by direction.
   *
   * Render contract (hardened Jun 2026):
   *   1. "—" only when sparklines[sym] is absent or empty (no historical data).
   *   2. Historical bars always render when ≥ 1 bar is present.
   *   3. If liveTail > 0: replace the last bar with the live SSE LTP.
   *   4. If liveTail = 0 / null: render historical bars unchanged (no override).
   *
   * The live-LTP tail is an ENHANCEMENT only — never a gate on rendering.
   * The body renders regardless of whether SSE LTP is available.
   */
  function sparkRenderer(params) {
    const sym    = String((params.data || {}).tradingsymbol || '').toUpperCase();
    let base     = sparklines[sym];
    if (!base || base.length === 0) {
      return '<span style="display:flex;align-items:center;justify-content:center;height:100%;color:var(--c-muted);font-size: var(--fs-sm)">—</span>';
    }
    // Defensive: when the backend ships only the current LTP (movers
    // entering a fresh universe with no cached history + broker rate-
    // limited), duplicate the single point so the polyline can draw
    // a flat baseline. Backend (quote.py:batch_sparkline) also pads
    // this case server-side; this branch handles older deploys + any
    // race where the response slipped through with length=1.
    if (base.length === 1) {
      base = [base[0], base[0]];
    }
    // Live-LTP tail override — ENHANCEMENT only, never gates the render.
    // Replace the last historical close with the live SSE LTP when strictly
    // positive. When liveTail is 0 or absent, closes = base and the
    // historical body renders unchanged. The backend's batch_sparkline already
    // appends a live LTP; this refreshes it with the SSE tick (sub-second vs
    // polling interval). _buildLtpSnap excludes non-positive values; the
    // `liveTail > 0` guard here is belt-and-suspenders against any transient
    // 0 collapsing the polyline to baseline.
    const liveTail = _liveLtpSnap[sym];
    const closes = (typeof liveTail === 'number' && liveTail > 0)
      ? [...base.slice(0, -1), liveTail]
      : base;
    // SVG centered inside a flex wrapper that fills the cell, so left
    // and right whitespace are equal regardless of column width. An
    // inline-block + symmetric padding earlier sat against the cell's
    // left edge (cells default to text-align:left in ag-Grid), making
    // the curve look pushed against the left border.
    const W = 32, H = 14, PAD = 2;
    const min = Math.min(...closes);
    const max = Math.max(...closes);
    // Flat-line centering (Jun 2026 hydration races fix): when every
    // close is identical (backend's [ltp, ltp] pad shipped on a
    // historical-data rate-limit, OR a genuinely flat-day symbol),
    // the prior `range = max - min || 1` left the line glued to the
    // bottom of the cell because `(1 - 0/1) * (H - 2*PAD)` resolved
    // to the lowest Y. Render the flat line at vertical CENTER so it
    // reads as a deliberate "no movement" indicator rather than a
    // rendering bug. Operator: "sparkline shows either dash or flat
    // line" — this addresses the flat-at-bottom edge of that complaint.
    const flat  = (max === min);
    const range = flat ? 1 : (max - min);
    const xStep = (W - PAD * 2) / (closes.length - 1);
    const yMid  = H / 2;
    const yOf   = (v) => flat ? yMid : (PAD + (1 - (v - min) / range) * (H - PAD * 2));
    const pts   = closes.map((v, i) => `${(PAD + i * xStep).toFixed(1)},${yOf(v).toFixed(1)}`).join(' ');
    const up    = closes[closes.length - 1] >= closes[0];
    const lineColor = flat
      ? 'rgba(126,151,184,0.55)'  // muted slate for the no-movement case
      : (up ? 'rgba(91,142,149,0.85)' : 'rgba(196,122,61,0.85)');
    const areaBase = flat
      ? 'rgba(126,151,184,1)'
      : (up ? 'rgba(91,142,149,1)' : 'rgba(196,122,61,1)');
    const gradId = `sg${sym.replace(/[^A-Za-z0-9]/g, '')}`;
    const firstX = PAD.toFixed(1);
    const lastX  = (PAD + (closes.length - 1) * xStep).toFixed(1);
    const areaPts = `${firstX},${H} ${pts} ${lastX},${H}`;
    const svgInner = [
      `<defs><linearGradient id="${gradId}" x1="0" y1="0" x2="0" y2="1">`,
      `<stop offset="0%" stop-color="${areaBase}" stop-opacity="0.22"/>`,
      `<stop offset="100%" stop-color="${areaBase}" stop-opacity="0"/>`,
      `</linearGradient></defs>`,
      `<polygon points="${areaPts}" fill="url(#${gradId})" stroke="none"/>`,
      `<polyline points="${pts}" fill="none" stroke="${lineColor}" stroke-width="1.2" stroke-linejoin="round" stroke-linecap="round"/>`,
    ].join('');
    return `<span style="display:flex;align-items:center;justify-content:center;height:100%"><svg width="${W}" height="${H}" style="display:block;overflow:visible">${svgInner}</svg></span>`;
  }

  // dirCls is imported from pulseColumns.js (line 77 import) — the local
  // duplicate definition was removed as part of the pulseColumns refactor.

  function getRowClass(params) {
    const r = params.data || {};
    const s = r.src || {};
    const classes = [];
    if (r._isTotal) {
      classes.push('mp-total-row');
      classes.push(`mp-total-${r._majorGroup || 'misc'}`);
    }
    if (r._pinFirst && r._pinCategory) classes.push(`pin-divider pin-cat-${r._pinCategory}`);
    if (r._majorFirst && r._majorGroup && r._majorGroup !== 'pinned')
      classes.push(`major-divider major-${r._majorGroup}`);
    if (r._majorGroup === 'movers') classes.push(..._moverRowClasses(r));
    classes.push(..._sourceRowClasses(r, s));
    if (r.account_stale === true) classes.push('row-account-stale');
    if (r._provisional === true) classes.push('row-provisional');
    if (r.source === 'draft') {
      classes.push('row-draft');
      // Long-press/right-click selected-for-clear state (2026-10 round 2) —
      // tint/border on top of the base row-draft tint, requires
      // redrawRows() (not refreshCells) to re-apply after toggling.
      if (r.draftId != null && _selectedDraftIds.has(Number(r.draftId))) {
        classes.push('draft-row-selected');
      }
    }
    return classes.join(' ');
  }

  function mountGrid() {
    const RA = 'ag-right-aligned-cell';
    const dirCellClass = (p) => `${RA} ${dirCls(p.value)}`;
    // P&L-tinted cell class — built via factory so the accessor closures
    // capture the live $state bindings (_ltpFlashUp/Down reassigned each tick).
    const pnlCellClass = mkPnlCellClass({
      RA,
      getMpFlash:       () => _mpFlash,
      getLtpFlashUp:    () => _ltpFlashUp,
      getLtpFlashDown:  () => _ltpFlashDown,
    });

    // Main symbols grid — only built when the parent opted into the
    // per-symbol view (/pulse). /dashboard passes showSymbolsGrid=false
    // because it shows only summary + funds; the summary/funds grids
    // below still need to mount in that case.
    if (showSymbolsGrid && gridPinnedEl) {

    // ─── Shared column shapes (built via pulseColumns.js factories) ─────
    // Accessor functions (`() => _ltpFlashUp` etc.) are mandatory for any
    // $state binding that is REASSIGNED (not just mutated) — the tick handler
    // does `_ltpFlashUp = new Set(...)` so a captured value would be stale.
    const _symColLeft       = mkSymColLeft({ symRenderer });
    const _symColRight      = mkSymColRight({ symRenderer: symRendererRight });
    const _sparkCol         = mkSparkCol({ sparkRenderer });
    const _ltpCol           = mkLtpCol({
      getLiveLtpSnap:  () => _liveLtpSnap,
      getLtpFlashUp:   () => _ltpFlashUp,
      getLtpFlashDown: () => _ltpFlashDown,
      numFmt, RA, numericHdr,
    });
    const _prevCol          = mkPrevCol({ RA, numericHdr, numFmt });
    const _openCol          = mkOpenCol({ RA, numericHdr, numFmt });
    const _volCol           = mkVolCol({ RA, numericHdr, aggCompact });
    const _oiCol            = mkOiCol({ RA, numericHdr, aggCompact });

    // ─── Left grid: Pinned / Watchlist / Movers ──────────────────
    const leftColDefs = mkLeftColDefs({
      symColLeft: _symColLeft, sparkCol: _sparkCol, ltpCol: _ltpCol,
      prevCol: _prevCol, openCol: _openCol, volCol: _volCol, oiCol: _oiCol,
      numericHdr, dirCellClass, pctFmtGrid,
      getMpFlash: () => _mpFlash,
    });

    // ─── Right grid: Positions / Holdings ────────────────────────
    const _acctColTrailing  = mkAcctColTrailing({ RA });
    const rightColDefs = mkRightColDefs({
      symColRight: _symColRight, sparkCol: _sparkCol, ltpCol: _ltpCol,
      prevCol: _prevCol, openCol: _openCol, volCol: _volCol, oiCol: _oiCol,
      acctColTrailing: _acctColTrailing,
      RA, numericHdr,
      pnlCellClass, dirCellClass, pctFmtGrid, aggFmtGrid, numFmt, qtyFmt,
      lotsForRow, fmtLots,
      // 2026-09-27 audit fix: was positionsDerivedStore.byKey (firm-wide,
      // filter-unaware) — now account-filtered. 2026-10 Part A follow-up:
      // row-aware (_expPnlForRow resolves the row's own single account)
      // so a symbol split into N per-account rows doesn't show the full
      // cross-account total on every one of them.
      getExpPnlForRow: _expPnlForRow,
      getMpFlash: () => _mpFlash,
      getLtpFlashUp: () => _ltpFlashUp,
      getLtpFlashDown: () => _ltpFlashDown,
      getLiveLtpSnap: () => _liveLtpSnap,
    });
    // Patch the day_pnl column to prefer positionsDerivedStore (the 4 Hz SSOT)
    // for positions rows, falling back to the row's own day_pnl (holdings).
    const _dayPnlColIdx = rightColDefs.findIndex(c => c.field === 'day_pnl');
    if (_dayPnlColIdx >= 0) {
      const _origDayPnlCol = rightColDefs[_dayPnlColIdx];
      rightColDefs[_dayPnlColIdx] = {
        ..._origDayPnlCol,
        valueGetter: p => {
          // 2026-09-27 audit fix: was positionsDayPnlStore.total
          // (firm-wide) regardless of the operator's account filter —
          // disagreed with the account-filtered rows above it.
          if (p.node?.rowPinned && p.data?._majorGroup === 'positions')
            return positionsDayPnlStore.filteredTotal(positionsAccounts) ?? p.data?.day_pnl;
          if (p.node?.rowPinned) return p.data?.day_pnl;
          // 2026-09-27 audit fix: this used to prefer
          // positionsDerivedStore.get(sym).day_pnl — a per-SYMBOL
          // CROSS-ACCOUNT aggregate (see mkExpPnlCol's identical fix) —
          // over the row's own already-correctly-filtered day_pnl,
          // which meant every positions row for a symbol held in 2+
          // accounts showed the combined total regardless of the
          // account filter. The "4 Hz SSOT" rationale in the old
          // comment here predates the Day P&L redesign (now poll-only,
          // see CLAUDE.md) — p.data.day_pnl (set via
          // baseDayPnlForPosition in pulseUnified.js, from the already
          // account-filtered row set) is the correct, sole SSOT value;
          // no store lookup needed.
          return p.data?.day_pnl;
        },
      };
    }

    // Group-preserving postSortRows. After ag-Grid sorts each row
    // independently by the selected column, we re-arrange so an
    // underlying (kind='spot' / 'fut') always carries its options
    // (kind='opt') with it as one contiguous block. Operator: "sort
    // moves the GROUP, not individual elements in the group".
    //
    // Algorithm:
    //   1. Walk the post-sort row order.
    //   2. For each row, look up its group key (underlying name).
    //   3. The FIRST time we see a group, emit the anchor row +
    //      every other row in that group (preserving the post-sort
    //      relative order of the group's members).
    //   4. Subsequent rows of an already-emitted group are skipped
    //      since they were attached above.
    //
    // Rows without an underlying (cash equity, watchlist items
    // without F&O coverage) keep their post-sort position individually.
    // postSortGroups imported from $lib/data/pulseGridSetup — pure fn, no closure.

    // Pair-group post-sort for the Positions grid — `pairGroupPostSort`,
    // imported from pulseGridSetup.js (extracted 2026-10-18 so it's
    // unit-testable; see that function's own docstring for the full
    // history, including the 2026-10-17 underlying-block fix and the
    // 2026-10-18 underlying-anchor-row ordering fix).

    // Factory: every per-bucket grid shares the same shape (height
    // tracks, getRowClass, sort + resize defaults, click handlers).
    // Only columnDefs / emptyMsg / pinnedBottom / extraOpts vary per bucket.
    // extraOpts is spread last so callers can override any default.
    function makeBucketGrid(el, columnDefs, emptyMsg, pinnedBottom = [], extraOpts = {}) {
      const grid = createGrid(el, {
        theme: 'legacy',
        columnDefs,
        rowData: [],
        pinnedBottomRowData: pinnedBottom,
        getRowId: pulseRowId,
        defaultColDef: PULSE_DEFAULT_COL_DEF,
        sortingOrder: PULSE_SORTING_ORDER,
        overlayNoRowsTemplate:
          `<span style="font-size: var(--fs-md);color:var(--c-muted)">${emptyMsg}</span>`,
        domLayout: 'normal',
        getRowClass,
        // Keep underlyings + their options together as a block during
        // column sort. The TOTAL row + pinned-bottom rows ride
        // outside this since they're rendered via pinnedBottomRowData
        // (not in the sortable body).
        postSortRows: postSortGroups,
        // Mobile row-height bump (2026-10 fix) — was a hardcoded `28`,
        // bypassing the shared mkBaseGridOpts()/syncGridRowHeightVar()
        // helpers every other algo-palette grid uses, so Pulse never
        // got the mobile touch-target bump (confirmed live: stayed 28px
        // on mobile while NavBreakdown-based grids correctly bumped).
        // mkBaseGridOpts().rowHeight alone is reused (not the whole
        // object) so this factory's own defaultColDef/getRowId/etc.
        // stay exactly as they were.
        rowHeight: mkBaseGridOpts().rowHeight,
        // headerHeight mirrors rowHeight (2026-10-18 header=row parity fix) —
        // same mkBaseGridOpts() SSOT, pulled individually like rowHeight
        // above rather than spreading the whole object, for the same reason.
        headerHeight: mkBaseGridOpts().headerHeight,
        // animateRows: false (2026-09 fix) — ag-Grid defaults this to true,
        // which applies a 0.4s CSS transform transition (app.css's imported
        // ag-grid.css: `.ag-row-animation .ag-row { transition: transform
        // 0.4s, top 0.4s, opacity 0.2s }`) whenever the row set/order
        // changes — e.g. a holding added mid-session, or a poll refresh
        // that re-sorts. Confirmed live on dev.ramboq.com: clicking a
        // sortable header (or any row-order change from a poll) produces
        // up to two dozen row pairs within 3px of each other for ~1s
        // mid-transition — every cell in that slot shows both rows' values
        // overlapping. These bucket grids replace `rowData` wholesale on
        // every poll (`setGridOption('rowData', ...)`), so a legitimate
        // reorder is routine, not an edge case — the animation must be
        // off, not merely rare. Root cause predates 2026-09's cell-divider
        // border / trailing-account-column CSS changes (this factory has
        // had no animateRows override since the original per-bucket grid
        // split); those commits are not implicated.
        animateRows: false,
        onRowClicked: handleRowClick,
        onCellContextMenu: (ev) => {
          if (!ev.data) return;
          // 2026-10-22 unification: right-click always opens the unified
          // SymbolContextMenu, draft rows included — "Select for clear" /
          // "Promote to real" are now menu items inside it (reversing the
          // round-2 behaviour where a draft row's right-click toggled
          // selection directly, bypassing any menu at all). Real rows were
          // already routed through openContextMenu; draft rows now share
          // the exact same call.
          openContextMenu(ev.event, ev.data);
        },
        ...extraOpts,
      });
      syncGridRowHeightVar(el);
      return grid;
    }

    // Left-column buckets (monitoring views — leftColDefs).
    if (gridPinnedEl) {
      const _pinnedEmptyMsg = isDemo
        ? 'Pinned watchlist — read-only in demo.'
        : 'Pinned watchlist is empty — add a symbol via the + button.';
      gridPinned = makeBucketGrid(gridPinnedEl, leftColDefs, _pinnedEmptyMsg);
      gridPinnedReady = true;
    }
    if (gridWatchEl) {
      gridWatch = makeBucketGrid(gridWatchEl, leftColDefs,
        'No custom watchlists — create one to track symbols here.');
      gridWatchReady = true;
    }
    if (gridWinEl) {
      gridWin = makeBucketGrid(gridWinEl, leftColDefs,
        'No top winners right now.');
      gridWinReady = true;
    }
    if (gridLoseEl) {
      gridLose = makeBucketGrid(gridLoseEl, leftColDefs,
        'No top losers right now.');
      gridLoseReady = true;
    }
    // Right-column buckets (operator's book — rightColDefs + TOTAL
    // pinned at the bottom edge, sort-stable by ag-Grid native
    // pinnedBottomRowData semantics).
    // Holdings grid omits the pos_state column (pair/orphan/GTT state
    // is a positions-only concept; showing it on holdings rows misleads).
    // capt_pct and model_price are F&O-only concepts too (lifetime P&L vs.
    // theoretical Exp P&L, and the frozen-vol Black-Scholes/Black-76 model
    // reprice) — equity holdings have no model-derived price or theoretical
    // payoff to compare against, so both are excluded here (2026-12-03).
    const holdingsColDefs = (() => {
      const cols = rightColDefs.filter(c =>
        !['pos_state', 'exp_pnl', 'extrinsic', 'capt_pct', 'model_price'].includes(c.colId)
      );
      const lotsIdx   = cols.findIndex(c => c.colId === 'lots');
      const invValIdx = cols.findIndex(c => c.colId === 'inv_val');
      if (lotsIdx !== -1 && invValIdx !== -1 && lotsIdx !== invValIdx - 1) {
        const [lotsCol] = cols.splice(lotsIdx, 1);
        const newInvValIdx = cols.findIndex(c => c.colId === 'inv_val');
        cols.splice(newInvValIdx, 0, lotsCol);
      }
      return cols;
    })();
    const positionsColDefs = rightColDefs.filter(c =>
      !['pnl_per_share', 'inv_val', 'cur_val'].includes(c.colId)
    );
    if (gridPositionsEl) {
      gridPositions = makeBucketGrid(gridPositionsEl, positionsColDefs,
        'No positions in the active book.', [], {
          postSortRows: pairGroupPostSort,
          // Pinned TOTAL row bypass fix — re-apply on every filter change
          // (quick filter via the symbol search box, or a column/floating
          // filter), not just on the next row-data poll.
          onFilterChanged: () => _applyPinnedTotal(gridPositions, _lastPositionsTotalRows),
        });
      gridPositionsReady = true;
      // Draft-row long-press select (2026-10 round 2, mobile gesture pair
      // to the onCellContextMenu right-click branch above).
      _bindDraftTouchLongPress(gridPositionsEl);
    }
    if (gridHoldingsEl) {
      gridHoldings = makeBucketGrid(gridHoldingsEl, holdingsColDefs,
        'No holdings in the active book.', [], {
          onFilterChanged: () => _applyPinnedTotal(gridHoldings, _lastHoldingsTotalRows),
        });
      gridHoldingsReady = true;
    }
    }  // end main symbols grid block

    // Positions Summary grid — Account | Day P&L | Day % | P&L
    if (showSummary && positionsSummaryEl) {
      const posSummaryCols = mkPosSummaryCols({ numericHdr, pnlCellClass, dirCellClass, aggFmtGrid, pctFmtGrid });
      positionsSummaryGrid = createGrid(positionsSummaryEl, {
        theme: 'legacy',
        columnDefs: posSummaryCols,
        rowData: [],
        getRowId: summaryRowId,
        defaultColDef: PULSE_DEFAULT_COL_DEF,
        sortingOrder: PULSE_SORTING_ORDER,
        domLayout: 'autoHeight',
        rowHeight: mkBaseGridOpts().rowHeight,
        // headerHeight mirrors rowHeight (2026-10-18 header=row parity fix) —
        // same mkBaseGridOpts() SSOT, pulled individually like rowHeight
        // above rather than spreading the whole object, for the same reason.
        headerHeight: mkBaseGridOpts().headerHeight,
      });
      syncGridRowHeightVar(positionsSummaryEl);
      positionsSummaryReady = true;
    }

    // Holdings Summary grid — Account | Day P&L | Day % | P&L | P&L % | Cur Val | Inv Val
    if (showSummary && holdingsSummaryEl) {
      const holdSummaryCols = mkHoldSummaryCols({ RA, numericHdr, pnlCellClass, dirCellClass, aggFmtGrid, pctFmtGrid });
      holdingsSummaryGrid = createGrid(holdingsSummaryEl, {
        theme: 'legacy',
        columnDefs: holdSummaryCols,
        rowData: [],
        getRowId: summaryRowId,
        defaultColDef: PULSE_DEFAULT_COL_DEF,
        sortingOrder: PULSE_SORTING_ORDER,
        domLayout: 'autoHeight',
        rowHeight: mkBaseGridOpts().rowHeight,
        // headerHeight mirrors rowHeight (2026-10-18 header=row parity fix) —
        // same mkBaseGridOpts() SSOT, pulled individually like rowHeight
        // above rather than spreading the whole object, for the same reason.
        headerHeight: mkBaseGridOpts().headerHeight,
      });
      syncGridRowHeightVar(holdingsSummaryEl);
      holdingsSummaryReady = true;
    }

    // Funds grid — per-account margins.
    if (showFunds && fundsEl) {
      const fundsCols = mkFundsCols({ RA, numericHdr, dirCellClass, aggFmtGrid });
      fundsGrid = createGrid(fundsEl, {
        theme: 'legacy',
        columnDefs: fundsCols,
        rowData: [],
        getRowId: summaryRowId,
        defaultColDef: PULSE_DEFAULT_COL_DEF,
        sortingOrder: PULSE_SORTING_ORDER,
        domLayout: 'autoHeight',
        rowHeight: mkBaseGridOpts().rowHeight,
        // headerHeight mirrors rowHeight (2026-10-18 header=row parity fix) —
        // same mkBaseGridOpts() SSOT, pulled individually like rowHeight
        // above rather than spreading the whole object, for the same reason.
        headerHeight: mkBaseGridOpts().headerHeight,
      });
      syncGridRowHeightVar(fundsEl);
      fundsReady = true;
    }
  }

  // ── handleRowClick helpers ────────────────────────────────────────
  // Returns true when a cell-button click was consumed so the outer
  // dispatcher can short-circuit without opening the order ticket.
  // Note: remove-button does NOT call stopPropagation (intentional);
  // move + actions buttons do — preserve that asymmetry.
  function _tryHandleRowButton(ev, /** @type {HTMLElement | null} */ target) {
    const rmBtn = target?.closest?.('.sym-remove');
    if (rmBtn) {
      const itemId = Number(rmBtn.getAttribute('data-item'));
      const listId = Number(rmBtn.getAttribute('data-list'));
      if (itemId && listId) removeItem(listId, itemId);
      return true;
    }
    // ▲/▼ group-move buttons — bump the row's whole underlying group
    // up or down. Bucket membership is preserved.
    const moveBtn = target?.closest?.('.sym-move');
    if (moveBtn) {
      ev.event?.stopPropagation?.();
      const dir = Number(moveBtn.getAttribute('data-dir')) || 0;
      if (dir !== 0) moveGroup(ev.data, dir);
      return true;
    }
    // ⋯ actions button — opens the right-click context menu anchored
    // to the button's bottom-right corner.
    const actBtn = target?.closest?.('.sym-actions');
    if (actBtn) {
      ev.event?.stopPropagation?.();
      const rect = /** @type {DOMRect} */ (actBtn.getBoundingClientRect());
      openContextMenu(
        { clientX: rect.right, clientY: rect.bottom + 4, preventDefault: () => {} },
        ev.data,
      );
      return true;
    }
    // Position-state badge (GTT/paired/orphan) — shows the badge's own
    // "what does this state mean" explanation (badge.tooltip, read
    // straight off the button's own `title=` attribute — see
    // pulseColumns.js's `pos_state` cellRenderer) via InfoHint, same
    // click-to-show-meaning pattern as the Exp Close tab's band-label/
    // id-chip buttons in CandidateLegRow.svelte. Always consumed
    // (returns true) so a click never falls through to the order ticket.
    // Clicking the SAME badge again closes the popup; a different badge
    // re-anchors it.
    const pinBtn = target?.closest?.('.pos-state-badge-btn');
    if (pinBtn) {
      ev.event?.stopPropagation?.();
      if (_stateInfoOpen && _stateInfoAnchor === pinBtn) {
        _stateInfoOpen = false;
      } else {
        _stateInfoAnchor = /** @type {HTMLElement} */ (pinBtn);
        _stateInfoText = pinBtn.getAttribute('title') || '';
        _stateInfoOpen = true;
      }
      return true;
    }
    return false;
  }

  /** Toggle one draft row's selection membership and redraw so the
   *  `.draft-row-selected` row class (applied via getRowClass) picks up
   *  the change — `redrawRows()` (not refreshCells) because getRowClass
   *  is only re-evaluated on a row redraw, not a cell-level refresh.
   *  2026-10-22 unification: this is now reached ONLY via the unified
   *  context menu's "Select for clear" item (a single deliberate button
   *  click) — the long-press/right-click GESTURE itself no longer calls
   *  this directly (it opens the menu instead, same as every other row
   *  type), so the old entry-point de-dupe guard (which existed solely
   *  because a mobile browser could fire the SAME physical long-press
   *  twice into a direct toggle) is gone — opening a menu twice for one
   *  gesture is harmless (idempotent), unlike toggling a selection twice. */
  function _toggleDraftSelectedAndRedraw(/** @type {number} */ id) {
    if (!Number.isFinite(id)) return;
    _toggleDraftSelected(id);
    try { gridPositions?.redrawRows(); } catch (_) {}
  }

  // Derive BUY/SELL side from the position's signed qty.
  function _computeTicketSide(/** @type {any} */ r) {
    if (r.src?.p && r.qty_pos > 0) return 'SELL';
    return 'BUY';
  }

  /** Resolve a row's `tradingsymbol` through the virtual-root map
   *  before it's used for `getInstrument`/`openTicket`. Most virtual-
   *  root MCX rows already carry the real resolved contract in
   *  `r.tradingsymbol` (resolved upstream), so this is a no-op for
   *  them. It matters for a row whose OWN `tradingsymbol` is still the
   *  bare virtual-root string (e.g. a watchlist item added via the
   *  symbol picker's virtual-root suggestion, or a stub anchor row) —
   *  unresolved, `getInstrument` misses (lot/qty come back 0) and
   *  Submit would send the literal root string ("GOLD") to the broker.
   *
   *  Awaits `_instrumentsReady` FIRST — `resolveVirtual()` reads the
   *  rootOf.js front/back-month map, which is only seeded once the
   *  instruments cache is warm. Resolving before that await would read
   *  a cold map on a click that lands right after page load and wrongly
   *  report `ok: false` for a root that's actually resolvable once the
   *  cache catches up a moment later.
   *
   *  `ok: false` only on a genuine cold-cache/unresolvable miss — same
   *  "bare alpha root on an MCX/CDS row, unresolved by `resolveVirtual`"
   *  shape `isVirtualRootShape()` (rootOf.js) tests, also used by the
   *  derivatives Legs-anchor-row click guard
   *  (`+page.svelte:_anchorIsTradable`) — callers must skip opening the
   *  ticket rather than open it with a broken symbol. */
  async function _resolveRowTicketSymbol(/** @type {any} */ r) {
    await _instrumentsReady;
    const rawSym = String(r?.tradingsymbol || '').toUpperCase();
    const exch = String(r?.exchange || '').toUpperCase();
    const resolved = String(resolveVirtual(rawSym, exch) || '').toUpperCase();
    const isUnresolvedVirtualRoot = isVirtualRootShape(rawSym, exch) && resolved === rawSym;
    return { symbol: resolved, ok: !isUnresolvedVirtualRoot };
  }

  // Lazy-resolve realAccounts if onMount hasn't finished yet.
  async function _ensureRealAccountsLoaded() {
    if (realAccounts.length) return;
    try {
      const r2 = await fetchAccounts();
      realAccounts = (r2?.accounts || [])
        .map(/** @param {any} a */ (a) => String(a?.account_id || ''))
        .filter(Boolean);
    } catch (_) { /* leave empty — ticket's self-fetch backstop will fill */ }
  }

  // Build and open the order ticket from a unified row object.
  // Use the row's own account field directly — each position/holding
  // row carries one unmasked account id for admin sessions.
  async function _openTicketFromRow(/** @type {any} */ r) {
    // Resolve a bare virtual-root tradingsymbol (see
    // `_resolveRowTicketSymbol`'s own doc, including its own
    // `_instrumentsReady` await) BEFORE it's used for lot-size lookup or
    // the ticket itself — a genuinely unresolvable root (cold cache)
    // skips opening the ticket rather than submitting a broken symbol.
    // D2 fix (2026-09): the instruments-cache wait matters here too — a
    // click that lands before the cache has loaded (first click after
    // page load / a fresh trading day) used to fall back to a bogus
    // lot=1, and OrderTicket then sent the raw contract count as if it
    // were lots, a ~75x oversize CLOSE order. `_resolveRowTicketSymbol`
    // already awaited the SAME cache, so by here it's warm.
    const { symbol: _tsym, ok: _tsymOk } = await _resolveRowTicketSymbol(r);
    if (!_tsymOk) return;
    const inst = getInstrument?.(_tsym);
    const lot = Number(inst?.ls) || 0;
    const side = _computeTicketSide(r);
    const isRealAcct = (/** @type {any} */ a) => !!(a && !String(a).includes('#'));
    const preAccount = isRealAcct(r.account) ? String(r.account) : '';
    await _ensureRealAccountsLoaded();
    // Pass currentQty (signed position qty) so SymbolPanel's footer
    // Submit button reflects the real pending action ("Submit · CLOSE ·
    // SELL 75") for position rows. Watchlist/mover/anchor rows (no
    // position) get currentQty=0.
    const posQty = r.src?.p ? (Number(r.qty_pos) || 0) : 0;
    openTicket({
      symbol:     _tsym,
      exchange:   r.exchange,
      side,
      qty:        Math.abs(posQty) || lot,
      lotSize:    lot,
      accounts:   realAccounts,
      account:    preAccount,
      currentQty: posQty,
      action:     posQty !== 0 ? 'close' : 'open',
      // 2026-11 real-money audit fix — pass the row's own REAL product
      // (MIS/NRML/CNC) so a "Close" click prepares a close in the SAME
      // product the position is actually held in. `r.product` is only
      // set when every leg merged into this row agreed on one product
      // (see mergePositionRows); `undefined` here lets OrderTicket fall
      // back to its own default (NRML for F&O / CNC for equity) exactly
      // as before this fix, rather than guessing a possibly-wrong one.
      product:    posQty !== 0 ? (r.product || undefined) : undefined,
    });
  }

  // "Place order" context-menu item (2026-10-22 unification) — a
  // GENERIC, always-BUY-default ticket, distinct from `_openTicketFromRow`
  // above (which is reverse-side/close-biased whenever a position
  // exists — the same ticket a plain row click has always opened). The
  // menu needs both: "Place order" for adding a fresh leg regardless of
  // any existing position's direction, and "Close (sell/buy)" (wired to
  // `_openTicketFromRow`) for flattening it. For watchlist/mover rows
  // with no position, the two are functionally identical (both open a
  // fresh BUY/open ticket) — Close simply never renders there since
  // currentQty is 0.
  async function _openTicketGeneric(/** @type {any} */ r) {
    // Same bare virtual-root resolve/guard as `_openTicketFromRow` — see
    // `_resolveRowTicketSymbol`'s own doc (it awaits the instruments
    // cache itself).
    const { symbol: _tsym, ok: _tsymOk } = await _resolveRowTicketSymbol(r);
    if (!_tsymOk) return;
    const inst = getInstrument?.(_tsym);
    const lot = Number(inst?.ls) || 0;
    const isRealAcct = (/** @type {any} */ a) => !!(a && !String(a).includes('#'));
    const preAccount = isRealAcct(r.account) ? String(r.account) : '';
    await _ensureRealAccountsLoaded();
    const posQty = r.src?.p ? (Number(r.qty_pos) || 0) : 0;
    openTicket({
      symbol:     _tsym,
      exchange:   r.exchange,
      side:       'BUY',
      qty:        lot || 1,
      lotSize:    lot,
      accounts:   realAccounts,
      account:    preAccount,
      currentQty: posQty,
      action:     'open',
    });
  }

  // "Promote a draft to a real order" (2026-10; qty/account carried
  // over 2026-11-04) — clicking a draft row (anywhere except the
  // .draft-select-cb checkbox, intercepted earlier in
  // _tryHandleRowButton) opens the SAME pre-filled ticket the
  // derivatives page's own executeDraft() opens: qty from the draft's
  // own recorded size (operator can still adjust it in the ticket),
  // side from the sign of the draft's qty, price from the draft's
  // avg_cost, action:'open' (a draft is always a hypothetical NEW
  // position, never a close).
  // `_draftId` threads through so the SymbolPanel onSubmit handler below
  // can clean up the originating payoffDrafts entry on a real PAPER/LIVE
  // fill — nothing here auto-submits; the operator still reviews/edits
  // in the ticket and presses Submit themselves.
  async function _openTicketFromDraftRow(/** @type {any} */ r) {
    await _instrumentsReady;
    const sym  = String(r.tradingsymbol || '').toUpperCase();
    const inst = getInstrument?.(sym);
    const lot  = Number(inst?.ls) || 0;
    const side = Number(r.qty_pos) < 0 ? 'SELL' : 'BUY';
    const isRealAcct = (/** @type {any} */ a) => !!(a && !String(a).includes('#'));
    const preAccount = isRealAcct(r.account) ? String(r.account) : '';
    await _ensureRealAccountsLoaded();
    const avg = Number(r.avg_combined);
    // Exchange resolution (2026-10-23 fix, live incident: a hardcoded
    // 'NFO' default here reached OrderTicket as a misleading hint on an
    // instruments-cache miss — an MCX GOLD option showed the generic
    // "Market closed" warning while MCX was genuinely open). OrderTicket
    // itself now does the SAME root-based rescue as a last resort before
    // trusting this hint, but resolve it here too so the hint is never
    // actively wrong when the cache IS warm for the contract's root
    // future even though the option row itself missed.
    const _draftRoot = sym.match(/^([A-Z]+)/)?.[1] || '';
    const _draftRootFut = _draftRoot && findNearestFuture ? findNearestFuture(_draftRoot) : null;
    openTicket({
      symbol:    sym,
      exchange:  r.exchange || inst?.e || _draftRootFut?.e || 'NFO',
      side,
      action:    'open',
      // 2026-11-04 fix (operator: "basically the draft position
      // details to be used to place the order in the same direction")
      // — carries over the draft's own unsigned contract qty (same
      // units OrderTicket's `qty` prop expects — raw contracts, not
      // lots; `r.qty_pos` is payoffDrafts' signed contracts via
      // draftEntryToPositionRow). Falls back to one lot only when the
      // draft's own qty is missing/zero. Mirrors the equivalent fix in
      // derivatives/+page.svelte's executeDraft().
      qty:       Math.abs(Number(r.qty_pos) || 0) || lot || 1,
      lotSize:   lot,
      price:     Number.isFinite(avg) && avg > 0 ? avg : undefined,
      accounts:  realAccounts,
      account:   preAccount,
      _draftId:  r.draftId,
      // Draft → real promotion (2026-10, addendum 4): only Ticket/Chart
      // may be active — Chain and CLI don't apply to a single-leg
      // what-if promotion. SymbolPanel falls back to allowedTabs[0]
      // ('ticket') for any unresolved default, which is exactly what
      // this flow wants. Mirrors the derivatives page's own
      // executeDraft() — both entry points must behave identically.
      allowedTabs: ['ticket', 'chart'],
    });
  }

  async function handleRowClick(ev) {
    if (!ev.data) return;
    const target = /** @type {HTMLElement | null} */ (ev.event?.target ?? null);
    if (_tryHandleRowButton(ev, target)) return;
    if (ev.data.source === 'draft') {
      // Selection mode active (2026-10 round 2) — once at least one draft
      // is selected (via long-press/right-click), a plain click on ANY
      // draft row toggles its membership instead of opening the
      // promote-to-real ticket. Independent of `allowOrders` — selecting
      // a draft for removal isn't placing an order.
      if (_selectedDraftIds.size > 0) {
        _toggleDraftSelectedAndRedraw(Number(ev.data.draftId));
        return;
      }
      if (!allowOrders) return;
      await _openTicketFromDraftRow(ev.data);
      return;
    }
    if (!allowOrders) return;
    await _openTicketFromRow(ev.data);
  }

  /** Mobile long-press for draft rows (2026-10 round 2; action changed
   *  2026-10-22 — see below). Desktop right-click is covered by
   *  onCellContextMenu above (native `contextmenu` event, reliable on
   *  desktop); on touch devices that event is unreliable across browsers
   *  after a long press (the same reason longPress.js exists for the
   *  derivatives Legs grid). ag-Grid's cellRenderer output is a plain
   *  HTML string that gets torn down on virtualization, so a per-row
   *  `use:longPress` Svelte action (as CandidateLegRow.svelte uses for
   *  its own {#each}-rendered rows) can't be attached here — this
   *  delegates the SAME 500ms-press timer on the grid's container
   *  element instead, identifying the row via
   *  `target.closest('[data-draft-id]')` (set by symRenderer on draft
   *  rows only).
   *
   *  2026-10-22 unification: a long-press on a draft row now OPENS THE
   *  UNIFIED MENU at the touch point (same `openContextMenu()` every
   *  other row's right-click/long-press already uses), instead of
   *  directly toggling selection — "Select for clear" is a menu item now.
   *  The touch timer only ever learns the draft's id (from the
   *  `data-draft-id` attribute), not its row object, so the row is
   *  looked up via ag-Grid's own `forEachNode` right before opening —
   *  cheap (one short-lived Positions-bucket scan) and exactly the same
   *  row shape `onCellContextMenu`'s `ev.data` already hands to real
   *  rows.
   *
   *  Mirrors longPress.js's own `fired`-flag + capture-phase click
   *  suppression (that file's lines 11/19-21/37-45) — without it, the
   *  synthetic `click` a browser fires after `touchend` reaches
   *  `handleRowClick` a moment after the timer already opened the menu.
   *  Handles `pointercancel`-equivalent touch events (touchend/
   *  touchcancel/touchmove) exactly like longPress.js. */
  function _bindDraftTouchLongPress(/** @type {HTMLElement | null} */ el) {
    if (!el) return;
    const DELAY = 500;
    /** @type {ReturnType<typeof setTimeout> | null} */
    let timer = null;
    let fired = false;
    function clearTimer() { if (timer) clearTimeout(timer); timer = null; }
    function onTouchStart(/** @type {TouchEvent} */ e) {
      clearTimer();
      fired = false;
      const hit = /** @type {HTMLElement | null} */ (e.target)?.closest?.('[data-draft-id]');
      if (!hit) return;
      const id = Number(hit.getAttribute('data-draft-id'));
      const t = e.touches[0];
      const x = t?.clientX ?? 0;
      const y = t?.clientY ?? 0;
      timer = setTimeout(() => {
        timer = null;
        fired = true;
        /** @type {any} */ let row = null;
        try { gridPositions?.forEachNode((node) => { if (Number(node.data?.draftId) === id) row = node.data; }); } catch (_) {}
        if (row) openContextMenu({ clientX: x, clientY: y, preventDefault: () => {} }, row);
      }, DELAY);
    }
    el.addEventListener('touchstart', onTouchStart, { passive: true });
    el.addEventListener('touchend',    clearTimer);
    el.addEventListener('touchcancel', clearTimer);
    el.addEventListener('touchmove',   clearTimer);
    // Capture phase so this runs BEFORE ag-Grid's own row click listener
    // (attached directly on the `.ag-row` element, bubble phase) — fired
    // stays true only for the trailing synthetic click right after the
    // timer opened the menu, then resets so a genuinely separate next tap
    // is never swallowed.
    el.addEventListener('click', (e) => {
      if (fired) {
        e.preventDefault();
        e.stopPropagation();
        fired = false;
      }
    }, { capture: true });
  }

  function openTicket(p) { ticketProps = { defaultTab: 'ticket', ...p }; }
  function closeTicket() { ticketProps = null; }

  async function removeItem(/** @type {number} */ listId, /** @type {number} */ itemId) {
    try {
      await removeWatchlistItem(listId, itemId);
      await loadActive();
    } catch (e) { error = e.message; }
  }

  // makeListAndClose was retired when the standalone "New watchlist"
  // section folded into the Watchlist target dropdown — list creation
  // now happens lazily inside _resolveTargetListId() the moment the
  // operator clicks Add with target = 'NEW'.

  // ── Context menu ─────────────────────────────────────────────────
  // Outside-click/Esc dismissal is now owned entirely by
  // SymbolContextMenu.svelte itself (2026-10-22) — the old `ctxMenuEl` +
  // `onDocClick` pair (dismissing the hand-rolled `<div class="ctx-menu">`
  // this component used to render directly) is gone along with that
  // markup.
  /** @type {{ x: number, y: number, row: any } | null} */
  let ctxMenu = $state(null);

  function openContextMenu(ev, row) {
    ev.preventDefault();
    ctxMenu = { x: ev.clientX, y: ev.clientY, row };
  }
  function closeContextMenu() { ctxMenu = null; }

  function ctxOpenOptions(row) {
    closeContextMenu();
    window.location.href = openInOptionsHref(row.tradingsymbol, row.underlying);
  }
  async function ctxCopySymbol(row) {
    closeContextMenu();
    await copySymbolToClipboard(row.tradingsymbol || '');
  }
/** 📈 Chart action — opens ChartModal directly for the row's symbol.
   *  SymbolPanel's TABS no longer includes 'chart' (it was retired when
   *  ChartModal became the dedicated chart surface), so opening via
   *  openTicket({defaultTab:'chart'}) produced a blank modal body.
   *  We now open ChartModal independently using _chartModalSym/_chartModalExch. */
  function ctxOpenChart(row) {
    closeContextMenu();
    const sym = String(row.tradingsymbol || '').trim();
    if (!sym) return;
    _openChartModal(sym, String(row.exchange || '').trim());
  }

  async function ctxRemoveWatch(row) {
    closeContextMenu();
    if (row.watchlist_item_id && row.watchlist_list_id) {
      await removeItem(row.watchlist_list_id, row.watchlist_item_id);
    }
  }
  /** Add the symbol to the focused / first-active watchlist. Mirror of
   *  the existing keyboard "+" handler. */
  async function ctxAddWatch(row) {
    closeContextMenu();
    const sym  = String(row.tradingsymbol || '').trim();
    const exch = String(row.exchange || 'NFO').trim();
    if (!sym) return;
    const targetId = focusedListId ?? [...activeIds][0];
    if (!targetId) return;
    try {
      await addToWatchlistDeduped(targetId, sym, exch);
      // Reload active watchlists so the row materialises immediately
      // without waiting for the next refresh cycle.
      await loadActive();
    } catch (e) {
      // 409 = already in list — silently ignore, the operator's
      // intent (have this symbol in the list) is already satisfied.
      const msg = String(/** @type {any} */ (e)?.message || '');
      if (!/already/i.test(msg)) {
        console.warn('Add to watchlist failed:', e);
      }
    }
  }

  function ctxOpenOrders(row) {
    closeContextMenu();
    const sym = encodeURIComponent(row.tradingsymbol || '');
    window.location.href = `/orders?symbol=${sym}`;
  }
  function ctxOpenLog(/** @type {any} */ _row) {
    closeContextMenu();
    // Open the layout-mounted ActivityLogModal singleton via store
    // instead of mounting a second instance here that races the
    // layout's. Duplication-audit P1 fix.
    openActivityModal();
  }

  // Position-state badge info popup (2026-10) — opened from the Positions
  // bucket's `.pos-state-badge-btn` click (`_tryHandleRowButton` above).
  // Shows the badge's own tooltip text via InfoHint, anchored to the
  // clicked button element (ag-Grid renders this cell from an innerHTML
  // string, so there's no `bind:this` — the real DOM node from the
  // click's own `target.closest(...)` is used as the anchor instead).
  let _stateInfoAnchor = $state(/** @type {HTMLElement | null} */ (null));
  let _stateInfoOpen   = $state(false);
  let _stateInfoText   = $state('');

  // Chart modal state — opened by the "Chart →" context-menu item.
  // Does NOT go through SymbolPanel (the chart tab was retired from
  // TABS; opening with defaultTab:'chart' produced a blank modal body).
  let _chartModalSym  = $state('');
  let _chartModalExch = $state('');
  // Modal open flag — separate from the symbol so {#if} reactivity
  // depends on a boolean, not the same string the modal also reads as
  // its `symbol` prop. Closing the modal sets _chartModalOpen=false
  // synchronously, then clears the symbol/exchange after a microtask
  // so the unmount path doesn't see a transient empty-string symbol.
  let _chartModalOpen = $state(false);
  function _openChartModal(/** @type {string} */ sym, /** @type {string} */ exch) {
    _chartModalSym  = String(sym  || '');
    _chartModalExch = String(exch || '');
    _chartModalOpen = true;
  }
  function _closeChartModal() {
    _chartModalOpen = false;
    queueMicrotask(() => { _chartModalSym = ''; _chartModalExch = ''; });
  }

  // ── Keyboard shortcuts ────────────────────────────────────────────
  let pulseWrapper = $state(/** @type {HTMLElement | null} */ (null));

  function handleKeydown(ev) {
    // Never intercept shortcuts when typing in an input/textarea.
    const tag = /** @type {HTMLElement} */ (ev.target).tagName;
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;

    if (ev.key === 'Escape') {
      if (ctxMenu) { closeContextMenu(); return; }
      if (optionPickerUnderlying) { closeOptionPicker(); return; }
      // This whole `searchOpen` branch (and everything above it in this
      // function) is already unreachable while the Add popup is open —
      // AddToPulseModal / SymbolSearchInput register their own
      // layerStack layers, and that coordinator's capture-phase
      // document listener calls stopPropagation() before this bubble-
      // phase `document` listener ever runs. Left as a harmless no-op
      // fallback rather than removed, matching the pre-existing
      // (already dead) code directly below it.
      if (searchOpen) { closeSearch(); return; }
      ticketProps = null;
      return;
    }
    if (ev.key === '/') {
      ev.preventDefault();
      if (!isDemo) openSearch();
      return;
    }
  }

  // Column-state persistence retired in the 6-grid refactor — the
  // single-grid getColumnState/applyColumnState pattern doesn't map
  // cleanly when there are 6 separate ag-Grid instances each with a
  // different columnDef shape (left-style vs right-style). Operators
  // can still sort + resize columns in-session; the values just
  // don't carry across reloads. If we need cross-session persistence
  // back, the new shape would be a per-grid map: {bucket: state}.

  // ── Per-source subtotals (item 1) ─────────────────────────────────
  const subtotals = $derived.by(() => {
    const rows = unifiedRows;
    let hDayPnl = 0, hPnl = 0, hCurVal = 0, hCount = 0;
    let pDayPnl = 0, pPnl = 0, pCount = 0;
    let mCount = 0, mTopSym = '', mTopPct = /** @type {number|null} */ (null);

    for (const r of rows) {
      if (r.src?.h) {
        hDayPnl += Number(r.day_pnl) || 0;
        hPnl    += Number(r.pnl)     || 0;
        // Cur Val: qty_hold × ltp
        const cv = (Number(r.qty_hold) || 0) * (Number(r.ltp) || 0);
        hCurVal += cv;
        hCount++;
      }
      if (r.src?.p) {
        pDayPnl += Number(r.day_pnl) || 0;
        pPnl    += Number(r.pnl)     || 0;
        pCount++;
      }
      if (r.src?.m) {
        mCount++;
        const pct = r._mover_change_pct;
        if (pct != null && (mTopPct == null || Math.abs(pct) > Math.abs(mTopPct))) {
          mTopPct = pct;
          mTopSym = r.tradingsymbol || '';
        }
      }
    }
    return { hDayPnl, hPnl, hCurVal, hCount, pDayPnl, pPnl, pCount, mCount, mTopSym, mTopPct };
  });

  const hasSubtotals = $derived(
    subtotals.hCount > 0 || subtotals.pCount > 0 || subtotals.mCount > 0
  );
</script>

<div bind:this={pulseWrapper}
     class={flat ? 'mp-flat-wrap' : 'algo-status-card p-1.5'}
     data-status="inactive">

  {#if error}
    <div class="mb-2 p-2 rounded bg-[var(--c-short-10)] text-[var(--c-short)] text-xs border border-[rgba(248,113,113,0.40)]">{error}</div>
  {/if}
  <!-- Chrome row retired — Show dropdown removed, + moved into the
       Pinned/Watchlist card header, refresh moved into each card's
       own control cluster. -->


  <!-- Per-source subtotals strip retired per operator request — the
       same numbers (Holdings / Positions / Movers totals + top
       mover) are now visible inside each bucket card's grid + tab
       counts, so the strip duplicated information that's already
       on-screen. -->


  <!-- Option picker is rendered as a modal at the BOTTOM of this
       component (search-overlay style) so it sits above all other
       page chrome. The inline-row version was disorienting because
       it appeared below the chrome row AFTER the Add popup closed,
       leaving the operator with no clear visual continuity. -->

  <!-- Operator: 'summary, fund balances, positions/holdings is the
       sequence.' Summary leads (the at-a-glance per-account P&L
       answer), Funds follows as shared cash/margin context, and the
       symbol grids below (when showSymbolsGrid is true) carry the
       per-row drill-down. -->
  {#if showSummary}
    <!-- Positions Summary — per-account Day P&L + P&L. -->
    <div class="mp-section-label">Positions Summary</div>
    <div bind:this={positionsSummaryEl} class="ag-theme-quartz ag-theme-algo summary-grid mb-2"></div>
    <!-- Holdings Summary — per-account Day P&L + P&L + Cur Val. -->
    <div class="mp-section-label">Holdings Summary</div>
    <div bind:this={holdingsSummaryEl} class="ag-theme-quartz ag-theme-algo summary-grid mb-2"></div>
  {/if}

  {#if showFunds}
    <!-- Funds strip — per-account Cash / Avail Margin / Used Margin /
         Collateral. Shared cash/margin context between Positions
         and Holdings summaries above. -->
    <div class="mp-section-label">Funds</div>
    <div bind:this={fundsEl} class="ag-theme-quartz ag-theme-algo funds-grid mb-2"></div>
  {/if}

  {#if showSymbolsGrid}
    <!-- Slice 7g — strategy filter chip lives above the grids,
         next to the Symbols section label. Hides itself when no
         strategies exist. Active pick narrows Positions + Holdings
         grids on the right to symbols with open lots in that
         strategy. Other grids (Pinned / Watchlist / Movers) are
         intentionally unaffected — they're book-wide market scan
         surfaces, not per-strategy. -->
    {#if showSummary || showFunds}
      <div class="mp-section-label mp-section-with-picker">
        <span>Symbols</span>
        <StrategyPicker label="Strategy" />
      </div>
    {:else}
      <div class="mp-section-with-picker mp-picker-standalone">
        <StrategyPicker label="Strategy" />
      </div>
    {/if}
    <!--
      Desktop ≥lg: two side-by-side grids inside a flex row.
      Mobile <lg: same divs stack vertically (column).
      Each grid scrolls independently — viewport whitespace on
      wide displays goes to the right grid rather than padding
      the unified grid's empty right margin.
        Left  → Pinned (pinned-top strip) · Watchlist · Movers
        Right → Positions · Holdings (each with a TOTAL pinned at top)
      Mobile single-column reading order: left content first,
      then right (so Positions / Holdings appear after the
      watchlist content on phones — same scan order as the
      original unified grid).
    -->
    <!--
      Two-column layout — desktop puts monitoring surfaces on the
      LEFT (Pinned · Watchlist · Winners · Losers, stacked) and the
      operator's book on the RIGHT (Account picker · Positions ·
      Holdings, stacked). Mobile collapses to a single column with
      the natural reading order (left col items first, then right).
      Each .mp-bucket-wrap carries its own header label + the
      ag-Grid container.
    -->
    <div class="mp-layout">
      <div class="mp-col mp-col-left">
        <!--
          Pinned + Watchlist merged into ONE tabbed card. Top tab
          strip picks the visible feed (Pinned ★ or Watchlist N).
          The + button anchors immediately after the top tabs
          (operator: "+ before expand/contract"). Two ag-Grid
          containers always live in the DOM so bind:this lands at
          mount time; CSS hides the inactive one via display:none.
          ag-Grid's ResizeObserver re-measures the active grid
          when the operator flips tabs.
        -->
        <section class="mp-bucket-wrap mp-bucket-pinwatch"
                 class:fs-card-on={_fsPinWatch}
                 style="--bucket-rows:{_bRowsPinWatch}">
          <CardHeader
            bind:isFullscreen={_fsPinWatch}
            bind:filter={_filterPinWatch}
            label="Pinned/Watchlist"
            onRefresh={refreshAllNow}
            refreshLoading={_refreshing}
            onDownload={() => (topTab === 'pinned' ? gridPinned : gridWatch)?.exportDataAsCsv({ fileName: 'watchlist.csv' })}
          >
            <!-- Top-tab strip. Pinned (Default + Markets merged feed)
                 lives on the left; each operator-created watchlist is
                 its own peer tab to the right, labelled with the list
                 name directly. No generic "Watchlist" wrapper or
                 sub-tabs — operator request: "there should not be any
                 watchlist tab. it should be the tab I have created".
                 AlgoTabs supplies the canonical underline-on-active
                 decoration shared with every other tab strip on the
                 site. Per-tab color: amber for Pinned, sky for each
                 user watchlist so the operator can still distinguish
                 the two feed families at a glance. Watchlist ids are
                 string-encoded as `wl:<id>` since AlgoTabs uses string
                 ids; onChange decodes back to the number/'pinned'
                 union the rest of MarketPulse expects. -->
            {#snippet left()}
              <!-- Left-bar accent (2026-10-12, operator: "in pinned panel
                   pulse add left vertical bar like other panels") — the
                   other 4 bucket panels get this via their own
                   .mp-bucket-label span's border-left; Pinned has no such
                   span (AlgoTabs replaces it), so the bar is applied to a
                   thin wrapper around the tabs instead, same 3px/amber
                   treatment (amber already being this panel's own
                   established identity color — see the AlgoTabs color
                   props right below). border-left-color set directly
                   (not via color+currentColor) so it doesn't cascade an
                   unwanted text color into AlgoTabs' own children. -->
              <div class="mp-pinwatch-leftbar">
                <AlgoTabs
                  tabs={[
                    { id: 'pinned', label: 'Pinned', color: /** @type {const} */ ('amber') },
                    /* Operator (2026-07-01): "active tab text color must be
                       consistent". User-created watchlists previously took
                       the sky variant to distinguish them from Pinned; now
                       every tab shares the canonical amber palette so the
                       active state reads uniform across the platform. */
                    ..._userLists.map(l => ({ id: `wl:${l.id}`, label: l.name, color: /** @type {const} */ ('amber') }))
                  ]}
                  value={topTab === 'pinned' ? 'pinned' : `wl:${topTab}`}
                  onChange={(id) => { topTab = id === 'pinned' ? 'pinned' : Number(id.slice(3)); }}
                  compact={true}
                />
              </div>
              <!-- Watchlist add button — opens the Add-to-Pulse modal
                   (add a symbol, create a new watchlist, rename, delete).
                   Plain "+" is the canonical affordance for "add entry".
                   Same shortcut (/). -->
              {#if !isDemo}
                <button onclick={openSearch}
                        title="Add to watchlist (/)"
                        aria-label="Add to watchlist"
                        class="mp-add-btn">+</button>
              {/if}
            {/snippet}
            {#snippet right()}
              <!-- "Reset all overrides" (2026-10-22, relocated from the
                   per-row context menu during its unification) — this
                   isn't a row-scoped action (it clears the WHOLE board's
                   manual group-order + detached-symbol state, both
                   persisted to localStorage via saveGroupOrder/
                   saveDetached), so it belongs at the card level, not
                   buried in a single row's menu. Lives on this card
                   specifically since groupOrder/detachedSymbols' most
                   visible effect is the Pinned bucket's own sort
                   (pinnedTopRows filters out detached symbols). Hidden
                   entirely (not disabled) when there's nothing to reset —
                   same "absent, not disabled" convention as the draft
                   Clear/Cancel buttons elsewhere on this page. -->
              {#if hasOverrides && !isDemo}
                <button type="button" class="mp-reset-overrides-btn"
                  onclick={resetOverrides}
                  title="Reset all group-order and detached-symbol overrides">
                  ↻ Reset overrides
                </button>
              {/if}
            {/snippet}
          </CardHeader>
          <!-- Sub-tab strip retired — each user watchlist now lives
               as its own top-tab next to Pinned. -->

          <!-- Both ag-Grid containers stay in the DOM at all times so
               bind:this lands before mountGrid() runs. CSS hides the
               inactive one — switching tabs is a paint-only flip,
               no remount. -->
          <div bind:this={gridPinnedEl}
               class="ag-theme-quartz ag-theme-algo bucket-grid"
               class:mp-grid-hidden={topTab !== 'pinned'}></div>
          <div bind:this={gridWatchEl}
               class="ag-theme-quartz ag-theme-algo bucket-grid"
               class:mp-grid-hidden={typeof topTab !== 'number'}></div>
        </section>
        {#if showWinners}
          <section class="mp-bucket-wrap mp-bucket-winners"
                   class:is-empty={_winnersTotal === 0}
                   class:fs-card-on={_fsWinners}
                   style="--bucket-rows:{_bRowsWinners}">
            <CardHeader
              bind:isFullscreen={_fsWinners}
              bind:filter={_filterWinners}
              label="Gainers"
              onRefresh={refreshAllNow}
              refreshLoading={_refreshing}
              onDownload={() => gridWin?.exportDataAsCsv({ fileName: 'winners.csv' })}
            >
              {#snippet left()}
                <span class="mp-bucket-label algo-label-decor mp-bucket-label-winners">Gainers</span>
              {/snippet}
              {#snippet middle()}
                <div class="mp-head-tabs scroll-x">
                  <AlgoTabs
                    tabs={MOVER_TABS.map(t => ({ id: t, label: MOVER_TAB_LABEL[t], badge: winnerCounts[t] || undefined }))}
                    value={_effWinTab}
                    onChange={(id) => { winTab = /** @type {MoverTab} */ (id); }}
                    compact={true}
                  />
                </div>
              {/snippet}
            </CardHeader>
            <div bind:this={gridWinEl} class="ag-theme-quartz ag-theme-algo bucket-grid"></div>
          </section>
        {/if}
        {#if showLosers}
          <section class="mp-bucket-wrap mp-bucket-losers"
                   class:is-empty={_losersTotal === 0}
                   class:fs-card-on={_fsLosers}
                   style="--bucket-rows:{_bRowsLosers}">
            <CardHeader
              bind:isFullscreen={_fsLosers}
              bind:filter={_filterLosers}
              label="Losers"
              onRefresh={refreshAllNow}
              refreshLoading={_refreshing}
              onDownload={() => gridLose?.exportDataAsCsv({ fileName: 'losers.csv' })}
            >
              {#snippet left()}
                <span class="mp-bucket-label algo-label-decor mp-bucket-label-losers">Losers</span>
              {/snippet}
              {#snippet middle()}
                <div class="mp-head-tabs scroll-x">
                  <AlgoTabs
                    tabs={MOVER_TABS.map(t => ({ id: t, label: MOVER_TAB_LABEL[t], badge: loserCounts[t] || undefined }))}
                    value={_effLoseTab}
                    onChange={(id) => { loseTab = /** @type {MoverTab} */ (id); }}
                    compact={true}
                  />
                </div>
              {/snippet}
            </CardHeader>
            <div bind:this={gridLoseEl} class="ag-theme-quartz ag-theme-algo bucket-grid"></div>
          </section>
        {/if}
      </div>

      <div class="mp-col mp-col-right">
        <!-- detectOverflow={false} (2026-10-13) — CardHeader's default
             auto-hide-Fullscreen-when-not-overflowing heuristic was
             silently removing this card's ONLY Fullscreen button
             whenever the operator's book held zero open positions
             (confirmed via live DOM measurement: agRows.offsetHeight
             === 1, agOverflows === false on a flat account — NOT a
             ch-left crowding/clipping issue as originally suspected).
             Positions' row count swings between 0 and many as trades
             open/close, so the control must stay available
             unconditionally rather than flickering in and out with
             the book's current state. -->
        <section class="mp-bucket-wrap mp-bucket-positions"
                 class:fs-card-on={_fsPositions}
                 style="--bucket-rows:{_bRowsPositions}">
          <CardHeader
            bind:isFullscreen={_fsPositions}
            bind:filter={_filterPositions}
            label="Positions"
            onRefresh={refreshAllNow}
            refreshLoading={_refreshing}
            onDownload={() => gridPositions?.exportDataAsCsv({
              fileName: 'positions.csv',
              // Leakage audit (2026-10) — a draft row's Symbol cell must
              // never leave the grid looking indistinguishable from a
              // real position once it's in a CSV (the grid's own magenta
              // row-draft tint is lost in plain text). processCellCallback
              // is ag-Grid Community's own export hook — no new column
              // needed, and every OTHER cell in the row exports unchanged.
              processCellCallback: (p) => {
                if (p?.column?.getColId?.() === 'tradingsymbol' && p?.node?.data?.source === 'draft') {
                  return `[DRAFT] ${p.value ?? ''}`;
                }
                return p.value;
              },
            })}
            detectOverflow={false}
          >
            {#snippet left()}
              <span class="mp-bucket-label algo-label-decor mp-bucket-label-positions">Positions</span>
              {#if accountPicker && availableAccounts.length > 0}
                <span class="mp-head-sep" aria-hidden="true"></span>
                <div class="mp-head-acct">
                  <AccountMultiSelect bind:value={positionsAccounts}
                    options={availableAccounts.map(a => ({ value: a, label: a }))}
                    ariaLabel="Filter Positions by broker account" />
                </div>
              {/if}
            {/snippet}
            {#snippet right()}
              <!-- 2026-10 round 2: button hidden entirely at 0 selected
                   (was: always rendered, disabled) — selection mode starts
                   via long-press/right-click on a draft row, not a
                   checkbox. Cancel/✕ sits alongside so the operator can
                   exit selection without deleting anything. -->
              {#if _draftRowsPresent && _selectedDraftIds.size > 0}
                <button type="button" class="mp-draft-cancel-btn"
                  onclick={() => {
                    _selectedDraftIds = new Set();
                    try { gridPositions?.redrawRows(); } catch (_) {}
                  }}
                  title="Exit selection without removing anything">
                  ✕
                </button>
                <button type="button" class="mp-clear-drafts-btn"
                  onclick={_clearSelectedDrafts}
                  title="Remove the selected draft position(s) from the Payoff store — not a real broker order">
                  Clear Selected Drafts ({_selectedDraftIds.size})
                </button>
              {/if}
            {/snippet}
          </CardHeader>
          <div bind:this={gridPositionsEl} class="ag-theme-quartz ag-theme-algo bucket-grid"></div>
        </section>
        <section class="mp-bucket-wrap mp-bucket-holdings"
                 class:fs-card-on={_fsHoldings}
                 style="--bucket-rows:{_bRowsHoldings}">
          <CardHeader
            bind:isFullscreen={_fsHoldings}
            bind:filter={_filterHoldings}
            label="Holdings"
            onRefresh={refreshAllNow}
            refreshLoading={_refreshing}
            onDownload={() => gridHoldings?.exportDataAsCsv({ fileName: 'holdings.csv' })}
          >
            {#snippet left()}
              <span class="mp-bucket-label algo-label-decor mp-bucket-label-holdings">Holdings</span>
              {#if accountPicker && availableAccounts.length > 0}
                <span class="mp-head-sep" aria-hidden="true"></span>
                <div class="mp-head-acct">
                  <AccountMultiSelect bind:value={holdingsAccounts}
                    options={availableAccounts.map(a => ({ value: a, label: a }))}
                    ariaLabel="Filter Holdings by broker account" />
                </div>
              {/if}
            {/snippet}
          </CardHeader>
          <div bind:this={gridHoldingsEl} class="ag-theme-quartz ag-theme-algo bucket-grid"></div>
        </section>
      </div>
    </div>
  {/if}
</div>

{#if allowOrders && ticketProps}
  <SymbolPanel
    {...ticketProps}
    onSubmit={(payload) => {
      // 2026-10-16 fix — this was the one SymbolPanel host that closed
      // the modal on every onSubmit call. SymbolPanel's own
      // submitBasket() fires onSubmit ONCE PER PLACED LEG (same shape
      // as a single-order submit), so a multi-leg Chain basket closed
      // the modal after the FIRST leg even though every leg genuinely
      // placed — operator: "instead of showing the order status and
      // keeping the order modal open, it closed it though it placed
      // the order successfully." derivatives/+page.svelte and
      // orders/+page.svelte never close on submit either (toast/
      // refresh only) — matching that pattern here, not the old
      // unconditional close.
      const sym = String(payload?.symbol || '');
      const side = String(payload?.side || '');
      toast.success(sym ? `${side} ${sym} placed` : 'Order placed');
      // Draft → real promotion cleanup (2026-10) — mirrors the
      // derivatives page's own onTicketSubmit() cleanup. Only on a
      // genuine PAPER/LIVE fill (never 'draft' mode, which doesn't
      // place anything) so the originating payoffDrafts entry
      // disappears from every surface that reads the store (this grid,
      // the derivatives Legs grid) once the real order actually lands.
      if ((payload?.mode === 'paper' || payload?.mode === 'live') && ticketProps?._draftId != null) {
        payoffDrafts.remove(ticketProps._draftId);
      }
    }}
    onClose={closeTicket}
    onAddToWatchlist={async (sym, exch) => {
      // Adds the symbol to whichever watchlist the operator currently
      // has focused (or the first active one). Surfaces in the panel
      // header as a `+W` button. Useful when the operator opens
      // SymbolPanel for a contract they don't yet own — e.g. an
      // option strike from a chain pick on /admin/options that
      // they want to track here too.
      const targetId = focusedListId ?? [...activeIds][0];
      if (!targetId) throw new Error('No active watchlist');
      await addToWatchlistDeduped(targetId, sym, exch || 'NFO');
      await loadActive();
    }} />
{/if}

<!-- Unified context menu (2026-10-22) — SymbolContextMenu.svelte, the
     SAME shared component OrderBook/LogPanel/PerformancePage/
     /orders/derivatives all use, replacing MarketPulse's own
     hand-rolled 10-item menu. Row-type-aware via props below, derived
     straight off `ctxMenu.row` (every one of the six buckets funnels
     through the same `openContextMenu()`/`ctxMenu` state, so there is
     exactly one place that needs this derivation). "Reset all
     overrides" is NOT carried over as a per-row item — it isn't row-
     scoped (it resets the WHOLE board's group-order + detached-symbol
     state) — see the Pinned/Watchlist CardHeader's own
     `.mp-reset-overrides-btn` below instead. -->
{#if ctxMenu}
  <SymbolContextMenu
    symbol={ctxMenu?.row?.tradingsymbol}
    exchange={ctxMenu?.row?.exchange || ''}
    x={ctxMenu?.x}
    y={ctxMenu?.y}
    currentQty={ctxMenu?.row?.src?.p ? (Number(ctxMenu?.row?.qty_pos) || 0) : 0}
    isDraft={ctxMenu?.row?.source === 'draft'}
    canPlaceOrders={allowOrders}
    showOpenInOptions={ctxMenu?.row?.source !== 'draft'}
    showCopySymbol={ctxMenu?.row?.source !== 'draft'}
    watchlist={(ctxMenu?.row?.source === 'draft' || isDemo) ? null : {
      inWatchlist: !!ctxMenu?.row?.src?.w && ctxMenu?.row?.watchlist_item_id != null,
    }}
    group={ctxMenu?.row?.source === 'draft' ? null : (
      isDetached(ctxMenu?.row?.tradingsymbol)
        ? { isDetached: true }
        : (ctxMenu?.row?.underlying ? { isDetached: false, hasUnderlying: true } : null)
    )}
    onClose={closeContextMenu}
    onAction={(action) => {
      const row = ctxMenu?.row;
      if (!row) return;
      switch (action) {
        case 'place-order':      _openTicketGeneric(row); break;
        case 'close':            _openTicketFromRow(row); break;
        case 'promote':          _openTicketFromDraftRow(row); break;
        case 'select-draft':
          if (row.draftId != null) _toggleDraftSelectedAndRedraw(Number(row.draftId));
          break;
        case 'chart':            ctxOpenChart(row); break;
        case 'open-options':     ctxOpenOptions(row); break;
        case 'orders':           ctxOpenOrders(row); break;
        case 'log':              ctxOpenLog(row); break;
        case 'copy-symbol':      ctxCopySymbol(row); break;
        case 'add-watchlist':    ctxAddWatch(row); break;
        case 'remove-watchlist': ctxRemoveWatch(row); break;
        case 'detach':           detachSymbol(row); break;
        case 'reattach':         reattachSymbol(row); break;
      }
    }}
  />
{/if}

<!-- ActivityLogModal singleton lives in the (algo) layout via the
     activityModal store — ctxOpenLog above opens it via the store. -->


{#if _chartModalOpen}
  <ChartModal
    symbol={_chartModalSym}
    exchange={_chartModalExch}
    onClose={_closeChartModal}
  />
{/if}

<InfoHint popup hideButton id="mp-pos-state-info"
  anchor={_stateInfoAnchor} bind:open={_stateInfoOpen}
  panel title="Position state" text={_stateInfoText} />

<!-- Unified Add popup — opened by the `+` button in the chrome row (or
     the `/` keyboard shortcut). Extracted to AddToPulseModal.svelte;
     all async backend-calling functions remain here in MarketPulse. -->
<AddToPulseModal
  bind:open={searchOpen}
  zIndex="var(--z-modal-nested)"
  {lists} {focusedListId} {isDemo}
  bind:targetListId bind:newListName
  bind:symInput bind:typeInput bind:aliasInput
  bind:renameId={_renameId} bind:renameName={_renameName} bind:renameError={_renameError}
  onAdd={addRow}
  onDropList={dropList}
  onCommitRename={commitRename}
  onCancelRename={cancelRename}
  onPickTypeahead={pickFromTypeahead}
  onClose={closeSearch}
/>

<!-- Option-chain picker modal — opens when the operator picks an F&O
     underlying from the Add popup's typeahead. Previously this rendered
     as an inline row below the page chrome which felt jarring; modal
     form keeps the Add flow visually contiguous. Click-overlay / Esc
     to dismiss; targets the watchlist chosen in the Add popup via
     _resolveTargetListId. -->
<ModalShell open={!!optionPickerUnderlying} onClose={closeOptionPicker} ariaLabel="Pick option strike" zIndex="var(--z-modal-nested)">
    <div class="search-modal" role="presentation" onclick={(e) => e.stopPropagation()}>
      <div class="search-header canonical-modal-header">
        <span class="search-title">{optionPickerUnderlying?.name} — pick contract</span>
        <button type="button" class="search-close" title="Close" aria-label="Close" onclick={closeOptionPicker}>×</button>
      </div>
      <div class="search-body">
        <!-- Watchlist target — same dropdown as the Add popup. Lets the
             operator change target without backing out to the prior
             modal. "+ New watchlist" reveals an inline name input. -->
        <div class="mp-add-section-label">Watchlist</div>
        <div class="search-row">
          <div class="flex-1">
            <Select ariaLabel="Watchlist target" bind:value={targetListId}
              options={[
                ...lists.map(l => ({
                  value: l.id,
                  label: l.is_default ? `${l.name} ★` : l.name,
                })),
                { value: 'NEW', label: '+ New watchlist' },
              ]} />
          </div>
        </div>
        {#if targetListId === 'NEW'}
          <div class="search-row" style="margin-top: 0.4rem;">
            <input bind:value={newListName}
              class="field-input text-[0.7rem] py-1 px-2 flex-1"
              placeholder="New watchlist name" autocomplete="off" />
          </div>
        {/if}

        <div class="mp-add-divider"></div>

        <div class="mp-add-section-label">Option chain</div>
        <div class="search-row" style="flex-wrap: wrap;">
          <!-- Expiry dropdown -->
          <div class="w-28">
            <Select ariaLabel="Expiry" bind:value={optionPickerExpiry}
              options={optionPickerExpiries.map(exp => ({ value: exp, label: exp }))} />
          </div>
          <!-- CE / PE toggle -->
          <span class="flex rounded overflow-hidden border border-[var(--algo-amber-border-soft)]">
            <button type="button"
              onclick={() => optionPickerSide = 'CE'}
              class="text-[0.65rem] font-bold px-2.5 py-0.5 transition-colors
                     {optionPickerSide === 'CE'
                       ? 'bg-[var(--c-action)] text-[#0a1628]'
                       : 'text-[var(--c-muted)] hover:bg-[var(--algo-amber-bg-soft)]'}">CE</button>
            <button type="button"
              onclick={() => optionPickerSide = 'PE'}
              class="text-[0.65rem] font-bold px-2.5 py-0.5 transition-colors
                     {optionPickerSide === 'PE'
                       ? 'bg-[var(--c-action)] text-[#0a1628]'
                       : 'text-[var(--c-muted)] hover:bg-[var(--algo-amber-bg-soft)]'}">PE</button>
          </span>
          <!-- Strike dropdown -->
          <div class="w-28">
            <Select ariaLabel="Strike" bind:value={optionPickerStrike}
              disabled={!optionPickerStrikes.length}
              options={optionPickerStrikes.map(k => ({ value: k, label: String(k) }))} />
          </div>
          <button type="button"
            onclick={addOptionFromPicker}
            disabled={optionPickerStrike == null || !optionPickerExpiry}
            class="btn-primary text-[0.7rem] py-1 px-3 disabled:opacity-50"
            title="Add this contract to the target watchlist">Add</button>
        </div>

        <div class="mp-add-divider"></div>

        <div class="mp-add-section-label">{_underlyingHasEquity ? 'Equity (spot)' : 'Spot index'}</div>
        <div class="search-row">
          <button type="button"
            onclick={addSpotFromPicker}
            title={_underlyingHasEquity ? 'Add the underlying NSE equity' : 'Add the spot index'}
            class="btn-primary text-[0.7rem] py-1 px-3">
            {_underlyingHasEquity ? `Add ${optionPickerUnderlying.name} (NSE)` : 'Add Spot'}
          </button>
        </div>
        <div class="search-hint">
          The contract is added to the watchlist chosen in the previous step.
        </div>
      </div>
    </div>
</ModalShell>

<style>
  /* Symbol cell — main + alias. A5 (2026-09 audit): colour + weight now
     match derivatives Legs tab's CandidateLegRow.svelte `.sym-main`
     (same role — base symbol text before the CE/PE split below) — was
     a hardcoded #e2e8f0 at weight 600, CandidateLegRow uses
     var(--algo-slate) at weight 500. Two surfaces, same role, now one
     shared treatment. */
  :global(.sym-main)  { color: var(--algo-slate); font-weight: 500; }
  /* CE = green (right to BUY = bullish), PE = red (right to SELL =
     bearish). Sensibull / Streak convention. Operator scanning
     positions tells calls from puts at a glance. */
  :global(.sym-main.sym-ce) { color: var(--c-long); }
  :global(.sym-main.sym-pe) { color: var(--c-short); }
  :global(.sym-alias) { color: var(--c-muted); font-size: var(--fs-xs); }
  /* Provisional position — fill received, broker book not yet updated.
     Tilde prefix rendered as an amber chip; row is also dimmed via
     ag-Grid row class `row-provisional` below. */
  :global(.sym-provisional) {
    color: var(--c-action);
    font-weight: 700;
    font-size: var(--fs-xs);
    margin-right: 2px;
    opacity: 0.85;
  }
  :global(.ag-theme-algo .row-provisional) {
    opacity: 0.65;
    font-style: italic;
  }

  /* Draft position (payoff draft store, 2026-10) — distinct from a real
     broker position: magenta tint + left inset bar matches the derivatives
     Legs grid's `.cand-draft` treatment (CandidateLegRow.svelte) exactly,
     so the same "this isn't a real position" cue applies on both surfaces.
     Never a real pos-long/pos-short row (mergeDraftRows never sets
     row.src.p), so no competing green/red tint to override here. */
  :global(.ag-theme-algo .ag-row.row-draft) {
    background-color: rgba(240,171,252,0.04);
  }
  :global(.ag-theme-algo .ag-row.row-draft .ag-col-fill) {
    background-color: rgba(240,171,252,0.08) !important;
  }
  :global(.ag-theme-algo .ag-row.row-draft .ag-col-sym) {
    box-shadow: inset 2px 0 0 rgba(240,171,252,0.85);
  }
  /* Selected-for-clear state (2026-10 round 2) — long-press/right-click
     toggles this on top of the base .row-draft tint above; brighter
     magenta background + a stronger symbol-cell inset bar so a selected
     draft row reads as "armed for removal" distinctly from a merely
     unselected draft row. Replaces the removed `.draft-select-cb`
     checkbox's visual role. */
  :global(.ag-theme-algo .ag-row.row-draft.draft-row-selected) {
    background-color: rgba(240,171,252,0.14);
  }
  :global(.ag-theme-algo .ag-row.row-draft.draft-row-selected .ag-col-fill) {
    background-color: rgba(240,171,252,0.18) !important;
  }
  :global(.ag-theme-algo .ag-row.row-draft.draft-row-selected .ag-col-sym) {
    box-shadow: inset 3px 0 0 #f0abfc;
  }
  /* Header "Clear Selected Drafts (N)" button — Positions card. Same small
     outline-button chrome as HeldOrdersCard's "Release all" button, red
     (--btn-sell-*) since this is a destructive bulk-remove action. Only
     rendered once something is selected (2026-10 round 2), so no
     :disabled state needed any more. */
  .mp-clear-drafts-btn {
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
  .mp-clear-drafts-btn:hover { background: var(--btn-sell-bg-hi); }
  /* Cancel/✕ — exits selection mode without deleting anything. Neutral
     close-button chrome (same `--close-btn-neutral-bg` tokens PnlAnalysis/
     ShortcutCheatsheet use for their own ✕ buttons), not the destructive
     red of Clear, so the two are visually distinct at a glance. */
  .mp-draft-cancel-btn {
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
  .mp-draft-cancel-btn:hover { color: var(--algo-slate); background: var(--close-btn-neutral-bg-hover); }

  /* "Reset overrides" (2026-10-22) — same neutral, non-destructive chrome
     as the draft Cancel button above; resetting group-order/detach state
     is reversible (re-drag/re-detach), not a deletion, so it doesn't get
     the red Clear-button treatment. */
  .mp-reset-overrides-btn {
    background: var(--close-btn-neutral-bg);
    border: none;
    border-radius: 3px;
    color: var(--algo-muted);
    font-size: var(--fs-sm);
    cursor: pointer;
    line-height: 1;
    padding: 2px 8px;
    flex-shrink: 0;
    white-space: nowrap;
  }
  .mp-reset-overrides-btn:hover { color: var(--algo-slate); background: var(--close-btn-neutral-bg-hover); }

  /* Source badges (P / H / W / U) — sit right of the symbol. */
  :global(.sym-badges) {
    display: inline-flex;
    gap: 2px;
    margin-left: 2px;
    vertical-align: middle;
  }
  :global(.sym-badge) {
    display: inline-block;
    padding: 0 3px;
    font-size: var(--fs-xs);
    font-weight: 700;
    line-height: 12px;
    border-radius: 2px;
    font-variant-numeric: tabular-nums;
  }
  :global(.badge-p) { color: var(--algo-sky); background: var(--algo-sky-bg);   }
  :global(.badge-h) { color: var(--c-long); background: var(--algo-green-bg); }
  :global(.badge-w) { color: var(--c-action); background: var(--algo-amber-bg); }
  :global(.badge-u) { color: #c084fc; background: rgba(192,132,252,0.14); }
  :global(.badge-m-pos) { color: var(--c-long); background: var(--algo-green-bg); }
  :global(.badge-m-neg) { color: var(--c-short); background: var(--algo-red-bg);   }
  :global(.badge-o) {
    background: rgba(251,113,133,0.18);
    color: #fb7185;
    border: 1px solid rgba(251,113,133,0.4);
  }
  /* Covered-call lot-count badge — green pill with the number of whole
     lots the operator holds. Same pill family as the H/P/W/U badges so
     the row's badge strip reads as one consistent set. Bolder
     background than the others to draw the operator's eye to the
     actionable column (the rest are informational tags). */
  :global(.badge-fno-lot) {
    color: #052e16;
    background: var(--c-long);
    font-weight: 800;
    /* Standalone — sits between sym-main and the sym-badges group, so
       it needs its own breathing room (the group's `margin-left: 2px`
       doesn't apply since the chip lives outside the group). */
    margin-left: 4px;
    vertical-align: middle;
  }
  /* Amber variant — the underlying already has an open derivative
     position so the operator should think twice before writing more.
     Uses the same amber as `.badge-w` watchlist chip so the colour
     family stays consistent. Dark text for contrast against the
     bright fill. */
  :global(.badge-fno-lot-pos) {
    color: #422006;
    background: var(--c-action);
  }

  /* Inline remove-from-watchlist button. */
  :global(.sym-remove) {
    display: inline-block;
    margin-left: 6px;
    padding: 0 4px;
    color: rgba(248,113,113,0.45);
    font-size: var(--fs-lg);
    font-weight: 700;
    line-height: 12px;
    cursor: pointer;
    user-select: none;
    border-radius: 2px;
    transition: color 0.12s ease, background 0.12s ease;
  }
  :global(.sym-remove:hover) {
    color: var(--c-short);
    background: rgba(248,113,113,0.12);
  }
  /* Compositor-thread :active so mobile / touch clicks feel
     responsive even when the main thread is busy. ag-Grid cell
     renderers don't inherit from the global button rules in app.css,
     so the press-feedback is scoped here. touch-action keeps the
     ~300ms double-tap-zoom delay off. */
  :global(.sym-remove:active) {
    transform: scale(0.92);
    background: rgba(248,113,113,0.18);
  }
  :global(.sym-remove) { touch-action: manipulation; }

  /* ⋯ symbol-actions button — sibling of .sym-remove. Routes click
     through openContextMenu() so the existing right-click menu also
     opens on left-click of this affordance. */
  :global(.sym-actions) {
    display: inline-block;
    margin-left: 4px;
    padding: 0 4px;
    color: rgba(126,151,184,0.55);
    font-size: var(--fs-lg);
    font-weight: 700;
    line-height: 12px;
    cursor: pointer;
    user-select: none;
    border-radius: 2px;
    transition: color 0.12s ease, background 0.12s ease;
  }
  :global(.sym-actions:hover) {
    color: var(--c-action);
    background: rgba(251,191,36,0.10);
  }
  :global(.sym-actions:active) {
    transform: scale(0.92);
    background: rgba(251,191,36,0.18);
  }
  :global(.sym-actions) { touch-action: manipulation; }

  /* ▲ / ▼ group-move buttons. Hidden by default, revealed on row
     hover so the icons don't compete with the symbol/badge content
     in the resting state. */
  :global(.sym-move) {
    display: inline-block;
    margin-left: 2px;
    padding: 0 3px;
    color: rgba(126,151,184,0.45);
    font-size: var(--fs-xs);
    line-height: 12px;
    cursor: pointer;
    user-select: none;
    border-radius: 2px;
    opacity: 0;
    transition: opacity 0.12s ease, color 0.12s ease, background 0.12s ease;
  }
  :global(.ag-row:hover .sym-move) { opacity: 1; }
  :global(.sym-move:hover) {
    color: var(--c-action);
    background: rgba(251,191,36,0.12);
  }

  /* Mobile / touch screens — hover doesn't trigger reliably, so the
     ▲/▼ buttons stay visible at low opacity by default. The ⋯ menu
     trigger is already always-visible. */
  @media (hover: none), (max-width: 768px) {
    :global(.sym-move) { opacity: 0.55; }
    :global(.sym-move:active) {
      color: var(--c-action);
      background: rgba(251,191,36,0.18);
    }
  }

  /* Day Δ / P&L cells — prefixed with ag-theme-algo to beat ag-Grid's own .ag-cell specificity. */
  :global(.ag-theme-algo .cell-pos)  { color: var(--c-long) !important; }
  :global(.ag-theme-algo .cell-neg)  { color: var(--c-short) !important; }
  :global(.ag-theme-algo .cell-flat) { color: var(--algo-dim) !important; }
  /* A3 (2026-09 audit) — was a hardcoded rgba(200,216,240,0.55) (the OLD
     pre-whitening --algo-slate value); now derives from the SAME hue as
     the primary numeric text beside it via the named token. */
  :global(.ag-theme-algo .cell-muted){ color: var(--algo-slate-muted) !important; }
  /* Alternating row background for all Pulse grids — mirrors legs grid rhythm */
  :global(.ag-theme-algo .ag-body-viewport .ag-row-odd:not(.mp-total-row)) {
    background-color: var(--row-tint-odd-bg);
  }

  /* Pinned sub-group dividers — first row of each pinned category
     (idx / fx / commodity) carries `.pin-divider` so the three
     mini-sections at the top of the grid feel distinct. Thin amber
     top-border, no other visual change to row contents. The FIRST
     idx row (very first row in the grid) skips the divider since
     there's nothing above it to separate from. */
  :global(.ag-theme-algo .ag-row.pin-divider) {
    border-top: 1px solid var(--algo-amber-border-soft);
  }
  :global(.ag-theme-algo .ag-row.pin-divider.pin-cat-idx:first-of-type) {
    border-top: none;
  }

  /* Horizontal section dividers across EVERY bucket grid — unified
     thin amber 30 % alpha so the five grids (Pinned/Watchlist,
     Winners, Losers, Positions, Holdings) carry the same horizontal
     border thickness + colour as the pin-divider on the pinned grid.
     Operator gets one visual idiom for "section break" instead of
     a different colour per grid type. Background tints on the row
     still differentiate (positions sky / holdings green / movers
     violet etc), so the section identity is encoded in the FILL,
     not the divider. */
  :global(.ag-theme-algo .ag-row.major-divider),
  :global(.ag-theme-algo .ag-row.mover-direction-divider),
  :global(.ag-theme-algo .ag-row.mover-group-divider) {
    border-top: 1px solid var(--algo-amber-border-soft);
    box-shadow: none;
  }
  /* Per-row left-edge accent on the movers sub-groups — kept faint
     so it reads as a section-membership cue without competing with
     the direction tint on pos-long / pos-short rows. Colour scales
     stay (violet/sky/teal) since this is a per-ROW indicator, not
     a per-section divider.
     Fixed (2026-10, operator: "symbol right side vertical cell border
     has gray shade after it") — `:first-child` targets the first cell
     in DOM order, but Symbol is a PINNED column (rendered in ag-Grid's
     own separate pinned-left DOM section), so `:first-child` actually
     resolved to the first SCROLLABLE cell — the 5D/sparkline column —
     landing the violet/sky/teal accent there instead of on Symbol,
     immediately right of Symbol's own border. At 0.35 alpha against
     the dark navy background it read as an unexplained gray smudge
     rather than the intended colored section indicator. `.ag-column-
     first` is ag-Grid's own class for the true first VISUAL column
     (pinned or not), so it correctly resolves to Symbol regardless of
     which DOM section it lives in. */
  :global(.ag-theme-algo .ag-row.mover-underlying .ag-cell.ag-column-first) {
    box-shadow: inset 2px 0 0 rgba(192, 132, 252, 0.35);
  }
  :global(.ag-theme-algo .ag-row.mover-midcap .ag-cell.ag-column-first) {
    box-shadow: inset 2px 0 0 rgba(56, 189, 248, 0.35);
  }
  :global(.ag-theme-algo .ag-row.mover-smallcap .ag-cell.ag-column-first) {
    box-shadow: inset 2px 0 0 rgba(94, 234, 212, 0.35);
  }

  /* Grid containers — each ag-Grid sits inside its own .bucket-grid
     wrapper. domLayout:'normal' (set on createGrid) pairs with a
     fixed height so the header stays pinned at the top of each
     box. With 6 grids on the page, individual heights are tighter
     than the legacy unified grid was — ~260 px lets the operator
     see ~7-8 rows per grid without scrolling, then scroll inside
     for the rest. Width: 100% of the parent grid cell (2-col on
     desktop, full row on mobile). */
  .bucket-grid {
    width: 100%;
    height: 260px;
    min-height: 260px;
    flex: 1 1 auto;
    /* Single-line header/grid boundary (2026-10, operator: "I want the
       header bottom border and grid top border look like a single
       border line. Gap should be removed everywhere") — SUPERSEDES the
       earlier "grid-adjacency gap" fix (Part A), which added this
       margin specifically to separate CardHeader's bottom border from
       the grid's own top border so they wouldn't stack flush into a
       thickened "double border" line. That rationale no longer applies:
       the grid's own `.ag-root-wrapper` border was separately stripped
       for every Pulse bucket (operator 2026-07-01: "remove the border
       around ag grids in pulse"), so there is nothing left on the grid
       side to double up with — CardHeader's own bottom border is
       already the ONLY line at this seam. Removing the gap just lets
       the grid sit flush against it, matching NavBreakdown/.nav-bd-wrap's
       identical fix. */
    margin-top: 0;
  }
  /* Operator 2026-07-01: "remove the border around ag grids in pulse. it
     is only outer border." The ag-Grid default draws a 1px --ag-border-color
     ring around .ag-root-wrapper. Card chrome already provides visual
     containment, so the outer ring reads as duplicate chrome. Kill it on
     Pulse's three grid classes (bucket / summary / funds) only — other
     surfaces (derivatives, dashboard) keep the ring. Inner row / cell
     borders are unaffected (they come from --ag-row-border-* variables). */
  :global(.bucket-grid .ag-root-wrapper),
  :global(.summary-grid .ag-root-wrapper),
  :global(.funds-grid .ag-root-wrapper) {
    border: none !important;
    border-radius: 0 !important;
  }
  :global(.bucket-grid .ag-header),
  :global(.bucket-grid .ag-header-viewport),
  :global(.summary-grid .ag-header),
  :global(.summary-grid .ag-header-viewport),
  :global(.funds-grid .ag-header),
  :global(.funds-grid .ag-header-viewport) {
    border-radius: 0 !important;
  }
  /* Opaque header background (2026-10, operator: "grid header bottom
     border in pulse panels look thicker than derivatives legs grid
     header bottom border" -> "apply it to pulse"). The border itself
     is identical everywhere (1px solid var(--algo-amber-border-soft))
     — confirmed via live computed styles — but the canonical
     `.ag-theme-algo .ag-header` rule (app.css) paints only a single
     semi-transparent layer (`--grid-header-bg`, 65% alpha), so
     whatever sits behind the header partially shows through,
     softening/blurring the border's edge against an inconsistent
     backdrop. Derivatives' `.cand-headrow` fixed the identical symptom
     in an earlier, unrelated pass (2026-09-30, sticky-header content
     bleed-through) by layering the same tint over an opaque base
     color. Same fix here, scoped to Pulse only (not the shared
     .ag-theme-algo rule, which NavBreakdown/Dashboard/BrokerHealthBadge
     also use) — base color is `#273552`, the TOP stop of
     `.mp-bucket-wrap`'s own `--card-bg-elevated` gradient (where the
     header actually sits), not Derivatives' `#1d2a44` (that card uses
     the different `--card-bg-gradient` token, whose top stop happens
     to be `#1d2a44` instead). */
  :global(.mp-bucket-wrap .bucket-grid .ag-header),
  :global(.mp-bucket-wrap .summary-grid .ag-header),
  :global(.mp-bucket-wrap .funds-grid .ag-header) {
    /* 3-class selector (vs the global rule's 2-class
       `.ag-theme-algo .ag-header`) so this reliably wins regardless of
       stylesheet load order — both rules carry !important, and among
       !important rules specificity still decides, not just source
       order. */
    background:
      linear-gradient(var(--grid-header-bg), var(--grid-header-bg)),
      #273552 !important;
  }
  /* Empty-state shrink — when the Winners / Losers bucket has zero
     rows, drop the grid to just enough to fit the column header
     (28 px) + ag-Grid's "No top winners/losers right now." overlay
     message (line-height ~14 px + ~14 px vertical padding) without
     truncating. 4.2 rem ≈ 67 px leaves a comfortable 5-6 px breathing
     room below the message. Operator gets the saved space for the
     next non-empty card; fullscreen rule below still lifts the card
     to the viewport surface when maximised. */
  .mp-bucket-wrap.is-empty:not(.fs-card-on) .bucket-grid {
    height: 4.2rem !important;
    min-height: 4.2rem !important;
  }
  /* Fullscreen card promotes the bucket-grid to fill the viewport
     minus the card's inset + header height. ag-Grid's ResizeObserver
     re-measures on the next paint so rows fill the new height. */
  .mp-bucket-wrap.fs-card-on .bucket-grid {
    height: calc(100vh - 8rem) !important;
    min-height: 320px !important;
    flex: 1 1 auto;
  }
  @media (max-width: 600px) {
    .mp-bucket-wrap.fs-card-on .bucket-grid {
      height: calc(100vh - 6rem) !important;
    }
  }

  /* Desktop split — two grids side-by-side in a flex row, each
     filling 50% with its own scrollbar. Mobile drops to a column so
     the grids stack one above the other (left on top of right). The
     1024 px breakpoint matches the Tailwind `lg:` cutoff used on
     the algo navbar / hamburger toggle. */
  /* Two-column layout — left col carries monitoring surfaces
     (Pinned · Watchlist · Winners · Losers); right col carries
     the operator's book (Account picker · Positions · Holdings).
     Mobile = single column; desktop ≥lg = side by side. Each
     column is a flex stack so the cards inside flow naturally
     and independently — the left col having 4 cards vs the right
     having 2 doesn't try to align rows across columns. */
  .mp-layout {
    display: flex;
    flex-direction: column;
    gap: 0.6rem;
    width: 100%;
    /* Grow to fill .mp-flat-wrap so the two-column buckets claim the
       full residual viewport height on desktop. min-height: 0 prevents
       the flex child from sizing to its content (would cause overflow). */
    flex: 1 1 0;
    min-height: 0;
  }
  .mp-col {
    display: flex;
    flex-direction: column;
    gap: 0.6rem;
    min-width: 0;
  }
  @media (min-width: 1024px) {
    .mp-layout {
      flex-direction: row;
      /* align-items: stretch (default) → right col matches the
         height of the left col so the operator's book grids
         occupy the full available height. */
      align-items: stretch;
    }
    /* Each column fills the mp-layout row height and stacks its
       buckets proportionally along the column axis. min-height: 0
       is required so the column doesn't force its own intrinsic
       content height onto the layout. */
    .mp-col {
      flex: 1 1 0;
      min-height: 0;
    }
    /* Left col carries the monitoring grids (leftColDefs: 8
       columns), right col carries the book grids (rightColDefs:
       14 columns). Width ratio mirrors the column-count ratio so
       each row reads at roughly the same px-per-column. */
    .mp-col-left  { flex: 4 1 0; }
    .mp-col-right { flex: 6 1 0; }
    /* Proportional bucket sizing — each bucket's flex-grow is driven
       by --bucket-rows (set inline from the derived row count). More
       rows = more column space; empty buckets get a floor of 240px so
       5 data rows + ag-Grid header + bucket-header all fit without
       grid-internal scroll. Breakdown: bucket-head ~32px + ag-Grid
       header ~32px + 5 rows × 28px = ~204px; 240px adds comfortable
       breathing room. */
    .mp-col > .mp-bucket-wrap {
      flex: var(--bucket-rows, 1) 0 0;
      min-height: 240px;
    }
    /* Right grid only: positions + holdings share height equally
       regardless of row count. Left grid keeps proportional sizing. */
    .mp-col-right > .mp-bucket-wrap {
      flex: 1 1 0;
      min-height: 240px;
    }
    .mp-col > .mp-bucket-wrap > .bucket-grid {
      height: auto;
      flex: 1 1 0;
      min-height: 0;
    }
  }
  .mp-bucket-wrap {
    /* width: 100% keeps the card filling its parent flex column
       even when the body (grid) is collapsed to height: 0. Without
       this, the card can shrink to its (header-only) intrinsic width
       when collapsed — operator sees the card width jump.
       box-sizing: border-box so padding doesn't push the card over
       the column width.

       Outer card border removed (2026-10, explicit operator instruction,
       reversing the earlier "sharp border to match legs ag-Grid"
       decision above this line in history) — the card now relies on
       box-shadow + background contrast alone for definition, same as
       .algo-grid-chrome's border-less siblings. The inner ag-Grid theme
       (`--ag-border-color`, app.css) is untouched by this change. */
    width: 100%;
    box-sizing: border-box;
    display: flex;
    flex-direction: column;
    min-width: 0;
    border: none;
    /* Radius sync (2026-10, operator: "radius of pulse panels should be
       in sync with other panels") — was 6px (.bucket-card family,
       shared with NavBreakdown/.nav-bd-wrap); now matches
       .algo-grid-chrome's 4px, the Derivatives/ag-Grid-wrapper family,
       consistent with this pass's broader "Legs grid as the reference"
       direction. NavBreakdown/.nav-bd-wrap intentionally left at 6px —
       out of scope here (operator asked specifically about Pulse). */
    border-radius: 4px;
    box-shadow: 0 2px 8px rgba(0, 0, 0, 0.35),
                inset 0 1px 0 rgba(255, 255, 255, 0.06);
    background: var(--card-bg-elevated);
    overflow: hidden;
    /* --ch-padding override removed (2026-10 CardHeader/grid consistency
       pass, Part C) — this panel now inherits the shared body-level
       default (--ch-padding: 0, set in `(algo)/+layout.svelte`'s
       `:global(body)` block) like every other panel, instead of its
       own divergent padding. The grid-to-header gap this comment used
       to reference is now handled separately by .bucket-grid's own
       margin-top (Part A, above). */
    /* The header-bar emphasis shade (originally added here Pulse-only on
       2026-10-12) is now the ONE shared app-wide default — see
       `(algo)/+layout.svelte`'s `:global(body)` CardHeader-theming block
       — so no per-page override is needed here any more. */
  }
  /* Bucket label — small mono caps above each grid, tinted to match
     the per-major palette already used elsewhere on the page so the
     six grids feel like the same family seen from the top. Typography
     tokens locked to canonical .algo-card-title; only COLOR varies
     per bucket (semantic — positions/holdings/winners/losers/watch). */
  .mp-bucket-label {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: var(--fs-sm);
    font-weight: 700;
    letter-spacing: 0.04em;
    text-transform: uppercase;
    /* padding-left + border-left moved to the shared `.algo-label-decor`
       class (app.css, 2026-10-13 reusability sweep Part A); top/right/
       bottom padding stay local since the shared class only supplies
       padding-left — NOT a full `padding` shorthand. */
    padding-top: 0.15rem;
    padding-right: 0.35rem;
    padding-bottom: 0.15rem;
    margin-bottom: 0.2rem;
    color: var(--algo-slate);
  }
  .mp-bucket-label-positions { color: rgba(125, 211, 252, 0.85); }
  .mp-bucket-label-holdings  { color: rgba(134, 239, 172, 0.85); }
  .mp-bucket-label-winners   { color: rgba(74, 222, 128, 0.85); }
  .mp-bucket-label-losers    { color: rgba(248, 113, 113, 0.85); }
  /* Pinned/Watchlist's own left-bar (2026-10-12) — see the `left`
     snippet's own comment for why this is a separate rule from
     .mp-bucket-label rather than reusing it directly (AlgoTabs is an
     interactive child, not a plain text span). */
  .mp-pinwatch-leftbar {
    display: flex;
    align-items: center;
    border-left: 3px solid rgba(251, 191, 36, 0.85);
    padding-left: 0.35rem;
  }

  /* Label lives inside CardHeader's .ch-left flex row —
     neutralise the base margin-bottom so it centres correctly. */
  .mp-bucket-label { margin-bottom: 0; }
  /* Hidden grid container (inactive tab) — display:none keeps it
     in the DOM so bind:this lands at mount, but ag-Grid won't
     render anything until the operator flips back. ag-Grid's
     ResizeObserver re-measures + repaints when display restores. */
  .bucket-grid.mp-grid-hidden {
    display: none;
  }
  /* mp-head-tabs is a thin wrapper around AlgoTabs inside the
     bucket-head row — gives the strip a flex-shrink: 0 anchor so
     the label + controls cluster around it predictably. */
  .mp-head-tabs {
    display: inline-flex;
    flex-shrink: 0;
  }

  /* Symbol cell on the RIGHT grid — account-tinted left + right
     borders with a faint tint background. The colour is injected
     via the `--mp-sym-acct-color` custom property by the column's
     cellStyle (which reads the row's leadAccount and resolves via
     the shared hash palette in $lib/account.js). Without an account
     (rare; broken row data), the borders disappear so totals + edge
     cases stay clean. */
  :global(.ag-theme-algo .mp-sym-acct) {
    /* Per the symbol-cell simplification: drop the per-account inset
       bars and rely on the trailing Account column for account
       identity. The bg tint stays as a subtle marker. */
    background-color: color-mix(in srgb, var(--mp-sym-acct-color, transparent) 14%, transparent);
  }
  /* Symbol cell on the Winners / Losers grids — vertical tint on
     BOTH left + right edges (matching the bucket-label colour) so
     the cell reads as a clean coloured frame instead of a one-sided
     accent with ag-Grid's default gray divider showing through on
     the opposite edge. Same inset-box-shadow idiom as `.mp-sym-acct`
     so the line lands at the exact same pixel position regardless
     of which grid the cell is in. */
  /* Divider-strip on every Pulse bucket grid. Per operator feedback the
     five grids (Pinned/Watchlist, Winners, Losers, Positions, Holdings)
     need to look IDENTICAL except for the symbol-cell tint (encoding
     direction / account) and the row background tint — so every cell
     here still shares one rule, none singled out.
     2026-09 UI polish reversed the EARLIER version of this rule (which
     zeroed border-right/-left to 0 on every cell): dense ₹/P&L columns
     read as one continuous field with no divider at all. Left edge
     stays 0 (avoids a doubled line at each cell boundary — only the
     right edge carries a divider, same convention as the rest of the
     app). Right edge now falls through to app.css's own
     `.ag-theme-algo .ag-cell` whisper-hairline rule instead of
     duplicating its literal here — single SSOT. */
  :global(.mp-bucket-wrap .ag-theme-algo .ag-cell) {
    border-left: 0 !important;
  }
  /* Symbol cell keeps its own coloured direction-bar/tint edge (painted
     via ::after / box-shadow, not border) instead of the plain
     whisper hairline — the two would otherwise visually compound into
     a doubled/thicker-looking edge on the one cell that already has a
     colour identity signal. Set with explicit specificity (not source
     order) so it holds regardless of app.css's own ag-col-sym rule. */
  :global(.mp-bucket-wrap .ag-theme-algo .ag-cell.ag-col-sym),
  :global(.mp-bucket-wrap .ag-theme-algo .ag-cell.ag-col-sym-left) {
    border-right: 0 !important;
  }
  /* Sparkline cell exception — restore left+right borders as symmetric
     visual separators between sym→sparkline and sparkline→LTP. */
  :global(.mp-bucket-wrap .ag-theme-algo .ag-cell.spark-cell) {
    border-right: 1px solid var(--algo-amber-border-soft) !important;
    border-left:  1px solid var(--algo-amber-border-soft) !important;
  }
  /* Match borders on the sparkline header cell. */
  :global(.mp-bucket-wrap .ag-theme-algo .ag-header-cell.ag-header-cell-spark) {
    border-right: 1px solid var(--algo-amber-border-soft) !important;
    border-left:  1px solid var(--algo-amber-border-soft) !important;
  }
  /* Vertically center cell content in all pulse bucket cells.
     Target .ag-cell-value (inner wrapper), NOT .ag-cell — see ag-Grid issue #3828. */
  :global(.mp-bucket-wrap .ag-theme-algo .ag-cell-value) {
    display: flex !important;
    align-items: center !important;
    height: 100%;
  }
  /* Header underline retired — `.ag-theme-algo .ag-header` (app.css)
     already applies `border-bottom: 1px solid var(--algo-amber-border-soft)`
     from the History-parity treatment. Adding a second border on
     .ag-header-row stacked at the same pixel, darkening the line via
     alpha compositing so Pulse's underline read heavier than every
     other grid on the platform. Operator: "in pulse the grid header
     underline is not consistent with other grids." */
  /* Winners / Losers ROW background tint — completes the "every
     section has a row-tint" rhythm. Same 0.06 alpha as Holdings
     row-hold-up / row-hold-down so the bucket reads as part of the
     family. Tinted on every row (not just first/last), matching
     pos-long / pos-short / row-watch. */
  :global(.mp-bucket-winners .ag-theme-algo .ag-row) {
    background-color: var(--algo-green-bg-soft) !important;
  }
  :global(.mp-bucket-losers .ag-theme-algo .ag-row) {
    background-color: var(--algo-red-bg-soft) !important;
  }
  /* Per the symbol-cell simplification pass: Winners / Losers no
     longer paint inset bars on the symbol cell. The per-bucket row
     background tint (added above) and the bucket-label header carry
     the direction identity. */
  /* Account column on the RIGHT grid — small-caps, account-colour
     foreground, monospace to lock the +N badge alignment. */
  :global(.ag-theme-algo .mp-acct-cell) {
    font-family: var(--font-numeric);
    font-size: var(--fs-sm);
    /* 700 -> 600 (2026-09 consistency pass): matches the shared
       `.ag-theme-algo .ag-col-acct` font-weight used by NavBreakdown and
       BrokerHealthBadge's non-alert accounts — this column never carried
       identity colour (trailing-column exclusion above), so there was no
       reason for its weight to drift from the rest of the account-cell
       family. */
    font-weight: 600;
    letter-spacing: 0.04em;
  }

  /* TOTAL row styling — bold + slight tint so the operator's eye
     locks onto the consolidated number at the END of each bucket.
     postSortRows pins them last in their bucket regardless of
     column sort, so the value reads as "sum of the block above"
     rather than a header strip. */
  /* TOTAL row scheme — bold + amber bg + thin amber top + bottom
     borders to close the bucket. Top border thinned from 2 px → 1 px
     per operator feedback; combined with the 0.22 amber bg + bold,
     the row reads as a footer without visually shouting. Aggregate
     is direction-agnostic so no green/red variants here (the
     per-cell P&L text inside still uses cell-pos / cell-neg for
     value-level direction). */
  :global(.ag-theme-algo .mp-total-row) {
    font-weight: 700;
    /* Canonical TOTAL typography — uppercase amber monospace so the row
       reads as an aggregate footer, not a data row. Matches the TOTAL
       treatment on PerformancePage and the audit canonical spec. */
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--c-action);
    /* Stronger amber stratum so TOTAL stands out over data-row
       directional tints + (incoming) LTP heat cells. Operator:
       "total row should have a different background color scheme."
       Layered over opaque #1d2a44 base — prevents scrolled rows
       from bleeding through the pinned-bottom TOTAL row. */
    background:
      linear-gradient(rgba(251,191,36,0.22), rgba(251,191,36,0.22)),
      #1d2a44 !important;
    border-top: 2px solid rgba(251, 191, 36, 0.70) !important;
    border-bottom: 1px solid rgba(251, 191, 36, 0.55) !important;
  }
  /* Keep the 2026-09 whisper cell-divider off the TOTAL stratum — same
     rule as app.css's `.ag-row.totals-row .ag-cell` (derivatives/
     PerformancePage totals). The amber background + top/bottom border
     already mark this row as a distinct aggregate stratum; a vertical
     hairline on top would compete rather than recede. Verified by
     total_row_muted_colors_no_border.spec.js. Higher specificity than
     the general `.mp-bucket-wrap .ag-theme-algo .ag-cell` rule above
     (which only zeroes border-left), so this wins regardless of
     source order. */
  :global(.mp-bucket-wrap .ag-theme-algo .mp-total-row .ag-cell) {
    border-right: 0 !important;
  }
  /* TOTAL row symbol cell — amber tint instead of the per-row
     direction tint so the row reads as an aggregate, not as a
     direction-coded data row. */
  :global(.ag-theme-algo .mp-total-row .ag-col-sym) {
    background-color: rgba(251, 191, 36, 0.20) !important;
  }
  /* TOTAL row LTP cell — suppress the incoming LTP heat colouring
     so the amber TOTAL stratum stays uniform. */
  :global(.ag-theme-algo .mp-total-row .ltp-vs-prev-up),
  :global(.ag-theme-algo .mp-total-row .ltp-vs-prev-down),
  :global(.ag-theme-algo .mp-total-row .ltp-vs-avg-up),
  :global(.ag-theme-algo .mp-total-row .ltp-vs-avg-down) {
    background-color: transparent !important;
  }
  /* Hide the day-P&L mini-bar on TOTAL rows — the aggregate doesn't
     get a per-day sign indicator (the operator reads the TOTAL P&L
     value directly). */
  :global(.ag-theme-algo .mp-total-row .ag-col-sym::after) {
    display: none !important;
  }
  /* Flat-mode wrapper — used by /pulse to drop the .algo-status-card
     navy chrome. The page becomes a flex column whose unified grid
     grows to fill the remaining viewport height, so the operator
     gets the maximum number of rows on-screen with the column
     header pinned at the top. */
  .mp-flat-wrap {
    /* Operator: "before there is a gap between page header and
       pinned tab. this is specific to pulse". Top padding zeroed
       so the pinned/watchlist tab strip sits flush below the
       page-header. Side + bottom padding kept. */
    padding: 0 0 0.4rem;
    display: flex;
    flex-direction: column;
    /* Fill the algo-content flex column so the grids claim all
       available viewport height. `flex: 1 1 0` + `min-height: 0`
       pairs with algo-content's own `flex: 1; display: flex;
       flex-direction: column` to make the pulse layout a proper
       height-constrained flex child (height: 0 is the canonical
       trick to make a flex child start at zero and grow to fill
       instead of sizing to its intrinsic content height). */
    flex: 1 1 0;
    min-height: 0;
  }
  /* Mobile — reset the viewport-fill behaviour; buckets use fixed
     heights and the page scrolls naturally through them. */
  @media (max-width: 600px) {
    .mp-flat-wrap {
      /* Opt out of flex-fill on mobile — the column stacks at
         natural content height so the page body scrolls. */
      flex: none;
      min-height: 0;
      overflow: visible;
      /* padding-top zeroed so the Pinned tab strip sits flush below
         the page-header. Side padding matches .algo-card mobile
         override (0.35rem) so grids have the same side gap as other
         pages instead of bleeding to the viewport edge. */
      padding: 0 0.35rem 0.5rem;
    }
    .mp-layout {
      /* On mobile the layout is a normal column stack — no height
         constraint so all buckets render at fixed heights and the
         page scrolls. Reset the flex-fill set for desktop.
         Gap 0.5rem matches .opt-side gap on Legs/Derivatives page
         and gives sufficient space before and after each grid card. */
      flex: none;
      gap: 0.5rem;
    }
    .mp-col {
      /* Mirror the reduced gap inside each column so all inter-bucket
         spacing is uniform at 0.5rem on mobile — matches opt-side gap
         on the Legs / Derivatives page for visual consistency. */
      gap: 0.5rem;
    }
    .bucket-grid {
      height: 220px;
      min-height: 220px;
    }
  }
  .summary-grid,
  .funds-grid {
    width: 100%;
    min-height: 40px;
    /* Gap removed (2026-10, operator: "gap should be removed
       everywhere") — these grids sit below a `.mp-section-label`
       (app.css), which carries no border of its own (margin-bottom
       only), so there's no border to "merge" into a single line here
       the way there is below a real CardHeader (.bucket-grid above) —
       removing the gap just tightens the label-to-grid spacing for
       consistency with the rest of the page. */
    margin-top: 0;
  }

  /* .mp-section-label is defined globally in app.css. */

  /* Slice 7g — strategy picker mounts next to the Symbols section
     label. Flex row so the picker sits on the right of the label
     without pushing the grids below it. */
  .mp-section-with-picker {
    display: flex;
    align-items: center;
    justify-content: flex-start;
    flex-wrap: wrap;
    gap: 0.75rem;
  }
  /* Standalone wrapper used ONLY on /pulse (showSummary + showFunds
     both false → no "Symbols" header to host the picker inline).
     `display: contents` removes the wrapper from layout entirely so:
       - when StrategyPicker renders nothing (no strategies loaded /
         operator hasn't set any up — the common case), there is
         ZERO vertical footprint between the page-header and the
         first .mp-bucket-wrap (Pinned/Watchlist card)
       - when the picker DOES render, `.sp-wrap` flows directly into
         .mp-flat-wrap's flex column at its natural ~1.7rem height
         without the wrapper contributing extra margin
     Operator: "pulse the gap after header is still not reduced" —
     prior CSS edits (page-header, mp-toptab, mp-bucket-head) were
     nibbling pixels while this empty wrapper kept reserving ~30 px
     of gap on every /pulse render. */
  .mp-picker-standalone {
    display: contents;
  }

  /* Per-source subtotals strip retired — the block was commented
     out in the template; CSS family (.subtotals-strip, .st-group,
     .st-src, .st-chip, .st-val, .st-pos, .st-neg, .st-sym, .st-sep)
     dropped per audit. */

  /* Context menu CSS (.ctx-menu/.ctx-item/.ctx-sep) relocated to
     SymbolContextMenu.svelte (2026-10-22 unification) — MarketPulse now
     renders that shared component instead of its own hand-rolled menu
     markup, so the styles moved with their one remaining consumer. */

  /* ── Search popup ─────────────────────────────────────────────────
     Lightweight overlay + modal for the symbol-add input. Mirrors
     the OrderTicket modal palette so the algo dark UI feels
     consistent across popups. Click-outside closes via the overlay's
     onclick handler; the modal itself stops propagation. */

  /* Chrome row — every control left-aligned. Wraps to a new line on
     narrow viewports rather than scrolling horizontally because CSS
     overflow-x:auto + overflow-y:visible CLIPS the Y axis too (CSS
     spec quirk). Clipping the Y axis killed the Show / Account
     MultiSelect dropdowns — they're position:absolute and got cut off
     above the chrome row's lower edge, so they were rendered but
     invisible to the operator (panel had measurable bounding box but
     was painted under the next row). flex-wrap:wrap dodges the
     overflow trap entirely while still allowing horizontal layout
     when the viewport is wide enough. */

  /* Per-card Account picker inside each bucket-head. LEFT-aligned
     (canonical rule) — sits immediately after the card label, before
     the spacer + control trio. Narrow width so it doesn't crowd the
     row on tighter viewports. */
  .mp-head-sep {
    width: 1px;
    align-self: stretch;
    background: var(--sep-color);
    flex-shrink: 0;
    margin: var(--sep-margin);
  }
  .mp-head-acct {
    flex: 0 0 auto;
    width: 7rem;
    min-width: 0;
  }
  /* Universe tabs (Underlying / Large Cap / Midcap / Smallcap)
     inline in the Winners / Losers bucket-head. Sits BETWEEN the
     label and the spacer so it reads as "Winners → which universe
     → controls". `flex-wrap: wrap` lets the tabs wrap onto a
     second row when the card width is tight (narrow viewports),
     keeping the card width unchanged. `min-width: 0` allows the
     flex container to shrink rather than forcing the card wider. */
  .mp-head-tabs {
    flex: 0 1 auto;
    min-width: 0;
    flex-wrap: nowrap;
  }
  /* mp-head-tabs is itself the scroll container (via .scroll-x) — without
     this override the embedded AlgoTabs' own .algo-tabs-strip scroller
     nests a second overflow-x:auto inside it, creating a double-scroll
     container. Matches LogPanel.svelte's equivalent override for the
     same embedding scenario (`:global(.lp-header-wrap .algo-tabs-strip)`). */
  .mp-head-tabs :global(.algo-tabs-strip) {
    overflow-x: visible;
    max-width: none;
    flex-shrink: 0;
  }

  /* Manage-watchlists button — single chip at the end of the chrome
     row. Pencil-edits-list glyph reads as "manage list" rather than
     just "add". Same amber palette as the tab borders / Save buttons
     so it sits in the page palette. */
  .mp-add-btn {
    flex: 0 0 auto;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    padding: 0 0.45rem;
    height: 1.5rem;
    font-size: var(--fs-xl);
    line-height: 1;
    font-weight: 700;
    color: var(--c-action);
    background: transparent;
    border: 1px solid rgba(251, 191, 36, 0.4);
    border-radius: 4px;
    cursor: pointer;
    transition: background 0.12s, border-color 0.12s;
  }
  .mp-add-btn:hover {
    background: rgba(251, 191, 36, 0.10);
    border-color: rgba(251, 191, 36, 0.7);
  }

  /* Section label inside the unified Add popup — separates the
     "Add symbol" and "New watchlist" sections so the two actions
     read as distinct without needing tabs. Canonical .algo-card-title
     tokens (operator 2026-07-01: "GREEKS is good, make uniform"). */
  :global(.mp-add-section-label) {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: var(--fs-sm);
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--c-action);
    margin-bottom: 0.35rem;
  }
  /* Divider between the two Add-popup sections — faint horizontal
     rule that mirrors the algo theme's hairline accents. */
  :global(.mp-add-divider) {
    height: 1px;
    /* A3 (2026-09 audit) — stale rgba(200,216,240,α); alpha preserved.
       Verified .mp-add-divider is only consumed by MarketPulse.svelte
       and AddToPulseModal.svelte, neither public-mounted. */
    background: color-mix(in srgb, var(--algo-slate) 10%, transparent);
    margin: 0.85rem 0 0.6rem;
  }

  /* Converged onto the canonical .algo-modal recipe (2026-10
     card-chrome audit) — was a bespoke darker gradient + 0.35 border. */
  :global(.search-modal) {
    width: min(28rem, 92vw);
    background: var(--card-bg-gradient);
    border: 1px solid rgba(251, 191, 36, 0.55);
    border-radius: 6px;
    box-shadow: 0 16px 40px rgba(0, 0, 0, 0.6);
    /* --modal-frame-ring (app.css, 2026-10-31, operator: "add some kind
       border decoration, to show the modal") — unified ring, same as
       every other modal in the app. */
    outline: var(--modal-frame-ring);
    outline-offset: -2px;
    overflow: hidden;
  }
  /* search-header adopts canonical-modal-header gradient via class in markup;
     local override adds justify-content so title + close sit at opposite ends. */
  :global(.search-header) {
    justify-content: space-between;
  }
  /* Modal title — canonical cyan-text, numeric font, bold uppercase.
     Matches ChartModal .cm-title and ActivityLogModal header. */
  :global(.search-title) {
    font-family: var(--font-numeric);
    font-size: var(--fs-lg);
    font-weight: 800;
    color: var(--algo-cyan-text);
    letter-spacing: 0.10em;
    text-transform: uppercase;
  }
  :global(.search-close) {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 1.4rem;
    height: 1.4rem;
    /* Tokenized (2026-10 card-chrome audit) — was a raw 0.35-alpha
       literal; --algo-red-border-soft is 0.30, a 0.05 alpha shift
       imperceptible on a 1px hairline. */
    border: 1px solid var(--algo-red-border-soft);
    border-radius: 3px;
    color: var(--c-short);
    font-size: var(--fs-xl);
    line-height: 1;
    background: var(--close-btn-danger-bg);
    cursor: pointer;
    transition: background 0.1s;
    flex-shrink: 0;
  }
  :global(.search-close:hover) { background: var(--close-btn-danger-bg-hover); }
  :global(.search-body) {
    padding: 0.7rem 0.8rem 0.85rem;
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
  }
  :global(.search-row) {
    display: flex;
    align-items: stretch;
    gap: 0.35rem;
  }
  :global(.search-hint) {
    font-size: var(--fs-sm);
    color: var(--c-muted);
    line-height: 1.4;
  }

  /* ltp-flash-up / ltp-flash-down keyframes defined in app.css */

  /* B2 — visually-hidden a11y helper */
  :global(.sr-only) {
    position: absolute;
    width: 1px;
    height: 1px;
    padding: 0;
    margin: -1px;
    overflow: hidden;
    clip: rect(0, 0, 0, 0);
    white-space: nowrap;
    border-width: 0;
  }
</style>
