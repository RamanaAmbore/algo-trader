<script module>
  // Module-level singleton (2026-12-01) — `AlgoTimestamp.svelte` (and this
  // child it mounts) renders PER ROUTE, not in the shared layout, so a
  // client-side nav destroys and recreates the whole component tree
  // (confirmed via `grep -rln "<AlgoTimestamp" src`, ~27 route files).
  // Holding the live MediaRecorder/stream state in per-instance ($state
  // inside the plain, non-module <script> block below) would orphan an
  // in-progress recording the moment the operator navigates mid-recording:
  // the old instance's streams would keep running with nothing left to
  // drive them (no UI, no timers reachable), and the newly-mounted
  // instance on the new page would show a fresh idle Record button with
  // no way back to the orphaned recorder.
  //
  // A `<script module>` block is shared across every mounted instance of
  // this component (same mechanism `ConfirmModal.svelte`/`ChartWorkspace.
  // svelte`/`InfoHint.svelte` already use `<script module>` for) — the
  // controller and its mirrored `$state` live here ONCE, so every instance
  // re-subscribes to the SAME live recorder and recording state survives
  // a page nav intact. This is the same idea as the dedicated
  // `chartStore.svelte.js`/`activityStore.svelte.js` module-singleton
  // stores elsewhere in this app, just inlined into this one small
  // single-purpose component instead of split into a separate file.
  import { browser } from '$app/environment';
  import { toast } from '$lib/data/toastStore.svelte.js';
  import {
    createPageRecorder,
    isRecordingSupported,
  } from '$lib/data/pageRecorder.js';

  /** @type {{ phase: 'idle'|'starting-mic'|'starting-display'|'recording'|'paused'|'finalizing', elapsedMs: number }} */
  let _recState = $state({ phase: 'idle', elapsedMs: 0 });

  /** Byte-identical to admin/derivatives/+page.svelte's
   *  `_downloadPayoffClip()` blob-download pattern (createObjectURL +
   *  synthetic <a download> click + a DEFERRED 60s revoke for Safari,
   *  which can abort an in-flight download if the blob URL is revoked
   *  before the browser's own save-dialog hand-off finishes). Copied
   *  inline rather than extracted into a shared helper — that file is
   *  explicitly out of scope for this change. */
  function _downloadBlob(/** @type {Blob} */ blob, /** @type {string} */ filename) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60_000);
  }

  // 2026-12-04 (operator-reported, confirmed macOS Screen Recording
  // permission was already granted): Safari rejects getDisplayMedia()
  // even so, because it must be the very first async call off the
  // user's click — `createPageRecorder`'s default order (mic first,
  // display second) loses that activation window in Safari
  // specifically. Standard "real Safari, not Chrome/Edge/Firefox
  // pretending to be Safari in their UA" detection — none of those
  // other engines have this same activation-timing requirement, so this
  // stays scoped to the one browser that actually needs it.
  const _isSafari = browser
    && /^((?!chrome|chromium|crios|edg|fxios|opr).)*safari/i.test(navigator.userAgent);

  /** @type {ReturnType<typeof createPageRecorder>|null} */
  let _controller = null;
  function _ensureController() {
    if (_controller) return _controller;
    _controller = createPageRecorder({
      mediaDevices: browser ? navigator.mediaDevices : null,
      isSafari: _isSafari,
      MediaRecorderCtor: browser ? window.MediaRecorder : undefined,
      MediaStreamCtor: browser ? window.MediaStream : undefined,
      isTypeSupported: browser && typeof window.MediaRecorder?.isTypeSupported === 'function'
        ? (m) => window.MediaRecorder.isTypeSupported(m)
        : () => false,
      now: () => Date.now(),
      notify: {
        success: (m) => toast.success(m),
        error: (m) => toast.error(m),
        warning: (m) => toast.warning(m),
        info: (m) => toast.info(m),
      },
      download: _downloadBlob,
      onUpdate: (s) => { _recState = s; },
    });
    return _controller;
  }
</script>

