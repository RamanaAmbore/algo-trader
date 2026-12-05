<script>
  // Glanceable P&L / Margin+Cash / Holdings strip pinned under the algo navbar.
  // Data flows through marketDataStores (three-tier: memory → localStorage
  // → broker fetch). The stores are module-level singletons so a load()
  // here also populates /dashboard / NavCard without extra network calls.
  // Whole strip is a single link to /dashboard.

  import { onMount, onDestroy, untrack } from 'svelte';
  import { executionMode, marketOpenStore } from '$lib/stores';
  import { get } from 'svelte/store';
  import { aggCompact } from '$lib/format';
  import { getInstrument, loadInstruments, findNearestFuture } from '$lib/data/instruments';
  import { createTickFlash } from '$lib/data/tickFlash.svelte.js';
  import { cachedDelete } from '$lib/data/persistentCache';
  import { isNseOpen, isMcxOpen } from '$lib/marketHours';
  import { positionsStore, holdingsStore, pulseHoldingsStore, fundsStore, bookPollerTick } from '$lib/data/marketDataStores.svelte.js';
  import { positionsDayPnlStore } from '$lib/data/positionsDayPnlStore.svelte.js';
  import { positionsDerivedStore } from '$lib/data/positionsDerivedStore.svelte.js';
  import { holdingsDayPnlStore } from '$lib/data/holdingsDayPnlStore.svelte.js';
  import { portfolioAggregates } from '$lib/data/portfolioStore.svelte.js';
  import { isSlotFreshAfterTransition } from '$lib/data/navStripFreeze.js';
  import { bookChanged } from '$lib/data/bookChanged';
  import { resolveUnderlying } from '$lib/data/resolveUnderlying';
  import { decomposeSymbol } from '$lib/data/decomposeSymbol';
  import { loadUnderlyingSpots, underlyingSpotStore } from '$lib/data/underlyingSpotStore.svelte.js';
  // baseDayPnlForPosition computation lives in portfolioStore.svelte.js now (poll-only,
  // §1 redesign — no live-tick delta term; livePositionDayPnl was removed entirely, not
  // just moved). positionsDayPnlStore is a backward-compat shim over portfolioStore.
  import NavBreakdown from '$lib/NavBreakdown.svelte';
  import InfoHint from '$lib/InfoHint.svelte';
  import { pushLayer, popLayer } from '$lib/utils/layerStack.js';
  import { debugLog } from '$lib/debug/debugLog.js';

  // Reactive views into the three-tier stores. The stores pre-populate from
  // localStorage on module init so these are non-empty on first render.
  // Real-money guard (2026-09): positionsStore itself now keeps the prior
  // non-empty value in place whenever the backend tags a response degraded
  // (stale_accounts non-empty) — see dataStore.svelte.js's extractStaleMeta
  // / createDataStore `meta` option — so `v` only ever becomes `[]` here on
  // a genuine confirmed-empty book or a true cold start with no prior data.
  let positions = $state(positionsStore.value ?? []);
  $effect(() => {
    const v = positionsStore.value;
    untrack(() => { if (v != null) positions = v; });
  });
  // NavStrip H slot SSOT: read from pulseHoldingsStore (cache key md.pulse.holdings)
  // so NavStrip and MarketPulse share the same holdings data source and never diverge.
  let holdings = $state(pulseHoldingsStore.value ?? []);
  $effect(() => {
    const v = pulseHoldingsStore.value;
    untrack(() => { if (v != null) holdings = v; });
  });
  let funds = $state(fundsStore.value ?? []);
  $effect(() => {
    const v = fundsStore.value;
    untrack(() => { if (v != null) funds = v; });
  });
  // Market-state tick — flips between 0/1/2/3 (no markets / NSE / MCX /
  // both) when the session boundary crosses. Drives the closed→open
  // transition detection in the freeze/thaw $effect below and the
  // heartbeat/poll-pulse gating (otherwise we'd wait up to 30s for the
  // next poll to notice the boundary crossed).
  let _breakdown = $state(
    /** @type {{ open: boolean, slot: 'P'|'M'|'H', left: number, top: number }} */
    ({ open: false, slot: 'P', left: 0, top: 0 })
  );
  let _mktTick = $state(0);
  /** @type {(() => void) | null} */
  let _mktTimer = null;

  // Monotonic counter incremented after each successful 30s poll
  // completion. The tick-flash $effect depends ONLY on this counter,
  // not on the live-LTP-derived sums, so flash animations fire at
  // most once per poll cycle rather than on every SSE tick.
  let _pollCycleStamp = $state(0);
  // Stale-data visual indicator (real-money guard, 2026-09). Previously a
  // manually-tracked `_staleFailCount` incremented inside _load() — but
  // _load() only runs on mount/bookChanged/mode-transition (not on a
  // timer), so the background 5s book-poller's continuous failures never
  // incremented it, and it only looked at `.error` so a degraded-but-200
  // response never tripped it either (dead for both purposes). Replaced
  // by two reactive $derived flags below (_anyDegraded / _anyStoreError)
  // driven directly from the stores' own reactive state — always current,
  // no manual bookkeeping needed.
  // Epoch-ms snapshot of "now" at the moment of a closed→open session
  // transition or an execution-mode switch. positionsDayPnlStore /
  // holdingsDayPnlStore read from whatever the LAST poll returned, which
  // right after a transition is stale (yesterday's session close, or the
  // pre-switch engine's P&L). Without this gate the reset-to-0 inside the
  // freeze effect would be immediately overwritten by that stale value.
  // We hold disp at 0 until a fetch that actually landed AFTER this
  // timestamp lands — see the release check below.
  //
  // 2026-09-30 fix (real-money bug: "P∆ shows 0 and never recovers until
  // page reload"): this used to be `_openTransitionStamp = $state(-1)`
  // compared against `_pollCycleStamp` (a counter driven solely by the
  // shared `bookPollerTick` — see marketDataStores.svelte.js's
  // `_tickBookPollers`). That coupling meant the freeze could only ever
  // release on the NEXT tick of that one shared poller. Before the
  // 2026-08 "positionsDayPnlStore SSOT + rationalize poll cycles" commit
  // (6c66330b), PositionStrip ran its OWN independent 30s
  // `marketAwareInterval(_load, 30000)` as a redundant refresh path, so
  // even if the shared poller stalled/lagged (closed-hours 30-min
  // cadence, a visibility-hibernation throttle, an exception swallowed
  // inside `_tickBookPollers`'s Promise.allSettled, etc.) this component
  // still refreshed itself independently within 30s. That redundant timer
  // was removed as part of the poll-cycle consolidation, leaving the
  // freeze gate's ONLY release path dependent on the shared poller's
  // health — any stall there left the strip showing 0 indefinitely (a
  // full page reload "fixes" it only because reload re-initializes this
  // stamp to a value that's already satisfied). Fixed by keying the
  // release directly off each store's own `lastFetch` bookkeeping (set in
  // dataStore.svelte.js's `_applyRaw`, bumped only on a genuine landed —
  // not degraded-empty — fetch) instead of the shared tick counter. This
  // is a strictly stronger signal: it fires as soon as the ACTUAL data
  // this slot reads from has refreshed, independent of whether the
  // cosmetic bookPollerTick counter (used only for flash/heartbeat
  // timing elsewhere) happens to be healthy.
  let _openTransitionAt = $state(0);

  // Data-change detector — was intended to fully DRIVE the heartbeat/
  // poll-pulse animation (replacing _pollCycleStamp per the "Replaces"
  // note below), but the heartbeat/poll-pulse $effects further down
  // still read `void _pollCycleStamp` as their trigger and only use
  // this as a gate (`=== 0`), not a driver. Since `_load()` (the only
  // place this increments on a non-fill tick) is no longer called on
  // every 5s book-poller cycle (see Fix 4 note near onMount), this
  // counter now only advances on fill events (bookChanged) and mode/
  // session-boundary transitions — never on an ordinary poll. That's
  // fine as a one-time gate (stays >0 forever once any data has ever
  // loaded) but the "drives" framing below is stale — flagging for a
  // future pass rather than changing behaviour here (2026-09-30).
  //
  // Incremented immediately on fill events (bookChanged) for responsive
  // UX, then again after _load() when the fingerprint differs. On a fill
  // this causes two pulses; on a cache-hit book-poll it causes zero.
  // Replaces _pollCycleStamp to avoid phantom pulses every 5s when the
  // 30s backend cache returns identical data.
  let _dataChangedTick = $state(0);
  let _prevFingerprint = '';

  // Real-money guard (2026-09) — staleness signal for the .ps-stale strip
  // tint, sourced from the stores' own reactive `.meta.degraded` (backend-
  // tagged stale_accounts substitution) and `.error` (genuine fetch
  // failure/exception). Both are $state getters on the store objects, so
  // these derived values stay current with the background book-poller
  // without any manual counter — see the comment above _pollCycleStamp.
  const _anyDegraded = $derived(Boolean(
    positionsStore.meta?.degraded
    || pulseHoldingsStore.meta?.degraded
    || holdingsStore.meta?.degraded
    || fundsStore.meta?.degraded
  ));
  const _anyStoreError = $derived(Boolean(
    positionsStore.error || pulseHoldingsStore.error || holdingsStore.error || fundsStore.error
  ));
  // Cold-start hydration from an EXPIRED Tier-2 snapshot (2026-12 "UI goes
  // blank on tab return" fix — dataStore.svelte.js's resolveTier2Hydration
  // / underlyingSpotStore's `hydratedStale`). The pills now PAINT the
  // last-known-good values instead of "—" on a deploy-reload / Safari
  // tab eviction after an off-hours absence; this flag routes that state
  // through the SAME `.ps-stale` amber tint + STALE@HH:MM tooltip the
  // degraded/error cases already use (`_staleSinceStr` reads
  // positionsStore.lastFetch, which the hydration seeds with the
  // snapshot's own refreshed_at — so the badge shows the real age).
  // Clears by itself the moment the first live response lands.
  const _anyHydratedStale = $derived(Boolean(
    positionsStore.meta?.hydratedStale
    || pulseHoldingsStore.meta?.hydratedStale
    || holdingsStore.meta?.hydratedStale
    || fundsStore.meta?.hydratedStale
    || underlyingSpotStore.hydratedStale
  ));
  const _isStale = $derived(_anyDegraded || _anyStoreError || _anyHydratedStale);
  // HH:MM (IST) of the last successfully-landed (non-degraded) positions
  // fetch — used for the STALE@HH:MM tooltip on the P day-delta value.
  const _staleSinceStr = $derived.by(() => {
    const ts = positionsStore.lastFetch;
    if (!ts) return '';
    return new Date(ts).toLocaleTimeString('en-GB', {
      hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'Asia/Kolkata',
    });
  });

  // _load — fires the three-tier refresh via marketDataStores. All
  // caching (Tier 1 memory / Tier 2 localStorage / Tier 3 broker fetch)
  // is handled inside each store. Concurrent calls are deduped by the
  // store (second caller awaits the same Promise).
  /** @param {MouseEvent|KeyboardEvent} e @param {'P'|'M'|'H'} slot */
  function _openBreakdown(e, slot) {
    const rect = /** @type {HTMLElement} */ (e.currentTarget).getBoundingClientRect();
    const PW = Math.min(25.2 * 16, window.innerWidth - 16); // 25.2rem popup width (−10%), clamped 16px inside viewport
    let left = rect.left + rect.width / 2 - PW / 2;
    left = Math.max(8, Math.min(left, window.innerWidth - PW - 8));
    const maxH = window.innerHeight * 0.7;
    const top = (rect.bottom + 4 + maxH < window.innerHeight)
      ? rect.bottom + 4
      : rect.top - maxH - 4;
    _breakdown = { open: true, slot, left, top };
  }

  // 2026-10-17 fix — found while verifying the close-button gap fix
  // below: the breakdown overlay's own `onkeydown={(e) => e.key ===
  // 'Escape' && ...}` (on `.ps-breakdown-overlay`, a plain non-focusable
  // `<div>`) can never actually fire from a real keypress — nothing
  // auto-focuses that div or a descendant on open, so Escape has no
  // element to bubble from. Reproduced live (not flaky): the ESC-closes
  // assertion in navstrip_breakdown_close_button_gap.spec.js failed
  // 3/3 runs before this fix. Migrated to the shared `layerStack.js`
  // Escape-stack coordinator instead (same convention BrokerHealthBadge.svelte
  // already uses) — it listens once at `document` capture phase,
  // independent of focus, and only the top-of-stack layer's callback
  // runs, so it also can't double-fire alongside another overlay's
  // Escape handler.
  $effect(() => {
    if (!_breakdown.open) return;
    const id = pushLayer(() => { _breakdown = { ..._breakdown, open: false }; });
    return () => popLayer(id);
  });

  async function _load() {
    try {
      await Promise.allSettled([
        positionsStore.load(),
        // pulseHoldingsStore is the SSOT for the holdings array (H slot SSOT fix).
        // holdingsStore is still loaded to preserve error tracking (_anyStoreError).
        pulseHoldingsStore.load(),
        holdingsStore.load(),
        fundsStore.load(),
      ]);
      // Staleness indicator (_anyDegraded / _anyStoreError) is now derived
      // reactively from the stores' own state — no manual bookkeeping here.
      // After positions are fresh, refresh underlying spot quotes so
      // _expiryProfit can compute intrinsic values with current spots.
      // Runs fire-and-forget (a batchQuote failure should not delay
      // the strip paint). _pollCycleStamp is now driven by bookPollerTick
      // so the flash animation aligns with the book-poller cadence (5 s)
      // rather than this 30 s interval.
      _loadUnderlyingSpots().catch(() => { /* silent */ });
      // Fingerprint check — only pulse the strip when data actually changed.
      // Avoids animation on every 5s book-poller tick when the backend
      // cache (30s TTL) returns identical data for 5 of 6 polls.
      const fp =
        positions.map(r => `${r?.tradingsymbol}:${r?.last_price}:${r?.quantity}`).join('|')
        + '||'
        + holdings.map(r => `${r?.tradingsymbol}:${r?.last_price}:${r?.quantity}`).join('|');
      if (fp !== _prevFingerprint) {
        _prevFingerprint = fp;
        untrack(() => { _dataChangedTick++; });
      }
    } catch (_) { /* silent — strip stays at last-good values */ }
  }

  // Fire the poll-cycle stamp at book-poller cadence (default 5 s) so the
  // flash animation and freeze/thaw gate both run at the same frequency as
  // the ticker rather than waiting for this strip's own 30 s interval.
  $effect(() => {
    void bookPollerTick.value;
    untrack(() => { _pollCycleStamp += 1; });
  });

  // Refresh underlying spot quotes at book-poller cadence (5s) now that
  // the 30s `_load` timer has been removed. _expiryProfit needs fresh
  // spot prices for options (NIFTY 50, CRUDEOIL futures, etc.) to compute
  // intrinsic value correctly. Fire-and-forget — a batchQuote failure
  // should never delay strip rendering.
  $effect(() => {
    void bookPollerTick.value;
    untrack(() => { _loadUnderlyingSpots().catch(() => {}); });
  });

  // Fetch underlying spot quotes for every F&O option position.
  // Mirrors derivatives/+page.svelte `loadUnderlyingQuotes()`:
  //   resolveUnderlying(inst.u, findNearestFuture) → quoteKey → batchQuote
  //   → publishPulseQuotes → symbolStore
  // After this call, getSnapshot("NIFTY 50")?.ltp etc. will return the
  // current spot so _expiryProfit can compute intrinsic correctly.
  // If the derivatives page is also mounted it publishes the same symbols
  // independently — mergeSymbolBatch(ltp_ts=0) handles the collision
  // without conflict; the most recent snapshot_ts wins.
  async function _loadUnderlyingSpots() {
    // Collect { root, quoteKey } pairs for all F&O option positions.
    // Futures use their own tradingsymbol as the spot key — already in
    // symbolStore from _publishPositionsRows — so they don't need a
    // separate batchQuote here.
    /** @type {Array<{ root: string, quoteKey: string }>} */
    const pairs = [];
    const seen = new Set();
    const snap = untrack(() => positions);
    for (const p of snap) {
      const sym  = String(p?.tradingsymbol || '').toUpperCase();
      const exch = String(p?.exchange || '').toUpperCase();
      if (!['NFO', 'MCX', 'CDS', 'BFO'].includes(exch)) continue;
      const isOpt = sym.endsWith('CE') || sym.endsWith('PE');
      if (!isOpt) continue;
      // Use decomposeSymbol (pure regex, no cache) as primary so spots
      // are fetched even when the instruments cache is cold. Fall back
      // to getInstrument(sym)?.u only as a secondary resolution path.
      const decomp = decomposeSymbol(sym);
      const root = decomp.root || getInstrument(sym)?.u;
      if (!root) continue;
      const resolved = resolveUnderlying(root, findNearestFuture);
      if (!resolved?.quoteKey || seen.has(resolved.quoteKey)) continue;
      seen.add(resolved.quoteKey);
      pairs.push({ root, quoteKey: resolved.quoteKey });
      // 2026-12-01 anchor-consistency fix (operator: "whatever you show
      // in payoff layover for underlying price, show it in position legs
      // of derivatives too and snapshot and other places... consistent
      // across") — when this held option row carries the backend's
      // resolved `underlying_anchor_contract` (the REAL settlement-cycle
      // future, e.g. GOLD's Feb future anchoring a Dec option; front-month
      // is a real but WRONG contract for GOLD/GOLDM/SILVER/SILVERM), also
      // subscribe to it so NavStrip's Exp P&L pill (via
      // portfolioStore.svelte.js:computeRootSpotCache/getUnderlyingSpot)
      // can read a live tick on the SAME contract the Payoff chart / Legs
      // grid / Snapshot grid now price off. `__ANCHOR` suffix mirrors the
      // derivatives page's own strategy-anchor subscription convention
      // (avoids colliding with this root's own front-month quoteKey).
      const anchor = p?.underlying_anchor_contract ? String(p.underlying_anchor_contract).toUpperCase() : '';
      if (anchor) {
        const anchorKey = `${resolved.exchange}:${anchor}`;
        if (!seen.has(anchorKey)) {
          seen.add(anchorKey);
          pairs.push({ root: `${anchor}__ANCHOR`, quoteKey: anchorKey });
        }
      }
    }
    if (pairs.length === 0) return;
    debugLog('navstrip:spot', 'request', { pairs });
    await loadUnderlyingSpots(pairs);
    debugLog('navstrip:spot', 'result', { count: pairs.length });
  }

  // Local $state mirror of executionMode so the freeze/thaw $effect can
  // track mode transitions without subscribing inside the effect itself.
  // Mid-session SIM↔LIVE switches need to clear the day-delta freeze so
  // the strip doesn't display mixed real-broker + sim-fabricated P&L.
  let _execMode = $state('idle');
  $effect(() => {
    const unsub = executionMode.subscribe(v => { _execMode = v || 'idle'; });
    return unsub;
  });

  // bookChanged subscription — reload immediately on order fill instead
  // of waiting up to 5s for the next book-poller tick. mirrors the
  // pattern used in derivatives/+page.svelte and PerformancePage.svelte.
  let _bookChangedSnap = $state(0);
  const _unsubBookChanged = bookChanged.subscribe(v => { _bookChangedSnap = v; });
  onDestroy(() => { _unsubBookChanged(); });

  $effect(() => {
    if (_bookChangedSnap <= 0) return;
    untrack(() => {
      _dataChangedTick++; // immediate visual flash on fill
      _load();
    });
  });

  // Tick-flash — directional pulse when any of the strip's nine
  // pills changes value on the 30s poll. Subtle enough to read as
  // ambient liveness; loud enough that the operator sees a refresh
  // happened without staring at a digit. Threshold 0 because the
  // sums round to ₹1 anyway — every meaningful poll-to-poll delta
  // fires; the first-sample-no-flash gate in the helper prevents
  // a mount paint from flashing every cell.
  const flash = createTickFlash({ threshold: 0, durationMs: 300 });

  onMount(() => {
    // Instruments cache feeds the expiry profit (slot 3), which needs
    // findNearestFuture to resolve MCX option underlyings.
    //
    // _load() fires immediately so positions/holdings/funds paint from
    // broker without waiting for instruments. After instruments resolve,
    // _loadUnderlyingSpots() is re-run with the now-warm findNearestFuture
    // so MCX option spots (CRUDEOIL26JUNFUT etc.) land in symbolStore and
    // _expiryProfit (positionsDerivedStore) picks them up on its next
    // 4 Hz tick.
    //
    // Without this, the cold-cache first load calls findNearestFuture while
    // the instruments map is empty → MCX options fall back to synthetic
    // "MCX:CRUDEOIL" keys → batchQuote returns no LTP → those legs are
    // skipped by `if (!(spot > 0)) continue` → slot 3 shows only the
    // NIFTY-family contribution (~78k) instead of the full book (~300k+).
    _load();
    loadInstruments()
      .catch(() => { /* fallback — per-leg spot resolution handles misses */ })
      .then(() => _loadUnderlyingSpots().catch(() => {}));
    // Fix 4: 30s _load timer removed — book poller (5s) drives positions/holdings/funds.
    // _loadUnderlyingSpots fires via bookPollerTick $effect above. Event-driven _load()
    // calls (onMount, mode-change, boundary-trigger, bookChanged) still fire as before.
    // Watch the market-session boundary so the freeze/thaw $effect below
    // can react to a close→open transition promptly (not 30s late).
    // 2026-11 consolidation: subscribes to the shared `marketOpenStore`
    // singleton (stores.js, one 30s poll for every subscriber) instead
    // of running its own visibleInterval timer.
    _mktTick = (isNseOpen() ? 1 : 0) + (isMcxOpen() ? 2 : 0);
    _mktTimer = marketOpenStore.subscribe((s) => {
      const next = (s.nseOpen ? 1 : 0) + (s.mcxOpen ? 2 : 0);
      if (next !== _mktTick) _mktTick = next;
    });
    // Closed-hours display now reads from positions / holdings stores
    // directly (snapshot SSOT). No localStorage restore needed — the
    // freeze $effect below pulls _liveX = Σ snapshot.day_pnl, which is
    // the last in-session value persisted via daily_book. The legacy
    // cache restore went stale during the snapshot-zero-capture outage
    // and never recovered; SSOT path is robust to that class of bug.

  });
  onDestroy(() => {
    flash.dispose();
    _mktTimer?.();   // marketOpenStore unsubscribe
    // _heartbeatTimer is the 300ms pulse decay timer scheduled inside
    // the heartbeat $effect. Latent leak today (strip is layout-
    // persistent so it never unmounts) but the timer would fire into
    // a destroyed component if the strip ever became conditional.
    if (_heartbeatTimer) {
      clearTimeout(_heartbeatTimer);
      _heartbeatTimer = null;
    }
  });

  // P    = positions P&L lifetime (open + closed intraday).
  // M    = available margin summed across accounts.
  // Cash = live deployable cash (3rd value in the M pill, 2026-12
  //        simplification — folded in from the now-removed standalone
  //        C pill) — decreases when option premium is debited; this is
  //        what the operator checks before placing another long-options
  //        order (limits for buying options).
  // HD∆  = today's mark-to-market move on holdings (day_change_val).
  // Hld  = total unrealised P&L on holdings since entry.
  // H    = current holding value (cur_val sum across holdings).
  // P∆   = today's mark-to-market move on positions (day_change_val).
  // Operator: "P calculation is not correct. It should show the
  // current position profit. P delta is change in position profit
  // in the day".
  //
  // Two classes of metric on this strip:
  //
  //   LIFETIME (always live, never frozen) — these are "where do I
  //   stand right now" numbers; they never reset on a session
  //   boundary. Render directly from the live derived:
  //     P    = positionsPnl    (lifetime P&L on open + closed-today positions)
  //     Hld  = holdingsTotal   (lifetime unrealised P&L on holdings)
  //     H    = holdingsValue   (current portfolio value)
  //
  //   DAY DELTA (freeze at close, reset at open) — these are "how
  //   far did I move today" numbers. They freeze at the close-of-
  //   session value so the operator sees their end-of-day P&L all
  //   evening + weekend, then zero out at the next market open and
  //   begin tracking the new session's contribution:
  //     P∆   = positionsToday  (today's MTM move on positions)
  //     HD∆  = holdingsToday   (today's MTM move on holdings)
  //
  // Margin / cash / util / liveCash cells are also always-live —
  // they're broker balance-sheet fields without a "day" concept.
  // Initialize from whatever the underlying stores ALREADY have by the
  // time this component first renders — positionsStore / pulseHoldingsStore
  // (createDataStore) hydrate synchronously from a localStorage-backed disk
  // cache at module-eval time, before this component even mounts, so a
  // warm cache/reload often already has a real value here. Unconditionally
  // starting at 0 discarded that already-available value and held the
  // strip at 0 until the next poll landed (up to 5s) on every fresh page
  // load/reload — the actual zero-flash trigger (distinct from the
  // remount case _prevExecMode's init below already handles). A genuine
  // cold start with no cached data at all still yields 0 here, which is
  // the only honest value when nothing is known yet.
  // `?? null` (not `|| 0`, real-money fix 2026-10): a genuine `0` from the
  // store must not be coerced away — `||` treats `0` as falsy, `??` does
  // not. `null` (no poll landed yet this session) now renders as `—` via
  // fmtMoney below, matching the margin/cash pills' existing convention.
  let dispPositionsToday = $state(positionsDayPnlStore.total ?? null);
  let dispHoldingsToday  = $state(holdingsDayPnlStore.total ?? null);
  let _prevMktOpen       = isNseOpen() || isMcxOpen();
  // Initialize from the ACTUAL current mode, not a hardcoded 'idle' default.
  // executionMode is already live by the time this script runs (the store
  // subscribe below fires synchronously with the current value) — a
  // hardcoded 'idle' start made every fresh component mount (leaving/
  // returning to the (algo) layout area) misread as a market-open mode
  // transition on the first effect run, force-resetting dispPositionsToday/
  // dispHoldingsToday to 0 until the next poll landed.
  /** @type {string} */
  let _prevExecMode      = get(executionMode) || 'idle';
  // One-shot latch (item-6 fix, round 4): distinguishes "the app is
  // learning the real current mode for the first time after boot" (must
  // NOT reset the day-delta buffers) from "the operator manually switched
  // FROM idle TO another mode via the navbar mode picker" (MUST reset —
  // 'idle' is also a genuine, operator-selectable mode in dev; see
  // pickMode('idle') in (algo)/+layout.svelte). The boot-placeholder
  // resolution is always the FIRST mode change this component observes;
  // any transition after that is real operator action, even if it also
  // starts from 'idle'. Consumed (flips to true) the first time a mode
  // change is actually seen — see the $effect below.
  let _sawFirstModeChange = false;
  // P pill slots 1 + 2: ALL positions (no exchange filter), matching the
  // MarketPulse positions TOTAL row (gold standard SSOT). Includes NSE/BSE
  // equity intraday positions alongside F&O so the P pill stays in sync
  // with the Pulse positions total on every page.
  // baseDayPnlForPosition applies the new-position override (oq=0 → pnl).
  //
  // NO SSE delta here — MarketPulse TOTAL explicitly uses broker snapshot
  // `_broker_pnl` (= Σ r.pnl) without a live-tick delta so both surfaces
  // stay in sync. Adding a delta to slot 2 (lifetime P&L) would diverge from
  // the TOTAL row whenever SSE ticks arrive between polls, which is the root
  // cause of the operator-reported slot-2 inconsistency. Slot 1 (day P&L,
  // dispPositionsToday below) is now poll-only too (§1 redesign) — no live-
  // tick delta anywhere in either slot.
  // Moved to portfolioAggregates (portfolioStore.svelte.js) — reads from SSOT.
  const _livePositionsPnl = $derived(portfolioAggregates.livePositionsPnl);

  // P pill slot 2 — "Day Model P&L" (2026-12, operator request;
  // renamed from "Adjusted Market Change" on 2026-12-02, then relabeled
  // from "Theoretical Day P&L" to "Day Model P&L" on 2026-12-03 — same
  // metric, clearer label, forming an explicit pair with slot 1's "Day
  // Market P&L").
  // MODEL-DERIVED counterpart to slot 1's raw/actual Day Market P&L: the
  // frozen-vol Black-Scholes/Black-76 reprice delta since this morning's
  // baseline (backend: per-row `model_day_pnl` on each `PositionRow` — built
  // for the `loss-positions-total` guard redesign). Portfolio-wide (summed
  // across every row), matching this pill's own aggregate-across-accounts
  // shape — F&O only, so it is blind to equity P&L and to vega moves
  // (σ is frozen at this morning's value).
  //
  // 2026-12-01 redesign (per explicit operator decision — "it should be
  // derived in store, and used in navstrip"): no longer a backend-cached,
  // restart-fragile portfolio-wide scalar. The backend now attaches
  // `model_day_pnl` directly to EACH position row (`PositionRow.
  // model_day_pnl`, backend/api/schemas.py), and this pill reads
  // `portfolioAggregates.modelDayPnl` (portfolioStore.svelte.js),
  // a frontend-derived `$derived.by` that sums that per-row field itself
  // (via `sumModelDayPnl` in nav.js) — a gapped leg is skipped, never
  // zero-filled. Null (not 0) while no positions poll has ever landed this
  // session, or a real poll landed with zero rows resolvable (e.g. a
  // pure-equity book) — renders '—', never a fabricated 0 (same rule as
  // the other null-until-first-poll values on this strip).
  const _modelDayPnl = $derived(portfolioAggregates.modelDayPnl);
  // Holdings day P&L SSOT: holdingsDayPnlStore is the module-level singleton
  // that aggregates at 4 Hz via symbolTickCount throttle, mirroring the
  // positionsDayPnlStore pattern. Replaces the former inline _liveHoldingsToday
  // $derived so MarketPulse and PositionStrip share one computation path.
  // Live-LTP-recomputed holdings P&L — matches MarketPulse mergeHoldingRows
  // which computes `(liveHold − avg) × qty` when a live LTP is available.
  // A recent MarketPulse fix changed the TOTAL row to use this live formula
  // instead of the broker-snapshot `r.pnl`, so the H pill slot 3 must do the
  // same to stay in sync. Falls back to broker `h.pnl` when no live LTP is
  // available (cold-cache or missing symbol). Throttled to 4Hz maximum via
  // portfolioStore's own _tick counter, matching P:1, H:1, and P:3 cadence.
  // Moved to portfolioAggregates (portfolioStore.svelte.js) — reads from SSOT.
  const _liveHoldingsTotal = $derived(portfolioAggregates.liveHoldingsTotal);
  // Live LTP × qty from symbolStore, matching finalizeRows in pulseUnified.js:697.
  // Three-tier fallback:
  //   1. symbolStore ltp × qty  (live tick, most accurate)
  //   2. h.last_price × qty     (broker's last seen price — avoids cur_val=inv_val trap)
  //   3. h.cur_val              (broker computed value, may equal inv_val when last_price=0)
  // Tier 2 exists because when backend's last_price = 0 (Dhan/Groww zero-LTP case),
  // the backend sets cur_val = inv_val = average_price × qty (investment cost, not market
  // value). Using last_price × qty gives 0 (clearly missing) rather than an invented value.
  // Moved to portfolioAggregates (portfolioStore.svelte.js) — reads from SSOT.
  const _liveHoldingsValue = $derived(portfolioAggregates.liveHoldingsValue);

  // Freeze-at-close / reset-at-open for the TWO day-delta metrics.
  // Lifetime P/Hld/H mirror their live derived directly at render
  // time — they're never frozen.
  //
  // Track positionsDayPnlStore.total / holdingsDayPnlStore.total directly
  // as effect dependencies (not just _mktTick + _execMode) so the
  // dispPositionsToday / dispHoldingsToday assignment fires whenever the
  // underlying poll-driven aggregate actually changes (§1: both are
  // poll-only, no SSE-tick input) — not just on the rare _mktTick (market
  // session boundary, checked every 30s) / _execMode transitions. Without
  // this the effect's tracked deps were _mktTick + _execMode only — both
  // rare — so P updated on every poll (rendered directly from
  // _livePositionsPnl) while P∆ stayed stuck at the last-poll value until
  // the NEXT poll's unrelated _mktTick/_execMode re-run. Operator: "any
  // change in P is caused by change in P∆ — I see P∆ constant while P is
  // changing. Fix it."
  $effect(() => {
    void _mktTick;
    void _execMode;
    void positionsDayPnlStore.total;
    void holdingsDayPnlStore.total;
    const open = isNseOpen() || isMcxOpen();
    // modeChanged, with a one-shot exclusion for the DEV boot-time
    // placeholder resolution (item-6 fix, round 4 — see _sawFirstModeChange
    // above). Only the FIRST mode change this component ever observes is
    // exempted when it starts from 'idle' — that is the _bootMode()
    // placeholder (stores.js: "Dev defaults to IDLE... API confirms (or
    // upgrades) the value on the first poll cycle") resolving to the real
    // mode, not a genuine operator action. Every SUBSEQUENT transition
    // resets normally even if it also starts from 'idle' — 'idle' is also
    // a real, operator-selectable mode (pickMode('idle') in
    // (algo)/+layout.svelte), so a genuine mid-session idle→live/paper/etc.
    // switch must still clear the buffers like any other mode flip.
    const _rawModeChanged = _execMode !== _prevExecMode;
    const _isBootIdleResolution = _rawModeChanged && !_sawFirstModeChange && _prevExecMode === 'idle';
    if (_rawModeChanged) _sawFirstModeChange = true;
    const modeChanged = _rawModeChanged && !_isBootIdleResolution;
    // 2026-10 refinement: these two triggers need DIFFERENT treatment, not
    // a shared reset. Closed→Open is a genuine session boundary where 0
    // is mathematically correct (no price move since open yet). A mode
    // switch is NOT a session boundary — it just means "viewing a
    // different mode's data that hasn't loaded yet"; resetting to 0 there
    // discards a real, valid number right before the reload replaces it.
    const _isOpenTransition = open && !_prevMktOpen;
    if (_isOpenTransition || modeChanged) {
      // Closed → Open transition: the day's P&L genuinely IS zero at the
      // instant a new session opens — 0 here is correct, not a
      // placeholder. Snapshot "now" so we suppress stale day_change_val
      // (from the prior session) until a fetch that lands AFTER this
      // moment arrives. Force _load() immediately instead of waiting on
      // the shared poller's next tick.
      //
      // Execution-mode switch: leave dispPositionsToday/dispHoldingsToday
      // FROZEN at their last value — do not reset at all. The post-reload
      // branch below (pFresh/hFresh) updates them in place once the new
      // mode's fresh data lands, so there's zero flicker to 0 or — mid-
      // switch. Same frozen-last-good pattern as portfolioAggregates'
      // `_lastLiveXxx` sentinels. Without this branch running at all, a
      // mid-session SIM↔LIVE flip would leave dispPositionsToday tracking
      // the old engine's P&L until the next poll naturally arrives — that
      // part is unchanged; only the "blank to 0 first" step is removed.
      if (_isOpenTransition) {
        dispPositionsToday = 0;
        dispHoldingsToday  = 0;
      }
      cachedDelete('strip.frozen');
      _openTransitionAt = Date.now();
      untrack(() => { _load(); });
    }
    _prevMktOpen  = open;
    _prevExecMode = _execMode;
    // During market open, suppress the live-derived assignment for a
    // given slot until THAT slot's own backing store reports a fetch
    // (lastFetch) that actually landed AFTER the open transition —
    // otherwise positions[].day_change_val is stale from yesterday.
    // Gated per-slot (not via one shared early-return) so a lagging
    // holdings fetch can never hold the positions slot hostage, and
    // vice versa — see _openTransitionAt's doc comment for why this is
    // keyed off each store's own lastFetch instead of the shared
    // bookPollerTick-driven _pollCycleStamp.
    const pFresh = isSlotFreshAfterTransition(open, positionsStore.lastFetch,      _openTransitionAt);
    const hFresh = isSlotFreshAfterTransition(open, pulseHoldingsStore.lastFetch,  _openTransitionAt);
    // Always mirror the live derived. During open hours it tracks SSE
    // ticks live; during closed hours it equals Σ snapshot.day_pnl —
    // the LAST in-session P&L per the market-close-snapshot rule. The
    // prior localStorage freeze dance went stale when the snapshot
    // writer logged zeros (auth outage) and never recovered — operator
    // saw 0.0 instead of the real ₹84k positions P∆. The snapshot is
    // now the SSOT so we read from it directly.
    // Guard: only overwrite dispPositionsToday/dispHoldingsToday when the
    // live derived is meaningful — prevents a zero flash during tab return
    // (post-hibernation SSE reconnect) or the brief live→snapshot gap at
    // market close when positions briefly clear before the snapshot arrives.
    // Rule: if total is non-zero → update; if total is zero AND the list is
    // CONFIRMED empty (not just degraded) → reset to 0 (no positions); if
    // total is zero BUT positions exist, OR the store is currently degraded
    // (backend-tagged stale_accounts substitution — positionsStore.meta.
    // degraded) → keep previous value (prevents flash to 0 while stores are
    // reloading, and prevents the exact real-money "0 instead of last-known-
    // good" bug this guard exists to prevent from firing on a masked/
    // substituted failure that happens to parse to an empty array).
    // Real-money fix (2026-10): distinguish "broker confirmed genuinely
    // flat" (a real 0, render 0) from "no poll has landed yet this
    // session" (null/unknown, render — via fmtMoney). Before this fix,
    // positionsDayPnlStore.total/holdingsDayPnlStore.total coerced null to
    // 0 internally, so these two cases were indistinguishable here.
    // newPTotal/newHTotal is only null before the very first successful
    // live cycle this session — after that, portfolioStore's own
    // freeze-to-last-good mechanism (`_last`) carries forward a real
    // number forever, even while degraded — so the fallback branches
    // below are a true cold-start edge case, not a steady-state path.
    if (pFresh) {
      const newPTotal = positionsDayPnlStore.total;
      if (newPTotal != null) {
        dispPositionsToday = newPTotal;
      } else if (positions.length === 0 && !positionsStore.meta?.degraded && positionsStore.value != null) {
        // Confirmed-empty: a poll has actually landed (positionsStore.value
        // is populated, not the pre-poll placeholder) AND it found zero
        // positions — a genuine broker-confirmed flat book.
        dispPositionsToday = 0;
      } else {
        // Genuinely unknown — no poll has landed yet. Render —, not 0.
        dispPositionsToday = null;
      }
    }
    if (hFresh) {
      const newHTotal = holdingsDayPnlStore.total;
      if (newHTotal != null) {
        dispHoldingsToday = newHTotal;
      } else if (holdings.length === 0 && !pulseHoldingsStore.meta?.degraded && pulseHoldingsStore.value != null) {
        dispHoldingsToday = 0;
      } else {
        dispHoldingsToday = null;
      }
    }
    if (!open) return;
  });
  // Live cash — Kite's `avail.cash` (direct funds only — NOT Kite's
  // `avail.live_balance`, which is a different field that also includes
  // collateral) summed across accounts. Falls back to `cash` if the
  // backend hasn't surfaced `live_cash` yet (older deploys). Rendered as
  // the M pill's 3rd value (2026-12 simplification — folded in from the
  // now-removed standalone C pill, so margin room and cash-buying-power
  // read together at a glance: "what's my limit for buying another
  // option right now").
  // Moved to portfolioAggregates (portfolioStore.svelte.js) — reads from SSOT.
  const liveCashTotal = $derived(portfolioAggregates.liveCashTotal);

  // Expiry profit and per-account map now come from positionsDerivedStore
  // (the unified 4 Hz SSOT). PositionStrip no longer computes these locally.
  // Margin: available (what's deployable) and total (used + avail = full
  // capacity). Pill shows avail / total / live cash to match the operator's
  // mental model "what room do I have, out of what I'd have if everything
  // unlocked, and what can I actually spend right now". Util % is no
  // longer surfaced — total clarifies the same
  // signal without needing a percentage.
  // Moved to portfolioAggregates (portfolioStore.svelte.js) — reads from SSOT.
  const marginAvail = $derived(portfolioAggregates.marginAvail);
  const marginTotal = $derived(portfolioAggregates.marginTotal);

  function fmtMoney(/** @type {number|null} */ v) {
    // Explicit null guard (real-money fix, 2026-09): aggCompact(null)
    // already renders '—' — `isFinite(null)` is true (Number(null)===0)
    // so the old `!isFinite(v)` check silently skipped past null and
    // relied on that accidental fallthrough. Made explicit so genuinely-
    // unknown (no poll landed yet) never risks rendering '0' if either
    // helper's null handling ever changes independently.
    if (v == null) return '—';
    if (!isFinite(v)) return '0';
    return aggCompact(v);
  }

  // Drive the flash helper off poll-cycle completions ONLY (the
  // tick-pulse path was reverted after the operator reported that
  // order buttons stopped firing while it was enabled — the extra
  // store subscriber + setTimeout chain was saturating the scheduler).
  // Liveness during tick bursts is conveyed via the per-cell ticks
  // already (positions/holdings values update via fine-grained
  // SvelteMap reactivity) — flash + summary cells refresh on poll.
  $effect(() => {
    _pollCycleStamp;
    untrack(() => {
      flash.update('P',    _livePositionsPnl);
      flash.update('Pt',   _modelDayPnl);
      flash.update('PE',   positionsDerivedStore.expiryTotal);
      flash.update('M',    marginAvail);
      flash.update('Mt',   marginTotal);
      flash.update('Cash', liveCashTotal);
      flash.update('Pd',   dispPositionsToday);
      flash.update('HDd',  dispHoldingsToday);
      flash.update('Hd',   _liveHoldingsTotal);
      flash.update('H',    _liveHoldingsValue);
    });
  });

  // Heartbeat pulse — fires a brief amber tint across the whole strip
  // on every successful poll cycle, independent of whether values
  // moved. Without this, off-hours polls (when values are stable) +
  // the createTickFlash first-sample-baseline rule leave the strip
  // completely static — operator: "I don't see any animation
  // refreshing nav strip". Heartbeat is a faint "data just refreshed"
  // signal, distinct from the per-cell directional flash (which still
  // fires when values move).
  //
  // Gate: skip the heartbeat when both markets are closed. The book
  // poller still fires during closed hours (intentionally, to refresh
  // snapshot / cash / margin data) but no live LTP ticks are arriving.
  // Pulsing the strip during closed hours misleads the operator into
  // thinking live prices are updating. _mktTick is a $state that flips
  // on every session-boundary tick from the shared marketOpenStore
  // subscription above, so the effect re-evaluates automatically at
  // market open/close.
  //
  // ROOT CAUSE FOUND (2026-09-30) — this effect's own wiring was always
  // correct (verify: _pollCycleStamp is genuine $state fed by
  // bookPollerTick every poll; _dataChangedTick leaves 0 on the very
  // first _load(); an @keyframes animation beats a plain declaration of
  // the same property in the cascade, so .ps-stale never suppressed it).
  // The actual bug lived upstream in marketDataStores.svelte.js: the
  // book-poller cadence was silently collapsing from 5s to 30min for the
  // entire NSE-closed/MCX-open window (15:30-23:30 IST, ~8h/day) because
  // it used the NSE-only holdings snapshot flag as a "market closed"
  // proxy. With bookPollerTick stalled at 30min, _pollCycleStamp barely
  // moved, so this effect (and live positions/margin/cash refresh) went
  // quiet for long stretches. Fixed at the source — see
  // marketDataStores.svelte.js's _tickBookPollers() _wantMs comment.
  let _heartbeatOn = $state(false);
  /** @type {ReturnType<typeof setTimeout> | null} */
  let _heartbeatTimer = null;
  $effect(() => {
    void _pollCycleStamp;  // fire on every 5s bookPollerTick during open hours
    if (_dataChangedTick === 0) return; // skip mount — no data yet
    if (_mktTick === 0) return;         // both markets closed — slate pulse handles it
    _heartbeatOn = true;
    if (_heartbeatTimer) clearTimeout(_heartbeatTimer);
    // 300ms — unified duration (tick-bus synchrony). Previously 450ms.
    _heartbeatTimer = setTimeout(() => {
      _heartbeatOn = false;
      _heartbeatTimer = null;
    }, 300);
  });

  // Closed-hours poll pulse — dim slate border flash when both markets are
  // closed but the background poller still refreshes broker data (positions,
  // holdings, funds, margins, settlement updates). Distinct from the amber
  // heartbeat: slate palette signals "data refreshed, no live ticks."
  // Driven by _dataChangedTick so it only fires when broker data actually
  // changed (not on every 5s book-poller tick against a 30s cache).
  let _pollPulseOn = $state(false);
  /** @type {ReturnType<typeof setTimeout> | null} */
  let _pollPulseTimer = null;
  $effect(() => {
    if (_dataChangedTick === 0) return; // skip mount — no data yet
    if (_mktTick !== 0) return;         // at least one market open — amber handles it
    _pollPulseOn = true;
    if (_pollPulseTimer) clearTimeout(_pollPulseTimer);
    _pollPulseTimer = setTimeout(() => {
      _pollPulseOn = false;
      _pollPulseTimer = null;
    }, 300);
  });

  // Tick-bus border shimmer (dead code removed): a per-tick sky/indigo
  // gradient underline driven by tickBus was scaffolded here (createFreshnessShimmer,
  // .notify('strip')) but the notify() call was removed before shipping —
  // flash discipline limits per-tick animation to the ltp/spot/chg% columns
  // only (see `flash` above). The unused tickBus subscription, _shimmer
  // instance, and .cell-freshness-pulse wiring were removed as dead code.
