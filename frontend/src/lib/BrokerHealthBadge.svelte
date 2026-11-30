<script>
  /**
   * BrokerHealthBadge — modal-only broker auth/freshness panel.
   *
   * Operator consolidation: the navbar's 5/5 broker-chip is the single
   * entry point; clicking it sets `open=true` and this component renders
   * the per-account auth modal. The standalone AUTH badge button was
   * removed because two chips for adjacent concepts felt redundant.
   *
   * State semantics (per account):
   *   red    — last fetch returned an auth failure
   *   amber  — last good > 5 min ago (stale) but no active failure
   *   green  — healthy + fresh
   *
   * Data source: shared `brokerHealthStore` in stores.js, polled every
   * 30 s by startBrokerHealthPoller() (started from the layout onMount).
   * This component is modal-only — no local polling needed.
   */
  import { onDestroy } from 'svelte';
  import { createGrid, ModuleRegistry, AllCommunityModule } from 'ag-grid-community';
  import { mkBaseGridOpts, syncGridRowHeightVar } from '$lib/data/algoGridUtils.js';
  import { brokerHealthStore, openActivityModal, refreshBrokerHealth } from '$lib/stores';
  ModuleRegistry.registerModules([AllCommunityModule]);
  import { accountDisplayOrder, sortAccountsBy } from '$lib/data/accountSort.js';
  import { brokerAccountDisplayState } from '$lib/data/brokerHealthState.js';
  import { acctStyleVars } from '$lib/account';
  import { pushLayer, popLayer } from '$lib/utils/layerStack.js';
  import { updateBrokerAccount } from '$lib/api';
  import { toast } from '$lib/data/toastStore.svelte.js';
  import { longPress } from '$lib/actions/longPress.js';
  import ConfirmModal from '$lib/ConfirmModal.svelte';

  /** Bindable: parent (algo layout) toggles this from the 5/5 chip. */
  let { open = $bindable(false) } = $props();

  // Escape-stack coordinator (layerStack.js, 2026-10-01) — this
  // component used to carry its own `<svelte:window onkeydown>` (removed
  // below the markup, see its former location) closing the modal on ANY
  // Escape unconditionally, with no stacking awareness.
  // Previously unreachable in combination with a fullscreen card (the
  // backdrop blocked the broker chip's own click before this modal
  // could ever open on top of one — see DefaultSizeButton.svelte's
  // `.fs-backdrop-catch` fix, same 2026-10-01 pass); now that the chip
  // is clickable while fullscreen, this combination is live, and
  // live-verified to invert: one Escape closed the fullscreen card
  // while this modal stayed open on top of the now-plain page. Teardown
  // form (push on open, pop via the $effect's own cleanup) — matches
  // AddToPulseModal.svelte's shape, safe even if
  // the host layout were ever to unmount while this modal is open.
  $effect(() => {
    if (!open) return;
    const id = pushLayer(() => { open = false; });
    return () => popLayer(id);
  });

  // Consume the shared broker-health store (populated by startBrokerHealthPoller
  // in the layout). No local fetch needed — the store already polls at 30 s
  // continuously so the popup shows current data immediately on open.
  let _rawAccounts = $state(/** @type {Array<{account:string,broker:string,state:string,reason:string,last_good_at:string|null,last_check_at:string|null,is_active_ticker?:boolean,circuit_state?:string,consecutive_fail_count?:number,circuit_open_until?:string|null,circuit_breaker_enabled?:boolean,poll_priority?:string,auto_downgrade_enabled?:boolean,auto_downgraded_at?:string|null,auto_downgrade_reason?:string|null,is_active?:boolean}>} */ ([]));
  // Ticker idle (2026-10-24) — calendar-gated ticker-connect status,
  // distinct from every per-account `state` above (REST-fetch auth
  // health). `idle=true` only means "never attempted today, by design
  // (market calendar confirms closed)" — never render this as a
  // "Ticker: connected" line in the false case; there is no such
  // positive signal on this response (see brokerHealthState.js).
  let _tickerIdle = $state(false);
  let _tickerIdleReason = $state('');
  // Poll-staleness (F10, 2026-11-20 incident) — `_pollBrokerHealth()` in
  // stores.js used to swallow a poll error with zero indication, so a
  // stale-but-last-good payload (and a stale green chip) could persist
  // indefinitely. The store now carries `pollStale`/`pollStaleSince`;
  // this popup surfaces it as a small footer note (see markup below),
  // not a modal/toast, matching this app's footer-note convention.
  let _pollStale = $state(false);
  let _pollStaleSince = $state(/** @type {number|null} */ (null));
  const _unsubHealth = brokerHealthStore.subscribe(v => {
    _rawAccounts = v.accounts;
    _tickerIdle = v.tickerIdle;
    _tickerIdleReason = v.tickerIdleReason;
    _pollStale = !!v.pollStale;
    _pollStaleSince = v.pollStaleSince ?? null;
  });
  onDestroy(() => _unsubHealth());

  // Shared confirm dialog (F6, 2026-11-20 incident fix) — replaces the
  // native `window.confirm()` this row-click handler used to call
  // directly, same pattern as admin/+page.svelte's `confirmRef`. Mounted
  // outside the `{#if open}` block below so it persists across this
  // popup's own open/close cycles — ConfirmModal manages its own
  // internal visibility via `ask()`/`_open`.
  let confirmRef = $state(null);

  // Subscribe to the canonical order map so the chip popup re-sorts
  // immediately when the operator patches display_order in /admin/brokers.
  let _orderMap = $state(/** @type {Record<string,number>} */ ({}));
  const _unsubOrder = accountDisplayOrder.subscribe(m => { _orderMap = m; });
  onDestroy(() => _unsubOrder());

  // Client-side sort mirrors the backend sort so even a stale store
  // response renders in the right order. `display_state` (2026-10-24) is
  // baked into each row here — NOT read live inside the ag-Grid
  // cellRenderer closures below — because this `$derived` is the thing
  // that actually re-tracks `_tickerIdle`; a cellRenderer only re-runs
  // when ag-Grid re-renders a cell (new rowData), so a bare idle-flag
  // flip with unchanged account rows would otherwise never redraw the
  // dot/Status/account-name colors. See `brokerAccountDisplayState()`'s
  // docstring for the red/inactive-never-overridden precedence.
  // `is_active === false` (the operator enable/disable flag, added Nov
  // 2026 — see BrokerAccountHealth's docstring on the backend) takes
  // priority over the green/amber/red/idle mapping regardless of what
  // `state` says — a deliberately-disabled account must never read as
  // a stale/problem account. This check is INDEPENDENT of `state`: a
  // disabled account's own `state` can genuinely be 'inactive' (no
  // fetch attempt recorded — a pre-existing, unrelated meaning), green,
  // amber, or red depending on its fetch history before it was
  // disabled — `is_active` alone decides this override, never `state`.
  const accounts = $derived(
    sortAccountsBy(_rawAccounts.map(a => a.account), _orderMap)
      .map(id => _rawAccounts.find(a => a.account === id))
      .filter(Boolean)
      .map(a => ({
        ...a,
        display_state: a.is_active === false
          ? 'inactive'
          : brokerAccountDisplayState(a.state, _tickerIdle),
      }))
  );

  function _fmtIso(iso) {
    if (!iso) return '—';
    try {
      const d = new Date(iso);
      return d.toLocaleTimeString('en-IN', {
        timeZone: 'Asia/Kolkata',
        hour: '2-digit', minute: '2-digit', hour12: false,
      }) + ' IST';
    } catch (_) {
      return iso;
    }
  }

  // ── ag-Grid ────────────────────────────────────────────────────────────
  let _gridEl = $state(null);
  let _gridApi = null;

  const _colDefs = [
    {
      field: 'display_state', headerName: '', colId: 'dot',
      width: 24, minWidth: 24, maxWidth: 24,
      cellRenderer: p => {
        const el = document.createElement('span');
        el.className = `bh-dot bh-dot-${p.value ?? 'inactive'}`;
        return el;
      },
    },
    {
      // Width 90/70/110 (was 92/64/none) — normalized 2026-11-29 to the
      // canonical algo-page "Account" column (NavBreakdown, pulseColumns.js's
      // mkAcctColTrailing/mkPosSummaryCols/mkHoldSummaryCols/mkFundsCols,
      // admin/history). Width-only — decoration below is unchanged.
      field: 'account', headerName: 'Account', width: 90, minWidth: 70, maxWidth: 110,
      // A2 (2026-09 audit) structural fix: the stripe used to live on the
      // inner `.bh-row-account` <span> the cellRenderer builds below, NOT
      // on the ag-Grid CELL element itself — the shared app.css rule
      // (`.ag-theme-algo .ag-col-acct`) targets the CELL class and never
      // reached that inner div. `cellClass` + `cellStyle` below put
      // --acct-color on the cell directly (same element the CSS rule
      // targets), matching NavBreakdown/MarketPulse.
      cellClass: 'ag-col-acct',
      cellStyle: p => acctStyleVars(p.value),
      cellRenderer: p => {
        const acct = p.data ?? {};
        // `display_state` (2026-10-24) already folds `ticker_idle` in —
        // see `brokerAccountDisplayState()`. `red`/`inactive` pass through
        // unchanged; `green`/`amber` become `idle` while the ticker is
        // calendar-idle, so the account color/title never claim a
        // KiteTicker connection that was never attempted today.
        const state = acct.display_state ?? '';
        const accCls = state === 'red'       ? 'bh-acct-red'
                     : state === 'idle'      ? 'bh-acct-idle'
                     : state === 'amber'     ? 'bh-acct-amber'
                     : state === 'inactive'  ? 'bh-acct-inactive'
                     : acct.is_active_ticker ? 'bh-acct-active'
                     : 'bh-acct-spare';
        const cbOptIn = !!acct.circuit_breaker_enabled;
        // `is_active === false` check is independent of `state` — see
        // the `accounts` $derived's own comment above for why. Placed
        // after the circuit-open check (that's a more urgent, separate
        // operational fact) but before every state-derived string, so
        // a disabled account never falls through to a red/amber/idle
        // "problem" title.
        const title = cbOptIn && acct.circuit_state === 'open'
          ? `${acct.account} — circuit open until ${_fmtIso(acct.circuit_open_until)}`
          : acct.is_active === false ? `${acct.account} — disabled (click to re-enable)`
          : state === 'red' ? `${acct.account} — connection problem (${acct.reason})`
          : state === 'idle' ? `${acct.account} — idle (ticker not connected today; market closed)`
          : state === 'amber' ? `${acct.account} — stale (${acct.reason})`
          : acct.is_active_ticker ? `${acct.account} — active (KiteTicker)`
          : `${acct.account} — warm spare`;
        const wrap = document.createElement('span');
        wrap.className = `bh-row-account bh-row-acct-fill ${accCls}`;
        wrap.title = title;
        wrap.textContent = p.value ?? '';
        if (cbOptIn && acct.circuit_state === 'open') {
          const chip = document.createElement('span');
          chip.className = 'bh-circuit-chip';
          chip.title = 'Circuit breaker open';
          chip.textContent = 'OPEN';
          wrap.appendChild(chip);
        } else if (cbOptIn && acct.circuit_state === 'half-open') {
          const chip = document.createElement('span');
          chip.className = 'bh-circuit-chip bh-circuit-half';
          chip.title = 'Circuit half-open — probing';
          chip.textContent = 'PROBE';
          wrap.appendChild(chip);
        }
        return wrap;
      },
    },
    {
      field: 'broker', headerName: 'Broker', width: 56,
      valueFormatter: p => (p.value || 'kite').toUpperCase(),
      cellClass: 'bh-col-broker',
    },
    {
      field: 'display_state', headerName: 'Status', colId: 'stateBadge', width: 64,
      cellRenderer: p => {
        const el = document.createElement('span');
        el.className = `bh-row-state bh-row-state-${p.value ?? 'inactive'}`;
        el.textContent = (p.value ?? '').toUpperCase();
        return el;
      },
    },
    {
      field: 'reason', headerName: 'Reason', flex: 1, minWidth: 64,
      cellClass: 'bh-col-reason',
    },
    {
      field: 'last_good_at', headerName: 'Last Good', width: 84,
      valueFormatter: p => _fmtIso(p.value),
      cellClass: 'bh-col-ts',
    },
  ];

  // ── Row click — toggle that account's enable/disable flag ────────────
  // Replaces the old behavior (close popup, open the generic unscoped
  // connection-events log). The generic log is still reachable — via
  // right-click/long-press below — but now scoped to the clicked row's
  // own account, which is strictly more useful.
  async function _onRowClicked(event) {
    const row = event?.data;
    if (!row || !row.account) return;
    // `!== false` so a missing/undefined `is_active` (e.g. an older
    // cached response mid rolling-deploy) defaults to "currently
    // active" per spec, rather than reading as already-disabled.
    const currentIsActive = row.is_active !== false;
    const ok = currentIsActive
      ? await confirmRef.ask({
          title: `Disable ${row.account}'s connection?`,
          message: `This removes ${row.account} from login attempts, the multi-account data fetch, and ticker failover. Other accounts are unaffected.`,
          danger: true,
          confirmLabel: 'Disable',
        })
      : await confirmRef.ask({
          title: `Enable ${row.account}'s connection?`,
          message: `Restores ${row.account} to login attempts, the multi-account data fetch, and ticker failover.`,
          danger: false,
          confirmLabel: 'Enable',
        });
    if (!ok) return;
    try {
      await updateBrokerAccount(row.account, { is_active: !currentIsActive });
      toast.success(`${row.account} ${currentIsActive ? 'disabled' : 'enabled'}`);
      // Force an immediate refresh instead of waiting up to 30 s for
      // the next scheduled poll, so the grid reflects the new state
      // right away.
      refreshBrokerHealth();
    } catch (e) {
      toast.error(`Failed: ${e?.message || 'could not update account'}`);
    }
  }

  // ── Right-click / long-press — open the connection-events activity
  // log, scoped to the clicked row's account ────────────────────────
  // This grid is ag-Grid-rendered DOM, not a template element we
  // control directly, so `longPress.js`'s action is attached to the
  // GRID CONTAINER once (below, in the same effect that creates the
  // grid) rather than via a per-row `use:longPress` directive. The
  // gesture's (clientX, clientY) — real cursor position for a
  // right-click, the captured touch-start point for a long-press — is
  // resolved back to the underlying ag-Grid row via
  // `document.elementFromPoint()` + the row's own `row-index`
  // attribute + `getDisplayedRowAtIndex()`. `longPress.js`'s own
  // `contextmenu` listener already calls `e.preventDefault()`, so the
  // browser's native context menu is suppressed for free — no
  // separate handler needed for that.
  function _rowDataAtPoint(x, y) {
    const el = document.elementFromPoint(x, y);
    const rowEl = /** @type {HTMLElement|null} */ (el?.closest?.('.ag-row'));
    if (!rowEl) return null;
    const idx = rowEl.getAttribute('row-index');
    if (idx == null) return null;
    const node = _gridApi?.getDisplayedRowAtIndex(Number(idx));
    return node?.data ?? null;
  }
  function _onRowContextOrLongPress(e) {
    const row = _rowDataAtPoint(e.clientX, e.clientY);
    if (!row?.account) return;
    open = false;
    openActivityModal('conn', row.account);
  }

  /** @type {{ destroy: () => void } | null} */
  let _longPressTeardown = null;

  $effect(() => {
    if (!_gridEl) return;
    _gridApi?.destroy();
    _longPressTeardown?.destroy();
    _gridApi = createGrid(_gridEl, {
      ...mkBaseGridOpts(),
      columnDefs: _colDefs,
      rowData: accounts,
      domLayout: 'autoHeight',
      suppressCellFocus: true,
      onRowClicked: _onRowClicked,
    });
    syncGridRowHeightVar(_gridEl);
    // Direct function call (not `use:longPress`) — this is plain DOM,
    // not a template element Svelte controls; see the comment above.
    _longPressTeardown = longPress(_gridEl, _onRowContextOrLongPress);
  });

  $effect(() => {
    _gridApi?.setGridOption('rowData', accounts);
  });

  onDestroy(() => { _gridApi?.destroy(); _gridApi = null; _longPressTeardown?.destroy(); });
