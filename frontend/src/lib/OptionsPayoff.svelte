<script>
  // Payoff diagram for a single-leg option position.
  //
  // X-axis: underlying spot, ranging ±span_pct around current spot.
  // Y-axis: position P&L in rupees (already net of entry cost).
  // Two curves:
  //   - Today's value (BS @ current DTE/IV) — amber, what the position
  //     would be worth if the underlying moves NOW.
  //   - Expiry value (intrinsic only) — sky-blue dashed, what it'd be
  //     worth at settlement.
  // Three spot×curve darts: amber (today, theoretical), sky (expiry,
  // theoretical), and violet (real, broker-reported Day P&L — `dayPnl`).
  // Markers: current spot (cyan), strike (white), breakeven (amber).
  // Profit zone shaded green, loss zone shaded red.

  /** @type {{
   *   payoff: Array<{spot:number,today_value:number,expiry_value:number}>,
   *   spot:         number,
   *   breakeven?:   number,
   *   breakevens?:  number[],
   *   intermediateCurves?: Array<{label:string,elapsed_pct:number,days_left:number,values:number[]}>,
   *   height?:      number,
   *   currentPnl?:  number|null,
   *   spanSigmas?:  number,
   *   spanPct?:     number,
   *   dte?:         number|null,
   *   ivProxy?:     number|null,
   *   legCount?:    number|null,
   *   realizedPnl?: number,
   *   expiryPnlOffset?: number,
   *   dayPnl?:      number|null,
   *   dayPnlPct?:   number|null,
   *   onRefresh?:   (() => void) | null,
   *   loading?:     boolean,
   *   prevClose?:   number|null,
   *   multiExpiry?: boolean,
   *   legSymbols?:  string[],
   *   spotAnchor?:  {contract:string, source:string, expiryISO?:string} | null,
   *   includeHoldings?: boolean | null,
   *   onToggleHoldings?: (() => void) | null,
   *   netCost?:     number|null,
   *   legSignature?: string,
   *   expPnlCostBasis?: number|null,
   * }} */
  let {
    payoff = [],
    spot,
    breakeven  = undefined,
    breakevens = /** @type {number[]|undefined} */ (undefined),
    // Time-slice curves between Today and Expiry. Each entry's
    // `values` is parallel-indexed to `payoff` (same spot grid).
    // Empty array → no slices (default; legacy single-leg mode
    // and any caller that doesn't opt-in via `time_slices` keeps
    // the original two-curve chart).
    intermediateCurves = /** @type {Array<{label:string,elapsed_pct:number,days_left:number,values:number[]}>} */ ([]),
    height     = 280,
    currentPnl = null,
    spanSigmas = 0,
    spanPct    = 0,
    dte        = /** @type {number|null|undefined} */ (null),
    ivProxy    = /** @type {number|null|undefined} */ (null),
    legCount   = /** @type {number|null|undefined} */ (null),
    // Realised P&L from positions closed today (qty=0). Surfaced as
    // REAL + TOTAL rows in the stat overlay so the chart's day-P&L
    // reconciles with the dashboard's per-underlying P&L:
    //   TDAY (open-leg theoretical) + REAL (closed-leg realised)
    //   ≈ dashboard ₹ for this underlying
    // 0 (default) → REAL + TOTAL rows hide; chart reads as before.
    realizedPnl = 0,
    // Realised P&L offset applied only to the expiry curve — locked-in
    // gains from partially/fully closed F&O legs. Unlike `realizedPnl`
    // (which is the full BS-vs-broker MTM drift used for the today
    // curve), this carries only the closed-leg component so the expiry
    // curve shifts by exactly the realised gain without incorporating
    // any mark-to-market noise that has no meaning at settlement.
    expiryPnlOffset = /** @type {number} */ (0),
    // Sum of baseDayPnlForPosition (the baseline-diff Day P&L formula:
    // current_total_profit − prev_settlement_pnl) for the enabled
    // candidates — purely poll-driven (§1 redesign), no live-tick delta
    // term. Rendered as the DAY row in the stat overlay so the operator
    // can compare it against the PositionStrip's P∆ chip. Subset
    // relationship: when the basket covers EVERY open position in the
    // operator's book, DAY equals P∆ exactly. null / 0 → DAY row hides.
    dayPnl = /** @type {number|null} */ (null),
    // % companion to `dayPnl` — Σ day P&L ÷ Σ previous-market-value over
    // the same enabled-leg basket, via the shared `dayChangePct()`
    // formula (nav.js) every other Day P&L % in the app already uses.
    // Computed by the caller (not here) because the per-leg previous
    // market value lives on the raw candidate rows the caller already
    // iterates to build `dayPnl` — see +page.svelte's
    // `candidatesDayPnlPct`. null → the gold Day P&L decoration below
    // renders ₹ only, no fabricated 0%.
    dayPnlPct = /** @type {number|null} */ (null),
    // Cost-basis denominator for the Exp P&L pill's % companion
    // (2026-11-28, operator: both bottom-of-spot-line pills must show
    // a percentage, not just the ₹ amount). Σ |avg_cost × qty| over the
    // same enabled-leg basket `dayPnl`/`dayPnlPct` use — computed by
    // the caller (+page.svelte's `candidatesExpCostBasis`) because the
    // per-leg avg_cost/qty live on the raw candidate rows the caller
    // already iterates, same reasoning as `dayPnlPct` above. This is
    // ONLY the denominator, never a second Exp P&L ₹ figure — the
    // ratio is computed below from `curveAtSpot.expiry_value`, the
    // SAME single-sourced value the pill's ₹ text and the expiry dart
    // already read (C1 invariant). null → the Exp P&L pill renders ₹
    // only, no fabricated 0%.
    expPnlCostBasis = /** @type {number|null} */ (null),
    onRefresh  = /** @type {(() => void) | null} */ (null),
    loading    = false,
    prevClose  = /** @type {number|null|undefined} */ (null),
    multiExpiry = false,
    legSymbols = /** @type {string[]} */ ([]),
    // When the spot comes from a front-month MCX futures contract
    // rather than an index tick, this carries the contract symbol
    // and its expiry so the chip + roll warning can render.
    spotAnchor = /** @type {{contract:string, source:string, expiryISO?:string} | null} */ (null),
    // Optional Holdings toggle — renders a switch-style icon at the
    // right end of the chart legend when the caller wires both props.
    // Lets the operator flip whether equity-holding legs contribute
    // to the payoff curve + Greeks + Legs panel without leaving the
    // chart's eye-line. Omit both to hide the toggle entirely
    // (default — preserves the original legend layout for callers
    // that don't expose holdings).
    includeHoldings = /** @type {boolean | null} */ (null),
    onToggleHoldings = /** @type {(() => void) | null} */ (null),
    // Net strategy cost (total premium paid/received across all option legs).
    // Positive = net debit (operator paid premium); negative = net credit
    // (operator received premium). Rendered as a single horizontal dashed
    // amber annotation line at the cost level so the operator can read the
    // breakeven profile without looking at the Greeks overlay. null/0 = hide.
    netCost = /** @type {number|null} */ (null),
    // Leg-composition identity (B1 fix) — a stable string that changes
    // ONLY when the operator genuinely changes the basket (add/remove/
    // qty-change a leg, switch underlying, flip holdings/draft toggle),
    // NOT when a routine refetch reassigns `payoff` to a new array with
    // identical content. Drives the full-chart cyan pulse (only fires on
    // a real signature change) instead of firing on every payoff-prop
    // identity change. '' (default) → treated as "no signature supplied"
    // — falls back to the old array-identity pulse behaviour so existing
    // callers that don't wire this prop (SimulatorPanel) keep working.
    legSignature = '',
  } = $props();

  // Days until the anchor contract expires — used to decide whether
  // to flip the chip to amber "rolls in N days" mode. Computed from
  // expiryISO vs "today" anchored to midnight IST (`todayIST()` — this
  // app's canonical calendar-day boundary), NOT the viewer's own browser/
  // system timezone. A bare `new Date().toISOString().slice(0, 10)` reads
  // UTC "now", which disagrees with the real IST calendar date for the
  // whole 00:00–05:29 IST window (IST is UTC+5:30) — e.g. 02:00 IST on a
  // given date is still 20:30 UTC the PREVIOUS day, so the old code would
  // read "today" as one day earlier than it actually is in IST, off-by-one
  // on the displayed DTE for that window every single day. This is a
  // plain calendar day-count display ("rolls in N days"), not a P&L-freeze
  // boundary, so the simpler midnight-IST `todayIST()` is used rather than
  // the heavier 08:00-IST `tradingSessionDateIST()`. Both sides are parsed
  // with the same `T00:00:00Z` anchor so the day-count subtraction stays
  // on one consistent basis.
  // 2026-11-27 audit note — the "rolls in N days" chip these two
  // derived feed (`anchorRollingSoon`) was removed from the legend per
  // operator request (see "Spot anchor chip / rolls-in-N-days chip
  // removed from the legend" below, near the legend markup). Neither
  // value has a rendered consumer any more; `anchorRollingSoon` is read
  // nowhere in this file. Left in place rather than deleted, since a
  // future reintroduction of that chip (or an equivalent) would want
  // this exact math back — this is flagged dead code, not a rounding
  // convention an operator currently sees, so there's no third visible
  // DTE display to reconcile with the OptionChainTab chip / the DTE
  // stat row below.
  const anchorDaysToExpiry = $derived.by(() => {
    if (!spotAnchor?.expiryISO) return null;
    try {
      const expMs  = new Date(spotAnchor.expiryISO + 'T00:00:00Z').getTime();
      const todayMs = new Date(todayIST() + 'T00:00:00Z').getTime();
      return Math.round((expMs - todayMs) / 86_400_000);
    } catch {
      return null;
    }
  });

  // True when the anchor is within 3 calendar days of expiry.
  const anchorRollingSoon = $derived(
    anchorDaysToExpiry !== null && anchorDaysToExpiry <= 3
  );

  // Day's direction — flag the SPOT readout green when trading above
  // yesterday's close, red below. Falls through to the neutral cyan
  // when prev_close isn't available (override / sim / fallback).
  const spotDir = $derived.by(() => {
    if (prevClose == null || prevClose <= 0) return 'flat';
    if (spot >  prevClose) return 'pos';
    if (spot <  prevClose) return 'neg';
    return 'flat';
  });

  const spotPct = $derived.by(() => {
    if (spot == null || prevClose == null || prevClose <= 0) return null;
    return ((spot - prevClose) / prevClose) * 100;
  });

  // Apply the realised-P&L offset to the entire payoff curve. Closed
  // positions (qty=0) contribute realised P&L that doesn't move with
  // spot — a constant vertical shift on both today and expiry curves.
  // The shift makes the chart's TDAY at current spot match the
  // dashboard's per-underlying P&L (which is broker pnl total).
  // Without this, closed-out CRUDEOIL trades caused a permanent gap.
  // When realizedPnl=0, this is a no-op (returns the original array
  // by reference is not safe under Svelte 5; we rebuild defensively).
  const adjustedPayoff = $derived.by(() => {
    if (!payoff.length) return payoff;
    const todayOff  = realizedPnl || 0;
    const expiryOff = expiryPnlOffset || 0;
    if (!todayOff && !expiryOff) return payoff;
    return payoff.map(p => ({
      spot:         p.spot,
      today_value:  p.today_value != null ? p.today_value + todayOff : null,
      expiry_value: p.expiry_value + expiryOff,
    }));
  });

  // Recompute breakevens from the SHIFTED expiry curve when there's
  // an offset — caller's `breakevens` prop came from the unshifted
  // backend curve, so its zero-crossings are off by `realizedPnl`
  // worth of vertical space when we plot the shifted curve.
  const adjustedBreakevens = $derived.by(() => {
    const todayOff  = realizedPnl || 0;
    const expiryOff = expiryPnlOffset || 0;
    if (!todayOff && !expiryOff) return null;
    if (!adjustedPayoff || adjustedPayoff.length < 2) return null;
    /** @type {number[]} */
    const bes = [];
    for (let i = 1; i < adjustedPayoff.length; i++) {
      const a = adjustedPayoff[i - 1];
      const b = adjustedPayoff[i];
      if ((a.expiry_value <= 0 && b.expiry_value >= 0)
       || (a.expiry_value >= 0 && b.expiry_value <= 0)) {
        const dy = b.expiry_value - a.expiry_value;
        if (dy === 0) continue;
        const t = -a.expiry_value / dy;
        bes.push(a.spot + t * (b.spot - a.spot));
      }
    }
    return bes;
  });

  // Linearly interpolated curve value at the EXACT current spot (C4 fix)
  // — drives the on-chart TDAY/EXP readouts AND the expiry-dart y-position
  // so the operator sees position P&L right beside the chart. Reads from
  // the offset-adjusted curve so the overlay value equals the dashboard's
  // per-underlying P&L. Previously snapped to the nearest grid point,
  // which "stepped" the readout in grid increments and could visibly
  // float the dart off the drawn curve line on steep sections — masked
  // for NSE before the C2 live-tick fix (payoffSpot happened to equal a
  // grid point exactly). `spot` itself (not a grid point) is kept as
  // the `.spot` field — nothing downstream reads it (the dart's x
  // position already comes from the raw `spot` prop via `spotX`).
  const curveAtSpot = $derived.by(() => {
    const src = adjustedPayoff;
    if (!src.length) return null;
    return {
      spot,
      today_value:  interpAt(src, spot, 'today_value'),
      expiry_value: interpAt(src, spot, 'expiry_value'),
    };
  });

  /** P2-B fix follow-up (2026-11-29, operator-caught regression): true
   *  when `spot` falls within the curve's own DATA range — the exact
   *  array `interpAt()` (above) interpolates over — NOT `sMin`/`sMax`
   *  (the VISIBLE zoom/pan window the dart/pill guards elsewhere
   *  correctly use, since those are on-chart SVG markers that should
   *  hide once scrolled out of view). The Mark P&L/Exp P&L text
   *  readouts live in the stats panel, off the chart entirely — using
   *  `sMin`/`sMax` for them meant a drag-pan or zoom away from the
   *  current spot hid these numbers even though the underlying data
   *  was still perfectly in-range, a regression introduced by the
   *  original P2-B commit and caught only after it shipped. */
  const _spotInDataRange = $derived.by(() => {
    const src = adjustedPayoff;
    if (!src.length || spot == null || !Number.isFinite(spot)) return false;
    return spot >= src[0].spot && spot <= src[src.length - 1].spot;
  });

  // Multi-leg charts pass `breakevens` array; single-leg charts pass
  // a scalar. Normalise to an array so the render code is one path;
  // undefined / empty falls through to no markers.
  // strike / strikes props are kept on the API surface for back-
  // compat but no longer rendered (operator removed strike verticals
  // from the chart — see "spot/strike removal" below).
  // When the curve is shifted by realizedPnl, the backend-supplied
  // breakevens are stale (their zero-crossings were on the unshifted
  // curve). Use the locally-recomputed list instead.
  const breakevenList = $derived(adjustedBreakevens
    ? adjustedBreakevens.filter(b => b != null)
    : (breakevens
       ? breakevens.filter(b => b != null)
       : (breakeven != null ? [breakeven] : [])));

  // BE label pin positions — vertical text, alternating sides per BE
  // so adjacent labels never overlap each other or the central spot
  // marker.
  // Y-position (2026-11-28, same-day follow-up to the z-order +
  // white-fill fixes on the label itself — operator: the label must
  // sit ABOVE both the Exp P&L and Day P&L pills with clear vertical
  // separation, not merely paint on top of them with contrast; the
  // z-order and colour work stay, this is additive). The label used
  // to anchor at `(height - PAD_B) - 6` — just above the chart
  // BASELINE — which is exactly the band the two pills occupy
  // (confirmed: that old anchor sat between the Exp pill's own span,
  // `[height-PAD_B-21, height-PAD_B-3]`, and the Day pill's,
  // `[height-PAD_B-48, height-PAD_B-30]`).
  // `_dayPillTop` re-derives the Day pill's own top-edge formula
  // independently — `dayChipY = (height - PAD_B - 18 - 3) - 27`,
  // i.e. `height - PAD_B - 48` — rather than reading it from the
  // template, since `bePins` is computed here in <script>, outside
  // that pill's own `{@const}` scope anyway (same reasoning the Day
  // pill's own comment gives for re-deriving the Exp pill's formula).
  // Targets the DAY pill specifically because it is the topmost
  // (smallest-y) of the two — clearing it automatically clears the
  // Exp P&L pill beneath it too. Computed unconditionally, even when
  // `dayPnl` is null and the Day pill itself doesn't render — bePins
  // has no visibility into that prop, and the small extra headroom
  // costs nothing when the pill is genuinely absent.
  // `_beGap` (10px) is the intended clear whitespace above that
  // edge. `_beFloor` protects against a pathologically short chart
  // pushing the label off the TOP edge: `PAD_T` (14) plus an
  // approximate worst-case label height (~80px, enough for an 11-
  // character "1,25,000.00"-style price at this font size, plus a
  // small margin — the same per-character-width heuristic the pills'
  // own chip-width formulas use elsewhere in this file). `Math.max`
  // means the floor only ever WINS when the "ideal" gap-above-the-
  // pill value would be smaller than it — i.e. only in that
  // pathologically short case — accepting some residual closeness to
  // the pills there rather than rendering the label invisibly off-
  // chart. At this component's real default height (280) and every
  // larger height a real caller uses, the ideal value wins outright.
  // All labels share this same Y position — only `dx`/`anchor`
  // (left/right side) differ per breakeven. Computed INSIDE this
  // `$derived.by` (not as a bare top-level `const`) so it stays
  // reactive to `height` the same way `expChipY`/`dayChipY` do via
  // their own `{@const}` — a plain top-level `const` referencing a
  // reactive prop only evaluates once, at component init, and would
  // never follow a later `height` change.
  /** @type {Array<{be:number,label:string,pinY:number,dx:number,anchor:string}>} */
  const bePins = $derived.by(() => {
    const dayPillTop = height - PAD_B - 48;
    const beGap = 10;
    const beFloor = PAD_T + 90;
    const bePinY = Math.max(dayPillTop - beGap, beFloor);
    return breakevenList.map((be, i) => {
      const label = priceFmt(be);
      // Operator: "verticals at the same position for breakeven
      // lines the first label before the line and the next label
      // after the line". Alternate side per BE — even-index labels
      // sit BEFORE the vertical line (left side), odd-index labels
      // sit AFTER it (right side). For the typical 2-BE iron condor /
      // vertical spread shape that's first BE on left, second BE on
      // right so the two labels never overlap each other or the
      // chart's central spot marker.
      const side = i % 2 === 0 ? 'left' : 'right';
      // Right-side labels nudged further out (+10 vs -4 on the
      // left). Operator: "the right side label move towards right
      // a little bit". The asymmetry is intentional — left labels
      // sit close to their line because the chart's left padding
      // gives them room; right labels need extra breathing room
      // so they don't crowd into the chart's right edge / spot
      // marker area.
      const dx = side === 'left' ? -4 : 10;
      const pinY = bePinY;
      const anchor = 'start';
      return { be, label, pinY, dx, anchor };
    });
  });

  /** @type {{x:number,y:number,spot:number,today:number,expiry:number}|null} */
  let hover = $state(null);

  // ── Geometry ──────────────────────────────────────────────────────
  const W = 720;
  // PAD_L widened to 36 to accommodate horizontal left-edge Y-axis labels.
  // PAD_B widened to 36 — milestone σ ticks (±1σ / ±2σ / ±2.5σ) draw a
  // stacked two-line label (colored σ-tag above the price) so the chart
  // bottom needs ~26 px clearance below the plot baseline. Non-milestone
  // whole-σ ticks still use a single-line label that fits in the same
  // budget.
  // Top padding tight since BE labels no longer overlap the top edge —
  // they sit BELOW the x-axis baseline now (see bePins above).
  // PAD_B bumped 36 → 50 to make room for BE labels under the σ-tick
  // price labels (σ row at +12/+25, BE row at +28 from baseline).
  const PAD_L = 52, PAD_R = 12, PAD_T = 14, PAD_B = 50;
  const innerW = $derived(W - PAD_L - PAD_R);
  const innerH = $derived(height - PAD_T - PAD_B);

  // ── Zoom + pan state ──────────────────────────────────────────────
  // Operator can wheel-zoom into one strike or breakeven cluster, then
  // drag-pan to scan along the spot axis. Reset button (visible when
  // zoomed) snaps back to the auto ±2.5σ range supplied by the API.
  /** @type {{xMin: number, xMax: number} | null} */
  let zoom = $state(null);
  /** @type {{startClientX: number, startMin: number, startMax: number} | null} */
  let pan = $state(null);

  // Payoff-stats overlay tooltip triggers — field-as-trigger (the
  // overlay is too tight for a separate chip), hideButton + anchor +
  // bind:open, same mechanism as ChartWorkspace's Greeks strip.
  let _psHintOpen = $state({ ltp: false, chg: false, close: false, dayPnl: false, pnl: false, adj: false, expPnl: false, dte: false, iv: false });
  /** @type {Record<string, HTMLElement>} */
  let _psHintAnchor = $state({});
  function _psHintKeydown(/** @type {KeyboardEvent} */ e, /** @type {() => void} */ fn) {
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); fn(); }
  }

  // B2 fix — a genuine leg-composition change (underlying switch, leg
  // add/remove/qty-change) invalidates any manual zoom window from the
  // PREVIOUS strategy — its spot range rarely even overlaps the new
  // strategy's. Auto-reset so the operator doesn't land on a new
  // underlying still zoomed into the old one's strike cluster.
  let _lastZoomSig = /** @type {string|null} */ (null);
  $effect(() => {
    const sig = legSignature;
    untrack(() => {
      if (_lastZoomSig !== null && sig !== _lastZoomSig) { zoom = null; pan = null; }
      _lastZoomSig = sig;
    });
  });

  // X domain — `zoom` overrides the auto-derived spot range.
  const dataMin = $derived(payoff.length ? payoff[0].spot : (spot - 1));
  const dataMax = $derived(payoff.length ? payoff[payoff.length - 1].spot : (spot + 1));

  // B2 fix — pin the auto (unzoomed) x-domain across routine refetches.
  // The backend rebuilds `payoff`'s grid centered on the CURRENT spot on
  // every fetch (np.linspace(S*(1-span), S*(1+span), 51)), so `dataMin`/
  // `dataMax` above silently shift every ~5s even with an unchanged
  // strategy — the σ-tick labels and visible plot range visibly jumped
  // on every refetch. `_pinnedX` is a plain closure variable (NOT
  // $state) mutated synchronously inside this $derived.by — driving it
  // from a separate $effect would lag one frame (Svelte flushes effects
  // AFTER the render that reads the still-stale $state), during which a
  // newly-refetched grid whose points fall outside the still-old pinned
  // domain would overflow the plot area for that one frame. A $derived
  // may freely read-and-write a plain local variable within its own
  // synchronous body; only writing a *tracked* $state from inside a
  // $derived is disallowed (state_unsafe_mutation).
  //
  // Reset triggers (any one forces a fresh pin to the raw grid):
  //   1. `legSignature` changed — a genuine leg/underlying change, not a
  //      routine refetch; the operator should see the new range immediately.
  //   2. Coverage failure — the raw refetched grid no longer covers the
  //      pinned range within a 3% tolerance (the backend's spot-centered
  //      grid drifted far enough that clamping to the old pin would leave
  //      a visible gap at one edge where no curve data exists).
  // Otherwise: re-center only once `spot` drifts outside the middle 60%
  // (±20% margin) of the CURRENTLY PINNED range — not the raw range,
  // which would defeat the pin by re-centering on its own drift.
  // Opt-in: callers that don't wire `legSignature` (e.g. SimulatorPanel,
  // which intentionally wants a domain that tracks its scrub scenario
  // tick-by-tick, not a pinned one) get the original always-fresh
  // domain — pinning only engages when the caller supplies a real
  // signature to pin against.
  /** @type {{xMin: number, xMax: number, sig: string, refSpot: number} | null} */
  let _pinnedX = null;
  const _autoXDomain = $derived.by(() => {
    const rawMin = dataMin, rawMax = dataMax;
    const sig = legSignature;
    if (!sig || !payoff.length) { _pinnedX = null; return { xMin: rawMin, xMax: rawMax }; }
    const rawSpan = Math.max(1e-6, rawMax - rawMin);
    const coverageFailed = !!_pinnedX && (
      rawMin > _pinnedX.xMin + rawSpan * 0.03 ||
      rawMax < _pinnedX.xMax - rawSpan * 0.03
    );
    if (!_pinnedX || _pinnedX.sig !== sig || coverageFailed) {
      _pinnedX = { xMin: rawMin, xMax: rawMax, sig, refSpot: spot };
      return { xMin: rawMin, xMax: rawMax };
    }
    const pinnedSpan = _pinnedX.xMax - _pinnedX.xMin;
    const bandLo = _pinnedX.xMin + pinnedSpan * 0.20;
    const bandHi = _pinnedX.xMax - pinnedSpan * 0.20;
    if (spot < bandLo || spot > bandHi) {
      _pinnedX = { xMin: rawMin, xMax: rawMax, sig, refSpot: spot };
    }
    return { xMin: _pinnedX.xMin, xMax: _pinnedX.xMax };
  });
  const sMin  = $derived(zoom ? zoom.xMin : _autoXDomain.xMin);
  const sMax  = $derived(zoom ? zoom.xMax : _autoXDomain.xMax);
  const sSpan = $derived(Math.max(0.001, sMax - sMin));
  const isZoomed = $derived(zoom !== null);
  // Unique per-instance clip id (two OptionsPayoff instances can be
  // mounted at once — derivatives page + SimulatorPanel) so the plot-area
  // clipPath below doesn't collide across instances.
  const _clipId = 'payoff-plot-clip-' + Math.random().toString(36).slice(2, 9);

  // Y domain: union of both curves over the *visible* x-range. When
  // the operator zooms into a narrow spot range, the y-axis tightens
  // to the P&L excursion that's actually on screen — otherwise an
  // out-of-view +∞ wing of a long call would dominate the y-axis even
  // after zooming away from it. Force zero into the domain so the
  // loss/profit shading lands on the actual breakeven line.
  const visiblePayoff = $derived(
    adjustedPayoff.filter(p => p.spot >= sMin && p.spot <= sMax)
  );
  // B2 fix — hysteresis on the (unzoomed) y-domain so it doesn't rescale
  // on every routine refetch. Grows immediately in either direction (a
  // curve must never clip against a too-tight domain); shrinks only once
  // the raw range has pulled in by more than 15% of the current pinned
  // span, so a one-cycle wobble (BS drift, a live-tick nudge) doesn't
  // visibly rescale the y-axis every 5s. Same plain-closure-variable
  // technique as `_autoXDomain` above (grow/shrink decided synchronously
  // within this $derived.by, not via a lagging $effect). Reset (snap to
  // the raw range immediately) on a genuine leg-signature change, or
  // while the operator has manually zoomed — zoom already narrows to
  // "the P&L excursion actually on screen" and should track precisely,
  // not lag behind a hysteresis band.
  /** @type {{lo: number, hi: number, sig: string} | null} */
  let _yHyst = null;
  const yDomain = $derived.by(() => {
    const src = visiblePayoff.length ? visiblePayoff : adjustedPayoff;
    let lo = 0, hi = 0;
    for (const p of src) {
      if (p.today_value < lo)  lo = p.today_value;
      if (p.expiry_value < lo) lo = p.expiry_value;
      if (p.today_value > hi)  hi = p.today_value;
      if (p.expiry_value > hi) hi = p.expiry_value;
    }
    const pad = Math.max((hi - lo) * 0.10, 100);
    const rawLo = lo - pad, rawHi = hi + pad;
    const sig = legSignature;
    // Opt-in, same as _autoXDomain above — no signature wired (e.g.
    // SimulatorPanel) keeps the original always-fresh y-domain.
    if (!sig || !payoff.length || isZoomed || !_yHyst || _yHyst.sig !== sig) {
      _yHyst = { lo: rawLo, hi: rawHi, sig };
      return { lo: rawLo, hi: rawHi, span: Math.max(1, rawHi - rawLo) };
    }
    const curSpan = Math.max(1, _yHyst.hi - _yHyst.lo);
    let { lo: hLo, hi: hHi } = _yHyst;
    if (rawLo < hLo) hLo = rawLo;                                  // grow immediately
    else if (rawLo > hLo && (rawLo - hLo) > curSpan * 0.15) hLo = rawLo; // shrink past threshold
    if (rawHi > hHi) hHi = rawHi;                                  // grow immediately
    else if (rawHi < hHi && (hHi - rawHi) > curSpan * 0.15) hHi = rawHi; // shrink past threshold
    _yHyst = { lo: hLo, hi: hHi, sig };
    return { lo: hLo, hi: hHi, span: Math.max(1, hHi - hLo) };
  });

  function xOf(/** @type {number} */ s) {
    return PAD_L + ((s - sMin) / sSpan) * innerW;
  }
  function yOf(/** @type {number} */ v) {
    const { lo, span } = yDomain;
    return PAD_T + (1 - (v - lo) / span) * innerH;
  }
  // Y position of zero P&L line — the breakeven horizontal.
  const zeroY = $derived(yOf(0));

  // Smooth-redraw guard (operator: "make payoff transition smooth" on a
  // routine value update — a 5s poll landing new curve/spot values, or a
  // live tick moving the spot — covered by `.data-path`'s `d` transition
  // and the today/expiry/actual dart circles' `cy` transition, both in the
  // style rules below). Those same CSS properties are ALSO driven by the
  // plotted DOMAIN (`sMin`/`sMax`/`yDomain`), which moves on wheel-zoom,
  // drag-pan, the B2 x/y rescale hysteresis, or a genuine leg-signature
  // switch — none of those are "a value changed", they're "the axes
  // themselves moved", and every other geometry on this chart that shares
  // that same domain (grid lines, σ ticks, the zero line, breakeven
  // verticals) is drawn with SVG `<line>`/`<text>` elements, whose x1/x2/
  // x/y attributes are NOT CSS-animatable (confirmed empirically — see
  // this commit's own handback notes) and therefore always snap instantly
  // regardless of what triggers the change. If the curve/dart were left to
  // glide smoothly through a domain change while the grid/zero-line/σ-ticks
  // snap under it, the curve would visibly detach from its own axis for the
  // transition's duration. `_snapTransition` forces the smoothed elements
  // to snap too, for a short window, whenever the DOMAIN itself moves —
  // armed by this effect, which watches only domain-shaping values (never
  // the plotted curve/spot/dayPnl values themselves) — so a routine poll
  // that leaves the domain untouched (the common case; see the B2 pinning
  // comments on `_autoXDomain`/`yDomain` above) still gets the smooth
  // transition, while any domain-moving event snaps everything together
  // coherently. `untrack()` because this effect's own job is to react to
  // domain changes, not to re-arm itself on reading `_snapTransition`.
  /** @type {ReturnType<typeof setTimeout> | null} */
  let _snapTimer = null;
  let _snapTransition = $state(false);
  $effect(() => {
    // Read every domain-shaping value so the effect reruns exactly when
    // one of them changes — never on a routine curve/spot/dayPnl update.
    void sMin; void sMax; void yDomain.lo; void yDomain.hi; void legSignature; void pan;
    untrack(() => {
      _snapTransition = true;
      if (_snapTimer) clearTimeout(_snapTimer);
      _snapTimer = setTimeout(() => { _snapTransition = false; }, 350);
    });
  });

  // Net strategy cost annotation — Y position of the cost/credit level.
  // For a net debit (paid premium), the break-even-at-expiry line sits at
  //   y = −netCost (the P&L when intrinsic = cost, i.e. exactly breaks even).
  // For a net credit (received premium), it sits at y = +|netCost|.
  // Only render when netCost is non-zero and the Y level is within the chart.
  const _netCostY = $derived.by(() => {
    if (!netCost || netCost === 0 || !payoff.length) return null;
    const level = -netCost;  // on the payoff P&L axis: debit → negative level, credit → positive
    const y = yOf(level);
    // Suppress if outside the visible plot area (e.g. very deep debit strategy
    // where the cost line is off the bottom of the chart).
    if (y < PAD_T || y > height - PAD_B) return null;
    return { y, level, label: netCost > 0 ? `Cost ₹${aggFmt(netCost)}` : `Credit ₹${aggFmt(-netCost)}` };
  });

  // Y position of the REAL (actual-money, broker-reported) current Day
  // P&L marker — `dayPnl` is the baseline-diff Day P&L (today's change
  // only, see its own prop doc above), a different basis from the curve's
  // P&L-since-entry, so it is NOT guaranteed to land inside the curve's
  // y-domain the way the model-curve darts do. Suppress (rather than
  // clamp to the edge) when it would fall outside the visible plot area —
  // same convention as `_netCostY` above.
  const dayPnlY = $derived.by(() => {
    if (dayPnl == null) return null;
    const y = yOf(dayPnl);
    if (y < PAD_T || y > height - PAD_B) return null;
    return y;
  });

  // True when every payoff point carries a real today_value (not null/undefined).
  // The client-side intrinsic stub sets today_value: null to signal that BS
  // pricing hasn't arrived yet from the backend. Suppressing the path here
  // prevents a false flat-line at zero from rendering before real values land.
  const hasTodayValues = $derived(
    adjustedPayoff.length > 0 && adjustedPayoff.every(p => p.today_value != null)
  );

  // SVG paths — read from adjustedPayoff so the curve renders WITH
  // the realised-P&L offset applied. At realizedPnl=0 this equals
  // payoff (no-op pass-through).
  const pathToday = $derived.by(() => {
    if (!adjustedPayoff.length || !hasTodayValues) return '';
    return adjustedPayoff.map((p, i) => `${i === 0 ? 'M' : 'L'}${xOf(p.spot).toFixed(1)},${yOf(p.today_value).toFixed(1)}`).join(' ');
  });
  const pathExpiry = $derived.by(() => {
    if (!adjustedPayoff.length) return '';
    return adjustedPayoff.map((p, i) => `${i === 0 ? 'M' : 'L'}${xOf(p.spot).toFixed(1)},${yOf(p.expiry_value).toFixed(1)}`).join(' ');
  });

  // Time-slice curves — one path per intermediate slice, parallel-
  // indexed against `payoff` (same spot grid). Stroke colour is
  // interpolated from amber (today) to sky-cyan (expiry) via HSL,
  // so the operator reads the family of curves as a smooth time
  // gradient. Dashed at the same cadence as the expiry curve so
  // they sit visually between today's solid and the dashed expiry
  // line. Thinner than the two anchor curves so they don't crowd.
  function _slerpAmberToSky(/** @type {number} */ t) {
    // Amber: hsl(43, 96%, 56%) — Tailwind amber-400 / `#fbbf24`
    // Sky:   hsl(199, 95%, 74%) — Tailwind sky-300 / `#7dd3fc`
    const h = 43  + (199 - 43)  * t;
    const s = 96  + (95  - 96)  * t;
    const l = 56  + (74  - 56)  * t;
    return `hsl(${h.toFixed(1)} ${s.toFixed(1)}% ${l.toFixed(1)}%)`;
  }
  const intermediatePaths = $derived.by(() => {
    if (!payoff.length || !intermediateCurves.length) return [];
    return intermediateCurves.map((c) => {
      const vals = c.values || [];
      // Defensive: only walk the part of the curve that has values
      // for. Mismatched lengths shouldn't happen (the backend builds
      // both arrays off the same spot grid) but it'd silently render
      // a broken path otherwise. Each `vals[i]` gets the same
      // realised offset as today + expiry curves so the slice
      // family stays vertically aligned with them.
      const n = Math.min(vals.length, payoff.length);
      let d = '';
      for (let i = 0; i < n; i++) {
        d += `${i === 0 ? 'M' : 'L'}${xOf(payoff[i].spot).toFixed(1)},${yOf(vals[i] + (realizedPnl || 0)).toFixed(1)} `;
      }
      return {
        label:    c.label,
        days:     c.days_left,
        elapsed:  c.elapsed_pct,
        d:        d.trim(),
        color:    _slerpAmberToSky(c.elapsed_pct ?? 0.5),
      };
    });
  });

  import { untrack } from 'svelte';
  import { priceFmt, aggFmt, aggCompact, ltpDayClass, fmtPctScaled } from '$lib/format';
  import { interpAt } from '$lib/data/derivativesMath.js';
  import { todayIST } from '$lib/dateFormat.js';
  import LegLabel from '$lib/LegLabel.svelte';
  import InfoHint from '$lib/InfoHint.svelte';
  import { createChartRefreshPulse } from '$lib/data/chartRefreshPulse.svelte.js';
  import { createTickFlash } from '$lib/data/tickFlash.svelte.js';
  import ChartCrosshair from '$lib/ChartCrosshair.svelte';

  const _pulse = createChartRefreshPulse();
  // B1 fix — fire the full-chart cyan pulse ONLY when the leg
  // composition genuinely changes (a real add/remove/qty-change leg, an
  // underlying switch, or a holdings/draft toggle flip), not on every
  // routine refetch. Previously this fired on every `payoff` array
  // IDENTITY change, which the derivatives page now does every ~5s even
  // with unchanged legs (each refetch reassigns `strategy` — and
  // therefore `_mergedPayoff` — to a brand-new array with identical
  // content) — the whole chart flashed on a routine background refresh
  // that carried no visible change. `legSignature` (content-keyed, not
  // identity-keyed) is the caller's SSOT for "same strategy vs. actually
  // different legs" (see +page.svelte's `_legSignature` derived).
  // '' (no signature wired, e.g. SimulatorPanel) falls back to the
  // original array-identity behaviour so existing callers are unaffected.
  let _lastPulseSig = /** @type {string|null} */ (null);
  $effect(() => {
    const sig = legSignature;
    const len = payoff.length;
    untrack(() => {
      if (!len) return;
      if (sig) {
        if (sig !== _lastPulseSig) {
          _lastPulseSig = sig;
          _pulse.notify('payoff');
        }
      } else {
        // No signature supplied — preserve the prior identity-based pulse.
        _pulse.notify('payoff');
      }
    });
  });

  const _spotFlash = createTickFlash({ threshold: 0, durationMs: 300 });
  $effect(() => { _spotFlash.update('spot', spot); });
  // CHG% moves with the previous close as well as with spot, so it gets
  // its own key. Keying it off 'spot' missed flashes when only the % moved.
  $effect(() => { _spotFlash.update('chg', spotPct); });
  // Real tick-to-tick direction for the CHG% chip (fixed 2026-10-19,
  // direction bug) — the chip used to colour its flash from the SIGN of
  // spotPct (today's aggregate % move), not from whether the most recent
  // tick moved it up or down. `_spotFlash` already diffs consecutive 'chg'
  // values in update() above (the same mechanism that decides whether to
  // flash at all), so classOf('chg') always carries the real direction.
  // (2026-10-19, second fix, same date — rendering bug): the chip used to
  // feed that direction into `_tcFlashClass`/`.ltp-tc-flash-up/down`, a
  // TEXT-ONLY `color` animation that an audit confirmed has ZERO visible
  // effect — `color` animations are always beaten by this app's
  // `!important` directional-color rules (`.ltp-day-pos/neg/flat`),
  // regardless of specificity. The chip now uses `_spotFlash.classOf('chg')`
  // directly — the SAME background `tf-up`/`tf-down` mechanism its own
  // Spot value (above) already uses, which animates
  // `-webkit-text-fill-color` instead of `color` and so actually renders.
  // The removed `_chgDir` derived is no longer needed — classOf('chg')
  // IS the class to apply, with no up/down remapping required.

  // Compact axis label for the Y axis — e.g. "+50K", "0", "−1.20L".
  // Same Indian-scale units as the rest of the app (aggCompact), so the
  // axis agrees with the P&L figures in the header and legend.
  function _axisFmt(/** @type {number} */ v) {
    if (v === 0) return '0';
    const sign = v > 0 ? '+' : '−';
    const a = Math.abs(v);
    // Below ₹1K aggCompact would print decimals; show whole rupees.
    // From ₹1K up, ticks are 1/2/5 × 10^n so K/L/C never rounds away a step.
    if (a < 1_000) return sign + a.toLocaleString('en-IN', { maximumFractionDigits: 2 });
    return sign + aggCompact(a);
  }

  // Profit + loss zones — shade above and below zero on the today curve
  // up to the chart bounds. Two filled paths whose top/bottom rides the
  // today curve and whose other edge is the chart's boundary.
  const fillProfit = $derived.by(() => {
    if (!adjustedPayoff.length || !hasTodayValues) return '';
    const top = adjustedPayoff.map(p => `${xOf(p.spot).toFixed(1)},${yOf(Math.max(0, p.today_value)).toFixed(1)}`);
    const lastX  = xOf(adjustedPayoff[adjustedPayoff.length - 1].spot).toFixed(1);
    const firstX = xOf(adjustedPayoff[0].spot).toFixed(1);
    return `M${firstX},${zeroY.toFixed(1)} L${top.join(' L')} L${lastX},${zeroY.toFixed(1)} Z`;
  });
  const fillLoss = $derived.by(() => {
    if (!adjustedPayoff.length || !hasTodayValues) return '';
    const bot = adjustedPayoff.map(p => `${xOf(p.spot).toFixed(1)},${yOf(Math.min(0, p.today_value)).toFixed(1)}`);
    const lastX  = xOf(adjustedPayoff[adjustedPayoff.length - 1].spot).toFixed(1);
    const firstX = xOf(adjustedPayoff[0].spot).toFixed(1);
    return `M${firstX},${zeroY.toFixed(1)} L${bot.join(' L')} L${lastX},${zeroY.toFixed(1)} Z`;
  });

  function fmtMoney(/** @type {number} */ v) {
    return `₹${aggFmt(v)}`;
  }
  function fmtSpot(/** @type {number} */ v) {
    return `₹${priceFmt(v)}`;
  }
  // Label for the gold Day P&L decoration (below) — "+₹12,345 (+1.23%)".
  // Explicit "+"/"-" on BOTH the ₹ and % halves (2026-11-28, operator:
  // "no color-coding by sign... text shows the signed value with its
  // own +/- as plain text") — the decoration's gold fill stays constant
  // regardless of sign; only the text carries direction. `aggFmt`
  // already prefixes a negative value with "-", so only the "+" for a
  // non-negative value needs adding here. `pct` is omitted entirely
  // (never shown as a fabricated "—" or "0%") when the caller has no
  // usable previous-market-value basis for it — see `dayPnlPct`'s own
  // prop doc above.
  function fmtDayPnlPillLabel(/** @type {number} */ v, /** @type {number|null|undefined} */ pct) {
    const money = `${v >= 0 ? '+' : ''}${fmtMoney(v)}`;
    if (pct == null || !isFinite(pct)) return money;
    return `${money} (${fmtPctScaled(pct, 2, true)})`;
  }

  // Label for the Exp P&L pill (below) — "₹98,150 (+12.34%)". Mirrors
  // fmtDayPnlPillLabel's shape (money + a signed "(±X.XX%)" suffix when
  // available) but keeps the Exp P&L ₹ half's EXISTING bare `fmtMoney()`
  // form with no forced "+" prefix — matching the Exp P&L stat row
  // immediately above, which this pill's ₹ text has always mirrored
  // exactly (C1 invariant) and which this fix does not touch. `pct` is
  // omitted entirely (never a fabricated "—" or "0%") when the caller
  // has no usable cost-basis denominator — see `expPnlCostBasis`'s own
  // prop doc above.
  function fmtExpPnlPillLabel(/** @type {number} */ v, /** @type {number|null|undefined} */ pct) {
    const money = fmtMoney(v);
    if (pct == null || !isFinite(pct)) return money;
    return `${money} (${fmtPctScaled(pct, 2, true)})`;
  }

  // After dismiss, suppress hover for a short window so the cursor's
  // pointermove (still on the chart since the operator just clicked
  // there) doesn't immediately re-create the tooltip — the visible
  // glitch was "click sometimes works, sometimes not", actually a
  // dismiss-then-instant-rehover. 350 ms gives the operator time to
  // move the cursor away if they don't want the tooltip back; if
  // they DO want it back, any movement after the window re-arms.
  let _hoverSuppressUntil = 0;
  // Click-to-pin — operator: "make this default action for all the
  // charts". When pinned, pointermove + pointerleave don't change the
  // popup until the operator clicks again (or hits Esc / the × close
  // button). Touch tap toggles via onPointerDown; desktop click goes
  // through the click event so the existing pan/drag gestures aren't
  // accidentally treated as taps.
  let pinned = $state(false);
  function _dismissHover() {
    hover = null;
    pinned = false;
    _hoverSuppressUntil = Date.now() + 350;
  }

  // Re-snap a pinned hover tooltip whenever the underlying curve
  // changes (e.g. the operator toggles a leg in the Candidates
  // panel and strategy reloads). Without this, the popup keeps
  // displaying the today/expiry values captured at click time,
  // so a stale tooltip lingers showing the OLD curve's P&L at
  // the hovered spot.
  //
  // untrack() on the hover read so this $effect re-runs ONLY
  // when adjustedPayoff changes — not on every hover update.
  // Without untrack the write below (`hover = {...}`) would
  // re-trigger the effect infinitely.
  $effect(() => {
    const src = adjustedPayoff;
    untrack(() => {
      if (!hover || !src.length) return;
      const hoverSpot = hover.spot;
      let best = src[0];
      let bestDiff = Math.abs(best.spot - hoverSpot);
      for (const p of src) {
        const d = Math.abs(p.spot - hoverSpot);
        if (d < bestDiff) { best = p; bestDiff = d; }
      }
      hover = {
        x:      hover.x,
        y:      yOf(best.today_value != null ? best.today_value : best.expiry_value),
        spot:   best.spot,
        today:  best.today_value,
        expiry: best.expiry_value,
      };
    });
  });

  // Snap the tooltip to the payoff point nearest to the given client X.
  // Shared between hover (mouse pointermove) and tap (touch pointerdown)
  // so the touch path produces the same tooltip as desktop hover.
  function _setHoverFromClientX(/** @type {SVGSVGElement} */ svg,
                                /** @type {number} */ clientX) {
    if (Date.now() < _hoverSuppressUntil) return;
    // Hover tooltip reads values from adjustedPayoff so the
    // displayed TDAY / EXP at the hover spot already include the
    // realised offset — same as the on-chart curves they're
    // probing.
    const src = adjustedPayoff;
    if (!src.length) return;
    const rect = svg.getBoundingClientRect();
    const xPx  = (clientX - rect.left) * (W / rect.width);
    const xVal = sMin + ((xPx - PAD_L) / innerW) * sSpan;
    let best = src[0];
    let bestDiff = Math.abs(best.spot - xVal);
    for (const p of src) {
      const d = Math.abs(p.spot - xVal);
      if (d < bestDiff) { best = p; bestDiff = d; }
    }
    hover = {
      x: xOf(best.spot), y: yOf(best.today_value != null ? best.today_value : best.expiry_value),
      spot: best.spot, today: best.today_value, expiry: best.expiry_value,
    };
  }

  function onPointerMove(/** @type {PointerEvent} */ e) {
    if (!payoff.length) return;
    const svg = /** @type {SVGSVGElement} */ (e.currentTarget);
    if (pan) {
      const rect = svg.getBoundingClientRect();
      const dxPx = (e.clientX - pan.startClientX) * (W / rect.width);
      const dxVal = (dxPx / innerW) * (pan.startMax - pan.startMin);
      zoom = { xMin: pan.startMin - dxVal, xMax: pan.startMax - dxVal };
      hover = null;
      pinned = false;
      return;
    }
    if (pinned) return;
    _setHoverFromClientX(svg, e.clientX);
  }
  // Mouse leave clears hover unless pinned. Touch keeps it pinned
  // until the operator taps again (toggle behaviour, see onPointerDown).
  function onPointerLeave(/** @type {PointerEvent} */ e) {
    if (pinned) return;
    if (e.pointerType !== 'touch') hover = null;
  }
  // Desktop click → toggle pin. Browsers only fire `click` when there's
  // no significant drag between pointerdown and pointerup, so the
  // existing pan/zoom flow doesn't accidentally pin on every release.
  function onClick(/** @type {MouseEvent} */ e) {
    if (!payoff.length || pan) return;
    if (pinned) { _dismissHover(); return; }
    _setHoverFromClientX(/** @type {SVGSVGElement} */ (e.currentTarget), e.clientX);
    if (hover) pinned = true;
  }
  // Esc dismisses a pinned tooltip on desktop too — keyboard equivalent
  // of the touch-tap-to-toggle path. Listener mounts only while hover
  // is non-null so we don't sit on a global keydown for nothing.
  $effect(() => {
    if (!hover) return;
    const onKey = (/** @type {KeyboardEvent} */ e) => {
      if (e.key === 'Escape') _dismissHover();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  });

  function onWheel(/** @type {WheelEvent} */ e) {
    if (!payoff.length) return;
    e.preventDefault();
    const svg  = /** @type {SVGSVGElement} */ (e.currentTarget);
    const rect = svg.getBoundingClientRect();
    const xPx  = (e.clientX - rect.left) * (W / rect.width);
    const xVal = sMin + ((xPx - PAD_L) / innerW) * sSpan;
    const factor = e.deltaY > 0 ? 1.25 : 1 / 1.25;
    const newMin = xVal - (xVal - sMin) * factor;
    const newMax = xVal + (sMax - xVal) * factor;
    // B2 fix — "zoomed all the way back out" must compare against the
    // PINNED auto domain (_autoXDomain), not the raw per-refetch
    // dataMin/dataMax — those shift every ~5s (backend re-centers the
    // grid on spot), so comparing against them could leave `zoom` stuck
    // non-null (never quite reaching the ever-moving raw bounds) or
    // reset prematurely against a domain the chart isn't even showing.
    if (newMin <= _autoXDomain.xMin && newMax >= _autoXDomain.xMax) { zoom = null; return; }
    if (newMax - newMin < (_autoXDomain.xMax - _autoXDomain.xMin) * 0.02) return;   // floor at 2% of the pinned range
    zoom = { xMin: newMin, xMax: newMax };
  }
  function onPointerDown(/** @type {PointerEvent} */ e) {
    if (!payoff.length || e.button !== 0) return;
    /** @type {any} */ const tgt = e.currentTarget;
    // Touch tap → toggle. If a tooltip is already pinned, the next
    // tap dismisses it (operator: "is there any way to hide it once
    // displayed"). Tap on a different spot pins to that spot. No
    // pan: native scroll on a chart-cell on mobile is rarely what
    // the operator wants when reading a value at a strike.
    if (e.pointerType === 'touch') {
      if (hover) { _dismissHover(); return; }
      _setHoverFromClientX(/** @type {SVGSVGElement} */ (tgt), e.clientX);
      return;
    }
    // Clear any residual hover tooltip on click start so the click
    // never has a popup flickering (operator: "popup appears and
    // disappears when clicking under refresh").
    hover = null;
    tgt.setPointerCapture?.(e.pointerId);
    pan = { startClientX: e.clientX, startMin: sMin, startMax: sMax };
  }
  function onPointerUp(/** @type {PointerEvent} */ e) {
    if (pan) {
      /** @type {any} */ const tgt = e.currentTarget;
      tgt.releasePointerCapture?.(e.pointerId);
    }
    pan = null;
  }
  function resetZoom() { zoom = null; pan = null; }

  // Y-axis ticks — round values (1/2/5 × 10^n) across the visible
  // domain, always including 0 so the breakeven line is labelled.
  // Evenly spaced raw bounds (e.g. -23,517 / 11,200) read as noise.
  const yTicks = $derived.by(() => {
    if (!payoff.length) return [];
    const { lo, hi } = yDomain;
    const range = hi - lo;
    if (!(range > 0)) return [];
    const rough = range / 5;
    const mag = Math.pow(10, Math.floor(Math.log10(rough)));
    const step = [1, 2, 5, 10].map(m => m * mag).find(s => s >= rough) ?? 10 * mag;
    const first = Math.ceil(lo / step) * step;
    const vals = [];
    for (let v = first; v <= hi + step * 1e-9; v += step) {
      vals.push(Math.abs(v) < step * 1e-9 ? 0 : v);
    }
    return vals.map(v => ({ v, y: yOf(v) }));
  });

  // Spot x-coordinate — used for the Y-label chips column and the
  // spot price label so they share a single vertical axis.
  const spotX = $derived(xOf(spot));

  // X-axis ticks — sigma marks at every 0.5σ across ±spanSigmas
  // around the spot, when spanSigmas + spanPct are supplied (the API
  // returns both for auto-derived ranges). Each k-σ point sits at
  //   spot * (1 + k * spanPct / spanSigmas)
  // since the chart's spot range is ±spanPct and that range maps
  // 1-to-1 to ±spanSigmas. Falls back to evenly-spaced spot ticks
  // when spanSigmas isn't provided (operator-overridden span_pct).
  const _xTicksRaw = $derived.by(() => {
    if (!payoff.length) return [];
    // B2 fix — anchor σ-tick VALUES to the pinned domain's reference
    // spot (captured once, at pin time), not the live-ticking `spot`
    // prop. Post-C2, `spot` ticks continuously for NSE underlyings too;
    // recomputing `spot * (1 + k*spanPct/spanSigmas)` on every tick would
    // jitter every σ-tick's price label continuously. `xOf(s)` below
    // still maps through the pinned `sMin`/`sMax`, so the tick's PIXEL
    // position stays correct even though its dollar VALUE is now stable
    // between pins.
    const refSpot = _pinnedX?.refSpot || spot;
    if (spanSigmas > 0 && spanPct > 0 && refSpot > 0) {
      const ticks = [];
      // -spanSigmas → +spanSigmas in 0.5 steps. Round to single
      // decimal so floating math doesn't push 0 to 0.0000001.
      for (let k = -spanSigmas; k <= spanSigmas + 1e-9; k += 0.5) {
        const kRounded = Math.round(k * 2) / 2;
        const s = refSpot * (1 + (kRounded * spanPct) / spanSigmas);
        if (s < sMin - 1e-6 || s > sMax + 1e-6) continue;
        ticks.push({
          s,
          x: xOf(s),
          sigma: kRounded,
          label: kRounded === 0 ? '0' :
                 (kRounded > 0 ? '+' : '−') +
                 (Math.abs(kRounded) % 1 === 0
                   ? Math.abs(kRounded).toFixed(0)
                   : Math.abs(kRounded).toFixed(1)) + 'σ',
        });
      }
      return ticks;
    }
    // Fallback — evenly spaced spot prices when sigma metadata is
    // unavailable (custom span_pct).
    const n = 5;
    return Array.from({ length: n }, (_, i) => {
      const s = sMin + (sSpan * i) / (n - 1);
      return { s, x: xOf(s), sigma: null, label: s.toFixed(0) };
    });
  });

  // Cache the last non-empty xTicks so the σ axis doesn't flicker on
  // refresh when `payoff` briefly transitions through empty (parent
  // strategy state cycles when fetchStrategyAnalytics is in flight or
  // legs reactivity briefly empties cleanLegs). Without this the σ
  // verticals + their rotated price labels blink off then back on.
  let _stickyXTicks = $state(/** @type {any[]} */ ([]));
  $effect(() => {
    if (_xTicksRaw && _xTicksRaw.length > 0) {
      _stickyXTicks = _xTicksRaw;
    }
  });
  const xTicks = $derived(
    _xTicksRaw.length > 0 ? _xTicksRaw : _stickyXTicks
  );
</script>

<div class="payoff-chart algo-chart-frame" style="--chart-h: {height}px">
  {#if (legCount ?? 0) === 0 && !payoff.length}
    <!-- No legs selected — chart has nothing to plot. Tell the
         operator instead of leaving a stale "Resolving spot…" message
         that implied an in-flight fetch when there's actually nothing
         to fetch. -->
    <div class="payoff-empty">
      Pick legs to see payoff.
    </div>
  {:else if loading && (!payoff.length || spot == null)}
    <!-- Loading state — shown while the backend is actively resolving
         a real spot price with at least one leg in flight. Suppresses
         the brief "fallback strike" flash for MCX commodities when
         the instruments cache is cold and the spot resolver falls
         back to the strike. -->
    <div class="payoff-empty">
      Resolving spot…
    </div>
  {:else if !payoff.length}
    <div class="payoff-empty">
      No payoff data.
    </div>
  {:else}
    {#if isZoomed}
      <button type="button" class="payoff-reset"
              aria-label="Reset zoom"
              onclick={resetZoom}>reset zoom</button>
    {/if}
    <!-- RefreshButton is now rendered by the parent page in the card
         header (canonical icon placement) — never on the chart canvas.
         The legacy `onRefresh` prop remains so existing callsites stay
         compatible without re-wiring; the prop just isn't surfaced as
         a chart-overlay control any more. -->

    <!-- Top-left stat overlay — the chart's at-a-glance numerics so the
         operator doesn't have to glance at the Greeks / Risk cards just
         to read TDAY P&L or max profit. Pointer-events: none so the
         SVG hover / zoom / pan stay click-through. -->
    <!-- Stat overlay. aria-hidden was set so screen readers don't see
         the abbreviated keys; each row's label now carries an InfoHint
         popup (house style — see ChartWorkspace.svelte's Greeks strip)
         instead of a plain `title=` attribute, so the meaning of each
         label is reachable on touch devices too, not just mouse hover
         (operator: "what is meaning of σ"). -->
    <!-- SPOT is the first row of the overlay so every other value
         (TDAY / EXP / DTE / σ) is anchored to the price they're
         derived from. Sign-tinted by day direction (green above
         yesterday's close, red below, cyan when prev_close is
         unknown). Mirrors the top-of-chart SVG SPOT label and the
         dashboard's directional palette. -->
    <div class="payoff-stats">
      {#if spot != null}
        <div class="ps-row">
          <span class="ps-k" bind:this={_psHintAnchor.ltp} role="button" tabindex="0"
                aria-expanded={_psHintOpen.ltp}
                onclick={() => { _psHintOpen.ltp = !_psHintOpen.ltp; }}
                onkeydown={(e) => _psHintKeydown(e, () => _psHintOpen.ltp = !_psHintOpen.ltp)}>LTP
            <InfoHint popup hideButton id="ps-hint-ltp" anchor={_psHintAnchor.ltp} bind:open={_psHintOpen.ltp}
              panel title="LTP" text={spotAnchor?.source === 'futures'
              ? `Spot anchor: ${spotAnchor.contract} (the strategy's actual anchor contract — matches the expiry of its legs, not necessarily the front month). True MCX spot isn't published. Cost-of-carry may differ from a front-month proxy by ₹50-200.`
              : 'Current spot price for the underlying — anchor for every other stat in this overlay'} />
          </span>
          <span class={'ps-v ' + ltpDayClass(spotPct) + ' ' + _spotFlash.classOf('spot')}>{fmtSpot(spot)}</span>
        </div>
        {#if spotPct != null}
          <div class="ps-row">
            <span class="ps-k" bind:this={_psHintAnchor.chg} role="button" tabindex="0"
                  aria-expanded={_psHintOpen.chg}
                  onclick={() => { _psHintOpen.chg = !_psHintOpen.chg; }}
                  onkeydown={(e) => _psHintKeydown(e, () => _psHintOpen.chg = !_psHintOpen.chg)}>Chg %
              <InfoHint popup hideButton id="ps-hint-chg" anchor={_psHintAnchor.chg} bind:open={_psHintOpen.chg}
                panel title="Chg %" text="Spot % change from previous session close" />
            </span>
            <span class={'ps-v ' + ltpDayClass(spotPct) + ' ' + _spotFlash.classOf('chg')}>
              {spotPct >= 0 ? '+' : ''}{spotPct.toFixed(2)}%
            </span>
          </div>
        {/if}
      {/if}
      {#if prevClose != null && Number.isFinite(prevClose) && prevClose > 0}
        <!-- Yesterday's close — anchors the SPOT colour direction and
             gives the operator a quick read on the day's spot drift
             without comparing the SPOT row to a number stored in their
             head. Bloomberg / TWS / Kite all show this. -->
        <div class="ps-row">
          <span class="ps-k" bind:this={_psHintAnchor.close} role="button" tabindex="0"
                aria-expanded={_psHintOpen.close}
                onclick={() => { _psHintOpen.close = !_psHintOpen.close; }}
                onkeydown={(e) => _psHintKeydown(e, () => _psHintOpen.close = !_psHintOpen.close)}>Close
            <InfoHint popup hideButton id="ps-hint-close" anchor={_psHintAnchor.close} bind:open={_psHintOpen.close}
              panel title="Close" text="Previous-session close for the underlying — anchor for today's spot drift" />
          </span>
          <span class="ps-v ps-flat">{fmtSpot(prevClose)}</span>
        </div>
      {/if}
      {#if dayPnl != null}
        <!-- DAY P&L row — sum of today's mark-to-market change across
             enabled candidates. Reconciles with the PositionStrip's
             P∆ chip when the basket covers every position in the
             book. Operator can scan TODAY (lifetime P&L at spot) vs DAY P&L (today's
             intraday move) at a glance. -->
        <div class="ps-row">
          <span class="ps-k" bind:this={_psHintAnchor.dayPnl} role="button" tabindex="0"
                aria-expanded={_psHintOpen.dayPnl}
                onclick={() => { _psHintOpen.dayPnl = !_psHintOpen.dayPnl; }}
                onkeydown={(e) => _psHintKeydown(e, () => _psHintOpen.dayPnl = !_psHintOpen.dayPnl)}>Day P&amp;L
            <InfoHint popup hideButton id="ps-hint-day-pnl" anchor={_psHintAnchor.dayPnl} bind:open={_psHintOpen.dayPnl}
              panel title="Day P&amp;L" text="Today's mark-to-market change on enabled basket positions (baseline-diff Day P&amp;L, live-tick-adjusted). Compare to the PositionStrip's P∆ chip — they match exactly when the basket covers every open position." />
          </span>
          <span class={'ps-v ' + (dayPnl >= 0 ? 'ps-pos' : 'ps-neg')}>
            {fmtMoney(dayPnl)}
          </span>
        </div>
      {/if}
      <!-- P2-B fix (2026-11-29 audit; corrected same day after an
           operator-caught regression): Mark P&L / Mark Adj / Exp P&L
           now suppress when `spot` falls outside the curve's own DATA
           range (`_spotInDataRange`, declared with `curveAtSpot` above)
           — NOT `sMin`/`sMax` (the dart/pill's VISIBLE zoom/pan window;
           an earlier version of this fix wrongly reused that condition
           here too, which hid these off-chart text readouts on a mere
           drag-pan/zoom even though the data was still in-range). Before
           this fix, these text readouts had NO range guard at all: when
           `payoffSpot` falls outside the backend curve's own grid range
           (e.g. a degenerate/fallback spot the backend anchored the grid
           around, while the live front-month price is a real but
           unrelated number), `interpAt()`'s out-of-range behaviour
           (derivativesMath.js) CLAMPS to the nearest grid edge rather
           than returning null — so a real-looking ₹ number kept
           printing here while the dart/pill were already correctly
           hidden (via their own, legitimately view-window-based guard),
           visibly disagreeing with them. -->
      {#if curveAtSpot && _spotInDataRange}
        {#if curveAtSpot.today_value != null}
        <!-- 2026-12-04 FIX (double-count bug): `curveAtSpot.today_value` is
             built from `adjustedPayoff` (see that $derived above), which
             ALREADY has `realizedPnl` baked in — it is the chart's own
             TODAY-curve value, the same one the amber dart's Y-position
             reads. The original "Model P&L = Mark P&L + Mark Adj" edit
             added `realizedPnl` a SECOND time on top of an already-adjusted
             figure. Fix: "Mark P&L" now shows the true PRE-adjustment value
             (subtract the baked-in offset back out, display-only — this
             does not touch `adjustedPayoff`/the drawn curve), and
             "Model P&L" shows `curveAtSpot.today_value` directly — the
             same value the chart's own curve/dart already draws, so the
             two can never visually disagree again. -->
        <div class="ps-row">
          <span class="ps-k" bind:this={_psHintAnchor.pnl} role="button" tabindex="0"
                aria-expanded={_psHintOpen.pnl}
                onclick={() => { _psHintOpen.pnl = !_psHintOpen.pnl; }}
                onkeydown={(e) => _psHintKeydown(e, () => _psHintOpen.pnl = !_psHintOpen.pnl)}>Mark P&amp;L
            <InfoHint popup hideButton id="ps-hint-pnl" anchor={_psHintAnchor.pnl} bind:open={_psHintOpen.pnl}
              panel title="Mark P&amp;L" text={realizedPnl !== 0
              ? `Position lifetime P&amp;L at the current spot (open + closed legs combined), before adjustment. Model P&amp;L row below shows the adjusted figure that matches the dashboard exactly and the chart's own curve.`
              : "Position lifetime P&amp;L at the current spot — Black-Scholes value of all open legs minus entry cost. NOT today's intraday move — use the Day P&amp;L row above for that."} />
          </span>
          <span class={'ps-v ' + (((curveAtSpot?.today_value ?? 0) - realizedPnl) >= 0 ? 'ps-pos' : 'ps-neg')}>
            {fmtMoney((curveAtSpot?.today_value ?? 0) - realizedPnl)}
          </span>
        </div>
        {#if realizedPnl !== 0}
          <!-- "Model P&L" — the chart's own already-adjusted TODAY-curve
               value, read directly, never recomputed. Matches the curve
               and dart by construction (same source), and equals
               Mark P&L + Mark Adj mathematically (Mark P&L above is
               derived as today_value - realizedPnl specifically so this
               identity holds for display, without altering the curve
               itself). The offset itself has two contributions:
                 - realised P&L from closed positions (qty=0)
                 - theoretical-vs-LTP gap on open legs (BS chart
                   pricing drifts from market LTP for illiquid
                   contracts) -->
          <div class="ps-row">
            <span class="ps-k" bind:this={_psHintAnchor.adj} role="button" tabindex="0"
                  aria-expanded={_psHintOpen.adj}
                  onclick={() => { _psHintOpen.adj = !_psHintOpen.adj; }}
                  onkeydown={(e) => _psHintKeydown(e, () => _psHintOpen.adj = !_psHintOpen.adj)}>Model P&amp;L
              <InfoHint popup hideButton id="ps-hint-adj" anchor={_psHintAnchor.adj} bind:open={_psHintOpen.adj}
                panel title="Model P&amp;L" text="Mark P&amp;L adjusted to match the dashboard exactly — includes realised P&amp;L from today's closed positions plus the theoretical-vs-LTP gap on open legs. Same figure as the chart's own TODAY curve at this spot." />
            </span>
            <span class={'ps-v ' + ((curveAtSpot?.today_value ?? 0) >= 0 ? 'ps-pos' : 'ps-neg')}>
              {fmtMoney(curveAtSpot?.today_value)}
            </span>
          </div>
        {/if}
        {/if}
        <!-- Exp P&L readout (C1 invariant, 2026-10-23 fix) — ALWAYS reads
             curveAtSpot.expiry_value, the identical interpolated backend-
             curve value that positions the expiry dart below (same
             `yOf(curveAtSpot.expiry_value)` expression). There is
             deliberately no second, locally-recomputed Exp P&L figure
             here any more — a caller-supplied override previously let
             this number and the dart visually disagree whenever a leg's
             true backend valuation (MCX multi-month scale_ratio,
             calendar-spread time value, or a futures leg's own live LTP)
             differed from a simple per-leg intrinsic-at-spot sum. See
             CLAUDE.md "Payoff chart Exp P&L basis" for the full history. -->
        <div class="ps-row">
          <span class="ps-k" bind:this={_psHintAnchor.expPnl} role="button" tabindex="0"
                aria-expanded={_psHintOpen.expPnl}
                onclick={() => { _psHintOpen.expPnl = !_psHintOpen.expPnl; }}
                onkeydown={(e) => _psHintKeydown(e, () => _psHintOpen.expPnl = !_psHintOpen.expPnl)}>Exp P&amp;L
            <InfoHint popup hideButton id="ps-hint-exp-pnl" anchor={_psHintAnchor.expPnl} bind:open={_psHintOpen.expPnl}
              panel title="Exp P&amp;L" text="Strategy P&amp;L at expiry for the current spot — the same backend-computed curve value the expiry marker (dart) below is plotted at, plus any locked-in realised P&amp;L from closed/expired legs (ADJ)." />
          </span>
          <span class={'ps-v ' + (curveAtSpot.expiry_value >= 0 ? 'ps-pos' : 'ps-neg')}>
            {fmtMoney(curveAtSpot.expiry_value)}
          </span>
        </div>
      {/if}
      {#if dte != null}
        <div class="ps-row">
          <span class="ps-k" bind:this={_psHintAnchor.dte} role="button" tabindex="0"
                aria-expanded={_psHintOpen.dte}
                onclick={() => { _psHintOpen.dte = !_psHintOpen.dte; }}
                onkeydown={(e) => _psHintKeydown(e, () => _psHintOpen.dte = !_psHintOpen.dte)}>DTE
            <InfoHint popup hideButton id="ps-hint-dte" anchor={_psHintAnchor.dte} bind:open={_psHintOpen.dte}
              panel title="DTE" text="Fractional time remaining until the contract's own exchange close (NSE/NFO/BSE/CDS 15:30 IST; MCX 23:30/23:55 DST-aware) — not a flat calendar-day count. Decreases continuously through the trading day and reaches 0 only at the close itself, so on expiry day this reads a fraction of a day, not a full one." />
          </span>
          <span class="ps-v">{dte.toFixed(2)}</span>
        </div>
      {/if}
      {#if ivProxy != null}
        <!-- σ = strategy's implied volatility (annualised, qty-weighted
             across the option legs). Drives Black-Scholes pricing for
             the today curve and the σ-tick spacing on the x-axis. -->
        <div class="ps-row">
          <span class="ps-k" bind:this={_psHintAnchor.iv} role="button" tabindex="0"
                aria-expanded={_psHintOpen.iv}
                onclick={() => { _psHintOpen.iv = !_psHintOpen.iv; }}
                onkeydown={(e) => _psHintKeydown(e, () => _psHintOpen.iv = !_psHintOpen.iv)}>σ <span class="ps-k-hint">IV</span>
            <InfoHint popup hideButton id="ps-hint-iv" anchor={_psHintAnchor.iv} bind:open={_psHintOpen.iv}
              panel title="IV" text="Implied volatility (annualised %) — qty-weighted IV across the option legs" />
          </span>
          <span class="ps-v">{(ivProxy * 100).toFixed(1)}%</span>
        </div>
      {/if}
      {#if legCount != null}
        <div class="ps-row" title="Number of legs in the strategy basket">
          <span class="ps-k">Legs</span>
          <span class="ps-v">{legCount}</span>
        </div>
      {/if}
    </div>

    <!--
      SVG stack wrapper — both SVGs sit absolute inside a
      relatively-positioned box whose dimensions are pinned to
      --chart-h. On viewport rotation (portrait ↔ landscape) the
      wrapper resizes and BOTH SVGs reflow simultaneously, so the
      bg / fg layers stay pixel-aligned. Without the wrapper, the
      fg SVG (absolute top/left/right) could race with the bg SVG
      (relative width:100%) on iOS Safari rotation and end up with
      different effective widths — the garble the operator was
      seeing was the fg curve drifting off the bg coordinate grid.
    -->
    <div class="payoff-svg-stack {_pulse.classOf('payoff')}" class:payoff-snap={_snapTransition}>
    <!-- svelte-ignore a11y_click_events_have_key_events -->
    <!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
    <!-- Payoff SVG: wheel-zoom + drag-pan + click-pin are pointer-native.
         role="application" communicates this to AT; keyboard zoom/pan is
         not practical for this chart type. -->
    <svg viewBox="0 0 {W} {height}" preserveAspectRatio="none"
         class="payoff-svg" class:payoff-panning={pan !== null}
         role="application" aria-label="Option payoff diagram — wheel to zoom, drag to pan, click to pin"
         onwheel={onWheel}
         onpointerdown={onPointerDown}
         onpointerup={onPointerUp}
         onpointermove={onPointerMove}
         onpointerleave={onPointerLeave}
         onclick={onClick}>
      <!-- B2 fix — plot-area clip so curve/fill paths never draw into
           the axis-label padding for the ~3% coverage-tolerance window
           the pinned x-domain allows between a re-pin and the next
           refetch (see _autoXDomain above). Referenced by id from BOTH
           SVGs in this stack (clip-path url() references resolve by
           document-wide id, not scoped to one <svg>), so a single <defs>
           here suffices. -->
      <defs>
        <clipPath id={_clipId}>
          <rect x={PAD_L} y={PAD_T} width={innerW} height={innerH}/>
        </clipPath>
      </defs>
      <!-- Plot-area background tint — first child so it sits behind
           profit/loss shading, grid lines, and payoff curves.
           --chart-bg-tint in app.css. -->
      <rect class="chart-bg" x={PAD_L} y={PAD_T} width={innerW} height={innerH}
            fill="var(--chart-bg-tint)" rx="0"/>
      <!-- Profit / loss shading (under the curves so the lines pop) -->
      <path d={fillProfit} fill="rgba(74,222,128,0.10)" stroke="none" class="data-path" clip-path="url(#{_clipId})"/>
      <path d={fillLoss}   fill="rgba(248,113,113,0.10)" stroke="none" class="data-path" clip-path="url(#{_clipId})"/>

      <!-- Y-axis grid lines only — left-edge tick marks and faint
           numeric labels are gone; the spot-vertical chip column is
           the sole source of P&L axis values. PAD_L tightened so
           the chart uses the recovered horizontal space. -->
      {#each yTicks as t}
        <line x1={PAD_L} x2={W - PAD_R} y1={t.y} y2={t.y}
              class={Math.abs(t.v) < 0.5 ? 'chart-grid-zero' : 'chart-grid-line'}/>
      {/each}

      <!-- X-axis grid — sigma tick lines at every 0.5σ across ±spanSigmas.
           Milestone σ levels (±1σ / ±2σ / ±2.5σ) get color-coded dotted
           verticals + a stacked two-line label (σ-tag above price). The
           color scheme is the classic risk-band gradient: ±1σ emerald
           (~68% containment, "typical move"), ±2σ amber (~95%, "wider
           than typical"), ±2.5σ rose (~98.8%, "tail event"). Non-milestone
           whole-σ ticks keep the subtle steel grid + single-line price.
           Half-σ ticks (0.5, 1.5) are reference grid only.
           The center tick (0σ = spot) draws via the spot-line block below;
           skip it here to avoid overdrawing. -->
      {#each xTicks as xt}
        {@const wholeSigma  = xt.sigma != null && xt.sigma % 1 === 0}
        {@const isCenter    = xt.sigma === 0}
        {@const absSigma    = xt.sigma != null ? Math.abs(xt.sigma) : null}
        {@const isMilestone = absSigma === 1 || absSigma === 2 || absSigma === 2.5}
        {@const mColor      = absSigma === 1   ? 'var(--c-long)'
                            : absSigma === 2   ? 'var(--c-action)'
                            : absSigma === 2.5 ? 'var(--c-short)'
                            : null}
        {#if !isCenter}
          {#if isMilestone}
            <!-- Milestone σ vertical — color-coded dotted line, kept at
                 the LEAST prominent tier per operator request ("make
                 spot most prominent, breakeven prominent, sigma least
                 prominent"). Hairline 0.75px stroke + 0.28 alpha so the
                 σ bands read as a quiet risk-zone reference rather than
                 a structural axis competing with the curves / spot /
                 breakeven lines on top. -->
            <line x1={xt.x} x2={xt.x} y1={PAD_T} y2={height - PAD_B}
                  stroke={mColor} stroke-width="0.75"
                  stroke-dasharray="2 4" stroke-opacity="0.28"/>
          {:else}
            <!-- Neutral grid: even quieter than milestone sigmas — kept
                 deliberately faint so the σ family stays the
                 least-prominent tier. -->
            <!-- A3 (2026-09 audit) — stale rgba(200,216,240,α); alpha
                 preserved. Verified var()/color-mix() resolve correctly
                 in SVG stroke= presentation attributes (same finding as
                 ChartWorkspace.svelte's equivalent sites). -->
            <line x1={xt.x} x2={xt.x} y1={PAD_T} y2={height - PAD_B}
                  stroke={wholeSigma ? 'color-mix(in srgb, var(--algo-slate) 10%, transparent)' : 'color-mix(in srgb, var(--algo-slate) 6%, transparent)'}
                  stroke-width="0.75"
                  stroke-dasharray={wholeSigma ? '2 4' : '1 5'}/>
          {/if}
        {/if}
        {#if isMilestone}
          <!-- Stacked label: colored σ-tag (top) + price (bottom). The
               σ-tag inherits the milestone color so each band reads as a
               single visual unit. -->
          <text x={xt.x} y={height - PAD_B + 12}
                text-anchor="middle"
                fill={mColor}
                font-size="10" font-weight="700"
                style="font-family: var(--font-numeric)">
            {xt.label}
          </text>
          <text x={xt.x} y={height - PAD_B + 25}
                text-anchor="middle"
                fill={mColor}
                font-size="10" font-weight="600"
                style="font-family: var(--font-numeric); font-variant-numeric: tabular-nums">
            {Math.round(xt.s).toLocaleString('en-IN')}
          </text>
        {:else if wholeSigma && !isCenter}
          <!-- Non-milestone whole-σ price label (only renders when
               spanSigmas > 2 so we'd see ±3σ etc; typical default
               spanSigmas=2.5 means every whole-σ is a milestone). -->
          <text x={xt.x} y={height - PAD_B + 14}
                text-anchor="middle"
                fill="#ffffff"
                font-size="11" font-weight="600"
                style="font-family: var(--font-numeric); font-variant-numeric: tabular-nums">
            {Math.round(xt.s).toLocaleString('en-IN')}
          </text>
        {/if}
      {/each}

      <!-- Zero line — solid, slightly stronger than the grid -->
      <line x1={PAD_L} x2={W - PAD_R} y1={zeroY} y2={zeroY}
            stroke="rgba(255,255,255,0.25)" stroke-width="1"/>

      <!-- Net strategy cost annotation — thin dashed amber horizontal at the
           cost/credit level. Debit strategies: line sits below zero (loss zone)
           at −netCost; the breakeven at expiry is exactly where the expiry
           curve crosses this line. Credit strategies: line sits above zero
           (profit zone) at +|netCost| — the max profit if all legs expire OTM.
           Omitted when netCost is zero or out of the chart Y range. -->
      {#if _netCostY != null}
        <line x1={PAD_L} x2={W - PAD_R} y1={_netCostY.y} y2={_netCostY.y}
              stroke="#fbbf24" stroke-width="0.75"
              stroke-dasharray="4 3" stroke-opacity="0.55"
              pointer-events="none"/>
        <text x={W - PAD_R - 2} y={_netCostY.y - 3}
              text-anchor="end"
              fill="#fbbf24" fill-opacity="0.70"
              font-size="9" font-weight="600"
              style="font-family: var(--font-numeric); font-variant-numeric: tabular-nums"
              pointer-events="none">
          {_netCostY.label}
        </text>
      {/if}

      <!-- Breakeven markers — full-height amber vertical line + a
           Kite-style dart at the curve intersection. The LABEL
           itself is NOT rendered here any more — see the dedicated
           foreground-svg block near the Day P&L pill below, and that
           block's own comment for why. (Historical note: an older
           version of this comment said the label sat "pinned ABOVE
           the chart top edge"; the real `pinY` formula below has
           always anchored it to the BASELINE, growing upward INTO
           the plot — the comment was stale, not the code.) -->
      {#each bePins as pin}
        {#if pin.be > sMin && pin.be < sMax}
          {@const bx = xOf(pin.be)}
          <!-- Full-height amber breakeven vertical — middle prominence
               tier. 1.5px stroke at 0.65 alpha sits above the σ band
               grid but quieter than the bright cyan spot line so the
               eye reads spot → breakevens → σ-band in descending
               order of visual weight. -->
          <line x1={bx} x2={bx} y1={PAD_T} y2={height - PAD_B}
                stroke="#fbbf24" stroke-width="1.5"
                stroke-opacity="0.65"
                stroke-dasharray="6 3"/>
          <!-- Breakeven × curve intersection — Kite-style dart at
               (bx, zeroY). Tiny inner pin + a snug halo so the
               marker reads as a quiet secondary anchor under the
               brighter spot dart. -->
          <circle cx={bx} cy={zeroY} r="4"
                  fill="rgba(251, 191, 36, 0.12)"
                  pointer-events="none"/>
          <circle cx={bx} cy={zeroY} r="3.5"
                  fill="none" stroke="#fbbf24" stroke-width="1"
                  stroke-opacity="0.55"
                  pointer-events="none"/>
          <circle cx={bx} cy={zeroY} r="2.25"
                  fill="#fbbf24" stroke="#0c1830" stroke-width="0.75"
                  fill-opacity="0.85"
                  pointer-events="none"/>
        {/if}
      {/each}

      <!-- Time-slice curves (between Today and Expiry) — drawn FIRST
           so the today + expiry anchor curves render on top. Dashed,
           thinner than the anchors, with HSL-interpolated colour
           from amber → sky so the operator reads them as a temporal
           gradient. -->
      {#each intermediatePaths as ip (ip.elapsed)}
        <path d={ip.d} fill="none" stroke={ip.color}
              stroke-width="1" stroke-dasharray="2 2"
              stroke-opacity="0.65" class="data-path" clip-path="url(#{_clipId})"/>
      {/each}
      <!-- Expiry curve (dashed sky) -->
      <path d={pathExpiry} fill="none" stroke="#7dd3fc"
            stroke-width="1.25" stroke-dasharray="4 3" stroke-opacity="0.85"
            class="data-path" clip-path="url(#{_clipId})"/>
      <!-- Today curve (solid amber, primary) -->
      <path d={pathToday}  fill="none" stroke="#fbbf24" stroke-width="1.75"
            class="data-path" clip-path="url(#{_clipId})"/>

      <!-- Spot × today-curve dart — operator: "The one intersection
           point between the spot price line and today's payoff line
           should have the filled circle with outer circle." Two
           concentric circles in the today curve's amber hue so the
           marker ties to its curve. Filled inner + outer ring; halo
           dropped per "outer circle close to inner".
           2026-12-04 fix: `currentPnl` is a documented prop no caller
           has ever actually passed (grepped — zero call sites), so this
           dart never drew. It belongs exactly on the TODAY curve at the
           current spot — the same `curveAtSpot.today_value` the
           "Model P&L" stat row now reads directly — so default to that
           instead of the unwired prop; an explicit `currentPnl` still
           wins if a future caller ever passes one. -->
      {#if (currentPnl ?? curveAtSpot?.today_value) != null && spot >= sMin && spot <= sMax}
        <circle cx={spotX} cy={yOf(currentPnl ?? curveAtSpot?.today_value)} r="6" class="payoff-dart-today"
                fill="none" stroke="#fbbf24" stroke-width="1.25"
                stroke-opacity="0.55"
                pointer-events="none"/>
        <circle cx={spotX} cy={yOf(currentPnl ?? curveAtSpot?.today_value)} r="3" class="payoff-dart-today"
                fill="#fbbf24" fill-opacity="0.85"
                stroke="#0c1830" stroke-width="1"
                pointer-events="none"/>
      {/if}

      <!-- Spot × expiry-curve dart — same two-circle pattern in the
           expiry curve's sky-blue hue so the operator can tell at a
           glance which curve they're reading the value from
           (operator: "Similarly the spot price line and expiry curve
           intersection point"). -->
      {#if curveAtSpot != null && spot >= sMin && spot <= sMax}
        <circle cx={spotX} cy={yOf(curveAtSpot.expiry_value)} r="6" class="payoff-dart-expiry"
                fill="none" stroke="#7dd3fc" stroke-width="1.25"
                stroke-opacity="0.55"
                pointer-events="none"/>
        <circle cx={spotX} cy={yOf(curveAtSpot.expiry_value)} r="3" class="payoff-dart-expiry"
                fill="#7dd3fc" fill-opacity="0.85"
                stroke="#0c1830" stroke-width="1"
                pointer-events="none"/>
      {/if}

      <!-- Spot × REAL (actual-money) current Day P&L dart — violet,
           same two-circle pattern as the amber/sky darts above. Unlike
           those two (both theoretical model-curve values), this one is
           the genuine broker-reported P&L the operator's book shows
           today — `dayPnl` (baseline-diff Day P&L; see its own prop doc).
           Color matches --algo-violet in app.css: chosen to stay visually
           distinct from the amber "today" dart, the sky "expiry" dart,
           and this app's green/red long-short convention (--c-long/
           --c-short), so the operator never mistakes model P&L for the
           real figure. -->
      {#if dayPnlY != null && spot >= sMin && spot <= sMax}
        <circle cx={spotX} cy={dayPnlY} r="6" class="payoff-dart-actual"
                fill="none" stroke="var(--algo-violet, #c084fc)" stroke-width="1.25"
                stroke-opacity="0.55"
                pointer-events="none"/>
        <circle cx={spotX} cy={dayPnlY} r="3" class="payoff-dart-actual"
                fill="var(--algo-violet, #c084fc)" fill-opacity="0.85"
                stroke="#0c1830" stroke-width="1"
                pointer-events="none"/>
      {/if}

      <!-- Spot vertical line — operator: "remove decoration for spot
           price line. but still make more prominent". No dart sits
           on the line itself; instead the line gets a halo (wider
           translucent cyan underneath) + a sharp solid stroke on top
           so it reads as the most prominent structural marker on the
           chart without any pin clutter. Halo glow widens the
           apparent weight without making the inner stroke fat. -->
      {#if spot > sMin && spot < sMax}
        <!-- Halo glow — trimmed to 3 px α 0.10 per operator: "make
             the spot price line and darts less prominent". -->
        <line x1={spotX} x2={spotX} y1={PAD_T} y2={height - PAD_B}
              stroke="#22d3ee" stroke-width="3"
              stroke-opacity="0.10"
              pointer-events="none"/>
        <!-- Inner solid stroke — thinner + lower alpha so the
             spot line reads as a quieter reference. -->
        <line x1={spotX} x2={spotX} y1={PAD_T} y2={height - PAD_B}
              stroke="#22d3ee" stroke-width="1.25" stroke-opacity="0.65"/>
      {/if}

      <!-- Y-axis labels — left-edge, horizontal. One label per yTicks
           entry (including the zero row). No navy-rect chip or border;
           labels sit just outside the plot area on a clean background.
           text-anchor="end" anchors the right edge of each label to
           PAD_L-6 so labels hug the plot frame without overlapping it.
           Convention: TradingView / IBKR / Sensibull all use horizontal
           left-edge P&L axis labels. -->
      {#each yTicks as t}
        {#if t.y > PAD_T + 8 && t.y < height - PAD_B - 8}
          <text x={PAD_L - 6} y={t.y + 4}
                text-anchor="end"
                transform="rotate(-45 {PAD_L - 6} {t.y + 4})"
                fill="#ffffff"
                font-size="11" font-weight="600"
                style="font-family: var(--font-numeric); font-variant-numeric: tabular-nums">
            {_axisFmt(t.v)}
          </text>
        {/if}
      {/each}

      <!-- Spot-price pill and Exp P&L pill moved to the FOREGROUND
           svg (.payoff-svg-fg, below) — 2026-11-27, same-day follow-up,
           operator: "the current underlying price shown with
           background and border in payoff chart is not clearly
           visible, may be because of background." Root cause,
           confirmed via rendered screenshots at several spot/P&L
           combinations: this bg svg (z-index 1) draws BELOW the fg
           svg (z-index 4), which repaints the today/expiry/
           intermediate-DTE curves and all three darts on top of
           EVERYTHING in this layer — including these two pills and
           their navy masks. Whenever a curve's y-value at spotX
           happened to land near a pill's fixed top/bottom band (a
           routine case, not an edge case — e.g. any position with a
           sizeable profit or loss pushes the today/expiry curve
           toward the chart's own y-extremes), the curve or the
           vertical spot-reference line painted straight across the
           pill's fill/border/digits, exactly the "not clearly
           visible... because of background" symptom reported. The
           mask rect sitting a layer below a layer that is itself
           ABOVE it cannot block anything. Fix: render both pills as
           the LAST children of the fg svg instead, so they always
           paint after every curve/dart/vertical-line in BOTH svgs —
           guaranteed on top regardless of where the current price or
           P&L value happens to fall. No fill/border/hue change was
           needed or made; see the pills' own comments in the fg svg
           below for the full styling rationale (unchanged from the
           earlier-today "distinct Payoff pill colour schemes" commit). -->

      <!-- Hover crosshair — vertical line only; SPOT/TDAY/EXP values
           are rendered in the HTML .chart-tooltip overlay below,
           matching ChartWorkspace's popup approach so both chart
           surfaces share the same canonical styling. Canonical shared
           component (ChartCrosshair.svelte) — this used to be its own
           white/solid line (rgba(255,255,255,0.20), no dash, no dot);
           now adopts the same amber/dashed look as every other chart.
           showDot is explicitly false here: this bg <svg> uses
           preserveAspectRatio="none" (a circle would render as a
           squashed ellipse, not a dot), the payoff curve is
           multi-line so no single curve-y value corresponds to the
           pointer position, and the existing payoff-stats hover
           overlay already marks SPOT/TDAY/EXP values at this x — a
           second dot here would be redundant, not additive. -->
      {#if hover}
        <ChartCrosshair
          x={hover?.x} y={null}
          bounds={{ top: PAD_T, bottom: height - PAD_B, left: PAD_L, right: W - PAD_R }}
          mode="vertical"
          showDot={false}
        />
      {/if}
    </svg>
    <!-- Foreground SVG — just the curves + the live spot dot,
         redrawn ON TOP of the .payoff-stats overlay so the curve
         reads through the panel while text labels (breakeven
         chips, σ ticks, price values) stay underneath. Same
         viewBox / dimensions as the bg SVG so coords align. No
         event handlers + pointer-events:none so hover / zoom /
         pan stay on the bg SVG; this layer is purely visual. -->
    <svg viewBox="0 0 {W} {height}" preserveAspectRatio="none"
         class="payoff-svg-fg"
         aria-hidden="true"
         pointer-events="none">
      {#each intermediatePaths as ip (ip.elapsed)}
        <path d={ip.d} fill="none" stroke={ip.color}
              stroke-width="1" stroke-dasharray="2 2"
              stroke-opacity="0.65" class="data-path" clip-path="url(#{_clipId})"/>
      {/each}
      <path d={pathExpiry} fill="none" stroke="#7dd3fc"
            stroke-width="1.25" stroke-dasharray="4 3" stroke-opacity="0.85"
            class="data-path" clip-path="url(#{_clipId})"/>
      <path d={pathToday}  fill="none" stroke="#fbbf24" stroke-width="1.75"
            class="data-path" clip-path="url(#{_clipId})"/>
      <!-- Foreground spot × today-curve dart — amber (today curve hue).
           Re-painted on the fg layer so the marker sits cleanly on
           top of the curves regardless of paint order.
           2026-12-04 fix: see the background-layer dart above for why
           this defaults to `curveAtSpot.today_value` instead of the
           never-wired `currentPnl` prop. -->
      {#if (currentPnl ?? curveAtSpot?.today_value) != null && spot >= sMin && spot <= sMax}
        <circle cx={spotX} cy={yOf(currentPnl ?? curveAtSpot?.today_value)} r="6" class="payoff-dart-today"
                fill="none" stroke="#fbbf24" stroke-width="1.25"
                stroke-opacity="0.55"
                pointer-events="none"/>
        <circle cx={spotX} cy={yOf(currentPnl ?? curveAtSpot?.today_value)} r="3" class="payoff-dart-today"
                fill="#fbbf24" fill-opacity="0.85"
                stroke="#0c1830" stroke-width="1"
                pointer-events="none"/>
      {/if}
      <!-- Foreground spot × expiry-curve dart — sky-blue (expiry hue). -->
      {#if curveAtSpot != null && spot >= sMin && spot <= sMax}
        <circle cx={spotX} cy={yOf(curveAtSpot.expiry_value)} r="6" class="payoff-dart-expiry"
                fill="none" stroke="#7dd3fc" stroke-width="1.25"
                stroke-opacity="0.55"
                pointer-events="none"/>
        <circle cx={spotX} cy={yOf(curveAtSpot.expiry_value)} r="3" class="payoff-dart-expiry"
                fill="#7dd3fc" fill-opacity="0.85"
                stroke="#0c1830" stroke-width="1"
                pointer-events="none"/>
      {/if}
      <!-- Foreground spot × actual Day P&L dart — violet (--algo-violet),
           the real broker-reported current P&L. Re-painted on the fg
           layer for the same reason as the two darts above. -->
      {#if dayPnlY != null && spot >= sMin && spot <= sMax}
        <circle cx={spotX} cy={dayPnlY} r="6" class="payoff-dart-actual"
                fill="none" stroke="var(--algo-violet, #c084fc)" stroke-width="1.25"
                stroke-opacity="0.55"
                pointer-events="none"/>
        <circle cx={spotX} cy={dayPnlY} r="3" class="payoff-dart-actual"
                fill="var(--algo-violet, #c084fc)" fill-opacity="0.85"
                stroke="#0c1830" stroke-width="1"
                pointer-events="none"/>
      {/if}

      <!-- Z-layer 11: Spot price — operator: "remove chip for break
           even text decoration. add it to spot price." Cyan pill
           centered on the spot vertical, identical shape to the
           breakeven pill the chart used to wear. Navy backing
           rect masks any σ tick label or curve segment behind it.
           Z-order (2026-11-27, same day) — this pill (and the Exp
           P&L pill below) used to live in the BACKGROUND svg, where
           the today/expiry curves and the vertical spot line — all
           redrawn in THIS foreground svg, which paints on top of the
           whole background layer — could cut straight across the
           pill's fill, border or digits whenever the curve's value
           at spotX landed near the pill's fixed top/bottom band.
           Moving the pill here, as the LAST element painted in the
           LAST (topmost) svg layer, guarantees it is never occluded
           by a curve, dart or the vertical spot line, regardless of
           where the current price or P&L value falls.
           Fill/border scheme, final (2026-11-27, revised again
           2026-11-28 — the standing instruction this file already
           records on the Exp P&L pill below, "a genuinely different
           background scheme from the top pill, not just a shade
           variant," was found to have been violated by the
           intermediate fix this paragraph used to describe).
           History: the ORIGINAL version (solid bright `#22d3ee` fill +
           dark `#0c1830` text + a near-white 0.85-opacity 1.5px rim)
           read, in a real rendered screenshot, as a flat blob — the
           rim sat too close in lightness to the bright fill to
           register as an edge. The fix that followed solved that by
           copying the Exp P&L pill's own translucent-wash recipe
           outright (soft tinted fill + full-brightness border + full-
           brightness text, just swapped to the cyan hue) — which
           fixed the contrast but reintroduced the OTHER standing
           complaint from the other direction: the two pills became
           structurally identical, differing only by hue (cyan ≈190°
           vs sky ≈199° — two adjacent light blues), i.e. exactly the
           "shade variant" the operator had already rejected once.
           This version keeps the pill itself a SOLID opaque `--algo-
           cyan` fill with dark `#0c1830` text — a real lightness jump
           against both the fill (dark-on-bright) and the surrounding
           dark chart background (bright-on-dark) — which is a
           genuinely different CONSTRUCTION from the Exp P&L pill's
           glassy wash-fill/bright-text pill below, not merely a
           different hue. This is also the SAME solid-accent +
           dark-navy-foreground pairing app.css already uses for a
           lit/"on" control state (`--btn-buy-on-fg`/`--btn-sell-on-
           fg`/`--btn-amber-on-fg`/`--btn-sky-on-fg`, all `#0c1830`),
           so it is a proven-legible pattern elsewhere in this
           codebase, not a new guess.
           A dark stroke drawn directly on the pill's own edge would
           reproduce the SAME invisible-rim failure in reverse —
           `#0c1830` sitting right next to the `#0d1829` navy mask
           immediately outside it is nearly the identical colour, so
           the border would vanish into the backdrop the exact way the
           original white rim vanished into the bright fill. The
           border is instead a SEPARATE ring element
           (`.payoff-spot-pill-ring`, just below), drawn 2 units
           outside the pill with a navy gap on both sides — against
           the mask on its outside, against the solid pill fill on its
           inside — so the bright cyan ring is visibly distinct from
           both neighbours, never blended into either.
           Cyan is kept as the fill/ring hue because cyan still means
           "spot/current price" everywhere else on this chart (the
           spot vertical line, the spot flash, the LTP chip); only the
           FILL TREATMENT changes from the Exp P&L pill below, not
           what the colour means.
           `vector-effect="non-scaling-stroke"` on the ring — this SVG
           uses `preserveAspectRatio="none"`, so the two axes scale
           independently; without this, a 1.5-unit stroke can render
           thinner than 1 real CSS px on a narrow mobile viewport (or
           thicker in fullscreen), rather than a constant visual
           weight. `.payoff-spot-pill`/`-pill-ring`/`-pill-text`
           classes are selector hooks for Playwright
           `getComputedStyle` assertions only — every other SVG
           element in this chart is styled via inline presentation
           attributes, not CSS classes, and that convention is kept
           here; the classes carry no `<style>` rule of their own.
           Number format (2026-11-28, same-day follow-up — operator:
           the spot label should show comma separators, matching the
           Day P&L / Exp P&L pills' own numbers). Was `spot.toFixed(0)`
           — a plain rounded integer with no grouping at all (e.g.
           "98150"). Now `aggFmt(spot)` — the same shared helper
           `fmtMoney()` already uses for the two P&L pills (just
           without the `₹` prefix those pills prepend, matching this
           pill's own existing no-prefix convention). `aggFmt` applies
           the identical 0-decimals-at-this-magnitude rule `.toFixed(0)`
           already did (prices here are always ≥100), and additionally
           adds en-IN comma grouping (e.g. "98,150"). `spotChipW`
           below already sizes itself from the label string's own
           length, so the wider comma-bearing text is accounted for
           automatically — no separate width change was needed. Colour
           and shape are unchanged; this is a formatting-only edit. -->
      {#if spot > 0 && spot > sMin && spot < sMax}
        {@const spotLabel = aggFmt(spot)}
        {@const spotChipW = spotLabel.length * 8 + 14}
        {@const spotChipH = 18}
        {@const spotChipY = PAD_T + 3}
        <!-- Navy mask underneath — sized to also host the ring's navy
             gap below, not just a thin 1px halo. Masks any σ label or
             curve segment behind it too. -->
        <rect x={spotX - spotChipW / 2 - 4} y={spotChipY - 4}
              width={spotChipW + 8} height={spotChipH + 8} rx="7"
              fill="#0d1829"/>
        <!-- Bright cyan ring — the pill's visible border, deliberately
             a separate element with a navy gap on both sides (see the
             "Fill/border scheme" comment above for why a stroke drawn
             on the pill itself would have vanished into the mask). -->
        <rect class="payoff-spot-pill-ring"
              x={spotX - spotChipW / 2 - 2} y={spotChipY - 2}
              width={spotChipW + 4} height={spotChipH + 4} rx="5"
              fill="none"
              stroke="var(--algo-cyan, #22d3ee)" stroke-width="1.5"
              vector-effect="non-scaling-stroke"/>
        <!-- Solid opaque cyan pill — dark navy text for contrast
             against the bright fill (see the comment above). -->
        <rect class="payoff-spot-pill"
              x={spotX - spotChipW / 2} y={spotChipY}
              width={spotChipW} height={spotChipH} rx="4"
              fill="var(--algo-cyan, #22d3ee)"/>
        <text class="payoff-spot-pill-text" x={spotX} y={spotChipY + spotChipH / 2 + 4}
              text-anchor="middle"
              fill="#0c1830"
              font-size="12" font-weight="800"
              style="font-family: var(--font-numeric); font-variant-numeric: tabular-nums">
          {spotLabel}
        </text>
      {/if}

      <!-- Exp P&L pill — bottom of chart, near the current-price line
           (2026-11-26, operator: mirror the spot-price pill's shaded
           decoration for Exp P&L, at the bottom). Reads
           `curveAtSpot.expiry_value` directly — the identical value
           the Exp P&L stat row and the expiry dart's own y-position
           already use (C1 invariant, see CLAUDE.md "Payoff chart Exp
           P&L basis") — no second, independently-computed figure.
           History (2026-11-26 through 2026-11-28, prior to this
           change): this pill cycled between the spot pill's solid
           construction (rejected as a "shade variant" — cyan vs sky
           are two near-identical light blues) and the app's
           translucent "info pill" wash convention (sky-tinted fill +
           bright sky border/text), which is where it settled as of
           2026-11-28 morning. See the SPOT pill's own "Fill/border
           scheme, final" comment above for the full back-and-forth.
           2026-11-28 (this change, operator: the pill's loss/profit
           states must render in two DIFFERENT colours — gold for a
           loss, a distinct colour for a profit, never the same colour
           for both — AND the pill's shape/style should match the
           spot-price pill's construction, not the translucent wash).
           Construction now mirrors the spot pill EXACTLY: a navy mask
           with the SAME 4px outset (hosts the ring's gap, same as the
           spot pill), a SOLID opaque pill fill (not a wash), dark
           `#0c1830` text, and a SEPARATE ring element 2 units outside
           the pill with a navy gap on both sides — a stroke drawn on
           the pill's own edge would blend into the `#0d1829` navy
           mask the identical way the spot pill's original rim
           vanished into its own bright fill (see that pill's own
           comment for the full root-cause history).
           Colour is sign-driven, computed from the SAME
           `curveAtSpot.expiry_value` this pill already reads — no
           second comparison, no second figure.
           2026-11-28, second follow-up (operator: the two pills should
           look SIMILAR overall — same background/border treatment —
           with only a MINOR variation, not a drastically different
           scheme; a prior version of this fix used `--algo-orange`,
           which was too far a hue shift). A LOSS (`< 0`) now fills a
           LIGHTER TINT of amber (`--algo-amber-text`, #fde68a) — the
           app's own existing "lighter tint for text on a coloured bg"
           token for this exact hue family, repurposed here as a fill.
           Construction (solid fill, dark text, separate ring) is
           otherwise byte-identical to the Day P&L pill's own, always-
           gold `--algo-amber` (#fbbf24) fill, stacked 27px above (see
           its own comment below) — the two pills are now a minor
           shade apart within the SAME gold family, not two visually
           unrelated designs, while still staying distinguishable at a
           glance (pale gold vs. bright gold).
           A PROFIT (`>= 0`) fills green (`--c-long`) — UNCHANGED
           throughout every revision of this fix. Still the SAME
           colour this exact value already renders in, one row up, in
           the Exp P&L stat-overlay row (`.ps-v.ps-pos`); reused per
           the operator's own instruction to keep the pill's existing
           profit colour rather than invent a new one. The two states
           are therefore never the same colour.
           Sky is no longer used for this pill's FILL. It remains the
           chart-wide meaning for the expiry curve stroke, the expiry
           dart and the legend dart below, none of which this change
           touches.
           2026-11-28, third follow-up — a `%` companion (operator:
           BOTH bottom-of-spot-line pills must show a percentage, not
           just the ₹ amount; the Day P&L pill already did via
           `dayPnlPct`, this one didn't). `expPnlPct` is `curveAtSpot.
           expiry_value ÷ |expPnlCostBasis|` — the ₹ numerator is the
           SAME single-sourced value this pill's text already reads
           (C1 invariant; never a second, independently-computed Exp
           P&L figure), and `expPnlCostBasis` is a plain denominator
           number the caller supplies (`+page.svelte`'s
           `candidatesExpCostBasis`, Σ |avg_cost × qty| over the same
           enabled-leg basket) — see that prop's own doc above for why
           the ratio is computed HERE rather than passed in whole.
           `fmtExpPnlPillLabel()` renders "₹98,150 (+12.34%)", mirroring
           `fmtDayPnlPillLabel()`'s shape. null `expPnlPct` (no usable
           cost basis) renders ₹ only, never a fabricated 0%.
           `payoff-exp-pill--loss`/`--profit` are sign-modifier classes
           via Svelte's `class:` directive (kept separate from the
           static `class="payoff-exp-pill"` attribute so every
           existing `class="payoff-exp-pill"` string match still
           resolves) — selector hooks for Playwright only, carrying no
           `<style>` rule of their own, same convention as the other
           pills' class hooks.
           Z-order (2026-11-27) — moved here from the background svg
           for the identical reason as the spot pill above: this
           foreground svg's own today/expiry curves could otherwise
           paint straight across this pill. See the spot pill's
           comment above for the full root-cause writeup. -->
      {#if curveAtSpot != null && curveAtSpot.expiry_value != null && spot >= sMin && spot <= sMax}
        {@const expPnlPct = (expPnlCostBasis != null && Math.abs(expPnlCostBasis) > 0)
          ? (curveAtSpot.expiry_value / Math.abs(expPnlCostBasis)) * 100
          : null}
        {@const expLabel = fmtExpPnlPillLabel(curveAtSpot.expiry_value, expPnlPct)}
        {@const expChipW = expLabel.length * 8 + 14}
        {@const expChipH = 18}
        {@const expChipY = height - PAD_B - expChipH - 3}
        {@const expIsLoss = curveAtSpot.expiry_value < 0}
        {@const expFillVar = expIsLoss ? 'var(--algo-amber-text, #fde68a)' : 'var(--c-long, #4ade80)'}
        <!-- Tone-down follow-up (2026-11-29, operator: "too
             overpowering" — the solid, fully-saturated fill + a
             full-strength matching ring + bold text, stacked with
             the Day P&L pill right above, read as too visually loud).
             `expRingVar` reuses the app-wide soft-border tokens
             (`--algo-amber-border`/`--algo-green-border`, both an
             existing 0.55-alpha variant of this exact hue — not a new
             colour) in place of the previous full-strength
             `expFillVar` on the ring, and `fill-opacity="0.88"` below
             softens the pill's own fill slightly. See the Day P&L
             pill's own comment for the measured contrast numbers —
             all of them stay comfortably above WCAG's 4.5:1 normal-
             text floor at 0.88, and the breakeven label's own white-
             fill contrast against this slightly darker pill actually
             IMPROVES, not regresses. Construction (mask, separate
             ring, solid fill + dark text) is otherwise unchanged from
             the spot pill's own, untouched reference design. -->
        <rect x={spotX - expChipW / 2 - 4} y={expChipY - 4}
              width={expChipW + 8} height={expChipH + 8} rx="7"
              fill="#0d1829"/>
        <!-- Softened ring (see tone-down comment above) — a separate
             element with a navy gap on both sides, same reasoning as
             the spot pill's own ring. Colour follows the sign (gold
             for a loss, green for a profit); stroke-width trimmed
             1.5 → 1.25 as a further, modest de-emphasis. -->
        <!-- Low-light legibility follow-up (2026-11-30, operator: the
             pills "are visible in light properly. In no light
             condition, they are hard to read"). The 2026-11-29
             tone-down went to 0.88 opacity / a 0.55-alpha ring
             specifically to fix "too overpowering" in normal/bright
             viewing — but that same softening reads as too low-
             contrast in a dark room. This is a moderate middle ground,
             not a full revert: opacity 0.88 → 0.96 and ring stroke-
             width 1.25 → 1.4, while KEEPING the softer 0.55-alpha ring
             hue (not the spot pill's full-strength cyan-equivalent) —
             the colour itself stays toned down, only the
             opacity/weight move back up. -->
        {@const expRingVar = expIsLoss ? 'var(--algo-amber-border, rgba(251,191,36,0.55))' : 'var(--algo-green-border, rgba(74,222,128,0.55))'}
        <rect class="payoff-exp-pill-ring"
              class:payoff-exp-pill--loss={expIsLoss}
              class:payoff-exp-pill--profit={!expIsLoss}
              x={spotX - expChipW / 2 - 2} y={expChipY - 2}
              width={expChipW + 4} height={expChipH + 4} rx="5"
              fill="none"
              stroke={expRingVar} stroke-width="1.4"
              vector-effect="non-scaling-stroke"/>
        <!-- Pill fill — dark navy text for contrast against the
             bright fill, same pairing as the spot pill. `fill-
             opacity="0.96"` (raised from 0.88, see low-light comment
             above); the fill COLOUR itself (loss/profit hue) is
             unchanged. -->
        <rect class="payoff-exp-pill"
              class:payoff-exp-pill--loss={expIsLoss}
              class:payoff-exp-pill--profit={!expIsLoss}
              x={spotX - expChipW / 2} y={expChipY}
              width={expChipW} height={expChipH} rx="4"
              fill={expFillVar} fill-opacity="0.96"/>
        <text class="payoff-exp-pill-text" x={spotX} y={expChipY + expChipH / 2 + 4}
              text-anchor="middle"
              fill="#0c1830"
              font-size="12" font-weight="700"
              style="font-family: var(--font-numeric); font-variant-numeric: tabular-nums">
          {expLabel}
        </text>
      {/if}

      <!-- Z-layer 13: Day P&L — gold pill at the bottom of the spot
           vertical line, stacked directly ABOVE the Exp P&L pill
           (2026-11-28, operator request confirmed via AskUserQuestion:
           a static, non-animated gold decoration at the bottom of the
           spot-price line showing TODAY's Day P&L in ₹ and %, styled
           to match the spot-price pill's CURRENT construction — solid
           opaque fill + dark navy text + a separate ring border — not
           the Exp P&L pill's translucent-wash style above).

           ₹ value: `dayPnl` — the IDENTICAL baseline-diff Day P&L
           (`candidatesDayPnl` in +page.svelte: Σ `baseDayPnlForPosition`
           over the enabled basket legs) the DAY P&L stat-overlay row
           above and the violet dart already read. No second,
           independently-computed figure — CLAUDE.md "Frontend Day P&L
           SSOT" / `baseDayPnlForPosition`.
           % value: `dayPnlPct` — Σ day P&L ÷ Σ |prev_close × qty| over
           that SAME enabled-leg set, computed by the caller via the
           shared `dayChangePct()` helper (nav.js) every other Day P&L %
           in the app already uses (PositionStrip's P∆ chip,
           portfolioStore.svelte.js rollups, Pulse's `day_pnl_pct`
           column). null → renders ₹ only; never a fabricated 0%.

           Gold = `--algo-amber` (#fbbf24) — this app's documented algo
           palette has no separate "gold" token; amber IS the palette's
           action/gold accent (see CLAUDE.md "Algo palette"), already
           used throughout this very chart (today curve, breakeven
           markers, net-cost line). Reused, not invented. Kept constant
           regardless of the Day P&L's own sign — it identifies THIS
           decoration, it does not double as this app's green/red
           profit-loss colour code (see `fmtDayPnlPillLabel` above: the
           sign is carried as plain "+"/"-" text instead).

           Construction mirrors the spot pill's exactly: a SOLID opaque
           fill (not a translucent wash) + dark `#0c1830` text + a
           SEPARATE ring element 2 units outside the pill with a navy
           gap on both sides — a stroke drawn on the pill's own edge
           would blend into the `#0d1829` navy mask the identical way
           the spot pill's original rim vanished into its own bright
           fill (see the spot pill's own "Fill/border scheme, final"
           comment above for the full root-cause history). Static: no
           flash/pulse class and no CSS transition of its own — it
           simply repaints on every refetch, like the spot/Exp pills.

           Position: re-derives the Exp pill's own `expChipY` formula
           independently (Svelte `{@const}` is scoped to its own
           `{#if}` block, so it can't be read from this sibling block) —
           keep the two formulas in sync if the Exp pill's height/margin
           above ever changes. Stacked far enough above Exp's chip-top
           that the two pills' navy masks (4px outset here, matching the
           spot pill — and, since 2026-11-28, ALSO matching the Exp
           pill's own mask, which adopted the same 4px outset when it
           moved to the spot pill's solid construction) clear each
           other with a 1px gap — never overlapping the spot pill at
           the opposite end of the line for any chart height a real
           caller uses. Separately: when the Exp pill above is showing
           a LOSS, it fills a LIGHTER TINT of amber (`--algo-amber-
           text`, #fde68a), not this pill's own base `--algo-amber`
           (#fbbf24) — a deliberate, confirmed choice. Two rounds: the
           first used `--algo-amber` for both (collided, fixed to
           `--algo-orange`, which the operator then said was too far a
           hue shift — "look SIMILAR overall... only a MINOR
           variation"); this is the settled shade-of-the-same-colour
           version. See the Exp pill's own comment above for the full
           history. This pill's own colour is unaffected by, and does
           not need to match, the Exp pill's. -->
      {#if dayPnl != null && spot > sMin && spot < sMax}
        {@const dayLabel = fmtDayPnlPillLabel(dayPnl, dayPnlPct)}
        {@const dayChipW = dayLabel.length * 8 + 14}
        {@const dayChipH = 18}
        {@const dayChipY = (height - PAD_B - 18 - 3) - 27}
        <!-- Navy mask underneath — same 4px outset as the spot pill's
             own mask (see that pill's comment above for why a wider
             outset is needed here than the Exp pill's 1px wash mask). -->
        <rect x={spotX - dayChipW / 2 - 4} y={dayChipY - 4}
              width={dayChipW + 8} height={dayChipH + 8} rx="7"
              fill="#0d1829"/>
        <!-- Tone-down follow-up (2026-11-29, operator: "too
             overpowering", same ask as the Exp P&L pill's own comment
             above). Ring colour switched from the full-strength
             `--algo-amber` to the app-wide soft-border token
             `--algo-amber-border` (an existing 0.55-alpha variant of
             the identical hue, not a new colour), stroke-width
             trimmed 1.5 → 1.25, and the pill fill below gets
             `fill-opacity="0.88"`. Measured contrast (WCAG sRGB
             formula, blending the 88%-opacity amber fill against the
             `#0d1829` navy mask it sits on): dark-navy pill text
             5.15:1 (was 5.71:1 at full opacity) — still comfortably
             above the 4.5:1 normal-text floor. The breakeven label's
             own white fill reads BETTER against this slightly darker
             pill, not worse: 1.45:1 vs the prior 1.30:1 (that number
             was already below 3:1 before this change too — the dark
             halo, unaffected by this fix, carries the real legibility
             burden there either way; see the breakeven label's own
             comment for that full accounting). Font-weight trimmed
             800 → 700, the same reduction applied to the Exp P&L
             pill's text. Construction (mask, separate ring, solid
             fill + dark text) is otherwise unchanged from the spot
             pill's own, untouched reference design. -->
        <!-- Low-light legibility follow-up (2026-11-30) — same
             moderate middle-ground bump as the Exp P&L pill above:
             opacity 0.88 → 0.96, ring stroke-width 1.25 → 1.4, ring
             hue left at the softer 0.55-alpha token. See that pill's
             own comment for the full reasoning. -->
        <rect class="payoff-day-pnl-pill-ring"
              x={spotX - dayChipW / 2 - 2} y={dayChipY - 2}
              width={dayChipW + 4} height={dayChipH + 4} rx="5"
              fill="none"
              stroke="var(--algo-amber-border, rgba(251,191,36,0.55))" stroke-width="1.4"
              vector-effect="non-scaling-stroke"/>
        <!-- Pill fill — dark navy text for contrast against the
             bright fill, same pairing as the spot pill. `fill-
             opacity="0.96"` (raised from 0.88, see low-light comment
             above); the fill COLOUR itself is unchanged. -->
        <rect class="payoff-day-pnl-pill"
              x={spotX - dayChipW / 2} y={dayChipY}
              width={dayChipW} height={dayChipH} rx="4"
              fill="var(--algo-amber, #fbbf24)" fill-opacity="0.96"/>
        <text class="payoff-day-pnl-pill-text" x={spotX} y={dayChipY + dayChipH / 2 + 4}
              text-anchor="middle"
              fill="#0c1830"
              font-size="11" font-weight="700"
              style="font-family: var(--font-numeric); font-variant-numeric: tabular-nums">
          {dayLabel}
        </text>
      {/if}

      <!-- Breakeven LABEL text, moved here from the background svg
           (2026-11-28, operator: the Exp P&L and Day P&L pills must
           sit BEHIND the breakeven label — it must never be
           obscured/covered by either pill). Root cause: `bePins`'s
           own `pinY = (height - PAD_B) - 6` anchors the label to the
           chart BASELINE, growing UPWARD into the plot from there
           (see the bePins derivation's own comment) — directly into
           the exact vertical band the Exp P&L pill (`expChipY` ≈
           baseline−21) and Day P&L pill (`dayChipY` ≈ baseline−48)
           occupy, not near the chart's top edge as an older, since-
           corrected comment on the background block used to claim.
           When a breakeven coincides with (or sits near) the current
           spot — the exact fixture every Playwright spec in this
           suite already uses, `breakevens: [spot]` — the vertical
           line and its label land at the SAME x as the pills too.
           The dashed vertical line and the three dart circle markers
           stay in the BACKGROUND svg (`.payoff-svg`), unchanged — only the
           label TEXT moves. There is no background copy of the text
           left behind: rendering it twice would double-paint the
           stroke halo and give the label two render sites, which
           this file's C1-invariant convention (one render site per
           value) explicitly rejects elsewhere.
           Placed as the LAST children of this foreground svg — AFTER
           the Exp P&L and Day P&L pills above, so the label paints on
           top of both of them. The SPOT pill does NOT need to move:
           it sits at `spotChipY = PAD_T + 3` (y≈17 at this
           component's real 320px height), spanning only its own
           18px-tall chip. Even after the Y-position follow-up below
           moved this label's own anchor up to clear the pills (worst
           case, an 11-character price label reaching up to roughly
           y≈130 at that same height — see the `bePins` derivation's
           own comment for the exact numbers), that worst-case top
           edge still sits well below the spot pill's own bottom edge
           (≈35) — the two still can never intersect, so the spot
           pill keeps its existing, unaffected on-top relationship
           with this label.
           Correction to an earlier version of this comment: `.payoff-
           stats` is actually `z-index: 3`, BELOW the foreground svg's
           `z-index: 4` — the foreground svg's own opening-tag comment
           says curves/darts are deliberately redrawn ON TOP of
           `.payoff-stats` (so the curve line reads clean through the
           panel), while TEXT LABELS are meant to stay underneath it.
           Moving this label into the foreground svg DOES put it above
           `.payoff-stats` in z-order, a real departure from that
           stated rule for text labels specifically.
           Second correction (2026-11-28, Y-position follow-up — see
           the `bePins` derivation's own comment above for the full
           reasoning): this label is NO LONGER anchored to the chart
           BASELINE. It moved up to clear both pills, which brings it
           meaningfully closer to `.payoff-stats`'s own top-left
           corner than before. At this component's real deployed
           height (320px, non-fullscreen, 1:1 viewBox-to-CSS scale) a
           long breakeven price label (worst case, an 11-character
           "1,25,000.00"-style value) can now reach to roughly y≈130
           CSS px, while `.payoff-stats` can extend to roughly y≈180
           CSS px when every stat row is present — these ranges
           genuinely overlap, more so than the old baseline-anchored
           position did (which was already borderline close in the
           same worst case). This is NOT a legibility problem — the
           white fill + dark-navy halo this label already uses reads
           fine against `.payoff-stats`'s own dark translucent
           background too — only a visual-crowding one, and only when
           BOTH conditions hold: a long price label AND it lands on
           the chart's left side (where `.payoff-stats` sits) AND the
           stat panel is showing most of its optional rows. In
           fullscreen mode the SVG stretches non-uniformly (`.fs-card-
           on`'s CSS height overrides `--chart-h`, while the viewBox
           stays the same `height` prop value), which SPREADS this
           label's viewBox-unit position across more CSS pixels,
           making the overlap less likely there, not more. Flagged
           and left unresolved — out of scope for this positional fix,
           which was asked to clear the PILLS specifically. The
           existing Playwright non-intersection test for this label
           and `.payoff-stats` could not be exercised against a real
           rendered label when this was written, for a separate,
           already-documented reason (see that test's own comment) —
           so this risk is reasoned from measured CSS values, not
           confirmed empirically either way. -->
      <!-- Colour (2026-11-28, same-day follow-up — operator: the label
           must stay clearly legible against whatever sits behind it,
           not just on top of it in z-order — specifically the Exp
           P&L / Day P&L pills' own gold and green fills now that this
           label paints over them). The fill changed from amber
           (`#fbbf24`) to WHITE; the dark-navy stroke halo (`#0c1830`,
           width 3, `paint-order="stroke fill"` so it paints BEHIND
           the fill) is unchanged — it already carried the real
           legibility burden against a bright background, and nothing
           about it needed to change. No single flat fill contrasts
           well against every surface this label can now sit over —
           the dark chart background (very low luminance) and the
           bright pill fills (gold, pale gold, green — all high
           luminance) pull in opposite directions. Measured relative
           luminance (WCAG sRGB formula) and contrast ratio against
           each (computed directly, not estimated):
             dark chart bg   (0.090)  — white fill 7.51:1 (good); amber fill was 5.76:1 (also fine, but white is better)
             Day P&L pill    #fbbf24  (0.755) — white fill 1.30:1; amber fill 1.00:1 (IDENTICAL — invisible)
             Exp pill loss   #fde68a  (0.895) — white fill 1.11:1; amber fill 1.17:1 (amber trivially ahead here — both are poor)
             Exp pill profit #4ade80  (0.721) — white fill 1.36:1; amber fill 1.04:1
           White wins the case that matters most — the dark chart
           background, where this label spends nearly all its time —
           and is never IDENTICAL to a background it can sit on (amber
           is, exactly, against the Day P&L pill). It is not a strict
           win in every single cell above: against the pale-gold Exp
           pill specifically, amber's ratio is marginally higher than
           white's (1.17 vs 1.11) — both numbers are poor regardless,
           well under any usable threshold, so this doesn't change the
           colour choice; it's recorded here so the numbers in this
           comment stay honest rather than rounded into a cleaner-
           sounding story. Neither fill is enough alone against any of
           the three pills (all sub-1.4:1, far below WCAG's own
           large-text floor of 3:1), which is exactly why the dark
           stroke halo exists: at stroke-width 3 against a 10px font
           (30% of the glyph size, a genuinely heavy outline, not a
           thin hairline), the halo's OWN contrast against the three
           pill fills is strong — navy vs amber 5.71:1, vs pale gold
           6.71:1, vs green 5.47:1 (same formula) — so the glyph shapes
           stay legible as dark-outlined forms even where the fill
           itself blends into a light pill, regardless of which fill
           colour is used. This is the same halo-carries-the-contrast
           technique topographic/map labels use over a variable-colour
           background, not a new pattern invented for this fix. The
           breakeven VERTICAL LINE and its DART marker (background
           svg, untouched by this fix) stay amber — this label's own
           glyph colour carries no semantic meaning of its own, same
           convention as the dark text on
           every one of the three pills above, which is also chosen
           purely for contrast, not for what it "means".
           2026-11-29 update — the table above predates the tone-down
           follow-up that gave both pills `fill-opacity="0.88"` (see
           each pill's own comment). Re-measured against the now
           slightly darker, alpha-blended fills (88% pill colour over
           the `#0d1829` navy mask): white-fill contrast IMPROVES in
           every case — Day P&L pill 1.45:1 (was 1.30), Exp pill loss
           1.24:1 (was 1.11), Exp pill profit 1.51:1 (was 1.36) — and
           the halo's own contrast against those same blended fills
           stays comfortably strong — navy vs Day 5.15:1, vs Exp loss
           6.01:1, vs Exp profit 4.93:1 (was 5.71/6.71/5.47 at full
           opacity). None of this changes the conclusion above: the
           halo still carries the real legibility burden, white is
           still the right fill choice, and every number stays well
           clear of the thresholds that would actually matter. -->
      {#each bePins as pin}
        {#if pin.be > sMin && pin.be < sMax}
          {@const bx = xOf(pin.be)}
          <text class="payoff-be-label-text"
                x={bx + pin.dx} y={pin.pinY}
                text-anchor={pin.anchor}
                transform="rotate(-90 {bx + pin.dx} {pin.pinY})"
                fill="#ffffff"
                stroke="#0c1830"
                stroke-width="3"
                paint-order="stroke fill"
                font-size="10" font-weight="700"
                style="font-family: var(--font-numeric)">
            {pin.label}
          </text>
        {/if}
      {/each}
    </svg>
    <!-- HTML hover tooltip overlay — SPOT / TDAY / EXP values at hover
         spot. Positioned absolutely inside .payoff-svg-stack (position:
         relative) using percentage coordinates derived from the viewBox
         dimensions so the box tracks the crosshair across viewport widths.
         Click-anywhere-to-close preserved: pointer-events:auto on the div
         itself; stopPropagation on pointerdown so the SVG pan handler
         never fires when tapping the popup. -->
    {#if hover}
      {@const _tx = Math.min(W - 165 - PAD_R, Math.max(PAD_L, (hover?.x ?? 0) + 10))}
      {@const _ty = Math.max(PAD_T, (hover?.y ?? 0) - 58)}
      <div class="chart-tooltip chart-tooltip-pinned payoff-hover-tooltip"
           style="left: {(_tx / W) * 100}%; top: {(_ty / height) * 100}%;"
           role="button" tabindex="0"
           aria-label="Close tooltip — press anywhere"
           onclick={(e) => { e.stopPropagation(); _dismissHover(); }}
           onpointerdown={(e) => { e.stopPropagation(); _dismissHover(); }}
           onkeydown={(e) => {
             if (e.key === 'Enter' || e.key === ' ' || e.key === 'Escape') {
               e.preventDefault();
               _dismissHover();
             }
           }}>
        <div class="chart-tooltip-row">
          <span class="chart-tooltip-label">Spot</span>
          <span class="chart-tooltip-value payoff-tt-spot">{fmtSpot(hover?.spot)}</span>
        </div>
        {#if hover?.today != null}
        <div class="chart-tooltip-row">
          <span class="chart-tooltip-label">P&amp;L</span>
          <span class="chart-tooltip-value" class:up={(hover?.today ?? 0) >= 0} class:down={(hover?.today ?? 0) < 0}>
            {fmtMoney(hover?.today)}
          </span>
        </div>
        {/if}
        <div class="chart-tooltip-row">
          <span class="chart-tooltip-label">Exp P&amp;L</span>
          <span class="chart-tooltip-value" class:up={(hover?.expiry ?? 0) >= 0} class:down={(hover?.expiry ?? 0) < 0}>
            {fmtMoney(hover?.expiry)}
          </span>
        </div>
      </div>
    {/if}
    </div>
    <div class="payoff-legend">
      <!-- Legend leg-label list retired per operator request — the
           per-leg breakdown is already in the Candidates panel below
           the chart; surfacing the same list inside the chart card
           was duplication. The Today / Expiry / BE / Spot key items
           below are the only legend pieces the chart needs.

           Three dart-coloured markers (2026-11-26, operator: "only two
           are shown presently" — Theoretical/Exp P&L had plain line
           swatches, and the violet real-money dart had no legend entry
           at all). Each `.legend-dart` replicates the on-chart dart's
           own two-circle ring+fill look (see the `<circle r="6" .../>
           <circle r="3" .../>` pairs a few hundred lines above) as a
           small CSS pseudo-element pair, colour-matched via
           `currentColor` to the SAME hex literal each dart already
           uses: amber (today/theoretical), sky (expiry), violet
           (today's intraday move, `dayPnl`-driven). The key is gated on
           `dayPnl != null`, identical to its dart's own guard, so the
           legend never advertises a marker the chart isn't drawing.

           Relabelled "Market P&L" → "Day P&L" (2026-11-27 audit fix) —
           the old name sat one letter away from the stat overlay's
           "Mark P&L" row (a DIFFERENT, lifetime-P&L-since-entry basis,
           see that row's own InfoHint text), which read as the same
           figure under two names. "Day P&L" now matches the DAY P&L
           stat row above, which shows this exact `dayPnl` value.

           Relabelled "Model P&L" → "Today P&L" (2026-12-04, operator) —
           the stat overlay's "Mark Adj" row was replaced with its own
           "Model P&L" row (the adjusted, dashboard-matching total,
           Mark P&L + Mark Adj) in the same change. This amber dart's
           own value (the raw, unadjusted today-curve value — the same
           figure as the "Mark P&L" stat row) would otherwise share the
           label "Model P&L" with a DIFFERENT number in the stat
           overlay — the exact collision shape the Market/Mark rename
           above already fixed once. "Today P&L" matches the sibling
           naming pattern ("Exp P&L" for the expiry dart, "Day P&L" for
           the actual-move dart) and keeps one "Model P&L" label in
           this whole card.

           This violet dart's Y-position is still read off the curves'
           own lifetime-P&L axis (`yOf(dayPnl)`, see `dayPnlY` above) —
           ₹ levels on that axis are correct regardless of basis, but
           the dart's position relative to the TODAY/EXPIRY curves
           themselves is NOT "this leg's point on either curve" the way
           the amber/sky darts are. Re-basing the dart itself to the
           curves' own lifetime-P&L figure was considered and rejected:
           `realizedPnl` (`candidatesActualPnl - chartTheoreticalAtSpot`,
           +page.svelte) is specifically designed so the TODAY curve's
           value AT SPOT already equals that real lifetime figure — a
           re-based dart would just land back on the TODAY curve itself,
           and the one piece of information this dart exists to show
           (today's own move, distinct from the lifetime curves) would
           be gone. Flagged via `title=` below instead, same convention
           as the HOLDINGS toggle's own `title=` a few lines down. -->
      <span class="legend-item">
        <span class="legend-dart legend-dart-today"></span>
        Today P&L
      </span>
      {#if dayPnl != null}
        <span class="legend-item"
              title="Today's ₹ move, plotted at its level on the P&L axis — not a point on either curve.">
          <span class="legend-dart legend-dart-actual"></span>
          Day P&L
        </span>
      {/if}
      {#each intermediatePaths as ip (ip.elapsed)}
        <!-- Intermediate-DTE legend chips render in temporal order
             between Today and Expiry. Stroke colour matches the
             chart line so the operator can pair label → curve at
             a glance. -->
        <span class="legend-item">
          <span class="legend-line legend-mid"
                style="border-top-color: {ip.color}"></span>
          {ip.label}
        </span>
      {/each}
      <span class="legend-item">
        <span class="legend-dart legend-dart-expiry"></span>
        Exp P&L
      </span>
      <span class="legend-item legend-be">
        <span class="legend-mark legend-be-mark"></span>
        Breakeven
      </span>
      <span class="legend-item">
        <span class="legend-mark legend-spot-mark"></span>
        Spot
      </span>
      <!-- Spot anchor chip / rolls-in-N-days chip removed from the
           legend per operator request. The anchor contract is still
           surfaced in the stat-overlay (top-left) `anchor` line for
           operators who need to see which contract is driving the
           spot proxy; the legend-side duplicate was noise next to
           the SPOT readout. -->
      {#if onToggleHoldings && includeHoldings !== null}
        <!-- Holdings toggle — compact press-button (slice AX). Default
             OFF. Active state: cyan filled chip. Inactive: bare dim
             outline. Saves ~15px of legend real estate vs the prior
             slider-style. Operator: "make hold as similar to a button
             to press on and off. by default it is off. this will make
             it reduce less space in payoff". -->
        <button type="button" class="legend-toggle"
                class:legend-toggle-on={includeHoldings}
                aria-pressed={includeHoldings}
                title={includeHoldings
                  ? 'Holdings ON — equity holdings included in Legs + overlaid on payoff. Click to hide.'
                  : 'Holdings OFF — equity holdings hidden. Click to include.'}
                onclick={() => onToggleHoldings && onToggleHoldings()}>HOLDINGS</button>
      {/if}
    </div>
  {/if}
</div>

<style>
  .payoff-chart {
    /* REVERTED (2026-09-30, same day, explicit operator request) — was
       briefly switched to --chain-depth-bg to match Chain/Depth/price
       chart; back to the plain canonical card surface every other
       generic card uses. background/border/border-radius/box-sizing now
       live in the shared `.algo-chart-frame` class (app.css, 2026-10
       CardHeader sweep round 3, Part C) — this component just adds its
       own padding/width/position on top. */
    padding: 6px 8px 8px;
    width: 100%;
    position: relative;
  }
  /* Stack container for the two SVG layers. Both SVGs use
     position:absolute; inset:0 so they ALWAYS occupy the same
     box regardless of reflow timing — critical for iOS Safari
     orientation changes, where the prior top/left/right pinning
     of the fg SVG could race against the bg SVG's width:100%
     and end up with mismatched effective widths after rotation.
     Pinned height via --chart-h makes the wrapper deterministic
     so the viewBox maps the same way every frame. */
  .payoff-svg-stack {
    position: relative;
    width: 100%;
    height: var(--chart-h, 280px);
  }
  /* Fullscreen card → chart fills the viewport. The parent card has
     `.fs-card-on` (position: fixed; inset: 2rem); take everything
     minus the card header (~5rem) + a comfortable bottom pad for
     stats + legend. */
  :global(.fs-card-on) .payoff-svg-stack {
    height: calc(100vh - 12rem) !important;
    min-height: 360px;
  }
  /* Scale the stat overlay to match the magnified chart so the
     numerics stay legible at viewport size. Same ratio the chart
     itself grows by — roughly 1.6× the inline font sizes. */
  :global(.fs-card-on) .payoff-stats {
    font-size: var(--fs-xl);
    padding: 0.55rem 0.85rem;
    column-gap: 0.7rem;
    row-gap: 0.15rem;
    top: 0.7rem;
    left: 0.9rem;
  }
  :global(.fs-card-on) .ps-k     { font-size: 14px; }
  :global(.fs-card-on) .ps-k-hint { font-size: 12px; }
  @media (max-width: 600px) {
    :global(.fs-card-on) .payoff-svg-stack {
      height: calc(100vh - 9rem) !important;
    }
    :global(.fs-card-on) .payoff-stats { font-size: var(--fs-lg); }
    :global(.fs-card-on) .ps-k         { font-size: 11px; }
    :global(.fs-card-on) .ps-k-hint    { font-size: 10px; }
  }
  .payoff-svg {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    display: block;
    cursor: crosshair;
    touch-action: pan-y;
    /* Background layer — text labels, axis ticks, breakeven chips,
       grid. Sits BELOW the .payoff-stats overlay so the overlay
       covers any text underneath when they collide. */
    z-index: 1;
  }
  .payoff-svg.payoff-panning { cursor: grabbing; }
  /* Smooth-redraw polish (operator: "make payoff transition smooth" —
     the chart "looks good", this is purely cosmetic, no values/math
     touched). Transitions `d` on the curve/fill/intermediate-DTE paths
     (all `.data-path`) and `cy` on the today/expiry/actual dart circles,
     so a routine ~5s poll or a live spot tick glides the curve and its
     darts into place instead of an abrupt snap.
     Gated behind `@supports (d: path("M0 0"))` — confirmed empirically
     (`CSS.supports('d', 'path("M0 0")')`) that Chromium/Firefox support
     animating the SVG `d` property but WebKit/Safari does NOT. Both the
     curve's `d` transition and the darts' `cy` transition are gated by
     the SAME feature query so they can only ever run together: a dart
     riding a curve that's morphing smoothly while the curve itself snaps
     (or vice versa) would visibly detach from it for the transition's
     duration. On Safari this entire block is inert — the chart repaints
     exactly as it did before this change, with no behaviour change and
     no regression, just no added smoothing (see this commit's own
     handback notes for the cross-browser follow-up option).
     `cx` is deliberately NOT transitioned on any dart — it tracks
     `spotX`, the same horizontal position the spot vertical reference
     line (an SVG `<line>`, whose `x1`/`x2` are not CSS-animatable in any
     browser — also confirmed empirically) always snaps to. Transitioning
     `cx` alone would make a dart visibly drift sideways off that line on
     every tick.
     `.payoff-snap` (applied to `.payoff-svg-stack`, see the script's
     `_snapTransition` effect) forces `transition: none` back on for a
     short window whenever the plotted DOMAIN itself moves — wheel-zoom,
     drag-pan, the B2 x/y-domain rescale hysteresis, or a genuine
     leg-signature switch. Every other geometry sharing that domain
     (grid lines, σ ticks, the zero line, breakeven verticals) is drawn
     with `<line>`/`<text>` and always snaps regardless of cause, so a
     domain move must snap the curve/darts too or they'd visibly slide
     out of alignment with their own axes. A routine value-only update
     (the common case — see `_autoXDomain`/`yDomain`'s own pinning/
     hysteresis comments) never touches the domain, so it keeps the
     smooth transition. */
  @supports (d: path("M0 0")) {
    .data-path,
    .payoff-dart-today,
    .payoff-dart-expiry,
    .payoff-dart-actual {
      transition: d 0.3s ease, cy 0.3s ease;
    }
    .payoff-snap .data-path,
    .payoff-snap .payoff-dart-today,
    .payoff-snap .payoff-dart-expiry,
    .payoff-snap .payoff-dart-actual {
      transition: none;
    }
  }
  /* Foreground layer — curves only, redrawn on top of the
     overlay so the chart line stays readable across the stats
     panel. Same absolute box as the bg SVG via inset:0. */
  .payoff-svg-fg {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    display: block;
    pointer-events: none;
    z-index: 4;
  }
  .payoff-reset {
    position: absolute;
    top: 0.4rem;
    /* Sit to the LEFT of the 1.4rem icon RefreshButton at right: 0.6rem
       (0.6 + 1.4 + 0.3 gap = 2.3 rem). */
    right: 2.3rem;
    font-family: monospace;
    font-size: var(--fs-md);
    text-transform: uppercase;
    letter-spacing: 0.04em;
    padding: 1px 6px;
    border-radius: 2px;
    border: 1px solid rgba(251,191,36,0.45);
    background: rgba(251,191,36,0.10);
    color: var(--c-action);
    cursor: pointer;
    /* SVG has z-index: 2 — reset must sit above it too. */
    z-index: 5;
  }
  .payoff-reset:hover {
    background: rgba(251,191,36,0.20);
    border-color: rgba(251,191,36,0.65);
  }

  @keyframes pulse-opacity {
    0%, 100% { opacity: 0.7; }
    50%       { opacity: 1.0; }
  }
  .payoff-empty {
    height: var(--chart-h, 280px);
    display: flex;
    align-items: center;
    justify-content: center;
    color: var(--algo-slate);
    font-size: var(--fs-sm);
    font-family: monospace;
    animation: pulse-opacity 1.5s ease-in-out infinite;
  }
  .payoff-legend {
    display: flex;
    gap: 0.9rem;
    flex-wrap: wrap;
    align-items: center;
    /* Snug against the SVG bottom — the x-axis labels inside SVG
       provide enough breathing room above the legend. The earlier
       0.3rem margin + 0.4rem padding + border combination left a
       visible empty band between the labels and the legend. */
    padding-top: 0.15rem;
    font-size: var(--fs-md);
    font-family: monospace;
    color: var(--algo-slate);
    margin-top: 0;
  }
  /* Holdings toggle — right-anchored slider-style switch. Track is a
     12-wide pill; thumb is a 7-tall circle that slides between left
     (OFF) and right (ON). Sky-cyan palette matches the legend's
     existing accent. `margin-left: auto` pushes it to the far right
     so it never crowds the legend keys. */
  .legend-toggle {
    margin-left: auto;
    padding: 0.1rem 0.35rem;
    border-radius: 3px;
    background: transparent;
    border: 1px solid rgba(126, 151, 184, 0.35);
    color: var(--algo-muted);
    font-family: var(--font-numeric);
    font-size: var(--fs-xs);
    font-weight: 700;
    letter-spacing: 0.06em;
    cursor: pointer;
    user-select: none;
    transition: background 0.12s, border-color 0.12s, color 0.12s;
  }
  .legend-toggle:hover {
    color: #cfe3f8;
    border-color: rgba(126, 151, 184, 0.6);
  }
  .legend-toggle-on {
    background: rgba(125, 211, 252, 0.16);
    border-color: rgba(125, 211, 252, 0.65);
    color: #7dd3fc;
  }
  .legend-toggle-on:hover {
    background: rgba(125, 211, 252, 0.22);
  }
  .legend-legs {
    display: inline-flex;
    align-items: baseline;
    flex-wrap: wrap;
    gap: 0.5rem;
    font-size: var(--fs-sm);
  }
  .legend-sep {
    display: inline-block;
    width: 1px;
    height: 0.8em;
    /* A3 (2026-09 audit) — stale rgba(200,216,240,α); alpha preserved. */
    background: color-mix(in srgb, var(--algo-slate) 20%, transparent);
    align-self: center;
  }
  .legend-item {
    display: inline-flex;
    align-items: center;
    gap: 0.35rem;
  }
  .legend-line {
    width: 16px;
    height: 0;
  }
  /* Dart-style legend marker (2026-11-26) — replaces the old
     `.legend-today`/`.legend-expiry` line swatches (now dead; deleted)
     for the three at-current-spot quantities (Theoretical/Market/Exp
     P&L), each coloured to match its own on-chart dart (amber/violet/
     sky). Two pseudo-elements replicate the dart's own ring+fill —
     identical opacity values (0.55 ring / 0.85 fill) and the same
     `#0c1830` fill-stroke the chart's `<circle r="3" stroke="#0c1830">`
     uses — so the legend key and the chart marker read as the same
     visual language, just smaller. `currentColor` lets one rule serve
     all three hues via a `color` override per modifier class, with no
     literal duplicated across them. Breakeven/Spot keep their existing
     `.legend-mark` vertical-dash treatment, unchanged (out of scope —
     they are not point-value darts). */
  .legend-dart {
    position: relative;
    display: inline-block;
    width: 12px;
    height: 12px;
    flex-shrink: 0;
  }
  .legend-dart::before {
    content: '';
    position: absolute;
    inset: 0;
    border-radius: 50%;
    border: 1.25px solid currentColor;
    opacity: 0.55;
  }
  .legend-dart::after {
    content: '';
    position: absolute;
    top: 3px; right: 3px; bottom: 3px; left: 3px;
    border-radius: 50%;
    background: currentColor;
    opacity: 0.85;
    box-shadow: 0 0 0 1px #0c1830;
  }
  .legend-dart-today  { color: #fbbf24; }
  .legend-dart-expiry { color: #7dd3fc; }
  .legend-dart-actual { color: #c084fc; }
  /* Intermediate-DTE swatch — the stroke colour comes inline via
     `style="border-top-color: …"` because each slice gets its own
     interpolated hsl(). Dashed, matching the chart curve. */
  .legend-mid    { border-top: 1.5px dashed var(--c-action); }
  .legend-mark {
    display: inline-block;
    width: 0;
    height: 12px;
  }
  /* O1: legend spot mark thinned to match the subtle 1px chart line */
  .legend-spot-mark { border-left: 1px solid rgba(34,211,238,0.4); }
  .legend-be-mark   { border-left: 2px dashed #fde68a; }
  /* Solid swatch for the spot legend — visually pairs with the
     SOLID cyan vertical drawn at the spot price (BE is dashed
     cream, σ ticks are dashed amber/light-blue). */

  /* On-chart stat overlay — reads the key numerics off the curve so
     the chart is self-contained. Sits top-left, semi-transparent,
     pointer-events disabled so it never blocks the SVG hover/zoom.
     O4: flat appearance — solid navy bg, thin sky-blue border, no
     shadow, no gradient. */
  .payoff-stats {
    position: absolute;
    top: 0.5rem;
    left: 0.6rem;
    display: grid;
    grid-template-columns: max-content max-content;
    column-gap: 0.45rem;
    row-gap: 0.08rem;
    padding: 0.26rem 0.48rem;
    border-radius: 6px;
    background: rgba(15, 23, 42, 0.55);
    border: 1px solid rgba(125,211,252,0.20);
    font-family: var(--font-numeric);
    font-size: var(--fs-md);
    line-height: 1.25;
    /* Sits BETWEEN the bg SVG (z=1, text labels) and the fg SVG
       (z=4, curves). Text labels behind the overlay are covered
       by the stats panel; the curve gets redrawn over the panel
       by the fg SVG so the chart line reads clean across. */
    z-index: 3;
  }
  .ps-row {
    display: contents;
    cursor: pointer;
  }
  .ps-k {
    /* Amber label tier — bumped to 0.6rem (was 9px literal) so the
       overlay text is at the ~10px legibility floor on default DPI. */
    color: var(--c-action);
    letter-spacing: 0.08em;
    font-size: var(--fs-sm);
    font-weight: 700;
    opacity: 0.85;
    align-self: center;
  }
  /* Inline hint after the σ glyph — small "IV" tag clarifies what
     the symbol means without giving up the canonical σ shorthand. */
  .ps-k-hint {
    margin-left: 0.2rem;
    font-size: 9px;
    font-weight: 500;
    color: #fde68a;
    opacity: 0.75;
    letter-spacing: 0.06em;
  }
  .ps-v {
    text-align: right;
    font-weight: 700;
    font-size: 10px;
    color: var(--algo-slate);
    font-variant-numeric: tabular-nums;
  }
  .ps-v.ps-spot { color: #7dd3fc; }
  /* Day-direction tint on the SPOT readout — green when above
     yesterday's close, red below. Falls through to the neutral
     cyan (`ps-spot-flat`) when prev_close is unavailable. */
  .ps-v.ps-spot-pos  { color: var(--c-long); }
  .ps-v.ps-spot-neg  { color: var(--c-short); }
  .ps-v.ps-spot-flat { color: #7dd3fc; }
  .ps-v.ps-pos  { color: var(--c-long); }
  .ps-v.ps-neg  { color: var(--c-short); }
  /* PREV row sits between SPOT and TDAY; neutral cyan so the eye
     reads SPOT (directional colour) → PREV (anchor) without
     re-tinting itself. */
  .ps-v.ps-flat { color: var(--algo-slate); }
  .payoff-multi-expiry-note {
    margin: 0.25rem 0 0;
    font-size: var(--fs-sm);
    font-family: var(--font-numeric);
    font-style: italic;
    /* Contrast raised 0.55 → 0.85 alpha — earlier rendered ~2.5:1
       against the navy chart bg, below the 4.5:1 target for body
       text. Operator's only multi-expiry context cue.
       A3 (2026-09 audit) — stale rgba(200,216,240,α); alpha preserved. */
    color: color-mix(in srgb, var(--algo-slate) 85%, transparent);
  }

  /* Spot-anchor chip — slate-blue palette for normal state;
     flips to amber when the contract expires within 3 days. */
  .payoff-anchor-chip {
    display: inline-flex;
    align-items: center;
    gap: 0.3rem;
    margin: 0.25rem 0 0;
    padding: 1px 6px;
    font-size: var(--fs-xs);
    font-family: var(--font-numeric);
    color: var(--algo-muted);
    background: var(--algo-muted-bg-soft);
    border: 1px solid var(--algo-muted-bg-strong);
    border-radius: 3px;
    cursor: default;
  }
  /* In-line variant — sits next to the "Spot" legend label rather
     than below the legend row. Tighter padding + zero top margin so
     the chip reads as a trailing tag on the Spot item, not a
     standalone block. */
  .payoff-anchor-chip--inline {
    margin: 0 0 0 0.35rem;
    padding: 0 5px;
    font-size: var(--fs-xs);
    line-height: 1.4;
  }
  /* Amber roll-warning state */
  .payoff-anchor-chip--amber {
    color: var(--c-action);
    background: var(--algo-amber-bg);
    border-color: rgba(251, 191, 36, 0.42);
  }
  /* ── Payoff chart hover tooltip local overrides ───────────────────────
     Canonical shell + colors come from app.css (.chart-tooltip family).
     Local additions: z-index above the fg SVG layer (z:4), pointer
     cursor, and min-width to accommodate the wide SPOT/TDAY/EXP labels.
     The .payoff-tt-spot sky-cyan color overrides the default slate value
     so SPOT reads as a reference/info value, matching the stat overlay. */
  .payoff-hover-tooltip {
    cursor: pointer;
    z-index: 6;
    min-width: 10rem;
    max-width: 14rem;
  }
  .payoff-tt-spot {
    color: #7dd3fc;
  }
  @media (prefers-reduced-motion: reduce) {
    .data-path,
    .payoff-dart-today,
    .payoff-dart-expiry,
    .payoff-dart-actual {
      transition: none;
    }
  }
</style>