</script>

<div class={'ps-strip' + (_heartbeatOn ? ' ps-heartbeat' : '') + (_pollPulseOn ? ' ps-poll-pulse' : '') + (_isStale ? ' ps-stale' : '')}
     title={_isStale ? `Showing last-known-good — STALE@${_staleSinceStr}` : undefined}>
  <div class="ps-strip-scroll scroll-x">
  <span class="ps-agg">
    <span class="ps-agg-k ps-k-p"><InfoHint popup panel label="P" accentColor="#fbbf24"
      title="P — Positions P&L"
      text="<b>Day Market P&L:</b> (realised + unrealised) − prior settlement snapshot, all accounts.<br><br><b>Day Model P&L:</b> Model-derived (mark-to-model) F&O-only counterpart to Day Market P&L — frozen-vol (Black-Scholes/Black-76) reprice delta since this morning's baseline. Blind to equity P&L and to vega (volatility) moves, since the vol input is frozen at this morning's value.<br><br><b>Lifetime P&L:</b> Cumulative since position opened. Includes realised + unrealised.<br><br><b>Expiry P&L:</b> Projected F&O value at expiry — intrinsic value (option payoff at spot, or spot itself for futures) minus cost basis, plus any realised P&L on the position." /></span>
    <span class={'ps-agg-v ' + (dispPositionsToday > 0 ? 'ps-pos' : dispPositionsToday < 0 ? 'ps-neg' : 'ps-flat') + ' ' + flash.classOf('Pd')}
      style="cursor:pointer"
      role="button"
      tabindex="0"
      title={positionsStore.meta?.degraded ? `Click for account breakdown — STALE@${_staleSinceStr}` : 'Click for account breakdown'}
      onclick={(e) => _openBreakdown(e, 'P')}
      onkeydown={(e) => (e.key === 'Enter' || e.key === ' ') && _openBreakdown(e, 'P')}
      >{fmtMoney(dispPositionsToday)}</span
    ><span class="ps-agg-sep">|</span
    ><!-- Day Model P&L — MODEL-DERIVED (frozen-vol reprice), distinct
         from the raw/actual Day Market P&L to its left. .ps-model signals
         "model, not actual" without borrowing another pill's hue.
         Renamed from "Adjusted Market Change" 2026-12-02, then relabeled
         from "Theoretical Day P&L" 2026-12-03 (clearer label, same metric).
         Wired to `portfolioAggregates.modelDayPnl`
         (portfolioStore.svelte.js) — a per-request, frontend-derived sum
         of each position row's own `model_day_pnl` field, no longer
         dependent on a backend live-tick cache or a process restart.
         null (never a fabricated 0) whenever no positions poll has ever
         landed this session, or a real poll landed and zero rows had a
         resolvable value (e.g. the book holds no F&O underlying). --><span class={'ps-agg-v ps-model ' + (_modelDayPnl > 0 ? 'ps-pos' : _modelDayPnl < 0 ? 'ps-neg' : 'ps-flat') + ' ' + flash.classOf('Pt')}
      style="cursor:pointer" role="button" tabindex="0"
      title="Day Model P&L — model-derived, F&O only"
      onclick={(e) => _openBreakdown(e, 'P')}
      onkeydown={(e) => (e.key === 'Enter' || e.key === ' ') && _openBreakdown(e, 'P')}
      >{fmtMoney(_modelDayPnl)}</span
    ><span class="ps-agg-sep">|</span
    ><span class={'ps-agg-v ' + (_livePositionsPnl > 0 ? 'ps-pos' : _livePositionsPnl < 0 ? 'ps-neg' : 'ps-flat') + ' ' + flash.classOf('P')}
      style="cursor:pointer" role="button" tabindex="0"
      onclick={(e) => _openBreakdown(e, 'P')}
      onkeydown={(e) => (e.key === 'Enter' || e.key === ' ') && _openBreakdown(e, 'P')}
      >{fmtMoney(_livePositionsPnl)}</span
    ><span class="ps-agg-sep">|</span
    ><span class={'ps-agg-v ps-exp ' + flash.classOf('PE')}
      style="cursor:pointer" role="button" tabindex="0"
      onclick={(e) => _openBreakdown(e, 'P')}
      onkeydown={(e) => (e.key === 'Enter' || e.key === ' ') && _openBreakdown(e, 'P')}
      >{fmtMoney(positionsDerivedStore.expiryTotal)}</span
    >
  </span>
  <!-- Margin pill: available / total (used + avail) / available cash for
       buying options (2026-12: folded in from the now-removed standalone
       C pill — this is the figure that tells the operator their limits
       for buying options). Operator wants the "room I have / full
       capacity" framing rather than util %. -->
  <span class="ps-agg">
    <span class="ps-agg-k ps-k-m"><InfoHint popup panel label="M" accentColor="#a78bfa"
      title="M — Margin"
      text="<b>Available:</b> Cash deployable for new orders = Total − used margin. Updated after every fill.<br><br><b>Total:</b> Full collateral across all accounts = Available + margin blocked for open positions.<br><br><b>Cash:</b> Live deployable cash (buying power) — this tells you your limits for buying options right now." /></span>
    <span class={'ps-agg-v ' + (marginAvail > 0 ? 'ps-margin' : marginAvail < 0 ? 'ps-neg' : 'ps-flat') + ' ' + flash.classOf('M')}
      style="cursor:pointer" role="button" tabindex="0"
      onclick={(e) => _openBreakdown(e, 'M')}
      onkeydown={(e) => (e.key === 'Enter' || e.key === ' ') && _openBreakdown(e, 'M')}
      >{fmtMoney(marginAvail)}</span
    ><span class="ps-agg-sep">|</span
    ><span class={'ps-agg-v ' + (marginTotal > 0 ? 'ps-margin-dim' : marginTotal < 0 ? 'ps-neg' : 'ps-flat') + ' ' + flash.classOf('Mt')}
      style="cursor:pointer" role="button" tabindex="0"
      onclick={(e) => _openBreakdown(e, 'M')}
      onkeydown={(e) => (e.key === 'Enter' || e.key === ' ') && _openBreakdown(e, 'M')}
      >{fmtMoney(marginTotal)}</span
    ><span class="ps-agg-sep">|</span
    ><span class={'ps-agg-v ' + (liveCashTotal > 0 ? 'ps-cash' : liveCashTotal < 0 ? 'ps-neg' : 'ps-flat') + ' ' + flash.classOf('Cash')}
      style="cursor:pointer" role="button" tabindex="0"
      onclick={(e) => _openBreakdown(e, 'M')}
      onkeydown={(e) => (e.key === 'Enter' || e.key === ' ') && _openBreakdown(e, 'M')}
      >{fmtMoney(liveCashTotal)}</span
    >
  </span>
  <span class="ps-agg">
    <span class="ps-agg-k ps-k-h"><InfoHint popup panel label="H" accentColor="#22d3ee"
      title="H — Holdings"
      text="<b>Today MTM:</b> Live LTP − prev close × qty for long-term holdings. Intraday only.<br><br><b>Value:</b> Broker-reported current market value across all accounts.<br><br><b>Lifetime P&L:</b> Cumulative since purchase = (current − avg cost) × qty." /></span>
    <span class={'ps-agg-v ' + (dispHoldingsToday > 0 ? 'ps-pos' : dispHoldingsToday < 0 ? 'ps-neg' : 'ps-flat') + ' ' + flash.classOf('HDd')}
      style="cursor:pointer" role="button" tabindex="0"
      onclick={(e) => _openBreakdown(e, 'H')}
      onkeydown={(e) => (e.key === 'Enter' || e.key === ' ') && _openBreakdown(e, 'H')}
      >{fmtMoney(dispHoldingsToday)}</span
    ><span class="ps-agg-sep">|</span
    ><span class={'ps-agg-v ps-cash ' + flash.classOf('H')}
      style="cursor:pointer" role="button" tabindex="0"
      onclick={(e) => _openBreakdown(e, 'H')}
      onkeydown={(e) => (e.key === 'Enter' || e.key === ' ') && _openBreakdown(e, 'H')}
      >{fmtMoney(_liveHoldingsValue)}</span
    ><span class="ps-agg-sep">|</span
    ><span class={'ps-agg-v ' + (_liveHoldingsTotal > 0 ? 'ps-pos-dim' : _liveHoldingsTotal < 0 ? 'ps-neg-dim' : 'ps-flat') + ' ' + flash.classOf('Hd')}
      style="cursor:pointer" role="button" tabindex="0"
      onclick={(e) => _openBreakdown(e, 'H')}
      onkeydown={(e) => (e.key === 'Enter' || e.key === ' ') && _openBreakdown(e, 'H')}
      >{fmtMoney(_liveHoldingsTotal)}</span
    >
  </span>
  </div>
  {#if _breakdown.open}
    <!-- Escape handled by the layerStack coordinator (the $effect above)
         instead of a local onkeydown — see that effect's comment. -->
    <div class="ps-breakdown-overlay" role="presentation"
         onclick={() => (_breakdown.open = false)}>
      <div class="ps-breakdown-panel"
           style="left:{_breakdown.left}px; top:{_breakdown.top}px"
           role="dialog" tabindex="-1"
           onclick={(e) => e.stopPropagation()}
           onkeydown={(e) => e.stopPropagation()}>
        <div class="ps-bd-header canonical-modal-header">
          <span class="ps-bd-title">
            {_breakdown.slot === 'P' ? 'Positions P&L'
              : _breakdown.slot === 'M' ? 'Margin'
              : 'Holdings'}
          </span>
          <button class="ps-bd-close" onclick={() => (_breakdown.open = false)} aria-label="Close">×</button>
        </div>
        <div class="ps-bd-body">
          <NavBreakdown activeSlot={_breakdown.slot} expiryByAcct={positionsDerivedStore.expiryByAcct} />
        </div>
      </div>
    </div>
  {/if}
</div>

<style>
  .ps-strip {
    /* Fixed band below the navbar (which is also fixed at top:0).
       49px = 48px navbar height + 1px navbar border-bottom, so the
       ps-strip sits flush below the navbar's bottom edge with no
       overlap. Horizontal padding matches .algo-nav-inner /
       .algo-footer (0 0.5rem) so all three sticky-chrome elements
       have inner content aligned along the same vertical lines. */
    position: fixed;
    top: 49px;
    left: 0;
    right: 0;
    z-index: 49;
    /* Operator (mobile): "very thin gap between navstrip top and the
       navbar's border, showing page text through the slit when
       scrolling." Root cause: navbar (position:fixed, z-index 50) and
       ps-strip (position:fixed, z-index 49) are two independently
       composited fixed layers that ABUT exactly at 49px rather than
       overlapping. On mobile (fractional device-pixel-ratio screens,
       and iOS/Android's per-layer sub-pixel snapping during scroll
       repaints), each layer's edge can round to a different physical
       pixel, leaving a hairline strip where NEITHER layer paints —
       exposing whatever scrolls underneath. Fix: extend ps-strip's own
       background 2 CSS px upward via box-shadow (no blur, no layout
       impact — top/height/z-index all unchanged, so the page-header /
       algo-content calc() offsets elsewhere stay valid). In normal
       rendering this sits entirely underneath the navbar's own opaque
       paint (higher z-index) and is invisible; it only matters in the
       rounding-gap case, where it backfills the seam with the same
       --algo-bg-elev1 tone as both the navbar and this strip's own top
       gradient stop, so no seam can show through regardless of which
       side mis-rounds. */
    box-shadow: 0 -2px 0 0 var(--algo-bg-elev1);
    height: 1.5rem;
    box-sizing: border-box;
    /* Slice AT audit fix — was `#0a1020 → #131c33`, an off-token
       second stop. Anchor both stops on the chrome elevation tokens
       so the band reads as a sibling of navbar + footer. */
    background: linear-gradient(180deg, var(--algo-bg-elev1) 0%, #0f1828 100%);
    /* Operator (2026-09-30): "make navstrip bottom border a little
       lighter" — was the shared --algo-amber-border-soft token
       (rgba(251,191,36,0.30), also used elsewhere in app.css); scoped
       override here only, so other consumers of that token are
       unaffected. */
    border-bottom: 1px solid rgba(251, 191, 36, 0.18);
    color: var(--algo-slate);
    font-family: var(--font-numeric);
    font-size: var(--fs-sm);
    letter-spacing: 0.02em;
    text-decoration: none;
    user-select: none;
    transition: background 0.08s, border-bottom-color 0.18s;
    /* The fixed shell itself never scrolls and never overflows — see
       .ps-strip-scroll below. Mobile fix (2026-10-21) — operator: "when
       navstrip content [is] beyond the viewport width on mobile, it is
       expanding the width of the container and making the container
       shift to the left." Root cause: overflow-x:auto used to sit
       directly ON this position:fixed shell (left:0/right:0), the same
       element iOS/Android treat as the scroll container. A
       position:fixed element that is also its own horizontal scroll
       container is a known mobile-WebKit trap — elastic bounce /
       momentum handoff at the scroll boundary visually drags the fixed
       box itself (the 2026-09-30 fix below addressed the "shifts right"
       half of this with overscroll-behavior-x: contain, but the
       underlying coupling — scrollable surface == the fixed box —
       remained, and could still manifest as the box appearing to grow/
       shift on the other edge). Fixed by decoupling: this shell stays a
       plain, non-scrolling rectangle (overflow: hidden, so it can never
       itself widen or clip badly); a new inner `.ps-strip-scroll` div
       (ordinary static content, NOT position:fixed) owns the actual
       horizontal scrolling — the same "scrollable content area inside a
       fixed-size chrome shell" pattern used by every card's button-group
       header (CLAUDE.md "UI Card Button Group" / feedback_card_button_
       group). */
    overflow: hidden;
  }
  .ps-strip-scroll {
    display: flex;
    align-items: center;
    justify-content: flex-start;
    /* Operator (2026-12-01): "separate navstrip 3 element groups with a
       little more space" — this flex row has exactly 3 children (the P/
       M/H .ps-agg pills, see the template above), so bumping its own gap
       directly adds breathing room before M and before H without
       touching any value's own internal spacing (.ps-agg/.ps-agg-sep
       keep their own zero/tight gaps). 2026-12-04 correction: mobile
       USED to override this gap down to 0.15rem ("tuned-for-overflow"),
       which silently undid this exact fix on mobile only — the operator
       confirmed the gap must be identical on both. The mobile media
       query below no longer sets `gap` at all, so it inherits this
       value unconditionally. */
    gap: 1rem;
    height: 100%;
    box-sizing: border-box;
    padding: 0 0.75rem 0 0.5rem;
    overflow-y: hidden;
    /* Keeps a continuing swipe from handing momentum off to the page
       once this inner scroller hits its edge — same reasoning as the
       2026-09-30 fix, just moved to the element that now actually owns
       the scroll. */
    overscroll-behavior-x: contain;
  }
  /* Heartbeat — fires on every successful 30s poll completion via a
     class toggle that resolves after 300ms (unified tick-bus duration).
     Amber glow pulse that reads as "data refreshed" without competing
     with the per-cell directional flash. Operator: "I don't see any
     animation refreshing nav strip". */
  @keyframes ps-heartbeat-pulse {
    0%   { border-bottom-color: rgba(251, 191, 36, 0.20); }
    30%  { border-bottom-color: rgba(251, 191, 36, 0.55); }
    100% { border-bottom-color: rgba(251, 191, 36, 0.20); }
  }
  .ps-strip.ps-heartbeat {
    animation: ps-heartbeat-pulse 300ms ease-out forwards;
  }
  /* Stale-data indicator — amber tint when any book store is degraded
     (backend-tagged stale_accounts substitution, positionsStore.meta.
     degraded et al.) or has a genuine fetch error (_isStale, computed
     above from the stores' reactive .meta/.error). Color-codes the
     strip without an intrusive banner message. */
  .ps-strip.ps-stale {
    background: linear-gradient(180deg, #1a1200 0%, #1a1500 100%);
    /* A10 (2026-09 audit) — was a third, off-token orange
       rgba(251,146,60,0.6); pointed at the canonical --algo-amber/
       --c-action hue (#fbbf24, same as BrokerHealthBadge's stale state),
       alpha (0.6) preserved via color-mix so the border's visual weight
       is unchanged. MarketPulse's separate grey-hatch stale treatment is
       untouched — the broader "one stale metaphor everywhere" question
       stays open for the operator.
       REVERTED (2026-09-29) — the A10 amber (#fbbf24-derived color-mix)
       collides with @keyframes ps-heartbeat-pulse below, which animates
       this SAME property through rgba(251,191,36, 0.20→0.55→0.20) — a
       near-identical amber hue/alpha. .ps-heartbeat and .ps-stale CAN
       both be applied at once (independent booleans), so the 300ms
       heartbeat pulse became imperceptible against the resting stale
       border. Back to the distinct orange so the pulse stays visible
       when a strip is both heartbeating and stale.
       Lightened (2026-09-30) — operator: "make navstrip bottom border
       a little lighter". 0.6 → 0.4 alpha, same hue. */
    border-bottom-color: rgba(251, 146, 60, 0.4);
  }
  /* Closed-hours poll pulse — dim slate border flash when both markets are
     closed but broker data still refreshes (positions, holdings, funds,
     margins, settlement). Distinct from the amber heartbeat: slate signals
     "data refreshed, no live ticks." Same 300ms gate as the heartbeat. */
  .ps-strip.ps-poll-pulse {
    border-bottom-color: rgba(126, 151, 184, 0.60);
    background: linear-gradient(180deg, #0a1020 0%, #141c2e 100%);
  }

  @media (prefers-reduced-motion: reduce) {
    .ps-strip.ps-heartbeat { animation: none; transition: none; }
    .ps-strip.ps-poll-pulse { transition: none; }
  }
  .ps-strip:hover {
    background: linear-gradient(180deg, #0a1020 0%, #1a2746 100%);
  }

  .ps-agg {
    display: inline-flex;
    align-items: baseline;
    gap: 0;
    flex-shrink: 0;
    cursor: pointer;
  }
  .ps-agg-k {
    font-size: var(--fs-md);
    font-weight: 800;
    text-transform: uppercase;
    letter-spacing: 0.02em;
    margin-right: 0.25rem;
  }
  /* Per-pill label accent — each pill identifier gets its own hue */
  .ps-k-p { color: var(--c-action); }           /* P — amber  */
  .ps-k-m { color: var(--algo-violet); }        /* M — violet */
  .ps-k-h { color: var(--algo-cyan); }          /* H — cyan   */
  .ps-agg-v {
    font-size: var(--fs-lg);
    font-weight: 700;
    font-variant-numeric: tabular-nums;
  }
  /* Pipe between the two values inside a paired chip. Muted slate
     so the value glyphs read as the primary signal and the pipe is
     just a divider. Zero margin + zero gap so it sits flush against
     the values with no surrounding space. */
  .ps-agg-sep {
    color: var(--algo-muted);
    margin: 0;
    font-weight: 400;
  }

  .ps-pos     { color: var(--c-long); }
  .ps-neg     { color: var(--c-short); }
  .ps-pos-dim { color: var(--algo-green-text); }   /* slot 2 of paired P&L — pastel green */
  .ps-neg-dim { color: var(--algo-red-text); }     /* slot 2 of paired P&L — pastel red   */
  .ps-flat    { color: var(--algo-slate); }
  /* Negative cash (margin debt) flips to red via .ps-neg. Reused by the M
     pill's 3rd value (available cash) and the H pill's value slot — both
     are non-directional magnitudes, same bright-sky hue. */
  .ps-cash     { color: #7dd3fc; }
  /* Margin capacity — violet, clearly distinct from cash sky-blue. */
  .ps-margin     { color: var(--algo-violet); }           /* slot 1: available (bright violet) */
  .ps-margin-dim { color: var(--algo-violet-text); }      /* slot 2: total capacity (pastel violet) */
  /* Expiry profit — amber action palette; signals a time-bound outcome. */
  .ps-exp  { color: var(--c-action); }
  /* Day Model P&L (P pill slot 2, renamed from "Adjusted Market
     Change" 2026-12-02; relabeled from "Theoretical Day P&L" 2026-12-03) —
     MODEL-DERIVED, distinct from the raw/actual Day Market P&L beside it.
     Italic + a dashed underline signal "model estimate"
     without borrowing another pill's hue (amber/violet/sky/cyan are all
     already spoken for). Sign-aware color (ps-pos/ps-neg/ps-flat). */
  .ps-model {
    /* Operator (2026-12-02): "there is also dotted bar below the
       field. remove that too." — the dashed underline this used to
       signal "model estimate" is removed; italic + reduced opacity
       alone still read as distinct from the raw/actual Day P&L slot
       beside it. */
    font-style: italic;
    opacity: 0.85;
  }

  /* InfoHint inside pill label — inherit the pill hue so P/M/H
     keep their amber/violet/cyan accent. Strip the chip's own
     circular styling: it renders as a plain colored letter. */
  .ps-agg-k :global(.info-btn) {
    color: inherit;
    font-size: inherit;
    font-weight: 700;
    padding: 0;
    background: none;
    border: none;
    cursor: pointer;
    width: auto;
    height: auto;
    border-radius: 0;
    font-style: normal;
    line-height: inherit;
  }
  @media (max-width: 640px) {
    /* Pills flow left-to-right; .ps-strip-scroll scrolls horizontally
       when content overflows. Right side clips cleanly — no overlapping.
       No justify-content: space-between (that was the overlap cause).
       2026-12-04 (operator): the inter-group gap must match desktop's
       1rem, not a separate "tuned-for-overflow" mobile value — the strip
       already scrolls horizontally when content overflows (see above),
       so a wider gap costs a little more scroll distance, not breakage.
       `gap` is intentionally NOT re-set here anymore; it inherits the
       base `.ps-strip-scroll` rule's `gap: 1rem`, so mobile and desktop
       can never again silently diverge the way they just did. */
    .ps-strip-scroll { padding: 0 0.25rem; }
    .ps-agg     { gap: 0; flex-shrink: 0; }
    .ps-agg-k   { font-size: var(--fs-sm); }
    .ps-agg-v   { font-size: var(--fs-sm); }
  }
  @media (max-width: 380px) {
    /* Narrowest phones — drop one more notch. */
    .ps-strip-scroll { padding: 0 0.2rem; }
    .ps-agg-k   { font-size: var(--fs-xs); }
    .ps-agg-v   { font-size: var(--fs-xs); }
  }

  /* Canonical header for the NavBreakdown popup — title + close button.
     Title uses cyan-text (same as BrokerHealthBadge / former nav-bd-title).
     Close button mirrors .bh-close in BrokerHealthBadge. */
  .ps-bd-header {
    justify-content: space-between;
    flex-shrink: 0;
  }
  .ps-bd-title {
    font-family: var(--font-numeric);
    font-size: var(--fs-md);
    font-weight: 700;
    letter-spacing: 0.08em;
    color: var(--algo-cyan-text);
    text-transform: uppercase;
  }
  .ps-bd-close {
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
    cursor: pointer;
    outline: none;
    background: var(--close-btn-danger-bg);
    transition: background 0.1s;
    flex-shrink: 0;
  }
  .ps-bd-close:hover { background: var(--close-btn-danger-bg-hover); }

  .ps-breakdown-overlay {
    position: fixed;
    inset: 0;
    z-index: calc(var(--z-dropdown) - 1);
    background: transparent;
  }
  .ps-breakdown-panel {
    position: fixed;
    width: min(25.2rem, calc(100vw - 16px));
    max-height: 70vh;
    /* 2026-10-17 fix (operator: "the x button location... they are not
       at the right side. there is a gap") — this used to put
       `overflow-y: auto` directly on THIS element, the same one that
       also contains `.ps-bd-header`/`.ps-bd-close`. Every other
       dark-theme popup on the algo side (BrokerHealthBadge, ChartModal,
       ActivityLogModal, AddToPulseModal, AgentFireModal — the
       `.algo-modal`/canonical-modal-header convention) keeps the header
       OUTSIDE any scrolling container, with only an inner body div
       scrolling — so the header's own right-padding (0.85rem, from
       `canonical-modal-header`) is always what determines the close
       button's distance from the panel's true right edge. Here, when
       `NavBreakdown`'s content was tall enough to trigger a scrollbar,
       the scrollbar's own gutter width ate into the shared scrolling
       box's content area — INCLUDING the header's row, since it shared
       the same scroll container — visibly pushing `.ps-bd-close` left
       of where every other modal's close button sits, inconsistent
       purely depending on whether the content happened to be tall
       enough to scroll. Fixed by switching to the SAME recipe
       `.algo-modal` itself uses (`overflow: hidden` + flex column) and
       moving the scrollable area to the new `.ps-bd-body` wrapper below
       (mirrors `.bh-modal-body`) — the header never scrolls, regardless
       of how tall `NavBreakdown` renders. */
    overflow: hidden;
    display: flex;
    flex-direction: column;
    /* fix(ui): unify with BrokerHealthBadge's .algo-modal (app.css's
       canonical dark-popup recipe uses var(--card-bg-gradient) directly —
       the established convention across ~10 other dark-theme popup/card
       surfaces). This panel only ever renders inside .algo-viewport
       .card-theme-dark (never the cream theme), so the theme-agnostic
       --card-bg indirection was unnecessary and left room for the two
       popups to drift if either's DOM nesting ever changed.
       Border/radius actually converged onto .algo-modal's real values
       (2026-10 card-chrome audit) — the prior `var(--border-color, …)`
       referenced a token defined nowhere in app.css, so this rule always
       rendered its fallback (a near-invisible white hairline), never the
       amber halo the comment above claimed. */
    background: var(--card-bg-gradient);
    border: 1px solid rgba(251, 191, 36, 0.55);
    border-radius: 6px;
    box-shadow: 0 8px 32px rgba(0,0,0,0.5);
    /* --modal-frame-ring (app.css, 2026-10-31, operator: "add some kind
       border decoration, to show the modal") — same unified ring every
       other modal now carries, for one consistent signal app-wide. */
    outline: var(--modal-frame-ring);
    outline-offset: -2px;
    z-index: var(--z-drawer);
    /* No padding on the panel itself — the header provides its own
       internal spacing (canonical-modal-header) and the body wrapper
       below provides its own. */
    padding: 0;
  }
  .ps-bd-body {
    overflow-y: auto;
    flex: 1 1 auto;
    min-height: 0;
  }
</style>