</script>

<!-- Escape is handled by the layerStack coordinator (pushLayer in <script>
     above) instead of a local <svelte:window> listener — see its comment. -->

{#if open}
  <!-- Modal overlay -->
  <div class="bh-overlay" role="presentation"></div>
  <div class="bh-modal algo-modal" role="dialog" aria-label="Broker auth health">
    <div class="bh-modal-header canonical-modal-header">
      <span class="bh-modal-title">Broker Auth Health</span>
      <button class="bh-close" onclick={() => open = false} aria-label="Close">×</button>
    </div>
    {#if _tickerIdle}
      <!-- Ticker-idle banner — shown independent of per-account row
           states (red/amber facts are independent of this one, per
           operator design: idle never masks a real failure, but a
           real failure also never hides WHY the ticker itself is
           idle). Explains the expected-amber side-effect so an
           operator doesn't mistake market-closed staleness for a
           broken connection. -->
      <div class="bh-idle-banner">
        <span class="bh-idle-banner-label">Ticker idle — market closed</span>
        <span class="bh-idle-banner-reason">{_tickerIdleReason || 'market calendar confirms closed today'}. Accounts below read IDLE (not green/amber) — expected, not a failure.</span>
      </div>
    {/if}
    <div class="bh-modal-body">
      <div bind:this={_gridEl} class="ag-theme-quartz ag-theme-algo bh-ag-grid"></div>
    </div>
    <div class="bh-modal-footer">
      <span class="bh-footer-note">Polls every 30 s · Auth state from broker API calls</span>
      {#if _pollStale}
        <!-- F10 (2026-11-20 incident) — the poll itself failed; the rows
             above are the last-good payload, not confirmed current. Small,
             non-blocking footer note only — no modal/toast, per house
             convention for this kind of status text. -->
        <span class="bh-footer-stale">⚠ health data stale since {_fmtIso(_pollStaleSince)}</span>
      {/if}
    </div>
  </div>
{/if}

<!-- Shared confirm dialog (F6, 2026-11-20 incident fix) — mounted outside
     the `{#if open}` block above so it persists across this popup's own
     open/close cycles; same pattern as admin/+page.svelte's confirmRef.
     zIndex is pinned above --z-drawer (this popup's own stacking tier,
     20001) via --z-confirm-over-drawer (app.css), or the dialog would
     render behind an already-open broker popup. -->
<ConfirmModal bind:this={confirmRef} zIndex="var(--z-confirm-over-drawer)" />

<style>
  /* ── Modal overlay ── */
  .bh-overlay {
    position: fixed;
    inset: 0;
    /* z-index audit (2026-10-02): was a bare 9990 literal, well below
       this badge's own .bh-modal (var(--z-drawer)=20001, below) —
       matched to the same named tier so overlay + panel are co-located
       on the scale. Purely decorative today (transparent,
       pointer-events:none), kept in lockstep for whenever that
       changes. */
    z-index: var(--z-drawer);
    background: transparent;
    pointer-events: none;
  }
  .bh-modal {
    /* Composes .algo-modal chrome (gradient + amber halo + shadow +
       flex column + overflow hidden). Overrides:
       - positioning: fixed top-right (not centered) — this is a
         dropdown-style utility panel anchored to the navbar chip.
       - border-radius: 0.6rem (slightly softer than canonical 6px)
         — preserves the pill-drop feel.
       - dimensions: constrained to 680×480 for a compact status panel. */
    position: fixed;
    top: 3.2rem;
    right: 0.5rem;
    z-index: var(--z-drawer);
    width: min(96vw, 680px);
    max-height: min(90vh, 480px);
  }

  /* ── Modal header — canonical-modal-header gradient applied via class.
     Local overrides: justify-content (title + close side-by-side) and
     title color (amber action token for broker auth context). ── */
  .bh-modal-header {
    justify-content: space-between;
  }
  .bh-modal-title {
    font-family: var(--font-numeric);
    font-size: var(--fs-lg);
    font-weight: 800;
    letter-spacing: 0.10em;
    color: var(--algo-cyan-text);
    text-transform: uppercase;
  }
  .bh-close {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 1.4rem;
    height: 1.4rem;
    border: 1px solid rgba(248, 113, 113, 0.35);
    border-radius: 3px;
    color: var(--c-short);
    font-size: var(--fs-xl);
    cursor: pointer;
    background: var(--close-btn-danger-bg);
    transition: background 120ms;
    flex-shrink: 0;
  }
  .bh-close:hover { background: var(--close-btn-danger-bg-hover); }

  /* ── Ticker-idle banner (2026-10-24) — sits between the header and
     the scrolling grid body (NOT inside .bh-modal-body) so it never
     competes with the header for width under a scrollbar gutter, same
     structural rule as this component's own dismissible-overlay
     layout invariant. Sky/info tone matches .broker-chip-idle in the
     navbar layout — same concept, same color. ── */
  .bh-idle-banner {
    display: flex;
    flex-direction: column;
    gap: 0.1rem;
    padding: 0.4rem 0.8rem;
    background: var(--algo-sky-bg-soft);
    border-bottom: 1px solid var(--algo-sky-border-soft);
  }
  .bh-idle-banner-label {
    font-family: var(--font-numeric);
    font-size: var(--fs-sm);
    font-weight: 700;
    letter-spacing: 0.04em;
    color: var(--algo-sky);
  }
  .bh-idle-banner-reason {
    font-size: var(--fs-xs);
    color: var(--text-lo);
  }

  /* ── Modal body — grid drives height via domLayout:autoHeight;
     max-height caps the body so the modal doesn't exceed the viewport ── */
  .bh-modal-body {
    overflow-y: auto;
    max-height: calc(min(90vh, 480px) - 5rem);
    padding: 0;
  }

  /* ag-Grid container — autoHeight, no fixed height needed */
  .bh-ag-grid {
    width: 100%;
  }

  /* ── Cell-renderer classes — must be :global so ag-Grid's dynamic DOM picks them up ── */
  :global(.bh-dot) {
    display: inline-block;
    width: 0.45rem;
    height: 0.45rem;
    border-radius: 50%;
  }
  :global(.bh-dot-green)    { background: var(--c-long); }
  :global(.bh-dot-amber)    { background: var(--c-action); }
  :global(.bh-dot-red)      { background: var(--c-short); }
  :global(.bh-dot-inactive) { background: var(--text-faint); }
  /* Ticker-idle (2026-10-24) — same sky/info token as the navbar's
     .broker-chip-idle and this panel's own .bh-idle-banner; never a
     new color. Only reached via `display_state === 'idle'`
     (brokerAccountDisplayState), which red/inactive rows never are. */
  :global(.bh-dot-idle)     { background: var(--algo-sky); }

  :global(.bh-row-account) {
    color: var(--algo-slate);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    display: inline-flex;
    align-items: center;
    gap: 0.35rem;
    width: 100%;
    /* Stripe + 14% bg tint + font-weight now come from the CELL itself
       (app.css's `.ag-theme-algo .ag-col-acct` rule, driven by
       --acct-color set via this column's cellStyle → acctStyleVars()) —
       this inner span no longer duplicates them (A2, 2026-09 audit; was
       --bh-acct-color, applied here instead of the cell, which the
       shared rule could never reach). */
  }
  /* Connection-health state colour — a DIFFERENT semantic channel
     (health status, not account identity); the one deliberate exception
     to "stripe is the sole identity signifier" (A2 plan). Bold weight
     kept here to carry the alert urgency for red/amber/active states —
     intentionally NOT unified to the shared 600 weight. */
  :global(.bh-acct-red)      { color: var(--c-short) !important; font-weight: 700 !important; }
  :global(.bh-acct-amber)    { color: var(--c-action) !important; font-weight: 700 !important; }
  :global(.bh-acct-inactive) { color: var(--text-faint) !important; }
  :global(.bh-acct-active)   { color: var(--c-long) !important; font-weight: 700 !important; }
  :global(.bh-acct-spare)    { color: var(--algo-slate); }
  /* Ticker-idle (2026-10-24) — supersedes the green "active" / amber
     "stale" text color when `display_state === 'idle'`; same sky token
     as .bh-dot-idle above. */
  :global(.bh-acct-idle)     { color: var(--algo-sky) !important; font-weight: 700 !important; }

  :global(.bh-circuit-chip) {
    font-size: var(--fs-sm);
    font-weight: 700;
    letter-spacing: 0.06em;
    padding: 0.05rem 0.3rem;
    border-radius: 9999px;
    color: var(--c-short);
    /* A9 (2026-09 audit) — was a hardcoded 0.15 alpha; aligned to the
       shared --c-short-10 token (0.10, = --algo-red-bg) every other red
       background tint in the codebase uses. Border alpha (0.4) and the
       pill SHAPE (vs. derivatives' square-2px CLOSED/OPEN chips) are
       left alone — open design questions, not addressed here. */
    background: var(--c-short-10);
    border: 1px solid rgba(248, 113, 113, 0.4);
    vertical-align: middle;
    flex-shrink: 0;
  }
  :global(.bh-circuit-half) {
    color: var(--c-action) !important;
    background: rgba(251, 191, 36, 0.12) !important;
    border-color: rgba(251, 191, 36, 0.4) !important;
  }

  :global(.bh-col-broker) {
    color: var(--text-muted);
    text-transform: uppercase;
    font-size: var(--fs-sm);
  }

  :global(.bh-row-state) {
    font-size: var(--fs-xs);
    font-weight: 700;
    letter-spacing: 0.06em;
    border-radius: 9999px;
    padding: 0.05rem 0.4rem;
    text-align: center;
  }
  :global(.bh-row-state-green)    { color: var(--c-long); background: var(--c-long-10); }
  :global(.bh-row-state-amber)    { color: var(--c-action); background: rgba(251,191,36,0.10); }
  :global(.bh-row-state-red)      { color: var(--c-short); background: var(--c-short-10); }
  :global(.bh-row-state-inactive) { color: var(--text-faint); }
  /* Ticker-idle (2026-10-24) — the "Status" badge reads IDLE (not
     GREEN/AMBER) while the ticker is calendar-idle; same sky token as
     .bh-dot-idle / .bh-acct-idle above. */
  :global(.bh-row-state-idle)     { color: var(--algo-sky); background: var(--algo-sky-bg); }

  :global(.bh-col-reason) {
    color: var(--text-lo);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: var(--fs-sm);
  }
  :global(.bh-col-ts) {
    color: var(--text-lo);
    font-size: var(--fs-sm);
    text-align: right;
    white-space: nowrap;
  }

  /* ── Panel footer ── */
  .bh-modal-footer {
    border-top: 1px solid rgba(255, 255, 255, 0.08);
    padding: 0.45rem 0.8rem;
    display: flex;
    flex-direction: column;
    gap: 0.15rem;
  }
  .bh-footer-note {
    /* Was #475569 (WCAG 1.89:1 — fails). --text-lo passes. */
    font-size: var(--fs-xs);
    color: var(--text-lo);
    font-family: var(--font-numeric);
  }
  /* F10 (2026-11-20 incident) — small, non-blocking note when the store's
     own poll is failing (see `_pollStale`/`_pollStaleSince` above); amber
     distinguishes a data-quality warning from the plain --text-lo cadence
     note above it, and from the idle banner's sky tone (a different,
     expected-not-a-problem concept). */
  .bh-footer-stale {
    font-size: var(--fs-xs);
    color: var(--c-action);
    font-family: var(--font-numeric);
  }

  /* ── Mobile: full-width modal, shift down from top ── */
  @media (max-width: 640px) {
    .bh-modal {
      top: 3.5rem;
      right: 0.25rem;
      left: 0.25rem;
      width: auto;
      max-height: 70vh;
    }
    .bh-modal-body {
      max-height: calc(70vh - 5rem);
    }
  }
</style>
