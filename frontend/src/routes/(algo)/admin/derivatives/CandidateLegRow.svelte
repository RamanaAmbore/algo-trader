<script>
  // CandidateLegRow — renders one row inside the Candidates / Legs grid.
  // Extracted from +page.svelte (Phase 3 P2 refactor). CSS lives in the
  // parent (cand-grid subgrid context) so all cand-* classes are applied
  // as plain strings; no scoped styles here.
  //
  // Props:
  //   c              — candidate leg object
  //   ci             — iteration index from the parent {#each}
  //   prevBand       — band value of the previous row (null if first)
  //   bandCount      — count of rows sharing c._band + c._segment (for band header)
  //   legsTab        — 'legs' | 'paired' | 'expiry'
  //   legAnalytics   — analytics object for c.symbol (legAnalyticsBySymbol[c.symbol])
  //   enabled        — result of _isLegEnabled(c) computed by parent — the
  //                    COMBINED gate (checkbox AND per-underlying draft
  //                    toggle). Drives `cand-disabled` dimming only.
  //   checked        — result of _isLegChecked(c) — the operator's own
  //                    per-leg checkbox state ALONE (2026-10 round 2: split
  //                    out of `enabled` so the checkbox never looks
  //                    unchecked purely because the draft toggle is OFF).
  //                    Drives the checkbox's own `checked` attribute.
  //   dayPnl         — _dayPnlForLeg(c, liveSpot) precomputed by parent
  //   expPnl         — _expiryPnl(c, liveSpot) precomputed by parent
  //   legExpired     — _isLegExpired(c) boolean precomputed by parent
  //   strategy       — current strategy object (for proxy spot math)
  //   flash          — createTickFlash() instance from parent
  //   onToggleEnabled(c, checked) — parent handles enKey keying + _persistEqMemory
  //   onExecuteDraft(c)
  //   onClosePosition(c)
  //   onRemoveDraft(draftId)
  //   onOpenChartTicket(c)  — fired for non-actionable rows (opens Chart tab)
  //   onContextMenu(c, ev)  — parent sets _ctxMenu from right-click / long-press

  import { liveSnap } from '$lib/data/symbolStore.svelte.js';
  import { formatSymbol }           from '$lib/data/decomposeSymbol';
  import { getOptionUnderlyingLot } from '$lib/data/instruments';
  import { acctColor }              from '$lib/account';
  import { fmtLots, legLotsValue } from '$lib/data/lotsForRow';
  import { getProxyRow }            from '$lib/data/hedgeProxies';
  import { priceFmt, pctFmt, aggCompact, ltpDayClass, qtyFmt } from '$lib/format';
  import { longPress }              from '$lib/actions/longPress.js';
  import { legPnlDisplay, legIsClosed, legLiveLtp, legChgPct, legDisplayQty, legCost, legPnlPct, legCaptPct } from '$lib/data/derivativesMath.js';
  import { positionStateBadge }     from '$lib/data/positionStateBadge.js';
  import InfoHint                   from '$lib/InfoHint.svelte';

  const BAND_LABELS = { close: 'ITM ON EXPIRY', netted: 'NETTED', otm: 'OUT OF THE MONEY' };

  /**
   * @type {{
   *   c: any,
   *   ci: number,
   *   prevBand: string | null,
   *   bandCount: number,
   *   legsTab: 'legs' | 'paired' | 'expiry',
   *   legAnalytics: any,
   *   enabled: boolean,
   *   checked?: boolean,
   *   dayPnl: number | null,
   *   expPnl: number | null,
   *   extrinsic?: number | null,
   *   legExpired: boolean,
   *   strategy: any,
   *   flash: any,
   *   stripe?: string,
   *   onToggleEnabled: (c: any, checked: boolean) => void,
   *   onExecuteDraft: (c: any) => void,
   *   onClosePosition: (c: any) => void,
   *   onRemoveDraft: (draftId: any) => void,
   *   onOpenChartTicket: (c: any) => void,
   *   onContextMenu: (c: any, ev: MouseEvent | PointerEvent) => void,
   *   pendingQty?: number,
   *   draftSelected?: boolean,
   * }}
   */
  let {
    c,
    ci,
    prevBand,
    bandCount,
    legsTab,
    legAnalytics: lg,
    enabled,
    checked = enabled,
    dayPnl: _dayPnl,
    expPnl: _expPnlLeg,
    extrinsic: _extrinsicLeg = null,
    legExpired: _legExp,
    strategy,
    flash,
    stripe = '',
    pendingQty = 0,
    onToggleEnabled,
    onExecuteDraft,
    onClosePosition,
    onRemoveDraft,
    onOpenChartTicket,
    onContextMenu,
    // Bulk-removal selection state (2026-10 round 2: long-press/right-
    // click, see onContextMenu above + +page.svelte's branch) — separate
    // from the existing single-item cand-draft-x button, which is
    // unchanged. Toggling itself happens in the parent (+page.svelte),
    // not via a callback prop here — onContextMenu already carries `c`,
    // which has `.draftId`.
    draftSelected = false,
  } = $props();

  // ── Derived locals (identical logic to what was in {@const} blocks) ───

  // isClosed/ltp/cost/displayQty — extracted (2026-11) into derivativesMath.js
  // (legIsClosed/legLiveLtp/legCost/legDisplayQty) as the shared SSOT a
  // column-sort accessor now reads too, so the sort order and the rendered
  // cell can never disagree. No formula changes — see that file for the
  // original per-function docblocks (sold-today eq rows surface
  // opening_qty; closed F&O rows surface the backend-restored `c.lots` ×
  // instrument lot size — 2026-11-06 live fix).
  const isClosed  = $derived(legIsClosed(c));
  const ltp       = $derived(legLiveLtp(c, lg, liveSnap(String(c.symbol || '').toUpperCase())?.ltp));
  const cost      = $derived(legCost(c, lg));
  const displayQty = $derived(legDisplayQty(c));

  const _ltpFromFallback = $derived(!!(lg && lg.ltp_source === 'avg_cost'));
  // pnl: row-own fields, NEVER positionsDerivedStore (2026-09 fix). The
  // store's `.byKey[symbol].pnl` is summed across EVERY account holding
  // that symbol AND across a closed/open split's two display rows — a
  // per-row cell reading it double- (or N-account-) counted whenever more
  // than one account held the symbol, or a CLOSED/OPEN split existed for
  // it, since both rows for the same symbol read the identical aggregate.
  // Matches the Day P&L cell's existing pattern (_candDayPnl(c) /
  // baseDayPnlForPosition(c) in +page.svelte) and the Legs TOTAL row
  // (_legsTotalsBase.reduce(... + Number(c.pnl ?? 0), 0)), which already
  // summed the per-row field directly — this fix makes the CELL agree
  // with the TOTAL it's part of, instead of silently diverging from it.
  // Fix 2b (coherence guard, pending state): a brand-new provisional (~)
  // leg (Fix 1's optimistic position_filled apply, no matching real row
  // yet) is seeded with `pnl: 0`/`average_price === last_price` as a
  // rough proxy (provisionalPositions.svelte.js) — legPnlDisplay's own
  // formula then also computes exactly 0 via (ltp − cost) since both
  // equal the fill price, so the cell would show a MISLEADING confirmed
  // "0.00" rather than "not yet known". Once the symbol's own SSE feed
  // delivers its first real tick (liveSnap no longer null), the row is
  // still provisional but now has a genuine live price to value against
  // — fall through to the normal computation from then on. Reuses the
  // existing null → '—' convention below (no new UI).
  const _provisionalNoTickYet = $derived(
    !!c._provisional && !liveSnap(String(c.symbol || '').toUpperCase())
  );
  const pnl = $derived(
    _provisionalNoTickYet
      ? null
      : legPnlDisplay(c, ltp, cost, displayQty, _ltpFromFallback, c._residualQty != null)
  );

  // pnlPct — P&L as a % of cost basis (avg × qty). Same ratio Pulse's
  // own P&L % column computes (pulseColumns.js:_pnlPctValueGetter) —
  // extracted into derivativesMath.js:legPnlPct so both surfaces agree.
  const pnlPct = $derived(legPnlPct(pnl, cost, displayQty));
  // captPct — lifetime P&L as a % of theoretical Exp P&L ("how much of
  // the eventual payoff has been captured so far"). `_expPnlLeg` is the
  // SAME prop value the Exp P&L cell below renders, so this can never
  // disagree with what's on screen.
  const captPct = $derived(legCaptPct(pnl, _expPnlLeg));

  // Shared priority logic (GTT > auto-paired > orphan) — see
  // positionStateBadge.js. Null state renders no badge/button at all
  // (e.g. a draft row, which never carries real position-state fields).
  const _stateBadge = $derived(positionStateBadge(c));

  // St-cell composite background (2026-11-29 audit fix, P1) — the badge
  // colour (an --algo-*-bg token at 12-14% alpha) used to be set via
  // Svelte's `style:background` directly, which — being an inline style —
  // always wins over the `.grid-pin-bg` CLASS the cell also carries. That
  // let the badge's own low-alpha colour become the cell's ENTIRE
  // background while scrolled, instead of sitting on top of the opaque
  // composite every other pinned cell gets: ~86% of whatever scrolled
  // under the cell showed straight through. Composed as the same
  // two-layer-opaque-over-opaque idiom `.cand-sym-acct` already uses
  // below (badge tint, then `--row-bg`, then the opaque floor) — only
  // when there's a real badge to show; otherwise null, so the cell falls
  // through to `.grid-pin-bg`'s own (already opaque, row-aware) composite
  // unchanged, same as the Exp Close tab's blanked St cell.
  const _stateCellBg = $derived(
    (legsTab !== 'expiry' && _stateBadge.bg)
      ? `linear-gradient(${_stateBadge.bg}, ${_stateBadge.bg}), linear-gradient(var(--row-bg, transparent), var(--row-bg, transparent)), var(--grid-pin-bg-base, #1d2a44)`
      : null
  );

  // Click-to-show-meaning popup for the state badge (2026-10, replaces
  // the retired manual position-pin picker flow) — same InfoHint pattern
  // already used below for the Exp Close tab's band-label/id-chip buttons:
  // a local $state anchor+open pair, bind:this on the trigger button,
  // InfoHint with `popup hideButton`, `anchor`, `bind:open`, `text=`.
  let _stateInfoAnchor = $state(/** @type {HTMLElement | null} */ (null));
  let _stateInfoOpen = $state(false);

  const dir        = $derived(displayQty < 0 ? 'short' : displayQty > 0 ? 'long' : 'flat');
  const isClosable = $derived(!isClosed && c.source !== 'draft');
  const isDraft    = $derived(c.source === 'draft');

  // CE/PE tint (A5 Phase A: `.sym-main` base colour/weight + `.sym-ce`/
  // `.sym-pe` split) is a "first column only" decoration (2026-09 fix,
  // same rule as the account stripe/tint). This row's layout is
  // checkbox → state track (`.cand-state-cell`) → symbol (`.cand-sym`)
  // — symbol is the THIRD element, not first — so the tint is suppressed
  // here; `.sym-main` renders plain (no `.sym-ce`/`.sym-pe` class).
  const _optClass  = '';
  const _acctColor = $derived(c.account ? acctColor(c.account) : null);
  const _legFlashKey = $derived(`leg:${c.account ?? ''}|${c.symbol ?? ''}`);

  // Chg % — pure price-% (ltp vs prev_close), decoupled from the Day P&L
  // baseline. Distinct metric from the Day P&L cell — a symbol can move
  // price-wise even on a flat/new position where Day P&L reads ~0.
  // Extracted (2026-11) into derivativesMath.js:legChgPct — shared SSOT
  // with the column-sort accessor.
  const _chgPct = $derived(legChgPct(c, ltp));

  // Cumulative day % for flash tier — uses the SSOT _chgPct, falls back to 1 (middle tier).
  const _legDayPct = $derived(_chgPct != null ? Math.abs(_chgPct) : 1);

  // Band-header visibility — show when this row is first of its band in expiry view.
  const _showBandHeader = $derived(
    legsTab === 'expiry' && !!c._band && (ci === 0 || prevBand !== c._band)
  );

  // Click-to-show-meaning tooltips for the Exp Close tab (2026-10-17,
  // operator: "the only thing in exp close to add is making c1, c2
  // labels info tips like p1, p2, etc. Also the labels netted, to be
  // closed text to act as tooltips" — "the info is different for mcx
  // and non-mcx symbols"). Both plain-text labels (band label, id chip)
  // are NOT otherwise interactive, so per the house tooltip convention
  // they are the click target themselves — no separate "(i)" icon.
  //
  // Band label (NETTED / ITM ON EXPIRY / OUT OF THE MONEY) — generic
  // per band, but 'close'/'otm' explanations differ for MCX (commodity)
  // vs non-MCX (equity) since the underlying risk is different
  // (physical delivery vs unhedged-residual settlement). 'netted' is
  // MCX-only in practice (equity never nets — computeExpiryBands'
  // "Equity: ITM -> close, OTM -> otm. No netting on NFO").
  let _bandInfoAnchor = $state(/** @type {HTMLElement | null} */ (null));
  let _bandInfoOpen = $state(false);
  const _bandInfoText = $derived.by(() => {
    const isMcx = c._segment === 'commodity';
    if (c._band === 'close') {
      return isMcx
        ? 'Unhedged ITM commodity position — no offsetting leg to net against. Close manually before expiry; otherwise it settles at expiry pricing.'
        : 'ITM equity option — physical settlement risk. Close manually before expiry to avoid a delivery obligation.';
    }
    if (c._band === 'netted') {
      return 'MCX ITM positions that offset each other (opposite-side legs of comparable value) — the broker nets these automatically at settlement. No manual action needed.';
    }
    if (c._band === 'otm') {
      return isMcx
        ? 'Commodity option is out-of-the-money — expires worthless at settlement. No action needed.'
        : 'Equity option is out-of-the-money — expires worthless. No action needed.';
    }
    return '';
  });

  // Id chip (C1/C2 close-sequence, N1/N2 netted-pair) — content leads
  // with what the id itself means, then the row's own `_reason` (already
  // MCX/non-MCX-aware from derivativesMath.js's computeExpiryBands).
  let _closeIdInfoAnchor = $state(/** @type {HTMLElement | null} */ (null));
  let _closeIdInfoOpen = $state(false);
  const _closeIdInfoText = $derived.by(() => {
    if (c._band === 'close' && c._closeId) {
      return `${c._closeId} — sequential id for positions that need manual close action before expiry. ${c._reason || ''}`.trim();
    }
    if (c._band === 'netted' && c._pairId) {
      return `${c._pairId} — this MCX position is netted against its paired opposite leg. ${c._reason || ''}`.trim();
    }
    return '';
  });

  // Row click handler — shared logic for onclick + onkeydown.
  function _handleRowActivate() {
    if (isDraft)         onExecuteDraft(c);
    else if (isClosable) onClosePosition(c);
    else                 onOpenChartTicket(c);
  }
