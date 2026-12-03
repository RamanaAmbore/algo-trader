<script>
  import { onMount, onDestroy, tick, untrack } from 'svelte';
  import { acctColor } from '$lib/account';
  import { toast } from '$lib/data/toastStore.svelte.js';
  import { createTickFlash } from '$lib/data/tickFlash.svelte.js';
  import { tickBus } from '$lib/data/symbolStore.svelte.js';
  // ag-Grid is lazy-loaded in onMount so it doesn't bloat the initial bundle
  // for public /performance visitors. createGrid is populated after the
  // dynamic import resolves; makeGrid() guards on _agGridReady.
  /** @type {typeof import('ag-grid-community').createGrid | null} */
  let _createGrid = null;
  let _agGridReady = $state(false);

  /** True when the viewport is narrow (≤720px) — used for rowHeight. */
  const _isMobile = typeof window !== 'undefined' && window.innerWidth <= 720;
  import ChartModal from '$lib/ChartModal.svelte';
  import { fetchHoldings, fetchPositions, fetchFunds, fetchNavByAccount } from '$lib/api';
  import { createPerformanceSocket } from '$lib/ws';
  import { bookChanged } from '$lib/data/bookChanged';
  import { authStore, visibleInterval, formatDualTz } from '$lib/stores';
  import {
    positionsStore, holdingsStore, pulseHoldingsStore, fundsStore, getFillWatchIntervalMs,
  } from '$lib/data/marketDataStores.svelte.js';
  import { portfolioAggregates } from '$lib/data/portfolioStore.svelte.js';
  import { pollOrderFillWatch } from '$lib/data/orderFillPoller.js';
  import SymbolPanel from '$lib/SymbolPanel.svelte';
  import SymbolContextMenu from '$lib/SymbolContextMenu.svelte';
  import CardHeader from '$lib/CardHeader.svelte';
  import { formatSymbol, decomposeSymbol } from '$lib/data/decomposeSymbol';
  import { instrumentsCacheVersion } from '$lib/data/instruments';
  import { rootOfLabel } from '$lib/data/rootOf.js';
  import { navTotalRow, aggregateDayPnlForPositions, baseDayPnlForPosition, dayChangePct } from '$lib/data/nav';
  import { applyFill, clearFill, clearAll as clearAllProvisional } from '$lib/data/provisionalPositions.svelte.js';
  import { groupPropFor } from '$lib/data/pulseDetached.svelte.js';
  import { isSymbolInWatchlist } from '$lib/data/watchlistContextActions.js';
  import { isSharedContextAction, dispatchSharedContextAction } from '$lib/data/symbolContextDispatch.js';

  // Module-scope cache for hyphenated display strings. ag-Grid
  // re-runs cellRenderer on every redraw — a Map cache avoids
  // re-parsing each symbol N×rows×renders. Cleared on grid teardown
  // via onDestroy below, AND on every instrumentsCacheVersion bump
  // (see effect at bottom of <script>): the cache otherwise pins the
  // cold-render value (no expiry-day appended) at first paint and
  // never picks up the per-symbol expiry once the instruments
  // dump finishes loading.
  const _symFmtCache = new Map();
  /**
   * Format a symbol for display. For MCX/CDS futures the virtual root
   * label is shown (e.g. "CRUDEOIL", "CRUDEOIL • NEXT") instead of the
   * raw contract name. All other symbols use the Dhan-style hyphenated
   * format.
   *
   * @param {string} sym    tradingsymbol
   * @param {string} [exch] exchange (MCX / CDS / …)
   */
  function _fmtSymCached(sym, exch = '') {
    if (!sym) return '';
    const cacheKey = `${sym}|${exch}`;
    let v = _symFmtCache.get(cacheKey);
    if (v === undefined) {
      const eUp = (exch || '').toUpperCase();
      if (eUp === 'MCX' || eUp === 'CDS') {
        const rl = rootOfLabel(sym, eUp);
        v = rl !== sym ? rl : formatSymbol(sym);
      } else {
        v = formatSymbol(sym);
      }
      _symFmtCache.set(cacheKey, v);
    }
    return v;
  }
  import { openActivityModal } from '$lib/stores';
  import AccountMultiSelect from '$lib/AccountMultiSelect.svelte';
  import { getInstrument, loadInstruments } from '$lib/data/instruments';
  import { lotsForRow, fmtLots } from '$lib/data/lotsForRow';
  import { page } from '$app/state';
  import { priceFmt, pctFmt, aggFmtGrid, pctFmtGrid } from '$lib/format';
  import NavCard from '$lib/NavCard.svelte';
  import AlgoTabs from '$lib/AlgoTabs.svelte';
  import { accountDisplayOrder, sortAccountsBy } from '$lib/data/accountSort.js';
  import { mkWeightPctCol, mkDeltaCol, mkThetaCol, mkNavBreakdownCols, _tcFlashClass, ltpHeatClasses, ltpHeatVs } from '$lib/data/pulseColumns.js';
  import { positionStateBadge } from '$lib/data/positionStateBadge.js';
  import { postSortGroups2Level } from '$lib/data/pulseGridSetup.js';
  import { holdingsDayPnlStore } from '$lib/data/holdingsDayPnlStore.svelte.js';

  // "Historical Performance" container ────────────────────────────────
  import { fetchHistoryPnlByAccountMonth } from '$lib/api';
  import EmptyState from '$lib/EmptyState.svelte';
  import {
    buildPnlByAccountMonthParams, normalizePnlByAccountMonthResponse,
    buildFlatRows, buildTotalsRow, formatMonthLabel, HIST_PNL_SEGMENTS,
  } from '$lib/data/historicalPnlByMonth.js';
  // agAggFmt is the theme-agnostic '—'-for-null / aggCompact valueFormatter
  // (pure function, no DOM/theme coupling) already used by NavBreakdown —
  // reused here verbatim instead of duplicating it, so the historical
  // pivot's null-vs-zero rendering matches every other aggregate grid
  // in the app (see historicalPnlByMonth.js's own null/zero invariant).
  import { agAggFmt, pinColumnsThrough } from '$lib/data/algoGridUtils.js';

  // ModuleRegistry is registered inside onMount after the dynamic import.

  const {
    theme             = 'ag-theme-ramboq',
    allowOrders       = false,
    // Default: mask account IDs in the rendered cells. The override
    // below ($effect on authStore role) flips it to false when the
    // signed-in user is admin / designated — they see raw codes.
    // Partner and demo sessions stay masked even though the backend
    // already returns ZG#### in those cases; the client-side regex
    // is a defence-in-depth belt on top of the server's mask.
    maskAccountsProp  = true,
    // When true, drop the top timestamp+Refresh row and move the refresh
    // timestamp into the tabs row as the last element. Used by the
    // admin /dashboard page; default keeps the public /performance
    // layout unchanged.
    compactHeader     = false,
    // When true, positions rows for options (CE/PE) and futures (FUT)
    // show a small "→ Options" link that deep-links to /admin/options.
    // Only passed as true from the algo /dashboard; never on public pages.
    enableOptionsLink = false,
    // When false, grid section CardHeaders render title-only with no
    // search/download/refresh controls. Set false on public /performance.
    showGridControls  = true,
    // When true, renders the "Historical Performance" flat account ×
    // month table (see _canViewHistoricalPnl below — no other gate;
    // same always-rendered convention as the Breakdown grids). Default
    // false so no other mount point picks this up silently; only the
    // public /performance route passes true.
    showHistoricalPnl = false,
  } = $props();
  const isDark = $derived(theme === 'ag-theme-algo');

  // Row-level chart modal — opened by the chart button in symbol cells.
  let _chartModalSym  = $state('');
  let _chartModalExch = $state('');
  function _openChart(/** @type {string} */ symbol, /** @type {string} */ exchange = '') {
    _chartModalSym  = String(symbol  || '').toUpperCase();
    _chartModalExch = String(exchange || '');
  }

  // Context menu state — right-click / long-press on any symbol cell.
  /** @type {{ symbol: string, exchange: string, x: number, y: number, watchlistInfo?: { inWatchlist: boolean } | null } | null} */
  let _ctxMenu = $state(null);
  /** @type {'place-order' | 'chart' | 'log' | null} */
  let _ctxAction = $state(null);
  /** @type {string} */ let _ctxSym  = $state('');
  /** @type {string} */ let _ctxExch = $state('');

  // Open-in-Options / watchlist mutation gate (2026-10-22 parity work) —
  // this component is also embedded on the PUBLIC /performance page
  // (cream, anonymous visitors allowed). Open in Options dead-ends at
  // the admin-gated /admin/derivatives route for anyone else, and
  // watchlist add/remove needs a real authenticated session — gated on
  // the same designated/trader signal `openOrderTicket` already uses
  // for the place-order capability, so an anonymous or partner/admin
  // session sees neither.
  const _perfCtxOpsAllowed = $derived(
    $authStore.user?.role === 'designated' || $authStore.user?.role === 'trader'
  );

  /** Open the shared context menu, then resolve watchlist membership
   *  async when the operator session is allowed to mutate it. */
  function _openPerfCtxMenu(symbol, exchange, x, y) {
    _ctxMenu = { symbol, exchange, x, y, watchlistInfo: null };
    if (!_perfCtxOpsAllowed) return;
    isSymbolInWatchlist(symbol).then((inWatchlist) => {
      if (_ctxMenu && _ctxMenu.symbol === symbol) {
        _ctxMenu = { ..._ctxMenu, watchlistInfo: { inWatchlist } };
      }
    });
  }
  // Effective mask flag — designated (firm owner) and admin
  // (operational) never see masked codes, regardless of what the
  // parent passed. The prop still wins for partner / demo (default
  // `true`) and for any future caller that wants to force-mask even
  // an admin-tier session.
  const maskAccounts = $derived(
    ($authStore.user?.role === 'designated' || $authStore.user?.role === 'admin')
      ? false
      : maskAccountsProp
  );

  // Read tab from URL ?tab= param; default to 'positions'
  const validTabs = ['positions', 'holdings'];
  let activeTab = $state(validTabs.includes(page.url.searchParams.get('tab')) ? page.url.searchParams.get('tab') : 'positions');

  // OrderTicket props built from the clicked row. IBKR convention:
  // a row click defaults the ticket to CLOSE semantics (opposite
  // side, full held qty). Operator can flip the side toggle inside
  // the modal to instead add to the position. The DRAFT mode is
  // hidden here — this surface has no drafts panel, so the only
  // useful submit modes are PAPER and LIVE.
  let orderTicketProps = $state(/** @type {any|null} */(null));

  // Load the instruments cache once so we can pull the authoritative
  // exchange (`e`) and lot size (`ls`) per symbol when opening the
  // ticket. Held in IndexedDB after the first /console autocomplete
  // load — usually resolves from cache instantly. Stored as a promise
  // so the click handler can `await` it on the operator's first
  // interaction (avoids a "lot=200 instead of 2" bug where the cache
  // hadn't loaded yet → getInstrument returned null → lot defaulted
  // to 1 → OrderTicket displayed qty as the lot count).
  let _instrumentsReady = /** @type {Promise<unknown>} */ (Promise.resolve());
  onMount(() => { _instrumentsReady = loadInstruments().catch(() => {}); });

  // When the instruments cache populates / rebuilds, the per-symbol
  // expiry lookup is now available. Clear the symbol-format cache so
  // subsequent _fmtSymCached calls re-run formatSymbol() against the
  // newly-available expiry, and force every grid to re-paint its
  // symbol + sym-with-chart cells so the operator immediately sees
  // the day appear (e.g. CRUDEOIL-JUN → CRUDEOIL-16JUN).
  $effect(() => {
    /* eslint-disable-next-line @typescript-eslint/no-unused-expressions */
    $instrumentsCacheVersion;
    _symFmtCache.clear();
    const cols = ['tradingsymbol'];
    for (const g of [holdingsAllGrid, positionsAllGrid,
                     holdingsSummaryGrid, positionsSummaryGrid]) {
      if (g) try { g.refreshCells({ columns: cols, force: true }); } catch (_) { /* grid not ready */ }
    }
  });

  async function openOrderTicket(row, source) {
    // Trading rights — designated (firm owner) + trader can place orders.
    // Operational admin / partner cannot. Match the place_order cap.
    if (!allowOrders) return;
    const role = $authStore.user?.role;
    if (role !== 'designated' && role !== 'trader') return;
    if (!row?.tradingsymbol) return;
    // Wait for the instruments cache to settle before reading lot
    // size. The cache is normally instant from IndexedDB; this await
    // is a no-op the second time around but rescues the first click
    // after a fresh load.
    await _instrumentsReady;
    const sym = String(row.tradingsymbol).toUpperCase();
    const inst = getInstrument(sym);
    const lot  = Number(inst?.ls || 1);
    // Exchange — instrument cache wins; otherwise default by source
    // (holdings = NSE equities, positions = NFO F&O most of the time).
    const exch = inst?.e || (source === 'holdings' ? 'NSE' : 'NFO');
    const heldQty = Number(row.quantity) || 0;
    const isLong  = heldQty > 0;
    orderTicketProps = {
      symbol:   sym,
      exchange: exch,
      // IBKR-style close: side opposite to the held direction.
      side:     isLong ? 'SELL' : 'BUY',
      action:   'close',
      qty:      Math.abs(heldQty) || lot,
      lotSize:  lot,
      // Signed qty so the OrderTicket can render ADD / CLOSE labels
      // on the side toggle. Operator clicked on an existing
      // position; the bottom submit button still shows the resolved
      // BUY / SELL.
      currentQty: heldQty,
      // 2026-11 real-money audit fix — pass the row's own REAL product
      // (MIS/NRML/CNC), straight off the raw broker row ag-Grid is
      // bound to, so the close ticket targets the SAME product the
      // position is actually held in instead of silently defaulting
      // to NRML.
      product:  row.product || undefined,
      // Pre-fill account from the row (real value when admin sees
      // unmasked data); ticket auto-fetches /api/accounts/ as a
      // backstop when this is empty or masked.
      account:  String(row.account || ''),
      accounts: [],
      // defaultMode + availableModes props were removed (Wave C); the
      // navbar's executionMode store now decides mode for every modal.
    };
  }

  function switchTab(/** @type {string} */ id) {
    activeTab = id;
    const url = new URL(window.location.href);
    url.searchParams.set('tab', id);
    history.replaceState(null, '', url.toString());
  }

  let lastRefresh = $state('');
  // True when `lastRefresh` is the response's real snapshot/data
  // timestamp (`as_of`, non-null only for an off-hours snapshot read —
  // see PositionsResponse/HoldingsResponse schema comments), false when
  // it's merely the live-fetch timestamp (`refreshed_at`). Drives the
  // "As of"/"Refreshed" label prefix below so the row never implies a
  // freshness the underlying data doesn't have (operator, 2026-12-02:
  // "I want the accurate timestamp when performance page and nav card
  // timestamp when refresh" — the row used to always show `refreshed_at`,
  // which keeps advancing to "now" every poll even while every grid is
  // showing frozen closed-hours snapshot data).
  let _lastRefreshIsSnapshot = $state(false);
  let loading     = $state(false);
  let error       = $state('');

  let _perfRefreshing = $state(false);
  async function _refreshPerf() {
    _perfRefreshing = true;
    try {
      // An explicit manual refresh also re-fetches the historical Realized
      // total, not just this page's own grids — Unrealized needs no
      // explicit refresh call here since it's a live read from the shared
      // `portfolioAggregates` store (see `_realizedTotal`'s own comment).
      await loadAll({ fresh: true });
      await _loadRealizedSinceInception();
    } finally { _perfRefreshing = false; }
  }

  /**
   * Enrich position rows with derivative metadata (underlying, opt_type,
   * expiry, strike) derived from the tradingsymbol via decomposeSymbol.
   * Only fills missing fields — rows that already carry these fields from
   * the broker response are left unchanged.  Used to drive
   * postSortGroups2Level grouping in the Positions Breakdown grid.
   *
   * @param {any[]} rows
   * @returns {any[]}
   */
  function _enrichPositionRows(rows) {
    for (const r of rows) {
      if (!r.tradingsymbol) continue;
      if (r.underlying != null) continue;
      const d = decomposeSymbol(r.tradingsymbol);
      r.underlying = d.root   || null;
      r.opt_type   = d.optType || null;
      r.expiry     = d.month  || null;
      r.strike     = d.strike || null;
    }
    return rows;
  }

  // Account-scope filter. Now MultiSelect-backed — empty array =
  // all accounts (no filter), any non-empty array = scope every
  // grid to that subset. Replaces the older single-select
  // `selectedAccount` string which only let the operator look at
  // one account at a time (or all).
  let selectedAccounts = $state(/** @type {string[]} */ ([]));
  // Symbol dropdown retired — CardHeader's Search control on each
  // grid card (Positions / Holdings) handles the same filter via
  // free-text search. Operator: "you can remove symbol dropdown for
  // performance, as search button can be used for the same
  // functionality."
  let accounts        = $state([]);
  let rawHoldings     = $state([]);
  let rawPositions    = $state([]);
  let rawFunds        = $state([]);
  let rawHoldingsSummary  = $state([]);
  let rawPositionsSummary = $state([]);
  // Server-computed per-account NAV breakdown (GET /api/nav/by-account) —
  // SSOT: backend/api/algo/nav.py:compute_firm_nav()["by_account"]. Each
  // row: { account, cash, pos_m2m, holdings_mtm, nav }. Account codes
  // arrive pre-masked for non-admin viewers via the same mask_account()
  // used by rawFunds/rawPositions/rawHoldings, so they line up with the
  // `accounts` picker list derived from those three arrays.
  let rawNavByAccount = $state([]);

  // Canonical account display order — used when building the account picker.
  let _perfOrderMap = $state(/** @type {Record<string,number>} */ ({}));
  const _unsubPerfOrder = accountDisplayOrder.subscribe(m => { _perfOrderMap = m; });

  // Total cur_val across the currently visible holdings — used by the
  // Weight % valueGetter. Updated whenever the filter applies. Plain
  // mutable variable (not $state) because it's only read inside the
  // synchronous valueGetter closure that AG Grid invokes per cell.
  let _holdingsTotalCurVal = 0;

  // Static grid refs
  let fundsEl            = null;
  let navEl              = null;
  let holdingsSummaryEl  = null;
  let holdingsAllEl      = null;
  let positionsSummaryEl = null;
  let positionsAllEl     = null;

  let fundsGrid            = null;
  let navGrid              = null;
  let holdingsSummaryGrid  = null;
  let holdingsAllGrid      = null;
  let positionsSummaryGrid = null;
  let positionsAllGrid     = null;

  // Pinned TOTAL row bypass fix (2026-09) — last-known TOTAL row for
  // positionsAllGrid/holdingsAllGrid, tracked outside the reactive graph
  // (plain `let`, not $state) so the grid-level `onFilterChanged`
  // listener (registered once at grid creation, fires on quick-filter
  // AND column/floating-filter changes) can re-apply the pinned row
  // without needing its own reactive dependency.
  let _lastPositionsTotal = /** @type {any[]} */ ([]);
  let _lastHoldingsTotal  = /** @type {any[]} */ ([]);
  // Same fix, extended (audit 2026-11-29) to the two Summary grids —
  // these previously wrote `pinnedBottomRowData` straight from
  // `applyAccountFilter()` with no `onFilterChanged` re-apply at all,
  // so their TOTAL row silently kept showing the unfiltered grand
  // total under Search. Invisible only because Search happens to be
  // hidden on the public page for these two grids (`showGridControls`)
  // — fixed structurally here so it isn't left to rely on that.
  let _lastHoldingsSummaryTotal  = /** @type {any[]} */ ([]);
  let _lastPositionsSummaryTotal = /** @type {any[]} */ ([]);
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

  // Holdings Breakdown height cap (2026-11-29) — operator: "reduce the
  // height of the holdings breakdown ... you have to scroll the page so
  // much to view historical performance". Up to this many rows the grid
  // keeps the page's shared `autoHeight` convention (grows with its
  // content, no dead space for a narrow per-account filter); beyond it,
  // a capped, internally-scrolling layout keeps a large holdings book
  // from pushing Historical Performance far below the fold.
  const _HOLDINGS_BREAKDOWN_CAP_ROWS = 8;

  /** Switches holdingsAllGrid between the page's default `autoHeight`
   *  (<= _HOLDINGS_BREAKDOWN_CAP_ROWS rows — identical to every other
   *  Breakdown/Summary grid here) and a capped `normal` layout with an
   *  explicit inline height once the row count exceeds that. Toggling at
   *  RUNTIME (never fixed at grid creation) means a small fixture/filtered
   *  view never engages the capped layout — only a genuinely large
   *  holdings book does.
   *
   *  `domLayout: 'normal'` + an explicit height (not `autoHeight` + a
   *  wrapper `max-height`) — see dashboard's dash-wl-grid comment
   *  (`.dash-wl-grid`) for why that combination mis-measures ag-Grid
   *  (renders an invisible header). The height itself is derived from
   *  the SAME `--ag-row-height`/`--ag-header-height` vars `makeGrid()`
   *  already writes inline per theme/breakpoint — never a hardcoded rem
   *  guess that could drift from this grid's real per-breakpoint row
   *  height. `_HOLDINGS_BREAKDOWN_CAP_ROWS` scrollable body rows + 1 for
   *  the pinned TOTAL row (always fully visible, outside the scroll
   *  area) + a 2px border allowance.
   *  @param {number} rowCount */
  function _capHoldingsBreakdownHeight(rowCount) {
    if (!holdingsAllGrid || !holdingsAllEl) return;
    try {
      const capped = rowCount > _HOLDINGS_BREAKDOWN_CAP_ROWS;
      const nextLayout = capped ? 'normal' : 'autoHeight';
      if (holdingsAllGrid.getGridOption('domLayout') !== nextLayout) {
        holdingsAllGrid.setGridOption('domLayout', nextLayout);
      }
      holdingsAllEl.style.height = capped
        ? `calc(var(--ag-header-height) + var(--ag-row-height) * ${_HOLDINGS_BREAKDOWN_CAP_ROWS + 1} + 2px)`
        : '';
    } catch (_) { /* grid destroyed mid-transition */ }
  }

  // NAV and Funds card — NAV (per-account wealth) is the default tab;
  // Funds flips to the existing per-account margin/cash grid.
  let fundsNavTab = $state(/** @type {'nav' | 'funds'} */ ('nav'));

  // Breakdown (detail grid) header filters — bound by each card's own
  // CardHeader Search control. Empty = no filter.
  let _filterPositions = $state('');
  let _filterHoldings  = $state('');
  $effect(() => {
    const v = _filterPositions;
    try { positionsAllGrid?.setGridOption('quickFilterText', v); } catch (_) {}
  });
  $effect(() => {
    const v = _filterHoldings;
    try { holdingsAllGrid?.setGridOption('quickFilterText', v); } catch (_) {}
  });

  // Summary grid header filters — same CardHeader pattern as the
  // Breakdown filters above, scoped separately so filtering the
  // Summary card never affects the Breakdown card's own search text.
  let _filterPositionsSummary = $state('');
  let _filterHoldingsSummary  = $state('');
  $effect(() => {
    const v = _filterPositionsSummary;
    try { positionsSummaryGrid?.setGridOption('quickFilterText', v); } catch (_) {}
  });
  $effect(() => {
    const v = _filterHoldingsSummary;
    try { holdingsSummaryGrid?.setGridOption('quickFilterText', v); } catch (_) {}
  });

  // Fullscreen state for the four grid cards (Positions / Holdings ×
  // Summary / Breakdown) — each card wires the canonical CardHeader/
  // CardControls cluster (Search · Fullscreen · Download) instead of
  // the hand-rolled headrow that only ever exposed Download (Summary)
  // or Search+Download (Breakdown). Collapse removed 2026-10-13
  // (header button-group standardization).
  let _fsPositionsSummary  = $state(false);
  let _fsHoldingsSummary   = $state(false);
  let _fsPositionsDetail   = $state(false);
  let _fsHoldingsDetail    = $state(false);

  // Strip from the first digit onward — Zerodha F&O tradingsymbols are
  // "<UNDERLYING><expiry><strike><opt-type>" (NIFTY25APR22000CE,
  // underlyingOf() retired alongside the symbol dropdown — was only
  // used to collapse F&O contracts to their underlying (NIFTY25MAYFUT
  // → NIFTY) for the picker. CardHeader's Search control matches on
  // the full tradingsymbol so no derivation is needed.

  // AG Grid valueFormatter wrappers — receive { value } objects.
  // aggFmtGrid / pctFmtGrid imported from $lib/format (shared SSOT).
  // TODO: pnl-gain/pnl-loss classes here vs cell-pos/cell-neg in pulseColumns.js
  //   — requires CSS audit before renaming; classes may have rules in different files.
  const numFmt = ({ value }) => value == null ? '' : priceFmt(value);
  // Theme-aware P&L colors — actual colors live in app.css keyed to the grid theme.
  // Include 'ag-right-aligned-cell' because user-provided cellClass overrides the
  // class AG Grid adds via type: 'numericColumn'.
  const pnlCls = ({ value }) =>
    ['ag-right-aligned-cell', value < 0 ? 'pnl-loss' : value > 0 ? 'pnl-gain' : 'pnl-zero'];

  // Tick-flash — subtle 350ms directional background pulse on numeric cells.
  // Reuses createTickFlash verbatim. TOTAL rows (rowPinned==='bottom' or
  // tradingsymbol/account==='TOTAL') are excluded. Threshold 0 (operator
  // decision 2026-10-19: flash on ANY real value change, no magnitude
  // gate) — exact-dupe re-runs are already caught by update()'s own
  // `v === last` check. Alpha 0.13 via global .tf-up/.tf-down in app.css —
  // lower than LTP flash (0.35).
  const _perfFlash = createTickFlash({ threshold: 0, durationMs: 300 });

  // Tick-bus directional flash sets — real-time LTP direction (up/down)
  // from SSE ticks, bypassing the 30 s poll-diff lag. Fed by tickBus.subscribe
  // in onMount; per-sym timers prevent one symbol's 300ms window clearing another.
  let _perfLtpFlashUp   = $state(/** @type {Set<string>} */ (new Set()));
  let _perfLtpFlashDown = $state(/** @type {Set<string>} */ (new Set()));
  const _perfLtpTimers  = /** @type {Map<string, ReturnType<typeof setTimeout>>} */ (new Map());
  // Per-sym absolute pct magnitude from tickBus for tiered text-color flash.
  const _perfLtpFlashPctMap = /** @type {Map<string, number>} */ (new Map());
  /** @type {(() => void) | null} */
  let _perfTickUnsub = null;

  // Stable row key: account|tradingsymbol. Matches updateGrid's key() fn.
  function _perfFlashKey(data) {
    if (!data) return null;
    return data.tradingsymbol ? `${data.account}|${data.tradingsymbol}` : data.account;
  }

  // cellClass factory for P&L-type columns that also emits tick-flash.
  // `field` is the data field name used for the per-cell flash key.
  // Falls through to plain pnlCls array on TOTAL / pinned rows.
  // Cascade dominance: if the row's LTP changed this cycle, emit
  // ltp-flash-up/down (source direction) instead of the per-field tf-*.
  function pnlClsFlash(field) {
    return (params) => {
      const base = ['ag-right-aligned-cell'];
      const v = params.value;
      base.push(v < 0 ? 'pnl-loss' : v > 0 ? 'pnl-gain' : 'pnl-zero');
      // Skip TOTAL / pinned rows — aggregates must not flash.
      if (params.node?.rowPinned === 'bottom') return base;
      if (params.data?.tradingsymbol === 'TOTAL' || params.data?.account === 'TOTAL') return base;
      const k = _perfFlashKey(params.data);
      if (!k) return base;
      // Tick-bus priority: real-time SSE direction propagates to P&L cascade columns.
      // Uses background cascade class (tf-up/tf-down) — medium tier, consistent
      // with the MarketPulse P&L cascade and the global flash-class parity model.
      const sym = (params.data?.tradingsymbol ?? '').toUpperCase();
      if (sym && _perfLtpFlashUp.has(sym))   { base.push('tf-up');   return base; }
      if (sym && _perfLtpFlashDown.has(sym)) { base.push('tf-down'); return base; }
      // LTP cascade: if last_price changed this poll cycle, propagate its
      // direction to derived columns (source-based, not per-cell-diff).
      const ltpCls = _perfFlash.classOf(`${k}:last_price`);
      if (ltpCls) { base.push(ltpCls); return base; }
      const fc = _perfFlash.classOf(`${k}:${field}`);
      if (fc) base.push(fc);
      return base;
    };
  }

  // Qty cell: classify by direction, not P&L. A short can be profitable,
  // a long can be losing — what the eye needs here is "which side of the
  // book am I on". Colours live in app.css (qty-short / qty-long).
  const qtyCls = ({ value }) =>
    ['ag-right-aligned-cell', value < 0 ? 'qty-short' : value > 0 ? 'qty-long' : 'qty-flat'];
  // avgVsLtpCls: two-axis heat on the LTP + Avg cells. Also emits ltp-flash-up/down
  // when last_price changed this poll cycle so the LTP cell itself pulses.
  const avgVsLtpCls = (params) => {
    if (params?.data?._isTotal || params?.data?.tradingsymbol === 'TOTAL' || params?.data?.account === 'TOTAL') {
      return 'ag-right-aligned-cell';
    }
    const avg  = params.data?.average_price;
    const ltp  = params.data?.last_price ?? params.data?.close_price;
    const prev = params.data?.close_price;
    if (ltp == null) return 'ag-right-aligned-cell';
    const cls = ['ag-right-aligned-cell'];
    // LTP flash on the LTP cell itself — poll-diff only (2026-10-19 fix).
    // `last_price` on this page is never patched per live tick — it's
    // only ever written by loadAll()/applyAccountFilter() (a poll cycle)
    // or by _applyFillDelta() on a real fill, both of which feed
    // _seedFlash() → _perfFlash.update(`${k}:last_price`, ...). The
    // removed branch here used to flash straight off the tickBus's raw
    // SSE direction for any held symbol, regardless of whether the
    // displayed last_price value had actually changed between polls —
    // the cell visibly flashed on every tick while its own number never
    // moved. _perfFlash.classOf() only ever returns a class when the
    // underlying value genuinely changed (see tickFlash.svelte.js's
    // `v === last` guard), so it's now the sole source here.
    const k = _perfFlashKey(params.data);
    if (k) {
      const ltpCls = _perfFlash.classOf(`${k}:last_price`);
      if (ltpCls) cls.push(ltpCls === 'tf-up' ? 'ltp-tc-flash-up' : 'ltp-tc-flash-down');
    }
    // Two-axis heat: bg vs avg_cost ("am I up overall?"), left-border
    // vs prev_close ("is it moving my way today?"). cell-pos/neg/flat
    // text colour on the LTP value (distinct from pnl-* which also adds
    // a background tint — LTP column uses text-only to avoid fighting
    // the ltp-vs-avg background).
    // Shared vs-avg / vs-prev comparison (pulseColumns.js:ltpHeatClasses) —
    // was independently re-derived here; converted to call the shared
    // helper so the two pages can't drift (2026-10-18 SSOT fix).
    cls.push(...ltpHeatClasses(ltp, avg, prev));
    // cell-pos/neg/flat derives from the SAME ltpHeatVs comparison used
    // above (not a second independent `ltp > avg` re-check) so the two
    // can never disagree — e.g. a non-number `ltp` is guarded identically
    // in both places.
    const avgDir = ltpHeatVs(ltp, avg, 'pos', 'neg', 'flat');
    if (avgDir) cls.push(`cell-${avgDir}`);
    return cls;
  };

  // avgClsWithDir — Avg column styling: ltp-vs-avg bg tint only.
  // pnl-* text-colour classes are stripped (green text on green bg = invisible).
  // Row-level pos-long/pos-short already encodes long/short direction.
  //
  // ltp-tc-flash-* is also stripped (2026-10-19 fix) — avgVsLtpCls's base
  // array carries the LTP cell's OWN flash class, which used to leak onto
  // this Avg cell: the Avg cell flashed every time last_price polled a
  // new value even though average_price (what this cell actually shows)
  // never moved. Avg now gets its own poll-diff flash keyed to
  // average_price specifically (seeded alongside last_price/day_change_val/
  // pnl in _seedFlash) — it only pulses when the operator's actual cost
  // basis changes (e.g. averaging in on a new fill), not on every LTP tick.
  const avgClsWithDir = (params) => {
    const base = avgVsLtpCls(params);
    if (!Array.isArray(base)) return base;
    const filtered = base.filter(c => !c.startsWith('pnl-') && !c.startsWith('ltp-tc-flash-'));
    const k = _perfFlashKey(params.data);
    if (k) {
      const avgCls = _perfFlash.classOf(`${k}:average_price`);
      if (avgCls) filtered.push(avgCls === 'tf-up' ? 'ltp-tc-flash-up' : 'ltp-tc-flash-down');
    }
    return filtered;
  };

  const defaultCol = { resizable: true, sortable: true, filter: true, suppressHeaderMenuButton: true, flex: 1, minWidth: 55 };

  const getRowClass = (params) => {
    const d = params.data || {};
    if (d.tradingsymbol === 'TOTAL' || d.account === 'TOTAL') return 'totals-row';
    // pos-long / pos-short tinting only on positions (which carry
    // a `product` field). Holdings are always long — no decoration.
    if (d.product == null) return '';
    const q = d.quantity;
    if (typeof q === 'number' && q < 0) return 'pos-short';
    if (typeof q === 'number' && q > 0) return 'pos-long';
    return '';
  };

  // ── Per-account colour identity ─────────────────────────────────────────
  // TOTAL rows receive no colour so they read as neutral aggregates.
  // Colour + palette now live in `$lib/account.js` (imported above) so
  // every surface — MarketPulse, NavBreakdown, BrokerHealthBadge,
  // derivatives, PerformancePage — shares one source of truth: each
  // account resolves to the same colour everywhere it surfaces in the
  // UI. (Previously this file duplicated an 8-hue palette that had
  // drifted from account.js's 7-hue one, including a `var(--algo-sky)`
  // entry that isn't valid in string-concat callers — removed.)

  // cellRenderer for the account column — handles maskAccounts only.
  // The per-account stripe lives on the cell's left border (via
  // cellStyle injecting --acct-stripe); no dot decoration anymore.
  //
  // Mask logic: when the backend has already masked the string
  // (detected via the presence of `#`), trust it and pass through.
  // Re-applying /\d/g would corrupt the ordinal digit in masks like
  // 'D1####' / 'D2####' (operator: 'it is showing D##### for both
  // dhan accounts on frontend'). Only when the string has no `#`
  // (admin path, unmasked source) do we apply the regex as a
  // belt-and-suspenders defence against an accidental backend
  // leak.
  function acctCellRenderer(params) {
    const raw = params.value || '';
    if (!maskAccounts || !raw) return raw;
    // Trust the backend's mask_account() — already broker-ordinal-aware
    // (D1####/D2#### for two-Dhan setups). Previous inline /\d/g
    // collapsed both Dhan codes to 'DH####' losing the ordinal hint.
    // If backend forgets to mask, that's a backend bug — fail loud
    // instead of producing the wrong shape silently.
    return raw;
  }

  // cellStyle for account column — injects a CSS custom property that the
  // `.ag-col-acct` rule uses as the left-border colour. Totals row → no
  // stripe (transparent). Each account → hash-derived hue.
  const acctCellStyle = (params) => {
    const raw = params.value || '';
    const color = acctColor(raw);
    return color ? { '--acct-stripe': color } : { '--acct-stripe': 'transparent' };
  };

  const acctFill = 'ag-col-fill ag-col-acct';
  // Symbol cells carry an extra `ag-col-sym` class so the long/short
  // indicator can paint a left+right border on the symbol cell only,
  // not the entire row.
  const symFill  = 'ag-col-fill ag-col-sym';

  // Shared "this is a numeric column" header class — explicitly set
  // on every numericColumn-typed column so right-alignment lands
  // regardless of AG Grid's columnType inheritance behaviour
  // (which historically left some headers left-aligned even with
  // the type set, since per-column shapes don't always pull
  // headerClass off the columnType definition reliably).
  const numericHdr = 'ag-right-aligned-header';
  const RA         = 'ag-right-aligned-cell';

  // Column widths tightened so numeric cells (right-aligned) sit
  // next to their header instead of leaving empty space on the
  // LEFT half. Each column gets just enough room for its widest
  // expected value + the ~4 px cell padding from the theme.
  // 2026-11-29 (operator: "the first columns which are pinned in grids
  // can have same background color like position symbol", then "you
  // specify a column all the columns including the specified column is
  // pinned... this is reusable code... this can be applied to algo
  // site") — Account pinned left via the shared `pinColumnsThrough()`
  // helper (algoGridUtils.js), not a hand-added `pinned: 'left'` on
  // this one column: pass it any column-def array plus the field/colId
  // to pin through, reusable by any algo-site grid the same way. Same
  // `acctFill` class already gave this column the identical background
  // (`.ag-col-fill`, a flat opaque hex, so there's no color-mix/
  // transparency bleed-through risk pinning can expose) as the
  // Breakdown grids' pinned Symbol column below; only the sticky
  // behavior itself was missing.
  const holdingsSummaryCols = pinColumnsThrough([
    // Operator: "in summary keep the account number as the first
    // column." Account leads so the row's routing context reads
    // first, matching the Funds grid convention (which already has
    // Account at column 0).
    // Width 65/minWidth 56 (2026-11-29 cross-grid width-consistency fix) —
    // matches the Historical Performance grid's own pinned Account column
    // (set this same session, operator-driven), the most recently and
    // deliberately chosen Account width on this page. Was 76/76.
    { field: 'account',               headerName: 'Account',  width: 65,  minWidth: 56,  cellClass: acctFill, headerClass: acctFill, cellRenderer: acctCellRenderer, cellStyle: acctCellStyle },
    { field: 'day_change_val',        headerName: 'Day P&L',  width: 110, valueFormatter: aggFmtGrid, cellClass: pnlCls, type: 'numericColumn', headerClass: numericHdr },
    { field: 'day_change_percentage', headerName: 'Chg %',    width: 78,  valueFormatter: pctFmtGrid, cellClass: pnlCls, type: 'numericColumn', headerClass: numericHdr },
    { field: 'pnl',                   headerName: 'P&L',      width: 110, valueFormatter: aggFmtGrid, cellClass: pnlCls, type: 'numericColumn', headerClass: numericHdr },
    { field: 'pnl_percentage',        headerName: 'P&L %',    width: 78,  valueFormatter: pctFmtGrid, cellClass: pnlCls, type: 'numericColumn', headerClass: numericHdr },
    { field: 'cur_val',               headerName: 'Value',  width: 110, valueFormatter: aggFmtGrid, type: 'numericColumn', headerClass: numericHdr },
    { field: 'inv_val',               headerName: 'Invested',  width: 110, valueFormatter: aggFmtGrid, type: 'numericColumn', headerClass: numericHdr },
  ], 'account');
  // Note: holdings/positions summary grids (per-account aggregates) keep
  // `pnlCls` (no flash) — they are the equivalent of TOTAL rows.

  // Cluster: LTP → Prev → Avg → Day P&L → Day % → P&L → P&L %.
  // Avg slots between Prev and Day P&L per operator request — the eye
  // reads "where it is now (LTP) → where it closed yesterday (Prev) →
  // where it came in (Avg) → today's move → lifetime change" in a
  // single uninterrupted run.
  // Action-first column order — operator: "i am more interested in
  // ltp, avg, day p&l, p&l, etc for taking action." Account moves
  // to the trailing edge so the eye scans numbers (LTP → action) before
  // routing context (account). Symbol still pinned left as the row's
  // primary identifier; everything else flows in priority order.
  const holdingsCols = [
    // Width 186 (2026-11-29 cross-grid width-consistency fix) — matches
    // positionsSymbolCol's own public-page value (enableOptionsLink is
    // always false on the sole page that mounts PerformancePage, so
    // positionsSymbolCol renders at 186 here too); both are pinned-left,
    // so their configured width IS their rendered pixel width (flex only
    // governs the unpinned center columns). Was 132 — operator: "make
    // symbol... column widths across all grids... consistent."
    { field: 'tradingsymbol',         headerName: 'Symbol',   width: 186, pinned: 'left', cellClass: symFill, headerClass: symFill, cellRenderer: _symWithChartRenderer },
    { field: 'last_price',            headerName: 'LTP',      width: 68, valueFormatter: numFmt, type: 'numericColumn', headerClass: numericHdr, cellClass: avgVsLtpCls },
    { field: 'day_change_percentage', headerName: 'Chg %',    width: 60, valueFormatter: pctFmtGrid, cellClass: pnlCls, type: 'numericColumn', headerClass: numericHdr },
    { field: 'quantity',              headerName: 'Qty',      width: 52, type: 'numericColumn', headerClass: numericHdr },
    { field: 'average_price',         headerName: 'Avg', width: 68, valueFormatter: numFmt, type: 'numericColumn', headerClass: numericHdr, cellClass: avgClsWithDir },
    { field: 'close_price',           headerName: 'P.Close', width: 78, valueFormatter: numFmt, type: 'numericColumn', headerClass: numericHdr },
    { field: 'day_change_val',        headerName: 'Day P&L',  width: 78, valueFormatter: aggFmtGrid, cellClass: pnlCls, type: 'numericColumn', headerClass: numericHdr },
    { field: 'pnl',                   headerName: 'P&L',      width: 78, valueFormatter: aggFmtGrid, cellClass: pnlCls, type: 'numericColumn', headerClass: numericHdr },
    { field: 'pnl_percentage',        headerName: 'P&L %',    width: 60, valueFormatter: pctFmtGrid, cellClass: pnlCls, type: 'numericColumn', headerClass: numericHdr },
    { field: 'inv_val', headerName: 'Invested', width: 88,
      valueFormatter: aggFmtGrid, type: 'numericColumn', headerClass: numericHdr },
    // Weight % = this row's cur_val / total cur_val across the visible
    // holdings filter. Computed in valueGetter so it tracks the AG Grid
    // row-filter live (per-account view stays meaningful).
    mkWeightPctCol({ RA: '', numericHdr, pctFmtGrid, getTotalCurVal: () => _holdingsTotalCurVal }),
    { field: 'cur_val',               headerName: 'Value',  width: 88, valueFormatter: aggFmtGrid, type: 'numericColumn', headerClass: numericHdr },
    // Account is the TRAILING column here (operator moved it off the
    // lead per the "action-first" ordering above). The 2026-09
    // "first-column-only decoration" rule that once reserved the
    // acctFill stripe/tint for leading Account columns only is
    // SUPERSEDED (2026-11-29, operator: "for account it is fill as well
    // as stripe. the current colored stripe on left should exist for
    // all account columns") — every Account column on this page,
    // leading or trailing, now carries the same acctFill background +
    // acctCellStyle stripe.
    // Width 65/minWidth 56 (2026-11-29 cross-grid width-consistency fix,
    // matches every other Account column on this page) — this column is
    // UNPINNED, so defaultCol's flex:1 still stretches its rendered
    // pixel width to fill leftover row space; the literal width/minWidth
    // only matter as the SSOT config value and as the flex-shrink floor.
    { field: 'account',               headerName: 'Account',  width: 65, minWidth: 56, cellClass: acctFill, headerClass: acctFill, cellRenderer: acctCellRenderer, cellStyle: acctCellStyle },
  ];

  // Positions summary — Account leads (operator: "in summary keep the
  // account number as the first column").
  // Pinned via pinColumnsThrough() — see holdingsSummaryCols' own comment above for why.
  const positionsSummaryCols = pinColumnsThrough([
    // Width 65/minWidth 56 (2026-11-29 cross-grid width-consistency fix) —
    // matches every other Account column on this page. Was 76.
    { field: 'account',               headerName: 'Account', width: 65,  minWidth: 56, cellClass: acctFill, headerClass: acctFill, cellRenderer: acctCellRenderer, cellStyle: acctCellStyle },
    { field: 'day_change_val',        headerName: 'Day P&L', width: 110, valueFormatter: aggFmtGrid, cellClass: pnlCls, type: 'numericColumn', headerClass: numericHdr },
    { field: 'day_change_percentage', headerName: 'Chg %',   width: 78,  valueFormatter: pctFmtGrid, cellClass: pnlCls, type: 'numericColumn', headerClass: numericHdr },
    { field: 'pnl',                   headerName: 'P&L',     width: 110, valueFormatter: aggFmtGrid, cellClass: pnlCls, type: 'numericColumn', headerClass: numericHdr },
  ], 'account');

  // Symbol cell renderer with inline chart-icon button. Used on both
  // Holdings and Positions symbol columns. Opens _chartModalSym; the
  // exchange is derived from the row (positions carry `exchange`;
  // holdings default to 'NSE'). Uses the DOM element pattern (same as
  // _optionsLinkRenderer) so ag-Grid can mount it cleanly.
  function _symWithChartRenderer(params) {
    const sym   = String(params.value || '');
    const exch  = String(params.data?.exchange || (params.data?.product === 'CNC' ? 'NSE' : 'NFO'));
    const wrap  = document.createElement('span');
    wrap.style.cssText = 'display:inline-flex;align-items:center;gap:0;width:100%';
    const txt = document.createElement('span');
    // Display Dhan-style hyphenated form; data-sym keeps the raw
    // Kite tradingsymbol so context-menu / chart deep-links still
    // resolve correctly.
    txt.textContent = sym === 'TOTAL' ? sym : _fmtSymCached(sym, exch);
    if (sym && sym !== 'TOTAL') {
      txt.setAttribute('data-sym',  sym);
      txt.setAttribute('data-exch', exch);
      txt.className = 'perf-sym-cell';
    }
    wrap.appendChild(txt);
    return wrap;
  }

  // Symbol column (operator trim, -5 %): 180 → 171 with options-link,
  // 160 → 152 plain. Trims the column back without sacrificing the
  // 19-char F&O ticker fit; preserves the previous two-step bump
  // (132→180 / 120→160) less the operator-requested 5 % nudge.
  // Symbol column for positions — chart button always present; options
  // deep-link appended when enableOptionsLink is true (admin dashboard).
  function _posSymRenderer(params) {
    const sym  = String(params.value || '');
    const acct = params.data?.account || '';
    const exch = String(params.data?.exchange || 'NFO');
    const span = document.createElement('span');
    span.style.cssText = 'display:inline-flex;align-items:center;gap:0;width:100%';
    const _dispTxtPos = sym === 'TOTAL' ? sym : _fmtSymCached(sym, exch);
    span.textContent = _dispTxtPos;
    if (sym && sym !== 'TOTAL') {
      // data attrs for context menu delegation
      span.setAttribute('data-sym',  sym);
      span.setAttribute('data-exch', exch);
      span.className = 'perf-sym-cell';
      // Virtual-root tooltip: show raw contract when label is abbreviated.
      if (_dispTxtPos !== sym) span.setAttribute('title', sym);
      // Options deep-link (admin dashboard only)
      if (enableOptionsLink && /(?:CE|PE|FUT)$/.test(sym)) {
        const href = `/admin/derivatives?symbol=${encodeURIComponent(sym)}&account=${encodeURIComponent(acct)}`;
        const a = document.createElement('a');
        a.href = href;
        a.className = 'perf-opts-link';
        a.textContent = '→';
        a.title = `Open ${sym} in Options`;
        a.addEventListener('click', (e) => e.stopPropagation());
        span.appendChild(a);
      }
    }
    return span;
  }

  const positionsSymbolCol = $derived(
    { field: 'tradingsymbol', headerName: 'Symbol', width: enableOptionsLink ? 205 : 186, pinned: 'left', cellClass: symFill, headerClass: symFill, cellRenderer: _posSymRenderer }
  );

  // Cluster: LTP → Prev → Avg → Day P&L → Day % → P&L → P&L %.
  // Avg slots between Prev and Day P&L (operator request — the eye
  // reads price-where-it-is then close then entry then today's P&L).
  // Δ pos + Θ/day land AFTER the cluster so the contiguous run isn't
  // broken by the position-Greeks columns. Qty remains trailing.
  // Action-first column order (matches holdingsCols).
  const positionsCols = $derived([
    // Position state column — first pinned column (38px).
    // Three states: GTT (green), Paired (cyan), Orphan (amber).
    { headerName: 'St', field: 'pair_group_key', colId: 'pos_state',
      hide: true,
      width: 38, minWidth: 38, maxWidth: 38,
      pinned: 'left', resizable: false, sortable: false, suppressMovable: true,
      headerTooltip: 'Position state: Paired (P1/P2 cyan) · Orphan (◇ amber) · GTT (green)',
      // Shared priority logic (GTT > auto-paired > orphan) lives in
      // positionStateBadge.js — converted from an independent copy
      // (2026-10-18 SSOT fix), matching pulseColumns.js's own usage.
      cellStyle: (p) => {
        const badge = positionStateBadge(p.data);
        if (badge.state == null) return {};
        /** @type {Record<string, string>} */
        const style = { background: badge.bg, color: badge.color };
        if (badge.border) style.border = badge.border;
        return style;
      },
      cellRenderer: (p) => {
        const badge = positionStateBadge(p.data);
        return badge.state == null ? '' : badge.glyph;
      },
      cellClass: 'ag-cell-pair-state',
    },
    // F&O symbols are wider than equities (e.g. NIFTY26MAY22000CE);
    // 140 when options link active (extra room for the pill), 130 otherwise.
    positionsSymbolCol,
    { field: 'last_price',           headerName: 'LTP',       width: 68, valueFormatter: numFmt, type: 'numericColumn', headerClass: numericHdr, cellClass: avgVsLtpCls },
    { field: 'day_change_percentage',headerName: 'Chg %',     width: 64, valueFormatter: pctFmtGrid, cellClass: pnlCls, type: 'numericColumn', headerClass: numericHdr },
    // Lots — option / futures positions use the contract's own lot;
    // cash equity + other non-derivative positions read 0. Shared
    // helper with Pulse + Holdings tab so every page reports the same
    // number for the same row.
    { field: 'lots', headerName: 'Lots', width: 52, type: 'numericColumn', headerClass: numericHdr, cellClass: qtyCls,
      valueGetter: (p) => lotsForRow(p.data),
      valueFormatter: ({ value }) => fmtLots(value),
      headerTooltip: 'Qty in F&O lot units. 0 for cash equity / non-derivative positions.' },
    { field: 'quantity',             headerName: 'Qty',       width: 52, type: 'numericColumn', headerClass: numericHdr, cellClass: qtyCls },
    { field: 'average_price',        headerName: 'Avg', width: 68, valueFormatter: numFmt, type: 'numericColumn', headerClass: numericHdr, cellClass: avgClsWithDir },
    { field: 'close_price',          headerName: 'P.Close', width: 78, valueFormatter: numFmt, type: 'numericColumn', headerClass: numericHdr },
    // baseDayPnlForPosition (baseline-diff formula) — must match the TOTAL
    // row below (makePositionsTotals → aggregateDayPnlForPositions) so
    // individual rows sum to the pinned TOTAL directly above/below them.
    // The pinned TOTAL row already carries its own precomputed day_change_val
    // (sum of per-row baseline diffs, not a lone-row diff) — pass it through.
    { colId: 'day_change_val',       headerName: 'Day P&L',   width: 88, valueFormatter: aggFmtGrid, cellClass: pnlCls, type: 'numericColumn', headerClass: numericHdr,
      valueGetter: (p) => (p.data?._isTotal || p.data?.tradingsymbol === 'TOTAL')
        ? p.data.day_change_val
        : baseDayPnlForPosition(p.data) },
    { field: 'pnl',                  headerName: 'P&L',       width: 88, valueFormatter: aggFmtGrid, cellClass: pnlCls, type: 'numericColumn', headerClass: numericHdr },
    { field: 'pnl_percentage',       headerName: 'P&L %',     width: 60, valueFormatter: pctFmtGrid, cellClass: pnlCls, type: 'numericColumn', headerClass: numericHdr },
    // Per-row Greeks for option positions (delta × qty, theta × qty).
    // Backend computes once per /api/positions hit using the existing
    // implied_vol bisection + analytical greeks. Non-option rows show
    // 0 (default); the formatter renders 0 as em-dash to keep cash
    // equity rows from polluting the option column.
    mkDeltaCol({ RA: pnlCls, numericHdr }),
    mkThetaCol({ RA: pnlCls, numericHdr, aggFmtGrid }),
    // Account is the TRAILING column here (matches holdingsCols above).
    // Superseded 2026-11-29 (operator: "for account it is fill as well
    // as stripe. the current colored stripe on left should exist for
    // all account columns") — see holdingsCols' matching comment above
    // for the full reasoning. Every Account column on this page now
    // carries the same acctFill background + acctCellStyle stripe.
    // Width 65/minWidth 56 (2026-11-29 cross-grid width-consistency fix,
    // matches every other Account column on this page) — unpinned, so
    // defaultCol's flex:1 still governs the rendered pixel width; see
    // holdingsCols' matching comment above.
    { field: 'account',       headerName: 'Account',   width: 65, minWidth: 56, cellClass: acctFill, headerClass: acctFill, cellRenderer: acctCellRenderer, cellStyle: acctCellStyle },
  ]);

  // Actual column order below (corrected 2026-11-30 — this comment
  // previously described a stale order that didn't match the array):
  // Net (avail_margin) → Util % → Used Margin → Cash → Avl.Margin
  // (available_funds, the SAME value as Net under a friendlier label —
  // see schemas.py: `available_funds = avail_margin`) → Avl.Cash
  // (available_cash) → Collateral. Field names match
  // backend/api/schemas.py FundsRow AFTER funds.py _COL_MAP renames the
  // raw 'avail cash' / 'util debits' broker columns to schema-friendly
  // snake_case.
  //   API field → broker source
  //   cash          ← avail opening_balance (start-of-day cash)
  //   live_cash     ← avail cash (direct funds only, NOT avail.live_balance — that field also includes collateral)
  //   avail_margin  ← net (broker's account value)
  //   used_margin   ← util debits
  //   collateral    ← avail collateral
  // Pinned via pinColumnsThrough() — see holdingsSummaryCols' own comment above for why.
  const fundsCols = pinColumnsThrough([
    // Width 65/minWidth 56 (2026-11-29 cross-grid width-consistency fix) —
    // matches every other Account column on this page. Was 76.
    { field: 'account',      headerName: 'Account',      width: 65, minWidth: 56, cellClass: acctFill, headerClass: acctFill, cellRenderer: acctCellRenderer, cellStyle: acctCellStyle },
    { field: 'avail_margin', headerName: 'Net',          flex: 1, valueFormatter: aggFmtGrid, cellClass: RA, type: 'numericColumn', headerClass: numericHdr },
    { headerName: 'Util %', flex: 1, valueFormatter: pctFmtGrid, type: 'numericColumn', headerClass: numericHdr,
      valueGetter: (p) => {
        const used  = Number(p.data?.used_margin) || 0;
        const avail = Number(p.data?.avail_margin) || 0;
        const denom = used + avail;
        return denom > 0 ? (used / denom) * 100 : null;
      } },
    { field: 'used_margin',  headerName: 'Used Margin',  flex: 1, valueFormatter: aggFmtGrid, type: 'numericColumn', headerClass: numericHdr },
    { field: 'cash',             headerName: 'Cash',            flex: 1, valueFormatter: aggFmtGrid, type: 'numericColumn', headerClass: numericHdr },
    { field: 'available_funds',  headerName: 'Avl.Margin', flex: 1, valueFormatter: aggFmtGrid, cellClass: RA, type: 'numericColumn', headerClass: numericHdr,
      headerTooltip: 'Available Margin — free margin available for new trades (broker "net")' },
    { field: 'available_cash',   headerName: 'Avl.Cash',   flex: 1, valueFormatter: aggFmtGrid, cellClass: RA, type: 'numericColumn', headerClass: numericHdr,
      headerTooltip: 'Available Cash — start-of-day cash minus long-option premiums locked in open positions' },
    { field: 'collateral',       headerName: 'Collateral',      flex: 1, valueFormatter: aggFmtGrid, type: 'numericColumn', headerClass: numericHdr },
  ], 'account');

  // Funds grid stale-account row treatment (2026-09 real-money fix —
  // NavStrip "₹0 margin for an extended period" incident). Rows carry
  // `account_stale === true` when the backend substituted that
  // account's last-known-good values (broker circuit-breaker open at
  // fetch time). Reuses the SAME `row-account-stale` visual recipe
  // (app.css) MarketPulse already applies elsewhere.
  //
  // `rowClassRules`, NOT the page's shared `getRowClass` (line ~482):
  //   1. The shared getRowClass returns '' for every funds row (it only
  //      decorates rows carrying a `product` field — positions/holdings
  //      only); funds rows would get no treatment from it at all.
  //   2. rowClassRules is what ag-Grid RE-EVALUATES on every data
  //      refresh (updateGrid()'s applyTransaction({update,...}) call on
  //      each poll) — getRowClass is only evaluated once, when a row is
  //      first rendered, so a row that recovers from stale would keep
  //      the class forever if this used getRowClass instead.
  const fundsRowClassRules = {
    'row-account-stale': (p) => p.data?.account_stale === true,
  };

  // NAV grid — per-account wealth. Rows come from `_buildNavRows()`
  // (below), fed by `GET /api/nav/by-account` → `compute_firm_nav()`
  // (backend/api/algo/nav.py).
  //
  // STALE-COMMENT CORRECTION (2026-12-04, Kite real-cash NAV fix
  // follow-up): the comment that used to live here described the
  // 2026-11-30 "v5 excludes cash" redesign. That stopped being true on
  // 2026-12-03 — see nav.py's module docstring's "Kite real-cash NAV
  // fix" section for the full defect and fix. EACH account still uses
  // ONE of TWO different formulas, surfaced per row via the "Formula"
  // column below, keyed on broker identity (not `broker_pnl_history`
  // coverage) — but BOTH formulas now reduce to the identical shape:
  //
  //   "v5"          (Kite):       NAV = NAV Cash + Positions + Holdings Value
  //   "v4_fallback" (Dhan/Groww): NAV = NAV Cash + Positions + Holdings Value
  //
  // "NAV Cash"/"Positions" (fields `nav_cash`/`nav_positions`, see
  // mkNavBreakdownCols' own doc comment) are the EXACT two terms that
  // row's own NAV was built from — `nav_cash + nav_positions +
  // holdings_mtm === nav` holds UNIVERSALLY, for every row, regardless
  // of formula. This grid's Realized P&L column (`cumulative_realized_pnl`)
  // is now PURELY INFORMATIONAL for every row — it no longer feeds NAV
  // for a "v5" row (that was the actual bug this fix corrects: the old
  // "v5" formula substituted a stale Console-synced realized-P&L figure
  // for real cash — see nav.py's docstring for the live before/after).
  //
  // `field: 'nav_cash'` below reads straight off the API's own
  // `nav_cash` key via `_buildNavRows()` (further down this file) — no
  // rename. Prior to this fix the field was aliased `net` ← API's
  // `cash` key; that alias is gone, since the Cash column's own VALUE
  // changed (see `_buildNavRows()`'s own comment for why `cash` itself
  // is no longer displayed here).
  //
  // Surfaced live on the client so the operator can see today's
  // NAV without waiting for the 16:00 IST cron.
  // Pinned via pinColumnsThrough() — see holdingsSummaryCols' own comment above for why.
  const navCols = pinColumnsThrough([
    // Width 65/minWidth 56 (2026-11-29 cross-grid width-consistency fix) —
    // matches every other Account column on this page. Was 76.
    { field: 'account',      headerName: 'Account',  width: 65, minWidth: 56, cellClass: acctFill, headerClass: acctFill, cellRenderer: acctCellRenderer, cellStyle: acctCellStyle },
    { field: 'nav_cash',     headerName: 'Cash',         flex: 1, valueFormatter: aggFmtGrid, cellClass: RA, type: 'numericColumn', headerClass: numericHdr,
      headerTooltip: 'This account\'s own NAV-driving cash term — always sums with Positions + Holdings Value to NAV. For a Kite row ("v5"): opening balance minus today\'s net option premium. For a non-Kite row ("v4_fallback"): start-of-day cash + long-option premium (same figure as before this column was renamed).' },
    ...mkNavBreakdownCols({ RA, numericHdr, aggFmtGrid }),
    // Realized P&L (2026-11-30 — previously computed by the backend
    // and silently dropped by this route/grid, see CLAUDE.md's NAV v5
    // entry). PURELY INFORMATIONAL for every row since the 2026-12-03
    // Kite real-cash NAV fix — it no longer feeds NAV for a "v5" row
    // (substituting it for real cash was the Defect-A bug that fix
    // corrects). Kept visible as a firm-wide-realized-P&L reference.
    { field: 'cumulative_realized_pnl', headerName: 'Realized P&L', flex: 1, minWidth: 68,
      valueFormatter: aggFmtGrid, cellClass: RA, type: 'numericColumn', headerClass: numericHdr,
      headerTooltip: 'Firm-wide historical realized P&L for this account (broker_pnl_history). Informational only — does not feed NAV for either formula.' },
    // Formula (2026-11-30, tooltip corrected 2026-12-04) — tells the
    // operator which of the two per-account NAV formulas produced that
    // row's number. Since the 2026-12-03 Kite real-cash NAV fix, both
    // formulas reduce to the same shape (NAV Cash + Positions +
    // Holdings Value) and differ only in how NAV Cash/Positions are
    // computed per broker — see mkNavBreakdownCols' own doc comment.
    // Short text, not a full column, so it stays legible at mobile widths.
    { field: 'nav_formula', headerName: 'Formula', width: 58, minWidth: 50,
      headerTooltip: '"v5" (Kite) and "v4_fallback" (Dhan/Groww, shown as "v4") both compute NAV = NAV Cash + Positions + Holdings Value — they differ only in how NAV Cash/Positions are derived per broker. "mixed" on TOTAL means the accounts summed use different formulas.',
      valueFormatter: (p) => p.value === 'v4_fallback' ? 'v4' : (p.value || '—') },
  ], 'account');

  function makeGrid(el, colDefs, rowData = [], onRowClick = null, extraOpts = {}) {
    if (!_createGrid) throw new Error('ag-Grid not yet loaded');
    // Computed once, shared by rowHeight AND headerHeight below (2026-10-18
    // header/row height parity fix) — see the rowHeight comment further
    // down for why this value is theme/breakpoint-dependent and
    // deliberately independent from mkBaseGridOpts' own dark-theme value.
    const _rowH = isDark ? (_isMobile ? 34 : 26) : (_isMobile ? 32 : 22);
    el.style.setProperty('--ag-row-height', `${_rowH}px`);
    // 2026-10-18 correction: the static CSS literal for --ag-header-height
    // (app.css .ag-theme-ramboq) only matches --ag-row-height at the
    // DEFAULT (desktop) breakpoint. Without also setting it here, switching
    // to mobile (_rowH=32/34) would bump the row but leave the header
    // stuck at its static 22px literal. Set both inline, from the same
    // _rowH value, so they can never diverge on any breakpoint.
    el.style.setProperty('--ag-header-height', `${_rowH}px`);
    return _createGrid(el, {
      // ag-Grid v33 changed the default theme to the Theming-API
      // (themeQuartz). Pinning to 'legacy' keeps the existing CSS-file
      // theming we've built up (ag-theme-ramboq + ag-theme-algo) so we
      // don't have to migrate the palette + density rules to the new
      // API right now.
      theme: 'legacy',
      columnDefs: colDefs,
      rowData,
      // Row identity for in-place updates — without this, ag-Grid
      // tears down every <div> row on every setGridOption('rowData')
      // call (the 30 s polls or any tab refresh would otherwise wipe
      // selection / cell focus / flash animations).
      getRowId: ({ data }) => {
        if (!data) return '';
        if (data.tradingsymbol) return `${data.tradingsymbol}|${data.account || ''}`;
        if (data.account) return String(data.account);
        return '';
      },
      defaultColDef: defaultCol,
      // Three-state sort cycle: ASC → DESC → no-sort (back to the
      // original row order). Applied at the grid level — same idiom
      // across every ag-Grid in the app.
      sortingOrder: ['asc', 'desc', null],
      // ag-Grid v33 forbids overriding built-in column types like
      // `numericColumn` (warning #34). The built-in already adds
      // `ag-right-aligned-cell` + `ag-right-aligned-header` classes
      // that our CSS picks up — no override needed.
      overlayNoRowsTemplate: '<span style="font-size: var(--fs-md);color:var(--c-muted)">—</span>',
      domLayout: 'autoHeight',
      // rowHeight must stay in sync with the theme's own --ag-row-height
      // (app.css), which ag-Grid's legacy-theme cell CSS derives its
      // line-height from for vertical centering. ag-theme-ramboq's font
      // is 0.625rem/10px — its var is 22px (the theme's original,
      // proportionate value). ag-theme-algo's row height is driven by
      // the shared `--grid-row-height` SSOT (app.css, 2026-10 Legs-grid-
      // based unification): 26px desktop / 34px mobile. A prior fix
      // (7ccb2e50) hardcoded 28px here for every theme, which happened
      // to match ag-theme-algo but silently orphaned ag-theme-ramboq's
      // 22px var, producing an oversized row with top-biased (not
      // centered) cell text. Setting the CSS var inline here — rather
      // than leaving it static in app.css — keeps JS rowHeight and the
      // var that drives centering as one source of truth, for both
      // breakpoints, without a media query.
      // ag-theme-ramboq's mobile touch-target row was 36px (df43e278);
      // operator feedback found that still slightly tall for the 10px
      // font on real phones, so it's tuned down to 32px here — still a
      // comfortable touch target, just less padding above/below the text.
      // ag-theme-algo's (admin, dark) mobile row follows the shared
      // --grid-row-height mobile value (34px) — this page's public
      // ag-theme-ramboq surface keeps its own independently-tuned 32px.
      rowHeight: _rowH,
      // headerHeight mirrors rowHeight (2026-10-18) — see algoGridUtils.js'
      // mkBaseGridOpts for the same fix applied to every MarketPulse grid.
      headerHeight: _rowH,
      getRowClass,
      pinnedBottomRowData: [],
      ...(onRowClick ? { onRowClicked: (e) => onRowClick(e.data) } : {}),
      onCellContextMenu: (ev) => {
        if (!ev.data || !ev.event) return;
        const sym  = String(ev.data.tradingsymbol || '');
        const exch = String(ev.data.exchange || (ev.data.product === 'CNC' ? 'NSE' : 'NFO'));
        if (!sym || sym === 'TOTAL') return;
        ev.event.preventDefault();
        const me = /** @type {MouseEvent} */ (ev.event);
        _openPerfCtxMenu(sym, exch, me.clientX, me.clientY);
      },
      ...extraOpts,
    });
  }

  /**
   * @param {any} grid — ag-Grid instance
   * @param {any[]} newRows — fresh rows to apply
   */
  function updateGrid(grid, newRows) {
    if (!grid) return;
    const existing = [];
    grid.forEachNode(n => existing.push(n.data));
    if (!existing.length) {
      grid.setGridOption('rowData', newRows);
      return;
    }
    const key = (r) => r.tradingsymbol ? `${r.account}|${r.tradingsymbol}` : r.account;
    const oldMap = new Map(existing.map(r => [key(r), r]));

    const update = [], add = [];
    for (const r of newRows) {
      const k = key(r);
      if (oldMap.has(k)) {
        Object.assign(oldMap.get(k), r);
        update.push(oldMap.get(k));
        oldMap.delete(k);
      } else {
        add.push(r);
      }
    }
    const remove = [...oldMap.values()];
    grid.applyTransaction({ update, add, remove });
  }

  function makeHoldingsTotals(rows) {
    if (!rows?.length) return null;
    const sum = (f) => rows.reduce((s, r) => s + (Number(r[f]) || 0), 0);
    const total_pnl        = sum('pnl');
    const total_cur_val    = sum('cur_val');
    const total_day_change = holdingsDayPnlStore.total ?? sum('day_change_val');
    // Earlier this derived total_inv_val from cur_val - pnl. That's an
    // approximation that drifts when holdings have partial intraday
    // sells (opening_quantity ≠ quantity). The HoldingRow schema carries
    // inv_val directly — just sum it.
    const total_inv_val    = sum('inv_val');
    const total_prev_val   = total_cur_val - total_day_change;
    return {
      account: '',
      tradingsymbol: 'TOTAL',
      pnl:                   total_pnl,
      pnl_percentage:        total_inv_val  ? (total_pnl        / total_inv_val  * 100) : 0,
      day_change_val:        total_day_change,
      day_change_percentage: dayChangePct(total_day_change, total_prev_val),
      quantity:              sum('quantity'),
      average_price: null,
      close_price:   null,
      inv_val:               total_inv_val,
      cur_val:               total_cur_val,
    };
  }

  function makePositionsTotals(rows) {
    if (!rows?.length) return null;
    const sum = (f) => rows.reduce((s, r) => s + (Number(r[f]) || 0), 0);
    // Aggregate denominators are absolute (qty can be ±) — short and
    // long positions both contribute to capital deployed.
    const total_pnl        = sum('pnl');
    // Use aggregateDayPnlForPositions for the new-position override: when
    // overnight_quantity=0 && day_change_val=0 && pnl≠0, the broker
    // returns 0 for dcv so we fall back to lifetime pnl. Matches
    // PositionStrip P1 and Pulse positions TOTAL row.
    const total_day_change = aggregateDayPnlForPositions(rows);
    const total_cost_basis = rows.reduce(
      (s, r) => s + Math.abs(Number(r.average_price) || 0) * Math.abs(Number(r.quantity) || 0), 0);
    // Algebraically equivalent: prev_val = cur_val − day_pnl.
    // Avoids stale BHAV-copy close_price (which lags until next-day 08:00 IST).
    const total_cur_val    = rows.reduce(
      (s, r) => s + Math.abs(Number(r.last_price) || 0) * Math.abs(Number(r.quantity) || 0), 0);
    const total_prev_val   = total_cur_val - total_day_change;
    return {
      account: '',
      tradingsymbol: 'TOTAL',
      pnl:                   total_pnl,
      pnl_percentage:        total_cost_basis ? (total_pnl        / total_cost_basis * 100) : 0,
      day_change_val:        total_day_change,
      day_change_percentage: dayChangePct(total_day_change, total_prev_val),
      unrealised:    sum('unrealised'),
      realised:      sum('realised'),
      quantity:      sum('quantity'),
      average_price: null,
      close_price:   null,
      last_price:    null,
    };
  }

  /** Predicate: row belongs to the current account selection (or all). */
  function _keepAcct(r) {
    return selectedAccounts.length === 0
      ? true
      : selectedAccounts.includes(String(r.account || ''));
  }

  /** Comparator: stable sort — zero-qty (closed) rows at the end. */
  function _closedLast(a, b) {
    const ac = (Number(a?.quantity || 0) === 0) ? 1 : 0;
    const bc = (Number(b?.quantity || 0) === 0) ? 1 : 0;
    return ac - bc;
  }

  /** Comparator: sort rows by account for cross-grid consistency. */
  const _byAcct = (a, b) => String(a.account || '').localeCompare(String(b.account || ''));

  /** Predicate: identifies TOTAL aggregate rows. */
  const _isTotalRow = (/** @type {any} */ r) =>
    r?.tradingsymbol === 'TOTAL' || r?.account === 'TOTAL';

  /**
   * Split an array into { body, total } where TOTAL rows are pinned
   * and body rows are sorted by account for cross-grid row-order parity.
   */
  function _splitByTotal(rows) {
    return {
      body:  rows.filter(r => !_isTotalRow(r)).slice().sort(_byAcct),
      total: rows.filter(_isTotalRow),
    };
  }

  /**
   * refreshCells on an ag-Grid for the three flash columns, with a
   * 400ms deferred second call so pnlClsFlash callbacks pick up the
   * new flash state both immediately and after the next tick cycle.
   */
  function _refreshFlashCells(grid) {
    if (!grid) return;
    const cols = ['last_price', 'average_price', 'day_change_val', 'pnl'];
    try { grid.refreshCells({ columns: cols, force: true }); } catch (_) {}
    setTimeout(() => {
      try { grid.refreshCells({ columns: cols, force: true }); } catch (_) {}
    }, 400);
  }

  /**
   * Seed tick-flash baseline for holdings + positions rows.
   * Wrapped in untrack() so $state writes inside flash.update() do
   * not register as reactive deps from an $effect call site.
   */
  function _seedFlash(hRows, pRows) {
    untrack(() => {
      for (const r of hRows) {
        if (r.tradingsymbol === 'TOTAL' || r.account === 'TOTAL') continue;
        const k = r.tradingsymbol ? `${r.account}|${r.tradingsymbol}` : r.account;
        if (!k) continue;
        if (r.last_price     != null) _perfFlash.update(`${k}:last_price`,    Number(r.last_price));
        if (r.average_price  != null) _perfFlash.update(`${k}:average_price`, Number(r.average_price));
        if (r.day_change_val != null) _perfFlash.update(`${k}:day_change_val`, Number(r.day_change_val));
        if (r.pnl            != null) _perfFlash.update(`${k}:pnl`,            Number(r.pnl));
      }
      for (const r of pRows) {
        if (r.tradingsymbol === 'TOTAL' || r.account === 'TOTAL') continue;
        const k = r.tradingsymbol ? `${r.account}|${r.tradingsymbol}` : r.account;
        if (!k) continue;
        if (r.last_price     != null) _perfFlash.update(`${k}:last_price`,    Number(r.last_price));
        if (r.average_price  != null) _perfFlash.update(`${k}:average_price`, Number(r.average_price));
        if (r.day_change_val != null) _perfFlash.update(`${k}:day_change_val`, Number(r.day_change_val));
        if (r.pnl            != null) _perfFlash.update(`${k}:pnl`,            Number(r.pnl));
      }
    });
  }

  /**
   * Compute NAV grid rows and TOTAL pinned row.
   * Rows come straight from the server (`rawNavByAccount`, fetched via
   * `GET /api/nav/by-account` — the SAME per-account `compute_firm_nav()`
   * computation NavCard's FIRM NAV panel and the dashboard NAV chip
   * read; see nav.py's module docstring — each account uses its own
   * "v5" or "v4_fallback" formula, not one firm-wide formula). This
   * function does NO NAV arithmetic itself — it only filters the
   * already-correct server rows by the account picker and re-sums them
   * into a TOTAL row via the pure `navTotalRow` helper.
   *
   * 2026-12-04 (Kite real-cash NAV fix follow-up): the grid's "Cash"/
   * "Positions" columns now read `nav_cash`/`nav_positions` straight
   * off the API row — no rename to `net`/`pos_m2m` needed, since those
   * ARE the API's own field names (`NavByAccountRow` in
   * backend/api/routes/nav.py). The OLD `cash`/`pos_m2m` → `net`/
   * `pos_m2m` passthrough is gone: displaying `cash`/`pos_m2m` here
   * would re-show the exact breakdown that no longer sums to `nav` for
   * a Kite ("v5") row (see nav.py's "Kite real-cash NAV fix" docstring
   * section) — `nav_cash`/`nav_positions` always do, for both formulas.
   *
   * `cumulative_realized_pnl` passes straight through (it's a plain
   * sum, same shape as the other money columns — `navTotalRow` is
   * NOT extended for it to avoid touching its widely-reused fixed
   * return shape; see the many Vitest suites keyed on its exact keys).
   * `nav_formula` does NOT pass through `navTotalRow` at all — a
   * formula tag isn't summable. The TOTAL row's own formula mirrors
   * the backend route's "mixed" logic (`backend/api/routes/nav.py`):
   * the single formula when every filtered row agrees, else "mixed".
   */
  function _buildNavRows() {
    const navAcctSet = new Set(
      accounts.filter(a => selectedAccounts.length === 0 || selectedAccounts.includes(a))
    );
    const _navRaw = rawNavByAccount.filter(r => navAcctSet.has(r.account));
    const rows = _navRaw.map(r => ({
      account: r.account, nav_cash: r.nav_cash,
      nav_positions: r.nav_positions, holdings_mtm: r.holdings_mtm, nav: r.nav,
      cumulative_realized_pnl: r.cumulative_realized_pnl ?? 0,
      nav_formula: r.nav_formula ?? '',
    }));
    const _totRaw = navTotalRow(_navRaw);
    const _realizedTotal = _navRaw.reduce((s, r) => s + (Number(r.cumulative_realized_pnl) || 0), 0);
    const _formulas = new Set(_navRaw.map(r => r.nav_formula).filter(Boolean));
    const _totalFormula = _formulas.size === 1 ? [..._formulas][0] : (_formulas.size > 1 ? 'mixed' : '');
    const total = _totRaw ? {
      account: 'TOTAL', nav_cash: _totRaw.nav_cash,
      nav_positions: _totRaw.nav_positions, holdings_mtm: _totRaw.holdings_mtm, nav: _totRaw.nav,
      cumulative_realized_pnl: _realizedTotal, nav_formula: _totalFormula,
    } : null;
    return { rows, total };
  }

  function applyAccountFilter() {
    if (!holdingsAllGrid) return;
    // ACCOUNT filter scopes every grid (detail + summary + funds). With a
    // specific account picked we drop other accounts AND the TOTAL row.
    // Symbol filter retired — CardHeader's Search control on each
    // detail grid card handles the equivalent.
    const hRows = rawHoldings.filter(_keepAcct).slice().sort(_closedLast);
    const pRows = rawPositions.filter(_keepAcct).slice().sort(_closedLast);
    // Recompute total cur_val so the Weight % column always reflects
    // the currently-filtered view (per-account picks change the base).
    _holdingsTotalCurVal = hRows.reduce(
      (s, r) => s + (Number(r.cur_val) || 0), 0);
    const hTotals = makeHoldingsTotals(hRows);
    const pTotals = makePositionsTotals(pRows);
    // Split TOTAL out of summary + funds data sets and pin to the
    // bottom — pinned-bottom rows in AG Grid are immune to sort, so
    // the TOTAL always anchors the last row regardless of which
    // column the operator clicks on.
    const hSum = _splitByTotal(rawHoldingsSummary.filter(_keepAcct));
    const pSum = _splitByTotal(rawPositionsSummary.filter(_keepAcct));
    const fSplit = _splitByTotal(rawFunds.filter(_keepAcct));
    updateGrid(holdingsSummaryGrid, hSum.body);
    _lastHoldingsSummaryTotal = hSum.total;
    _applyPinnedTotal(holdingsSummaryGrid, _lastHoldingsSummaryTotal);
    updateGrid(positionsSummaryGrid, pSum.body);
    _lastPositionsSummaryTotal = pSum.total;
    _applyPinnedTotal(positionsSummaryGrid, _lastPositionsSummaryTotal);
    // Seed tick-flash baseline before pushing to detail grids. First call
    // per key seeds baseline (no flash on mount). threshold=0.001 prevents
    // false flashes on identical values.
    _seedFlash(hRows, pRows);
    updateGrid(holdingsAllGrid, hRows);
    _lastHoldingsTotal = hTotals ? [hTotals] : [];
    _applyPinnedTotal(holdingsAllGrid, _lastHoldingsTotal);
    // refreshCells so pnlClsFlash callbacks pick up the new flash state.
    _refreshFlashCells(holdingsAllGrid);
    _capHoldingsBreakdownHeight(hRows.length);
    _enrichPositionRows(pRows);
    updateGrid(positionsAllGrid, pRows);
    _lastPositionsTotal = pTotals ? [pTotals] : [];
    _applyPinnedTotal(positionsAllGrid, _lastPositionsTotal);
    _refreshFlashCells(positionsAllGrid);
    updateGrid(fundsGrid, fSplit.body);
    fundsGrid.setGridOption('pinnedBottomRowData', fSplit.total);
    // NAV grid — per-account wealth aggregated from the same three raw arrays.
    const nav = _buildNavRows();
    if (navGrid) {
      updateGrid(navGrid, nav.rows);
      navGrid.setGridOption('pinnedBottomRowData', nav.total ? [nav.total] : []);
    }
    // Account column hides across every grid when exactly ONE account
    // is picked (no need to repeat the same account on every row).
    // Empty selection (all accounts) and multi-pick keep the column
    // visible so the operator can read which row belongs where.
    const showAcct = selectedAccounts.length !== 1;
    for (const g of [holdingsAllGrid, positionsAllGrid, fundsGrid, navGrid, holdingsSummaryGrid, positionsSummaryGrid]) {
      try { g?.setColumnsVisible?.(['account'], showAcct); } catch (_) { /* older AG API */ }
    }
  }

  function applyData(h, p, f, nb) {
    // Sleep audit Jun 2026: allSettled in loadAll can land null for
    // any of the three fetches (transient broker failure); fall back
    // to previously-stored rows rather than crashing on null.rows.
    rawHoldings         = h?.rows ?? rawHoldings ?? [];
    rawPositions        = p?.rows ?? rawPositions ?? [];
    rawHoldingsSummary  = h?.summary ?? rawHoldingsSummary ?? [];
    rawPositionsSummary = p?.summary ?? rawPositionsSummary ?? [];
    rawFunds            = f?.rows ?? rawFunds ?? [];
    // NAV grid source — server-computed per-account breakdown. Falls
    // back to the previously-fetched rows on transient failure (same
    // last-good pattern as the three fetches above).
    rawNavByAccount      = nb?.rows ?? rawNavByAccount ?? [];
    // Account picker scope includes funds-only accounts too — a Dhan
    // account holding cash with zero open positions on a given day
    // was silently disappearing from the picker (operator: "the
    // performance page is not including the other accounts like
    // algo pages"). The Funds grid was always showing those rows;
    // the picker now matches that coverage. TOTAL is filtered out
    // since it's an aggregate row, not a real account.
    const allAccts = [...new Set([
      ...rawHoldings.map(r => r.account),
      ...rawPositions.map(r => r.account),
      ...rawFunds.map(r => r.account).filter(a => a && a !== 'TOTAL'),
    ])];
    accounts = sortAccountsBy(allAccts, _perfOrderMap);
    // Symbol-list derivation + reconcileSymbols() retired alongside
    // the dropdown — CardHeader's Search control handles filtering
    // with no pre-computed picker scope.
    // Prefer the response's own `as_of` (the REAL snapshot/data
    // timestamp — non-null only when serving a persisted off-hours
    // snapshot, per PositionsResponse/HoldingsResponse's own schema
    // comment) over `refreshed_at` (merely the live-fetch timestamp,
    // which keeps advancing to "now" every poll regardless of whether
    // the underlying data is live or frozen). During market hours
    // `as_of` is null on both, so this falls through to `refreshed_at`
    // exactly as before — no change to the live-hours case, which was
    // already accurate. `as_of` is a raw ISO-8601 string (unlike
    // `refreshed_at`, which the backend pre-formats via
    // `timestamp_display()`), so it's run through the same
    // `formatDualTz()` NavCard's own "as of" line uses, for the
    // identical dual-timezone display format everywhere.
    const _snapshotAsOf = h?.as_of ?? p?.as_of ?? null;
    if (_snapshotAsOf) {
      lastRefresh = formatDualTz(new Date(_snapshotAsOf));
      _lastRefreshIsSnapshot = true;
    } else {
      lastRefresh = h?.refreshed_at ?? p?.refreshed_at ?? f?.refreshed_at ?? lastRefresh ?? '';
      _lastRefreshIsSnapshot = false;
    }
    applyAccountFilter();
  }

  $effect(() => {
    // Track account + active tab. activeTab is in here so the filter
    // re-runs on tab switch (defensive — the grids already hold the
    // right rows since applyAccountFilter runs on every data refresh).
    selectedAccounts; activeTab;
    applyAccountFilter();
  });

  async function loadAll({ fresh = false } = {}) {
    loading = true; error = '';
    try {
      // Sleep audit Jun 2026: Promise.all → Promise.allSettled so a
      // single hung sub-fetch (holdings, positions, or funds) can't
      // strand the RefreshButton spinner. Each result is independently
      // checked below; partial data is better than no data.
      const results = await Promise.allSettled([
        fetchHoldings({ fresh }),
        fetchPositions({ fresh }),
        fetchFunds({ fresh }),
        fetchNavByAccount(),
      ]);
      const h = results[0].status === 'fulfilled' ? results[0].value : null;
      const p = results[1].status === 'fulfilled' ? results[1].value : null;
      const f = results[2].status === 'fulfilled' ? results[2].value : null;
      const nb = results[3].status === 'fulfilled' ? results[3].value : null;
      const hFulfilled = results[0].status === 'fulfilled';
      const pFulfilled = results[1].status === 'fulfilled';
      const fFulfilled = results[2].status === 'fulfilled';
      // If ALL three failed, surface a single banner error so the
      // operator knows the page is dark; otherwise carry on with
      // whichever subset succeeded.
      if (!hFulfilled && !pFulfilled && !fFulfilled) {
        const firstErr = results.find(r => r.status === 'rejected');
        // @ts-ignore — guarded by find above
        throw firstErr?.reason ?? new Error('fetch failed');
      }
      // Feed the module-level singletons so PositionStrip / NavCard / dashboard
      // benefit from this fetch without re-hitting the broker.
      //
      // Real-money fix (2026-09, A3 fix #4): only ingest a slice whose
      // promise actually FULFILLED. The prior code did `p?.rows ?? []`
      // unconditionally and called positionsStore.set(_p_rows) even when
      // the positions fetch REJECTED (holdings/funds still succeeded) —
      // writing `[]` straight into the shared singleton (and its
      // localStorage mirror) and corrupting NavStrip/the Payoff chart on
      // every other route until the next successful poll. A rejected
      // slice's store is now left completely untouched.
      //
      // ingest() (not set()) runs the SAME parse()+meta()+degraded-guard
      // pipeline the book-poller's own load() uses — it re-derives `.rows`,
      // publishes to symbolStore, filters funds' TOTAL row, and stamps
      // holdingsStore's as_of snapshot marker, so this direct /performance
      // landing path stays in lockstep with every other entry point
      // instead of duplicating (and risking drifting from) that logic here.
      if (hFulfilled) holdingsStore.ingest(h);
      if (pFulfilled) positionsStore.ingest(p);
      if (fFulfilled) fundsStore.ingest(f);
      // 2026-12-01 — also feed `pulseHoldingsStore` (the `md.pulse.holdings`
      // key `portfolioAggregates`'s Unrealized/NavStrip-H-pill figures read
      // from), using the SAME already-fetched `h` response — no second
      // network round-trip. `/performance` is a public page outside the algo
      // layout, so nothing else here would ever otherwise feed this store,
      // leaving Unrealized's holdings leg permanently null.
      if (hFulfilled) pulseHoldingsStore.ingest(h);
      applyData(h, p, f, nb);
    } catch (e) {
      error = e.message || 'Failed to load data';
    } finally { loading = false; }
  }

  let unsub;
  /** Teardown for the auth-gated fill-watch backstop poller — see its
   *  setup at the end of onMount below. */
  let _fillWatchTeardown;

  onMount(async () => {
    // Dynamic import — keeps AllCommunityModule (~200KB gzip) out of the
    // initial bundle so public /performance visitors don't pay the cost.
    const { createGrid, ModuleRegistry, AllCommunityModule } =
      await import('ag-grid-community');
    ModuleRegistry.registerModules([AllCommunityModule]);
    _createGrid = createGrid;
    _agGridReady = true;
    // Wait for Svelte to paint the grid container divs before calling
    // createGrid on them (they are always in the DOM — no {#if} wrapper
    // needed — but _agGridReady triggers the loading-placeholder swap).
    await tick();

    holdingsSummaryGrid  = makeGrid(holdingsSummaryEl,  holdingsSummaryCols, [], null, {
      // Same bypass fix as holdingsAllGrid/positionsAllGrid below — the
      // Summary grids' own TOTAL row previously had no onFilterChanged
      // re-apply at all (audit 2026-11-29).
      onFilterChanged: () => _applyPinnedTotal(holdingsSummaryGrid, _lastHoldingsSummaryTotal),
    });
    holdingsAllGrid      = makeGrid(holdingsAllEl,      holdingsCols, [], (r) => openOrderTicket(r, 'holdings'), {
      // Pinned TOTAL row bypass fix — re-apply on every filter change
      // (quick filter via the header symbol search, or a column/floating
      // filter), not just on the next data poll.
      onFilterChanged: () => {
        _applyPinnedTotal(holdingsAllGrid, _lastHoldingsTotal);
        // A quick/column filter can narrow the displayed row count below
        // (or back above) the cap independently of the next data poll —
        // re-derive the layout from what's actually displayed right now.
        _capHoldingsBreakdownHeight(holdingsAllGrid.getDisplayedRowCount());
      },
    });
    positionsSummaryGrid = makeGrid(positionsSummaryEl, positionsSummaryCols, [], null, {
      onFilterChanged: () => _applyPinnedTotal(positionsSummaryGrid, _lastPositionsSummaryTotal),
    });
    positionsAllGrid     = makeGrid(positionsAllEl,     positionsCols, [], (r) => openOrderTicket(r, 'positions'), {
      // 2026-10-17 fix (found via self-audit while fixing the same bug
      // class in MarketPulse — see `_pairGroupPostSort`): used to call
      // `pairGroupSort(params.nodes)` BEFORE `postSortGroups2Level`,
      // which scrambled row order by `${account}|${pair_group_key}`
      // with no regard for `underlying`, so `postSortGroups2Level`'s
      // own block-anchor computation (`nodes.indexOf(...)`) read an
      // already-corrupted order — an underlying could jump ahead purely
      // because its account/pair key sorted alphabetically earlier
      // (same symptom as the MarketPulse "gold should be first" bug).
      // `postSortGroups2Level`'s own intra-block sort (FUT/EQ → CE → PE,
      // then expiry/strike) fully overwrites whatever intra-block order
      // `pairGroupSort` produced anyway, so the call achieved nothing
      // but the corruption — dropped entirely, not reordered.
      postSortRows: (params) => { postSortGroups2Level(params); },
      onFilterChanged: () => _applyPinnedTotal(positionsAllGrid, _lastPositionsTotal),
    });
    fundsGrid            = makeGrid(fundsEl,             fundsCols, [], null, { rowClassRules: fundsRowClassRules });
    navGrid              = makeGrid(navEl,               navCols);

    // Stale-while-revalidate: paint the grids from the module-level store
    // cache (three-tier: memory → localStorage → broker). The stores init
    // from localStorage synchronously at module-eval time so the grids
    // populate before the broker fetch lands. applyData expects the full
    // API shape ({rows, summary, refreshed_at}); wrap the store arrays back
    // into that shape so the grid renderers work correctly.
    {
      const hp = holdingsStore.value;
      const pp = positionsStore.value;
      const fp = fundsStore.value;
      if (hp?.length || pp?.length || fp?.length) {
        applyData(
          { rows: hp ?? [], summary: [] },
          { rows: pp ?? [], summary: [] },
          { rows: fp ?? [] },
        );
      }
    }

    await loadAll();
    // Kicks off the historical Realized fetch once on mount (fire-and-forget
    // — not awaited, this page's own grids don't depend on it). Unrealized
    // itself no longer depends on this page's `loadAll()` timing at all —
    // it's a live read from the shared `portfolioAggregates` store (see
    // `_realizedTotal`'s own comment above).
    _loadRealizedSinceInception();

    unsub = createPerformanceSocket((msg) => {
      // A performance-socket event (e.g. a fill postback) is always a
      // genuinely live occurrence happening right now — never a
      // snapshot read — so this always wins over whatever `as_of`
      // state the last poll left behind.
      lastRefresh = msg.refreshed_at ?? lastRefresh;
      _lastRefreshIsSnapshot = false;
      if (msg.event === 'position_filled') {
        // Kite postback says an order JUST filled — patch the local
        // positions table in place so the operator sees the new qty
        // within a frame, not on the next 5-min performance poll.
        // We also kick off a fresh fetch behind it so the canonical
        // row replaces our optimistic patch within ~500 ms. The patch
        // is additive; if the fetch reveals different numbers (Kite
        // split the fill, partial, etc.) the fresh row overwrites.
        _applyFillDelta(msg);
        _flashFillToast(msg);
        // Insert provisional row in the shared store so other surfaces
        // (MarketPulse, PositionStrip) react immediately.
        applyFill(msg);
        // 60 s safety — drop the provisional row if positions_refreshed
        // never arrives.
        setTimeout(() => clearFill(msg), 60_000);
        loadAll({ fresh: true });
      } else if (msg.event === 'positions_refreshed') {
        // Broker book is fully up to date — clear all provisional rows
        // (positions_refreshed has no per-symbol payload).
        clearAllProvisional();
        // fresh=true: bypass the backend's 30s route-level TTL cache so
        // this reload doesn't land on the same stale cached frame — a
        // plain loadAll() threads fresh=false through to fetchHoldings/
        // fetchPositions/fetchFunds (see loadAll's signature above).
        loadAll({ fresh: true });
      } else {
        loadAll();
      }
    });

    // Tick-bus subscription — drives _perfLtpFlashUp/Down from real SSE ticks
    // (sub-250ms per sym) instead of the 30 s poll-diffed _perfFlash.
    // Per-sym clearance timers prevent one symbol's 300ms window wiping another.
    _perfTickUnsub = tickBus.subscribe(({ sym, dir, pct }) => {
      const isPos  = (rawPositions  ?? []).some(r => (r.tradingsymbol ?? '').toUpperCase() === sym);
      const isHold = (rawHoldings   ?? []).some(r => (r.tradingsymbol ?? '').toUpperCase() === sym);
      if (!isPos && !isHold) return;
      // Record magnitude for tiered text-color flash in avgVsLtpCls.
      _perfLtpFlashPctMap.set(sym, pct);
      if (dir === 'up') {
        _perfLtpFlashUp   = new Set([..._perfLtpFlashUp, sym]);
        _perfLtpFlashDown = new Set([..._perfLtpFlashDown].filter(s => s !== sym));
      } else if (dir === 'down') {
        _perfLtpFlashDown = new Set([..._perfLtpFlashDown, sym]);
        _perfLtpFlashUp   = new Set([..._perfLtpFlashUp].filter(s => s !== sym));
      }
      // Re-arm clearance timer for this sym.
      const existing = _perfLtpTimers.get(sym);
      if (existing) clearTimeout(existing);
      _perfLtpTimers.set(sym, setTimeout(() => {
        _perfLtpTimers.delete(sym);
        _perfLtpFlashPctMap.delete(sym);
        _perfLtpFlashUp   = new Set([..._perfLtpFlashUp].filter(s => s !== sym));
        _perfLtpFlashDown = new Set([..._perfLtpFlashDown].filter(s => s !== sym));
        try { positionsAllGrid?.refreshCells({ columns: ['last_price', 'day_change_val', 'pnl'], force: true }); } catch (_) {}
        try { holdingsAllGrid?.refreshCells({ columns: ['last_price', 'day_change_val', 'pnl'], force: true }); } catch (_) {}
      }, 300));
      // Trigger cell repaint immediately so the flash class appears without waiting.
      try { positionsAllGrid?.refreshCells({ columns: ['last_price', 'day_change_val', 'pnl'], force: true }); } catch (_) {}
      try { holdingsAllGrid?.refreshCells({ columns: ['last_price', 'day_change_val', 'pnl'], force: true }); } catch (_) {}
    });

    // Fill-watch backstop (2026-10-02) — the WS subscription above
    // (`createPerformanceSocket`) and the `$bookChanged` effect below are
    // the primary refresh paths, but three channels never broadcast a WS
    // event at all: the broker-order-book TTL cache read, the 5-min
    // `_task_performance` watchdog cycle, and admin reconcile sweeps (see
    // orderFillPoller.js header). If WS drops and none of those happen to
    // coincide with an operator action, this page has no fallback.
    // Reuses the SAME layout-resident backstop function + settings-driven
    // cadence every (algo) page gets (`polling.slow_ms`, default 60s —
    // see (algo)/+layout.svelte) rather than inventing a second one.
    //
    // Gated on authStore INSIDE the callback (same pattern as
    // startBrokerHealthPoller in stores.js) rather than skipped at setup
    // time — /performance is a PUBLIC page; `pollOrderFillWatch()` hits
    // admin-guarded endpoints that would just 401 silently for an
    // anonymous visitor (wasted backend load, zero benefit — they can't
    // act on data anyway, WS is their only update path). Gating inside
    // the callback (not at setup) also means a mid-session login starts
    // the backstop immediately on the next tick, no page reload needed.
    const _fwPoll = () => { if (authStore.getToken()) pollOrderFillWatch(); };
    _fwPoll();
    _fillWatchTeardown = visibleInterval(_fwPoll, getFillWatchIntervalMs());
  });

  // book_changed bus — also covers cancel / reject paths where
  // `position_filled` doesn't fire. Same single-iteration settle
  // contract as the other surfaces. Debounced 200ms upstream.
  let _perfBookCounter = 0;
  $effect(() => {
    const n = $bookChanged;
    if (n <= _perfBookCounter) return;
    _perfBookCounter = n;
    try { loadAll({ fresh: true }); } catch (_) { /* unmounted */ }
  });

  /** Optimistic position patch from a Kite postback `position_filled`
   *  message. msg = {event, account (masked), exchange, tradingsymbol,
   *  qty (signed), fill_price, ts, order_id}. We mutate rawPositions
   *  in place so any reactive derivations (filter, grid feed) pick the
   *  change up immediately; loadAll() runs in parallel to reconcile. */
  function _applyFillDelta(msg) {
    if (!msg || typeof msg.qty !== 'number' || !msg.tradingsymbol) return;
    const acct = msg.account || '';
    const sym  = msg.tradingsymbol;
    const exch = msg.exchange || '';
    const idx = rawPositions.findIndex(r =>
      r.tradingsymbol === sym &&
      r.account       === acct &&
      (!exch || r.exchange === exch));
    if (idx >= 0) {
      // Existing row — apply delta to a copy so Svelte sees the
      // reference change.
      const next = { ...rawPositions[idx] };
      next.quantity   = Number(next.quantity || 0) + Number(msg.qty);
      next.last_price = Number(msg.fill_price) || next.last_price;
      // Mark the row so the grid can flash it briefly.
      next._just_filled = msg.ts || Date.now();
      const copy = rawPositions.slice();
      copy[idx] = next;
      rawPositions = copy;
    }
    // No `else` add-new branch — letting the in-flight loadAll() fetch
    // populate brand-new positions avoids inventing fields (avg_price,
    // close_price, pnl) we can't honestly compute from a fill alone.
    applyAccountFilter();
  }

  /** Brief fill confirmation via the shared toastStore (success kind —
   *  3 s auto-dismiss, checkmark icon built in). Multiple concurrent
   *  fills collapse into the most recent message — operator doesn't
   *  care about old fills — by dismissing the previous toast (if still
   *  showing) before pushing the new one. */
  /** @type {number | null} */
  let _lastFillToastId = null;
  function _flashFillToast(msg) {
    const side  = (Number(msg.qty) > 0) ? 'BUY' : 'SELL';
    const qty   = Math.abs(Number(msg.qty));
    const sym   = msg.tradingsymbol;
    const price = Number(msg.fill_price);
    const text = `Filled: ${side} ${qty} ${sym}` +
      (price > 0 ? ` @₹${priceFmt(price)}` : '');
    if (_lastFillToastId != null) toast.dismiss(_lastFillToastId);
    _lastFillToastId = toast.success(text);
  }

  onDestroy(() => {
    _unsubPerfOrder();
    unsub?.();
    _fillWatchTeardown?.();
    _perfTickUnsub?.();
    _perfLtpTimers.forEach(t => clearTimeout(t));
    _perfLtpTimers.clear();
    _perfFlash.dispose();
    [fundsGrid, navGrid, holdingsSummaryGrid, holdingsAllGrid,
     positionsSummaryGrid, positionsAllGrid, histPnlGrid]
      .forEach(g => g?.destroy());
  });

  // ── "Historical Performance" container ───────────────────────────────
  //
  // 2026-11-29 (operator correction) — this container now follows the
  // EXACT same visibility rule as every other grid on this page
  // (positionsAllGrid / holdingsAllGrid: "always in the DOM — no {#if}
  // wrapper", gated on nothing but their own mount). It previously also
  // required `hasCap('view_audit', ...)` against the rbac.js singleton
  // stores (`$userCaps`/`$userRole`), which are populated ONLY by
  // bootstrapRBAC() — and that runs only inside the authenticated
  // (algo) admin shell's layout, never on this public layout. The
  // practical effect: the container never rendered on a direct/fresh
  // load of /performance, even for a genuinely logged-in admin — only
  // a same-tab client-side navigation FROM the (algo) shell (where the
  // singleton stores were already warm) ever showed it. That mismatch
  // is now fixed by removing the cap/role dependency entirely.
  //
  // Masking is unaffected by this change and still correct: the grid's
  // Account column already reuses this page's own shared `acctFill` /
  // `acctCellRenderer` / `acctCellStyle`, driven by the SAME `maskAccounts`
  // derived (line ~177, `$authStore.user?.role`-based) every other grid
  // on this page uses — so an anonymous/demo viewer sees masked codes
  // and an admin/designated viewer sees unmasked ones, identically to
  // Breakdown/Summary.
  const _canViewHistoricalPnl = $derived(showHistoricalPnl);

  // Account filter — UNIFIED with the page-level `selectedAccounts`
  // (the same AccountMultiSelect bound at the head of the timestamp
  // row, already scoping Funds/NAV/Positions/Holdings below). This
  // container used to carry its own independent Account multiselect;
  // removed so there is exactly one account picker on the page, per
  // the operator's "don't build a second, parallel account-selection
  // UI when one already exists" instruction.
  //
  // 2026-11-29 — the Month multiselect is ALSO removed (operator,
  // verbatim: "the historical performance, does not need monthly
  // dropdown. you can remove it."). The container now renders a flat
  // Account×Month row list with every month the backend has for the
  // current account filter — `_histMonths`/the `months=` query param/
  // the pivot-shaped `buildPivotRows()` are all gone with it.
  //
  // Last successful response — kept on a fetch failure so a transient
  // network blip never blanks an already-rendered table (see the
  // Staleness indicator freeze rule — same convention, different
  // surface). `null` until the first fetch resolves.
  let _histResponse = $state(/** @type {unknown} */ (null));
  let _histLoading  = $state(false);
  // True only while the MOST RECENT fetch attempt has failed and there
  // is no last-good response to fall back to — distinct from "genuinely
  // no rows for this filter" so the empty state never tells the
  // operator "no data" when the real answer is "couldn't load". Cleared
  // on every successful response, including a later retry.
  let _histFailed   = $state(false);
  let _fsHistPnl    = $state(false);
  let _histSearch   = $state('');
  // Request-generation guard — a slower, now-superseded fetch (e.g. the
  // operator picked a different account before the first request
  // resolved) must never clobber a newer response.
  let _histReqGen = 0;

  const _histNorm = $derived(normalizePnlByAccountMonthResponse(_histResponse));
  const _histRows = $derived(buildFlatRows(_histNorm));
  const _histTotalsRow = $derived(buildTotalsRow(_histRows));

  // 2026-11-29 (operator: "divide [cumulative] into realized and
  // unrealized gains. realized gains can is historical gains from
  // historical performance") — a SEPARATE, always-unfiltered fetch of
  // the exact same endpoint, deliberately independent of
  // `_loadHistoricalPnl()` above (which passes `accounts: selectedAccounts`
  // and would shrink `grand_net_total` to just the filtered account(s)).
  // FIRM NAV's own Realized/Unrealized split must stay firm-wide,
  // matching FIRM NAV itself, which is never scoped by the grid's
  // account-filter picker. `null` until the first fetch resolves or on
  // any failure — never a fabricated 0 for "genuinely unknown" (same
  // missing-vs-zero convention this codebase uses everywhere else).
  let _realizedSinceInception = $state(/** @type {number|null} */ (null));
  // 2026-12-01 (NavCard breakdown-popup feature) — the per-account NET
  // breakdown behind `_realizedSinceInception` itself
  // (`net_account_totals`, same unfiltered fetch below), passed straight
  // through to NavCard's Realized-breakdown popup. `{}` default (never
  // null) so a cold/failed fetch degrades to "no rows yet", never throws.
  let _realizedNetAccountTotals = $state(/** @type {Record<string, number>} */ ({}));

  async function _loadRealizedSinceInception() {
    try {
      const resp = await fetchHistoryPnlByAccountMonth({});
      const norm = normalizePnlByAccountMonthResponse(resp);
      _realizedSinceInception = norm.grand_net_total;
      _realizedNetAccountTotals = norm.net_account_totals;
    } catch (_e) {
      // Keep the last good value — a transient failure must not blank
      // an already-shown figure (Staleness indicator freeze rule).
    }
  }

  // 2026-12-01 (operator: "the values should come from store to keep
  // them in sync as much as possible" + "make sure the numbers are
  // consistent across the surfaces including navstrip, dashboard,
  // pulse, etc") — Unrealized and "today's closed positions' realised
  // P&L" now live in the SHARED `portfolioAggregates` store
  // (`$lib/data/portfolioStore.svelte.js`), not computed locally from
  // this page's own `rawPositions`/`rawHoldings`. Any other surface
  // reading the same two getters can never silently drift from this
  // page's own numbers — see that file's own comment on both getters
  // for the full rationale (today's-close sync-lag bridge, the
  // accepted overlap tradeoff, and why `positionUnrealizedOnly()` is
  // used rather than a position's raw `pnl`).
  const _realizedTotal = $derived(
    _realizedSinceInception == null
      ? null
      : _realizedSinceInception + portfolioAggregates.todaysClosedRealized
  );

  async function _loadHistoricalPnl() {
    const gen = ++_histReqGen;
    _histLoading = true;
    try {
      const params = buildPnlByAccountMonthParams({ accounts: selectedAccounts });
      const resp = await fetchHistoryPnlByAccountMonth(params);
      if (gen !== _histReqGen) return; // superseded by a newer filter change
      _histResponse = resp;
      _histFailed = false;
    } catch (e) {
      if (gen !== _histReqGen) return;
      // Keep the last good _histResponse untouched — never blank an
      // already-rendered table on a transient failure. Only flag
      // "failed" when there's no prior data to fall back to, so the
      // empty state can distinguish "couldn't load" from "genuinely
      // no rows for this filter".
      if (_histResponse == null) _histFailed = true;
      toast.error('Historical P&L: load failed');
    } finally {
      if (gen === _histReqGen) _histLoading = false;
    }
  }

  // Re-fetch whenever the container becomes visible, or the shared
  // account filter changes. There is no month filter any more — the
  // server always returns every month it has for the current account
  // set.
  $effect(() => {
    if (!_canViewHistoricalPnl) return;
    // Referenced for its reactive dependency — re-run on any change.
    selectedAccounts;
    _loadHistoricalPnl();
  });

  // ── ag-Grid rendering — "look like the Breakdown grid" ───────────────
  // Operator: "make historical performance container to look like
  // breakdown container. the grid to look breakdown grid for cell
  // decoration, borders, alignment, total row decoration. reuse the
  // code." The reference is THIS page's own "Breakdown" cards
  // (positionsAllGrid / holdingsAllGrid, `title="Breakdown"` above) —
  // same cream `ag-theme-ramboq` theme, same CardHeader shell, already
  // on this exact page. Rather than imitate their look with new CSS,
  // this grid is built with the SAME `makeGrid()` factory, the SAME
  // `ag-theme-quartz {theme}` class, and the SAME `pnlCls`/`numericHdr`/
  // `RA`/`defaultCol` helpers those grids use — so the outer border,
  // navy header, cell dividers, zebra striping, and totals-row
  // decoration all come from the one shared `.ag-theme-ramboq` CSS
  // block (app.css) instead of a second, duplicated copy of it.
  //
  // One deliberate deviation from byte-for-byte parity: value cells use
  // `agAggFmt` (renders `null` as '—'), not this page's own local
  // `aggFmtGrid` (renders `null` as '', which the Breakdown grids use
  // for their own numeric columns). historicalPnlByMonth.js's own
  // contract requires an absent (account, month) cell to render as '—',
  // never blank or '0' — a backfill is actively filling historical
  // gaps, and either alternative would misread as "confirmed data".
  // Both declared $state — this section is mounted behind
  // `{#if _canViewHistoricalPnl}`, and grid creation happens lazily in
  // a reactive $effect (not synchronously in onMount, the way the
  // always-mounted Breakdown grids above are created). A plain `let`
  // here (NavBreakdown.svelte's `_pGrid`/etc. convention) only keeps
  // working there because a continuous external store poll happens to
  // re-trigger its row-update effects regardless of creation timing —
  // this container has no such poll (one-shot fetch per filter
  // change), so without `$state` a fetch that resolves before the
  // lazy ag-Grid module import finishes would populate `_histGridRows`
  // while nothing is listening, and the grid would never receive it.
  // `histPnlEl` mirrors NavBreakdown's own `$state(null)` element refs
  // (`_pEl`/`_mEl`/…) for the identical reason: `bind:this` must be
  // reactive for the creation effect below to notice the element.
  /** @type {HTMLElement|null} */
  let histPnlEl = $state(null);
  /** @type {import('ag-grid-community').GridApi|null} */
  let histPnlGrid = $state.raw(null);

  /** Header labels for the 6 segment Gross/Net columns + the combined
   *  Total column — 2026-11-29 flat-table redesign (operator, verbatim:
   *  "account, month, gross commodity, net commodity, gross f&o, net
   *  f&o, gross equity, net equity, total columns with values"). "F&O"
   *  is this app's existing 'derivatives' segment under its operator-
   *  facing name; `HIST_PNL_SEGMENTS` (historicalPnlByMonth.js) stays
   *  the shared SSOT for the segment key order. */
  const _HIST_SEG_HEADER = {
    commodities: { gross: 'Gross Commodity', net: 'Net Commodity' },
    derivatives: { gross: 'Gross F&O',       net: 'Net F&O' },
    equity:      { gross: 'Gross Equity',    net: 'Net Equity' },
  };

  /** One numeric leaf column — shared by every segment Gross/Net column
   *  AND the combined Total column. `colId` (not `field`) +
   *  `valueGetter` deliberately, NOT `field` — matches this page's own
   *  Breakdown-grid numeric-column convention; `agAggFmt` (null → '—')
   *  is shared with those grids too (see the module-level comment
   *  above this container's imports). */
  function _histLeafCol(colId, headerName) {
    return {
      colId, headerName, flex: 1, minWidth: 96,
      type: 'numericColumn', headerClass: numericHdr,
      cellClass: pnlCls, valueGetter: (p) => p.data?.[colId] ?? null,
      valueFormatter: agAggFmt,
    };
  }

  /** Flat column list: Account, Month, then each segment's Gross/Net
   *  pair in HIST_PNL_SEGMENTS order, then the combined Total. Account
   *  reuses the page's OWN `acctFill`/`acctCellRenderer`/`acctCellStyle`
   *  — the exact convention the Breakdown grids' own Account column uses
   *  (per-account colour stripe + the backend's already-masked value
   *  passed through unchanged) — never a second, bespoke masking
   *  mechanism for this one grid. */
  // Pinned via pinColumnsThrough() — see holdingsSummaryCols' own
  // comment above for why. Using the helper also sidesteps the
  // TypeScript literal-widening issue a raw `pinned: 'left'` hit here
  // directly (this array mixes several distinct column-def shapes via
  // the HIST_PNL_SEGMENTS.flatMap spread below, and TS widened the lone
  // `pinned` field's string literal to `string` when inferring the
  // resulting union type) — the helper's own return type already
  // carries the correct `'left'` literal, so the caller needs no cast.
  // 2026-11-29 (operator: "for historical performance make sure account and
  // month are pinned have similar background. reduce the two columns by
  // 40%.") — both pinned via `pinColumnsThrough(..., 'month')` (pins every
  // column up to and including Month). Widths were 60% of the prior
  // 84/72 and 92 values.
  //
  // 2026-11-29 (later, same day — operator follow-up): "increase account
  // and month columns width by 30% and have same background color as
  // position breakdown symbol." Widths bumped +30% off THIS fix's own
  // 50/43 and 55/55 values (-> 65/56 and 72/72). Background changed from
  // `acctFill`/the bare `'ag-col-fill'` base to `symFill` — the exact
  // class the Positions/Holdings Breakdown grids' own pinned Symbol
  // column uses (`ag-col-fill ag-col-sym`), so all three pinned-left
  // identity columns across this page's grids share one background.
  // Account keeps `cellRenderer`/`cellStyle` (the per-account colour-
  // stripe renderer) — this change is background-color-only, not a
  // removal of that rendering.
  const _histColDefs = $derived.by(() => pinColumnsThrough([
    {
      // 2026-11-29 (operator: "there are two vertical borders or lines
      // between account and month... remove both", then "keep similar
      // color format for account [as] in other grids") — `symFill`
      // ('ag-col-fill ag-col-sym') was wrong here: `ag-col-sym` exists
      // ONLY to paint a left+right direction-tinted border on real Symbol
      // columns (app.css's `.ag-theme-ramboq .ag-col-sym` box-shadow
      // rules) — with BOTH Account and Month carrying it, each painted
      // its own border, producing two adjacent lines at the seam. The
      // fix restores `ag-col-acct` (NOT `ag-col-sym`) — this file's own
      // scoped `:global(.ag-col-acct)` rule (~line 2695) paints a SINGLE
      // 3px left border from `--acct-stripe` (set by `acctCellStyle`
      // below), the same per-account colour-identity stripe every other
      // grid on this page (NAV/Funds/Summary/Breakdown) already shows —
      // one border, not a pair, so Month (plain `ag-col-fill`, no
      // border) stays unaffected.
      field: 'account', headerName: 'Account', width: 65, minWidth: 56,
      cellClass: acctFill, headerClass: acctFill,
      cellRenderer: acctCellRenderer, cellStyle: acctCellStyle,
    },
    {
      // 2026-12-03 — the current calendar month's row (buildFlatRows'
      // own `isMtd` flag) relabels to "MTD" here at render time only;
      // `value` (the raw 'YYYY-MM' key) is untouched, so sort/CSV/row-id
      // all keep working off the real month. TOTAL's pinned row has no
      // `isMtd` field, so `data?.isMtd` is undefined → falls through to
      // `formatMonthLabel('')` → ''.
      field: 'month', headerName: 'Month', width: 72, minWidth: 72,
      cellClass: 'ag-col-fill', headerClass: 'ag-col-fill',
      valueFormatter: ({ value, data }) => (data?.isMtd ? 'MTD' : formatMonthLabel(value)),
    },
    ...HIST_PNL_SEGMENTS.flatMap((seg) => [
      _histLeafCol(`${seg}_gross`, _HIST_SEG_HEADER[seg].gross),
      _histLeafCol(`${seg}_net`,   _HIST_SEG_HEADER[seg].net),
    ]),
    _histLeafCol('total', 'Total'),
  ], 'month'));

  /** One pinned grand-Total row — see `buildTotalsRow()`'s own
   *  docstring (historicalPnlByMonth.js) for the Gross "include what's
   *  there" / Net "all-or-nothing per segment" summing rule. Shares the
   *  page's own `getRowClass` (below, reused unchanged) for the bold/
   *  uppercase/champagne-on-navy `.totals-row` decoration, since that
   *  function already keys off `d.account === 'TOTAL'`. */
  const _histPinnedRows = $derived([_histTotalsRow]);

  /** This grid's own `getRowClass` override (2026-12-03, MTD row) — the
   *  shared page-level `getRowClass` (used by the Breakdown/Summary
   *  grids) stays untouched; it has no `isMtd` field to read and its
   *  pos-long/pos-short branch never applies here regardless. Appends
   *  'hist-mtd-row' (CSS below) for the current month's row, a lighter
   *  italic touch, deliberately NOT the bold/uppercase totals-row
   *  treatment — "still accumulating", not "final". */
  const _histGetRowClass = (params) => {
    const base = getRowClass(params);
    return params.data?.isMtd ? `${base} hist-mtd-row`.trim() : base;
  };

  /** Lazy grid lifecycle — mirrors the `_pGrid`/`_mGrid`/… pattern in
   *  NavBreakdown.svelte: create once the element is bound, destroy +
   *  null the handle if the element goes away (e.g. `_canViewHistoricalPnl`
   *  flips false and the `{#if}` around the whole section unmounts),
   *  so a later remount creates a fresh grid instead of reusing a
   *  stale/destroyed handle. */
  $effect(() => {
    if (!_agGridReady || !histPnlEl) {
      if (histPnlGrid) { try { histPnlGrid.destroy(); } catch (_) {} histPnlGrid = null; }
      return;
    }
    if (histPnlGrid) return;
    histPnlGrid = makeGrid(histPnlEl, _histColDefs, [], null, {
      // See `_histGetRowClass` above — adds the MTD-row class on top of
      // the shared page-level `getRowClass`.
      getRowClass: _histGetRowClass,
      // `makeGrid()`'s own default `getRowId` keys on `tradingsymbol`,
      // which this grid's rows don't carry. `account` alone would
      // collide across a multi-month account (every row for the same
      // account would share one id) — `${account}|${month}` is unique
      // per row, and the pinned Total row (`account:'TOTAL', month:''`)
      // gets its own distinct id too.
      getRowId: ({ data }) => `${data?.account ?? ''}|${data?.month ?? ''}`,
      // 9 flat columns at their own minWidth already exceed a 360px
      // mobile viewport (confirmed live against a real dev server —
      // without this, ag-Grid's default horizontal column
      // virtualisation leaves a far-right cell (e.g. Total) with no
      // DOM node at all until scrolled into view). This grid's column
      // COUNT is fixed and small, so disabling virtualisation costs
      // nothing and lets Search/CSV-export/accessibility tooling (and
      // this file's own Playwright spec) see every cell regardless of
      // scroll position.
      suppressColumnVirtualisation: true,
      // Same pinned-TOTAL-row bypass fix as the Breakdown grids above
      // (audit 2026-11-29) — this grid's own Search box drives
      // `quickFilterText` (below), which previously left the pinned
      // TOTAL row showing the unfiltered grand total regardless.
      onFilterChanged: () => _applyPinnedTotal(histPnlGrid, _histPinnedRows),
    });
  });

  $effect(() => {
    try { histPnlGrid?.setGridOption('columnDefs', _histColDefs); } catch (_) {}
  });

  $effect(() => {
    if (!histPnlGrid) return;
    try {
      histPnlGrid.setGridOption('rowData', _histRows);
      // Route through the shared helper (not a direct setGridOption)
      // so a data refresh that lands while Search is already active
      // doesn't blindly re-show the unfiltered TOTAL row.
      _applyPinnedTotal(histPnlGrid, _histPinnedRows);
    } catch (_) {}
  });

  // Search box — same `quickFilterText` wiring as `_filterPositions` /
  // `_filterHoldings` above (the Breakdown grids' own CardHeader Search
  // convention), replacing the old hand-rolled JS substring filter.
  $effect(() => {
    const v = _histSearch;
    try { histPnlGrid?.setGridOption('quickFilterText', v); } catch (_) {}
  });