<script>
  import { onDestroy } from 'svelte';
  import { authStore } from '$lib/stores';

  /**
   * Record/Pause/Stop control for `AlgoTimestamp.svelte`'s `.ats-scroll`
   * row (operator spec, 2026-12-01) — adding it there, the one shared
   * header component every algo page already renders, gets every page
   * the control for free with zero per-page wiring, matching how the
   * market-status badge was added to this exact component for the exact
   * same reason (see that component's own code comment).
   *
   * Design decisions left to judgment by the spec, recorded here:
   *  - Mounted as a SIBLING inside `.ats-scroll`, after the clock button
   *    — never inside `.ats-group` (that wrapper is `pointer-events: none`
   *    on desktop; nesting a real primary-action button inside it would
   *    make it inert there).
   *  - Styled closer to an actual button than the market badge's
   *    plain-text convention (a small bordered pill) — unlike the market
   *    badge, this is a real primary action with three distinct
   *    operator-facing states (Record / Pause+Stop / Resume+Stop), not
   *    passive ambient info, so a plain-text treatment would under-signal
   *    its interactivity. Sizing/spacing still match this row's compact
   *    scale, not a full CardHeader-style button.
   *  - Hidden entirely (not just disabled) when unsupported
   *    (feature-detect) — a control that will always fail regardless of
   *    who's looking at it is worse than no control.
   *  - At/below this component's own 640px mobile breakpoint (2026-12-01
   *    revision, operator: "make it a shorter button on mobile with no
   *    text") the control goes ICON-ONLY, not hidden — only each button's
   *    text label (`.ats-rec-label`) is visually hidden; the colored dot,
   *    the elapsed mm:ss digits and the button's own clickable hit area/
   *    border all stay. `aria-label` never depended on the visible text,
   *    so accessibility is unaffected.
   *  - Unauthenticated/demo sessions (2026-12-01, operator: "this should
   *    be enabled to authenticated users. for others it should be shown,
   *    but disabled") get the control VISIBLE but `disabled` — never
   *    unmounted — mirroring the Payoff-clip download button's own
   *    auth-gating convention on the same date (GridDownloadButton.svelte).
   */

  // Reactive auth state — same bridge-through-$state pattern NavCard.svelte
  // uses (see that component's own header comment) rather than reading
  // `$authStore` directly inside a `$derived`, which can stale-cache.
  let _auth = $state({ token: null, user: null });
  const _unsubAuth = authStore.subscribe((v) => { _auth = v; });
  onDestroy(() => _unsubAuth());
  const isLoggedIn = $derived(!!_auth.token && !!_auth.user);

  /** mm:ss — never a raw tick count; reads the controller's own
   *  accumulated-active-time clock (excludes paused wall-clock time). */
  function _fmtElapsed(/** @type {number} */ ms) {
    const total = Math.max(0, Math.round(ms / 1000));
    const m = Math.floor(total / 60);
    const s = total % 60;
    return `${m}:${String(s).padStart(2, '0')}`;
  }

  // Local 1s ticker, scoped to THIS instance, only while a recording is
  // actually counting active time — the controller itself only emits on
  // phase transitions (start/pause/resume/stop/warn/cap), never on a
  // free-running clock, so the mm:ss display needs its own tick to stay
  // live while `phase === 'recording'`. Deliberately NOT reusing
  // AlgoTimestamp's own shared 30s clock interval — that interval is
  // explicitly reserved for the clock + market-badge recompute (see that
  // component's own header comment), and 30s is far too coarse against a
  // 2-minute cap the operator needs to watch closely.
  $effect(() => {
    if (_recState.phase !== 'recording' || !_controller) return;
    const id = setInterval(() => {
      _recState = { ..._recState, elapsedMs: _controller.getElapsedMs() };
    }, 1000);
    return () => clearInterval(id);
  });

  // Deliberately NO onDestroy() cleanup of the controller/streams here —
  // per the module-singleton design above, a component unmount (e.g. a
  // route nav) must NEVER tear down an in-progress recording. The
  // recording only ever ends via Stop / the 2-minute cap / the browser's
  // own "stop sharing" control, all handled inside `pageRecorder.js`
  // itself.
</script>

