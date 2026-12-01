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

  /** @type {ReturnType<typeof createPageRecorder>|null} */
  let _controller = null;
  function _ensureController() {
    if (_controller) return _controller;
    _controller = createPageRecorder({
      mediaDevices: browser ? navigator.mediaDevices : null,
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
   *    (feature-detect) or at/below this component's own 640px mobile
   *    breakpoint — a control that will always fail is worse than no
   *    control, and the "always design for mobile" rule favours hiding
   *    over a broken button.
   */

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
              aria-label="Record this page"
              onclick={() => _ctl.start(window.location.pathname)}>
        <span class="ats-rec-dot" aria-hidden="true"></span>Rec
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
                aria-label="Resume recording"
                onclick={() => _ctl.resume()}>Resume</button>
      {:else}
        <button type="button" class="ats-rec-btn ats-rec-pause"
                data-testid="algo-ts-record-pause"
                aria-label="Pause recording"
                onclick={() => _ctl.pause()}>Pause</button>
      {/if}
      <button type="button" class="ats-rec-btn ats-rec-stop"
              data-testid="algo-ts-record-stop"
              aria-label="Stop recording and download"
              onclick={() => _ctl.stop()}>Stop</button>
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
  .ats-rec-dot-paused {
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
  /* Hidden at/below AlgoTimestamp's own 640px mobile breakpoint — but
     ONLY the idle Record entry point (operator's "always design for
     mobile" rule: a control that can't reliably work on a phone —
     getDisplayMedia is unreliable on most mobile browsers and absent on
     iOS Safari — is worse than no control). Pause/Resume/Stop are
     deliberately NEVER hidden here: an already-in-progress recording
     (started at desktop width) must always have a way to stop it if the
     window is later narrowed below 640px — the 2-minute cap and the
     browser's own "stop sharing" control are backstops, not the only
     way out. */
  @media (max-width: 640px) {
    .ats-rec.ats-rec-idle { display: none; }
  }
</style>