</script>

<div class="perf-root" class:perf-dark={isDark}>

<!-- Fill confirmation (position_filled postback) now renders through the
     shared toastStore/ToastContainer — see _flashFillToast above. No
     private markup here any more; ToastContainer is mounted once per
     layout (both (algo) and (public), so this page's fill toast is
     visible regardless of which layout currently hosts it). -->

{#if error}
  <!-- Graceful banner. Errors fall into two buckets:
         (a) upstream broker outage (Kite is down) — informational tone,
             amber palette + ⚠ icon. The data isn't gone, just stale.
         (b) genuine error (auth, schema, real bug) — restrained red
             palette, still readable on the algo theme's dark navy.
       Both shapes pick up the page's color scheme (light or dark)
       via the perf-dark wrapper. -->
  {@const isOutage = /broker|kite|temporarily unavailable|outage/i.test(error)}
  <div class={'perf-banner ' + (isOutage ? 'perf-banner-outage' : 'perf-banner-error')}
       role="status">
    <span class="perf-banner-icon" aria-hidden="true">{isOutage ? '⏳' : '⚠'}</span>
    <span class="perf-banner-text">{error}</span>
  </div>
{/if}

{#if !compactHeader}
  <!-- Strategy thesis — frames what an unauth visitor is looking at
       before they hit a wall of P&L numbers. Authenticated partners
       already know the strategy, but seeing it consistently above
       the grid reads as "this is what we do" not "this is internal
       ops". Hidden on the algo dashboard (compactHeader=true). -->
  <div class="perf-strategy">
    <span class="perf-strategy-lbl">Strategy:</span>
    <span class="perf-strategy-val">Long stocks + algo-executed derivatives overlay</span>
    <span class="perf-strategy-sep" aria-hidden="true">·</span>
    <span class="perf-strategy-meta">cash + stock-backed margin fund covered calls, futures, spreads, and more</span>
    <span class="perf-strategy-sep" aria-hidden="true">·</span>
    <span class="perf-strategy-meta">positions update live during market hours</span>
  </div>
{/if}

{#if !compactHeader}
  <!-- NAV slice card — only visible on the public /performance layout when
       the visitor is authenticated as partner, designated, or admin. Hidden
       silently for anonymous / demo sessions (fetchMyNav → 401 → swallowed).
       Not rendered on the algo dashboard (compactHeader=true). -->
  <NavCard realizedSinceInception={_realizedTotal} unrealizedTotal={portfolioAggregates.unrealizedTotal}
           realizedNetAccountTotals={_realizedNetAccountTotals} />
{/if}

{#if !compactHeader}
  <!-- Operator: "all accounts drop down will go before timestamp."
       AccountMultiSelect now lives at the head of the timestamp row
       as a page-level filter — scopes Funds, NAV, Positions
       Summary, Holdings Summary, and both Detail grids in one place. -->
  <div class="perf-ts-row flex items-center gap-3 mb-1.5 pb-1.5">
    {#if accounts.length > 0}
      <div class="acct-multi">
        <AccountMultiSelect
          bind:value={selectedAccounts}
          options={accounts.map(a => ({
            value: a,
            // Trust backend mask. Inline /\d/g lost the broker-ordinal
            // (D1####/D2####) for two-Dhan setups; backend ships the
            // correct shape already.
            label: a,
          }))}
          theme={compactHeader ? 'dark' : 'light'} />
      </div>
    {/if}
    <div class="text-[0.65rem] text-muted perf-ts">
      {#if loading && !lastRefresh}
        <span class="animate-pulse">Loading…</span>
      {:else if lastRefresh}
        <!-- Label makes explicit which timestamp this is — "As of" for
             the response's own frozen-snapshot time (closed hours),
             "Refreshed" for a genuinely live fetch (market hours) — so
             it's never misread as a live clock when it isn't. -->
        <span>{_lastRefreshIsSnapshot ? 'As of' : 'Refreshed'} {lastRefresh}</span>
      {/if}
    </div>
    <span class="ml-auto"></span>
  </div>
{/if}

<!-- Funds & NAV — account-level card. NAV (default) shows per-account
     wealth (Net + Position M2M + Holdings Value); Balances shows the
     existing Funds grid (Net, Avail, Util %, Used, Cash, Collateral). -->
<!-- Section heading retired — the AlgoTabs strip itself
     ('NAV' / 'Funds') is the heading. Operator: 'remove NAV and
     funds text completely.' -->
<div class="funds-nav-tabs mb-2">
  <AlgoTabs
    tabs={[
      { id: 'nav',   label: 'NAV'   },
      { id: 'funds', label: 'Funds' },
    ]}
    value={fundsNavTab}
    onChange={(id) => { fundsNavTab = /** @type {'nav'|'funds'} */ (id); }}
    compact={true}
  />
</div>
{#if !_agGridReady}
  <div class="perf-grid-loading" role="status" aria-live="polite">Loading grid…</div>
{/if}
<div bind:this={navEl}    class="ag-theme-quartz {theme} mb-2 w-full" class:hidden={fundsNavTab !== 'nav'}></div>
<div bind:this={fundsEl}  class="ag-theme-quartz {theme} mb-2 w-full" class:hidden={fundsNavTab !== 'funds'}></div>

<!-- Tabs — Positions / Holdings. No account picker here; the page-
     level picker above scopes both tabs uniformly. -->
<div class="tabs-row mb-2">
  <AlgoTabs
    tabs={[
      { id: 'positions', label: 'Positions' },
      { id: 'holdings',  label: 'Holdings'  },
    ]}
    value={activeTab}
    onChange={(id) => switchTab(id)}
    compact={true}
  />
</div>

<!-- Operator: "fund balances should be the second element. summary,
     fund balances, positions/holdings is the sequence."

     The summary IS the at-a-glance answer (Day P&L + P&L per account
     for the active tab), Fund Balances is shared margin/cash context
     for the same accounts, and the per-row detail grid is the
     drill-down. Each tab section is split into two: the Summary block
     above the Fund Balances strip and the Detail block below it, so
     the shared Fund Balances renders once between them. -->

<!-- Summary (active tab) — canonical CardHeader/CardControls cluster
     (Search · Fullscreen · Download) replaces the old hand-rolled
     headrow, which only ever exposed Download. showGridControls
     maps to CardHeader's showControls so the public /performance page
     (showGridControls=false) still hides the whole cluster. -->
<section class="perf-grid-card"
         class:hidden={activeTab !== 'positions'}
         class:fs-card-on={_fsPositionsSummary}>
  <CardHeader
    title="Summary"
    bind:isFullscreen={_fsPositionsSummary}
    bind:filter={_filterPositionsSummary}
    label="Positions Summary"
    showControls={showGridControls}
    onDownload={() => positionsSummaryGrid?.exportDataAsCsv({ fileName: 'positions-summary.csv' })}
  />
  {#if !_agGridReady}
    <div class="perf-grid-loading" role="status" aria-live="polite">Loading grid…</div>
  {/if}
  <div bind:this={positionsSummaryEl} class="ag-theme-quartz {theme} mb-2 w-full"></div>
</section>

<section class="perf-grid-card"
         class:hidden={activeTab !== 'holdings'}
         class:fs-card-on={_fsHoldingsSummary}>
  <CardHeader
    title="Summary"
    bind:isFullscreen={_fsHoldingsSummary}
    bind:filter={_filterHoldingsSummary}
    label="Holdings Summary"
    showControls={showGridControls}
    onDownload={() => holdingsSummaryGrid?.exportDataAsCsv({ fileName: 'holdings-summary.csv' })}
  />
  {#if !_agGridReady}
    <div class="perf-grid-loading" role="status" aria-live="polite">Loading grid…</div>
  {/if}
  <div bind:this={holdingsSummaryEl} class="ag-theme-quartz {theme} mb-2 w-full"></div>
</section>

<!-- Fund Balances section retired here — moved into the Funds & NAV
     tabbed card above the Pos/Hold tabs. -->

<!-- Detail (active tab) — the per-symbol drill-down. Same CardHeader
     cluster; these cards already had Search+Download, now also get
     Fullscreen. -->
<section class="perf-grid-card"
         class:hidden={activeTab !== 'positions'}
         class:fs-card-on={_fsPositionsDetail}>
  <CardHeader
    title="Breakdown"
    bind:isFullscreen={_fsPositionsDetail}
    bind:filter={_filterPositions}
    label="Positions"
    showControls={showGridControls}
    onDownload={() => positionsAllGrid?.exportDataAsCsv({ fileName: 'positions.csv' })}
  />
  <div bind:this={positionsAllEl} class="ag-theme-quartz {theme} w-full" data-testid="positions-breakdown-grid"></div>
</section>

<section class="perf-grid-card"
         class:hidden={activeTab !== 'holdings'}
         class:fs-card-on={_fsHoldingsDetail}>
  <CardHeader
    title="Breakdown"
    bind:isFullscreen={_fsHoldingsDetail}
    bind:filter={_filterHoldings}
    label="Holdings"
    showControls={showGridControls}
    onDownload={() => holdingsAllGrid?.exportDataAsCsv({ fileName: 'holdings.csv' })}
  />
  <div bind:this={holdingsAllEl} class="ag-theme-quartz {theme} w-full" data-testid="holdings-breakdown-grid"></div>
</section>

<!-- Historical Performance — flat Account×Month realized-P&L table
     (2026-11-29, no Month picker — operator: "the historical
     performance, does not need monthly dropdown. you can remove it").
     Visibility is now unconditional on `showHistoricalPnl` alone — see
     _canViewHistoricalPnl above — matching the Breakdown grids' own
     "always in the DOM" convention, same as every other grid on this
     page. Not tied to the Positions/Holdings tab toggle above —
     always its own standalone section once visible. showControls now
     reads `showGridControls` (audit fix, 2026-11-29) — it used to be
     hardcoded `true`, the only card on this page whose Search/
     Fullscreen/Download showed for every viewer including anonymous
     ones (every sibling card already reads `showGridControls`, which
     the public /performance mount sets false). That mismatch also
     meant an anonymous visitor could CSV-export this card when no
     other card allowed it. The shared page-level AccountMultiSelect
     (above) still drives this container's `accounts=` filter — see
     `selectedAccounts` in `_loadHistoricalPnl`. -->
{#if _canViewHistoricalPnl}
  <section class="perf-grid-card perf-hist-pnl"
           class:fs-card-on={_fsHistPnl}>
    <CardHeader
      title="Historical Performance"
      bind:isFullscreen={_fsHistPnl}
      bind:filter={_histSearch}
      label="Historical Performance"
      showControls={showGridControls}
      loading={_histLoading}
      onDownload={() => histPnlGrid?.exportDataAsCsv({
        // Audit fix (2026-11-29, P2) — no `processCellCallback` any
        // more. This card's export used to force raw numeric values
        // ('' for an absent cell), diverging from every sibling export
        // on this page (Summary/Breakdown's own `exportDataAsCsv` calls
        // below pass no processCellCallback either), which all apply
        // each column's own valueFormatter — "1.23L" / "—" — so a
        // visitor downloading from any card on this page gets the same
        // formatted-string convention, not a raw number from this one.
        fileName: 'historical-performance.csv',
      })}
    />

    {#if _histRows.length === 0}
      <EmptyState
        variant="compact"
        message={_histLoading
          ? 'Loading historical P&L…'
          : _histFailed
            ? "Couldn't load historical P&L — try again."
            : 'No historical P&L data for the current filter.'} />
    {/if}
    <!-- Grid div stays mounted unconditionally (never behind an {#if})
         so `histPnlGrid` survives an empty-rows transition — hiding it
         with class:hidden, not unmounting, is what lets the lazy grid
         lifecycle effect above reuse the same instance across re-fetches.
         ag-theme-quartz {theme} is the EXACT class the Breakdown grids
         below use — same cream `.ag-theme-ramboq` border/header/cell/
         totals-row CSS, reused verbatim rather than re-implemented. -->
    <div bind:this={histPnlEl}
         class="ag-theme-quartz {theme} w-full"
         class:hidden={_histRows.length === 0}
         data-testid="hist-pnl-grid"></div>
  </section>
{/if}

{#if _chartModalSym}
  <ChartModal
    symbol={_chartModalSym}
    exchange={_chartModalExch}
    onClose={() => { _chartModalSym = ''; _chartModalExch = ''; }} />
{/if}

{#if orderTicketProps}
  <!-- PerformancePage always opens on Ticket tab — no chain for a
       close-position row click, no command bar needed. Chain tab is
       auto-disabled for equity symbols by the shell. -->
  <SymbolPanel
    defaultTab="ticket"
    symbol={orderTicketProps?.symbol}
    exchange={orderTicketProps?.exchange}
    side={orderTicketProps?.side}
    action={orderTicketProps?.action}
    qty={orderTicketProps?.qty}
    lotSize={orderTicketProps?.lotSize}
    accounts={orderTicketProps?.accounts}
    account={orderTicketProps?.account}
    currentQty={orderTicketProps?.currentQty ?? 0}
    onSubmit={(payload) => {
      // PAPER + LIVE submissions already hit the backend before
      // onSubmit fires (the ticket awaits placeTicketOrder). Refresh
      // the grids so the new fill / order shows up without waiting
      // for the next 30 s poll.
      if (payload?.mode !== 'draft') loadAll();
    }}
    onClose={() => orderTicketProps = null}
  />
{/if}

{#if _ctxMenu}
  <SymbolContextMenu
    symbol={_ctxMenu?.symbol}
    exchange={_ctxMenu?.exchange}
    x={_ctxMenu?.x}
    y={_ctxMenu?.y}
    showOpenInOptions={_perfCtxOpsAllowed}
    showCopySymbol
    group={groupPropFor(_ctxMenu?.symbol)}
    watchlist={_perfCtxOpsAllowed ? (_ctxMenu?.watchlistInfo ?? null) : null}
    onClose={() => { _ctxMenu = null; }}
    onAction={(action, sym, exch) => {
      if (isSharedContextAction(action)) {
        dispatchSharedContextAction(action, sym, exch);
        _ctxMenu = null;
        return;
      }
      _ctxSym  = sym;
      _ctxExch = exch;
      if (action === 'log') {
        openActivityModal();
        _ctxAction = null;
      } else {
        _ctxAction = /** @type {any} */ (action);
      }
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
  <SymbolPanel
    symbol={_ctxSym}
    exchange={_ctxExch}
    onSubmit={() => {}}
    onClose={() => { _ctxAction = null; }}
  />
{/if}

<!-- ActivityLogModal singleton lives in the (algo) layout via the
     activityModal store. The context-menu handler now opens it via
     openActivityModal() so PerformancePage doesn't mount a second
     instance that races the layout's. -->


</div><!-- /perf-root, /perf-dark -->

<style>
  /* ── B4 (2026-09): surface-card layer ─────────────────────────────────
     A near-white "report module" sitting atop the cream page background,
     mirroring the Financial Times' article/data-module treatment (Phase
     B redesign). Additive polish only — no layout/behavior change.

     Scoped via :global(.card-theme-cream) ancestor (the wrapper
     /performance/+page.svelte always applies) AND :not(.perf-dark) so
     it can only ever paint on the public cream theme — no fallback
     color is used, so a future dark-theme embed of this component
     can't accidentally render white behind it. */
  :global(.card-theme-cream) .perf-root:not(.perf-dark) {
    background: var(--card-surface-bg);
    border: 1px solid var(--card-surface-border);
    border-radius: 8px;
    padding: 0.9rem 1rem 1.15rem;
    box-shadow: 0 1px 4px rgba(0, 0, 0, 0.05);
  }
  @media (max-width: 600px) {
    /* Mobile: cells must still fit a phone viewport — trim the card's
       side padding so grid columns keep their usual room. */
    :global(.card-theme-cream) .perf-root:not(.perf-dark) {
      padding: 0.6rem 0.5rem 0.85rem;
      border-radius: 6px;
    }
  }

  /* Grid loading placeholder — shown while the ag-Grid dynamic import
     resolves (~100–300ms on first visit). Minimal height so the page
     doesn't jump when the real grid paints below it. */
  .perf-grid-loading {
    padding: 0.6rem 0.25rem;
    font-size: var(--fs-md);
    color: var(--c-muted);
    font-family: var(--font-numeric);
    letter-spacing: 0.03em;
  }

  /* Public /performance: no inner cream card. Content sits directly
     on the public layout's <main class="pub-content"> wrapper. The
     only chrome is the hairline divider below the timestamp/Refresh
     row. Color sourced from --card-ts-divider so the parent wrapper
     class (.card-theme-cream / .card-theme-dark) controls the tone. */
  .perf-ts-row {
    border-bottom: 1px solid var(--card-ts-divider, #d8d4cc);
  }
  /* Mobile wrap fix (confirmed 360px, 2 engines) — .acct-multi already
     carries min-width: 0 (above), so it was already free to shrink; the
     dual-timezone "last refresh" span was ALSO already shrinkable (a
     flex item's default min-width:auto resolves to its longest
     unbreakable word with normal wrapping, not its full text width), so
     it shrank too and its text wrapped onto two lines to fit the
     allocated width — violating this project's "page header never
     wraps" rule. `white-space: nowrap` is what actually stops the wrap;
     `min-width: 0` is then needed alongside it because `nowrap` raises
     the item's auto-minimum to its FULL one-line width (so without it,
     the item would overflow the row instead of truncating in place).
     `overflow: hidden; text-overflow: ellipsis` truncate the overflow —
     acceptable here since this is a non-critical "last refresh" stamp,
     same truncate-on-overflow tradeoff used elsewhere in the app, never
     load-bearing P&L data. */
  .perf-ts {
    min-width: 0;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  /* Strategy thesis — operator: "flip card decoration between first
     and second cards in performance page." Strategy traded its
     prominent .pub-callout (warm #f0ead8 + #d4c89f) for the softer
     palette that NavCard used to carry (#faf7f0 + #e0d9cc). NavCard
     now carries the prominent treatment so the partner's NAV slice
     reads as the primary card.

     Colors sourced from --card-strategy-* vars so the parent wrapper
     class (.card-theme-cream / .card-theme-dark) controls the palette. */
  .perf-strategy {
    background: var(--card-strategy-bg, #faf7f0);
    border: 1px solid var(--card-strategy-border, #e0d9cc);
    border-radius: 0.3rem;
    padding: 0.45rem 0.75rem;
    margin-bottom: 0.6rem;
    font-size: var(--fs-lg);
    line-height: 1.4;
    color: var(--card-strategy-text, #1e3050);
  }
  .perf-strategy-lbl {
    font-weight: 700;
    color: var(--card-strategy-lbl, #5a7090);
    text-transform: uppercase;
    font-size: var(--fs-sm);
    letter-spacing: 0.08em;
    margin-right: 0.4rem;
  }
  .perf-strategy-val {
    font-weight: 700;
    color: var(--card-strategy-val, #0c1830);
  }
  .perf-strategy-meta {
    color: var(--card-strategy-meta, #5a7090);
    font-size: var(--fs-lg);
  }
  /* Inline separator dot — explicit baseline alignment so it doesn't
     float relative to the surrounding text the way an inline '·'
     literal does (the unicode middle-dot's metrics put it noticeably
     above the cap-line of the headline font). margin gives the dot
     consistent breathing room on both sides. Kept visible on mobile
     too (2026-12-01) — see the mobile rule below for why. */
  .perf-strategy-sep {
    display: inline-block;
    color: var(--card-strategy-sep, #c8a84b);
    font-weight: 600;
    margin: 0 0.45rem;
    vertical-align: baseline;
    position: relative;
    top: -0.05em;
  }
  @media (max-width: 600px) {
    /* Mobile layout history, three operator rounds on the same real
       screenshot (a meta clause wrapping mid-sentence: "...spreads,
       and" / "more" on its own line):
       1. "no split on mobile" — tried nowrap + horizontal scroll.
       2. "no scroll bar" — ruled that out; the sentence must actually
          FIT, not just stop wrapping into an overflowing scrollable line.
       3. "remove the blank space after 'more', let the text use that
          space... dot with spaces between them" — the PRIOR fix here
          forced each clause (`display: block`) onto its OWN line and
          hid the separator, so a short clause like "...and more"
          left the rest of its line genuinely blank instead of letting
          the next clause continue into that space. Fixed by going back
          to plain inline flow (no forced per-clause block, separator
          visible) at a small enough font that the natural word-wrap
          reflows to fill blank space instead of breaking at an
          artificial clause boundary — "more" and "positions update..."
          now sit on the same line whenever there's room, exactly the
          space the operator wanted reclaimed.
       Font size: verified empirically (not guessed), via real Playwright
       `scrollWidth` measurements of this exact sentence at several
       sizes, that `--fs-2xs` (8px — the smallest existing token in this
       app's scale, smaller than `--fs-xs`) is the largest size at which
       the single longest clause's own natural width fits within the
       card's available content width at realistic mobile widths
       (375px+). See `perf_strategy_meta_no_wrap_mobile.spec.js`. */
    .perf-strategy-meta { font-size: var(--fs-2xs); }
  }

  .hidden { display: none; }

  /* Summary / Breakdown grid cards — each wraps a CardHeader (title +
     canonical Search/Fullscreen/Download cluster) + one ag-Grid.
     Fullscreen promotes the ag-Grid to fill the viewport, mirroring
     MarketPulse's `.mp-bucket-wrap.fs-card-on .bucket-grid` and
     admin/derivatives' equivalent rules. */
  .perf-grid-card.fs-card-on .ag-theme-quartz {
    height: calc(100vh - 8rem) !important;
    min-height: 320px !important;
  }
  @media (max-width: 600px) {
    .perf-grid-card.fs-card-on .ag-theme-quartz {
      height: calc(100vh - 6rem) !important;
    }
  }

  /* ── Page banners ────────────────────────────────────────────────
     Two flavours, both palette-aware:

       .perf-banner-outage  — Kite (or any upstream) is temporarily
         unavailable. Informational, amber, calm copy. The data isn't
         gone, the broker just isn't responding right now. ⏳ icon.

       .perf-banner-error   — genuine error (auth / schema / bug). ⚠
         icon, red palette but toned down so it doesn't shout against
         the algo theme's dark navy.

     Both render with the same shell (gap, radius, padding, monospace
     font) so the layout doesn't shift between flavours. */
  .perf-banner {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    padding: 0.5rem 0.75rem;
    border-radius: 4px;
    border: 1px solid;
    font-size: var(--fs-lg);
    line-height: 1.25;
    margin-bottom: 0.75rem;
    font-family: var(--font-numeric);
  }
  .perf-banner-icon {
    font-size: var(--fs-xl);
    line-height: 1;
    flex: 0 0 auto;
  }
  .perf-banner-text {
    flex: 1 1 auto;
  }

  /* Light (cream) theme banners — these only render outside .perf-dark
     (public /performance). The dark overrides below take over when
     theme='ag-theme-algo'. Hard-coded here intentionally: banners are
     semantic (outage = amber, error = red) and the colors don't change
     between cream and dark themes — only the background opacity does.
     The .perf-dark overrides below handle the dark variant. */
  .perf-banner-outage {
    background: #fff8e8;
    border-color: #e8c97a;
    color: #6b4500;
  }
  .perf-banner-error {
    background: #fdf0f0;
    border-color: #e8a3a3;
    color: #7a2929;
  }

  /* Dark (algo) theme — both inherit the navy/amber/red token set
     used across the algo pages so the banner reads as part of the
     page, not a foreign element. */
  .perf-dark .perf-banner-outage {
    background: rgba(251,191,36,0.10);
    border-color: rgba(251,191,36,0.35);
    color: #fde68a;
  }
  .perf-dark .perf-banner-outage .perf-banner-icon {
    color: var(--c-action);
  }
  .perf-dark .perf-banner-error {
    background: var(--algo-red-bg);
    border-color: rgba(248,113,113,0.35);
    color: #fda4a4;
  }
  .perf-dark .perf-banner-error .perf-banner-icon {
    color: var(--c-short);
  }

  /* Tabs + Account + Symbol on one row — keep them all visible on
     narrow widths by setting `flex-wrap: nowrap` and tightening font
     + padding on mobile. Deliberately NOT wrapping because the whole
     point of putting filters on the tabs row is "always at a glance". */
  .tabs-row {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    flex-wrap: nowrap;
  }

  /* Light-theme tab decoration — champagne bottom-border + faint
     champagne background tint on active. Mirrors the AlgoTabs
     active-state shape used by the NAV/Funds tab strip directly
     above (canonical .algo-tab[aria-selected="true"] in app.css
     ships background: rgba(251,191,36,0.10) on amber). Operator:
     "have nav funds background decoration to other tabs in public
     pages." Same shape across all public-page tabs now — pure
     underline + 10% color tint on the active label.
     Colors sourced from --card-active-* vars set by the parent
     wrapper class (.card-theme-cream / .card-theme-dark). */
  /* Positions/Holdings tabs — rewritten (2026-09-29) to target what
     AlgoTabs.svelte actually renders. The prior selectors
     (button[class*="border-primary"] / button[class*="text-muted"])
     were dead code — AlgoTabs never emits Tailwind-literal classnames
     like that; it emits `.algo-tab` with `aria-selected`. Mirrors the
     funds-nav-tabs pattern below exactly, including an explicit `color`
     on both rules — without it, hover fell through to app.css's
     dark-page-only `.algo-tab:hover { color: var(--algo-slate) }`
     (--algo-slate is #ffffff), invisible against this page's #fffdf8
     cream background. */
  .tabs-row :global(.algo-tab[aria-selected="true"]) {
    color: var(--card-active-row-text, #1a2744) !important;
    border-bottom-color: var(--card-active-border, rgba(212, 146, 12, 0.5)) !important;
    background: var(--card-active-row-bg, rgba(212, 146, 12, 0.13)) !important;
  }
  .tabs-row :global(.algo-tab:hover:not([aria-selected="true"])) {
    /* --card-muted-text — existing cream-theme muted-text token
       (app.css .card-theme-cream, #736448), already used elsewhere
       (NavCard.svelte) for secondary text on this same cream surface.
       Reused here (not white, not the fully-active #1a2744/#6b4c0c) so
       hover reads as "in-between" and stays legible on #fffdf8. Same
       value used in the funds-nav-tabs hover rule below for byte-
       identical treatment across both tab strips. */
    color: var(--card-muted-text, #736448) !important;
    border-bottom-color: var(--card-active-border, rgba(212, 146, 12, 0.5)) !important;
    background: rgba(212, 146, 12, 0.07) !important;
  }
  /* Account dropdown wrapper. Theme + colour handled inside
     AccountMultiSelect. Tightened from 8.5rem → 7rem so the
     timestamp + Refresh button keep room on the same row even when
     the picker shows a multi-account selection (operator: "reduce
     all accounts size slightly smaller so that timestamp row fits
     in the same row"). */
  .acct-multi {
    width: 7rem;
    min-width: 0;
  }

  /* Mobile — the dropdown tightens further, tabs stay full size. */
  @media (max-width: 639px) {
    .tabs-row { gap: 0.3rem; }
    .acct-multi { width: 6rem; }
  }

  /* ── Historical Performance ────────────────────────────────────────
     Real ag-Grid using the exact same `ag-theme-quartz {theme}` class +
     `makeGrid()` factory as the "Breakdown" cards above (positionsAllEl
     / holdingsAllEl) — per the operator's "reuse the code" instruction.
     The outer border, navy header, cell dividers, zebra striping,
     numeric right-alignment, and TOTAL-row decoration (bold + uppercase
     + champagne-on-navy) all come from the one shared `.ag-theme-ramboq`
     CSS block (above in this file) — nothing here duplicates it.
     2026-11-29: flattened from an account×month pivot (one column-group
     per account, a Month multiselect in the header) to a plain flat
     Account/Month/segment-Gross-Net/Total row list — operator: "the
     historical performance, does not need monthly dropdown. you can
     remove it." No bespoke CSS of its own remains; this card's only
     rule is its own top margin. */
  .perf-hist-pnl {
    margin-top: 0.5rem;
  }

  /* Funds & NAV tabs — sub-tab strip rendered by AlgoTabs. The
     canonical AlgoTabs amber palette (var(--c-action) + rgba(251,191,36,0.10)
     fill) is overridden here to champagne so this strip matches the
     Positions/Holdings tabs immediately below it. Operator: "make
     nav and funds tabs decoration to be similar to positions/
     holdings."

     Same shape now across both tab strips on /performance:
       • inactive text muted slate-blue (unchanged)
       • active text + underline navy/champagne
       • 10% champagne fill behind the active label
       • faint champagne fill on hover for symmetry */
  .funds-nav-tabs {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    flex-wrap: nowrap;
  }
  .funds-nav-tabs :global(.algo-tab[aria-selected="true"]) {
    color: var(--card-active-row-text, #1a2744) !important;
    border-bottom-color: var(--card-active-border, rgba(212, 146, 12, 0.5)) !important;
    background: var(--card-active-row-bg, rgba(212, 146, 12, 0.13)) !important;
  }
  .funds-nav-tabs :global(.algo-tab:hover:not([aria-selected="true"])) {
    /* Missing `color` was the bug — fell through to app.css's
       dark-page-only `.algo-tab:hover { color: var(--algo-slate) }`
       (#ffffff), invisible on this page's #fffdf8 cream background.
       --card-muted-text (app.css .card-theme-cream, #736448) — same
       value as the .tabs-row hover rule above, so both tab strips
       share byte-identical hover treatment. */
    color: var(--card-muted-text, #736448) !important;
    border-bottom-color: var(--card-active-border, rgba(212, 146, 12, 0.5)) !important;
    background: rgba(212, 146, 12, 0.07) !important;
  }

  /* ── Dark (algo) overrides ─────────────────────────────────────────────── */

  /* Refresh button */
  .perf-dark :global(.btn-secondary) {
    color: var(--algo-slate);
    border-color: #2a4060;
    background: transparent;
  }
  .perf-dark :global(.btn-secondary:hover:not(:disabled)) { background: rgba(255,255,255,0.06); }

  /* Dashboard timestamp — yellow to match log and algo-ts timestamps */
  .perf-dark :global(.perf-ts) { color: #fde68a !important; }

  /* Options deep-link pill — amber accent, scoped to .perf-dark so the
     algo-amber palette can't leak onto the public /performance grid
     even if a future caller flips enableOptionsLink=true on the light
     theme. Appears as a small "→" arrow after the symbol text. */
  .perf-dark :global(.perf-opts-link) {
    display: inline-block;
    font-size: var(--fs-xs);
    font-weight: 600;
    padding: 0 0.28rem;
    border-radius: 0.18rem;
    background: rgba(251,191,36,0.15);
    color: var(--c-action);
    border: 1px solid rgba(251,191,36,0.40);
    text-decoration: none;
    line-height: 1.4;
    cursor: pointer;
    flex-shrink: 0;
  }
  .perf-dark :global(.perf-opts-link:hover) {
    background: rgba(251,191,36,0.28);
    color: #fde68a;
  }

  /* ── Account identity stripe + dot ──────────────────────────────────────
     The left-border colour is injected per-cell via cellStyle as
     --acct-stripe. TOTAL rows receive --acct-stripe:transparent (no stripe).
     Both rules are :global because they target elements produced by the
     AG Grid cellRenderer (outside Svelte's scoped DOM).  */
  :global(.ag-col-acct) {
    border-left: 3px solid var(--acct-stripe, transparent) !important;
  }

  /* MTD (month-to-date) row — the current, still-accumulating month's
     row (see `_histGetRowClass` above, historicalPnlByMonth.js's own
     `isMtd` flag). Deliberately NOT the bold/uppercase/champagne-on-navy
     totals-row treatment — a minimal, theme-agnostic italic touch reads
     as "still accumulating", distinct from a completed historical
     month's plain-weight row. :global because ag-Grid's row/cell DOM
     lives outside Svelte's scoping. */
  .perf-hist-pnl :global(.ag-row.hist-mtd-row .ag-cell) {
    font-style: italic;
  }
</style>
