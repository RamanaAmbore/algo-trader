<!--
  /admin/history — multi-day forensic surface for orders, trades, and
  funds across all loaded accounts.

  Six tabs:
    Orders     — every algo_orders row (full history, every mode)
    Trades     — every daily_book trade snapshot (since the table existed)
    Funds      — per-account margins ledger (tracking started Jun 2026)
    Realized P&L — Kite/Dhan broker P&L reconciliation ground truth
    Tradebook  — raw Kite/Dhan broker_pnl_history fills (one row per
                 trade_id) — NOT the same as Trades above (a daily_book
                 settlement snapshot). Account + Month (+ Segment)
                 pickers, ag-Grid rendering (mkBaseGridOpts) — matches
                 the Historical Performance container's own picker
                 convention, not this page's other four tabs' free-text
                 filter row.
    Ledger     — raw Kite Console Funds Statement vouchers — NOT the
                 same as Funds above (a daily_book cash snapshot). Same
                 Account + Month + Segment picker convention as
                 Tradebook.

  Cap-gated by view_audit (admin / risk / ops) — same gate as the audit
  log. Page is read-only by design; mutations go through their normal
  routes.
-->
<script>
  import { onMount } from 'svelte';
  import { formatDateIST } from '$lib/dateFormat.js';
  import AlgoTimestamp from '$lib/AlgoTimestamp.svelte';
  import { userRole, userCaps, userCapsReady, hasCap } from '$lib/rbac';
  import {
    fetchHistoryOrders, fetchHistoryTrades, fetchHistoryFunds,
    backfillHistoryFunds, fetchHistoryRealizedPnl,
    fetchHistoryTradebook, fetchHistoryLedger,
  } from '$lib/api';
  import RefreshButton from '$lib/RefreshButton.svelte';
  import PageHeaderActions from '$lib/PageHeaderActions.svelte';
  import AlgoTabs from '$lib/AlgoTabs.svelte';
  import LoadingSkeleton from '$lib/LoadingSkeleton.svelte';
  import EmptyState from '$lib/EmptyState.svelte';
  import Select from '$lib/Select.svelte';
  import CardHeader from '$lib/CardHeader.svelte';
  import AccountMultiSelect from '$lib/AccountMultiSelect.svelte';
  import { loadAccounts, getAccountsSync } from '$lib/data/accounts.js';
  import { toast } from '$lib/data/toastStore.svelte.js';
  import {
    buildRealizedPnlParams, normalizeRealizedPnlRows, sumRealizedPnl,
  } from '$lib/data/realizedPnlHistory.js';
  import { buildRecentMonthOptions, monthKeyToDateRange, currentMonthKey } from '$lib/data/recentMonths.js';
  import { mkBaseGridOpts, agAggFmt, agNumFmt, NUMERIC_HDR } from '$lib/data/algoGridUtils.js';

  /** @typedef {{
   *   id:number, created_at:string, account:string, symbol:string,
   *   exchange:string, transaction_type:string, quantity:number,
   *   filled_quantity:number, initial_price:number|null,
   *   fill_price:number|null, slippage:number|null, status:string,
   *   mode:string, engine:string, broker_order_id:string|null,
   *   request_id:string|null, detail:string|null
   * }} OrderRow */
  /** @typedef {{
   *   date:string, account:string, segment:string, symbol:string,
   *   exchange:string|null, qty:number, avg_cost:number|null,
   *   notional:number|null, captured_at:string
   * }} TradeRow */
  /** @typedef {{
   *   date:string, account:string, segment:string,
   *   cash_available:number|null, opening_balance:number|null,
   *   debits_today:number, realised_m2m:number|null,
   *   net:number|null, cash_delta:number|null
   * }} FundsRow */
  /** @typedef {{
   *   account:string, segment:string,
   *   instrument_type:'equity'|'future'|'option', symbol_root:string,
   *   expiry:string|null, realized_pnl:number
   * }} RealizedPnlRow */
  /** @typedef {{
   *   account:string, broker:string, segment:string, symbol:string|null,
   *   exchange:string|null, instrument_type:string|null, symbol_root:string|null,
   *   expiry:string|null, console_expiry:string|null, trade_date:string|null,
   *   trade_id:string|null, order_id:string|null, buy_qty:number|null,
   *   sell_qty:number|null, buy_value:number|null, sell_value:number|null,
   *   price:number|null, trade_type:string|null, order_execution_time:string|null
   * }} TradebookRow */
  /** @typedef {{
   *   account:string, broker:string, posting_date:string|null,
   *   cost_center:string|null, segment:string|null, voucher_type:string|null,
   *   particulars:string|null, debit:number|null, credit:number|null,
   *   net_balance:number|null
   * }} LedgerRow */

  // Tab state — 'orders' | 'trades' | 'funds' | 'pnl' | 'tradebook' | 'ledger'.
  let tab = $state(
    /** @type {'orders'|'trades'|'funds'|'pnl'|'tradebook'|'ledger'} */ ('orders')
  );

  // Filters — shared across all three tabs.
  function _today() { return new Date().toISOString().slice(0, 10); }
  function _daysAgo(/** @type {number} */ d) {
    const x = new Date();
    x.setDate(x.getDate() - d);
    return x.toISOString().slice(0, 10);
  }
  let fFromDate = $state(_daysAgo(30));
  let fToDate   = $state(_today());
  let fAccounts = $state('');
  let fSymbols  = $state('');
  let fStatus   = $state('');
  let fMode     = $state('');

  // Realized P&L (pnl tab) filters — separate state from the shared
  // date-range filters above, because expiry_from/expiry_to are NOT
  // trade dates and this endpoint takes a single `account`, not a
  // comma-separated list. Expiry range defaults to empty (not the
  // 30-day default the other tabs use) — a 30-day default would hide
  // most of the history this section exists to show.
  let pAccount        = $state('');
  let pSegment        = $state('');
  let pInstrumentType = $state('');
  let pSymbolRoot     = $state('');
  let pExpiryFrom     = $state('');
  let pExpiryTo       = $state('');

  const SEGMENT_OPTIONS = [
    { value: '', label: 'All segments' },
    { value: 'equity',      label: 'Equity' },
    { value: 'derivatives', label: 'Derivatives' },
    { value: 'commodities', label: 'Commodities' },
  ];
  const INSTRUMENT_TYPE_OPTIONS = [
    { value: '', label: 'All types' },
    { value: 'equity', label: 'Equity' },
    { value: 'future', label: 'Future' },
    { value: 'option', label: 'Option' },
  ];

  // Tradebook / Ledger (Option B — pickers, not a column grid, and not
  // this page's own free-text filter row) — matches the Historical
  // Performance container's Account + Month picker convention. Account
  // is a single-select (both backend routes take exactly one `account`
  // string), bound through AccountMultiSelect's singleSelect mode (the
  // one established account-picker component across the algo site —
  // see its own module docstring) as a 0-or-1-length array. Month
  // narrows to one calendar month at a time via the existing
  // from_date/to_date params (monthKeyToDateRange) — no backend change
  // needed. Segment reuses the page's own SEGMENT_OPTIONS verbatim.
  let tbAccounts = $state(/** @type {string[]} */ ([]));
  let tbMonth    = $state(currentMonthKey());
  let tbSegment  = $state('');
  let tbFilter   = $state(''); // ag-Grid quickFilterText (CardHeader search box)

  let lgAccounts = $state(/** @type {string[]} */ ([]));
  let lgMonth    = $state(currentMonthKey());
  let lgSegment  = $state('');
  let lgFilter   = $state('');

  const MONTH_OPTIONS = buildRecentMonthOptions(24);

  // Account picker options — the page-wide account registry
  // ($lib/data/accounts.js), not derived from the tradebook/ledger
  // tables themselves, so an account with zero history still appears
  // (picking it correctly shows "no rows" rather than being absent
  // from the list). Populated once accounts load; re-derived whenever
  // the module-level cache resolves.
  let _accountsList = $state(/** @type {{account_id:string, display:string}[]} */ ([]));
  const _accountOptions = $derived(
    _accountsList.map((a) => ({ value: a.account_id, label: a.display || a.account_id }))
  );

  /** @type {OrderRow[]} */  let orderRows = $state([]);
  /** @type {TradeRow[]} */  let tradeRows = $state([]);
  /** @type {FundsRow[]} */  let fundsRows = $state([]);
  /** @type {RealizedPnlRow[]} */ let pnlRows = $state([]);
  const pnlTotal = $derived(sumRealizedPnl(pnlRows));
  /** @type {TradebookRow[]} */ let tradebookRows = $state([]);
  /** @type {LedgerRow[]} */    let ledgerRows    = $state([]);

  let total = $state(0);
  let orderCounts = $state(/** @type {Record<string, number>} */ ({}));
  let tradeNotional = $state(0);
  let fundsEarliest = $state(/** @type {string|null} */ (null));

  let loading = $state(false);
  let error   = $state('');

  const LIMIT = 50;
  let offset = $state(0);

  async function load() {
    loading = true; error = '';
    try {
      const params = {
        from_date: fFromDate,
        to_date:   fToDate,
        accounts:  fAccounts.trim() || undefined,
        symbols:   fSymbols.trim()  || undefined,
        limit:     LIMIT, offset,
      };
      if (tab === 'orders') {
        if (fStatus.trim()) params.status = fStatus.trim().toUpperCase();
        if (fMode.trim())   params.mode   = fMode.trim().toLowerCase();
        const r = await fetchHistoryOrders(params);
        orderRows   = r?.rows  ?? [];
        total       = r?.total ?? 0;
        orderCounts = r?.counts ?? {};
      } else if (tab === 'trades') {
        const r = await fetchHistoryTrades(params);
        tradeRows = r?.rows  ?? [];
        total     = r?.total ?? 0;
        tradeNotional = Number(r?.summary?.total_notional ?? 0);
      } else if (tab === 'funds') {
        const r = await fetchHistoryFunds(params);
        fundsRows     = r?.rows ?? [];
        total         = r?.total ?? 0;
        fundsEarliest = r?.earliest_date ?? null;
      } else if (tab === 'pnl') {
        // pnl tab — separate param shape (account/segment/instrument_type/
        // symbol_root/expiry_from/expiry_to), not the shared date-range
        // `params` object the other three tabs use. No server-side
        // pagination on this endpoint, so `total`/`offset` are untouched;
        // the pager is hidden for this tab (see the explicit allowlist
        // on the pager's own {#if} below).
        const pnlParams = buildRealizedPnlParams({
          account: pAccount, segment: pSegment, instrumentType: pInstrumentType,
          symbolRoot: pSymbolRoot, expiryFrom: pExpiryFrom, expiryTo: pExpiryTo,
        });
        const r = await fetchHistoryRealizedPnl(pnlParams);
        pnlRows = normalizeRealizedPnlRows(r);
      } else if (tab === 'tradebook') {
        // Option B — Account + Month (+ Segment) pickers, not the shared
        // free-text filter row above. Month narrows to one calendar
        // month via the EXISTING from_date/to_date params (no backend
        // change) — monthKeyToDateRange() returns null for a malformed
        // key, in which case no date filter is sent rather than a
        // garbage range.
        const range = monthKeyToDateRange(tbMonth);
        const r = await fetchHistoryTradebook({
          from_date: range?.from_date, to_date: range?.to_date,
          account: tbAccounts[0] || undefined,
          segment: tbSegment || undefined,
          limit: LIMIT, offset,
        });
        tradebookRows = r?.rows ?? [];
        total         = r?.total ?? 0;
      } else {
        // ledger tab — same Option B picker convention as tradebook.
        const range = monthKeyToDateRange(lgMonth);
        const r = await fetchHistoryLedger({
          from_date: range?.from_date, to_date: range?.to_date,
          account: lgAccounts[0] || undefined,
          segment: lgSegment || undefined,
          limit: LIMIT, offset,
        });
        ledgerRows = r?.rows ?? [];
        total      = r?.total ?? 0;
      }
    } catch (e) {
      error = e?.message || 'Load failed';
      toast.error(`History load failed: ${e?.message || 'unknown error'}`);
    }
    finally { loading = false; }
  }

  function setTab(/** @type {'orders'|'trades'|'funds'|'pnl'|'tradebook'|'ledger'} */ t) {
    if (t === tab) return;
    tab = t;
    offset = 0;
    // Tradebook/Ledger load reactively (see the two $effects below,
    // which already track `tab` as a dependency) — calling load() here
    // too would double-fetch on every switch into either tab.
    if (t !== 'tradebook' && t !== 'ledger') load();
  }

  // Re-load whenever the active tab becomes Tradebook/Ledger, OR one of
  // its own pickers changes — Option B's reactive-picker convention
  // (same as Historical Performance's `selectedAccounts`/`_histMonths`
  // effect), not an Apply button. Resets offset so a narrower filter
  // never starts mid-page.
  $effect(() => {
    if (tab !== 'tradebook') return;
    tbAccounts; tbMonth; tbSegment; // reactive deps
    offset = 0;
    load();
  });
  $effect(() => {
    if (tab !== 'ledger') return;
    lgAccounts; lgMonth; lgSegment; // reactive deps
    offset = 0;
    load();
  });
  function applyFilters() { offset = 0; load(); }
  function pageNext() { if (offset + LIMIT < total) { offset += LIMIT; load(); } }
  function pagePrev() { if (offset > 0) { offset = Math.max(0, offset - LIMIT); load(); } }

  // Bridge legacy stores into Svelte-5 $state so $derived doesn't
  // stale-cache the initial [] / 'partner' boot values.
  let _caps = $state(/** @type {string[]} */ ([]));
  let _role = $state(/** @type {string} */ ('partner'));
  $effect(() => { _caps = $userCaps; });
  $effect(() => { _role = $userRole; });
  const _canView = $derived(hasCap('view_audit', _caps, _role));
  // Use $effect not onMount — _canView starts false on first paint
  // (while /whoami resolves, $userCaps is empty so the fallback
  // matrix returns false for 'demo'). onMount runs once and never
  // re-checks; the result was the operator briefly seeing "Access
  // denied" until whoami landed but never actually loading data.
  // $effect re-runs whenever _canView flips, so first true value
  // triggers the load.
  let _loadedOnce = false;
  $effect(() => {
    if (_canView && !_loadedOnce) {
      _loadedOnce = true;
      load();
    }
  });

  // Account picker options for Tradebook/Ledger — the page-wide
  // account registry, loaded once (module-level cached — a cheap,
  // idempotent call even though every page that mounts
  // PageHeaderActions, below, already triggers the same load).
  onMount(() => {
    loadAccounts().then(() => { _accountsList = getAccountsSync(); }).catch(() => {});
  });

  // ── ag-Grid — Tradebook / Ledger tabs only ───────────────────────────
  // The other four tabs on this page are deliberately plain HTML
  // tables (see test #8 in admin_history_realized_pnl.spec.js — "no
  // bespoke grid component"); that convention predates this feature
  // and is left untouched. Tradebook/Ledger use the Historical
  // Performance container's own picker UX (Account + Month + Segment,
  // "Option B") AND its grid rendering (mkBaseGridOpts — the one
  // shared ag-Grid factory for the algo dark palette, already used by
  // dashboard/NavBreakdown/MarketPulse/BrokerHealthBadge) because the
  // operator explicitly asked for these two tabs to "show as grid".
  // Lazy-loaded so the other four tabs' first paint never pays the
  // ag-grid-community bundle cost.
  /** @type {typeof import('ag-grid-community').createGrid | null} */
  let _createGrid = null;
  let _agGridReady = $state(false);
  onMount(async () => {
    const { createGrid, ModuleRegistry, AllCommunityModule } = await import('ag-grid-community');
    ModuleRegistry.registerModules([AllCommunityModule]);
    _createGrid = createGrid;
    _agGridReady = true;
  });

  /** @param {HTMLElement} el @param {any[]} colDefs @param {object} [extraOpts] */
  function _makeGrid(el, colDefs, extraOpts = {}) {
    if (!_createGrid) throw new Error('ag-Grid not yet loaded');
    return _createGrid(el, mkBaseGridOpts({
      columnDefs: colDefs,
      rowData: [],
      overlayNoRowsTemplate: '<span style="font-size: var(--fs-md);color:var(--c-muted)">—</span>',
      domLayout: 'autoHeight',
      ...extraOpts,
    }));
  }

  const _TB_COLS = [
    { field: 'trade_date',  headerName: 'Date',    width: 100 },
    // Account 90/70/110 and Symbol 168 — normalized 2026-11-29 to the
    // canonical algo-page "Account"/"Symbol" column widths (NavBreakdown,
    // BrokerHealthBadge, pulseColumns.js, MarketPulse's pinned Symbol cols).
    { field: 'account',     headerName: 'Account',  width: 90, minWidth: 70, maxWidth: 110, cellClass: 'td-mono' },
    { field: 'broker',      headerName: 'Broker',   width: 70 },
    { field: 'symbol',      headerName: 'Symbol',   width: 168, cellClass: 'td-mono' },
    { field: 'exchange',    headerName: 'Exch',     width: 70 },
    { field: 'segment',     headerName: 'Segment',  width: 100 },
    { field: 'instrument_type', headerName: 'Type', width: 80 },
    { field: 'trade_type',  headerName: 'Side',     width: 70,
      cellClass: (p) => (p.value === 'sell' ? 'hist-side-sell' : p.value === 'buy' ? 'hist-side-buy' : '') },
    { field: '_qty',     headerName: 'Qty',   width: 90,  type: 'numericColumn', headerClass: NUMERIC_HDR,
      valueGetter: (p) => p.data?.buy_qty ?? p.data?.sell_qty ?? null, valueFormatter: agNumFmt },
    { field: 'price',    headerName: 'Price', width: 100, type: 'numericColumn', headerClass: NUMERIC_HDR, valueFormatter: agNumFmt },
    { field: '_value',   headerName: 'Value', width: 110, type: 'numericColumn', headerClass: NUMERIC_HDR,
      valueGetter: (p) => p.data?.buy_value ?? p.data?.sell_value ?? null, valueFormatter: agAggFmt },
    { field: 'symbol_root', headerName: 'Root',  width: 90 },
    { field: 'expiry',      headerName: 'Expiry', width: 100, valueFormatter: (p) => _fmtDate(p.value) },
    { field: 'order_id',    headerName: 'Order ID', width: 130, cellClass: 'td-mono' },
    { field: 'trade_id',    headerName: 'Trade ID', width: 130, cellClass: 'td-mono' },
  ];

  const _LG_COLS = [
    { field: 'posting_date', headerName: 'Date',       width: 100 },
    // Account 90/70/110 — normalized 2026-11-29, see _TB_COLS comment above.
    { field: 'account',      headerName: 'Account',    width: 90, minWidth: 70, maxWidth: 110, cellClass: 'td-mono' },
    { field: 'broker',       headerName: 'Broker',     width: 70 },
    { field: 'segment',      headerName: 'Segment',    width: 100 },
    { field: 'cost_center',  headerName: 'Cost Center', width: 140 },
    { field: 'voucher_type', headerName: 'Voucher',    width: 130 },
    { field: 'particulars',  headerName: 'Particulars', flex: 1, minWidth: 180 },
    { field: 'debit',        headerName: 'Debit',       width: 100, type: 'numericColumn', headerClass: NUMERIC_HDR, valueFormatter: agAggFmt },
    { field: 'credit',       headerName: 'Credit',      width: 100, type: 'numericColumn', headerClass: NUMERIC_HDR, valueFormatter: agAggFmt },
    { field: 'net_balance',  headerName: 'Net Balance', width: 120, type: 'numericColumn', headerClass: NUMERIC_HDR, valueFormatter: agAggFmt },
  ];

  /** @type {HTMLElement|null} */ let tbEl = $state(null);
  /** @type {HTMLElement|null} */ let lgEl = $state(null);
  // $state (not a plain `let`) — load-bearing, not cosmetic. The
  // rowData-population effects below depend on `tbGrid`/`lgGrid`
  // transitioning from null to a real grid handle; a plain `let` is
  // not a tracked Svelte signal, so writing it from the CREATE effect
  // never notifies the ROWDATA effect to re-run. That rowData effect's
  // only OTHER tracked dependency is `tradebookRows`/`ledgerRows` — if
  // the mocked/real fetch resolves (setting those) before the create
  // effect has run, the rowData effect fires once with `tbGrid` still
  // null, returns early, and (being non-reactive on `tbGrid`) never
  // reruns once the grid actually exists — a real race, reproduced
  // live: it passed against a slow real network round-trip (localhost
  // dev proxy) and failed against dev.ramboq.com's deployed build,
  // where the two effects raced the other way. PerformancePage.svelte's
  // own equivalent lazy grid (`histPnlGrid`) already documents this
  // exact requirement ("Both declared $state").
  /** @type {import('ag-grid-community').GridApi|null} */ let tbGrid = $state(null);
  /** @type {import('ag-grid-community').GridApi|null} */ let lgGrid = $state(null);

  // Lazy grid lifecycle — mirrors the pattern Historical Performance's
  // own histPnlGrid effect uses (NavBreakdown's `_pGrid`/`_mGrid`/…
  // convention): create once the element is bound (i.e. the operator
  // has switched to this tab), destroy + null the handle if the
  // element goes away (tab switched away — the grid div sits behind
  // `{#if tab === …}`), so a later switch back creates a fresh grid
  // instead of reusing a stale/destroyed handle. Row identity is
  // stamped as `_rid` at normalize time (see `_withRid` below) —
  // `mkBaseGridOpts()`'s own default `getRowId` keys on `symbol` then
  // `account`, which would collapse every fill of one symbol (or every
  // voucher of one account — `_LedgerRow` has no symbol at all) into a
  // single row.
  $effect(() => {
    if (!_agGridReady || !tbEl) {
      if (tbGrid) { try { tbGrid.destroy(); } catch (_) {} tbGrid = null; }
      return;
    }
    if (tbGrid) return;
    tbGrid = _makeGrid(tbEl, _TB_COLS, { getRowId: ({ data }) => String(data?._rid ?? '') });
  });
  $effect(() => {
    if (!_agGridReady || !lgEl) {
      if (lgGrid) { try { lgGrid.destroy(); } catch (_) {} lgGrid = null; }
      return;
    }
    if (lgGrid) return;
    lgGrid = _makeGrid(lgEl, _LG_COLS, { getRowId: ({ data }) => String(data?._rid ?? '') });
  });
  $effect(() => {
    if (!tbGrid) return;
    try { tbGrid.setGridOption('rowData', tradebookRows.map((r, i) => ({ ...r, _rid: i }))); } catch (_) {}
  });
  $effect(() => {
    if (!lgGrid) return;
    try { lgGrid.setGridOption('rowData', ledgerRows.map((r, i) => ({ ...r, _rid: i }))); } catch (_) {}
  });
  $effect(() => {
    const v = tbFilter;
    try { tbGrid?.setGridOption('quickFilterText', v); } catch (_) {}
  });
  $effect(() => {
    const v = lgFilter;
    try { lgGrid?.setGridOption('quickFilterText', v); } catch (_) {}
  });

  // Backfill state for the Dhan ledger pull.
  let bfBusy = $state(false);
  let bfAccount = $state('');
  async function runBackfill() {
    if (bfBusy) return;
    if (!bfAccount.trim()) {
      toast.warning('Pick an account first.');
      return;
    }
    bfBusy = true;
    try {
      const r = await backfillHistoryFunds({
        account:   bfAccount.trim(),
        from_date: fFromDate,
        to_date:   fToDate,
      });
      toast.success(`Backfill: +${r.rows_added} added, ${r.rows_skipped} skipped (${r.broker_id})`);
      if (r.rows_added > 0) await load();
    } catch (e) {
      toast.error(`Backfill failed: ${e?.message || 'unknown error'}`);
    } finally { bfBusy = false; }
  }

  /** Build the /admin/audit URL pre-filtered for a row's audit
   *  trail. Returns null when the row doesn't carry a request_id
   *  (legacy rows from before the column existed). */
  function _auditHref(/** @type {OrderRow} */ r) {
    if (!r.request_id) return null;
    return `/admin/audit?request_id=${encodeURIComponent(r.request_id)}`;
  }

  // Kept local: diverges from aggCompact in three ways — (1) '₹' prefix,
  // (2) 'Cr' suffix (aggCompact uses 'C'), (3) en-IN grouping for values
  // below 1L instead of the K-compact form. History grid uses 'Cr' to
  // match the operator's convention elsewhere on the history surface.
  function _fmtInr(/** @type {number|null|undefined} */ v) {
    if (v == null || !isFinite(v)) return '—';
    const abs = Math.abs(v);
    const sign = v < 0 ? '-' : '';
    if (abs >= 1e7) return `${sign}₹${(abs/1e7).toFixed(2)}Cr`;
    if (abs >= 1e5) return `${sign}₹${(abs/1e5).toFixed(2)}L`;
    return `${sign}₹${Math.round(abs).toLocaleString('en-IN')}`;
  }
  function _fmtPrice(/** @type {number|null|undefined} */ v) {
    if (v == null) return '—';
    return Number(v).toFixed(2);
  }
  function _fmtDate(/** @type {string} */ iso) {
    if (!iso) return '—';
    try {
      const d = new Date(iso);
      return formatDateIST(d, { day: '2-digit', month: 'short', year: 'numeric' });
    } catch { return iso.slice(0, 10); }
  }
  function _fmtTs(/** @type {string} */ iso) {
    if (!iso) return '—';
    try {
      return new Date(iso).toLocaleString('en-IN', {
        timeZone: 'Asia/Kolkata',
        day: '2-digit', month: 'short',
        hour: '2-digit', minute: '2-digit', hour12: false,
      });
    } catch { return iso; }
  }
  function _statusClass(/** @type {string} */ s) {
    s = (s || '').toUpperCase();
    if (s === 'FILLED'   || s === 'COMPLETE')  return 'st-ok';
    if (s === 'REJECTED' || s === 'UNFILLED')  return 'st-err';
    if (s === 'CANCELLED' || s === 'EXPIRED')  return 'st-warn';
    return 'st-pending';
  }