{#if browser && isRecordingSupported(navigator, window)}
  {@const _ctl = _ensureController()}
  <span class="ats-rec" class:ats-rec-idle={_recState.phase === 'idle'} data-testid="algo-ts-recorder">
    {#if _recState.phase === 'idle'}
      <button type="button" class="ats-rec-btn ats-rec-start"
              data-testid="algo-ts-record-start"
              disabled={!isLoggedIn}
              aria-label={isLoggedIn ? 'Record this page' : 'Sign in to record'}
              title={isLoggedIn ? null : 'Sign in to record'}
              onclick={() => { if (isLoggedIn) _ctl.start(window.location.pathname); }}>
        <span class="ats-rec-dot" aria-hidden="true"></span><span class="ats-rec-label">Rec</span>
      </button>
    {:else if _recState.phase === 'starting-mic' || _recState.phase === 'starting-display'}
      <span class="ats-rec-pending" data-testid="algo-ts-record-pending">
        <span class="ats-rec-dot ats-rec-dot-pending" aria-hidden="true"></span>
        {_recState.phase === 'starting-mic' ? 'Mic…' : 'Share…'}
      </span>
    {:else}
      <span class="ats-rec-elapsed" data-testid="algo-ts-record-elapsed"
            class:ats-rec-elapsed-paused={_recState.phase === 'paused'}>
        <span class="ats-rec-dot" class:ats-rec-dot-paused={_recState.phase === 'paused'} aria-hidden="true"></span>
        {_fmtElapsed(_recState.elapsedMs)}
      </span>
      {#if _recState.phase === 'paused'}
        <button type="button" class="ats-rec-btn ats-rec-resume"
                data-testid="algo-ts-record-resume"
                disabled={!isLoggedIn}
                aria-label={isLoggedIn ? 'Resume recording' : 'Sign in to record'}
                title={isLoggedIn ? null : 'Sign in to record'}
                onclick={() => { if (isLoggedIn) _ctl.resume(); }}><span class="ats-rec-label">Resume</span></button>
      {:else}
        <button type="button" class="ats-rec-btn ats-rec-pause"
                data-testid="algo-ts-record-pause"
                disabled={!isLoggedIn}
                aria-label={isLoggedIn ? 'Pause recording' : 'Sign in to record'}
                title={isLoggedIn ? null : 'Sign in to record'}
                onclick={() => { if (isLoggedIn) _ctl.pause(); }}><span class="ats-rec-label">Pause</span></button>
      {/if}
      <button type="button" class="ats-rec-btn ats-rec-stop"
              data-testid="algo-ts-record-stop"
              disabled={!isLoggedIn}
              aria-label={isLoggedIn ? 'Stop recording and download' : 'Sign in to record'}
              title={isLoggedIn ? null : 'Sign in to record'}
              onclick={() => { if (isLoggedIn) _ctl.stop(); }}><span class="ats-rec-label">Stop</span></button>
    {/if}
  </span>
{/if}

<style>
  .ats-rec {
    display: inline-flex;
    align-items: center;
    gap: 0.35rem;
    flex-shrink: 0;
  }
  /* A real primary action (unlike the market badge's plain-text
     convention) gets a light button treatment — small bordered pill,
     matching this row's compact font-size rather than a full
     CardHeader-style button. */
  .ats-rec-btn {
    display: inline-flex;
    align-items: center;
    gap: 0.3rem;
    font: inherit;
    font-size: var(--fs-xs);
    line-height: 1;
    padding: 0.15rem 0.45rem;
    border-radius: 4px;
    border: 1px solid var(--algo-red-border);
    background: var(--c-short-14);
    color: var(--algo-red-text);
    cursor: pointer;
    white-space: nowrap;
  }
  .ats-rec-btn:hover { filter: brightness(1.15); }
  .ats-rec-btn:disabled {
    opacity: var(--btn-disabled-opacity, 0.45);
    cursor: not-allowed;
  }
  .ats-rec-btn:disabled:hover { filter: none; }
  .ats-rec-btn.ats-rec-pause,
  .ats-rec-btn.ats-rec-resume {
    border-color: var(--algo-amber-border);
    background: var(--c-action-14);
    color: var(--c-action);
  }
  .ats-rec-btn.ats-rec-stop {
    border-color: var(--algo-red-border);
    background: var(--c-short-14);
    color: var(--algo-red-text);
  }
  .ats-rec-dot {
    width: 0.5rem;
    height: 0.5rem;
    border-radius: 50%;
    background: currentColor;
    flex-shrink: 0;
  }
  .ats-rec-dot-pending {
    animation: ats-rec-blink 1s steps(2, start) infinite;
  }
  /* 2026-12-04 (operator feedback, keep the row's current left-to-right
     order — market badge, clock, recorder — unchanged; just make the
     ACTIVE recording state harder to miss): a slow glowing pulse on the
     dot inside `.ats-rec-elapsed` only — the idle "Rec" button's own
     dot and the "starting…" blink above are untouched. Deliberately a
     different rhythm/feel (smooth ease, glow) from the sharp on/off
     "starting" blink, so the two states read as visually distinct:
     "about to record" vs "recording right now". The paused override
     below is the COMPOUND `.ats-rec-dot.ats-rec-dot-paused` (same
     (0,2,0) specificity as this descendant selector), so it wins on
     source order — it sits later in this file — and correctly stops
     the pulse. A bare `.ats-rec-dot-paused` alone would NOT have won
     (lower specificity than this descendant selector), which is the
     actual mistake this comment is here to prevent repeating. */
  .ats-rec-elapsed .ats-rec-dot {
    animation: ats-rec-pulse 1.4s ease-in-out infinite;
  }
  .ats-rec-elapsed {
    display: inline-flex;
    align-items: center;
    gap: 0.3rem;
    font-size: var(--fs-xs);
    color: var(--algo-red-text);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }
  .ats-rec-elapsed-paused {
    color: var(--c-action);
  }
  .ats-rec-dot.ats-rec-dot-paused {
    animation: none;
  }
  .ats-rec-pending {
    display: inline-flex;
    align-items: center;
    gap: 0.3rem;
    font-size: var(--fs-xs);
    color: var(--text-muted);
    white-space: nowrap;
  }
  @keyframes ats-rec-blink {
    50% { opacity: 0.25; }
  }
  @keyframes ats-rec-pulse {
    0%, 100% { opacity: 1; box-shadow: 0 0 0 0 currentColor; }
    50% { opacity: 0.55; box-shadow: 0 0 0.3rem 0.05rem currentColor; }
  }
  /* mm:ss and the Mic.../Share... labels are plain text nodes (not
     wrapped in .ats-rec-label), so the mobile rule below leaves them
     untouched — only each BUTTON's own text label goes icon-only. */
  .ats-rec-label {
    white-space: nowrap;
  }
  /* At/below AlgoTimestamp's own 640px mobile breakpoint (REPURPOSED
     2026-12-01 — operator: "if the space is not available on mobile
     after timestamp, make it a shorter button on mobile with no text"):
     every `.ats-rec-btn` goes icon-only. Previously this query hid the
     idle Record entry point ENTIRELY below 640px; that full-hide
     behaviour is explicitly rejected now — the control is always
     visible, just shorter. Only the text label is visually hidden; the
     colored dot, the elapsed mm:ss digits (not a button, unaffected),
     and the button's own clickable hit area/border all stay, and
     `aria-label`/`title` never depended on the visible text so
     accessibility is unaffected. A fixed min-width/min-height keeps the
     icon-only button at this app's own established compact touch-target
     size (matches `.algo-icon-btn`'s 1.4rem square, app.css). */
  @media (max-width: 640px) {
    .ats-rec-label { display: none; }
    .ats-rec-btn {
      min-width: 1.5rem;
      min-height: 1.5rem;
      padding: 0.15rem;
      justify-content: center;
    }
  }
  /* 2026-12-04 (operator): "the recording options don't have space on
     mobile ... you show pause and stop buttons in hover button group on
     mobile" — reconsidered per operator's own follow-up decision: mobile
     has no hover state, and this app has no existing tap-reveal/overflow
     component to repurpose for this. Simpler and lower-risk: drop Pause/
     Resume from the mobile layout entirely (desktop is untouched below).
     Starting and stopping are the two essential actions; pausing a quick
     screen capture is rarely needed. This also substantially closes the
     companion "scroll not available to see Stop" complaint — the row
     (market badge + clock + dot/timer + Stop) now fits in far less width,
     so reaching `.ats-scroll`'s own already-functional-but-invisible
     (`scrollbar-width: none`, app.css `.scroll-x`) horizontal scroll is
     needed far less often, not because the scroll mechanism itself was
     broken. */
  @media (max-width: 640px) {
    .ats-rec-btn.ats-rec-pause,
    .ats-rec-btn.ats-rec-resume { display: none; }
  }
</style>