</script>

<!-- Band section header injected before the row when this is the first of its band. -->
{#if _showBandHeader}
  <div class="expiry-band-header expiry-band-header-{c._band}"
       aria-label="{BAND_LABELS[c._band] ?? c._band} — {c._segment}">
    <!-- Pinned (2026-11-29 audit fix #9) — this header spans the full
         scrollable width (`grid-column: 1 / -1`), so a sticky `.expiry-
         band-header` itself would be inert (its own box is already as
         wide as the scrolled content, nothing to "stick"). The PILL
         is the thing that actually needs to stay visible alongside
         the pinned Symbol/Account columns while CLOSE/NETTED/OTM rows
         scroll horizontally — `grid-pin-sticky` (app.css) gives it the
         same `position: sticky; left: var(--pin-left, 0px); z-index:
         1;` every other pinned cell in this file uses, defaulting to
         0px (flush with the checkbox column, like the row's own
         always-first pinned cell). -->
    <span class="expiry-band-pill grid-pin-sticky">
      <span class="expiry-band-dot" aria-hidden="true">
        {#if c._band === 'close'}●{:else if c._band === 'netted'}⊗{:else}○{/if}
      </span>
      <button type="button" class="expiry-band-label"
        bind:this={_bandInfoAnchor}
        aria-label="What does {BAND_LABELS[c._band] ?? c._band} mean?"
        aria-expanded={_bandInfoOpen}
        onclick={(e) => { e.stopPropagation(); _bandInfoOpen = !_bandInfoOpen; }}
        onkeydown={(e) => { e.stopPropagation(); if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); _bandInfoOpen = !_bandInfoOpen; } }}>{BAND_LABELS[c._band] ?? c._band}</button>
      <InfoHint popup hideButton id={`expiry-band-info-${c.key ?? c.symbol ?? ''}-${c._band}`}
        anchor={_bandInfoAnchor} bind:open={_bandInfoOpen}
        panel title={BAND_LABELS[c._band] ?? c._band} text={_bandInfoText} />
      <span class="expiry-band-count">{bandCount}</span>
    </span>
    {#if c._band === 'close'}<span class="expiry-band-hint">action required before expiry</span>
    {:else if c._band === 'netted'}<span class="expiry-band-hint">broker nets at settlement — no action needed</span>
    {:else if c._band === 'otm'}<span class="expiry-band-hint">expires worthless — monitor only</span>
    {/if}
  </div>
{/if}

<!-- Row-level right-click (2026-10 round 2, draft rows only, see
     `oncontextmenu` below; action changed 2026-10-22 context-menu
     unification) — the `.cand-sym` span's own `use:longPress` already
     covers right-click on the SYMBOL specifically; the row-level handler
     covers the rest of the row, so a right-click anywhere on a draft row
     opens the unified context menu (matching MarketPulse's draft rows,
     where onCellContextMenu fires for any cell). `onContextMenu(c, ev)`
     now just opens that menu (previously toggled selection directly) —
     "Select for clear" / "Promote to real" are items inside it. A
     right-click ON .cand-sym calls onContextMenu TWICE (this handler via
     bubbling + the span's own) — harmless, since opening the menu twice
     is idempotent (unlike the old direct toggle, which needed the 800ms
     de-dupe guard in +page.svelte's _startDraftSelection to avoid
     double-firing on-then-off). Real (non-draft) rows are unaffected —
     the attribute is `null` for them, so their row-level right-click
     still falls through to the browser's native context menu, same as
     before. -->
<div class="cand-row {stripe} cand-row-{dir}"
     style={_acctColor ? `--acct-color: ${_acctColor};` : ''}
     class:cand-disabled={!enabled}
     class:cand-closed={isClosed}
     class:cand-draft={isDraft}
     class:cand-draft-selected={isDraft && draftSelected}
     class:cand-eq={c.kind === 'eq'}
     class:expiry-band-close={legsTab === 'expiry' && c._band === 'close'}
     class:expiry-band-netted={legsTab === 'expiry' && c._band === 'netted'}
     class:expiry-band-otm={legsTab === 'expiry' && c._band === 'otm'}
     data-pair-tint={legsTab === 'expiry' && c._band === 'netted' ? (c._pairTint ?? 0) : null}
     data-lot-piece={c.lot_piece_label || null}
     data-draft-id={isDraft ? (c.draftId ?? null) : null}
     class:cand-row-equity-close={c._expiryStatus === 'equity-close'}
     class:cand-row-commodity-close={c._expiryStatus === 'commodity-close'}
     role="button"
     tabindex="0"
     oncontextmenu={isDraft ? (ev) => { ev.preventDefault(); onContextMenu(c, ev); } : null}
     title={isDraft
       ? `Click to promote this draft to a real order. Right-click or long-press for more options.`
       : isClosable
         ? `Close ${Math.abs(displayQty)} ${c.symbol} — SymbolPanel on Ticket tab`
         : `${c.symbol} — open SymbolPanel on Chart tab`}
     onclick={_handleRowActivate}
     onkeydown={(e) => {
       if (e.key === 'Enter' || e.key === ' ') {
         e.preventDefault();
         _handleRowActivate();
       }
     }}>
  <!-- Pinned-cell wrapper (2026-11-29 audit fix, P1) — a bare <input>
       only ever paints ITS OWN ~0.9rem box, not the full 28px pinned
       track `justify-self: center` leaves it centered inside. The
       `grid-pin-bg` background class was applied directly to the
       <input> before this fix, so the opaque composite only ever
       covered that tiny centered box — the rest of the track showed
       whatever scrolled underneath, on BOTH sides of the checkbox,
       in a perfectly static (non-scrolling) frame. Wrapping in a
       full-width `<span>` is the SAME structural fix the anchor row's
       `.cand-anchor-checkbox-cell` and the TOTAL row's filler
       `.cand-pin-cb` span already use for this exact column
       (+page.svelte) — this leg row is the one row type that hadn't
       adopted it yet. -->
  <span class="cand-pin-cb grid-pin-sticky grid-pin-bg">
    <input type="checkbox"
           checked={checked}
           onclick={(e) => e.stopPropagation()}
           onchange={(e) => {
             const checked = /** @type {HTMLInputElement} */ (e.currentTarget).checked;
             onToggleEnabled(c, checked);
           }} />
  </span>
  <!-- Position state indicator — second column (38px state track).
       Three states: GTT (green) / Auto-paired (cyan) / Orphan (amber
       diamond). Null state (e.g. a draft row) renders an empty cell, no
       button. Maps to the second grid-template-columns track. Real
       <button> (not onclick on a styled span) so mouse AND touch
       activate it; stopPropagation on BOTH click and keydown so it
       never falls through to the row's own onclick/onkeydown
       row-activation handlers (Enter on a focused button bubbles a
       keydown to the row before the button's own synthetic click
       fires). -->
  <!-- The St-column auto-pair badge (P1/P2/GTT/orphan) is suppressed on
       the Exp Close tab (2026-10-17, operator: "exp close is also
       changed to p1, p2, this has to be reverted... needs to be taken
       to the state it has c1, c2, the netting, in the money, out of
       money, mcx and non-mcx functionality"). Exp Close already has its
       OWN, more specific identity system for this row — the
       `.expiry-id-chip` below (C1/C2 for the close-action band, N1/N2
       for netted pairs) — showing the unrelated auto-pair P1/P2 label
       in the same row at the same time duplicated/conflicted with that
       system. Paired tab is unaffected — the badge still renders there
       exactly as before (this is the OLD "Legs" behavior, relabeled).

       The whole cell is removed from layout — not merely blanked — on
       the unpaired 'legs' view (2026-11 operator correction, reversing
       the earlier "keep St visible on all 3 views" decision): that
       view's entire point is to show positions WITHOUT CE/PE pairing,
       so a pairing-state column there is meaningless. The matching
       28px track is dropped from the parent `.cand-grid` at the same
       time, via `.cand-grid-no-state` (+page.svelte) — every row type
       (header, underlying-anchor, this row, TOTAL) drops this one cell
       together so the subgrid tracks stay in sync; see +page.svelte's
       own `legsTab === 'legs'` guards on the header/anchor/TOTAL cells
       for the other three. On Exp Close, the track and this cell both
       stay in the DOM — only the content below is blanked, unchanged
       from the 2026-10-17 decision. -->
  {#if legsTab !== 'legs'}
    <span class="cand-state-cell grid-pin-sticky grid-pin-bg"
      style:background={_stateCellBg}
      style:color={legsTab === 'expiry' ? null : (_stateBadge.color || null)}
      style:border={legsTab === 'expiry' ? null : (_stateBadge.border || null)}>
      {#if legsTab !== 'expiry'}
        {#if _stateBadge.state != null}
          <!-- Single click target (2026-10-17, operator: "we don't need i
               for tool tip... clicking on this cell should not interfear
               with clicking symbol or other elements of the row") — shows
               this badge's generic "what does this state mean" text
               (`_stateBadge.tooltip`) via InfoHint instead of a separate
               "(i)" icon/tooltip, same pattern as the Exp Close tab's
               band-label/id-chip buttons below. stopPropagation on BOTH
               click and keydown so it never falls through to the row's
               own onclick/onkeydown row-activation handler. -->
          <button type="button" class="cand-state-badge-btn"
            bind:this={_stateInfoAnchor}
            data-pos-state={_stateBadge.state}
            title={_stateBadge.tooltip}
            aria-expanded={_stateInfoOpen}
            onclick={(e) => { e.stopPropagation(); _stateInfoOpen = !_stateInfoOpen; }}
            onkeydown={(e) => { e.stopPropagation(); if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); _stateInfoOpen = !_stateInfoOpen; } }}>
            {_stateBadge.glyph}
          </button>
          <InfoHint popup hideButton id={`cand-state-info-${c.key ?? c.symbol ?? ''}-${ci}`}
            anchor={_stateInfoAnchor} bind:open={_stateInfoOpen}
            panel title="Position state" text={_stateBadge.tooltip} />
        {:else}
          {_stateBadge.glyph}
        {/if}
      {/if}
    </span>
  {/if}
  <!-- svelte-ignore a11y_interactive_supports_focus -->
  <!-- svelte-ignore a11y_no_static_element_interactions -->
  <!-- Context-menu is a secondary affordance (right-click / long-press).
       Primary symbol selection is via checkbox. No keyboard equivalent
       needed here — the context-menu items are also accessible via row buttons.
       2026-10 round 2 fix: the explicit `oncontextmenu` attribute was
       REMOVED — longPress.js (the `use:` action below) already attaches
       its own `contextmenu` listener (see that file's `onContextMenu`),
       so having both meant a single right-click called `onContextMenu(c,
       ev)` TWICE. Opening the real-row context menu twice was harmless
       (idempotent), but once the parent started routing a DRAFT row's
       press through this same callback to toggle selection (see
       +page.svelte's onContextMenu prop), the double-call toggled the
       row on then immediately back off — every desktop right-click on a
       draft row did nothing. -->
  <span class="cand-sym cand-sym-acct grid-pin-sticky"
    use:longPress={(ev) => { onContextMenu(c, ev); }}>
    <!-- 2026-11-29 fix (operator bug report: "gold is showing in two
         rows... the positions grid is following different logic
         compared to pulse positions"): a REAL held MCX/CDS front-month
         FUTURE row used to take the SAME `rootOfLabel()` virtual-root
         branch MarketPulse applies to its own held-future rows and this
         grid's own synthetic underlying-anchor row (+page.svelte's
         `legsUnderlyingAnchor`, which legitimately renders bare "GOLD")
         — so a held GOLD future leg ALSO rendered as bare "GOLD",
         visually indistinguishable from the anchor directly above it.
         Operator correction: a row that genuinely represents a held
         FUTURES contract must show its OWN full real symbol (e.g.
         "GOLD-27NOV26-FUT" via `formatSymbol`), never the virtual root.
         DELIBERATE, confirmed divergence from MarketPulse: Pulse's own
         Positions grid still shows a held front-month future as bare
         "GOLD" (confirmed live, dev.ramboq.com) — this derivatives-only
         change was NOT also applied to Pulse.
         SIMPLIFIED (2026-11-29 audit finding #10): the original fix
         added a `c.kind !== 'fut'` guard alongside the `rootOfLabel()`
         branch, believing it needed both. `rootOfLabel()` only ever
         differs from `c.symbol` for a futures contract in the first
         place (`rootOf()` passes options/equities through unchanged —
         see rootOf.js's own `_FUT_RE`, which only matches a futures-
         shaped tradingsymbol), and every candidate's `c.kind` is
         derived from the SAME symbol via `decomposeSymbol()`, which
         sets `kind: 'fut'` for exactly that shape — so `c.kind !==
         'fut'` and `rootOfLabel(...) !== c.symbol` can never BOTH be
         true for the same row. The guard made the `rootOfLabel()`
         branch structurally unreachable for every row, not merely
         redundant for futures rows — this cell now always renders the
         row's own real symbol via `formatSymbol()`, which was already
         the only branch that could ever execute. -->
    <span class="sym-main {_optClass}">{formatSymbol(c.symbol)}</span>
    {#if c.kind === 'eq'}
      <!-- Equity-holding leg tag — operator scanning the
           Candidates panel sees at a glance which row is
           the cash-stock layer behind the option strategy. -->
      <span class="cand-split-tag cand-eq-tag"
            title={c.proxy_for
              ? `Proxy hedge — ${c.symbol} ETF tracks ${c.proxy_for}; converted to target units at runtime via current LTPs`
              : `Cash equity holding of the underlying — adds (S − cost) × qty per spot to the payoff curve`}>STOCK</span>
      {#if c.proxy_for}
        {@const _spotForChip    = Number(strategy?.spot) || 0}
        {@const _proxyLtpChip  = Number(c.ltp) || 0}
        {@const _rawQtyChip    = Number(c.qty || 0) || Number(c.opening_qty || 0) || 0}
        {@const _rowChip       = getProxyRow(c.symbol, c.proxy_for)}
        {@const _betaChip      = _rowChip?.beta != null ? Number(_rowChip.beta) : 1.0}
        {@const _r2Chip        = _rowChip?.correlation != null ? Number(_rowChip.correlation) : 1.0}
        {@const _marketValChip = _rawQtyChip * _proxyLtpChip}
        {@const _effQtyChip    = _spotForChip > 0 ? (_betaChip * _marketValChip) / _spotForChip : 0}
        {@const _targetLot     = getOptionUnderlyingLot(c.proxy_for)}
        {@const _targetLots    = _targetLot > 0 ? _effQtyChip / _targetLot : 0}
        {@const _hasBeta       = _rowChip?.beta != null}
        {@const _regAtChip     = _rowChip?.regression_at ? new Date(_rowChip.regression_at) : null}
        {@const _regAgeDays    = _regAtChip ? Math.floor((Date.now() - _regAtChip.getTime()) / 86400000) : null}
        {@const _regErrChip    = _rowChip?.regression_error || null}
        {@const _regStaleHi    = _regAgeDays != null && _regAgeDays > 7}
        {@const _regStaleMid   = _regAgeDays != null && _regAgeDays > 2 && _regAgeDays <= 7}
        {@const _regSuffix     = _regErrChip
                                   ? ` · ⚠ regression failed: ${_regErrChip}`
                                   : (_regAgeDays != null
                                       ? ` · β computed ${_regAgeDays}d ago${_regStaleHi ? ' (STALE)' : ''}`
                                       : '')}
        <span class="cand-split-tag cand-proxy-tag"
              class:cand-proxy-stale={_regStaleHi || _regErrChip}
              class:cand-proxy-staleish={_regStaleMid}
              title={_effQtyChip > 0
                ? (_hasBeta
                    ? `β=${_betaChip.toFixed(3)} × market value ₹${_marketValChip.toFixed(0)} ÷ ${c.proxy_for} spot ₹${_spotForChip.toFixed(0)} ≈ ${_effQtyChip.toFixed(2)} ${c.proxy_for}-equiv${_targetLot > 0 ? ` ≈ ${_targetLots.toFixed(2)} ${c.proxy_for} lot${_targetLots === 1 ? '' : 's'} (lot=${_targetLot})` : ''} · R²=${_r2Chip.toFixed(2)}${_regSuffix}`
                    : `Market value ₹${_marketValChip.toFixed(0)} ÷ ${c.proxy_for} spot ₹${_spotForChip.toFixed(0)} ≈ ${_effQtyChip.toFixed(2)} ${c.proxy_for}-equivalent${_targetLot > 0 ? ` ≈ ${_targetLots.toFixed(2)} ${c.proxy_for} lot${_targetLots === 1 ? '' : 's'} (lot=${_targetLot})` : ''}${_regSuffix}`)
                : `Proxy of ${c.proxy_for} — waiting on live ${c.proxy_for} spot${_regSuffix}`}>PROXY{_targetLot > 0 && _effQtyChip > 0 ? ` ${_targetLots.toFixed(2)}×` : ''}{_hasBeta ? ` β${_betaChip.toFixed(2)}` : ''}{_regErrChip ? ' ⚠' : (_regStaleHi ? ' ◷' : '')}</span>
      {/if}
    {/if}
    {#if c._splitTag === 'closed'}
      <!-- Split-row tag: this row represents the portion of
           the overnight position that was CLOSED today.
           The sibling row (without the tag) represents
           what's still OPEN after the round-trip. -->
      <span class="cand-split-tag cand-split-closed"
            title="Closed portion of an intraday round-trip on this leg">CLOSED</span>
    {:else if c._splitTag === 'open'}
      <span class="cand-split-tag cand-split-open"
            title="Currently open portion after today's close-and-reopen">OPEN</span>
    {/if}
    {#if c._provisional}
      <!-- Provisional (~) chip — fill received from broker event but the
           broker positions API has not yet reflected this position.
           Amber tint signals "non-confirmed, awaiting book refresh". -->
      <span class="cand-split-tag cand-provisional-tag"
            title="Provisional — fill event received; waiting for broker book to refresh">~</span>
    {:else if c._draft_store}
      <!-- Draft store (D) chip — operator-added hypothetical from the
           draft positions store. Amber tint matches the ~ chip as
           both are "non-confirmed" rows for the payoff toggle. -->
      <span class="cand-split-tag cand-draftstore-tag"
            title="Draft position from store — hypothetical, not yet confirmed">D</span>
    {/if}
    {#if isDraft}
      <!-- Bulk-removal checkbox REMOVED (2026-10 round 2) — selection now
           happens via right-click/long-press on the symbol (see
           `use:longPress` above + +page.svelte's onContextMenu branch,
           which toggles instead of opening the real-row context menu for
           a draft). `draftSelected` still drives the `.cand-draft-selected`
           row-level tint/border above — same role the checkbox's
           `checked` attribute used to play. -->
      <!-- Draft remove button — page-local removal only,
           NO order placed. Clicking the row body still
           opens the OrderTicket pre-filled to PLACE the
           draft as a real order; this × is the
           "discard" affordance. Stops propagation so
           the row's executeDraft handler doesn't fire. -->
      <button type="button" class="cand-draft-x"
              title="Remove this draft (no order placed)"
              aria-label="Remove draft"
              onclick={(e) => {
                e.stopPropagation();
                if (c.draftId != null) onRemoveDraft(c.draftId);
              }}>×</button>
    {/if}
    {#if legsTab === 'expiry' && c._band}
      {#if c._band === 'close' && c._closeId}
        <button type="button" class="expiry-id-chip expiry-id-close"
          bind:this={_closeIdInfoAnchor}
          title={c._reason}
          aria-label="What does {c._closeId} mean?"
          aria-expanded={_closeIdInfoOpen}
          onclick={(e) => { e.stopPropagation(); _closeIdInfoOpen = !_closeIdInfoOpen; }}
          onkeydown={(e) => { e.stopPropagation(); if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); _closeIdInfoOpen = !_closeIdInfoOpen; } }}>{c._closeId}</button>
      {:else if c._band === 'netted' && c._pairId}
        <button type="button" class="expiry-id-chip expiry-id-netted"
          bind:this={_closeIdInfoAnchor}
          title={c._reason ?? ''}
          aria-label="What does {c._pairId} mean?"
          aria-expanded={_closeIdInfoOpen}
          onclick={(e) => { e.stopPropagation(); _closeIdInfoOpen = !_closeIdInfoOpen; }}
          onkeydown={(e) => { e.stopPropagation(); if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); _closeIdInfoOpen = !_closeIdInfoOpen; } }}>{c._pairId}</button>
      {/if}
      <InfoHint popup hideButton id={`expiry-id-info-${c.key ?? c.symbol ?? ''}`}
        anchor={_closeIdInfoAnchor} bind:open={_closeIdInfoOpen}
        panel title={c._closeId ?? c._pairId ?? ''} text={_closeIdInfoText} />
    {/if}
  </span>
  <!-- Account — relocated here (2026-11-28, operator: "add account column
       right after symbol, pin symbol + account like pulse's fixed
       columns"). Was previously the 17th cell, right before IV. Same
       `c.account` value, same `font-mono` styling — only its position in
       the DOM/track order moved, in lockstep with the header, underlying-
       anchor row and TOTAL row cells (+page.svelte), and with BOTH
       `.cand-grid`/`.cand-grid-no-state` track lists. -->
  <span class="font-mono cand-acct-cell grid-pin-sticky grid-pin-bg grid-pin-divider">{c.account}</span>
  <span class="num tf-cell leg-ltp {ltpDayClass(_chgPct)} {flash.classOf(`${_legFlashKey}:ltp`)}">{ltp != null ? priceFmt(ltp) : '—'}</span>
  <span class="num tf-cell cand-chg-sep {ltpDayClass(_chgPct)} {flash.classOf(`${_legFlashKey}:ltp`)}">
    {_chgPct != null ? pctFmt(_chgPct) + '%' : '—'}
  </span>
  <!-- Lots column. For proxy eq rows the lot count is in
       TARGET units (e.g. 1500 GOLDBEES ≈ 0.15 GOLD lots),
       so the math derives from the same market_value /
       target_spot / target_lot_size chain the PROXY chip
       tooltip surfaces. Plain rows pass through to the
       shared lotsForRow helper (per-symbol inference: EQ
       → qHold, CE/PE/FUT → qPos). -->
  {#if c.proxy_for}
    {@const _lotsTargetSpot = Number(strategy?.spot) || 0}
    {@const _lotsProxyLtp   = Number(c.ltp) || 0}
    {@const _lotsRow        = getProxyRow(c.symbol, c.proxy_for)}
    {@const _lotsBeta       = _lotsRow?.beta != null ? Number(_lotsRow.beta) : 1.0}
    {@const _lotsTargetLot  = getOptionUnderlyingLot(c.proxy_for)}
    {@const _lotsEffQty     = (_lotsTargetSpot > 0 && _lotsProxyLtp > 0)
        ? (_lotsBeta * Math.abs(displayQty) * _lotsProxyLtp) / _lotsTargetSpot : 0}
    <!-- Numeric value — extracted (2026-11) into lotsForRow.js:legLotsValue,
         the shared SSOT a column-sort accessor also reads. The tooltip
         text above still computes its own intermediate β/eff-qty locals
         (presentational only); legLotsValue's internal formula is
         verbatim-identical, so the rendered number can never disagree
         with the sort order. -->
    {@const _lotsTargetLots = legLotsValue(c, strategy, _lotsRow) ?? 0}
    <span class="num"
          title={_lotsTargetLots > 0
            ? `${_lotsTargetLots.toFixed(2)} ${c.proxy_for} lot${_lotsTargetLots === 1 ? '' : 's'} (β=${_lotsBeta.toFixed(2)}, ${_lotsEffQty.toFixed(2)} target units ÷ ${_lotsTargetLot}/lot)`
            : `Waiting on ${c.proxy_for} spot`}>
      {_lotsTargetLots > 0 ? fmtLots(_lotsTargetLots) : '—'}
    </span>
  {:else}
    <span class="num">{fmtLots(legLotsValue(c, strategy))}</span>
  {/if}
  <!-- Model Price (2026-12-03) — raw per-leg model-derived fair value
       (`c.model_price`, PositionRow.model_price, backend/api/schemas.py).
       Null for equity rows and whenever the backend's frozen-vol reprice
       couldn't resolve this cycle — same bare-field null-guard pattern as
       `c.prev_close` two cells below. -->
  <span class="num cell-muted">{c.model_price != null ? priceFmt(Number(c.model_price)) : '—'}</span>
  <!-- Qty cell (2026-12-03 fix) — previously hardcoded a literal `0` for
       a closed leg regardless of `displayQty`'s own restored entry size,
       even though the Lots/Avg/P&L cells on the SAME row already showed
       that non-zero entry-size context (legDisplayQty/legLotsValue,
       derivativesMath.js/lotsForRow.js). Operator: "closed position qty
       and lots is not correct in positions grids of derivatives." Qty now
       shows the SAME `displayQty` every sibling cell already reads, so a
       closed F&O/eq leg's Qty/Lots/Avg/P&L agree with each other instead
       of Qty alone reading 0 next to a real Lots/Avg/P&L. `isClosed` still
       dims the whole row (`.cand-row.cand-closed`'s own opacity rule) —
       this cell no longer needs its own separate flat/muted override. -->
  {#if pendingQty > 0}
    <!-- Single subgrid cell — both chips are flex children of ONE span so
         the row never emits two direct children for one column track
         (would silently shift every later cell in the subgrid). -->
    <span class="num cand-qty-split">
      <span class="kv-pos">{pendingQty}</span>
      {#if Math.abs(displayQty) - pendingQty > 0}
        <span class={displayQty < 0 ? 'kv-neg' : 'kv-pos'}>{Math.abs(displayQty) - pendingQty}</span>
      {/if}
    </span>
  {:else}
    <span class="num {displayQty < 0 ? 'kv-neg' : displayQty > 0 ? 'kv-pos' : 'cell-flat'}">{displayQty}</span>
  {/if}
  <span class="num cell-muted" title="Quantity carried overnight from yesterday's session close.">
    {c.overnight_quantity ? qtyFmt(c.overnight_quantity) : (c.opening_qty ? qtyFmt(c.opening_qty) : '—')}
  </span>
  <span class="num {displayQty > 0 ? 'cell-pos' : displayQty < 0 ? 'cell-neg' : 'cell-flat'}">{cost != null ? priceFmt(cost) : '—'}</span>
  <span class="num">{c.prev_close != null ? priceFmt(c.prev_close) : '—'}</span>
  <span class="num tf-cell cand-pnl {_dayPnl == null ? 'cell-flat' : _dayPnl > 0 ? 'cell-pos' : _dayPnl < 0 ? 'cell-neg' : 'cell-flat'}"
        title={_legExp ? 'Day P&L promoted to Exp P&L on expiry day — settlement realized today.' : "Day P&L = today's intraday move × qty"}>
    {_dayPnl == null ? '—' : aggCompact(Number(_dayPnl))}
  </span>
  <span class="num tf-cell cand-pnl {pnl == null ? '' : pnl > 0 ? 'cell-pos' : pnl < 0 ? 'cell-neg' : 'cell-flat'}">
    {pnl == null ? '—' : aggCompact(pnl)}
  </span>
  <span class="num {pnlPct == null ? 'cell-flat' : pnlPct > 0 ? 'cell-pos' : pnlPct < 0 ? 'cell-neg' : 'cell-flat'}"
        title="P&L as % of cost basis (avg × qty).">
    {pnlPct == null ? '—' : pctFmt(pnlPct) + '%'}
  </span>
  <span class="num tf-cell cand-pnl {_expPnlLeg == null ? '' : _expPnlLeg > 0 ? 'cell-pos' : _expPnlLeg < 0 ? 'cell-neg' : 'cell-flat'}"
        title="P&L if expired now at spot. Intrinsic value minus cost basis × qty.">
    {_expPnlLeg == null ? '—' : aggCompact(_expPnlLeg)}
  </span>
  <!-- Extrinsic/Capt % swapped (2026-12-03) — matches the header's new order. -->
  <span class="num tf-cell cand-pnl {_extrinsicLeg == null ? 'cell-flat' : _extrinsicLeg > 0 ? 'cell-pos' : _extrinsicLeg < 0 ? 'cell-neg' : 'cell-flat'}"
        title="Extrinsic value in P&L terms — Exp P&L minus (ltp−avg)×qty. Positive = paid/received more than current mark-to-market.">
    {_extrinsicLeg == null ? '—' : aggCompact(_extrinsicLeg)}
  </span>
  <span class="num {captPct == null ? 'cell-flat' : captPct > 0 ? 'cell-pos' : captPct < 0 ? 'cell-neg' : 'cell-flat'}"
        title="Lifetime P&L as a % of theoretical Exp P&L — how much of the eventual payoff has been captured so far.">
    {captPct == null ? '—' : pctFmt(captPct) + '%'}
  </span>
  <span class="num">{lg ? pctFmt(lg.iv * 100) + '%' : '—'}</span>
  <span class="num">{lg ? pctFmt(lg.greeks.delta) : '—'}</span>
  <span class="num">{lg ? pctFmt(lg.greeks.gamma) : '—'}</span>
  <span class="num {lg && lg.greeks.theta < 0 ? 'kv-neg' : ''}">{lg ? aggCompact(lg.greeks.theta) : '—'}</span>
  <span class="num">{lg ? aggCompact(lg.greeks.vega) : '—'}</span>
  <!-- Per-leg EV — placeholder; backend ships aggregate
       EV only today. The TOTAL row picks up _mergedEv. -->
  <span class="num cell-muted">—</span>
</div>

<style>
  /* ── Pinned identity columns (2026-11-28) ─────────────────────────────
     Checkbox + St + Symbol + Account stay fixed while the numeric columns
     scroll underneath, matching MarketPulse's ag-Grid pinned-left Symbol/
     St columns — see +page.svelte's own matching CSS block (same feature,
     duplicated here because Svelte component-scoped styles don't cross a
     child-component boundary) for the full rationale, including why the
     off-white divider colour (rgba(255,255,255,0.08)) is `--ag-border-
     color` from Pulse's own ag-Grid theme, not an invented value.
     `--pin-left-symbol`/`--pin-left-account` are CSS custom properties
     set on the ANCESTOR `.cand-scroll` element in +page.svelte — custom
     properties cascade through the real DOM regardless of which
     component rendered which element, so no prop is needed here.
     CORRECTION, ROUND 1 (2026-11-28, operator bug report, screenshot-
     confirmed): scrolled numeric-cell text was visibly showing OVER
     these pinned cells. The simple, confirmed root cause: these cells
     had a TRANSLUCENT background (`color-mix(..., transparent)`, or no
     background at all), so whatever scrolled underneath showed through
     — reproduced in a perfectly STATIC frame, not only during an active
     scroll gesture, so paint-order/compositing-layer timing was never
     the mechanism. (An earlier version of this comment and the fix both
     claimed a z-index/compositing-layer story and added `isolation:
     isolate` plus a z-index bump to 2 — both retracted in round 2
     below: `position: sticky` combined with a non-`auto` `z-index`
     already creates its own stacking context on its own, so `isolation:
     isolate` was inert the whole time, and the z-index bump to 2 was
     unnecessary and briefly put these cells at the same tie-level as
     the sticky header's own z-index, confirmed via direct hit-testing
     to not actually misbehave, but risky to leave in place with no
     purpose. Both reverted.)
     CORRECTION, ROUND 2 (2026-11-28, same day, operator follow-up bug
     report): giving every pinned cell a single HARDCODED opaque colour
     (`#1d2a44`) fixed the transparency, but ignored which row it was
     in — a header cell showed flat navy instead of the header's own
     `--grid-header-bg` gradient, an odd-striped or hovered leg row's
     pinned cells stayed flat navy instead of showing that row's own
     stripe/hover tint, and the TOTAL row's cells used `var(--algo-
     amber-22)` directly — itself only 22% opaque, so TOTAL's own
     scrolled numbers still partly showed through. Fixed by giving each
     ROW STATE its own `--row-bg` custom property (mirroring whatever
     `background`/`background-color` that state ALREADY declares, at the
     SAME selector — see `.cand-row`'s own comment above), composited
     over an always-opaque navy floor. Known residual, not fully
     covered: a few rarer nested row states in this file (draft,
     disabled, equity/commodity-close, the expiry-band-netted per-pair
     tints) don't themselves set a `background-color` — they rely on the
     stripe/default already covered here — so they are not separately
     enumerated; verify before relying on a pinned cell's look in one of
     those specific combinations.
     CORRECTION, ROUND 3, same day (operator reinforcement: "ALL grids
     in this app should use the SAME shared code... if the Legs grid
     currently has its OWN z-index value separate from what those shared
     classes define, that's exactly the drift being flagged"). Rounds 1
     and 2 fixed the VALUES but still DUPLICATED `position`/`z-index`/
     the opaque-composite `background` formula here, in this file's own
     CSS, instead of reading them from the shared `.grid-pin-sticky`/
     `.grid-pin-bg` classes (app.css) — the exact drift the Snapshot
     grid (already markup-class-based) didn't have. Every pinned cell
     below now carries `grid-pin-sticky grid-pin-bg` (+ `grid-pin-
     divider` on Account) directly in its markup (see the component's
     template), and this file supplies ONLY what's genuinely per-cell:
     `--pin-left`, font/layout, and the Symbol cell's own EXTRA identity-
     tint layer (below), which still needs its own full composite
     because an identity tint is an ADDITIONAL layer on top of
     `--row-bg`, not a drop-in replacement for the generic 2-layer
     `.grid-pin-bg` rule a CSS class alone can't express. */
  .cand-pin-cb {
    --pin-left: 0px;
    /* Flex-centers the nested checkbox <input> (2026-11-29 fix) —
       mirrors +page.svelte's `.cand-anchor-checkbox-cell` exactly, the
       same wrapper-cell pattern for the identical column. The `.cand-row
       > span` generic rule (below) already supplies `display: flex;
       align-items: center;`; this adds the horizontal centering that
       rule intentionally leaves at the flex default (left-aligned text
       cells need it; this checkbox cell doesn't). */
    justify-content: center;
  }
  .cand-acct-cell {
    --pin-left: var(--pin-left-account, 56px);
  }
  /* ── Position state indicator — first column (38px) ─────────────── */
  .cand-state-cell {
    --pin-left: 28px;
    /* Opaque, row-tint-aware fallback base (2026-11-28 pinned-column
       fix) — `.grid-pin-bg` (app.css) supplies this composite every
       other pinned cell uses. CORRECTION (2026-11-29, audit finding
       #2): the prior version of this comment claimed a real badge's
       own colour was "unaffected" because the inline `style:background`
       always wins over this class — true about which colour shows, but
       wrong about opacity. The inline style REPLACED this composite
       entirely rather than layering on top of it, so a badge's own
       low-alpha colour (12-14%) became the cell's ENTIRE background —
       ~86% of whatever scrolled underneath showed straight through.
       `_stateCellBg` (the script section above) now composes the same
       badge colour AS the identity-tint top layer of this exact
       composite (badge tint → --row-bg → opaque floor), so a real
       badge still shows its own colour but can never drop the opaque
       floor beneath it. */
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
  /* State badge button — fills the state-cell track, transparent so the
     cell's own background/color/border (set inline from
     positionStateBadge.js) show through unchanged from the pre-button
     plain-text rendering. Real <button> for mouse+touch+keyboard. */
  .cand-state-badge-btn {
    width: 100%;
    height: 100%;
    min-height: 1.2rem;
    padding: 0;
    border: none;
    background: transparent;
    color: inherit;
    font: inherit;
    letter-spacing: inherit;
    cursor: pointer;
    touch-action: manipulation;
  }
  .cand-state-badge-btn:hover,
  .cand-state-badge-btn:focus-visible {
    background: rgba(255,255,255,0.10);
  }

  /* 2026-09-28 audit fix — Svelte scoped CSS is per-component: a rule
     defined in the PARENT (+page.svelte) never reaches elements rendered
     by a CHILD component's own template, since the compiled selector
     only carries the parent's own scope-hash class, which these child-
     rendered elements never receive. .kv-pos/.kv-neg (Qty column,
     long/short color) and .cell-muted (O/N Qty column) were only ever
     defined in +page.svelte's <style> block (for its OWN direct markup —
     kept there, unchanged) — both classes rendered NOTHING here.
     .cell-pos/.cell-neg/.cell-flat are unaffected: those three are
     additionally defined globally in app.css, so they already worked
     regardless of scoping; .kv-pos/.kv-neg/.cell-muted have no such
     global fallback. Same color tokens as the parent's definitions for
     consistency. */
  .kv-pos     { color: var(--c-long); }
  .kv-neg     { color: var(--c-short); }
  .cell-muted { color: var(--algo-slate-muted); }

  /* ── Row layout — subgrid so columns align with parent .cand-grid ─── */
  /* Single parent grid via subgrid. Each row inherits the parent's
     column tracks — so headers and data cells line up exactly,
     regardless of which row has the longest content per column. */
  .cand-row {
    display: grid;
    grid-template-columns: subgrid;
    grid-column: 1 / -1;
    /* Subgrid inherits column-gap from .cand-grid (0.6rem). Don't
       set `gap` here — that overrides the parent and decouples the
       rows' spacing from the header's. */
    padding: 0;
    align-items: stretch;
    /* Height SSOT (2026-10) — pins to the shared --grid-row-height
       token (app.css) instead of whatever cell padding/font-size
       happens to compute to; `align-items: stretch` makes the `> span`
       children fill it. Same token drives every other grid family
       (ag-Grid, .algo-table, the Snapshot/.byund-* grid below). */
    min-height: var(--grid-row-height);
    box-sizing: border-box;
    font-size: var(--fs-lg);
    font-family: monospace;
    font-variant-numeric: tabular-nums;
    border-radius: 3px;
    cursor: pointer;
    transition: background 0.1s;
    border-bottom: 1px solid var(--sep-color);
    /* --row-bg (2026-11-28, pinned-column scroll-bleed-through fix,
       round 2) — this row's OWN real background tint, mirrored into a
       custom property every pinned cell reads to build its own opaque
       composite (see `.cand-pin-cb`/`.cand-state-cell`/`.cand-acct-cell`
       below). Default here is `transparent` (this row has no tint of
       its own; the ambient `.cand-scroll` gradient shows through, same
       as before) — every row-state selector below that sets a REAL
       `background`/`background-color` ALSO sets this property to the
       SAME value, at the SAME selector/specificity, so the two can
       never drift apart. */
    --row-bg: transparent;
  }
  /* 2026-11-03 — a leg row's own slate border-bottom stacks against the
     TOTAL row's own 2px amber border-top (+page.svelte, .cand-row-total)
     when TOTAL immediately follows — CSS grid rows don't collapse
     borders the way a <table> does, so both rendered, giving a thin
     grey hairline immediately above the thick amber divider. Same
     :has(+ ...) pattern PnlAnalysis.svelte already uses for this exact
     "suppress the last row's own divider" case. */
  .cand-row:has(+ .cand-row-total) { border-bottom: none; }
  .cand-row:hover { background: rgba(34,211,238,0.05); --row-bg: rgba(34,211,238,0.05); }  /* cyan — matches History hover */
  /* All cells fill the full row track height and restore 0.2rem vertical
     breathing room at cell level (moved from container padding). */
  .cand-row > span {
    padding-top: 0.2rem;
    padding-bottom: 0.2rem;
    /* Left-inset SSOT (2026-11-25, app.css --grid-pad-left) — this
       value (4px) is the one every OTHER hand-rolled grid on the
       Derivatives page now matches. Do not change this literal in
       isolation; app.css documents the reasoning. */
    padding-left: var(--grid-pad-left);
    padding-right: 4px;
    display: flex;
    align-items: center;
    color: var(--algo-slate);
  }

  /* Whisper vertical hairline (2026-09 UI-polish parity fix) — matches
     the ag-Grid SSOT (`app.css` `.ag-theme-algo .ag-cell`, same
     rgba(126,151,184,0.10) via the shared `--sep-color` token, NOT a
     new literal). This is a hand-rolled grid (CandidateLegRow renders
     both the Legs AND Exp-close tabs, toggled via `legsTab`), so it
     never inherited the ag-Grid rule automatically — a structural gap,
     not a broken override.
     Exclusions — cells whose OWN right edge is already decorated by a
     different mechanism (adding this border too would double that
     line), or the true last column:
       - `.cand-state-cell` (checkbox/state track) and `.cand-sym-acct`
         (symbol cell — already carries its own 0.40-alpha edge + the
         long/short direction bar) already have their own distinct
         visual language per the operator's exclusion list.
       - `.cand-chg-sep`: its OWN right edge (the boundary going into
         Lots) is already decorated via `inset -1px 0 0 0` box-shadow
         (verified empirically — an inset box-shadow with a NEGATIVE
         x-offset paints the cell's RIGHT edge, same as `.cand-sym-acct`
         above) — adding a border-right here too would double that line.
         The LTP cell immediately before it (`.leg-ltp`) has no such
         decoration on its own right edge, so it DOES get this divider.
       - `:last-child` (EV, the true last column) stays undecorated,
         matching ag-Grid's `.ag-column-last` exclusion.
       - `.cand-acct-cell` (Account, 2026-11-28): the pinned-column
         off-white divider (above) already decorates its own right edge —
         this generic slate divider would double that line.
     The Legs/Exp-close TOTAL row is rendered separately in
     `+page.svelte` (`.cand-row.cand-row-total`, a different component's
     scoped styles) so this rule structurally cannot reach it — same
     "TOTAL row stays a distinct stratum" outcome as ag-Grid's own
     `.ag-row.totals-row` border-right:0, without needing a duplicate
     override here. */
  .cand-row > span:not(.cand-pin-cb):not(.cand-state-cell):not(.cand-sym-acct):not(.cand-chg-sep):not(.cand-acct-cell):not(:last-child) {
    border-right: 1px solid var(--sep-color);
  }

  /* Numeric column cells — right-aligned + truncation. */
  .cand-row > .num {
    text-align: right;
    justify-content: flex-end;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  /* Qty cell with a pending-fill split (e.g. "3 + 2") — both chips are
     inline-flex children of the ONE .num span so the row never emits a
     second direct child for the Qty subgrid track. */
  .cand-qty-split {
    display: inline-flex;
    gap: 3px;
  }

  /* ── Closed positions ──────────────────────────────────────────────── */
  /* Closed positions (qty=0) — sorted to end of list, kept
     visible for context. Dim them so live rows pop, and disable
     the click-to-close affordance (no exposure to close).
     2026-12-01 fix (operator: "even for closed positions, I should be
     able to deselect them to understand the impact on payoff... the
     selection checkbox [looks] disabled for closed positions") — the
     checkbox was never actually `disabled` (no such attribute exists on
     it), but `opacity` on a parent composites with every descendant, so
     a child's own `opacity: 1` can never undo it. Dimming the WHOLE row
     made its checkbox look exactly like this codebase's own "disabled
     affordance" convention (reduced opacity + default cursor, see
     +page.svelte's `.cand-hdr-disabled`) even while fully checked and
     functional — unlike an unchecked OPEN leg, a closed leg never got to look
     "undimmed" in the first place. The dim now targets every direct-
     child cell EXCEPT the checkbox column, so the checkbox always reads
     as a live, toggleable control — unchecking a closed leg already
     drops its realised P&L from the payoff-curve offset
     (`_expiryPnlOffset`) and every TOTAL-row aggregate gated on
     `_isLegEnabled` (+page.svelte), this fix only corrects the visual. */
  .cand-row.cand-closed {
    cursor: default;
  }
  /* 2026-12-01 fix (regression from the checkbox-affordance fix above) —
     this selector used to dim EVERY direct child except the checkbox,
     which includes the three other STICKY PINNED cells (pos-state /
     symbol+account / account — the same four-class exclusion list
     `.cand-row > span:not(...)` already uses a few rules above, for the
     identical reason). Those cells paint an opaque composited background
     (`grid-pin-bg` / `.cand-sym-acct`'s own three-layer composite, see
     each cell's own comment) specifically so a scrolled numeric cell
     never shows through underneath them — `opacity: 0.45` on a pinned
     cell makes ITS OWN composited background 45% see-through too,
     reopening that exact bleed-through bug on every closed row. Excluding
     the three pinned cells here (alongside the checkbox) keeps the
     dimmed-row visual cue entirely on the non-pinned numeric cells, which
     is already clearly visible on its own; a closed row's pinned cells
     now stay exactly as opaque as an open row's. */
  .cand-row.cand-closed > :not(.cand-pin-cb):not(.cand-state-cell):not(.cand-sym-acct):not(.cand-acct-cell) {
    opacity: 0.45;
  }
  /* 2026-11-29 audit finding #5 — this state's own real background
     (`transparent`, same as the unhovered default) must still set
     `--row-bg` explicitly: without it, this selector's hover tint
     would silently drop OUT of the pinned cells' own --row-bg-driven
     composite (grid-pin-bg), instead showing plain navy regardless of
     this row's real (transparent) tint. Harmless here in PRACTICE
     since transparent is also the fallback default, but explicit per
     the same rule every other row-state selector in this file follows. */
  .cand-row.cand-closed:hover { background: transparent; --row-bg: transparent; }

  /* ── Direction cue — long/short ───────────────────────────────────── */
  /* Long / short direction cue — encoded solely via the
     .cand-sym-acct::after right-border (green/red 2px). No row
     background-color or inset bars so the band-tint (expiry-band-*)
     and account tint on the symbol cell are the only background
     layers on the row. Hover falls through to the neutral .cand-row:hover.
     No background-color set so row-tint-odd alternating stripe shows through. */
  .cand-row-long:hover  { background: rgba(34,211,238,0.05); }
  .cand-row-short:hover { background: rgba(34,211,238,0.05); }

  /* ── Equity row tint ──────────────────────────────────────────────── */
  /* Soft sky tint on the whole eq row so it reads as a different
     layer from the option/futures legs without competing with the
     pos-long/pos-short direction tints. */
  .cand-row.cand-eq {
    /* 2026-11-29 audit finding #6 (rewrite — finding #5 added --row-bg
       here but left the bug this comment describes): `.cand-row.cand-eq`
       and `:global(.cand-row.row-tint-odd/-even)` (+page.svelte) are
       BOTH specificity 0-3-0 (two classes + this component's own
       Svelte scope hash vs. three classes/pseudo-arguments, global so
       no hash) — a genuine tie, so which one wins was decided by
       stylesheet LOAD ORDER, not intent. The flat `!important` on
       `background` alone made THAT property win deterministically
       regardless of the tie, but `--row-bg` had no `!important`, so
       it could still lose to the zebra rule on an odd/even row —
       exactly the bug `derivatives_pinned_column_opacity_audit.spec.js`
       (Fix 5's own live test) found by applying `.cand-eq` without
       first stripping the zebra class. Fixed by moving to the SAME
       two-layer gradient-plus-opaque-floor composite every other
       row/cell-level rule in this file already uses (`.cand-headrow`,
       `.cand-row-total`, the zebra rule itself) instead of a flat
       single-layer color, and marking BOTH declarations `!important`
       so an eq row's own tint always wins the tie, deterministically,
       never by load order. */
    background:
      linear-gradient(rgba(56, 189, 248, 0.05), rgba(56, 189, 248, 0.05)),
      var(--grid-pin-bg-base, #1d2a44) !important;
    --row-bg: rgba(56, 189, 248, 0.05) !important;
  }

  /* ── Draft rows ───────────────────────────────────────────────────── */
  /* Draft rows — distinct from live / sim positions: dashed
     magenta inset bar on the LEFT only (not both edges like
     long/short), faint magenta-tinted background, and a slim
     row-level dashed left border so even a flat-zero draft
     reads as "this isn't a real position". Magenta matches the
     `leg-source-draft` text colour `#f0abfc` used on the leg
     panel + the draft input rows above. */
  /* 2026-11-29 audit finding #6 — `.cand-row.cand-draft` (3 selector
     tokens incl. this component's Svelte scope hash = specificity
     0-3-0) TIES with `:global(.cand-row.row-tint-odd/-even)`
     (+page.svelte; also 0-3-0 — 3 tokens, but no hash since it's
     `:global`). A tie means whichever stylesheet happens to load
     later wins, which is load-order-dependent, not a real decision —
     on one order the draft tint is erased by the zebra stripe, on the
     other the zebra floor is lost under the draft tint. Every selector
     below repeats `.cand-row` once more (`.cand-row.cand-row.cand-draft`
     matches the IDENTICAL set of elements as `.cand-row.cand-draft` —
     a repeated class token changes nothing about which elements match,
     only the specificity count) to deliberately outrank the zebra
     rule's 0-3-0 with 0-4-0, so the draft tint always wins,
     independent of load order. */
  .cand-row.cand-row.cand-draft {
    background-color: rgba(240,171,252,0.06);
    box-shadow: inset 2px 0 0 rgba(240,171,252,0.85);
    /* Override the long/short tint so the draft cue wins.
       2026-11-29 audit finding #5 — `--row-bg` added so this row's
       pinned cells (checkbox/St/Symbol/Account) show the magenta draft
       tint too, instead of falling back to plain navy. */
    --row-bg: rgba(240,171,252,0.06);
  }
  .cand-row.cand-row.cand-draft.cand-row-long,
  .cand-row.cand-row.cand-draft.cand-row-short {
    background-color: rgba(240,171,252,0.06);
    box-shadow: inset 2px 0 0 rgba(240,171,252,0.85);
    --row-bg: rgba(240,171,252,0.06);
  }
  .cand-row.cand-row.cand-draft:hover {
    background-color: rgba(240,171,252,0.14);
    --row-bg: rgba(240,171,252,0.14);
  }
  /* Selected-for-clear state (2026-10 round 2, long-press/right-click) —
     stronger tint/border on top of the base .cand-draft treatment above.
     Mirrors MarketPulse's `.draft-row-selected`. Replaces the removed
     `.cand-draft-select` checkbox's visual role. */
  .cand-row.cand-row.cand-draft.cand-draft-selected {
    background-color: rgba(240,171,252,0.20);
    box-shadow: inset 3px 0 0 #f0abfc;
    --row-bg: rgba(240,171,252,0.20);
  }
  .cand-row.cand-row.cand-draft.cand-draft-selected:hover {
    background-color: rgba(240,171,252,0.26);
    --row-bg: rgba(240,171,252,0.26);
  }

  /* ── Disabled (unchecked) rows ────────────────────────────────────── */
  .cand-disabled {
    opacity: 0.45;
  }
  .cand-disabled:hover {
    background: rgba(248,113,113,0.05);
    /* 2026-11-29 audit finding #5 — same --row-bg fix as the other
       row states in this file. */
    --row-bg: rgba(248,113,113,0.05);
  }

  /* ── Checkbox ─────────────────────────────────────────────────────── */
  .cand-row input[type="checkbox"] {
    accent-color: var(--c-action);
    width: 0.9rem;
    height: 0.9rem;
    cursor: pointer;
    margin: 0;
    /* Centering (2026-10, SUPERSEDED mechanism 2026-11-29) — this
       checkbox used to be a direct grid/subgrid item of `.cand-row`
       (a bare replaced <input>, which CSS Grid's `stretch` doesn't
       apply to, so it needed its own `align-self`/`justify-self:
       center` to avoid sitting pinned to the row's top-start corner).
       2026-11-29 pinned-column fix wrapped it in `.cand-pin-cb`
       (`display: flex; align-items: center; justify-content: center;`,
       see that selector above) so the INPUT is now a flex child, not a
       grid item — `align-self`/`justify-self` would be dead weight
       here (the former redundant with the parent's own
       `align-items: center`, the latter not even a flexbox property),
       so both are removed; the flex parent now owns centering on both
       axes. */
  }

  /* ── Symbol cell ──────────────────────────────────────────────────── */
  /* Symbol-cell treatment ported from the Pulse Positions grid so the
     two surfaces look identical at a glance. ONE vertical right border
     per symbol cell encoding TODAY's P&L direction (day-pnl mini-bar).
     `--acct-color` (A2, 2026-09 audit — renamed from `--cand-acct-color`
     to the one shared name every account-identity surface now uses) is
     set per-row via inline style from the account's colour (acctColor
     from $lib/account). A dedicated Account cell (`.cand-acct-cell`,
     2026-11-28) now sits immediately to the right of this one — this
     cell's own tint is kept regardless, since it's a glanceable colour
     cue (and the pinned-column divider effectively needs it to stay
     opaque); the Account cell carries the plain-text account code. NOTE:
     the long/short direction tint immediately below OVERRIDES this
     identity tint when the row has a position — an existing, documented
     exception to "state colour never overrides the identity channel";
     flagged for the operator, not changed here. */
  .cand-sym {
    display: inline-flex;
    align-items: center;
    gap: 0.4rem;
    border-bottom: 1px solid rgba(126,151,184,0.25);
  }
  .cand-sym-acct {
    /* `position: sticky` comes from the `grid-pin-sticky` markup class
       (app.css) now, not a bespoke rule here — it establishes the
       positioned ancestor the `::after` direction-bar pseudo-element
       below anchors to, identically to a local `position: relative`. */
    --pin-left: var(--pin-left-symbol, 28px);
    /* ROUND 1 correction (2026-11-28, operator bug report) — `color-mix(
       in srgb, X 14%, transparent)` does NOT produce an opaque tint at
       14% of X's hue; mixing with the literal keyword `transparent`
       interpolates the ALPHA channel too, so the result itself was only
       ~14% opaque. That was invisible before this cell was sticky —
       nothing ever scrolled underneath it — but once pinned, scrolled
       numeric-cell text showed through, confirmed in a static frame
       (not an active-scroll-only artifact; see `.cand-pin-cb`'s own
       comment above for the retracted z-index/isolation story).
       ROUND 2 correction, same day (operator follow-up) — the round-1
       fix mixed the identity tint against OPAQUE NAVY directly, which
       fixed the opacity but discarded the row's own real background
       (stripe/hover/band) entirely, replacing it with flat navy
       regardless of row state — the SAME class of bug as the header/
       TOTAL row cells (see `.cand-pin-cb`'s own comment). Now a proper
       THREE-layer composite: this cell's own identity tint (top, still
       semi-transparent — it's meant to show whatever's beneath it
       through, which is now `--row-bg`, not nothing), the row's own
       `--row-bg` (middle), and the opaque navy floor (bottom, always
       wins where the two tints above don't fully cover it). */
    background:
      linear-gradient(color-mix(in srgb, var(--acct-color, transparent) 14%, transparent),
                       color-mix(in srgb, var(--acct-color, transparent) 14%, transparent)),
      linear-gradient(var(--row-bg, transparent), var(--row-bg, transparent)),
      var(--grid-pin-bg-base, #1d2a44);
  }
  /* Same three-layer composite for the row-state overrides below — each
     is a semi-transparent identity tint (10-12% alpha) that must show
     the row's own `--row-bg` through it, not replace it with flat navy;
     only the OPAQUE FLOOR (bottom layer) is non-negotiable. 2026-11-29
     audit finding #4 — the floor is now the shared `--grid-pin-bg-base`
     token (app.css), not a hardcoded literal duplicated four times in
     this one file alone. */
  .cand-row.cand-row-long  .cand-sym-acct {
    background:
      linear-gradient(rgba(74, 222, 128, 0.10), rgba(74, 222, 128, 0.10)),
      linear-gradient(var(--row-bg, transparent), var(--row-bg, transparent)),
      var(--grid-pin-bg-base, #1d2a44) !important;
  }
  .cand-row.cand-row-short .cand-sym-acct {
    background:
      linear-gradient(rgba(248, 113, 113, 0.10), rgba(248, 113, 113, 0.10)),
      linear-gradient(var(--row-bg, transparent), var(--row-bg, transparent)),
      var(--grid-pin-bg-base, #1d2a44) !important;
  }
  .cand-row.expiry-band-close .cand-sym-acct {
    background:
      linear-gradient(rgba(251, 191, 36, 0.12), rgba(251, 191, 36, 0.12)),
      linear-gradient(var(--row-bg, transparent), var(--row-bg, transparent)),
      var(--grid-pin-bg-base, #1d2a44) !important;
  }
  /* CE / PE text tint on the symbol main (Sensibull / Streak convention). */
  :global(.cand-sym .sym-main)        { color: var(--algo-slate); font-weight: 500; }
  :global(.cand-sym .sym-main.sym-ce) { color: var(--c-long); }
  :global(.cand-sym .sym-main.sym-pe) { color: var(--c-short); }
  /* Always-visible grey separator on symbol cell right edge — marks the
     boundary before the LTP/chg% market-data block, matching other grids. */
  .cand-sym-acct { box-shadow: inset -1px 0 0 0 rgba(126,151,184,0.40); }
  /* SINGLE vertical right border on the symbol cell, encoding
     POSITION DIRECTION (long vs short). 2 px wide, flush against the
     right edge. Green when qty > 0 (long), red when qty < 0 (short),
     NO border when qty = 0 (flat). */
  .cand-row.cand-row-long  .cand-sym-acct::after,
  .cand-row.cand-row-short .cand-sym-acct::after {
    content: '';
    position: absolute;
    right: 0;
    top: 0;
    bottom: 0;
    width: 2px;
    pointer-events: none;
  }
  .cand-row.cand-row-long  .cand-sym-acct::after { background: rgba(74, 222, 128, 0.85); }
  .cand-row.cand-row-short .cand-sym-acct::after { background: rgba(248, 113, 113, 0.85); }

  /* ── Draft × button ───────────────────────────────────────────────── */
  /* Draft × — sits inline with the symbol, lets operator discard
     a draft without going through the OrderTicket modal. Magenta
     to match the draft row identity. */
  .cand-draft-x {
    flex: 0 0 auto;
    width: 1.1rem;
    height: 1.1rem;
    padding: 0;
    border-radius: 2px;
    border: 1px solid rgba(240,171,252,0.45);
    background: rgba(240,171,252,0.10);
    color: #f0abfc;
    font-family: monospace;
    font-size: var(--fs-xl);
    font-weight: 700;
    line-height: 1;
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    justify-content: center;
  }
  .cand-draft-x:hover {
    background: rgba(240,171,252,0.22);
    border-color: rgba(240,171,252,0.75);
    color: #fff;
  }

  /* ── P&L cell ─────────────────────────────────────────────────────── */
  /* P&L cell — same green/red scheme as /dashboard's pnl-gain /
     pnl-loss classes. Subtle background tint for a glanceable
     "win or lose?" cue at row-scan speed; bold weight so the
     numbers pop alongside the otherwise-muted row content. */
  .cand-pnl {
    border-radius: 2px;
    padding: 0 0.25rem;
    font-weight: 700;
  }
  /* Background tint removed — P&L sign is conveyed by cell-pos/cell-neg
     text colour alone; background tints added visual noise at row density. */

  /* ── Split-row tags ───────────────────────────────────────────────── */
  /* Split-row tags — small chip beside the symbol, indicates whether
     this row is the closed half or the open half of a close-and-
     reopen sequence today. */
  .cand-split-tag {
    display: inline-block;
    margin-left: 0.35rem;
    padding: 0 0.3rem;
    font-size: var(--fs-2xs);
    font-weight: 800;
    letter-spacing: 0.06em;
    border-radius: 2px;
    font-family: var(--font-numeric);
    vertical-align: middle;
  }
  .cand-split-closed {
    color: var(--c-short);
    background: var(--algo-red-bg);
    border: 1px solid rgba(248, 113, 113, 0.45);
  }
  .cand-split-open {
    color: var(--c-long);
    background: var(--algo-green-bg);
    border: 1px solid rgba(74, 222, 128, 0.45);
  }
  /* Provisional (~) and draft-store (D) chips — amber palette signals
     "non-confirmed / awaiting settlement". Both chips use the same
     colour family so the operator reads them as a single "pending" tier.
     Monospace font and fixed-width padding keep the character centred. */
  .cand-provisional-tag {
    color: var(--c-action);
    background: var(--algo-amber-bg);
    border: 1px solid var(--algo-amber-border);
    font-family: var(--font-numeric);
    letter-spacing: 0;
  }
  .cand-draftstore-tag {
    color: var(--c-action);
    background: var(--algo-amber-bg);
    border: 1px solid var(--algo-amber-border);
    font-family: var(--font-numeric);
    letter-spacing: 0;
  }
  /* Equity-leg tag — sky-blue family, distinct from the green/red
     split tags so the operator can scan the panel and instantly tell
     "this row is the stock layer behind my option strategy". */
  .cand-eq-tag {
    color: #38bdf8;
    background: rgba(56, 189, 248, 0.18);
    border: 1px solid rgba(56, 189, 248, 0.45);
  }
  /* Proxy-hedge chip — magenta tint distinguishes a proxy leg (GOLDBEES
     hedging GOLD, NIFTYBEES hedging NIFTY etc.) from a direct STOCK leg. */
  .cand-proxy-tag {
    color: #c084fc;
    background: rgba(192, 132, 252, 0.16);
    border: 1px solid rgba(192, 132, 252, 0.45);
  }
  /* Sprint D — stale β surfaces in two intensities. `staleish` (2-7d
     since last regression) is amber: operator should be aware but
     the β is probably still useful. `stale` (> 7d or last attempt
     errored) is red: the freshness window expired. */
  .cand-proxy-tag.cand-proxy-staleish {
    color: var(--c-action);
    background: var(--algo-amber-bg);
    border-color: var(--algo-amber-border);
  }
  .cand-proxy-tag.cand-proxy-stale {
    color: var(--c-short);
    background: rgba(248, 113, 113, 0.16);
    border-color: var(--algo-red-border);
  }

  /* ── Expiry tab — three-band row tints ───────────────────────────── */
  /* Band semantics:
       close  → amber accent — operator action required
       netted → slate/cool — broker settles, no action needed
       otm    → faded/muted — expires worthless, monitor only
     Legacy cand-row-equity-close / cand-row-commodity-close are kept
     so the existing _expiryStatus-based class assignments still work;
     the new band classes are the canonical path going forward. */
  .cand-row.expiry-band-close {
    background-color: var(--algo-amber-bg-soft);
    --row-bg: var(--algo-amber-bg-soft);
    box-shadow: inset 2px 0 0 rgba(251, 191, 36, 0.65);
  }
  .cand-row.expiry-band-netted {
    /* No background-color: let row-tint-odd alternating stripe show through. */
    box-shadow: inset 2px 0 0 var(--algo-muted-border);
  }
  /* Per-pair tint — each pair of opposite positions inside the
     NETTED band gets one of 5 alternating LEFT inset bars so the
     operator can visually map "this row cancels that one".
     No background-color set: row-tint-odd stripe shows on alternating rows.
     Bar alpha raised to 0.75 so the colour cue is legible without
     a background fill. */
  .cand-row.expiry-band-netted[data-pair-tint="0"] {
    box-shadow: inset 2px 0 0 rgba(125, 211, 252, 0.75);  /* sky */
  }
  .cand-row.expiry-band-netted[data-pair-tint="1"] {
    box-shadow: inset 2px 0 0 rgba(168, 85, 247, 0.75);   /* violet */
  }
  .cand-row.expiry-band-netted[data-pair-tint="2"] {
    box-shadow: inset 2px 0 0 rgba(45, 212, 191, 0.75);   /* teal */
  }
  .cand-row.expiry-band-netted[data-pair-tint="3"] {
    box-shadow: inset 2px 0 0 rgba(244, 114, 182, 0.75);  /* pink */
  }
  .cand-row.expiry-band-netted[data-pair-tint="4"] {
    box-shadow: inset 2px 0 0 rgba(132, 204, 22, 0.75);   /* lime */
  }
  .cand-row.expiry-band-otm {
    /* No background-color: let row-tint-odd alternating stripe show through. */
    box-shadow: none;
    opacity: 0.55;
  }
  /* In the Exp Close tab direction is already communicated by the
     cand-sym-acct::after right-border on the symbol cell. Strip the
     double-side (left+right) inset bars from cand-row-long/short so
     they don't stack on top of band tints and create clutter.
     Combined selectors (3 classes) outrank cand-row-long/short alone,
     so no !important needed. Band background wins; box-shadow reduces
     to single-left (inherited from band rule). */
  .cand-row.expiry-band-close.cand-row-long,
  .cand-row.expiry-band-close.cand-row-short {
    background-color: var(--algo-amber-bg-soft);
    --row-bg: var(--algo-amber-bg-soft);
    box-shadow: inset 2px 0 0 rgba(251, 191, 36, 0.65);
  }
  .cand-row.expiry-band-netted.cand-row-long,
  .cand-row.expiry-band-netted.cand-row-short {
    /* No background-color: let row-tint-odd show through on alternating rows. */
    box-shadow: inset 2px 0 0 var(--algo-muted-border);
  }
  .cand-row.expiry-band-otm.cand-row-long,
  .cand-row.expiry-band-otm.cand-row-short {
    /* No background-color: let row-tint-odd show through on alternating rows. */
    box-shadow: none;
  }
  .cand-row.expiry-band-close.cand-row-long:hover,
  .cand-row.expiry-band-close.cand-row-short:hover {
    background-color: var(--algo-amber-bg-soft);
    --row-bg: var(--algo-amber-bg-soft);
  }
  .cand-row.expiry-band-netted.cand-row-long:hover,
  .cand-row.expiry-band-netted.cand-row-short:hover {
    background-color: rgba(34,211,238,0.05);
  }
  /* Legacy band aliases — keep while _expiryStatus still references them.
     Background stripped so they no longer override expiry-band-close amber;
     box-shadow kept as a minimal fallback cue in the (unlikely) case the
     band class is absent. In practice every equity-close / commodity-close
     row in the Exp Close tab also carries expiry-band-close which owns the
     amber-soft background and amber left bar. */
  .cand-row.cand-row-equity-close {
    background-color: transparent;
    box-shadow: inset 2px 0 0 rgba(248, 113, 113, 0.50);
  }
  .cand-row.cand-row-commodity-close {
    background-color: transparent;
    box-shadow: inset 2px 0 0 rgba(251, 191, 36, 0.50);
  }

  /* ── Expiry band section header ───────────────────────────────────── */
  /* Band section header — full-width row containing the section
     identity pill + a muted hint to the right. The pill itself
     does the heavy visual work; the row chrome stays minimal. */
  .expiry-band-header {
    grid-column: 1 / -1;
    display: flex;
    align-items: center;
    gap: 0.55rem;
    padding: 0.55rem 0.45rem 0.4rem;
    margin-top: 0.6rem;
    /* A3 (2026-09 audit) — stale rgba(200,216,240,α); alpha preserved. */
    border-bottom: 1px solid color-mix(in srgb, var(--algo-slate) 8%, transparent);
    /* Opaque background floor (2026-11-29 audit fix #9) — this header
       had no background of its own at all, so after the `0aceb8185`
       fix gave every `.cand-row` sibling an opaque flat `#1d2a44`
       floor, this row alone kept showing `.cand-scroll`/`.opt-legs-
       card`'s ambient top-to-bottom gradient behind it instead —
       visually inconsistent with the rows immediately above/below it.
       Full-width, not sticky — unlike the pill above, the plain flat
       colour here is identical everywhere along this row, so it needs
       no --row-bg/grid-pin-bg composite of its own. */
    background: var(--grid-pin-bg-base, #1d2a44);
  }
  .expiry-band-header:first-of-type,
  .expiry-band-header-close:first-child {
    margin-top: 0;
  }
  /* Section pill — colored background + border + leading dot glyph
     + label + count badge, all as a single inline-flex chunk so
     the section identity reads at a glance. Each band gets its
     own palette via the modifier rules below. */
  .expiry-band-pill {
    display: inline-flex;
    align-items: center;
    gap: 0.4rem;
    padding: 0.32rem 0.7rem 0.32rem 0.55rem;
    border-radius: 9999px;
    font-family: var(--font-numeric);
    line-height: 1;
    border: 1px solid transparent;
  }
  .expiry-band-dot {
    font-size: var(--fs-lg);
    line-height: 1;
    flex-shrink: 0;
  }
  .expiry-band-label {
    /* 2026-10-17 — now a <button> (click-to-show-meaning tooltip,
       operator: "the labels netted, to be closed text to act as
       tooltips") — button-reset so it still reads as plain pill text,
       not a generic form control. */
    background: transparent;
    border: none;
    padding: 0;
    margin: 0;
    font: inherit;
    color: inherit;
    cursor: pointer;
    font-size: var(--fs-sm);
    font-weight: 800;
    letter-spacing: 0.12em;
    text-transform: uppercase;
  }
  .expiry-band-label:hover,
  .expiry-band-label:focus-visible {
    text-decoration: underline;
  }
  .expiry-band-count {
    font-family: var(--font-numeric);
    font-size: var(--fs-xs);
    font-weight: 700;
    padding: 0.12rem 0.45rem;
    border-radius: 9999px;
    line-height: 1;
    font-variant-numeric: tabular-nums;
  }
  .expiry-band-hint {
    font-size: var(--fs-xs);
    opacity: 0.55;
    font-style: italic;
    color: var(--c-muted);
  }
  /* TO CLOSE — amber pill, glowing. Highest-attention band:
     these positions need broker action before expiry. */
  .expiry-band-header-close .expiry-band-pill {
    background: var(--algo-amber-bg-strong);
    border-color: var(--algo-amber-border);
    color: var(--c-action);
    box-shadow: 0 0 6px var(--algo-amber-border-soft);
  }
  .expiry-band-header-close .expiry-band-count {
    background: var(--algo-amber-border-soft);
    color: #fed7aa;
    border: 1px solid var(--algo-amber-border);
  }
  /* NETTED — slate pill, balanced. Mid-attention band: positions
     cancel each other at settlement, operator should see the pair
     structure but no action needed. */
  .expiry-band-header-netted .expiry-band-pill {
    background: rgba(126, 151, 184, 0.18);
    border-color: rgba(126, 151, 184, 0.42);
    color: var(--algo-slate);
  }
  .expiry-band-header-netted .expiry-band-count {
    background: rgba(126, 151, 184, 0.30);
    color: var(--algo-slate);
    border: 1px solid rgba(126, 151, 184, 0.45);
  }
  /* OUT OF THE MONEY — muted pill, lowest visual weight.
     Traceability only; these expire worthless. */
  .expiry-band-header-otm .expiry-band-pill {
    background: rgba(126, 151, 184, 0.10);
    border-color: rgba(126, 151, 184, 0.28);
    color: var(--c-muted);
  }
  .expiry-band-header-otm .expiry-band-count {
    background: rgba(126, 151, 184, 0.22);
    color: var(--c-muted);
    border: 1px solid rgba(126, 151, 184, 0.35);
  }

  /* ── Expiry ID chip (inside symbol cell) ─────────────────────────── */
  /* Tag chip inside the symbol cell — #N1 / #C1. */
  .expiry-id-chip {
    /* 2026-10-17 — now a <button> (click-to-show-meaning tooltip,
       operator: "making c1, c2 labels info tips like p1, p2, etc.") —
       box-model unchanged; only the default button chrome is reset. */
    display: inline-flex;
    align-items: center;
    padding: 0.05rem 0.3rem;
    margin-left: 0.25rem;
    margin-top: 0; margin-right: 0; margin-bottom: 0;
    border-radius: 3px;
    font-family: var(--font-numeric);
    font-size: var(--fs-xs);
    font-weight: 700;
    letter-spacing: 0.05em;
    line-height: 1;
    vertical-align: middle;
    cursor: pointer;
  }
  .expiry-id-chip:hover,
  .expiry-id-chip:focus-visible {
    filter: brightness(1.25);
  }
  .expiry-id-close {
    background: var(--algo-amber-bg-strong);
    color: var(--c-action);
    border: 1px solid var(--algo-amber-border-soft);
  }
  .expiry-id-netted {
    background: rgba(126, 151, 184, 0.15);
    color: var(--algo-dim);
    border: 1px solid rgba(126, 151, 184, 0.3);
  }
  .cand-chg-sep {
    box-shadow: inset -1px 0 0 0 rgba(126,151,184,0.40);
  }
</style>