</script>

<svelte:head>
  <title>History · RamboQuant</title>
</svelte:head>

<div class="page-header">
  <span class="algo-title-group">
    <h1 class="page-title-chip">History</h1>
  </span>
  <AlgoTimestamp />
  <span class="ml-auto"></span>
  <span class="page-header-actions">
    <RefreshButton onClick={load} loading={loading} label="history" />
    <PageHeaderActions />
  </span>
</div>

{#if !$userCapsReady}
  <!-- RBAC bootstrap still in-flight — show a skeleton so a legitimate
       operator never sees the access-denied panel as a false-positive. -->
  <LoadingSkeleton variant="card" rows={3} />
{:else if !_canView}
  <EmptyState title="Access denied" icon="lock">
    {#snippet hintBody()}
      Historical orders / trades / funds require the <code>view_audit</code>
      capability. Your current role is <strong>{$userRole}</strong> —
      contact an admin if you need access.
    {/snippet}
  </EmptyState>
{:else}

<AlgoTabs
  value={tab}
  onChange={setTab}
  tabs={[
    { id: 'orders', label: 'Orders', badge: tab === 'orders' ? total : undefined },
    { id: 'trades', label: 'Trades', badge: tab === 'trades' ? total : undefined },
    { id: 'funds',  label: 'Funds',  badge: tab === 'funds'  ? total : undefined },
    { id: 'pnl',    label: 'Realized P&L', badge: tab === 'pnl' ? pnlRows.length : undefined },
    { id: 'tradebook', label: 'Tradebook', badge: tab === 'tradebook' ? total : undefined },
    { id: 'ledger',    label: 'Ledger',    badge: tab === 'ledger'    ? total : undefined },
  ]}
/>

{#if tab !== 'tradebook' && tab !== 'ledger'}
<div class="hist-filters">
  {#if tab !== 'pnl'}
    <label class="hist-flbl">From
      <input type="date" bind:value={fFromDate} class="field-input hist-finput" />
    </label>
    <label class="hist-flbl">To
      <input type="date" bind:value={fToDate}   class="field-input hist-finput" />
    </label>
    <label class="hist-flbl">Accounts
      <input bind:value={fAccounts} placeholder="ZG0790,DH3747"
             class="field-input hist-finput" />
    </label>
  {:else}
    <label class="hist-flbl">Account
      <input bind:value={pAccount} placeholder="ZG0790"
             class="field-input hist-finput" />
    </label>
    <label class="hist-flbl">Segment
      <div class="hist-select-wrap">
        <Select id="rpnl-segment-select" bind:value={pSegment} options={SEGMENT_OPTIONS} />
      </div>
    </label>
    <label class="hist-flbl">Type
      <div class="hist-select-wrap">
        <Select id="rpnl-instrument-select" bind:value={pInstrumentType} options={INSTRUMENT_TYPE_OPTIONS} />
      </div>
    </label>
    <label class="hist-flbl">Root
      <input bind:value={pSymbolRoot} placeholder="NIFTY,GOLDM"
             class="field-input hist-finput" />
    </label>
    <label class="hist-flbl">Expiry from
      <input type="date" bind:value={pExpiryFrom} class="field-input hist-finput" />
    </label>
    <label class="hist-flbl">Expiry to
      <input type="date" bind:value={pExpiryTo}   class="field-input hist-finput" />
    </label>
  {/if}
  {#if tab !== 'funds' && tab !== 'pnl'}
    <label class="hist-flbl">Symbols
      <input bind:value={fSymbols} placeholder="NIFTY,GOLDM"
             class="field-input hist-finput" />
    </label>
  {/if}
  {#if tab === 'orders'}
    <label class="hist-flbl">Status
      <input bind:value={fStatus} placeholder="FILLED / OPEN / …"
             class="field-input hist-finput" />
    </label>
    <label class="hist-flbl">Mode
      <input bind:value={fMode} placeholder="live / paper / sim"
             class="field-input hist-finput" />
    </label>
  {/if}
  <button class="btn-primary" onclick={applyFilters}>Apply</button>
</div>
{/if}

{#if loading}
  <LoadingSkeleton variant="grid-row" rows={7} height="1.3rem" />
{/if}

{#if tab === 'orders'}
  <div class="hist-summary">
    {#each Object.entries(orderCounts) as [st, c]}
      <span class="hist-pill {_statusClass(st)}">{st}: {c}</span>
    {/each}
  </div>
  {#if !loading && orderRows.length === 0}
    <EmptyState title="No orders match" hint="Try adjusting the date range or clearing filters." icon="search" />
  {/if}
  <div class="hist-table-wrap algo-grid-chrome" style:display={!loading && orderRows.length === 0 ? 'none' : undefined}>
    <table class="algo-table hist-table">
      <thead>
        <tr>
          <th>Time (IST)</th>
          <th>Account</th>
          <th>Symbol</th>
          <th>Side</th>
          <th class="th-num">Qty</th>
          <th class="th-num">Filled</th>
          <th class="th-num">Limit</th>
          <th class="th-num">Fill</th>
          <th class="th-num">Slip</th>
          <th>Status</th>
          <th>Mode</th>
          <th>Broker ID</th>
          <th></th>
        </tr>
      </thead>
      <tbody>
        {#each orderRows as r (r.id)}
          <tr>
            <td class="td-mono">{_fmtTs(r.created_at)}</td>
            <td class="td-mono">{r.account}</td>
            <td class="td-mono">{r.symbol}</td>
            <td><span class="hist-side hist-side-{r.transaction_type?.toLowerCase()}">{r.transaction_type}</span></td>
            <td class="algo-table-num">{r.quantity}</td>
            <td class="algo-table-num">{r.filled_quantity}</td>
            <td class="algo-table-num">{_fmtPrice(r.initial_price)}</td>
            <td class="algo-table-num">{_fmtPrice(r.fill_price)}</td>
            <td class="algo-table-num">{_fmtPrice(r.slippage)}</td>
            <td><span class="hist-pill {_statusClass(r.status)}">{r.status}</span></td>
            <td class="td-mono">{r.mode}</td>
            <td class="td-mono" title={r.broker_order_id ?? ''}>{r.broker_order_id ?? '—'}</td>
            <td>
              {#if _auditHref(r)}
                <a class="hist-audit-link"
                   href={_auditHref(r)}
                   title="Open the audit log filtered to this order's request_id">
                  Audit ↗
                </a>
              {:else}
                <span class="hist-audit-none" title="Legacy row — no request_id was captured at insert">—</span>
              {/if}
            </td>
          </tr>
        {/each}
      </tbody>
    </table>
  </div>
{:else if tab === 'trades'}
  <div class="hist-summary">
    <span class="hist-pill hist-pill-info">
      Total notional: {_fmtInr(tradeNotional)}
    </span>
  </div>
  {#if !loading && tradeRows.length === 0}
    <EmptyState title="No trades match" hint="Try adjusting the date range or filters." icon="search" />
  {/if}
  <div class="hist-table-wrap algo-grid-chrome" style:display={!loading && tradeRows.length === 0 ? 'none' : undefined}>
    <table class="algo-table hist-table">
      <thead>
        <tr>
          <th>Date</th>
          <th>Account</th>
          <th>Segment</th>
          <th>Symbol</th>
          <th>Exchange</th>
          <th class="th-num">Qty</th>
          <th class="th-num">Avg cost</th>
          <th class="th-num">Notional</th>
        </tr>
      </thead>
      <tbody>
        {#each tradeRows as r, i (`${r.date}|${r.account}|${r.symbol}|${i}`)}
          <tr>
            <td class="td-mono">{_fmtDate(r.date)}</td>
            <td class="td-mono">{r.account}</td>
            <td class="td-mono">{r.segment}</td>
            <td class="td-mono">{r.symbol}</td>
            <td class="td-mono">{r.exchange ?? '—'}</td>
            <td class="algo-table-num">{r.qty}</td>
            <td class="algo-table-num">{_fmtPrice(r.avg_cost)}</td>
            <td class="algo-table-num">{_fmtInr(r.notional)}</td>
          </tr>
        {/each}
      </tbody>
    </table>
  </div>
{:else if tab === 'funds'}
  <div class="hist-summary">
    {#if fundsEarliest}
      <span class="hist-pill hist-pill-info">
        Tracking started {_fmtDate(fundsEarliest)}
      </span>
    {:else}
      <span class="hist-pill hist-pill-warn">
        No funds snapshots yet — the daily 15:35 IST capture writes the
        first row tonight.
      </span>
    {/if}
  </div>

  <!-- Backfill — broker-side ledger pull for pre-deploy dates. Kite
       has no programmatic ledger; Dhan does. UI exposes the button
       universally + surfaces the broker-by-broker 501 when the
       adapter isn't wired yet. -->
  <div class="hist-backfill">
    <label class="hist-flbl">Backfill account
      <input bind:value={bfAccount} placeholder="DH3747"
             class="field-input hist-finput" />
    </label>
    <button class="btn-secondary hist-backfill-btn"
            disabled={bfBusy} onclick={runBackfill}>
      {bfBusy ? 'Backfilling…' : 'Pull ledger ↓'}
    </button>
  </div>
  {#if !loading && fundsRows.length === 0}
    <EmptyState title="No funds rows" hint="No data in this date range. Use Pull ledger to backfill Dhan, or wait for the daily capture." icon="chart" />
  {/if}
  <div class="hist-table-wrap algo-grid-chrome" style:display={!loading && fundsRows.length === 0 ? 'none' : undefined}>
    <table class="algo-table hist-table">
      <thead>
        <tr>
          <th>Date</th>
          <th>Account</th>
          <th>Segment</th>
          <th class="th-num">Cash avail</th>
          <th class="th-num" title="Day-over-day Δ on cash_available within this (account, segment) series">Δ vs prior</th>
          <th class="th-num">Opening bal</th>
          <th class="th-num">Debits today</th>
          <th class="th-num">Realised M2M</th>
          <th class="th-num">Net</th>
        </tr>
      </thead>
      <tbody>
        {#each fundsRows as r, i (`${r.date}|${r.account}|${r.segment}|${i}`)}
          <tr>
            <td class="td-mono">{_fmtDate(r.date)}</td>
            <td class="td-mono">{r.account}</td>
            <td class="td-mono">{r.segment}</td>
            <td class="algo-table-num">{_fmtInr(r.cash_available)}</td>
            <td class="algo-table-num {(r.cash_delta ?? 0) > 0 ? 'cell-pos' : (r.cash_delta ?? 0) < 0 ? 'cell-neg' : ''}">
              {r.cash_delta == null ? '—'
                : (r.cash_delta > 0 ? '+' : '') + _fmtInr(r.cash_delta)}
            </td>
            <td class="algo-table-num">{_fmtInr(r.opening_balance)}</td>
            <td class="algo-table-num">{_fmtInr(r.debits_today)}</td>
            <td class="algo-table-num {(r.realised_m2m ?? 0) > 0 ? 'cell-pos' : (r.realised_m2m ?? 0) < 0 ? 'cell-neg' : ''}">{_fmtInr(r.realised_m2m)}</td>
            <td class="algo-table-num">{_fmtInr(r.net)}</td>
          </tr>
        {/each}
      </tbody>
    </table>
  </div>
{:else}
  <!-- pnl tab — "Realized P&L by Expiry". Read-only, no live polling
       (this is closed/historical data), no server-side pagination —
       the endpoint returns the full filtered set in one shot. -->
  <div class="hist-summary">
    <span class="hist-pill hist-pill-info {pnlTotal > 0 ? 'cell-pos' : pnlTotal < 0 ? 'cell-neg' : ''}">
      Total realized: {_fmtInr(pnlTotal)}
    </span>
  </div>
  {#if !loading && pnlRows.length === 0}
    <EmptyState title="No realized P&L rows match" hint="Try widening the expiry range or clearing filters." icon="search" />
  {/if}
  <div class="hist-table-wrap algo-grid-chrome" style:display={!loading && pnlRows.length === 0 ? 'none' : undefined}>
    <table class="algo-table hist-table">
      <thead>
        <tr>
          <th>Account</th>
          <th>Segment</th>
          <th>Type</th>
          <th>Symbol root</th>
          <th>Expiry</th>
          <th class="th-num">Realized P&L</th>
        </tr>
      </thead>
      <tbody>
        {#each pnlRows as r, i (`${r.account}|${r.segment}|${r.instrument_type}|${r.symbol_root}|${r.expiry}|${i}`)}
          <tr>
            <td class="td-mono">{r.account}</td>
            <td class="td-mono">{r.segment}</td>
            <td class="td-mono">{r.instrument_type}</td>
            <td class="td-mono">{r.symbol_root}</td>
            <td class="td-mono">{_fmtDate(r.expiry)}</td>
            <td class="algo-table-num {(r.realized_pnl ?? 0) > 0 ? 'cell-pos' : (r.realized_pnl ?? 0) < 0 ? 'cell-neg' : ''}">
              {_fmtInr(r.realized_pnl)}
            </td>
          </tr>
        {/each}
      </tbody>
    </table>
  </div>
{/if}

{#if tab === 'tradebook'}
  <!-- Option B — pickers in the card header, not this page's own
       free-text filter row. Account/Month/Segment live in `middle`;
       Search + Download + Fullscreen come from CardHeader's own
       CardControls cluster (the standing "Card Action Button Group"
       convention). -->
  <CardHeader title="Tradebook" bind:filter={tbFilter}
    onDownload={() => tbGrid?.exportDataAsCsv({ fileName: 'tradebook.csv' })}
    hideFullscreen={true}>
    {#snippet middle()}
      <div class="hist-pickers">
        <span class="hist-picker-lbl">Account</span>
        <div class="hist-picker-acct">
          <AccountMultiSelect bind:value={tbAccounts} options={_accountOptions}
            placeholder="All accounts" theme="dark" id="tb-account-select" />
        </div>
        <span class="hist-picker-lbl">Month</span>
        <div class="hist-select-wrap hist-picker-month">
          <Select id="tb-month-select" bind:value={tbMonth} options={MONTH_OPTIONS} />
        </div>
        <span class="hist-picker-lbl">Segment</span>
        <div class="hist-select-wrap">
          <Select id="tb-segment-select" bind:value={tbSegment} options={SEGMENT_OPTIONS} />
        </div>
      </div>
    {/snippet}
  </CardHeader>
  {#if !loading && tradebookRows.length === 0}
    <EmptyState title="No tradebook fills match" hint="Try a different account, month, or segment." icon="search" />
  {/if}
  <div class="hist-table-wrap algo-grid-chrome" style:display={!loading && tradebookRows.length === 0 ? 'none' : undefined}>
    <div bind:this={tbEl} class="ag-theme-quartz ag-theme-algo w-full"></div>
  </div>
{/if}

{#if tab === 'ledger'}
  <CardHeader title="Ledger" bind:filter={lgFilter}
    onDownload={() => lgGrid?.exportDataAsCsv({ fileName: 'ledger.csv' })}
    hideFullscreen={true}>
    {#snippet middle()}
      <div class="hist-pickers">
        <span class="hist-picker-lbl">Account</span>
        <div class="hist-picker-acct">
          <AccountMultiSelect bind:value={lgAccounts} options={_accountOptions}
            placeholder="All accounts" theme="dark" id="lg-account-select" />
        </div>
        <span class="hist-picker-lbl">Month</span>
        <div class="hist-select-wrap hist-picker-month">
          <Select id="lg-month-select" bind:value={lgMonth} options={MONTH_OPTIONS} />
        </div>
        <span class="hist-picker-lbl">Segment</span>
        <div class="hist-select-wrap">
          <Select id="lg-segment-select" bind:value={lgSegment} options={SEGMENT_OPTIONS} />
        </div>
      </div>
    {/snippet}
  </CardHeader>
  {#if !loading && ledgerRows.length === 0}
    <EmptyState title="No ledger vouchers match" hint="Try a different account, month, or segment." icon="search" />
  {/if}
  <!-- net_balance is an account-wide running total — meaningful only
       across the full unfiltered series; see _LedgerRow's own
       backend docstring. A Segment-narrowed view still shows each
       row's real net_balance, which will jump around once other-
       segment rows are excluded — this note mirrors that caveat. -->
  {#if lgSegment}
    <div class="hist-ledger-note">Net Balance is an account-wide running total — narrowing by Segment makes it jump between rows.</div>
  {/if}
  <div class="hist-table-wrap algo-grid-chrome" style:display={!loading && ledgerRows.length === 0 ? 'none' : undefined}>
    <div bind:this={lgEl} class="ag-theme-quartz ag-theme-algo w-full"></div>
  </div>
{/if}

{#if (tab === 'orders' || tab === 'trades' || tab === 'tradebook' || tab === 'ledger') && total > LIMIT}
  <div class="hist-pager">
    <button class="btn-secondary text-[0.65rem]" disabled={offset === 0} onclick={pagePrev}>← Prev</button>
    <span class="text-[0.65rem]">Showing {offset + 1}–{Math.min(offset + LIMIT, total)} of {total}</span>
    <button class="btn-secondary text-[0.65rem]" disabled={offset + LIMIT >= total} onclick={pageNext}>Next →</button>
  </div>
{/if}

{/if}

<style>
  /* .hist-error + .hist-empty rules removed — errors converted to
     toasts (slice AO); access-denied panel migrated to EmptyState
     component (slice AE). */

  .hist-filters {
    display: flex; flex-wrap: wrap; gap: 0.55rem;
    align-items: flex-end;
    margin-bottom: 0.7rem;
  }
  .hist-flbl {
    display: flex; flex-direction: column; gap: 0.18rem;
    font-size: var(--fs-xs); font-weight: 700;
    letter-spacing: 0.06em; text-transform: uppercase;
    color: var(--algo-dim);
    font-family: var(--font-numeric);
  }
  .hist-finput {
    width: 9rem;
    padding: 0.32rem 0.5rem;
    background: rgba(15, 23, 42, 0.65);
    border: 1px solid rgba(126, 151, 184, 0.30);
    border-radius: 4px;
    color: var(--algo-slate);
    font-family: var(--font-numeric);
    font-size: var(--fs-lg);
  }
  /* Sizes the Select.svelte dropdowns (Segment / Type, pnl tab) to the
     same width as the plain .hist-finput text inputs in this same
     filter row — Select's own root is width:100% of its parent. */
  .hist-select-wrap { width: 9rem; }

  .hist-summary {
    display: flex; gap: 0.4rem; flex-wrap: wrap;
    margin-bottom: 0.5rem;
  }
  .hist-pill {
    display: inline-block;
    padding: 0.18rem 0.55rem;
    border-radius: 999px;
    font-family: var(--font-numeric);
    font-size: var(--fs-sm); font-weight: 700;
    letter-spacing: 0.05em;
    background: rgba(15, 23, 42, 0.55);
    border: 1px solid rgba(126, 151, 184, 0.30);
    color: var(--algo-slate);
  }
  .hist-pill.st-ok      { background: rgba(74, 222, 128, 0.15);  border-color: rgba(74,222,128,0.5);  color: var(--c-long); }
  .hist-pill.st-err     { background: rgba(248, 113, 113, 0.15); border-color: rgba(248,113,113,0.5); color: #fca5a5; }
  .hist-pill.st-warn    { background: rgba(251, 191, 36, 0.15);  border-color: rgba(251,191,36,0.5);  color: var(--c-action); }
  .hist-pill.st-pending { background: rgba(34, 211, 238, 0.13);  border-color: rgba(34,211,238,0.45); color: var(--algo-cyan-text); }
  .hist-pill-info       { background: rgba(34, 211, 238, 0.13);  border-color: rgba(34,211,238,0.45); color: var(--algo-cyan-text); }
  .hist-pill-warn       { background: rgba(251, 191, 36, 0.12);  border-color: rgba(251,191,36,0.4);  color: var(--c-action); }

  /* Chrome delegated to .algo-grid-chrome class on each element. */
  .hist-table-wrap {
    overflow-x: auto;
    margin-bottom: 0.6rem;
  }
  .hist-table {
    width: 100%;
  }
  .hist-table th {
    text-align: left;
    padding: 0.42rem 0.6rem;
    background: rgba(15, 23, 42, 0.65);
    color: var(--text-muted);
    font-weight: 800;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    border-bottom: 1px solid var(--algo-amber-border-soft);
    white-space: nowrap;
  }
  .hist-table th.th-num { text-align: right; }
  .hist-table td {
    padding: 0.38rem 0.6rem;
    white-space: nowrap;
  }
  .hist-table td.td-mono { font-family: var(--font-numeric); font-size: var(--fs-sm); }
  .hist-empty-row {
    padding: 2rem; text-align: center;
    color: var(--algo-dim); font-style: italic;
  }

  .hist-side {
    display: inline-block;
    padding: 0.05rem 0.4rem;
    border-radius: 3px;
    font-size: var(--fs-2xs);
    font-weight: 800;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    font-family: var(--font-numeric);
  }
  .hist-side-buy  { background: rgba(74, 222, 128, 0.15);  color: var(--c-long); border: 1px solid rgba(74,222,128,0.45); }
  .hist-side-sell { background: rgba(248, 113, 113, 0.15); color: #fca5a5; border: 1px solid rgba(248,113,113,0.45); }

  .cell-pos { color: var(--c-long); }
  /* 2026-09-28 audit fix — "History grid uses a different red for
     negative P&L than everywhere else". This page's .cell-pos was
     moved to var(--c-long) in the earlier off-white→white token sweep
     (73140a20) but .cell-neg was missed, left on the off-token
     #fca5a5 (--algo-red-text-bright, a lighter pink) instead of the
     canonical --c-short (--algo-red, #f87171) every other P&L surface
     uses. Scoped to cash_delta/realised_m2m cells only — .hist-side-sell
     (the BUY/SELL pill's own text color, a few lines up) is a
     deliberately different, unrelated role and is left untouched. */
  .cell-neg { color: var(--c-short); }

  /* Per-row Audit link in Orders tab — drill-through to /admin/audit
     filtered by request_id. */
  .hist-audit-link {
    display: inline-block;
    padding: 0.1rem 0.45rem;
    font-size: var(--fs-xs);
    font-weight: 700;
    letter-spacing: 0.06em;
    color: var(--algo-cyan-text);
    background: rgba(34, 211, 238, 0.10);
    border: 1px solid rgba(34, 211, 238, 0.40);
    border-radius: 3px;
    text-decoration: none;
    font-family: var(--font-numeric);
  }
  .hist-audit-link:hover {
    background: var(--c-info-22);
    border-color: rgba(34, 211, 238, 0.75);
    color: #a5f3fc;
  }
  .hist-audit-none {
    font-size: var(--fs-sm); color: rgba(126, 151, 184, 0.55);
    font-family: var(--font-numeric);
  }

  /* Backfill row on Funds tab. */
  .hist-backfill {
    display: flex; gap: 0.55rem; align-items: flex-end; flex-wrap: wrap;
    margin-bottom: 0.55rem;
    padding: 0.5rem 0.7rem;
    background: rgba(15, 23, 42, 0.40);
    border: 1px dashed rgba(126, 151, 184, 0.30);
    border-radius: 4px;
  }
  .hist-backfill-btn {
    padding: 0.35rem 0.8rem;
    font-size: var(--fs-lg); font-weight: 700;
  }
  .hist-pager {
    display: flex; align-items: center; gap: 0.6rem;
    color: var(--algo-slate);
  }

  /* Tradebook / Ledger picker row — CardHeader `middle` zone, matching
     the Historical Performance container's Account + Month + Segment
     placement convention ("Option B"), not this page's own
     .hist-filters free-text row above. */
  .hist-pickers {
    display: flex; flex-wrap: wrap; align-items: center; gap: 0.4rem;
  }
  .hist-picker-lbl {
    font-size: var(--fs-xs); font-weight: 700;
    letter-spacing: 0.06em; text-transform: uppercase;
    color: var(--algo-dim);
    font-family: var(--font-numeric);
  }
  .hist-picker-acct { width: auto; }
  .hist-picker-month { width: 8rem; }

  .hist-ledger-note {
    font-size: var(--fs-xs);
    color: var(--c-action);
    margin-bottom: 0.4rem;
    font-style: italic;
  }
</style>
