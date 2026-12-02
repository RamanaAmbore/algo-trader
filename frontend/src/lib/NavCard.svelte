<script>
  /**
   * NavCard — partner NAV slice + optional firm-aggregate panel.
   *
   * Rendered at the top of /performance, between the page header and the
   * existing tab strip. Hidden entirely for anonymous / demo sessions.
   *
   * Role rules:
   *   partner              → single "YOUR SHARE" panel
   *   designated / admin   → two panels: YOUR SHARE (left) + FIRM NAV (right)
   *                          YOUR SHARE panel hides when share_pct === 0
   *   anonymous / 401      → card hidden (silent swallow)
   */
  import { onMount, onDestroy, untrack } from 'svelte';
  import { fetchMyNav, fetchFirmNavPublic } from '$lib/api';
  import { createTickFlash } from '$lib/data/tickFlash.svelte.js';
  import { authStore, visibleInterval, formatDualTz } from '$lib/stores';
  import { priceFmt, pctFmt, aggCompact } from '$lib/format';
  import { positionsDayPnlStore } from '$lib/data/positionsDayPnlStore.svelte.js';
  import { holdingsDayPnlStore } from '$lib/data/holdingsDayPnlStore.svelte.js';
  import { combineFirmDayPnlLegs } from '$lib/data/nav.js';
  import { portfolioAggregates } from '$lib/data/portfolioStore.svelte.js';
  import { buildBreakdownRows, uppercaseKeys } from '$lib/data/navCardBreakdown.js';
  import { agAggFmt, NUMERIC_HDR, agDirCellText, mkDirCellText } from '$lib/data/algoGridUtils.js';
  import { acctStyleVars } from '$lib/account';

  /**
   * 2026-11-29 (operator: "divide [cumulative] into realized and
   * unrealized gains... realized gains is historical gains from
   * historical performance") — FIRM NAV's "Cumulative" line splits into
   * two, sourced from PerformancePage.svelte (which already holds both
   * the firm-wide Historical Performance total and the firm-wide live
   * positions/holdings data this card has no access to on its own).
   * Both `null` means "not yet available" — render the single legacy
   * "Cumulative" line in that case rather than a confusing two-line
   * split with half-unknown numbers.
   *
   * `realizedNetAccountTotals` (2026-12-01, NavCard breakdown-popup
   * feature) — the per-account NET breakdown behind `realizedSinceInception`
   * itself (`backend/api/routes/history.py:PnlByAccountMonthResponse.
   * net_account_totals`, same unfiltered fetch `realizedSinceInception`
   * comes from — see PerformancePage.svelte's `_loadRealizedSinceInception()`).
   * Default `{}` (never null) so the breakdown popup's outer-join never
   * needs a null-guard.
   * @type {{ realizedSinceInception?: number|null, unrealizedTotal?: number|null, realizedNetAccountTotals?: Record<string, number> }}
   */
  let { realizedSinceInception = null, unrealizedTotal = null, realizedNetAccountTotals = {} } = $props();

  // Reactive auth state — bridged through $state so reactivity is stable
  // across CSR hydration (avoids the stale-derived $store.x pattern).
  let _auth = $state({ token: null, user: null });
  const _unsub = authStore.subscribe(v => { _auth = v; });
  onDestroy(() => _unsub());

  // Is the visitor authenticated?
  const isLoggedIn  = $derived(!!_auth.token && !!_auth.user);
  const role        = $derived(_auth.user?.role ?? '');
  // Firm-aggregate NAV view — designated (firm owner) + admin (operational
  // support) only. Partner sees per-LP slice via /api/nav/me.
  const canSeeFirm  = $derived(role === 'designated' || role === 'admin');

  /** @type {'loading'|'ready'|'hidden'} */
  let status      = $state('loading');
  let nav         = $state(/** @type {any} */ (null));

  // Computed display values — all derived from the `nav` state atom.
  const sharePct    = $derived(nav ? Number(nav.share_pct ?? 0) : 0);
  const shareNav    = $derived(nav ? Number(nav.share_nav ?? 0) : 0);
  const shareDayPnl = $derived(nav ? Number(nav.share_day_pnl ?? 0) : 0);
  const shareCumPnl = $derived(nav ? Number(nav.share_cum_pnl ?? 0) : 0);
  const contribution= $derived(nav ? Number(nav.contribution ?? 0) : 0);
  const firmNav     = $derived(nav ? Number(nav.firm_nav ?? 0) : 0);
  // firm_day_pnl from the 60s nav poll drifts up to 5 min behind the
  // book poller (which updates at 5s cadence). Override with live store
  // values so the FIRM NAV sub-line stays in sync with PositionStrip's
  // P slot at sub-second latency.
  //
  // Real-money fix (2026-10): positionsDayPnlStore.total/
  // holdingsDayPnlStore.total now propagate a real `null` when no poll has
  // landed for that leg yet this session (matching the margin/cash
  // convention). A plain `a + b` would have let JS's `null → 0` coercion
  // silently drop one leg, producing a confidently-wrong figure.
  // combineFirmDayPnlLegs is `null` only when BOTH legs are null;
  // otherwise it sums whatever is known (include-not-exclude, same idiom
  // as fundsAggregate.js's sumMarginAvail/sumMarginTotal/sumLiveCashTotal).
  const firmDayPnl  = $derived(combineFirmDayPnlLegs(positionsDayPnlStore.total, holdingsDayPnlStore.total));
  const firmCumPnl  = $derived(nav ? Number(nav.firm_cum_pnl ?? 0) : 0);
  const _hasRealizedSplit = $derived(realizedSinceInception != null && unrealizedTotal != null);
  const partnerCount= $derived(nav ? (nav.partner_count ?? 0) : 0);
  // `nav.as_of` arrives as a raw Python isoformat() string (e.g.
  // "2026-09-25T18:30:18.700965+00:00"). Render through the same
  // dual-timezone formatter RefreshButton/LogPanel use, never raw.
  const asOf        = $derived(nav?.as_of ? formatDualTz(new Date(nav.as_of)) : '');

  // Day P&L % relative to NAV (avoids /0 when nav is fresh/zero).
  // firmDayPct is explicitly null when firmDayPnl is null (genuinely
  // unknown) — never computed as 0/0 or coerced from a null numerator.
  const shareDayPct = $derived(shareNav > 0 ? (shareDayPnl / shareNav * 100) : 0);
  const firmDayPct  = $derived(firmDayPnl == null ? null : (firmNav > 0 ? (firmDayPnl / firmNav * 100) : 0));

  // Show YOUR SHARE panel only when the user has a stake
  const showMyShare = $derived(isLoggedIn && sharePct > 0);
  // Show FIRM NAV panel — designated/admin via /me/nav OR ANYONE
  // (including anonymous visitors) via the public /firm-nav route.
  // The public endpoint returns firm-aggregate numbers only; no
  // share/role data leaks.
  const showFirm    = $derived(firmNav > 0);
  // Card is visible when at least one panel should render
  const cardVisible = $derived(showMyShare || showFirm);

  async function load() {
    // Authenticated path — pulls share slice + firm aggregate (when
    // the operator's role permits) in one request.
    if (isLoggedIn) {
      try {
        const data = await fetchMyNav();
        nav    = data;
        status = 'ready';
        return;
      } catch (_) {
        // 401 / network — fall through to the public path so the
        // operator at least sees the firm-aggregate panel.
      }
    }
    // Anonymous / fallback — public firm-aggregate only.
    try {
      const data = await fetchFirmNavPublic();
      nav    = data;
      status = 'ready';
    } catch (_) {
      // Only collapse the card to hidden on the FIRST-load failure
      // (nav still null). If we already had a successful payload,
      // keep showing it — operator gets last-good values until the
      // next poll lands fresh data instead of the card vanishing
      // mid-session on a transient blip.
      if (!nav) status = 'hidden';
    }
  }

  let stopInterval = () => {};

  // Tick-flash — brief directional pulse (green up / red down) on the
  // big-value rows when the 60s poll lands a different number. Matches
  // PositionStrip + /admin/derivatives convention so the operator's
  // muscle memory for "this just refreshed" works everywhere. First
  // sample establishes baseline (no flash on mount). Threshold 0 — flash
  // on ANY real value change, no percentage gate (operator decision
  // 2026-10-19).
  const flash = createTickFlash({ threshold: 0, durationMs: 300 });
  $effect(() => {
    const sn  = shareNav;
    const sdp = shareDayPnl;
    const fn  = firmNav;
    const fdp = firmDayPnl;
    untrack(() => {
      flash.update('shareNav',    sn);
      flash.update('shareDayPnl', sdp);
      flash.update('firmNav',     fn);
      flash.update('firmDayPnl',  fdp);
    });
  });

  onMount(() => {
    load();
    stopInterval = visibleInterval(load, 60_000);
  });

  onDestroy(() => {
    stopInterval();
    flash.dispose();
  });

  // Re-fetch when auth state changes (e.g. user logs in mid-session).
  // The $effect would otherwise fire on first mount alongside onMount,
  // doubling the initial /api/nav/me call. Track the prior value inside
  // the effect itself (initialized to undefined) so the first run is a
  // no-op "remember the current value"; subsequent runs only call load()
  // when isLoggedIn actually flips.
  let _prevLoggedIn = /** @type {boolean | undefined} */ (undefined);
  $effect(() => {
    const now = isLoggedIn;
    if (_prevLoggedIn !== undefined && now !== _prevLoggedIn) {
      load();
    }
    _prevLoggedIn = now;
  });

  function signLabel(val) {
    if (val > 0) return '+';
    if (val < 0) return '';   // minus already in number
    return '';
  }

  function pnlClass(val) {
    if (val > 0) return 'nav-gain';
    if (val < 0) return 'nav-loss';
    return 'nav-zero';
  }

  // ── Click-to-explain breakdown popups (2026-12-01) ────────────────────
  //
  // Each FIRM NAV value shown on this card opens a per-account breakdown
  // + formula caption, matching NavStrip's own pill-click popup format
  // (see NavCardBreakdown.svelte's own header for the exact precedent).
  // Lazy-loaded on first click so ag-Grid never lands in the public
  // page's initial bundle.
  //
  // Gated to authenticated users (operator, 2026-12-01): the FIRM NAV
  // panel itself is intentionally visible to anonymous visitors too (see
  // `showFirm`'s own comment above), but the per-account breakdown is an
  // operator-traceability tool, not a public disclosure surface — per-
  // account figures should never be one click away for an anonymous
  // visitor. `isLoggedIn` is this file's own existing auth signal.
  // `_openBreakdown` itself refuses when logged out (defense in depth);
  // the template's own split-branch guard (see `isLoggedIn` checks below)
  // is what actually keeps the values from being marked up as clickable
  // in the first place.
  /** @type {any} */
  let BreakdownComponent = $state(null);
  let _bdOpen = $state(false);
  /** @type {'daypnl'|'realized'|'unrealized'|null} */
  let _bdKind = $state(null);
  /** Root DOM node of the rendered `.nav-card` — read (never written to
   *  reactively) only to resolve which theme wrapper (`.card-theme-cream`
   *  on /performance vs `.card-theme-dark` on /dashboard) this instance
   *  is actually mounted under, so the lazy-loaded popup can match it. */
  let _cardEl = $state(/** @type {HTMLElement|null} */ (null));
  /** @type {'cream'|'dark'} */
  let _bdTheme = $state('cream');

  async function _openBreakdown(/** @type {'daypnl'|'realized'|'unrealized'} */ kind) {
    if (!isLoggedIn) return;
    _bdTheme = _cardEl?.closest('.card-theme-dark') ? 'dark' : 'cream';
    _bdKind = kind;
    _bdOpen = true;
    if (!BreakdownComponent) {
      const mod = await import('$lib/NavCardBreakdown.svelte');
      BreakdownComponent = mod.default;
    }
  }
  // 2026-12-02 fix (audit finding — perf, secondary to the real
  // close/reopen freeze bug fixed in NavCardBreakdown.svelte's own
  // row-data-update effect) — clear `_bdKind` on close too, not just
  // `_bdOpen`. Leaving `_bdKind` set after close keeps `_bdView`/
  // `_dayPnlBreakdown`/`_realizedBreakdown`/`_unrealizedBreakdown` (all
  // `$derived.by` keyed off `_bdKind`) needlessly live while the popup
  // isn't even showing — every later store tick would otherwise
  // recompute these derived chains for nothing. Clearing `_bdKind`
  // makes `_bdView` return `null` while closed, so `rows`/`total` go
  // idle (a stable `[]`/`null`) until the next `_openBreakdown(kind)`
  // sets `_bdKind` again. This does NOT by itself fix the freeze — the
  // freeze was a dead `$effect` dependency set inside
  // NavCardBreakdown.svelte, unrelated to what value `_bdKind` holds.
  function _closeBreakdown() { _bdOpen = false; _bdKind = null; }
  /** @param {KeyboardEvent} e */
  function _bdKeyHandler(e, kind) {
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); _openBreakdown(kind); }
  }

  /** cellStyle — account-colour stripe, same helper every other
   *  per-account grid in the app uses (NavBreakdown, PerformancePage,
   *  BrokerHealthBadge). */
  function _bdAcctCellStyle(p) { return acctStyleVars(p.data?.account); }
  const _bdLossRed = mkDirCellText({ lossRed: true });

  /**
   * Builds the 4-column ag-Grid colDefs for a breakdown popup:
   * Account | legAHeader | legBHeader | combinedHeader.
   * @param {string} legAHeader
   * @param {string} legBHeader
   * @param {string} combinedHeader
   */
  function _bdColumns(legAHeader, legBHeader, combinedHeader) {
    return [
      { field: 'account', headerName: 'Account', width: 90, minWidth: 70, maxWidth: 110,
        cellClass: 'ag-col-fill ag-col-acct', cellStyle: _bdAcctCellStyle },
      { field: 'legA', headerName: legAHeader, minWidth: 70, flex: 1,
        type: 'numericColumn', headerClass: NUMERIC_HDR,
        cellClass: agDirCellText, valueFormatter: agAggFmt },
      { field: 'legB', headerName: legBHeader, minWidth: 70, flex: 1,
        type: 'numericColumn', headerClass: NUMERIC_HDR,
        cellClass: agDirCellText, valueFormatter: agAggFmt },
      { field: 'combined', headerName: combinedHeader, minWidth: 70, flex: 1,
        type: 'numericColumn', headerClass: NUMERIC_HDR,
        cellClass: _bdLossRed, valueFormatter: agAggFmt },
    ];
  }

  /**
   * @param {string} legAHeader
   * @param {string} legBHeader
   * @param {string} combinedHeader
   */
  function _bdCsvColumns(legAHeader, legBHeader, combinedHeader) {
    const fmt = (v) => (v == null ? '' : String(v));
    return [
      { header: 'Account', key: 'account' },
      { header: legAHeader, key: 'legA', format: fmt },
      { header: legBHeader, key: 'legB', format: fmt },
      { header: combinedHeader, key: 'combined', format: fmt },
    ];
  }

  // Day P&L — Positions leg (positionsDayPnlStore.byAccount) + Holdings
  // leg (holdingsDayPnlStore.byAccount), reconciled to `firmDayPnl` (the
  // SAME combineFirmDayPnlLegs(...) call this card's own Day P&L
  // sub-line already uses) — never a second, independently re-derived
  // total.
  const _dayPnlBreakdown = $derived.by(() =>
    buildBreakdownRows(positionsDayPnlStore.byAccount, holdingsDayPnlStore.byAccount, firmDayPnl));

  // Realized — Historical net leg (server-computed, per-account,
  // `realizedNetAccountTotals` prop) + today's-already-closed leg
  // (`portfolioAggregates.todaysClosedRealizedByAccount`), reconciled to
  // `realizedSinceInception` (= grand_net_total + todaysClosedRealized,
  // the exact figure this card's own Realized span already shows).
  //
  // `uppercaseKeys()` on the historical leg only — it's the one map here
  // NOT already built with `.toUpperCase()` account keys at its own
  // source (an admin-unmasked real broker code's casing isn't
  // guaranteed); without it, the SAME account could silently split into
  // two rows purely from a casing mismatch against the today-closed leg.
  const _realizedBreakdown = $derived.by(() =>
    buildBreakdownRows(uppercaseKeys(realizedNetAccountTotals), portfolioAggregates.todaysClosedRealizedByAccount, realizedSinceInception));

  // Unrealized — positions unrealized leg + live holdings MTM leg (both
  // per-account siblings of the SAME two getters `unrealizedTotal` sums
  // in portfolioStore.svelte.js), reconciled to `unrealizedTotal` itself.
  const _unrealizedBreakdown = $derived.by(() =>
    buildBreakdownRows(portfolioAggregates.positionsUnrealizedByAccount, portfolioAggregates.liveHoldingsTotalByAccount, unrealizedTotal));

  /** Popup chrome (title/caption/columns/csv) selected by `_bdKind`. */
  const _bdView = $derived.by(() => {
    if (_bdKind === 'daypnl') return {
      title: 'DAY P&L BREAKDOWN',
      caption: 'Day P&L = Σ Positions Day P&L (baseline-diff vs last session close) + Holdings Day P&L (live LTP × qty vs prev close)',
      columns: _bdColumns('Positions', 'Holdings', 'Day P&L'),
      csvColumns: _bdCsvColumns('Positions', 'Holdings', 'Day P&L'),
      csvFilename: 'nav-card-day-pnl-breakdown.csv',
      data: _dayPnlBreakdown,
    };
    if (_bdKind === 'realized') return {
      title: 'REALIZED BREAKDOWN',
      caption: 'Realized = Historical net P&L (Historical Performance, since inception) + today’s already-closed positions (not yet synced to Historical Performance)',
      columns: _bdColumns('Historical', 'Today', 'Realized'),
      csvColumns: _bdCsvColumns('Historical', 'Today', 'Realized'),
      csvFilename: 'nav-card-realized-breakdown.csv',
      data: _realizedBreakdown,
    };
    if (_bdKind === 'unrealized') return {
      title: 'UNREALIZED BREAKDOWN',
      caption: 'Unrealized = Σ positions.unrealised (open legs only) + Holdings MTM (live LTP × qty − avg cost)',
      columns: _bdColumns('Positions', 'Holdings', 'Unrealized'),
      csvColumns: _bdCsvColumns('Positions', 'Holdings', 'Unrealized'),
      csvFilename: 'nav-card-unrealized-breakdown.csv',
      data: _unrealizedBreakdown,
    };
    return null;
  });

  /** Pinned TOTAL row for the active popup — account:'TOTAL' so the grid's
   *  own getRowClass/stripe treats it like every other pinned total row.
   *  `legA`/`legB` are a display-only sum of the already-reconciled rows
   *  (never a second source of truth for `combined`, which is always the
   *  authoritative card total passed straight through from `buildBreakdownRows`). */
  const _bdTotalRow = $derived.by(() => {
    const d = _bdView?.data;
    if (!d || d.total == null) return null;
    let legASum = /** @type {number|null} */ (null);
    let legBSum = /** @type {number|null} */ (null);
    for (const r of d.rows) {
      if (r.legA != null) legASum = (legASum ?? 0) + r.legA;
      if (r.legB != null) legBSum = (legBSum ?? 0) + r.legB;
    }
    return { account: 'TOTAL', legA: legASum, legB: legBSum, combined: d.total };
  });
