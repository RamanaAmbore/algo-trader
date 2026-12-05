<script>
  import { onDestroy, onMount, untrack } from 'svelte';
  import { parseLogLineTime, parseLogLineDate, logTime, formatDualTz, executionMode, visibleInterval, withGuard } from '$lib/stores';
  import {
    fetchRecentAgentEvents, fetchSimEvents,
    fetchSimTicks, fetchAdminLogs, fetchBrokerConnectionEvents, fetchAlgoOrdersRecent,
    fetchOrders, cancelOrder, reconcileSingleOrder, fetchOrderEvents, fetchGtts,
    fetchAlertsHistory,
  } from '$lib/api';
  import NewsList from '$lib/NewsList.svelte';
  import { priceFmt, aggCompact } from '$lib/format';
  import { matchGtts } from '$lib/data/gttMatch.js';
  import { formatSymbol } from '$lib/data/decomposeSymbol';
  import UnifiedLog from '$lib/UnifiedLog.svelte';
  import AccountMultiSelect from '$lib/AccountMultiSelect.svelte';
  import { chipsFromJson, parseJsonObject } from '$lib/logChips';
  import ChartModal from '$lib/ChartModal.svelte';
  import SymbolPanel from '$lib/SymbolPanel.svelte';
  import SymbolContextMenu from '$lib/SymbolContextMenu.svelte';
  import { openActivityModal } from '$lib/stores';
  import { isDraftOrderRow } from '$lib/data/draftOrderRow.js';
  import AlgoTabs from '$lib/AlgoTabs.svelte';
  import ActivityAccountSelect from '$lib/ActivityAccountSelect.svelte';
  import CardHeader from '$lib/CardHeader.svelte';
  import { accountDisplayOrder, sortAccountsBy } from '$lib/data/accountSort.js';
  import { noteOrderPollFills } from '$lib/data/orderFillDetector.js';
  import { csvEscape, downloadCsv } from '$lib/utils/csvExport.js';
  import { userRole, userCaps, hasCap } from '$lib/rbac';
  import { groupPropFor } from '$lib/data/pulseDetached.svelte.js';
  import { isSymbolInWatchlist } from '$lib/data/watchlistContextActions.js';
  import { isSharedContextAction, dispatchSharedContextAction } from '$lib/data/symbolContextDispatch.js';
  import { cachedRead, cachedWrite, TTL } from '$lib/data/persistentCache.js';

  // mode (sim/paper/live/shadow/replay): when set, auto-flips logTab to
  // the mapped tab AND auto-applies the matching order filter — sim →
  // simulator tab; everything else → order tab filtered to that mode.
  /** @type {{
   *   heightClass?: string,
   *   tabs?: string[],
   *   defaultTab?: string,
   *   simScope?: boolean,
   *   pollMs?: number,
   *   cmdHistory?: Array<{status: string, message: string, fields?: Record<string,string>, time: string}>,
   *   onTabChange?: (tab: string) => void,
   *   mode?: string | null,
   *   gateByMode?: boolean,
   *   statusFilter?: 'all'|'open'|'complete'|'rejected'|'cancelled',
   *   symbolFilter?: Set<string> | null,
   *   accountFilter?: string[],
   *   hideInlineAccountFilter?: boolean,
   *   availableAccounts?: string[],
   *   multiColumn?: boolean,
   *   levelFilter?: 'all'|'error'|'warning'|'info',
   *   activeTab?: string,
   *   context?: 'page'|'card'|'card-wide'|'modal',
   *   label?: string,
   *   onRefresh?: (() => void) | null,
   *   refreshLoading?: boolean,
   *   onDownload?: (() => void) | null,
   *   onClose?: (() => void) | null,
   *   isTall?: boolean,
   * }} */
  let {
    heightClass = 'flex-1 min-h-0',
    // Canonical order (2026-10-18 re-sequence): Orders → Agents → Alerts →
    // System → Conn → Console → Simulator → News — mirrors `_ALL_TABS`
    // below exactly. Groups "what the trading system did" (order/agent/
    // alerts), then "infra health" (system/conn), then "what the operator
    // did" (console — renamed from Terminal), then simulator (a distinct
    // non-live mode), with news last (passive reference). Every LogPanel
    // mount inherits this default — drop the explicit `tabs=` prop at
    // callsites unless a page genuinely needs a subset. `alerts` was added
    // 2026-10-13 (CardHeader/Activity-panel consistency sweep) — it was
    // previously missing from this default array, which was the actual
    // root cause of every non-Automation embedding site lacking the
    // Alerts tab despite it being a real, fully-functional tab (gated
    // independently by the view_audit cap check in VISIBLE_TABS below,
    // regardless of whether it's listed here).
    tabs        = ['order','agent','alerts','system','conn','console','simulator','news'],
    defaultTab  = 'order',
    simScope    = false,
    // Default matches the `polling.fast_ms` registry setting's own default
    // (backend/shared/helpers/settings.py) — a static literal, not a
    // settings-driven read, same rationale as OrderBook.svelte's own
    // pollMs default (see its JSDoc). Every real mount of LogPanel today
    // goes through ActivityLogSurface.svelte, which now shares this same
    // 5000 default and always passes `{pollMs}` explicitly (2026-10-02
    // fix — ActivityLogSurface.svelte's own default was previously 3000,
    // shadowing this value end-to-end; both now agree).
    pollMs      = 5000,
    cmdHistory  = [],
    onTabChange = () => {},
    mode        = /** @type {string | null} */ (null),
    // When true (default), all activity tabs are scoped to the current
    // executionMode from the global store. Set to false on surfaces that
    // deliberately want a cross-mode view (e.g. dashboard UnifiedLog).
    gateByMode  = true,
    // Optional status filter from the /orders page counter cards.
    // 'all' (default) shows every row; any other value narrows to rows
    // whose status matches (case-insensitive). 'open' also matches
    // 'TRIGGER PENDING'.
    statusFilter = /** @type {'all'|'open'|'complete'|'rejected'|'cancelled'} */ ('all'),
    // Slice 7g — optional symbol scope. When non-null, the Order tab
    // narrows rows to those whose tradingsymbol is in the Set
    // (UPPER). Null = no symbol filter (every row passes). Used by
    // /orders + ActivityLogModal callers to thread the global
    // strategy filter into the order grid.
    symbolFilter = /** @type {Set<string> | null} */ (null),
    /**
     * Optional external account filter — used by ActivityLogModal so
     * the account dropdown can live in the modal header instead of
     * the tab row. When provided (bindable), LogPanel reads + writes
     * through this prop; when omitted, LogPanel falls back to its
     * internal $state and renders the inline dropdown.
     * @type {string[] | undefined}
     */
    accountFilter = $bindable(/** @type {string[] | undefined} */ (undefined)),
    /**
     * Hide the inline account dropdown in the tab row. Set by
     * ActivityLogModal which renders its own copy in the modal
     * header. Other mounts (orders strip, console, etc.) leave this
     * false and keep the inline behaviour.
     */
    hideInlineAccountFilter = false,
    /**
     * Optional bindable — receives the list of accounts present in
     * the current order rows so parents (ActivityLogModal) can show
     * a matching dropdown without re-deriving the list themselves.
     * @type {string[] | undefined}
     */
    availableAccounts = $bindable(/** @type {string[] | undefined} */ (undefined)),
    /**
     * Enable CSS multi-column flow for the Agents / Console / System /
     * Conn tabs on wide containers. Operator: "make agents, terminal,
     * system, conn lines on desktop, I want two lines in a single row
     * as there is more width available, similar to market news in
     * dashboard." Same magazine-style `column-count` NewsList uses.
     * Falls back to 1 column under 900px container width.
     */
    multiColumn = false,
    /**
     * Log-level filter applied to the active tab. Default 'all' keeps
     * pre-filter behaviour for callsites that don't pass the prop;
     * ActivityLogSurface defaults to 'error' so the Activity surfaces
     * land on actionable rows. When set, System / Conn rows are
     * filtered by line-start `(ERROR|WARNING|INFO|DEBUG)` token;
     * Agent rows by their event_type mapping; Order rows by status.
     *
     * PARKED (2026-10-02, 6D audit): the operator-facing control to
     * change this value (`.act-level-sel` dropdown) was removed in
     * commit 9ba89918 (2026-07-22, "tabs now scroll freely on
     * mobile") and never reintroduced anywhere. This prop/filtering
     * logic still works correctly (all 4 bind sites below still pass
     * real values), it's just permanently stuck at each caller's own
     * default with no way for an operator to change it live. Decision
     * deferred: either restore a control for it, or retire the prop +
     * its bind sites + `activity-panel.spec.ts`'s now-stale
     * `.act-level-sel` visibility assertions. Not fixed in this pass —
     * revisit explicitly before touching this again.
     */
    levelFilter = $bindable(/** @type {'all'|'error'|'warning'|'info'} */ ('all')),
    /**
     * Bindable — mirrors the internally-active tab id so parents
     * (ActivityLogSurface, ActivityLogModal, /activity page) can
     * derive filter visibility without duplicating tab logic.
     * One-way: LogPanel writes logTab → activeTab. Parents must NOT
     * write back or they'll fight with internal tab-click state.
     */
    activeTab = $bindable(/** @type {string} */ ('')),
    /**
     * Surface context — passed through from ActivityLogSurface.
     * Used to suppress the Fullscreen button when already in modal context.
     * @type {'page'|'card'|'card-wide'|'modal'}
     */
    context = /** @type {'page'|'card'|'card-wide'|'modal'} */ ('page'),
    /** Optional label shown in the tab row as a leading chip (e.g. "ACTIVITY").
     *  When provided, the tab row renders its own label + separator + card buttons.
     *  When empty (default), existing mounts get zero new chrome. */
    label           = /** @type {string} */ (''),
    /** Refresh callback — rendered as a button in lp-card-btns when provided. */
    onRefresh       = /** @type {(() => void) | null} */ (null),
    /** Bindable refresh-loading spinner state. */
    refreshLoading  = $bindable(false),
    /** Download callback — rendered as a button in lp-card-btns when provided. */
    onDownload      = /** @type {(() => void) | null} */ (null),
    /** Close callback — used in modal context to render a close button. */
    onClose         = /** @type {(() => void) | null} */ (null),
    /** Whether the panel body is in the tall (expanded) state. Bindable so
     *  parents can override the parent container height when expanded. */
    isTall          = $bindable(false),
  } = $props();

  // Line-level helpers shared by every text-log tab (System, Conn).
  // Reused inside the derived row arrays so the filter runs once per
  // poll, not per render.
  function _lineLevel(/** @type {string} */ line) {
    const m = String(line || '').match(/-\s*(ERROR|WARN(?:ING)?|INFO|DEBUG)\b/i);
    if (!m) return 'info';
    const t = m[1].toUpperCase();
    if (t === 'ERROR') return 'error';
    if (t.startsWith('WARN')) return 'warning';
    return 'info';
  }
  function _lineMatchesLevel(/** @type {string} */ line) {
    // Treat anything outside {error, warning, info} as no-filter so a
    // prop default that didn't propagate (undefined / null / typo)
    // can't silently drop every conn_service row to a "no entries"
    // empty state. Operator: "conn tab does not have rows displayed."
    if (levelFilter !== 'error' && levelFilter !== 'warning' && levelFilter !== 'info') {
      return true;
    }
    return _lineLevel(line) === levelFilter;
  }
  // Match Kite/Dhan/Groww account patterns inside free-text logs —
  // e.g. `[ZG0790]`, `'DH3747'`, `account=ZJ6294`, `GR87DF`. Returns
  // the first match found or null when the line carries no account
  // context (e.g. a startup/shutdown log).
  function _lineAccount(/** @type {string} */ line) {
    const m = String(line || '').match(/\b([A-Z]{2}[0-9A-Z]{4})\b/);
    return m ? m[1] : null;
  }
  function _lineMatchesAccount(/** @type {string} */ line, /** @type {string[]} */ filter) {
    if (!filter || filter.length === 0) return true;
    const acct = _lineAccount(line);
    // No detectable account = broadcast event (e.g. KiteTicker connect
    // log) — keep visible so the operator doesn't lose context when
    // the filter is set.
    if (!acct) return true;
    return filter.includes(acct);
  }

  // intentional: defaultTab seeds the active tab; $effect below re-syncs on prop changes
  // svelte-ignore state_referenced_locally
  let logTab = $state($state.snapshot(defaultTab));
  // Re-sync logTab whenever the parent updates defaultTab (e.g. /automation
  // calling runInSim flips defaultTab to 'simulator'). Read logTab via
  // untrack() so the operator's own tab clicks (setTab → logTab = id)
  // don't re-trigger this effect — without untrack the comparison sees
  // the new tab, decides it differs from defaultTab, and slams the
  // tab back to 'order' (or whatever defaultTab was). Result was that
  // clicking Agents / Console / Ticks etc. inside any LogPanel mount
  // immediately reverted to the Orders tab.
  $effect(() => {
    if (defaultTab && defaultTab !== untrack(() => logTab)) logTab = defaultTab;
  });
  // Mirror logTab → activeTab (one-way only). Parents read this to derive
  // filter visibility; they MUST NOT write back or they'd fight with
  // internal tab-click state.
  $effect(() => { activeTab = logTab; });

  // ── Card button group state ───────────────────────────────────────────
  let _searchQuery = $state('');
  let _expanded    = $state(false);

  // Mode → tab + filter mapping. When the parent passes `mode`, we
  // auto-switch the Order-tab filter chip AND (for sim) flip to the
  // simulator tab so an operator selecting SIM in the navbar lands on
  // the price-tick stream automatically.
  //
  // Fires ONLY on mode CHANGE (tracked via _lastMode), not on every
  // logTab change. Without the gate, manually picking a different tab
  // while mode='sim' would retrigger this $effect (it reads logTab in
  // the condition), see mode is still 'sim', and slam logTab back to
  // 'simulator' — locking the operator on one tab.
  let _lastMode = $state(/** @type {string | null} */ (null));
  // One-shot (plain var, not $state — write-once/read-once bookkeeping,
  // never rendered): the `mode` prop's value at the moment the Tier-2
  // hydrate IIFE ran (see below), `undefined` until that IIFE sets it.
  // Consumed on THIS effect's first real run to decide whether the
  // stale-rows clear below is actually needed — a real caller
  // (ReplayPanel.svelte passes `mode="replay"` on initial mount) depends
  // on the mode→tab/filter ROUTING branches running unconditionally on
  // first mount, so the hydrate fix must only ever skip the CLEAR, never
  // the routing — see the hydrate IIFE's own comment for the full
  // rationale.
  let _hydratedForMode;
  $effect(() => {
    if (!mode) return;
    if (mode === _lastMode) return;
    // Only the very first time this effect's clearing logic would run
    // (_lastMode still at its initial `null`) AND only when the current
    // `mode` matches what the hydrate IIFE actually saw — the hydrated
    // orderRows/agentLog/simLog are already correct for THIS mode, so
    // wiping them would just reintroduce the exact blank-flash the
    // Tier-2 hydrate exists to remove. Any later genuine mode change
    // (including a flip back to the same value after visiting another
    // mode) clears normally.
    const skipClear = _lastMode === null && mode === _hydratedForMode;
    _lastMode = mode;
    // Clear stale in-memory rows on mode switch so the chip filter
    // doesn't briefly render wrong-mode rows before the next poll
    // lands. Each stream refetches immediately via _every() / the
    // poll cadence — no functional gap, just no flash of stale data.
    if (!skipClear) {
      orderRows = [];
      agentLog  = [];
      simLog    = [];
    }
    if (mode === 'sim') {
      orderModeFilter = 'sim';
      if (tabs.includes('simulator')) logTab = 'simulator';
    } else if (['paper','live','shadow','replay'].includes(mode)) {
      orderModeFilter = /** @type {any} */ (mode);
      if (tabs.includes('order')) logTab = 'order';
    }
  });

  // ── Internally-fetched data streams ──────────────────────────────────
  // Each callsite previously polled these endpoints itself and passed the
  // arrays in as props — we now fetch once per LogPanel instance, on the
  // same cadence (`pollMs`), so a page mounting a LogPanel doesn't have to
  // wire up four independent loaders. Order tab still uses UnifiedLog
  // (already centralised).
  let orderRows   = $state(/** @type {any[]} */ ([]));   // for Console tab embedding
  let orderEvents = $state(/** @type {any[]} */ ([]));   // order lifecycle event log
  let gttRows     = $state(/** @type {any[]} */ ([]));   // broker GTT list for the order log
  let agentLog    = $state(/** @type {any[]} */ ([]));
  let systemLog   = $state(/** @type {string[]} */ ([]));
  let connEvents  = $state(/** @type {any[]} */ ([]));
  let simLog      = $state(/** @type {any[]} */ ([]));
  let alertsLog   = $state(/** @type {any[]} */ ([]));   // AlertEvent rows (agent-fire history)

  // ── Tier-2 hydrate-and-persist ───────────────────────────────────────
  // The reload/tab-switch SWR extension (`createDataStore`, Tier-1 $state
  // + Tier-2 localStorage) isn't a clean fit for this component's own
  // streams: the mode-switch-wipe $effect above clears state right after
  // mount, `_loadAgents`'s fetcher branches on `wantSim` (not key-stable),
  // and `_loadOrders`/`_loadAlerts` use `Promise.allSettled`/try-catch
  // without throwing on partial failure (keep-last-good is already
  // hand-rolled per-stream here — OrderBook.svelte's own order-book merge
  // moved into a real `createDataStore` instead, since its fetcher is
  // key-stable and can throw cleanly on partial failure). Instead: a
  // lightweight, per-component-instance
  // read-before-first-fetch + write-on-success pair directly against
  // `persistentCache.js`'s localStorage-backed cache — just enough to
  // paint last-good rows on a hard reload instead of blank/"Loading…",
  // with none of createDataStore's generation-guard/fetcher-must-throw
  // machinery this shape doesn't need.
  //
  // Keys encode the SAME discriminator each tab's own fetcher branches
  // on, so a cache hit can never mix sim/live or wrong-mode rows:
  //   - order tab (orderRows/orderEvents/gttRows, bundled as one entry —
  //     `_loadOrders` fetches all three together) keyed by the `mode`
  //     prop, mirroring the mode-switch-wipe effect's own clear scope.
  //   - agent tab keyed by `wantSim` (the same boolean `_loadAgents`
  //     computes from `simScope`/`gateByMode`+executionMode).
  //   - alerts tab has no discriminator (`_loadAlerts` always fetches the
  //     same params) — a single constant key.
  function _logOrderTabCacheKey() {
    return `log.order.${mode ?? 'none'}`;
  }
  function _logAgentTabCacheKey(/** @type {boolean} */ wantSim) {
    return `log.agent.${wantSim ? 'sim' : 'real'}`;
  }
  const _LOG_ALERTS_CACHE_KEY = 'log.alerts';

  function _persistOrderTabCache() {
    cachedWrite(_logOrderTabCacheKey(), { orderRows, orderEvents, gttRows }, TTL.minute);
  }
  function _persistAgentTabCache(/** @type {boolean} */ wantSim) {
    cachedWrite(_logAgentTabCacheKey(wantSim), agentLog, TTL.minute);
  }
  function _persistAlertsCache() {
    cachedWrite(_LOG_ALERTS_CACHE_KEY, alertsLog, TTL.minute);
  }

  // Synchronous read, BEFORE onMount's first fetch (this runs as part of
  // the component's own synchronous setup, which always completes before
  // any onMount callback fires).
  //
  // `allowStale` (2026-12 "UI goes blank on tab return" fix, same shared
  // persistentCache option createDataStore's cold start uses): these
  // entries are written with `TTL.minute` (15 min), so a deploy-reload
  // deferred to tab-return after an off-hours absence found them expired
  // and every tab came up empty until its first fetch. Log rows are
  // append-only history, each carrying its own timestamp, so serving an
  // older snapshot as last-known-good while `_guarded()` refetches is
  // safe — the rows' own times ARE the staleness marker.
  (function _hydrateLogPanelTier2() {
    try {
      const orderCached = cachedRead(_logOrderTabCacheKey(), { allowStale: true });
      const ov = orderCached?.value;
      if (ov && typeof ov === 'object') {
        if (Array.isArray(ov.orderRows))   orderRows   = ov.orderRows;
        if (Array.isArray(ov.orderEvents)) orderEvents = ov.orderEvents;
        if (Array.isArray(ov.gttRows))     gttRows     = ov.gttRows;
      }
      // Same `wantSim` computation _loadAgents uses — see that function.
      const _wantSimAtInit = simScope || (gateByMode && $executionMode === 'sim');
      const agentCached = cachedRead(_logAgentTabCacheKey(_wantSimAtInit), { allowStale: true });
      if (Array.isArray(agentCached?.value)) agentLog = agentCached.value;
      const alertsCached = cachedRead(_LOG_ALERTS_CACHE_KEY, { allowStale: true });
      if (Array.isArray(alertsCached?.value)) alertsLog = alertsCached.value;
    } catch { /* localStorage unavailable (SSR / private mode) */ }
    // Record the mode this hydration ran under — NOT `_lastMode` itself.
    // The mode-switch-wipe $effect above reads `_hydratedForMode` to
    // decide whether to SKIP ONLY its stale-rows clear on its first real
    // run (the hydrated rows are already correct for this exact mode);
    // its mode→tab/filter ROUTING branches (orderModeFilter/logTab) still
    // run unconditionally on that same first run, exactly as before this
    // change — a real caller (ReplayPanel.svelte passes `mode="replay"`
    // on initial mount, confirmed via grep for the `{mode}` prop-shorthand
    // pattern, which an earlier `mode=` literal-only grep missed) depends
    // on that routing firing on first mount, not only on a later change.
    _hydratedForMode = mode;
  })();

  // ── Alerts tab capability gate ──────────────────────────────────────
  // The 'alerts' tab (folded in from the retired /admin/alerts page,
  // 2026-10 nav restructure) must stay invisible to operators who lack
  // the view_audit capability, independent of whichever surface this
  // LogPanel instance happens to be mounted on.
  //
  // Reads $userCaps/$userRole directly inside this $derived — NOT
  // bridged through an intermediate $state+$effect pair. That bridge
  // (removed 2026-10) started at an initial wrong value ([] / 'partner')
  // and only corrected one render tick later once the $effect fired —
  // the exact anti-pattern CLAUDE.md's "Reactive safety" section warns
  // against for any $derived that touches a legacy store. Measured
  // empirically: the one-tick gap is not independently observable via
  // black-box testing once $userCaps/$userRole have already resolved
  // (Svelte flushes the correcting $effect before anything can read a
  // stale frame), so this change is defence-in-depth / established-
  // pattern hygiene rather than a confirmed fix for a specific reported
  // symptom. It DOES close one genuinely live, non-self-healing hazard:
  // the one-way force-flip effect below (~line 1110) still flips away
  // from 'alerts' to 'agent' whenever _canViewAlerts is false at mount
  // and never flips back — reading the stores directly here removes
  // the ONE extra render-tick window in which that could fire for a
  // reason that wasn't already true before this change. The real,
  // still-live hazard is a genuinely cold page load racing the FIRST
  // /whoami resolution of the session (caps genuinely not yet loaded,
  // not a Svelte-internal lag) — unaffected by this change; see the
  // Derivatives `logTabHint="agent"` comment (admin/derivatives/
  // +page.svelte) for why that workaround stays.
  // `$store` reads inside $derived compile to a synchronous,
  // always-tracked subscription (no intermediate $state) — same
  // pattern already relied on at `+layout.svelte:636`
  // (`_canViewPersistMode`, the identical view_audit capability) and
  // the CLAUDE.md-documented CRITICAL fix in `PageHeaderActions.svelte`
  // (`_effectiveAccount`). Do NOT reintroduce a $state+$effect bridge
  // here.
  const _canViewAlerts = $derived(hasCap('view_audit', $userCaps, $userRole));

  // Derived row arrays for the keyed {#each} renderers below —
  // operator-visible benefit: text selection inside an agent /
  // sim / system row is no longer wiped on every poll (audit
  // defect #11 — the old @html-joined-string approach destroyed
  // DOM identity per row). Each entry carries a stable `key` so
  // Svelte can diff per row; the `html` string is the same as
  // _logRow() output but wrapped one DOM node at a time.
  // Full DEBUG..CRITICAL vocabulary — same ordering/names as the
  // min_level filtering concept event_agents.py's real seeded agents
  // already use server-side (reused here, not reinvented).
  const _LOG_LEVELS = ['debug', 'info', 'warning', 'error', 'critical'];

  // Map an agent event_type → log level so the header level filter
  // applies the same semantics across tabs. action_failed = error,
  // cooldown = warning, action_success / fired = info.
  //
  // Sprint G addendum (`debug(x)` CLI statement) — `debug(x)` compiles to
  // the `log` action (renamed from `emit_log`, Sprint [grammar-unify])
  // with `level="debug"`. `execute()`'s
  // success path (`_log_action_success`) writes EVERY action's resolved
  // `params` dict verbatim into `AgentEvent.detail` regardless of action
  // type — so for a log/debug(x) fire specifically, the parsed
  // detail's `.level` carries the real level ("debug", or whatever the
  // operator set, incl. a future "critical"). That explicit value is
  // checked FIRST, before falling back to the coarser event_type
  // heuristic every other action type still relies on (those never set
  // `detail.level`). `detail` is a JSON-ENCODED STRING (AgentEventInfo.detail,
  // backend/api/routes/agents.py), not a parsed object — `parseJsonObject`
  // (shared with the account filter below and the Alerts tab, $lib/logChips)
  // handles the null/empty/non-JSON/truncated cases (2026-10-18 fix — this
  // used to read `e.detail.level` directly, always undefined since `detail`
  // is a string).
  //
  // KNOWN TRADE-OFF: a `debug(x)` fire will now be hidden by the default
  // Level filter (which hides 'debug' by default) in cases where it was
  // previously visible ONLY because this exact parse bug made `explicit`
  // always empty, silently bypassing the debug-hide default via the
  // event_type heuristic's 'info' fallback. The Level chip-row UI that
  // would let an operator re-enable 'debug' was already removed in a past
  // cleanup (see the Kind-filter-removal comment below) — there is
  // currently no live control to unhide debug rows. Flagged for the
  // operator; not fixed here (out of this item's scope).
  function _agentLevel(/** @type {any} */ e) {
    const detail = parseJsonObject(e?.detail);
    const explicit = String(detail.level || '').toLowerCase();
    if (_LOG_LEVELS.includes(explicit)) return explicit;
    const t = (e?.event_type || '').toLowerCase();
    if (t.includes('fail') || t.includes('error') || t.includes('reject')) return 'error';
    if (t.includes('cool') || t.includes('warn') || t.includes('skip'))    return 'warning';
    return 'info';
  }
  // Severity-chip letter code ('d'|'i'|'w'|'e') for a resolved level —
  // 'critical' shares the 'e' (error) visual tier since no 5th chip
  // style exists today (scoped minimal — see _levelChipHtml/app.css
  // .lv-* rules); the filter still treats critical as its own bucket.
  function _agentLevelChipCode(/** @type {string} */ level) {
    if (level === 'debug')   return 'd';
    if (level === 'warning') return 'w';
    if (level === 'error' || level === 'critical') return 'e';
    return 'i';
  }
  // Kind filter (agent/alert/bracket/template bucket) and its
  // `_agentKindBucket()` resolver were removed entirely (2026-10-18) —
  // the Kind chip-row UI was already removed in a past cleanup with no
  // plan to restore it, leaving a filter control with literally no way
  // to change it back from a bad persisted localStorage value, and the
  // underlying field-shape bug (reading `e.agent_kind` instead of the
  // parsed `detail.agent_kind`) meant it always evaluated to "no match"
  // for any non-'all' persisted value — a filter with no UI serves no
  // purpose even once "fixed". See CLAUDE.md's dead-code-removal guidance.
  // Human-readable detail-field rendering (Agents tab, previously not
  // rendered at all; Alerts tab, previously raw unparsed JSON) now goes
  // through the shared `chipsFromJson()` ($lib/logChips, same chip
  // formatter the Order-tab/trigger_condition rendering already uses)
  // instead of a parallel local formatter — avoids introducing a NEW SSOT
  // violation while fixing this one. `agent_kind` is excluded — it's
  // plumbing for the (now-removed) Kind filter, not operator-useful
  // context. `chipsFromJson` already falls back to the escaped raw string
  // on parse failure (e.g. Alerts' own `detail` truncated to 240 chars
  // server-side can cut a JSON string off mid-object), so the detail
  // never silently disappears the way a stricter parse-or-empty would.
  const _DETAIL_CHIP_OPTS = { exclude: ['agent_kind'] };
  // ── Search helper ────────────────────────────────────────────────────
  // Text-match predicate for the card button group search. Strips HTML tags
  // from the row's `.html` string so the search works on visible text, not
  // on class names or SVG attribute noise.
  function _rowMatchesSearch(/** @type {string} */ html) {
    if (!_searchQuery) return true;
    const q = _searchQuery.toLowerCase();
    // Strip HTML so "AGENT" doesn't match a class name like "log-agent-success".
    const text = html.replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').toLowerCase();
    return text.includes(q);
  }

  const _agentRows = $derived.by(() => {
    return agentLog.slice()
      .filter(e => {
        // Deliberately NOT ANDing the old parked `levelFilter` prop here
        // (unlike _sysRows/_connEventRows, which still use it) — it's an
        // exact-match single-value filter with no live operator control
        // (see its own doc comment above: "PARKED... decision deferred"),
        // and every real mount (ActivityLogSurface) defaults it to
        // 'warning', which would silently neuter the new Level/Kind
        // filters below to warning-only on every page. The new filters
        // are the Agents tab's real, operator-facing level control now.
        if (!_agentLevelFilter.has(_agentLevel(e))) return false;
        // Kind filter removed (2026-10-18) — see the Kind-filter-removal
        // comment above / the Kind-filter-state removal further below
        // (_AGENT_KIND_TABS etc. no longer exist).
        // Account filter — AgentEventInfo carries no top-level `account`
        // field (confirmed against backend/api/routes/agents.py's own
        // struct def); when present, it's nested inside the JSON-encoded
        // `detail` string under the action's own params (e.g. order
        // actions set `account`). Rows with no account in `detail` are a
        // broadcast/schedule-only fire — kept visible, matching the same
        // "no detectable account = keep visible" convention
        // `_lineMatchesAccount` already uses for the System tab.
        if (orderAccountFilter.length > 0) {
          const acct = parseJsonObject(e.detail).account;
          if (acct && !orderAccountFilter.includes(String(acct))) return false;
        }
        return true;
      })
      .sort((a, b) => _tsKey(b.timestamp) - _tsKey(a.timestamp))
      .map((e, i) => {
        const cls = e.event_type === 'action_failed'  ? 'log-agent-failed'
                  : e.event_type === 'action_success' ? 'log-agent-success'
                  : e.event_type === 'cooldown'        ? 'log-agent-cooldown'
                  : 'log-agent-default';
        const cond = chipsFromJson(e.trigger_condition) || '';
        // Render the detail's own useful fields too — for schedule-only /
        // DO-action-only fires, `trigger_condition` is empty, which used
        // to produce a bare event name with zero context (operator-
        // flagged). Shared with the Alerts tab's own detail rendering via
        // the same `chipsFromJson` call (2026-10-18) — see
        // `_DETAIL_CHIP_OPTS`'s own comment above.
        const detailHtml = chipsFromJson(e.detail, _DETAIL_CHIP_OPTS) || '';
        const content = detailHtml ? `${cond}${cond ? ' ' : ''}${detailHtml}` : cond;
        const tag  = _humanizeEventType(e.event_type);
        const stripe = i % 2 === 0 ? 'row-tint-even' : 'row-tint-odd';
        // Chip letter now derives from the real resolved level (picks up
        // debug(x)'s detail.level) instead of the event_type-only `cls`
        // guess, so a debug fire shows the 'D' chip, not 'I'.
        const lv = _agentLevelChipCode(_agentLevel(e));
        return {
          key: e.id != null ? `a${e.id}` : `a${e.timestamp || ''}-${i}`,
          html: _logRow(e.timestamp, content, tag, `${cls} ${stripe}`, lv),
          _raw: e,
        };
      })
      .filter(r => _rowMatchesSearch(r.html));
  });
  const _simRows = $derived.by(() => {
    return simLog.slice()
      .sort((a, b) => _tsKey(b.ts) - _tsKey(a.ts))
      .map((entry, i) => {
        const stripe = i % 2 === 0 ? 'row-tint-even' : 'row-tint-odd';
        const rawHtml = _renderSimLine(entry);
        // Inject stripe class into the outer log-row div.
        const html = rawHtml.replace(/^<div class="log-row /, `<div class="log-row ${stripe} `);
        return {
          key: `s${entry.ts || ''}-${entry.kind || ''}-${i}`,
          html,
          _raw: entry,
        };
      })
      .filter(r => _rowMatchesSearch(r.html));
  });
  const _sysRows = $derived.by(() => {
    // Filter BEFORE the sort+map so the level + account checks run
    // once per line, not per render.
    return systemLog.slice()
      .filter(l => _lineMatchesLevel(l) && _lineMatchesAccount(l, orderAccountFilter))
      .map(l => ({ l, d: parseLogLineDate(l) }))
      .sort((a, b) => _tsKey(b.d) - _tsKey(a.d))
      .map(({ l, d }, i) => {
        const rest = d ? stripTs(l) : l;
        const levelMatch = String(rest || '').match(/^(ERROR|WARN(?:ING)?|INFO|DEBUG)\b/i);
        const tag = levelMatch ? levelMatch[1].toUpperCase() : '';
        const stripe = i % 2 === 0 ? 'row-tint-even' : 'row-tint-odd';
        const lv = tag === 'ERROR' ? 'e' : tag.startsWith('WARN') ? 'w' : tag === 'DEBUG' ? 'd' : 'i';
        return {
          // System log keys can't use timestamp alone (multiple lines
          // per second possible); compose with line content hash via
          // a length+first-32-chars tuple — cheap to compute, stable
          // across polls for the same source line.
          // Same each_key_duplicate guard as the old _connRows had —
          // same bug applies to System tab when api_log_file emits multiple
          // INFO lines in one second from the same logger.
          key: `y${(d ? +d : 0)}-${String(l).length}-${String(l).slice(0, 32)}-${i}`,
          html: _logRow(d || null, rest, tag, `${sysClass(l)} ${stripe}`, lv),
          _rawLine: l,
        };
      })
      .filter(r => _rowMatchesSearch(r.html));
  });
  // Conn tab — structured connection events from the broker-connection-events
  // endpoint. Replaces the old raw-log-line _connRows approach.
  const _connEventRows = $derived.by(() => {
    return connEvents.slice()
      .filter(e => {
        if (orderAccountFilter.length > 0 && !orderAccountFilter.includes(e.account)) return false;
        if (levelFilter === 'error')   return _connEvtCls(e.event_type) === 'conn-ev-red';
        if (levelFilter === 'warning') return _connEvtCls(e.event_type) === 'conn-ev-amber';
        if (levelFilter === 'info')    return ['conn-ev-green','conn-ev-muted'].includes(_connEvtCls(e.event_type));
        return true;
      })
      .sort((a, b) => _tsKey(b.event_ts) - _tsKey(a.event_ts));
  });

  // ── Alerts tab rendering (ported from the retired /admin/alerts page) ──
  // Short uppercase tag for the row's tag chip — mirrors the old page's
  // event-type labels (Triggered / Action OK / Action failed / Cooldown).
  function _alertEventTag(/** @type {string} */ evt) {
    if (evt === 'triggered')      return 'TRIGGERED';
    if (evt === 'action_success') return 'ACTION OK';
    if (evt === 'action_failed')  return 'ACTION FAILED';
    if (evt === 'cooldown')       return 'COOLDOWN';
    return (evt || '—').toUpperCase();
  }
  /**
   * Alert row message — agent name + condition summary + channels +
   * detail. Field names match the REAL /api/admin/alerts/history
   * response shape (`AlertEvent` struct in backend/api/routes/alerts.py):
   * agent_name / conditions_summary / channels_sent / detail. The old
   * standalone page referenced agent_slug / conditions_matched /
   * channels_notified instead — fields the backend never actually sent,
   * so those three columns always rendered '—' there. Not replicating
   * that dead-field bug here. Every piece is escaped via _escAttr since
   * the result flows into {@html} through _logRow.
   */
  function _alertContentHtml(/** @type {any} */ e) {
    const who = _escAttr(e.agent_name || '—');
    const agentLink = e.agent_id
      ? `<a class="log-agent-chip" href="/automation?focus=${e.agent_id}">${who}</a>`
      : `<span>${who}</span>`;
    const cond = e.conditions_summary ? _escAttr(e.conditions_summary) : '';
    // Human-readable detail summary via the shared `chipsFromJson`
    // (same call the Agents tab uses, `_DETAIL_CHIP_OPTS` above) — was
    // previously glued on as a raw, unparsed JSON blob
    // (`{"account":...,"qty":...}`). Falls back to the escaped raw text
    // on parse failure (e.g. this field is truncated to 240 chars
    // server-side) rather than silently disappearing.
    const detail = chipsFromJson(e.detail, _DETAIL_CHIP_OPTS) || '';
    const channels = Array.isArray(e.channels_sent) && e.channels_sent.length
      ? e.channels_sent.map(c => `<span class="log-chip"><span class="log-chip-key">ch:</span>${_escAttr(c)}</span>`).join(' ')
      : '';
    return `${agentLink}${cond ? ' ' + cond : ''}${detail ? ' · ' + detail : ''}${channels ? ' ' + channels : ''}`.trim();
  }
  // No levelFilter gating here (unlike _agentRows) — the old standalone
  // page showed every event type by default (no level-based filter
  // existed there), and ActivityLogSurface's own default levelFilter
  // ('warning') would otherwise exact-match-hide action_failed (the
  // single most important row) and action_success rows, which map to
  // 'e' and 'i' respectively, not 'w'. No account filter either — the
  // alerts-history endpoint's response shape carries no per-row account
  // field to match against.
  const _alertRows = $derived.by(() => {
    return alertsLog.slice()
      .map((e, i) => {
        const cls = e.event_type === 'action_failed'  ? 'log-agent-failed'
                  : e.event_type === 'action_success' ? 'log-agent-success'
                  : e.event_type === 'cooldown'        ? 'log-agent-cooldown'
                  : 'log-agent-default';
        const lv = cls.includes('failed') ? 'e' : cls.includes('cooldown') ? 'w' : cls.includes('success') ? 'i' : 'd';
        const stripe = i % 2 === 0 ? 'row-tint-even' : 'row-tint-odd';
        return {
          key: e.id != null ? `al${e.id}` : `al${e.triggered_at || ''}-${i}`,
          html: _logRow(e.triggered_at, _alertContentHtml(e), _alertEventTag(e.event_type), `${cls} ${stripe}`, lv),
          _raw: e,
        };
      })
      .filter(r => _rowMatchesSearch(r.html));
  });

  /** @type {Array<() => void>} */
  const _intervals = [];
  function _every(/** @type {() => Promise<void> | void} */ fn) {
    // Wrap with an in-flight guard so rapid re-entrancy (tab return + tick
    // overlap, slow network) never stacks concurrent fetches for the same log.
    // The immediate call and every interval tick share the same _running flag.
    const _guarded = withGuard(/** @type {() => Promise<void>} */ (fn));
    _guarded();
    if (pollMs > 0 && typeof document !== 'undefined') {
      // visibleInterval pauses while hidden and fires fn immediately on
      // tab return — log tabs stay fresh without background polling.
      const teardown = visibleInterval(() => { _guarded(); }, pollMs);
      _intervals.push(teardown);
    }
  }

  async function _loadAgents() {
    try {
      // Sim mode (via simScope prop OR gateByMode+executionMode=sim):
      // use the sim-only event stream. All other modes share the
      // real-mode stream (AgentEvent only has sim_mode bool, no
      // paper/live/shadow field).
      const wantSim = simScope || (gateByMode && $executionMode === 'sim');
      const data = wantSim ? await fetchSimEvents(100)
                           : await fetchRecentAgentEvents(100);
      agentLog = Array.isArray(data) ? data : [];
      // Tier-2 persist — success path only, so a keep-last-good
      // catch never writes a degraded/empty result over a good cache.
      _persistAgentTabCache(wantSim);
    } catch (_) { /* keep last-good */ }
  }
  async function _loadSystem() {
    try {
      const d = await fetchAdminLogs(200);
      systemLog = d?.lines || [];
    } catch (_) {}
  }
  async function _loadConn() {
    try {
      const d = await fetchBrokerConnectionEvents({ limit: 200 });
      connEvents = d?.events ?? [];
    } catch (_) { /* keep last-good */ }
  }
  /**
   * Alerts tab loader — ports the real fetch call the old standalone
   * /admin/alerts page made (fetchAlertsHistory, same default params:
   * last 24h, live events only, no agent/event-type narrowing). The
   * backend guard (admin_guard) only admits role designated/admin
   * today, slightly narrower than the view_audit cap set (which also
   * admits 'risk') — a risk-role operator will see the tab but the
   * fetch will 403 and fall silently through to the catch below,
   * same pre-existing gap the old page had. Not fixed here — out of
   * scope for this nav restructure.
   */
  async function _loadAlerts() {
    try {
      const data = await fetchAlertsHistory({ limit: 200, since_minutes: 1440, sim_mode: false });
      alertsLog = Array.isArray(data?.events) ? data.events : (Array.isArray(data) ? data : []);
      // Tier-2 persist — success path only.
      _persistAlertsCache();
    } catch (_) { /* keep last-good */ }
  }

  function _connEvtCls(/** @type {string} */ evType) {
    if (['login_ok','token_ok','fetch_ok','fetch_ok_recovery','circuit_close'].includes(evType)) return 'conn-ev-green';
    if (['login_fail','auth_fail','circuit_open'].includes(evType)) return 'conn-ev-red';
    if (['rate_limited','token_expiry','rotation_detected'].includes(evType)) return 'conn-ev-amber';
    return 'conn-ev-muted';
  }

  function _connEvtLv(/** @type {string} */ evType) {
    const cls = _connEvtCls(evType);
    if (cls === 'conn-ev-red')   return 'e';
    if (cls === 'conn-ev-amber') return 'w';
    if (cls === 'conn-ev-green') return 'i';
    return 'd';
  }

  // Humanize a raw snake_case event_type ('login_ok', 'circuit_open', ...)
  // for display — was rendered raw, unlike the Agents tab's own
  // `(e.event_type || '').replace(/_/g, ' ')` and the Alerts tab's
  // explicit `_alertEventTag()` label map (2026-10-18 consistency fix).
  function _humanizeEventType(/** @type {string} */ evType) {
    return (evType || '').replace(/_/g, ' ');
  }

  function _orderEvtCls(/** @type {string} */ kind) {
    switch (kind) {
      case 'placed':          return 'log-row-info';
      case 'fill':            return 'log-row-ok';
      case 'reject':          return 'log-row-error';
      case 'cancel':          return 'log-row-warn';
      case 'preflight_block': return 'log-row-error';
      case 'preflight_ok':    return 'log-row-ok';
      case 'unfilled':        return 'log-row-warn';
      case 'gtt':             return 'log-row-info';
      case 'gtt_missing':     return 'log-row-error';
      case 'gtt_broker':      return 'log-row-info';
      case 'cancel_failed':   return 'log-row-error';
      case 'template_attach_ok':      return 'log-row-ok';
      case 'template_attach_failed':  return 'log-row-error';
      case 'template_attach_started': return 'log-row-info';
      case 'template_attach_skipped': return 'log-row-debug';
      default:                return 'log-row-debug';
    }
  }

  const filteredOrderEvents = $derived.by(() => {
    let evts = orderEvents;
    if (orderAccountFilter.length) {
      const want = new Set(orderAccountFilter);
      evts = evts.filter(e => !e.account || want.has(String(e.account)));
    }
    if (_searchQuery) {
      const q = _searchQuery.toLowerCase();
      evts = evts.filter(e =>
        (e.message || '').toLowerCase().includes(q) ||
        (e.kind || '').toLowerCase().includes(q)
      );
    }
    return evts;
  });

  function _deriveKind(/** @type {string|undefined} */ status) {
    switch ((status || '').toUpperCase()) {
      case 'COMPLETE': return 'fill';
      case 'PARTIAL': return 'fill';
      case 'REJECTED': return 'reject';
      case 'CANCELLED': return 'cancel';
      case 'CANCEL_FAILED': return 'cancel';
      default: return 'placed';
    }
  }

  const _derivedOrderEvents = $derived.by(() => {
    /** @type {Array<{id: string, ts: string, kind: string, message: string}>} */
    const events = [];
    for (const o of filteredOrderRows) {
      const oid  = String(o.order_id || o.id || '');
      const sym  = o.tradingsymbol || o.symbol || '';
      const side = o.transaction_type || '';
      const qty  = o.quantity ?? '';
      const price = o.initial_price ?? o.price ?? null;
      const ts   = o.order_timestamp || o.created_at || '';
      const st   = (o.status || '').toUpperCase();

      // PLACED — always
      events.push({
        id:      oid + '-placed',
        ts,
        kind:    'placed',
        message: `${side} ${qty} ${sym}${price ? ' @ ₹' + price : ''}`,
      });

      // Terminal events
      if (st === 'FILLED' || st === 'COMPLETE') {
        const fp = o.fill_price ?? o.average_price ?? price;
        events.push({
          id:      oid + '-fill',
          ts,
          kind:    'fill',
          message: `${side} ${o.filled_quantity || qty} ${sym}${fp ? ' @ ₹' + fp : ''}`,
        });
      } else if (st === 'CANCELLED') {
        events.push({
          id:      oid + '-cancel',
          ts,
          kind:    'cancel',
          message: `${side} ${qty} ${sym} cancelled${o.status_message ? ' - ' + o.status_message : ''}`,
        });
      } else if (st === 'UNFILLED') {
        events.push({
          id:      oid + '-unfilled',
          ts,
          kind:    'unfilled',
          message: `${side} ${qty} ${sym} unfilled${o.status_message ? ' - ' + o.status_message : ''}`,
        });
      } else if (st === 'CANCEL_FAILED') {
        events.push({
          id:      oid + '-cancel_failed',
          ts,
          kind:    'cancel_failed',
          message: `${side} ${qty} ${sym} cancel failed${o.status_message ? ' - ' + o.status_message : ''}`,
        });
      } else if (st === 'REJECTED') {
        events.push({
          id:      oid + '-reject',
          ts,
          kind:    'reject',
          message: `${side} ${qty} ${sym} rejected${o.status_message ? ' - ' + o.status_message : ''}`,
        });
      }
    }
    // `legsByOrder` (order-attached GTT legs sourced from
    // `attached_gtts_json`) removed 2026-11 (Track 3, T3.4,
    // Bracket/Template/GTT removal) — that field was populated
    // exclusively by the now-deleted Bracket/template-attach engine
    // (T3.1/T3.2), so no new order can ever carry it again; the
    // `'gtt'`/`'gtt_missing'` event kinds it fed are now permanently
    // unreachable. `.unmatched` (standalone broker GTTs with no
    // matching order — the genuinely independent GTT viewer, NOT
    // Bracket-specific) is unaffected and still computed below.
    const _gm = matchGtts(filteredOrderRows, gttRows);
    for (const r of _gm.unmatched) {
      events.push({
        id:      `gtt-broker-${r.gtt_id}`,
        ts:      r.created_at || '',
        kind:    'gtt_broker',
        message: `${r.tradingsymbol || 'GTT'} ${r.trigger_type || ''} GTT ${r.gtt_id} is ${r.status || 'unknown'} at the broker (no order)`.replace(/  +/g, ' '),
      });
    }
    // Algo-engine events are more accurate; exclude broker lifecycle events for
    // order_ids that already have algo events.
    const algoIds = new Set(filteredOrderEvents.map(e => String(e.order_id || e.id || '')).filter(Boolean));
    const brokerOnly = events.filter(e => {
      const baseId = e.id.replace(/-(?:placed|fill|cancel|reject|unfilled|cancel_failed)$/, '');
      return !algoIds.has(baseId);
    });
    return [...filteredOrderEvents, ...brokerOnly].sort((a, b) => {
      const ta = Date.parse(/** @type {any} */ (a).ts || /** @type {any} */ (a).created_at || /** @type {any} */ (a).timestamp || '') || 0;
      const tb = Date.parse(/** @type {any} */ (b).ts || /** @type {any} */ (b).created_at || /** @type {any} */ (b).timestamp || '') || 0;
      return tb - ta;
    });
  });

  function _fmtConnDetail(/** @type {any} */ detail) {
    if (detail == null) return '';
    if (typeof detail === 'string') return detail;
    if (typeof detail === 'object')
      return Object.entries(detail).map(([k, v]) => `${k}: ${v}`).join(' · ');
    return String(detail);
  }

  function _fmtConnEvtTime(/** @type {string} */ iso) {
    if (!iso) return '—';
    try {
      return formatDualTz(new Date(iso));
    } catch (_) { return iso; }
  }
  async function _loadSim() {
    try {
      const data = await fetchSimTicks(100);
      simLog = Array.isArray(data) ? data : [];
    } catch (_) {}
  }
  async function _loadOrders() {
    // Merge broker orders + algo orders so the Orders tab carries the
    // same data the /orders page renders PLUS the platform's paper /
    // sim / shadow rows that never reach the broker. Broker rows win
    // on duplicate order_id (most complete fields); algo-only rows
    // (paper / sim / shadow) keep their AlgoOrderInfo shape — `o.mode`
    // is read by `_terminalOrderLines()`'s Console-tab mode filter
    // below. (`_modePill`/the `*_PILL` constants further down still have
    // no live caller in THIS file as of 2026-10-20 — their only caller,
    // the Order tab's old `_orderRowHtml`, was removed as dead code; kept,
    // not removed, since `.mode-pill-draft` is the real class name
    // OrderCard.svelte now renders for a draft row's status pill, and
    // these constants document the full mode→pill mapping that CSS
    // supports. The `.mode-pill*` CSS itself moved to app.css — see that
    // file's own comment — so it's no longer scoped to routes that
    // happen to also mount this component.)
    try {
      const [brokerResp, algoResp] = await Promise.allSettled([
        fetchOrders(),
        fetchAlgoOrdersRecent(100, 'all'),
      ]);
      // Broker-fetch-failure guard (2026-10 fix) — mirrors OrderBook.svelte's
      // own "cancelled orders showing as OPEN again" audit fix for this
      // EXACT merge shape (see that file's _loadOrders): a rejected
      // brokerResp must NOT be silently treated as "the broker book is
      // empty". Without this, a transient broker fetch failure made
      // brokerIds empty below, so EVERY algo-only row (including ones
      // that mirror a broker order the detector has already seen
      // COMPLETE via the broker channel) leaked into `merged` unfiltered.
      // If that algo row's own .status field still lagged behind the
      // broker's real-time COMPLETE (a normal transient window before
      // postback/reconcile catches the algo row up), this view would
      // render that order back as OPEN purely because the broker fetch
      // (not the order) failed, AND `noteOrderPollFills` would downgrade
      // that order_id's recorded status in its shared _lastStatus map —
      // "unseeing" a fill that was already observed. The NEXT good poll
      // (broker fetch succeeds again, same order still COMPLETE) then
      // looks like a brand-new OPEN->COMPLETE transition and spuriously
      // refires a books refresh. Freezing `orderRows` (and skipping the
      // detector + attach-toast scan) to the last-known-good merged view
      // on a broker-fetch failure — rather than recomputing from partial
      // data — matches this app's staleness-freeze convention elsewhere
      // (positions/holdings/NAV) AND OrderBook.svelte's own precedent for
      // this identical code path.
      if (brokerResp.status === 'fulfilled') {
        const brokerRows = Array.isArray(brokerResp.value?.rows) ? brokerResp.value.rows : [];
        const algoRows = (algoResp.status === 'fulfilled' && Array.isArray(algoResp.value))
          ? algoResp.value
          : [];
        // Dedup key fix (Sprint 2a, docs/proposals/SPRINT2_LAYER_INTEGRATION.md
        // §1 finding 2 / §2) — `AlgoOrderInfo` never carried an `order_id`
        // field (broker-only shape); comparing against `o.order_id || o.id`
        // silently fell through to the algo row's own internal DB `id`,
        // which can never equal a broker `order_id` — the dedup never
        // matched and a live, algo-tracked order rendered twice. Mirrors
        // OrderBook.svelte's identical fix — see that file's comment for
        // the full rationale. `broker_order_id` is now a real surfaced
        // field and the actual shared identity key; an algo row with no
        // `broker_order_id` has no broker counterpart yet and stays in
        // algoOnly.
        const brokerIds = new Set(brokerRows.map(o => String(o?.order_id || '')));
        const algoOnly  = algoRows.filter(o => {
          const bid = String(o?.broker_order_id || '');
          return !bid || !brokerIds.has(bid);
        });
        // Chase-field passthrough (plan: starry-tickling-dolphin, frontend
        // item 1) — mirrors OrderBook.svelte's identical fix: a broker-
        // fetched row never carries chase bookkeeping (attempts/
        // current_limit/next_attempt_at live only on the AlgoOrder row),
        // so without this, "broker rows win" below silently dropped them
        // the instant a live chased order reached the broker book.
        const _algoByBrokerId = new Map();
        for (const row of algoRows) {
          const bid = String(row?.broker_order_id || '');
          if (bid) _algoByBrokerId.set(bid, row);
        }
        // Newest first — broker orders carry order_timestamp; algo rows
        // carry created_at. Date.parse falls back to 0 on bad strings so
        // empty/null timestamps land at the bottom.
        //
        // `_rowOrigin` stamped here is the explicit origin flag
        // `_isOpenBroker` below reads instead of the old `!o?.mode`
        // heuristic — mirrors OrderBook.svelte's identical fix. `hold_json`
        // is also in the passthrough, mirroring OrderBook.svelte's
        // identical fix: a broker-fetched row never carries it (hold
        // bookkeeping lives only on the AlgoOrder row); without this, the
        // held-pending-release toast silently read `undefined` the instant
        // a live, chased order reached the broker book. `template_id`/
        // `attached_gtts_json` were part of this same passthrough until
        // the Bracket/Template/GTT removal dropped both columns from
        // AlgoOrder/AlgoOrderInfo entirely — removed here as the
        // now-permanently-dead fields they'd become.
        const merged = [
          ...brokerRows.map(o => {
            const _m = _algoByBrokerId.get(String(o?.order_id || ''));
            return _m
              ? { ...o, _rowOrigin: 'broker', attempts: _m.attempts, current_limit: _m.current_limit, next_attempt_at: _m.next_attempt_at, agent_origin: _m.agent_origin, hold_json: _m.hold_json }
              : { ...o, _rowOrigin: 'broker' };
          }),
          ...algoOnly.map(o => ({ ...o, _rowOrigin: 'algo' })),
        ];
        merged.sort((a, b) => {
          const ta = Date.parse(a.order_timestamp || a.created_at || '') || 0;
          const tb = Date.parse(b.order_timestamp || b.created_at || '') || 0;
          return tb - ta;
        });
        orderRows = merged;
        // Channel-agnostic fresh-books trigger — same wiring as
        // OrderBook.svelte's _loadOrders. See orderFillDetector.js header
        // for the full channel inventory this closes (live broker-order-
        // book TTL refresh, 5-min open_order_watchdog sweep, admin
        // reconcile — none broadcast a WS event today).
        noteOrderPollFills(merged);
        // Tier-2 persist — success path only. orderEvents/gttRows
        // haven't landed yet (fire-and-forget below); their own .then()
        // callbacks re-persist the combined entry once they do.
        _persistOrderTabCache();
      }
    } catch (_) { /* keep last-good */ }
    // Fire-and-forget: fetch order lifecycle events in parallel for the
    // order tab event log. Does not block orderRows from rendering.
    fetchOrderEvents(200, 'all').then(evts => {
      orderEvents = Array.isArray(evts) ? evts : (evts?.events ?? []);
      _persistOrderTabCache();
    }).catch(() => {});
    fetchGtts().then(r => {
      gttRows = Array.isArray(r?.gtts) ? r.gtts : [];
      _persistOrderTabCache();
    }).catch(() => {});
  }

  // Deferred poll flags — system and sim ticks are low-traffic tabs that
  // most operators never visit in a session. Don't start their pollers on
  // mount; start them on first tab activation instead.
  let _sysPollStarted  = false;
  let _connPollStarted = false;
  let _simPollStarted  = false;

  onMount(() => {
    if (tabs.includes('agent')) _every(_loadAgents);
    // Orders + Console tabs both consume orderRows; load whenever
    // either one is in the visible set.
    if (tabs.includes('order') || tabs.includes('console'))
      _every(_loadOrders);
    // Alerts polls eagerly (not deferred to first-tab-click) — same
    // continuously-visible rationale as the Agents tab: an operator
    // reviewing a different agent must see a critical fire land without
    // switching tabs first. Only ever wired on mounts that explicitly
    // opt into 'alerts' via the `tabs` prop (today: /automation's
    // bottom-attached strip) — see LogPanel's own `tabs` default doc.
    if (tabs.includes('alerts')) _every(_loadAlerts);
    // system + simulator polls are deferred — started in the $effect below
    // on first tab click so idle sessions pay zero cost for tabs never visited.
  });
  // Canonical account display order — subscribed so _availableAccounts
  // re-derives when fetchBrokerOrder() resolves after cold load.
  let _logOrderMap = $state(/** @type {Record<string,number>} */ ({}));
  const _unsubLogOrder = accountDisplayOrder.subscribe(m => { _logOrderMap = m; });
  onDestroy(() => {
    for (const teardown of _intervals) teardown();
    _unsubLogOrder();
  });

  // Lazy-start deferred tab pollers on first activation.
  $effect(() => {
    if (logTab === 'system' && !_sysPollStarted && tabs.includes('system')) {
      _sysPollStarted = true;
      _every(_loadSystem);
    }
    if (logTab === 'conn' && !_connPollStarted && tabs.includes('conn')) {
      _connPollStarted = true;
      _every(_loadConn);
    }
    if (logTab === 'simulator' && !_simPollStarted && tabs.includes('simulator')) {
      _simPollStarted = true;
      _every(_loadSim);
    }
  });

  // ── Chart modal state (Order tab) ────────────────────────────────────────
  let _chartModalSym  = $state('');
  let _chartModalExch = $state('');
  // ── SymbolPanel + context menu state (Order tab delegation) ─────────────
  /** @type {string} */
  let _symPanelSym  = $state('');
  /** @type {string} */
  let _symPanelExch = $state('');
  /** @type {{ symbol: string, exchange: string, x: number, y: number, watchlistInfo?: { inWatchlist: boolean } | null } | null} */
  let _ctxMenu = $state(null);
  /** @type {'place-order' | 'chart' | 'log' | null} */ let _ctxAction = $state(null);
  /** @type {string} */ let _ctxSym  = $state('');
  /** @type {string} */ let _ctxExch = $state('');

  /** Open the shared context menu, then resolve watchlist membership
   *  async — this surface has no watchlist state of its own, unlike
   *  MarketPulse (2026-10-22 parity). */
  function _openLogPanelCtxMenu(symbol, exchange, x, y) {
    _ctxMenu = { symbol, exchange, x, y, watchlistInfo: null };
    isSymbolInWatchlist(symbol).then((inWatchlist) => {
      if (_ctxMenu && _ctxMenu.symbol === symbol) {
        _ctxMenu = { ..._ctxMenu, watchlistInfo: { inWatchlist } };
      }
    });
  }

  // ── Order-card inline actions (Cancel / Modify) ──────────────────────────
  // Cancel hits the broker DELETE endpoint directly; Modify dispatches a
  // custom event so the host page can open its own modify modal (LogPanel
  // is mounted in many surfaces; they own the modify flow).
  /** @type {Set<string>} */
  let _cancelling = $state(new Set());
  /** @type {string} */
  let _cancelErr  = $state('');

  /**
   * Returns true when the order is an OPEN broker order that can be acted
   * on (Modify/Cancel). Sprint 2a fix — mirrors OrderBook.svelte's
   * identical fix: replaces the `!o?.mode` proxy (which happened to work
   * only because broker rows had no `mode` field, not because it was an
   * explicit origin check) with the `_rowOrigin` flag stamped in
   * `_loadOrders` at the point each row's real source is known.
   */
  function _isOpenBroker(/** @type {any} */ o) {
    const st = (o?.status || '').toUpperCase();
    return (st === 'OPEN' || st === 'TRIGGER PENDING') && o?._rowOrigin === 'broker';
  }

  /** Returns true when the order is in-flight and reconciling is meaningful.
   *  Excludes drafts (2026-10 round 2, mirrors OrderBook.svelte's identical
   *  fix) — a draft row's status is always 'OPEN' but it never reached a
   *  broker, so `reconcileSingleOrder` would be called with no real
   *  broker_order_id to reconcile against. */
  function _isInFlight(/** @type {any} */ o) {
    if (isDraftOrderRow(o)) return false;
    const st = (o?.status || '').toUpperCase();
    return st === 'OPEN' || st === 'TRIGGER PENDING'
        || st === 'CANCEL_FAILED' || st === 'PARTIAL';
  }

  async function _cancelRow(/** @type {any} */ o) {
    const key = String(o.order_id || o.id || '');
    if (_cancelling.has(key)) return;
    _cancelling = new Set([..._cancelling, key]);
    _cancelErr = '';
    try {
      await cancelOrder(o.order_id, o.account, o.variety || 'regular');
      // Force immediate refresh so cancelled row disappears.
      await _loadOrders();
    } catch (e) {
      _cancelErr = /** @type {any} */ (e)?.message || 'cancel failed';
      setTimeout(() => { _cancelErr = ''; }, 3000);
    } finally {
      const next = new Set(_cancelling);
      next.delete(key);
      _cancelling = next;
    }
  }

  // Dispatches a custom DOM event so the host can open its modify modal.
  // Hosts that don't listen receive a no-op (bubbles up and is ignored).
  function _requestModify(/** @type {any} */ o, /** @type {HTMLElement | null} */ el) {
    el?.dispatchEvent(new CustomEvent('lp:modify-order', {
      detail: o,
      bubbles: true,
      composed: true,
    }));
  }

  // Per-order reconcile — sync ONE broker order against the broker book
  // and update the matching algo row when it disagrees (postback miss /
  // network drop / stuck OPEN row after REJECTED). Available on every
  // LogPanel mount so the Activity modal + /orders Activity card behave
  // identically.
  let _reconciling = $state(new Set());
  async function _reconcileRow(/** @type {any} */ o) {
    const key = String(o.order_id || o.id || '');
    if (!key || !o?.account || _reconciling.has(key)) return;
    _reconciling = new Set([..._reconciling, key]);
    try {
      const res = await reconcileSingleOrder(o.order_id, o.account);
      if (res?.updated) await _loadOrders();
    } catch (e) {
      _cancelErr = /** @type {any} */ (e)?.message || 'reconcile failed';
      setTimeout(() => { _cancelErr = ''; }, 3000);
    } finally {
      const next = new Set(_reconciling);
      next.delete(key);
      _reconciling = next;
    }
  }

  /** Escape HTML attribute values from broker-supplied strings (defence-in-depth). */
  const _escAttr = (/** @type {any} */ v) =>
    String(v || '').replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;');

  // Tab labels are noun-style content descriptors (Orders / Agents / etc.).
  // The simulator tab carries the per-tick event stream from the sim
  // driver (price changes, sim-tick-generated orders), so it's labelled
  // 'Ticks' — the SIM pill on each row already conveys the mode. Earlier
  // 'Simulator' overlapped with the same SIM pill on filtered Orders rows.
  // 'alerts' (agent-fire history, folded in from the retired
  // /admin/alerts page — 2026-10 nav restructure) is now part of the
  // default `tabs` array above, so every mount (ActivityLogModal,
  // /orders, /console, SymbolPanel, /activity page, /automation) gets
  // it — gated independently by the view_audit cap check below.
  // Labelled "Alerts" (CardHeader + Activity-panel consistency sweep,
  // 2026-10-13 — reverted from the interim "Alert Log" label used
  // during Sprint C). Known, operator-accepted consequence: this
  // restores a real but purely cosmetic wording overlap with
  // /automation's own "Alerts" kind-card (a `kind='event'` agents
  // grouping on the Agents sub-view — an unrelated concept). The tab id
  // stays 'alerts' either way (every caller's `tabs=` prop and the
  // backend's log tag are unaffected) — only the display label changed.
  const _ALL_TABS = [
    ['order',     'Orders'],
    ['agent',     'Agents'],
    ['alerts',    'Alerts'],
    ['system',    'System'],
    ['conn',      'Conn'],
    ['console',   'Console'],
    ['simulator', 'Ticks'],
    ['news',      'News'],
  ];
  // Filter to the per-page subset (defaults to all six). Lets /console
  // hide Order / Simulator / Agent that don't apply.
  // Additionally, when gateByMode is active and the current mode is not
  // sim, hide the Ticks (simulator) tab — ticks are sim-only by definition.
  // Alerts additionally requires the view_audit capability regardless of
  // whether the caller's `tabs` prop includes it — the capability gate is
  // the one that must hold, not just the mount-point opt-in.
  const VISIBLE_TABS = $derived(_ALL_TABS.filter(([id]) => {
    if (!tabs.includes(id)) return false;
    if (id === 'simulator' && _gatingMode && _gatingMode !== 'sim') return false;
    if (id === 'alerts' && !_canViewAlerts) return false;
    return true;
  }));

  // ── Mode gating via executionMode store ──────────────────────────────
  // When gateByMode is true, the global executionMode store is the
  // implicit filter for Orders, Agent, and Console tabs. The mode chip
  // strip (om-bar) is hidden — mode is already shown in the header chip.
  // Ticks tab is hidden entirely when not in sim mode.

  // The effective mode for gating: null means "show everything" (gateByMode
  // is false). When gateByMode is true, read the live store value.
  const _gatingMode = $derived(gateByMode ? $executionMode : null);
  // _terminalHtmlDerived memoises the Console tab's HTML so it only
  // recomputes when its actual inputs change (cmdHistory, orderRows,
  // agentLog, _gatingMode) — not on every reactivity cycle that touches
  // the template. Without this, formatDualTz was called per-row on every
  // 3 s poll across all mounted instances even when the data was unchanged.
  const _terminalHtmlDerived = $derived.by(() => _terminalHtml());

  // Console mode prefix — maps execution mode to the [TAG] prefix used
  // in Console detail strings. Events without any known prefix are global
  // and always shown.
  const _TERMINAL_PREFIXES = ['[SIM]', '[PAPER]', '[LIVE]', '[SHADOW]', '[REPLAY]'];
  /** @param {string} mode */
  function _terminalPrefixFor(mode) {
    const map = {
      sim:    '[SIM]',
      paper:  '[PAPER]',
      live:   '[LIVE]',
      shadow: '[SHADOW]',
      replay: '[REPLAY]',
    };
    return map[mode] || null;
  }

  // Ticks tab: hide when gating is active and mode is not 'sim'.
  // If the operator is on the ticks tab and the mode changes away from
  // sim, auto-flip to 'order'.
  $effect(() => {
    if (_gatingMode && _gatingMode !== 'sim' && untrack(() => logTab) === 'simulator') {
      logTab = 'order';
    }
  });

  // Alerts tab requires view_audit — if the operator lacks the cap (or
  // loses it mid-session, e.g. a slow /whoami race on first paint) while
  // somehow landing on 'alerts' (a caller-seeded defaultTab, or a cap
  // that resolves false after an optimistic initial render), fall back
  // to Agents rather than rendering a gated-empty tab body.
  $effect(() => {
    if (untrack(() => logTab) === 'alerts' && !_canViewAlerts) {
      logTab = 'agent';
    }
  });

  // ── Order-tab mode filter ───────────────────────────────────────────
  // [All] uses the unified merged feed (orders + agent fires); the
  // mode-specific filters fall back to the order-only rendering so
  // operators can scope to "what paper orders did I just place" or
  // "what live orders did Kite take" without agent-fire noise.
  /** @type {'all'|'paper'|'live'|'sim'|'shadow'|'replay'} */
  let orderModeFilter = $state('all');
  const _ORDER_MODE_TABS = [
    ['all',    'All'],
    ['paper',  'Paper'],
    ['live',   'Live'],
    ['sim',    'Sim'],
    ['shadow', 'Shadow'],
    ['replay', 'Replay'],
  ];

  // ── Agents tab — Level + Kind filters (Sprint G addendum, `debug(x)`) ──
  // Two independent, AND-combined filter dimensions so a `debug(x)` CLI
  // statement's entries don't clutter the Agents tab by default, while
  // still being easy to surface when actively debugging.
  //
  // Level: multi-select toggle (any subset may be active at once) —
  // a single min-level threshold wouldn't let an operator isolate just
  // DEBUG without also losing ERROR/CRITICAL visibility. Default hides
  // DEBUG only; every other level is on.
  // Chip-row UI removed entirely (2026-10, operator: "remove log info
  // level buttons and the other buttons like bracket, order, alert,
  // etc in the agents log panel") — `_AGENT_LEVEL_TABS`/
  // `_toggleAgentLevel` (the button-array + click-handler the removed
  // UI used) went with it, since nothing else referenced them. The
  // filter STATE itself (`_agentLevelFilter`, still read by `_agentRows`
  // below) and its default (DEBUG hidden, everything else shown) are
  // unchanged — removing the toggle just freezes it at that default.
  const _AGENT_LEVEL_LS_KEY = 'ramboq.logpanel.agentLevelFilter';
  /** @type {Set<string>} */
  let _agentLevelFilter = $state(new Set(['info', 'warning', 'error', 'critical']));

  // Persist the Level filter as a per-card UI preference: plain
  // localStorage, try/catch-silent (quota / Safari private mode),
  // restore-once-on-mount gated by a `_restored` flag so the initial
  // default doesn't immediately overwrite a real stored value before
  // it's been read. (Kind filter's own restore/persist removed
  // 2026-10-18 along with its dead state — see _agentRows' comment.)
  let _agentFiltersRestored = false;
  onMount(() => {
    try {
      const raw = localStorage.getItem(_AGENT_LEVEL_LS_KEY);
      if (raw) {
        const arr = JSON.parse(raw);
        if (Array.isArray(arr)) {
          const valid = arr.filter(v => _LOG_LEVELS.includes(v));
          if (valid.length) _agentLevelFilter = new Set(valid);
        }
      }
    } catch (_) { /* quota / Safari private / malformed JSON — keep default */ }
    _agentFiltersRestored = true;
  });
  $effect(() => {
    const snap = [..._agentLevelFilter];
    if (!_agentFiltersRestored || typeof localStorage === 'undefined') return;
    try { localStorage.setItem(_AGENT_LEVEL_LS_KEY, JSON.stringify(snap)); } catch (_) {}
  });

  // Account multi-select filter — matches the /orders Order Activity
  // card. Operator: "order activity tabs have all accounts in order
  // page. the order modal should also have it"; "keep the activity
  // panel of orders page should be in sync with activity panel of
  // orders modal". Empty array = no account filter (show every row);
  // any selection narrows the order grid to just those accounts.
  // Internal state used when the parent doesn't provide an account
  // filter prop. With Svelte 5 $bindable, accountFilter is undefined
  // when no parent binds it; we fall back to this local state so
  // existing callsites (orders strip, console) keep working.
  /** @type {string[]} */
  let _internalAccountFilter = $state([]);
  // Read/write helper that picks the prop when provided, otherwise
  // the internal state. Always returns the effective filter for the
  // filter-by-account predicate below.
  const orderAccountFilter = $derived(
    accountFilter !== undefined ? accountFilter : _internalAccountFilter,
  );
  const _showAccountFilter = $derived(['order', 'agent', 'system', 'conn'].includes(logTab));

  const _availableAccounts = $derived.by(() => {
    const s = new Set();
    for (const o of orderRows || []) {
      const a = String(o?.account || '').trim();
      if (a) s.add(a);
    }
    return sortAccountsBy([...s], _logOrderMap);
  });
  // Mirror _availableAccounts into the parent's bindable when one
  // is provided. ActivityLogModal uses this to render its own
  // account dropdown in the modal header.
  //
  // Reading `availableAccounts` inside an effect that ALSO writes
  // to it produced an effect_update_depth_exceeded loop (the bind:
  // write was treated as a tracked dependency). Untrack the
  // existence check so the effect only tracks _availableAccounts.
  $effect(() => {
    const ax = _availableAccounts;
    if (untrack(() => availableAccounts) !== undefined) {
      availableAccounts = ax;
    }
  });
  // Sync _internalAccountFilter ↔ parent's accountFilter bindable.
  // When parent provides accountFilter, prime _internalAccountFilter
  // from it (one-time seed, then ActivityAccountSelect's own
  // bind:value={_internalAccountFilter} below owns local writes).
  $effect(() => {
    const ext = accountFilter;
    if (ext !== undefined) {
      const cur = untrack(() => _internalAccountFilter);
      // Only update when content differs to avoid loops.
      if (JSON.stringify(cur) !== JSON.stringify(ext)) {
        _internalAccountFilter = ext.slice();
      }
    }
  });
  // Push local writes back up to the parent's bindable.
  $effect(() => {
    const local = _internalAccountFilter;
    if (untrack(() => accountFilter) !== undefined) {
      accountFilter = local;
    }
  });
  // ── filteredOrderRows filter predicates ────────────────────────────────
  // Each _apply* helper is a pure function that returns a new rows array.
  // They are called in sequence inside filteredOrderRows.

  /**
   * Apply mode gate: when gateByMode is active use the execution-mode store;
   * otherwise apply the operator-selected orderModeFilter chip (skip on 'all').
   * @param {any[]} rows
   * @param {string|null} gatingMode
   * @param {string} modeFilter
   * @returns {any[]}
   */
  function _applyModeFilter(rows, gatingMode, modeFilter) {
    // When gateByMode is active, filter by executionMode directly.
    // The om-bar chip strip is hidden in this state so orderModeFilter
    // is not applicable — the store is the filter.
    if (gatingMode) {
      return rows.filter(o => (o?.mode || 'live') === gatingMode);
    }
    if (modeFilter !== 'all') {
      return rows.filter(o => (o?.mode || 'live') === modeFilter);
    }
    return rows;
  }

  /**
   * Narrow to rows belonging to the selected accounts.
   * Empty array = no filter (pass all through).
   * @param {any[]} rows
   * @param {string[]} accountFilter
   * @returns {any[]}
   */
  function _applyAccountFilter(rows, accountFilter) {
    if (accountFilter.length === 0) return rows;
    const want = new Set(accountFilter);
    return rows.filter(o => want.has(String(o?.account || '')));
  }

  /** @type {Record<string, (st: string) => boolean>} */
  const _STATUS_PREDICATES = {
    open:      st => st === 'OPEN' || st === 'TRIGGER PENDING',
    // 'COMPLETE' = broker (Kite) vocabulary, 'FILLED' = AlgoOrder vocabulary
    // (ALGO_ORDER_FINAL_STATUSES in backend/api/models.py) — algo-only fills
    // (paper/sim/replay/shadow, or an algo-tracked live order before the
    // broker's own COMPLETE status lands) never carry 'COMPLETE'.
    complete:  st => st === 'COMPLETE' || st === 'FILLED',
    rejected:  st => st === 'REJECTED',
    cancelled: st => st === 'CANCELLED',
  };

  /**
   * Status filter wired from the /orders page counter cards.
   * Pass 'all' or falsy to skip.
   * @param {any[]} rows
   * @param {string|null|undefined} filter
   * @returns {any[]}
   */
  function _applyStatusFilter(rows, filter) {
    if (!filter || filter === 'all') return rows;
    const pred = _STATUS_PREDICATES[filter];
    if (!pred) return rows;
    return rows.filter(o => pred((o?.status || '').toUpperCase()));
  }

  /**
   * Slice 7g — symbol filter (strategy scope). When set, narrow to rows
   * whose tradingsymbol is in the allowed Set. An empty Set with a non-null
   * instance signals "strategy picked but it has no open lots" — return []
   * rather than passing all rows through.
   * @param {any[]} rows
   * @param {Set<string>|null|undefined} filter
   * @returns {any[]}
   */
  function _applySymbolFilter(rows, filter) {
    if (!filter) return rows;
    if (filter.size === 0) return [];
    return rows.filter(o => {
      const sym = String(o?.tradingsymbol || o?.symbol || '').toUpperCase();
      return filter.has(sym);
    });
  }

  const _TERMINAL_STATUSES = new Set(['COMPLETE', 'CANCELLED', 'REJECTED', 'EXPIRED']);
  function _applyDateFilter(rows) {
    const istNow = new Date(Date.now() + 5.5 * 60 * 60 * 1000);
    const today = istNow.toISOString().slice(0, 10);
    return rows.filter(o => {
      // order_timestamp is already IST; created_at is UTC — offset before slicing
      let ts = '';
      if (o.order_timestamp) {
        ts = String(o.order_timestamp).slice(0, 10);
      } else if (o.created_at) {
        ts = new Date(new Date(o.created_at).getTime() + 5.5 * 60 * 60 * 1000)
               .toISOString().slice(0, 10);
      }
      const term = _TERMINAL_STATUSES.has((o.status || '').toUpperCase());
      return !(ts && ts !== today && term);
    });
  }

  const filteredOrderRows = $derived.by(() => {
    let rows = orderRows || [];
    rows = _applyModeFilter(rows, _gatingMode, orderModeFilter);
    rows = _applyAccountFilter(rows, orderAccountFilter);
    rows = _applyStatusFilter(rows, statusFilter);
    rows = _applyDateFilter(rows);
    // Used by /orders to thread the global strategy filter through.
    rows = _applySymbolFilter(rows, symbolFilter);
    // Card button group search filter — text match on symbol, account, status
    if (_searchQuery) {
      const q = _searchQuery.toLowerCase();
      rows = rows.filter(o => {
        const text = [
          o.symbol || o.tradingsymbol || '',
          o.account || '',
          o.status || '',
          o.transaction_type || '',
          o.order_id || o.id || '',
        ].join(' ').toLowerCase();
        return text.includes(q);
      });
    }
    return rows;
  });

  // ── Shared helpers so every tab renders the same way ─────────────────
  // All log rows show timestamps as HH:MM:SS (8 chars). logTime() in
  // stores.js returns the long dual-zone string used by emails / page
  // headers; that's too verbose for a monospace log row. _shortTime()
  // slices out the time portion whether the input is already short
  // ("18:44:42"), a full ISO string, or a Date.
  function _shortTime(input) {
    if (!input) return '';
    const s = typeof input === 'string' ? input : input.toISOString?.() || '';
    // ISO: 2026-04-20T18:44:42(...)  →  slice(11, 19)
    if (s.length >= 19 && s[10] === 'T') return s.slice(11, 19);
    // Already HH:MM:SS or similar short form
    const m = s.match(/\d{2}:\d{2}:\d{2}/);
    return m ? m[0] : s;
  }

  /**
   * Emit the dual-zone stacked HTML for a log timestamp.
   * Falls back to `_shortTime` (single IST line) when the input
   * isn't a parseable ISO — preserves UI for non-ISO inputs like
   * raw HH:MM:SS strings from upstream payloads.
   */
  function _dualTsHtml(input) {
    if (!input) {
      // Never silently swallow a timestamp slot — show a muted dash so
      // the column position is preserved and the row scans the same
      // way as its neighbours.
      return `<span class="log-ts log-ts-empty">—</span>`;
    }
    // Kite's broker order_timestamp uses "YYYY-MM-DD HH:MM:SS" (IST,
    // no T separator, no Z suffix). Normalise the space to T + tag
    // as IST so the resulting Date instance is in the correct zone.
    // The existing ISO path with T / Z is unchanged.
    const d = input instanceof Date
      ? input
      : (typeof input === 'string' && /^\d{4}-\d{2}-\d{2}/.test(input))
        ? new Date(
            input.includes('T') || input.includes('Z')
              ? input
              : input.replace(' ', 'T') + '+05:30'
          )
        : null;
    if (d && !isNaN(d.getTime())) {
      // Short dual-zone format for log rows — just the times, no date
      // prefix, since hundreds of rows on the same page don't need the
      // date repeated. Same monospace + cyan-200 + tabular-nums as the
      // .algo-ts page-header wall clock. Hover tooltip carries the full
      // dual-tz date + time (page-header format) for forensic context.
      const ist = d.toLocaleTimeString('en-GB', {
        hour: '2-digit', minute: '2-digit', hour12: false,
        timeZone: 'Asia/Kolkata',
      });
      const est = d.toLocaleTimeString('en-GB', {
        hour: '2-digit', minute: '2-digit', hour12: false,
        timeZone: 'America/New_York',
      });
      const estTz = d.toLocaleTimeString('en-US', {
        timeZoneName: 'short', timeZone: 'America/New_York',
      }).split(' ').pop();
      const full = formatDualTz(d);
      return `<span class="log-ts" title="${full}">${ist} IST · ${est} ${estTz}</span>`;
    }
    // Non-ISO string we couldn't parse — render as a fallback chip but
    // still keep the column position aligned with sibling rows.
    const raw = typeof input === 'string' ? _shortTime(input) : '—';
    return `<span class="log-ts log-ts-fallback">${raw || '—'}</span>`;
  }

  // News-specific time slicer — the /api/news payload's `timestamp`
  // field is a presentational dual-zone string ("Mon, April 20, 2026,
  // 09:30 AM IST | Mon, April 20, 2026, 12:00 AM EDT"), NOT an ISO
  // string. _shortTime() can't parse it (no HH:MM:SS, no T@10), so
  // it would fall through and dump the full string into the time
  // column, eating the row and pushing the title out of view. Match
  // the public Market-News card's parser: ISO → HH:MM, otherwise the
  // first HH:MM run, otherwise the raw value.
  function _newsTime(/** @type {string} */ ts) {
    if (!ts) return '';
    if (ts.length >= 19 && ts[10] === 'T') return ts.slice(11, 16);
    const m = ts.match(/\d\d:\d\d/);
    return m ? m[0] : ts;
  }

  // Shared SIM / LIVE pills — amber for simulated (matches the page-top
  // "SIMULATOR ACTIVE" banner), emerald for live. Replaces the pink
  // badge that was making the Order log look like an error list.
  const SIM_PILL     = '<span class="mode-pill mode-pill-sim">SIM</span>';
  const LIVE_PILL    = '<span class="mode-pill mode-pill-live">LIVE</span>';
  const PAPER_PILL   = '<span class="mode-pill mode-pill-paper">PAPER</span>';
  const REPLAY_PILL  = '<span class="mode-pill mode-pill-replay">REPLAY</span>';
  const SHADOW_PILL  = '<span class="mode-pill mode-pill-shadow">SHADOW</span>';
  // DRAFT is a real AlgoOrder.mode value today (never placed, no broker
  // round-trip) — dashed/muted so it reads as distinctly "not live" at a
  // glance. ARMED has no rows yet (reserved for a future sprint) but gets
  // its own pill now so a later mode addition doesn't silently fall
  // through to LIVE again.
  const DRAFT_PILL   = '<span class="mode-pill mode-pill-draft">DRAFT</span>';
  const ARMED_PILL   = '<span class="mode-pill mode-pill-armed">ARMED</span>';
  // Any mode this function doesn't recognize — renders neutral, never
  // LIVE. Text is a static literal (never interpolates the raw `mode`
  // value) since this string flows into {@html}.
  const UNKNOWN_PILL = '<span class="mode-pill mode-pill-unknown">UNKNOWN</span>';

  function _modePill(mode) {
    if (mode === 'sim')    return SIM_PILL;
    if (mode === 'paper')  return PAPER_PILL;
    if (mode === 'replay') return REPLAY_PILL;
    if (mode === 'shadow') return SHADOW_PILL;
    if (mode === 'live')   return LIVE_PILL;
    if (mode === 'draft')  return DRAFT_PILL;
    if (mode === 'armed')  return ARMED_PILL;
    return UNKNOWN_PILL;
  }

  // ── Simulator-tab rendering ──────────────────────────────────────────
  // A sim tick entry from /api/simulator/ticks/recent looks like:
  //   { ts, tick_index, scenario, kind: 'tick'|'started'|'stopped',
  //     moves, changes: [{section, account, symbol, col, prev, next, delta}],
  //     note }
  // Rendered as one line per tick with a color based on the magnitude of
  // the worst change (red = steep rate, yellow = static crossing, neutral).
  function _fmtVal(v) {
    if (v === null || v === undefined) return '–';
    if (typeof v === 'number') {
      // ≥ 1k → compact K/L; < 1k → keep 2-dp precision (sim-tick
      // entries are a mix of per-share prices and P&L deltas, so
      // the cutoff is the same threshold the helper uses anyway).
      if (Math.abs(v) >= 1000) return aggCompact(v);
      return (Math.round(v * 100) / 100).toString();
    }
    return String(v);
  }
  function _classifySimLine(entry) {
    if (entry.kind !== 'tick') return 'log-info';
    const worst = (entry.changes || []).reduce((acc, c) => {
      if (typeof c.delta !== 'number') return acc;
      return (acc === null || c.delta < acc) ? c.delta : acc;
    }, null);
    if (worst === null) return 'log-info';
    // Keep colours calm: amber-ish for meaningful price moves, neutral
    // otherwise. No red/pink — that class is reserved for actual errors.
    if (worst <= -500 || worst <= -0.3) return 'log-agent-triggered';
    return 'log-info';
  }
  function _renderSimLine(entry) {
    const scen = entry.scenario || '';
    if (entry.kind === 'started') {
      return _logRow(entry.ts, `▶ ${scen} · ${entry.note || ''}`, 'START', 'log-agent-success', 'i');
    }
    if (entry.kind === 'stopped') {
      return _logRow(entry.ts, `■ ${scen} · ${entry.note || ''}`, 'STOP', 'log-info', 'w');
    }
    if (entry.kind === 'order') {
      const o = entry.order || {};
      const sideCls = o.side === 'BUY' ? 'log-agent-success' : 'log-info';
      const price   = (o.price != null) ? '@' + priceFmt(o.price) : '';
      // Ticks tab is sim-only by definition (entries come from the sim
      // driver's tick log) — drop the SIM mode pill since every row
      // already implies that mode.
      return _logRow(
        entry.ts,
        `◆ ${o.side || '?'} ${o.qty ?? '?'} ${o.symbol || '?'} ${price} · ${o.account || '?'} · ${o.agent || ''} ${o.action || ''}`,
        'ORDER',
        sideCls,
        'i',
      );
    }
    const cls = _classifySimLine(entry);
    const diffs = (entry.changes || []).map(c => {
      const leaf  = c.symbol ? c.symbol : c.col;
      const field = `${c.section}.${c.account}.${leaf}`;
      const arrow = `${_fmtVal(c.prev)}→${_fmtVal(c.next)}`;
      const delta = (typeof c.delta === 'number') ? ` (Δ ${_fmtVal(c.delta)})` : '';
      return `<span class="log-chip"><span class="log-chip-key">${field}:</span>${arrow}${delta}</span>`;
    }).join(' ');
    const head = `tick ${entry.tick_index} · ${scen}`;
    const simLv = _classifySimLine(entry) === 'log-agent-triggered' ? 'w' : 'd';
    return _logRow(entry.ts, `${head} ${diffs || '(no changes)'}`, 'TICK', cls, simLv);
  }

  function stripTs(l) {
    return String(l ?? '').replace(/^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\s*-?\s*/, '');
  }

  /**
   * Page-header dual-zone timestamp ("Sun 30 May · 21:42 IST · 12:12
   * EDT") rendered into a log row's time chip via the same
   * `formatDualTz()` the `.algo-ts` wall clock uses, so the operator
   * sees the exact format above and below the chrome. Operator:
   * "add timestamp in page header timestamp format for agents
   * terminal ticks system".
   */
  function _simpleTime(input) {
    if (!input) {
      return `<span class="log-row-time log-row-time-empty">—</span>`;
    }
    const d = input instanceof Date
      ? input
      : (typeof input === 'string' && /^\d{4}-\d{2}-\d{2}/.test(input))
        ? new Date(
            input.includes('T') || input.includes('Z')
              ? input
              : input.replace(' ', 'T') + '+05:30'
          )
        : null;
    if (d && !isNaN(d.getTime())) {
      return `<span class="log-row-time">${_escAttr(formatDualTz(d))}</span>`;
    }
    // Non-ISO fallback — pass the upstream-formatted string through
    // unchanged so it still reads in the same dual-zone column slot.
    const raw = typeof input === 'string' ? input : '—';
    return `<span class="log-row-time">${_escAttr(raw || '—')}</span>`;
  }

  /** Plain-text version of _simpleTime for use as React-style child
   *  text in {#each}-rendered rows where Svelte owns the wrapping
   *  span. Returns a string (or '—' fallback). */
  function _simpleTimeText(input) {
    if (!input) return '—';
    const d = input instanceof Date
      ? input
      : (typeof input === 'string' && /^\d{4}-\d{2}-\d{2}/.test(input))
        ? new Date(
            input.includes('T') || input.includes('Z')
              ? input
              : input.replace(' ', 'T') + '+05:30'
          )
        : null;
    if (d && !isNaN(d.getTime())) return formatDualTz(d);
    return typeof input === 'string' ? (input || '—') : '—';
  }

  /**
   * Returns a small severity chip as an HTML string.
   * lv: 'd' | 'i' | 'w' | 'e'
   */
  function _levelChipHtml(/** @type {string} */ lv) {
    const letter = ({ d: 'D', i: 'I', w: 'W', e: 'E' })[lv] ?? lv.toUpperCase();
    return `<span class="lv-chip lv-${lv}">${letter}</span>`;
  }

  /**
   * Wrap a log row in the unified News-style grid: time on the left,
   * optional level chip, message content in the middle (flex-grow),
   * optional tag chip on the right. All four tabs (Agent / Console /
   * Ticks / System) route through this helper so every row reads with
   * the same shape.
   */
  function _logRow(timeInput, contentHtml, tagText, rowClass, lv = '') {
    const ts   = _simpleTime(timeInput);
    const chip = lv ? _levelChipHtml(lv) : '';
    const tag  = tagText ? `<span class="log-row-tag">${_escAttr(String(tagText))}</span>` : '';
    return `<div class="log-row ${rowClass || ''}">${ts}${chip}<span class="log-row-msg">${contentHtml || ''}</span>${tag}</div>`;
  }

  /**
   * Numeric sort key for timestamp inputs. Accepts a Date, an ISO
   * string, or an upstream-formatted log line. Used by every tab's
   * rendering branch to sort rows latest-first (operator: "agents,
   * terminal, ticks, system, news should show the rows with latest
   * timestamps first in descending order"). Unparseable inputs sort
   * to 0 so they land at the bottom rather than scrambling the order.
   */
  function _tsKey(input) {
    if (!input) return 0;
    if (input instanceof Date) return +input || 0;
    if (typeof input !== 'string') return 0;
    if (/^\d{4}-\d{2}-\d{2}/.test(input)) {
      const norm = input.includes('T') || input.includes('Z')
        ? input
        : input.replace(' ', 'T') + '+05:30';
      return +new Date(norm) || 0;
    }
    return Date.parse(input) || 0;
  }

  function sysClass(l) {
    const s = String(l ?? '');
    return s.includes('ERROR') ? 'log-error' : s.includes('WARNING') ? 'log-warning' : 'log-info';
  }

  // Console tab mode filter — when gateByMode is active, only show events
  // whose detail text starts with the mode's [TAG] prefix OR has no known
  // mode prefix (global/system events are always shown).
  function _terminalMatchesMode(/** @type {string} */ detail) {
    if (!_gatingMode) return true;
    const prefix = _terminalPrefixFor(_gatingMode);
    const hasKnownPrefix = _TERMINAL_PREFIXES.some(p => detail.startsWith(p));
    if (!hasKnownPrefix) return true; // global event — always show
    return prefix ? detail.startsWith(prefix) : true;
  }

  /** Console-specific order status class (subset used in merged stream). */
  function _terminalOrderCls(status, transactionType) {
    if (status === 'FILLED')          return 'log-agent-success';
    if (status === 'UNFILLED')        return 'log-agent-failed';
    if (status === 'OPEN')            return 'log-agent-alert';
    if (transactionType === 'BUY')    return 'log-agent-success';
    return 'log-info';
  }

  /** Build {ts, html}[] entries from the command history. */
  function _terminalCmdLines() {
    return cmdHistory.map(h => {
      const cls = h.status === '✓' ? 'log-agent-success'
                : h.status === '✗' ? 'log-agent-failed'
                : 'log-info';
      const chips = h.fields ? Object.entries(h.fields)
        .map(([k, v]) => `<span class="log-chip"><span class="log-chip-key">${k}:</span>${v}</span>`)
        .join(' ') : '';
      const content = `${h.status || ''} ${h.message || ''} ${chips}`.trim();
      const lv = cls === 'log-agent-success' ? 'i' : cls === 'log-agent-failed' ? 'e' : 'd';
      return { ts: h.time, html: _logRow(h.time, content, 'CMD', cls, lv) };
    });
  }

  /** Build {ts, html}[] entries from the order rows (filtered by mode). */
  function _terminalOrderLines() {
    return (orderRows || [])
      .filter(o => !_gatingMode || (o?.mode || 'live') === _gatingMode)
      .map(o => {
        const status  = (o.status || '').toUpperCase();
        const cls     = _terminalOrderCls(status, o.transaction_type);
        const price   = ((o.fill_price != null) ? '@' + priceFmt(o.fill_price) : null)
                     || ((o.initial_price != null) ? '@' + priceFmt(o.initial_price) : '');
        const sym = o.symbol
          ? `<span class="log-sym-cell" role="button" tabindex="0" data-sym="${_escAttr(o.symbol)}" data-exch="${_escAttr(o.exchange || '')}" title="${_escAttr(o.symbol)}">${_escAttr(formatSymbol(o.symbol))}</span>`
          : '';
        const content = `◆ ${o.transaction_type || '?'} ${o.quantity ?? '?'} ${sym} ${price} · ${o.account || '?'}`;
        const ts = o.created_at || o.order_timestamp;
        const lv = cls === 'log-agent-success' ? 'i' : cls === 'log-agent-failed' ? 'e' : cls === 'log-agent-alert' ? 'w' : 'd';
        return { ts, html: _logRow(ts, content, 'ORDER', cls, lv) };
      });
  }

  /** Build {ts, html}[] entries from the agent log (filtered by mode prefix). */
  function _terminalAgentLines() {
    return (agentLog || [])
      .filter(e => {
        const detail = String(e.trigger_condition || e.detail || '');
        return _terminalMatchesMode(detail);
      })
      .map(e => {
        const cond = chipsFromJson(e.trigger_condition) || (e.trigger_condition || '');
        return { ts: e.timestamp, html: _logRow(e.timestamp, cond, 'AGENT', 'log-agent-default', 'd') };
      });
  }

  function _terminalHtml() {
    // Each source contributes a row in the unified News-style grid
    // (time · message · tag). Rows are kept as {ts, html} pairs so the
    // merged stream can be sorted latest-first across all three sources.
    let all = [
      ..._terminalCmdLines(),
      ..._terminalOrderLines(),
      ..._terminalAgentLines(),
    ].sort((a, b) => _tsKey(b.ts) - _tsKey(a.ts));
    // Apply search filter on Console rows
    if (_searchQuery) {
      all = all.filter(x => _rowMatchesSearch(x.html));
    }
    return all.length
      ? all.map((x, i) => {
          const stripe = i % 2 === 0 ? 'row-tint-even' : 'row-tint-odd';
          // Inject stripe class into the outer log-row div.
          return x.html.replace(/^<div class="log-row /, `<div class="log-row ${stripe} `);
        }).join('')
      : '<div class="log-row log-debug"><span class="log-row-msg">No events.</span></div>';
  }

  // ── Download CSV helper ───────────────────────────────────────────────
  // `_csvEscape` used to be a hand-rolled local copy of the SAME escaping
  // rule `$lib/utils/csvExport.js` exports as `csvEscape` — removed
  // 2026-11-29 audit fix in favour of the shared one (byte-identical
  // logic, just no longer duplicated).
  const _csvEscape = csvEscape;
  /** Build and trigger a CSV download for the current visible rows. */
  function _downloadCsv() {
    const date = new Date().toISOString().slice(0, 10);
    let rows = /** @type {string[][]} */ ([]);
    let header = /** @type {string[]} */ ([]);
    let filename = `activity-${logTab}-${date}.csv`;

    if (logTab === 'order') {
      header = ['time', 'ref', 'symbol', 'side', 'qty', 'price', 'status', 'account'];
      rows = filteredOrderRows.map(o => [
        o.created_at || o.order_timestamp || '',
        o.order_id || o.id || '',
        o.symbol || o.tradingsymbol || '',
        o.transaction_type || '',
        o.quantity ?? '',
        o.fill_price ?? o.initial_price ?? '',
        o.status || '',
        o.account || '',
      ]);
    } else if (logTab === 'agent') {
      header = ['time', 'event_type', 'agent_id', 'account', 'message'];
      rows = _agentRows.map(r => {
        const e = r._raw || {};
        const cond = chipsFromJson(e.trigger_condition) || (e.trigger_condition || '');
        // Strip HTML chips from cond for clean CSV output
        const msg = cond.replace(/<[^>]*>/g, '').replace(/\s+/g, ' ').trim();
        return [
          e.timestamp || '',
          e.event_type || '',
          e.agent_id ?? '',
          e.account || '',
          msg,
        ];
      });
    } else if (logTab === 'system') {
      header = ['time', 'level', 'message'];
      rows = _sysRows.map(r => {
        const l = r._rawLine || '';
        const d = parseLogLineDate(l);
        const rest = d ? stripTs(l) : l;
        const lm = String(rest || '').match(/^(ERROR|WARN(?:ING)?|INFO|DEBUG)\b/i);
        return [d ? d.toISOString() : '', lm ? lm[1].toUpperCase() : '', rest];
      });
    } else if (logTab === 'conn') {
      header = ['time', 'account', 'broker_id', 'event_type', 'detail'];
      rows = _connEventRows.map(e => [
        e.event_ts || '',
        e.account || '',
        e.broker_id || '',
        e.event_type || '',
        _fmtConnDetail(e.detail),
      ]);
    } else if (logTab === 'alerts') {
      header = ['time', 'agent', 'event_type', 'conditions', 'channels', 'detail'];
      rows = _alertRows.map(r => {
        const e = r._raw || {};
        return [
          e.triggered_at || '',
          e.agent_name || '',
          e.event_type || '',
          e.conditions_summary || '',
          Array.isArray(e.channels_sent) ? e.channels_sent.join(', ') : '',
          e.detail || '',
        ];
      });
    } else if (logTab === 'console') {
      header = ['time', 'source', 'message'];
      const all = [
        ..._terminalCmdLines().map(x => ({ ...x, src: 'CMD' })),
        ..._terminalOrderLines().map(x => ({ ...x, src: 'ORDER' })),
        ..._terminalAgentLines().map(x => ({ ...x, src: 'AGENT' })),
      ].sort((a, b) => _tsKey(b.ts) - _tsKey(a.ts));
      rows = all.map(x => {
        const msg = x.html.replace(/<[^>]*>/g, '').replace(/\s+/g, ' ').trim();
        return [x.ts || '', x.src || '', msg];
      });
    } else if (logTab === 'simulator') {
      // Operator decision: columns time, kind, scenario, tick_index, symbol, detail
      // No flattening of changes[].
      header = ['time', 'kind', 'scenario', 'tick_index', 'symbol', 'detail'];
      rows = _simRows.map(r => {
        const e = r._raw || {};
        const detail = e.kind === 'started' || e.kind === 'stopped'
          ? (e.note || '')
          : e.kind === 'order'
            ? `${(e.order?.side || '')} ${e.order?.qty ?? ''} ${e.order?.symbol || ''}`
            : `tick ${e.tick_index ?? ''} · ${e.scenario || ''}`;
        const sym = e.kind === 'order' ? (e.order?.symbol || '') : '';
        return [
          e.ts || '',
          e.kind || '',
          e.scenario || '',
          e.tick_index ?? '',
          sym,
          detail,
        ];
      });
    } else {
      return; // news tab: download is disabled (handled in the button)
    }

    const csvLines = [header, ...rows]
      .map(row => row.map(_csvEscape).join(','))
      .join('\r\n');
    // 2026-11-29 audit fix: the hand-rolled blob/anchor/revoke block here
    // never called `URL.revokeObjectURL`, leaking one blob URL per
    // export. `downloadCsv` (shared with `exportRowsToCsv` in
    // `$lib/utils/csvExport.js`) owns that now — LogPanel keeps building
    // its own `\r\n`-joined CSV text (its row shape, built per-tab above,
    // doesn't fit `exportRowsToCsv`'s `{header,key,format}` column
    // shape), it just stops hand-rolling the download mechanics.
    downloadCsv(csvLines, filename);
  }

</script>

<!-- Unified header — CardHeader owns left/middle/right layout: scrollable middle
     zone for tabs + filters, canonical CardControls buttons (search,
     download). hideFullscreen=true suppresses card-portal fullscreen;
     LogPanel's own modal-open button sits in the right snippet instead. -->
<div class="lp-header-wrap" class:ctx-modal={context === 'modal'}>
<CardHeader
  title={label}
  {onRefresh}
  refreshAlwaysVisible={context === 'modal'}
  bind:refreshLoading
  bind:filter={_searchQuery}
  showSearch={true}
  onDownload={logTab === 'news' ? null : (onDownload ?? _downloadCsv)}
  hideFullscreen={true}
>
  {#snippet middle()}
    <AlgoTabs
      tabs={VISIBLE_TABS.map(([id, lbl]) => ({ id, label: lbl }))}
      bind:value={logTab}
      onChange={onTabChange}
      compact={true}
    />
    {#if _showAccountFilter && !hideInlineAccountFilter}
      <ActivityAccountSelect
        bind:value={_internalAccountFilter}
        availableAccounts={_availableAccounts} />
    {/if}
  {/snippet}
  {#snippet right()}
    {#if context === 'modal'}
      <button type="button" class="lp-close-btn"
              title="Close" aria-label="Close activity log"
              onclick={() => onClose?.()}>×</button>
    {:else}
      <!-- Fullscreen deep-links into ActivityLogModal. As of the
           2026-10-13 CardHeader/Activity-panel consistency sweep,
           'alerts' is a default tab everywhere (including the modal),
           so no tab needs to be excluded here any more — previously
           this button hid itself entirely on the alerts tab because
           the modal couldn't show it. -->
      <button type="button" class="lp-fs-btn"
              title="Open fullscreen"
              aria-label="Open fullscreen"
              onclick={() => openActivityModal(/** @type {'order'|'agent'|'alerts'|'console'|'simulator'|'system'|'conn'|'news'} */ (logTab))}>

        <svg width="13" height="13" viewBox="0 0 16 16" fill="none" aria-hidden="true">
          <path d="M2 6V2h4M14 6V2h-4M2 10v4h4M14 10v4h-4"
                stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>
        </svg>
      </button>
    {/if}
  {/snippet}
</CardHeader>
</div><!-- /.lp-header-wrap -->

<div class="lp-body-wrap {_expanded ? 'lp-body-expanded' : ''}" class:lp-tall={isTall} class:lp-body-card={context === 'card' || context === 'card-wide'}>
{#if logTab === 'news'}
  <!-- News tab — rendered via shared NewsList component in algo palette.
       Activity surface flavour: 2-column magazine flow (same as dashboard
       activity card), source chip suppressed since the Activity header
       already carries the filter chips and a duplicate per-row source
       pill clutters the flow. Single shared component — no fork. -->
  <div class="log-panel log-news-panel {heightClass}">
    <NewsList
      limit={50}
      showRefreshTime={true}
      pollMs={2 * 60 * 1000}
      emptyMessage="No headlines."
      columns={2}
      showSource={false}
    />
  </div>
{:else if logTab === 'order'}
  <!-- Order tab — real render path: `_derivedOrderEvents` mapped to plain
       `.log-row` divs below (NOT <OrderCard> — that component is used by
       the separate /orders Order Activity book, not this tab). The mode
       filter strip below selects which AlgoOrder rows are shown (All
       shows everything — matching the "All status" card on /orders);
       previously this branch routed through UnifiedLog (which merged
       agent fires in) and the mode-specific branches rendered text spans
       inside a <pre>. -->
  {#if !_gatingMode}
    <!-- 2026-10-18 fix — the `{#if}` used to wrap only the `{#each}`
         chips INSIDE `.om-bar`, so the `.om-bar` div itself (with its
         own padding/margin/border) still rendered — empty — whenever
         gateByMode was active (the DEFAULT: both LogPanel's own
         `gateByMode` prop and ActivityLogSurface's, the wrapper every
         real mount goes through, default to `true`). An empty div with
         `.om-bar`'s padding+margin+border is pure wasted vertical space
         above the first row (operator report: "space wasted before the
         first row"). Moved the `{#if}` to gate the WHOLE element so
         nothing — not even the empty box — renders when there are no
         mode chips to show. -->
    <div class="om-bar">
      <!-- Mode chip strip is hidden when gateByMode is active — the header
           chip already shows the active mode and the filter is implicit. -->
      {#each _ORDER_MODE_TABS as [val, label]}
        <button class="om-chip {orderModeFilter === val ? 'om-on' : ''} om-chip-{val}"
                onclick={() => orderModeFilter = /** @type {any} */ (val)}>
          {label}
        </button>
      {/each}
      <!-- Account filter moved to the tab row above per operator. -->
    </div>
  {/if}
  <div class="lp-order-scroll {heightClass}">
    {#if _derivedOrderEvents.length}
      <div class="log-panel log-rows {multiColumn ? 'lp-multicol' : ''}">
        {#each _derivedOrderEvents as evt (evt.id)}
          {@const _evtLv = _orderEvtCls(evt.kind) === 'log-row-error' ? 'e' : _orderEvtCls(evt.kind) === 'log-row-warn' ? 'w' : (_orderEvtCls(evt.kind) === 'log-row-ok' || _orderEvtCls(evt.kind) === 'log-row-info') ? 'i' : 'd'}
          <div class="log-row {_orderEvtCls(evt.kind)}">
            {@html _dualTsHtml(evt.ts)}
            {@html _levelChipHtml(_evtLv)}
            <span class="log-row-tag">{(evt.kind || '').toUpperCase()}</span>
            <span class="log-row-msg">{evt.message || ''}</span>
          </div>
        {/each}
      </div>
    {:else}
      <div class="log-debug py-2 text-left">No orders today.</div>
    {/if}
  </div>
{:else}
<!-- Unified News-style row layout — every row is `[time · msg · tag]`
     so the four tabs (Agents · Console · Ticks · System) read with
     the same shape as the News tab above. Time chip inherits the
     page-header `.algo-ts` font (mono cyan tabular-nums) so the
     wall clock and every log row are in the same visual rhythm. -->
<!-- Each log row gets its own DOM node via keyed {#each}, so a
     poll-driven update only touches rows whose data actually
     changed. Audit defect #11 (the old @html-joined-string
     approach destroyed all row DOM identity on every poll,
     killing text selection inside the log). -->
{/if}
{#if logTab !== 'news' && logTab !== 'order'}
<!-- 2026-10-18 fix (operator: "in dashboard, I am seeing the area with
     the text no system area yet. It is showing for news tab... should
     not be there") — this whole block is the row-renderer for
     console/agent/alerts/simulator/conn/system; 'news' and 'order' are
     FULLY handled by the if/else-if chain above (NewsList / the Order
     tab's own `.log-row` renderer), but this div had no gate of its own,
     so it rendered UNCONDITIONALLY
     after that chain closed — for 'news'/'order', none of ITS OWN
     branches match either, so it fell through to the bare {:else}
     (the "system" empty-state), appending "No system entries yet."
     underneath the real News/Order content. -->
<div class="log-panel log-rows {heightClass} {multiColumn && logTab !== 'order' ? 'lp-multicol' : ''}">
  {#if logTab === 'console'}
    {@html _terminalHtmlDerived}
  {:else if logTab === 'agent'}
    {#if _agentRows.length}
      {#each _agentRows as r (r.key)}{@html r.html}{/each}
    {:else}
      <div class="log-row log-debug"><span class="log-row-msg">No agent events yet.</span></div>
    {/if}
  {:else if logTab === 'alerts'}
    {#if _alertRows.length}
      {#each _alertRows as r (r.key)}{@html r.html}{/each}
    {:else}
      <div class="log-row log-debug"><span class="log-row-msg">No alert events yet.</span></div>
    {/if}
  {:else if logTab === 'simulator'}
    {#if _simRows.length}
      {#each _simRows as r (r.key)}{@html r.html}{/each}
    {:else}
      <div class="log-row log-debug"><span class="log-row-msg">No simulator ticks yet.</span></div>
    {/if}
  {:else if logTab === 'conn'}
    {#if _connEventRows.length}
      {#each _connEventRows as ev, i (ev.id ?? (ev.event_ts + ev.account + ev.event_type))}
        {@const _cls = _connEvtCls(ev.event_type)}
        {@const _det = _fmtConnDetail(ev.detail)}
        <div class="lp-conn-row {_cls}" class:row-tint-even={i % 2 === 0} class:row-tint-odd={i % 2 !== 0}>
          <span class="lp-conn-time">{_fmtConnEvtTime(ev.event_ts)}</span>
          {@html _levelChipHtml(_connEvtLv(ev.event_type))}
          <span class="lp-conn-acct font-mono">{ev.account || '—'}</span>
          <span class="lp-conn-broker">{ev.broker_id === 'zerodha_kite' ? 'zerodha' : (ev.broker_id || '—')}</span>
          <span class="lp-conn-type">{_humanizeEventType(ev.event_type)}</span>
          {#if _det}
            <span class="lp-conn-det" title={ev.detail ? JSON.stringify(ev.detail, null, 2) : ''}>{_det}</span>
          {/if}
        </div>
      {/each}
    {:else}
      <div class="log-row log-debug"><span class="log-row-msg">No connection events yet.</span></div>
    {/if}
  {:else}
    {#if _sysRows.length}
      {#each _sysRows as r (r.key)}{@html r.html}{/each}
    {:else}
      <div class="log-row log-debug"><span class="log-row-msg">No system entries yet.</span></div>
    {/if}
  {/if}
</div>
{/if}
</div><!-- /.lp-body-wrap -->

{#if _chartModalSym}
  <ChartModal
    symbol={_chartModalSym}
    exchange={_chartModalExch}
    onClose={() => { _chartModalSym = ''; _chartModalExch = ''; }} />
{/if}

{#if _symPanelSym}
  <SymbolPanel
    symbol={_symPanelSym}
    exchange={_symPanelExch}
    onSubmit={() => {}}
    onClose={() => { _symPanelSym = ''; _symPanelExch = ''; }}
  />
{/if}

{#if _ctxMenu}
  <SymbolContextMenu
    symbol={_ctxMenu?.symbol}
    exchange={_ctxMenu?.exchange}
    x={_ctxMenu?.x}
    y={_ctxMenu?.y}
    showOpenInOptions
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
      _ctxSym  = sym;
      _ctxExch = exch;
      // 'log' opens the singleton ActivityLogModal via the store
      // (mounted once in the (algo) layout). 'place-order' / 'chart'
      // still use local _ctxAction state for their own modal mounts
      // below.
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

<!-- ActivityLogModal mounting is layout-owned via the activityModal
     store — no per-component instance. _ctxAction === 'log' now
     opens the singleton via openActivityModal() in the context-menu
     handler. -->


<style>
  /* Header wrapper for the label-branch CardHeader. */
  .lp-header-wrap {
    border-bottom: 1px solid rgba(255,255,255,0.07);
  }

  /* Tab row — legacy path only (no-label mounts). */
  .log-tab-row { gap: 0; align-items: center; }

  /* Modal context: cyan gradient header matching canonical-modal-header. */
  .ctx-modal {
    background: linear-gradient(180deg,
      rgba(34, 211, 238, 0.18) 0%,
      rgba(34, 211, 238, 0.06) 100%);
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.06);
    border-bottom: 1px solid rgba(255, 255, 255, 0.06) !important;
  }

  /* Tab strip wrapper — grows to fill remaining space in the flex row (legacy
     path, currently unused in markup — no element carries this class today).
     Pair with the shared `.scroll-x` utility (app.css) on the element's own
     class= attribute if this wrapper is ever reinstated; the scrollbar-hiding
     mechanics live there now, not duplicated here. */
  .lp-tab-strip-wrap {
    flex: 1 1 0;
    min-width: 0;
    display: flex;
    align-items: stretch;
  }
  /* Allow the AlgoTabs strip itself to be fully visible inside the scrollable
     wrapper — without this the tabs component clips its own overflow and the
     active-tab underline / indicator is cut at the wrapper boundary. */
  .lp-tab-strip-wrap :global(.algo-tabs-strip) { overflow-x: visible; }

  /* Bell icon rendered before the LOG title via CardHeader prefix snippet */

  /* Fullscreen-open button (label-branch, non-modal context) */
  .lp-fs-btn {
    display: flex;
    align-items: center;
    justify-content: center;
    width: 1.4rem;
    height: 1.4rem;
    background: var(--algo-cyan-bg, rgba(34,211,238,0.08));
    border: 1px solid var(--algo-cyan-border, rgba(34,211,238,0.30));
    border-radius: 3px;
    color: var(--c-info);
    cursor: pointer;
    flex-shrink: 0;
    transition: background 0.08s, border-color 0.08s, color 0.08s;
    font-size: var(--fs-xl);
    line-height: 1;
    padding: 0;
  }
  .lp-fs-btn:hover:not(:disabled) {
    background: rgba(34,211,238,0.14);
    border-color: rgba(34,211,238,0.65);
    color: var(--algo-cyan-text, #67e8f9);
  }

  /* Close button in modal context */
  .lp-close-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 1.4rem;
    height: 1.4rem;
    padding: 0;
    background: var(--close-btn-danger-bg);
    border: 1px solid rgba(248, 113, 113, 0.35);
    border-radius: 3px;
    color: var(--c-short);
    font-size: var(--fs-xl);
    cursor: pointer;
    flex-shrink: 0;
    transition: background 0.1s;
  }
  .lp-close-btn:hover { background: var(--close-btn-danger-bg-hover); }

  /* Account multi-select (legacy inline filter — retained for existing
     mounts that pass hideInlineAccountFilter=false). Width clamped so it
     doesn't dominate the tab row. */
  .lp-tabrow-acct {
    align-self: center;
    display: inline-flex;
    min-width: 8rem;
    max-width: 16rem;
  }

  /* Unified row layout for Agents · Console · Ticks · System tabs.
     Mirrors the News tab's `.newslist-row` grid so every log row reads
     with the same shape — time chip on the left, message in the
     middle, optional tag pill on the right. Time chip inherits the
     page-header `.algo-ts` font (mono cyan tabular-nums) but at log
     density (just HH:MM, full dual-zone in the tooltip) so it doesn't
     eat horizontal space the way the previous IST·EDT inline format
     did. Operator: "follow header timestamp in the same font so that
     it does not occupy a lot of space". */
  :global(.log-panel.log-rows) {
    /* Strip the legacy `<pre>` whitespace + monospace block constraints
       so `.log-row` flex children lay out as one row each. */
    white-space: normal;
    padding: 0.25rem 0.55rem;
    line-height: 1.35;
    border-top: 1px solid rgba(255, 255, 255, 0.07);
    /* Scroll containment — without overflow-y:auto the rows overflow
       their parent and the wheel events bubble up to the page,
       scrolling the host instead of the panel. This bit operators
       inside ActivityLogModal where the modal body has overflow:hidden
       so the rows extended past the modal frame. overscroll-behavior
       prevents scroll-chaining once the bottom is reached. */
    overflow-y: auto;
    overscroll-behavior: contain;
  }
  /* News tab uses a different inner component (.log-news-panel) but
     must match .log-rows visually — same padding + same background
     inheritance so switching tabs feels like moving inside one panel,
     not jumping to a different surface. Operator: "news tab background
     should be changed to conn background." */
  :global(.log-panel.log-news-panel) {
    overflow-y: auto;
    overscroll-behavior: contain;
    min-height: 0;
    padding: 0.25rem 0.55rem;
    background: transparent;
  }
  /* Two-column magazine layout for agent / console / system / conn tabs
     on wide viewports. Uses CSS Grid (not column-count) because the panel
     has overflow-y:auto — column-count fails inside scrollable containers
     (browser can't determine column heights so columns collapse or scroll
     horizontally). Grid works correctly with vertical overflow.
     align-content:start prevents the last-row items from stretching to fill
     remaining space. Column divider rendered via background-image gradient
     (column-rule only works with column-count, not grid). */
  :global(.log-panel.log-rows.lp-multicol) {
    display: grid;
    grid-template-columns: 1fr 1fr;
    column-gap: 1.5rem;
    align-content: start;
    /* Column divider between the two grid columns */
    background-image: linear-gradient(
      rgba(148, 163, 184, 0.22) 0%,
      rgba(148, 163, 184, 0.22) 100%
    );
    background-size: 1px 100%;
    background-position: center;
    background-repeat: no-repeat;
  }
  :global(.log-panel.log-rows.lp-multicol .log-row) {
    min-width: 0; /* prevent overflow out of grid cell */
  }
  /* Below 900px the row text gets too narrow for the two-line
     timestamp + message layout to be readable; collapse to single
     column (mirrors NewsList's @media breakpoint). */
  @media (max-width: 900px) {
    :global(.log-panel.log-rows.lp-multicol) {
      display: block;
      background-image: none;
    }
  }
  /* Operator: "for agents, terminal, ticks, and system, the row
     data is indented wasting space. Change the font of timestamp
     so that it occupied less space. make the row data to display
     in the next line of timestamp in the same row, so that you
     can use full available space."
     Layout split into two rows inside the same .log-row:
       row 1: [ time · TAG ]      (compact metadata strip)
       row 2: [ message ]          (full width, uses everything)
     Achieved via flex-wrap + per-child `order` so we don't have
     to restructure the markup. */
  :global(.log-panel.log-rows .log-row) {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    column-gap: 0.4rem;
    row-gap: 0.05rem;
    padding: 0.28rem 0;
    border-bottom: 1px solid var(--sep-color);
    /* Log row text uses the shared log size token, same as the order and
       activity logs. */
    font-size: var(--fs-sm);
    color: var(--algo-slate);
    border-left: none;
  }
  :global(.log-panel.log-rows .log-row:last-child) { border-bottom: 0; }

  :global(.log-panel.log-rows .log-row-time) {
    flex: 0 0 auto;
    order: 0;
    font-family: var(--font-numeric);
    /* Matches .newslist-time (--fs-sm) — same scan-fodder
       proportion as the news tab. */
    font-size: var(--fs-sm);
    color: var(--algo-sky);
    font-variant-numeric: tabular-nums;
    letter-spacing: -0.02em;
    line-height: 1.1;
    opacity: 0.85;
  }
  :global(.log-panel.log-rows .log-row-time-empty) {
    color: var(--algo-muted);
    opacity: 0.55;
    font-style: italic;
  }
  :global(.log-panel.log-rows .log-row-tag) {
    flex: 0 0 auto;
    order: 1;
    font-family: var(--font-numeric);
    /* Bumped with the message size — same proportion as
       .newslist-src on the news tab. */
    font-size: var(--fs-sm);
    color: var(--algo-muted);
    background: rgba(126, 151, 184, 0.10);
    border: 1px solid rgba(126, 151, 184, 0.25);
    padding: 0 5px;
    border-radius: 2px;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    white-space: nowrap;
    line-height: 1.3;
  }
  :global(.log-panel.log-rows .log-row-msg) {
    /* A little smaller than the page base size (2026-10 operator request) —
       still readable for line-by-line scanning but less of a size jump
       against the surrounding compact-density UI. */
    font-size: var(--fs-lg);
    /* flex-basis: 100% pushes msg to its own line below time + tag
       on narrow viewports — mobile convention. Desktop override
       below collapses time + msg into one row. */
    flex: 1 1 100%;
    order: 2;
    min-width: 0;
    overflow-wrap: anywhere;
    text-indent: 0;
    line-height: 1.3;
  }
  :global(.log-panel.log-rows .log-row-msg *) {
    margin: 0;
    padding-left: 0;
    text-indent: 0;
  }
  @media (max-width: 640px) {
    :global(.log-panel.log-rows .log-row) {
      column-gap: 0.3rem;
      max-width: 100%;
    }
    :global(.log-panel.log-rows .log-row-msg) {
      padding-left: 0;
      margin-left: 0;
    }
  }
  /* Desktop ≥1024px — collapse the stacked layout into a single
     row with two columns: [time TAG] | [message]. Matches the
     Bloomberg / TradingView / IBKR convention for log surfaces on
     wide viewports — doubles entries-per-screen without info loss.
     Long messages still wrap inside their own column (the message
     col grows + shrinks but `word-break: break-word` from the rule
     above keeps overflow handled). Mobile layout unchanged. */
  @media (min-width: 1024px) {
    :global(.log-panel.log-rows .log-row) {
      flex-wrap: nowrap;
    }
    :global(.log-panel.log-rows .log-row-msg) {
      flex: 1 1 0;
    }
  }
  /* Row-class semantics now carry through TEXT COLOR ONLY — no inside
     accent (left-border stripe, background tint) per operator
     feedback. Every row sits on the same flat surface, severity reads
     from the message colour so the three-column [time · msg · tag]
     grid stays uncluttered. */
  :global(.log-panel.log-rows .log-row.log-agent-success) { color: var(--c-long); }
  :global(.log-panel.log-rows .log-row.log-agent-failed)  { color: var(--c-short); }
  :global(.log-panel.log-rows .log-row.log-agent-alert)   { color: var(--c-action); }
  :global(.log-panel.log-rows .log-row.log-agent-triggered) { color: var(--algo-orange); }
  :global(.log-panel.log-rows .log-row.log-agent-cooldown)  { color: var(--algo-dim); }
  :global(.log-panel.log-rows .log-row.log-error)   { color: var(--c-short); }
  :global(.log-panel.log-rows .log-row.log-warning) { color: var(--c-action); }
  :global(.log-panel.log-rows .log-row.log-debug)   { color: var(--algo-dim); font-style: italic; }

  .lp-order-scroll {
    flex: 1 1 0;
    min-height: 0;
    overflow-y: auto;
    overscroll-behavior: contain;
    /* 2026-10-18 fix — was `0.4rem 0.2rem` (vertical + horizontal). The
       nested `.log-panel.log-rows` div immediately inside already
       carries the global `.log-panel` class's own `0.75rem` padding
       (app.css) — the same single source of top/bottom breathing room
       every OTHER tab's row container relies on (Agent/Alerts/System/
       etc. render rows directly inside one `.log-panel.log-rows` div,
       no extra wrapper). Order tab's extra outer `.lp-order-scroll`
       wrapper (needed only for the real-touch-scroll fix above) was
       stacking a SECOND vertical padding on top of that, so the Order
       tab had visibly more space before its first row than every
       other tab (operator report). Horizontal padding kept (clears the
       scrollbar gutter); vertical set to 0 so the inner panel's own
       padding is the only vertical spacing, matching the other tabs
       exactly. */
    padding: 0 0.2rem;
  }
  /* Root cause of "order log not scrollable" (operator report, confirmed
     via real touch-gesture Playwright test — programmatic scrollTop
     writes and scrollHeight/clientHeight math both looked fine, only a
     genuine synthesized touch swipe reproduced the failure): the Order
     tab's rows render inside a NESTED `.log-panel.log-rows` div (no
     `{heightClass}`, unlike every other tab) — the shared global rule
     `.log-panel.log-rows { overflow-y: auto; overscroll-behavior: contain; }`
     still applies to it even though it never actually overflows itself
     (it's a plain block sized to fit its own content, so its scrollHeight
     always equals its clientHeight). Chromium's touch-scroll hit-testing
     picks THIS inner, non-overflowing element as the scroll target (it's
     the nearest CSS-overflow:auto ancestor to the touch point) and its
     own `overscroll-behavior: contain` then stops the unused scroll delta
     from chaining up to the real scroll container — `.lp-order-scroll`
     one level out, which genuinely has more content than height. Net
     effect: touch scroll silently does nothing. Fix: the inner wrapper
     is not itself a scroll container in this tab — neutralise the
     inherited overflow/overscroll rules here so `.lp-order-scroll` (the
     single real scroll region) is the only one Chromium considers. */
  .lp-order-scroll .log-panel.log-rows {
    overflow-y: visible;
    overscroll-behavior: auto;
  }
  /* 2026-10-18 fix — the bespoke `.lp-order-scroll .log-row` /
     `.log-row-msg` layout override that used to live here (flex:1 1 0
     with no `order`, no flex-basis:100%) is DELETED. It fought the
     shared `:global(.log-panel.log-rows .log-row)` template's
     mobile-wrap convention (`.log-row-msg{flex:1 1 100%;order:2}`,
     ~line 2420 above) — because the override kept `.log-row-msg` at
     `flex:1 1 0` with no `order`, wrapped message text landed on the
     SAME visual line as time+tag instead of dropping to its own full-
     width line, so a wrapped second line started indented at the
     message's own left edge (wherever that fell after time+tag)
     instead of flush with the row's left edge — wasting space on
     mobile (operator report). The Order tab's `.log-row` markup
     (~line 2046) already uses the exact same class names as every
     other tab's `_logRow()` output, so deleting this override lets it
     fall through to the one shared rule block every other tab already
     uses — no markup change needed, no drift to maintain. Color
     classes below are independent of layout and are unaffected. */
  /* Order log text colors match the OrderBook status card palette:
     placed=amber (running), fill=green (active), cancel=orange, reject=red */
  .lp-order-scroll .log-row-ok    { color: var(--c-long); }
  .lp-order-scroll .log-row-info  { color: var(--c-action); }
  .lp-order-scroll .log-row-warn  { color: var(--algo-orange); }
  .lp-order-scroll .log-row-error { color: var(--c-short); }
  .lp-order-scroll .log-row-debug { color: var(--algo-dim); }

  /* Unified-log container inside the LogPanel — matches the <pre>
     visual context (same background, same overflow) but is a <div>
     so UnifiedLog can use flex layout internally. */
  :global(.log-unified) {
    padding: 0.3rem 0.5rem !important;
  }

  /* .mode-pill / .mode-pill-* CSS MOVED to app.css (2026-10 round 2) — see
     that file's own comment. Was `:global()` here, which only loaded on
     routes that happen to also mount this component; OrderCard.svelte
     (the shared order-row renderer used by both OrderBook.svelte and this
     file's own Orders tab) needed the same classes available unconditionally
     for its new DRAFT pill. The `_modePill`/`*_PILL` JS constants above
     stay in this file (still no live caller here) — they document the
     mode→pill mapping; deleting them is an operator decision, not this
     fix's scope. */

  /* Order-status row classes — supplement the existing log-agent-* set.
     CANCELLED: muted slate — the order is gone but not an error. Uses
     --algo-dim (#94a3b8/148,163,184 family), matching the shared
     .algo-status-card[data-status="cancelled"] block in app.css and
     OrderTimelineDrawer's cancel kind color — was var(--algo-muted)
     (#7e97b8), a different gray family (2026-10 P1 audit fix).
     REJECTED: stronger red than UNFILLED — broker hard-rejected.
     SHADOW_OK: orange — matches the SHADOW mode pill, not a fill. */
  :global(.log-order-cancelled) { color: var(--algo-dim); }
  :global(.log-order-rejected)  { color: var(--c-short); }
  :global(.log-order-shadow-ok) { color: var(--algo-orange); }

  /* Order-tab mode subnav — [All / Paper / Live / Sim] chip strip.
     Colours mirror the .mode-pill-* tokens so the subnav reads as the
     same vocabulary the mode pills inside the rows already use. */
  .om-bar {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    padding: 0.18rem 0;
    margin-bottom: 0.2rem;
    border-bottom: 1px dashed rgba(251,191,36,0.12);
    flex-wrap: wrap;
  }
  /* Mode chips and the account multi-select are siblings now —
     `.om-bar` flips from inline-flex to flex so the chip group on
     the left and the multi-select on the right co-exist on one
     row. The chip group keeps its segmented look via inline-flex
     on the wrapping span. */
  .om-bar > .om-chip ~ .om-chip { margin-left: 0; }
  .om-chip {
    background: transparent;
    border: 1px solid rgba(255,255,255,0.10);
    border-right-width: 0;
    padding: 0.1rem 0.55rem;
    font-family: var(--font-numeric);
    font-size: var(--fs-xs);
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    /* A3 (2026-09 audit) — was rgba(200,216,240,0.55); same alpha as the
       .cell-muted token, so reused directly. Consistent with :hover
       below, which already uses var(--algo-slate) directly — this
       component already tolerates the token on whichever surface it
       mounts (verified: LogPanel is public-mounted on /market and
       /performance, but .om-chip's sibling :hover rule already proves
       --algo-slate resolves correctly wherever this class renders). */
    color: var(--algo-slate-muted);
    cursor: pointer;
    transition: background 0.1s, color 0.1s;
  }
  .om-chip:first-child { border-top-left-radius: 3px; border-bottom-left-radius: 3px; }
  .om-chip:last-child  { border-right-width: 1px; border-top-right-radius: 3px; border-bottom-right-radius: 3px; }
  .om-chip:hover { color: var(--algo-slate); }
  .om-chip.om-on.om-chip-all    { background: var(--c-action-14); color: var(--c-action); border-color: rgba(251,191,36,0.45); }
  /* Paper — sky, matching .mode-pill-paper (uses the --algo-sky family
     throughout; was previously a mismatched darker blue literal). */
  .om-chip.om-on.om-chip-paper  { background: var(--algo-sky-bg); color: var(--algo-sky); border-color: var(--algo-sky-border); }
  /* LIVE chip on the Order-tab mode filter — red to match LIVE pill
     + LIVE banner. Operator selects "Live" → red glow signals "I'm
     about to look at real-broker orders". */
  .om-chip.om-on.om-chip-live   { background: var(--c-short-14); color: var(--c-short); border-color: rgba(248,113,113,0.45); }
  /* Sim — canonical green var(--c-long), grouped with Replay below
     (both sandbox/safe modes), matching .mode-pill-sim. */
  .om-chip.om-on.om-chip-sim    { background: rgba(74,222,128,0.14); color: var(--c-long); border-color: rgba(74,222,128,0.45); }
  /* Shadow — orange, matching the mode pill palette */
  .om-chip.om-on.om-chip-shadow { background: rgba(251,146,60,0.14); color: var(--algo-orange); border-color: rgba(251,146,60,0.45); }
  /* Replay — canonical green var(--c-long) */
  .om-chip.om-on.om-chip-replay { background: rgba(74,222,128,0.14); color: var(--c-long); border-color: rgba(74,222,128,0.45); }

  /* Agents-tab Level/Kind filter bar CSS removed (2026-10, operator:
     "remove log info level buttons and the other buttons like bracket,
     order, alert, etc in the agents log panel") — .agent-filter-bar/
     .agent-filter-group/.agent-filter-label/.agent-filter-chip no
     longer have any markup to style. */

  /* Preflight verdict chip — ✓ when basket_margin / Kite preflight
     accepted the order, ✗ when it pushed back. Hover the chip to see
     the broker's reason in the title attribute. */
  :global(.log-pf) {
    display: inline-block;
    margin: 0 0.15rem;
    padding: 0 0.25rem;
    font-family: var(--font-numeric);
    font-size: var(--fs-xs);
    font-weight: 800;
    border-radius: 2px;
    cursor: help;
  }
  :global(.log-pf-ok)  { color: var(--c-long); background: var(--c-long-10); }
  :global(.log-pf-bad) { color: var(--c-short); background: rgba(248,113,113,0.12); }

  /* Chart icon inside the <pre> log rows — inline-flex so it sits flush
     next to the monospace text without breaking the line. Overrides the
     global .row-chart-btn margin-left with a tighter value for the dense
     log context. SVG pointer-events: none ensures target.closest() always
     lands on the <button>, not the inner <path>. */
  :global(.log-chart-btn) {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    vertical-align: middle;
    width: 1rem;
    height: 1rem;
    margin: 0 0.18rem 0 0.08rem;
    padding: 0;
    border: 1px solid rgba(34, 211, 238, 0.45);
    background: rgba(34, 211, 238, 0.12);
    color: var(--c-info);
    border-radius: 2px;
    cursor: pointer;
    flex-shrink: 0;
    line-height: 1;
  }
  :global(.log-chart-btn:hover) {
    background: var(--algo-cyan-bg-strong);
    border-color: rgba(103, 232, 249, 0.65);
    color: var(--algo-cyan-text);
  }
  :global(.log-chart-btn svg) { pointer-events: none; }

  /* Symbol span inside log rows — acts as a clickable affordance.
     Underline on hover keeps it scan-tight (no icon, just text). */
  :global(.log-sym-cell) {
    cursor: pointer;
    border-radius: 2px;
    transition: color 0.1s;
  }
  :global(.log-sym-cell:hover) {
    color: var(--algo-sky);
    text-decoration: underline;
  }

  /* Lot chip — shown after the symbol for F&O instruments.
     Displays contracts ÷ lot_size as "NL" (e.g. "2L" = 2 lots).
     Amber palette matches the action-intent vocabulary already used
     for order chips and mode pills. */
  :global(.log-lot-chip) {
    font-size: var(--fs-xs);
    font-weight: 700;
    background: rgba(251,191,36,0.12);
    color: var(--algo-amber);
    border: 1px solid rgba(251,191,36,0.30);
    border-radius: 2px;
    padding: 0 0.25rem;
    margin-left: 0.2rem;
    font-variant-numeric: tabular-nums;
    vertical-align: middle;
  }

  /* ── Inline Cancel / Modify action strip on OPEN broker OrderCards ─── */
  .lp-oc-actions {
    display: flex;
    align-items: center;
    gap: 0.3rem;
    margin-top: 0.4rem;
  }
  .lp-oc-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 1.4rem;
    height: 1.4rem;
    padding: 0;
    border-radius: 3px;
    cursor: pointer;
    background: none;
    transition: background 0.1s, border-color 0.1s, color 0.1s;
    flex-shrink: 0;
  }
  .lp-oc-btn:disabled { opacity: 0.4; cursor: progress; }
  /* Modify — cyan-400 palette (matches all other edit affordances) */
  .lp-oc-modify {
    border: 1px solid rgba(34,211,238,0.45);
    color: var(--c-info);
  }
  .lp-oc-modify:hover:not(:disabled) {
    background: var(--c-info-14);
    border-color: rgba(103,232,249,0.65);
    color: var(--algo-cyan-text);
  }
  /* Cancel — destructive --btn-sell-* family (2026-10 P1 audit fix),
     unified with HeldOrdersCard's .held-cancel + ChaseCard's .cc-kill
     recipe: border + resting color from the token, hover swaps only
     the background. Was a hand-rolled rgba(248,113,113,…) recipe. */
  .lp-oc-cancel {
    border: 1px solid var(--btn-sell-border);
    color: var(--c-short);
  }
  .lp-oc-cancel:hover:not(:disabled) { background: var(--btn-sell-bg-hi); }
  /* Reconcile — sky-400 palette ("sync / refresh", distinct from
     destructive red and edit cyan). Matches the /orders standalone
     reconcile button so the affordance reads identically on both
     surfaces. */
  .lp-oc-reconcile {
    border: 1px solid rgba(125,211,252,0.55);
    color: var(--algo-sky);
  }
  .lp-oc-reconcile:hover:not(:disabled) {
    background: rgba(125,211,252,0.18);
    border-color: rgba(186,230,253,0.85);
    color: var(--algo-sky-text);
  }


  /* Search input row below the tab strip */
  .lp-search-row {
    display: flex;
    align-items: center;
    gap: 0.3rem;
    padding: 0.25rem 0.3rem;
    border-bottom: 1px solid rgba(255, 255, 255, 0.06);
    background: rgba(0, 0, 0, 0.12);
  }
  .lp-search-input {
    flex: 1 1 0;
    min-width: 0;
    height: 1.5rem;
    padding: 0.2rem 0.5rem;
    background: rgba(15, 23, 42, 0.7);
    border: 1px solid rgba(251, 191, 36, 0.28);
    border-radius: 3px;
    color: var(--algo-slate);
    font-size: var(--fs-sm);
    font-family: inherit;
    outline: none;
    transition: border-color 0.08s;
  }
  .lp-search-input:focus { border-color: var(--c-action); }
  .lp-search-input::placeholder { color: var(--algo-muted); opacity: 0.7; }
  .lp-search-clear {
    flex-shrink: 0;
    width: 1.2rem;
    height: 1.2rem;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    background: none;
    border: 1px solid rgba(248, 113, 113, 0.30);
    border-radius: 3px;
    color: var(--c-short);
    font-size: var(--fs-base);
    line-height: 1;
    cursor: pointer;
    padding: 0;
    font-family: monospace;
    transition: background 0.08s;
  }
  .lp-search-clear:hover { background: rgba(248, 113, 113, 0.12); }

  /* Expand / contract: the body wrapper is normally flex-1 (inherits
     from the heightClass on the child panels). When expanded, we grow
     the wrapper beyond its default flex allocation — add min-height so
     the panel is visually taller in its flex context. */
  .lp-body-wrap {
    display: contents; /* transparent wrapper — no layout change by default */
  }
  .lp-body-wrap.lp-body-expanded {
    display: flex;
    flex-direction: column;
    flex: 1 1 0;
    min-height: min(600px, 70vh);
    min-height: min(600px, 70svh);
  }
  /* Card context — clamp the body to a fixed height so tab switching
     doesn't cause card reflow. Content scrolls within the fixed zone. */
  .lp-body-wrap.lp-body-card {
    display: flex;
    flex-direction: column;
    height: 320px;
    overflow-y: auto;
  }
  /* Height-only expand for label-based panel (no viewport overlay).
     Grows the body in-place; overflow-y allows inner scrollers to
     remain active. */
  .lp-body-wrap.lp-tall {
    display: flex;
    flex-direction: column;
    height: min(85vh, 1100px);
    overflow-y: auto;
  }

  /* Allow ch-middle to be the single horizontal scroll container for tabs +
     account select combined. Without this override, algo-tabs-strip fills
     ch-middle entirely via max-width:100% and clips internally, leaving the
     account select pushed off-screen and non-scrollable. */
  :global(.lp-header-wrap .algo-tabs-strip) {
    overflow-x: visible;
    max-width: none;
    flex-shrink: 0;
  }

  /* Conn tab — structured connection event rows */
  .lp-conn-row {
    display: flex;
    align-items: center;
    column-gap: 0.4rem;
    row-gap: 0.05rem;
    padding: 0.28rem 0;
    font-size: var(--fs-sm);
    flex-wrap: wrap;
    border-bottom: 1px solid var(--sep-color);
  }
  .lp-conn-row:last-child {
    border-bottom: none;
  }
  .lp-conn-time   { flex: 0 0 auto; white-space: nowrap; color: var(--c-info); font-size: var(--fs-sm); }
  .lp-conn-acct   { flex-shrink: 0; min-width: 3.5rem; color: var(--algo-slate); }
  .lp-conn-broker { flex-shrink: 0; min-width: 3rem; color: var(--text-muted); }
  .lp-conn-type   { flex-shrink: 0; min-width: 8rem; font-weight: 500; }
  .lp-conn-det    { flex: 1 1 0; min-width: 0; overflow: hidden; text-overflow: ellipsis; color: var(--algo-muted); white-space: normal; overflow-wrap: break-word; font-size: var(--fs-lg); }
  .lp-conn-row.conn-ev-green { color: var(--c-long); }
  .lp-conn-row.conn-ev-red   { color: var(--c-short); }
  .lp-conn-row.conn-ev-amber { color: var(--c-action); }
  .lp-conn-row.conn-ev-muted { color: var(--algo-muted); }

  @media (max-width: 640px) {
    .lp-conn-acct { word-break: break-all; }
  }

  @media (min-width: 1024px) {
    .lp-conn-row { flex-wrap: nowrap; }
  }

</style>