</script>

{#if status === 'loading' && isLoggedIn}
  <!-- Skeleton — shown only for ~1 s on first paint when the user is
       authenticated. Anonymous sessions skip straight to hidden. -->
  <div class="nav-card nav-skeleton" aria-hidden="true">
    <div class="nav-skel-bar nav-skel-title"></div>
    <div class="nav-skel-bar nav-skel-val"></div>
    <div class="nav-skel-bar nav-skel-sub"></div>
  </div>
{:else if status === 'ready' && cardVisible}
  <div class="nav-card" class:nav-two-panels={showMyShare && showFirm} bind:this={_cardEl}>

    {#if showMyShare}
      <div class="nav-panel">
        <div class="nav-panel-label">YOUR SHARE</div>
        <div class="nav-big tabular-nums {flash.classOf('shareNav')}">
          <span class="nav-currency">₹</span>{aggCompact(shareNav)}
        </div>
        <div class="nav-sub {pnlClass(shareDayPnl)} tabular-nums {flash.classOf('shareDayPnl')}">
          <!-- 2026-12-01 (operator) — "today" (a bare trailing word) gave
               no hint this figure already COMBINES positions + holdings
               Day P&L (`combineFirmDayPnlLegs`/backend `firm_day_pnl`,
               both sum both legs) -- confirmed deliberately correct,
               not a bug, in the same exchange that produced this label.
               "Day P&L" (short, leading) states the real scope clearly,
               distinct from the historical Realized/Unrealized row below. -->
          Day P&L: {signLabel(shareDayPnl)}₹{aggCompact(Math.abs(shareDayPnl))}
          ({signLabel(shareDayPct)}{pctFmt(Math.abs(shareDayPct))}%)
        </div>
        <div class="nav-meta tabular-nums">
          contribution: ₹{aggCompact(contribution)}
          &nbsp;·&nbsp;
          share: {pctFmt(sharePct)}%
        </div>
        {#if shareCumPnl !== 0}
          <div class="nav-cum {pnlClass(shareCumPnl)} tabular-nums">
            Cumulative: {signLabel(shareCumPnl)}₹{aggCompact(Math.abs(shareCumPnl))}
          </div>
        {/if}
      </div>
    {/if}

    {#if showFirm}
      <div class="nav-panel nav-panel-firm" class:nav-panel-divider={showMyShare}>
        <div class="nav-panel-label">FIRM NAV</div>
        <div class="nav-big tabular-nums {flash.classOf('firmNav')}">
          <span class="nav-currency">₹</span>{aggCompact(firmNav)}
        </div>
        <!-- 2026-12-01 (operator: "these two lines can be in one row
             if space is available on desktop or mobile") — the
             today-P&L sub-line and the Realized/Unrealized (or
             Portfolio Gain fallback) line share one row whenever this
             panel's own rendered width has room for both; a plain
             `flex-wrap` row does this based on actual available width
             (not a viewport breakpoint — this same card renders at a
             narrower single-panel cap on /performance, `max-width:
             28rem`, see `:not(.nav-two-panels) > .nav-panel` above,
             and would render even narrower inside a /dashboard sidebar
             slot if ever embedded there), falling back to a wrapped
             second line whenever the combined text is too wide for
             the available space — on any viewport, including mobile.
             (A self-querying CSS container query was tried first and
             reverted — an element cannot read its OWN size via
             `@container`; only a DESCENDANT of the sized container
             can, so the rule silently never matched and every line
             stayed stacked. Plain flex-wrap needs no such ancestor.)
             Partner-count meta moved below the row (was previously
             between sub and cum) so the two lines this fix targets are
             adjacent flex children. -->
        <div class="nav-subcum-row">
          <!-- 2026-12-01 (operator: "clicking on nav card values should
               show the formula with values for traceability... the split
               with accounts and formula components") — Day P&L opens a
               per-account breakdown popup (NavCardBreakdown.svelte),
               matching NavStrip's own pill-click popup format. Only
               clickable once a real value is showing (firmDayPnl != null)
               AND the visitor is authenticated (operator, same day: the
               breakdown is an operator-traceability tool, not a public
               disclosure surface — anonymous visitors still see the
               FIRM NAV figures, just not the per-account drill-down).
               Three branches (never a conditional role/tabindex on one
               element) so a non-clickable render is never marked up as
               an interactive control with no real target. -->
          {#if firmDayPnl == null}
            <div class="nav-sub {pnlClass(firmDayPnl)} tabular-nums {flash.classOf('firmDayPnl')}">
              Day P&L: —
            </div>
          {:else if isLoggedIn}
            <div class="nav-sub nav-clickable {pnlClass(firmDayPnl)} tabular-nums {flash.classOf('firmDayPnl')}"
                 role="button" tabindex="0"
                 onclick={() => _openBreakdown('daypnl')}
                 onkeydown={(e) => _bdKeyHandler(e, 'daypnl')}>
              <!-- 2026-12-01 (operator) — see YOUR SHARE panel's
                   identical comment above: "Day P&L" (leading, short)
                   replaces the bare trailing "today", making explicit
                   that this figure already combines positions +
                   holdings Day P&L -- correct, confirmed behavior, not
                   something this rename changes. -->
              Day P&L: {signLabel(firmDayPnl)}₹{aggCompact(Math.abs(firmDayPnl))}
              ({signLabel(firmDayPct)}{pctFmt(Math.abs(firmDayPct ?? 0))}%)
            </div>
          {:else}
            <div class="nav-sub {pnlClass(firmDayPnl)} tabular-nums {flash.classOf('firmDayPnl')}">
              Day P&L: {signLabel(firmDayPnl)}₹{aggCompact(Math.abs(firmDayPnl))}
              ({signLabel(firmDayPct)}{pctFmt(Math.abs(firmDayPct ?? 0))}%)
            </div>
          {/if}
          {#if _hasRealizedSplit}
            <!-- 2026-11-29 — "Cumulative" split into Realized (Historical
                 Performance's own firm-wide grand total, since inception)
                 and Unrealized (today's live mark-to-market on everything
                 still open). Both firm-wide, never scoped by the page's
                 account-filter picker — see PerformancePage.svelte's own
                 comment on `_realizedSinceInception`/`_unrealizedTotal`
                 for why.
                 2026-11-30 (operator: "you can show realized and
                 unrealized in the same row... realized first and then
                 unrealized next") — one row, Realized then Unrealized,
                 each keeping its OWN sign-based color (a profitable
                 realized total sitting next to a losing unrealized one,
                 or vice versa, must still read as two distinct figures,
                 not one blended color).
                 2026-12-01 — both spans are independently clickable; the
                 `_hasRealizedSplit` guard above already guarantees both
                 values are non-null whenever this branch renders.
                 2026-12-01 (operator, same fix as Day P&L above) — the
                 breakdown click is gated to `isLoggedIn`; an anonymous
                 visitor still sees both figures, in plain (non-
                 interactive) text. -->
            <div class="nav-cum tabular-nums">
              {#if isLoggedIn}
                <span class="nav-clickable {pnlClass(realizedSinceInception)}"
                      role="button" tabindex="0"
                      onclick={() => _openBreakdown('realized')}
                      onkeydown={(e) => _bdKeyHandler(e, 'realized')}
                >Realized: {signLabel(realizedSinceInception)}₹{aggCompact(Math.abs(realizedSinceInception))}</span>
              {:else}
                <span class="{pnlClass(realizedSinceInception)}"
                >Realized: {signLabel(realizedSinceInception)}₹{aggCompact(Math.abs(realizedSinceInception))}</span>
              {/if}
              <span class="nav-cum-sep">&nbsp;&middot;&nbsp;</span>
              {#if isLoggedIn}
                <span class="nav-clickable {pnlClass(unrealizedTotal)}"
                      role="button" tabindex="0"
                      onclick={() => _openBreakdown('unrealized')}
                      onkeydown={(e) => _bdKeyHandler(e, 'unrealized')}
                >Unrealized: {signLabel(unrealizedTotal)}₹{aggCompact(Math.abs(unrealizedTotal))}</span>
              {:else}
                <span class="{pnlClass(unrealizedTotal)}"
                >Unrealized: {signLabel(unrealizedTotal)}₹{aggCompact(Math.abs(unrealizedTotal))}</span>
              {/if}
            </div>
          {:else if firmCumPnl !== 0}
            <!-- Fallback while the Realized/Unrealized split hasn't loaded
                 yet (or failed) — the combined figure, relabelled from
                 "Cumulative" to "Portfolio Gain" since it already
                 genuinely combines positions + holdings (per auth.py's
                 own firm_cum_pnl computation), not holdings alone. -->
            <div class="nav-cum {pnlClass(firmCumPnl)} tabular-nums">
              Portfolio Gain: {signLabel(firmCumPnl)}₹{aggCompact(Math.abs(firmCumPnl))}
            </div>
          {/if}
        </div>
        {#if partnerCount > 0}
          <div class="nav-meta">{partnerCount} partner{partnerCount === 1 ? '' : 's'}</div>
        {/if}
      </div>
    {/if}

    {#if asOf}
      <div class="nav-as-of">as of {asOf}</div>
    {/if}

  </div>
{/if}

{#if BreakdownComponent}
  <BreakdownComponent
    open={_bdOpen}
    onClose={_closeBreakdown}
    theme={_bdTheme}
    title={_bdView?.title ?? ''}
    caption={_bdView?.caption ?? ''}
    columns={_bdView?.columns ?? []}
    rows={_bdView?.data?.rows ?? []}
    total={_bdTotalRow}
    csvColumns={_bdView?.csvColumns ?? []}
    csvFilename={_bdView?.csvFilename ?? 'nav-breakdown.csv'}
  />
{/if}

<style>
  /* ── Card shell ─────────────────────────────────────────────────── */
  /* Operator: "flip card decoration between first and second cards
     in performance page." NavCard (primary content — the partner's
     NAV slice) swapped to the WARMER prominent treatment that was
     on .perf-strategy. Strategy thesis below it gets the softer
     palette in return so the visual hierarchy now reads NAV first,
     context-blurb second.

     Colors are sourced from CSS custom properties set by the parent
     route wrapper (.card-theme-cream on /performance, .card-theme-dark
     on /dashboard). Cream values are the defaults when no wrapper is
     present so legacy callers see no change. */
  .nav-card {
    background: var(--card-bg, #f0ead8);
    border: 1px solid var(--card-border, #d4c89f);
    border-radius: 6px;
    padding: 0.9rem 1.1rem 0.75rem;
    margin-bottom: 1rem;
    position: relative;
  }

  /* Two-panel mode: CSS grid 1fr 1fr at ≥768px, stacked below */
  .nav-two-panels {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 0 1.5rem;
    /* as-of line spans the full width */
    grid-template-rows: auto auto;
  }
  /* The as-of line should span both columns when in two-panel mode */
  .nav-two-panels .nav-as-of {
    grid-column: 1 / -1;
  }

  @media (max-width: 767px) {
    .nav-two-panels {
      grid-template-columns: 1fr;
      gap: 1rem 0;
    }
  }

  /* ── Panel ──────────────────────────────────────────────────────── */
  .nav-panel {
    display: flex;
    flex-direction: column;
    gap: 0.18rem;
  }

  /* Vertical divider between panels — replaced by padding gap on mobile */
  @media (min-width: 768px) {
    .nav-panel-divider {
      border-left: 1px solid var(--card-divider, #e0d9cc);
      padding-left: 1.25rem;
    }
  }

  /* Firm NAV — content is centre-aligned inside its panel. In two-
     panel mode this balances the visual weight (YOUR SHARE flush
     left, FIRM NAV centred in its column); when FIRM NAV renders
     alone (designated/admin without a personal share) it sits
     centred in the card via the rule below. */
  .nav-panel-firm {
    align-items: center;
    text-align: center;
  }

  /* Single-panel (partner / firm-only): cap width + centre */
  :not(.nav-two-panels) > .nav-panel {
    max-width: 28rem;
    margin: 0 auto;
  }

  /* ── Labels ─────────────────────────────────────────────────────── */
  /* Canonical .algo-card-title tokens for the dark-theme mount
     (/dashboard). Cream mount (/performance) keeps its champagne
     palette + heavier letter-spacing via the parent theme wrapper
     — those overrides live in .card-theme-cream. Operator
     (2026-07-01): "make header text color uniform across cards.
     GREEKS is good." */
  .nav-panel-label {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: var(--fs-sm);
    font-weight: 700;
    letter-spacing: 0.04em;
    color: var(--card-label-text, var(--c-action));
    text-transform: uppercase;
    margin-bottom: 0.1rem;
  }
  /* Cream mount (/performance) — restore heavier tracking + slightly
     larger label so it reads correctly at the higher card contrast
     ratio. Palette still driven by --card-label-text. */
  :global(.card-theme-cream) .nav-panel-label {
    font-family: inherit;
    font-size: var(--fs-sm);
    letter-spacing: 0.08em;
  }

  /* ── Big NAV number ─────────────────────────────────────────────── */
  .nav-big {
    font-size: var(--fs-2xl); /* 1.55rem — above --fs-xl scale; token added to app.css */
    font-weight: 700;
    color: var(--card-cell-text, #0c1830);
    line-height: 1.1;
    font-variant-numeric: tabular-nums;
  }
  .nav-currency {
    font-size: var(--fs-xl);
    font-weight: 600;
    color: var(--card-currency-text, #4a5872);
    margin-right: 0.05em;
  }

  /* ── Sub-line (day P&L) ─────────────────────────────────────────── */
  .nav-sub {
    font-size: var(--fs-lg);
    font-weight: 600;
    font-variant-numeric: tabular-nums;
  }

  /* ── Sub + Cumulative row — responsive combine (2026-12-01) ──────
     Operator (FIRM NAV panel only): "these two lines can be in one
     row if space is available on desktop or mobile." Plain
     `flex-wrap` — NOT a CSS container query: an element cannot read
     its OWN size via `@container` (only a DESCENDANT of the sized
     container can), so a self-querying attempt here silently never
     matches and the row never combines. `flex-wrap` needs no such
     ancestor — it wraps the second child to its own line purely from
     actual available inline space, which is exactly "one row if it
     fits, else stack", on any viewport including mobile (where the
     panel is often still wide enough once the card goes
     single-column). `width: 100%` makes that available space the
     panel's own already-definite width (`max-width: 28rem` in single-
     panel mode, see `:not(.nav-two-panels) > .nav-panel` above) rather
     than a shrink-to-fit size derived from `.nav-panel-firm`'s
     `align-items: center`. */
  .nav-subcum-row {
    width: 100%;
    display: flex;
    flex-wrap: wrap;
    justify-content: center;
    align-items: baseline;
    column-gap: 0.7rem;
    row-gap: 0.05rem;
  }

  /* ── Meta row (contribution · share%) ──────────────────────────── */
  .nav-meta {
    font-size: var(--fs-sm);
    color: var(--card-muted-text, #7a6b52);
    margin-top: 0.08rem;
    font-variant-numeric: tabular-nums;
  }

  /* ── Cumulative P&L ─────────────────────────────────────────────── */
  .nav-cum {
    font-size: var(--fs-sm);
    font-weight: 600;
    font-variant-numeric: tabular-nums;
    margin-top: 0.05rem;
  }
  /* Inside the combined row, the per-line top margin above would add
     uneven baseline offset between the two flex children when they
     sit side by side — zeroed there; the column (stacked) fallback
     doesn't need it either since `.nav-subcum-row`'s own `gap` already
     spaces the two lines. */
  .nav-subcum-row .nav-cum {
    margin-top: 0;
  }
  /* Neutral divider between the Realized/Unrealized spans sharing one
     row — never the gain/loss color of either side. */
  .nav-cum-sep {
    color: var(--card-muted-text, #7a6b52);
    font-weight: 400;
  }

  /* ── As-of timestamp ────────────────────────────────────────────── */
  /* Centred to match the FIRM NAV panel content (label / big number /
     sub-line / meta / cumulative all centred). The earlier right-
     alignment broke the visual rhythm — every other element in the
     card sits on the centre axis, the timestamp was alone hanging
     off the right edge. */
  .nav-as-of {
    font-size: var(--fs-xs);
    color: var(--card-as-of-text, #a89878);
    margin-top: 0.55rem;
    text-align: center;
  }

  /* ── P&L colour tokens — sourced from card theme vars ───────────── */
  .nav-gain { color: var(--card-gain-text, #1a6b3a); }
  .nav-loss { color: var(--card-loss-text, #9b1c1c); }
  .nav-zero { color: var(--card-zero-text, #7a6b52); }

  /* ── Tick-flash — directional pulse on poll update ───────────────
     Brief green / red background tint that fades over ~550ms when
     the 60s poll lands a different number. Matches the visual
     vocabulary on PositionStrip + /admin/derivatives. The start color
     is read from --card-tf-up-start / --card-tf-down-start so the
     cream variant gets deep saturated tones (matching .nav-gain /
     .nav-loss) while the dark variant uses the algo green-400 / red-400
     palette. */
  @keyframes nav-tf-up {
    0%   { background-color: var(--card-tf-up-start, rgba(26, 107, 58, 0.20)); }
    100% { background-color: transparent; }
  }
  @keyframes nav-tf-down {
    0%   { background-color: var(--card-tf-down-start, rgba(155, 28, 28, 0.20)); }
    100% { background-color: transparent; }
  }
  .tf-up   {
    animation: nav-tf-up   350ms ease-out;
    border-radius: 0.35rem;
  }
  .tf-down {
    animation: nav-tf-down 350ms ease-out;
    border-radius: 0.35rem;
  }

  /* ── Skeleton ───────────────────────────────────────────────────── */
  .nav-skeleton {
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
  }
  .nav-skel-bar {
    background: linear-gradient(
      90deg,
      var(--card-skel-from, #ede8df) 25%,
      var(--card-skel-to,   #f5f0e8) 50%,
      var(--card-skel-from, #ede8df) 75%
    );
    background-size: 200% 100%;
    animation: nav-skel-shimmer 1.4s ease-in-out infinite;
    border-radius: 3px;
    height: 0.75rem;
  }
  .nav-skel-title { width: 5rem; height: 0.55rem; }
  .nav-skel-val   { width: 8rem; height: 1.4rem; }
  .nav-skel-sub   { width: 12rem; }

  @keyframes nav-skel-shimmer {
    0%   { background-position: 200% 0; }
    100% { background-position: -200% 0; }
  }
  @media (prefers-reduced-motion: reduce) {
    .tf-up, .tf-down     { animation: none; }
    .nav-skel-bar        { animation: none; }
  }

  /* tabular-nums helper class applied via inline class on elements */
  .tabular-nums { font-variant-numeric: tabular-nums; }

  /* ── Click-to-explain affordance (2026-12-01) ──────────────────────
     Subtle hover/focus cue on the three FIRM NAV values that open a
     breakdown popup — dotted underline on hover/focus (not a solid
     link underline, so it doesn't read as a navigable hyperlink),
     same `cursor:pointer` convention PositionStrip's own NavStrip
     pills use for their click-to-explain affordance. */
  .nav-clickable {
    cursor: pointer;
    border-radius: 3px;
  }
  .nav-clickable:hover,
  .nav-clickable:focus-visible {
    text-decoration: underline;
    text-decoration-style: dotted;
    text-underline-offset: 3px;
  }
</style>
