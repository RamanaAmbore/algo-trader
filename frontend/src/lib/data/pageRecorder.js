/**
 * pageRecorder.js — page-recording state machine (idle → starting-mic →
 * starting-display → recording ⇄ paused → finalizing → idle).
 *
 * PURE module, no Svelte imports, no `$lib/data/toastStore.svelte.js`
 * import, no DOM access of its own — mirrors the `spreadGate.js`
 * convention (framework-agnostic factory + injected deps + an
 * `onUpdate(state)` emitter) for the same reason: this file is imported
 * directly by a Vitest suite running in `environment: 'node'` with NO
 * `sveltekit()` Vite plugin (see `vitest.config.js`). `toastStore.svelte.js`
 * declares `$state` at module scope, which is rune syntax the plain `node`
 * environment cannot compile — importing it here (even transitively)
 * would break every test file that imports this module, exactly the
 * problem `tickFlash.test.js`'s own header comment documents. The actual
 * `getUserMedia`/`getDisplayMedia`/`MediaRecorder`/`MediaStream`/toast/
 * download calls are all caller-injected, which also makes this testable
 * at all — those Media APIs are essentially unusable in a real headless
 * test run regardless of environment.
 *
 * The real browser wiring (actual `navigator.mediaDevices`, the actual
 * `toast` store, the actual blob-download) lives in the UI layer
 * (`PageRecorder.svelte`), never here.
 */

/** Hard cap on cumulative ACTIVE (non-paused) recording time — operator:
 *  "it should limit the screen recording max 2 mins". */
export const RECORDER_MAX_ACTIVE_MS = 120_000;

/** How far ahead of the cap the one-time warning toast fires — operator
 *  asked for a warning "as it approaches the cap"; 15s gives a plain
 *  "warning at 1:45 with ~15s left" lead time against the 2:00 cap. */
export const RECORDER_WARN_BEFORE_MS = 15_000;

/** MIME candidates in preference order — MP4 (H.264+AAC) first, so any
 *  browser able to record MP4 directly (Safari always; some Chromium
 *  builds) does, since MP4 is the format social platforms (Instagram,
 *  X, WhatsApp, iMessage, etc.) actually accept — WebM uploads are
 *  rejected or silently re-encoded on several of them, and iOS doesn't
 *  play WebM at all. Falls back to WebM (VP9+Opus, then VP8+Opus, then
 *  plain WebM) only on a browser that cannot record MP4 at all (e.g.
 *  Firefox, and most default Chromium installs) — there is no reliable
 *  client-side way to force VP9->H.264 transcoding without a heavy WASM
 *  encoder, so a WebM-only browser still produces WebM; the operator
 *  gets the best container each specific browser can actually produce.
 *  2026-12-04 (operator): "change current recording format to mp4" —
 *  was WebM-first, MP4 last. Never hardcode `.webm` — `pickRecorderMime()`
 *  / `extForMime()` below are the only places that decide the actual
 *  container. */
export const RECORDER_MIME_CANDIDATES = [
  'video/mp4;codecs=h264,aac',
  'video/mp4',
  'video/webm;codecs=vp9,opus',
  'video/webm;codecs=vp8,opus',
  'video/webm',
];

/**
 * Picks the first MIME type the runtime's own `MediaRecorder.isTypeSupported`
 * (injected, never called directly) actually supports.
 * @param {(mime: string) => boolean} isTypeSupported
 * @returns {string} the chosen MIME type, or '' if none are supported
 */
export function pickRecorderMime(isTypeSupported) {
  for (const mime of RECORDER_MIME_CANDIDATES) {
    try {
      if (isTypeSupported?.(mime)) return mime;
    } catch {
      // keep trying the remaining candidates
    }
  }
  return '';
}

/** @param {string} mime @returns {'mp4'|'webm'} file extension matching
 *  whatever MIME type was actually recorded — never a hardcoded '.webm'. */
export function extForMime(mime) {
  return String(mime || '').startsWith('video/mp4') ? 'mp4' : 'webm';
}

/**
 * "/admin/derivatives" -> "admin-derivatives", "/" -> "home". Used to build
 * the downloaded filename's page-name segment from the current route path.
 * @param {string} pathname
 * @returns {string}
 */
export function slugifyPagePath(pathname) {
  const trimmed = String(pathname || '').trim().replace(/^\/+|\/+$/g, '');
  if (!trimmed) return 'home';
  const slug = trimmed
    .toLowerCase()
    .split('/')
    .filter(Boolean)
    .map((seg) => seg.replace(/[^a-z0-9-]+/g, '-').replace(/^-+|-+$/g, ''))
    .filter(Boolean)
    .join('-');
  return slug || 'home';
}

// Filesystem-safe IST timestamp formatter, same Asia/Kolkata convention
// `dateFormat.js` uses throughout this app — built locally rather than
// reusing `formatDualTz()`/`fmtTsIST()` because both of those render a
// display-oriented string (spaces, colons, middots) that is not a valid
// filename on most filesystems. `Intl.DateTimeFormat.formatToParts` keeps
// this IST-pinned without hand-rolling UTC-offset arithmetic.
const _REC_STAMP_FMT = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Kolkata',
  year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
});

/** @param {Date} date @returns {string} e.g. "2026-12-01-143022" (IST, filename-safe) */
export function recordingFilenameStamp(date) {
  const parts = Object.fromEntries(_REC_STAMP_FMT.formatToParts(date).map((p) => [p.type, p.value]));
  return `${parts.year}-${parts.month}-${parts.day}-${parts.hour}${parts.minute}${parts.second}`;
}

/** @param {Date} date @param {string} mime the actual recorded MIME type
 *  (e.g. 'video/webm;codecs=vp9,opus') — the downloaded file's extension
 *  always matches what was actually used, never a hardcoded '.webm'.
 *  @returns {string} e.g. "ramboq_vid_clip_2026-12-01-143022.webm"
 *
 *  2026-12-04 (operator): "the saved clip has some browser specific file
 *  name. can we call it as ramboq_clip with timestamp suffixed" — was
 *  `${slugifyPagePath(pathname)}-${stamp}.${ext}` (e.g.
 *  "admin-derivatives-2026-12-01-143022.webm"); every recording now
 *  shares the one fixed `ramboq_clip_` prefix regardless of which page
 *  it was taken on. `slugifyPagePath` stays exported/tested — it's a
 *  generic utility, just no longer read by this function.
 *
 *  2026-12-04 (operator, same day): prefix changed `ramboq_clip_` ->
 *  `ramboq_vid_clip_` to distinguish this screen+voice recording from
 *  the separate payoff transition clip, which uses its own
 *  `ramboq_<underlying>_clip_<timestamp>` naming (payoff_clip.py). */
export function recordingFilename(date, mime) {
  return `ramboq_vid_clip_${recordingFilenameStamp(date)}.${extForMime(mime)}`;
}

/**
 * Feature-detect support — `getDisplayMedia` is absent on iOS Safari and
 * unreliable on most mobile browsers; the UI layer hides the Record
 * control entirely rather than show one that will always fail.
 * @param {any} nav e.g. `navigator`
 * @param {any} win e.g. `window`
 * @returns {boolean}
 */
export function isRecordingSupported(nav, win) {
  return !!(
    nav
    && typeof nav.mediaDevices?.getUserMedia === 'function'
    && typeof nav.mediaDevices?.getDisplayMedia === 'function'
    && win
    && typeof win.MediaRecorder === 'function'
  );
}

function _micErrorMessage(/** @type {any} */ e) {
  if (e?.name === 'NotAllowedError') return 'Mic permission needed.';
  if (e?.name === 'NotFoundError') return 'No microphone found.';
  return 'Could not access microphone.';
}

function _displayErrorMessage(/** @type {any} */ e) {
  if (e?.name === 'NotAllowedError') return 'Screen share cancelled.';
  // getDisplayMedia() throws this shape on macOS when the BROWSER itself
  // (Safari or any other browser) lacks the OS-level Screen Recording
  // permission in System Settings -> Privacy & Security — not a Safari-
  // specific quirk, so this is never gated on user-agent sniffing.
  if (e?.name === 'NotFoundError') {
    return 'Could not start screen share — check that this browser has Screen Recording permission in System Settings → Privacy & Security.';
  }
  return 'Could not start screen share.';
}

function _stopStream(/** @type {MediaStream|null|undefined} */ stream) {
  stream?.getTracks?.().forEach((/** @type {MediaStreamTrack} */ t) => {
    try { t.stop(); } catch { /* already stopped */ }
  });
}

/**
 * @typedef {{ phase: 'idle'|'starting-mic'|'starting-display'|'recording'|'paused'|'finalizing', elapsedMs: number }} RecorderState
 */

/**
 * Factory for one recorder controller instance. Every browser Media API
 * call is injected so this is fully unit-testable with no real
 * `getUserMedia`/`getDisplayMedia`/`MediaRecorder` ever touched.
 *
 * @param {{
 *   mediaDevices: { getUserMedia: Function, getDisplayMedia: Function } | null | undefined,
 *   MediaRecorderCtor: any,
 *   MediaStreamCtor: any,
 *   isTypeSupported: (mime: string) => boolean,
 *   now?: () => number,
 *   notify?: { success?: (m: string) => void, error?: (m: string) => void, warning?: (m: string) => void, info?: (m: string) => void },
 *   download?: (blob: Blob, filename: string) => void,
 *   onUpdate?: (state: RecorderState) => void,
 *   maxActiveMs?: number,
 *   warnBeforeMs?: number,
 *   isSafari?: boolean,
 * }} deps
 */
export function createPageRecorder({
  mediaDevices,
  MediaRecorderCtor,
  MediaStreamCtor,
  isTypeSupported,
  now = () => Date.now(),
  notify = {},
  download,
  onUpdate,
  maxActiveMs = RECORDER_MAX_ACTIVE_MS,
  warnBeforeMs = RECORDER_WARN_BEFORE_MS,
  // 2026-12-04 (operator-reported): Safari rejects getDisplayMedia()
  // with the permission already granted at the OS level, while Chrome
  // works — a well-documented WebKit behaviour: getDisplayMedia() must
  // be the very FIRST async call directly off the user's click, and
  // this factory's default order (await getUserMedia() for the mic,
  // THEN getDisplayMedia()) loses that activation window in Safari
  // specifically (Chrome tolerates the delay). Scoped to Safari ONLY
  // per operator decision — reordering for every browser would trade
  // away the existing "never show the screen-share picker if the
  // recording would be rejected for a muted/missing mic anyway"
  // guarantee on Chrome, which already works correctly today.
  isSafari = false,
} = /** @type {any} */ ({})) {
  /** @type {RecorderState['phase']} */
  let phase = 'idle';
  /** @type {MediaStream|null} */
  let micStream = null;
  /** @type {MediaStream|null} */
  let displayStream = null;
  /** @type {MediaStream|null} */
  let combinedStream = null;
  /** @type {any} */
  let recorder = null;
  /** @type {MediaStreamTrack|null} */
  let currentVideoTrack = null;
  /** @type {Blob[]} */
  let chunks = [];
  let mimeUsed = '';
  let pagePathCaptured = '';
  let accumulatedActiveMs = 0;
  /** @type {number|null} */
  let segmentStartMs = null;
  let warned = false;
  /** @type {any} */
  let warnTimer = null;
  /** @type {any} */
  let capTimer = null;

  function getElapsedMs() {
    if (phase === 'recording' && segmentStartMs != null) {
      return accumulatedActiveMs + Math.max(0, now() - segmentStartMs);
    }
    return accumulatedActiveMs;
  }

  function _emit() {
    onUpdate?.({ phase, elapsedMs: getElapsedMs() });
  }

  function _clearTimers() {
    if (warnTimer) { clearTimeout(warnTimer); warnTimer = null; }
    if (capTimer) { clearTimeout(capTimer); capTimer = null; }
  }

  function _triggerCap() {
    notify.info?.('Recording stopped — 2:00 limit');
    stop();
  }

  // Scheduled from both `start()` and `resume()` against the REMAINING
  // active budget (`maxActiveMs - accumulatedActiveMs`), never a flat
  // 2-minute timer from the original start — paused time is excluded by
  // construction, since `accumulatedActiveMs` only advances in `pause()`/
  // `stop()`. The warning fires at most once per recording (`warned`
  // latches across pause/resume) — resuming past the 1:45 mark must not
  // re-warn.
  function _scheduleTimers() {
    _clearTimers();
    const remaining = maxActiveMs - accumulatedActiveMs;
    if (remaining <= 0) { _triggerCap(); return; }
    if (!warned) {
      const untilWarn = remaining - warnBeforeMs;
      if (untilWarn <= 0) {
        warned = true;
        notify.warning?.(`Recording stops in ${Math.ceil(remaining / 1000)}s`);
      } else {
        warnTimer = setTimeout(() => {
          warnTimer = null;
          if (phase !== 'recording') return;
          warned = true;
          notify.warning?.(`Recording stops in ${Math.ceil(warnBeforeMs / 1000)}s`);
        }, untilWarn);
      }
    }
    capTimer = setTimeout(() => {
      capTimer = null;
      if (phase !== 'recording') return;
      _triggerCap();
    }, remaining);
  }

  // The browser's OWN native "Stop sharing" control ends the display
  // video track directly — treat that exactly like our own Stop button,
  // never leave a dangling recorder holding a dead track.
  function _onDisplayEnded() { stop(); }

  /** @returns {any} getDisplayMedia constraints — video only (the mic
   *  stream from step (a) carries the voice track, never the tab's own
   *  output audio). `preferCurrentTab` is a Chrome-only hint that biases
   *  the NATIVE picker toward the current tab; it cannot force the
   *  selection or remove "Entire Screen"/"Window" from that picker — this
   *  is a real, accepted limitation, not a bug to work around. */
  function _buildDisplayConstraints() {
    return {
      video: { displaySurface: 'browser' },
      audio: false,
      preferCurrentTab: true,
    };
  }

  /** @returns {Promise<{mic: any, audioTrack: any}|null>} null means
   *  already notified + cleaned up; caller just returns. */
  async function _acquireMic() {
    phase = 'starting-mic';
    _emit();
    let mic;
    try {
      mic = await mediaDevices.getUserMedia({ audio: true });
    } catch (e) {
      notify.error?.(_micErrorMessage(e));
      phase = 'idle'; _emit();
      return null;
    }
    const audioTrack = mic.getAudioTracks?.()[0];
    if (!audioTrack) {
      _stopStream(mic);
      notify.error?.('No microphone found.');
      phase = 'idle'; _emit();
      return null;
    }
    // Refuse to start entirely if the mic is muted at grant time — a
    // video-only recording must never silently happen (operator: every
    // recording must include voice narration).
    if (audioTrack.muted) {
      _stopStream(mic);
      notify.error?.('Mic muted — unmute first.');
      phase = 'idle'; _emit();
      return null;
    }
    return { mic, audioTrack };
  }

  /** @returns {Promise<{display: any, videoTrack: any}|null>} null means
   *  already notified + cleaned up; caller just returns. */
  async function _acquireDisplay() {
    phase = 'starting-display';
    _emit();
    let display;
    try {
      try {
        display = await mediaDevices.getDisplayMedia(_buildDisplayConstraints());
      } catch (inner) {
        // Only an unsupported-constraint-shaped failure retries with the
        // plain fallback — a genuine user cancel/deny (NotAllowedError)
        // must never be retried (that would pop a second picker).
        if (inner?.name === 'TypeError' || inner?.name === 'OverconstrainedError') {
          display = await mediaDevices.getDisplayMedia({ video: true, audio: false });
        } else {
          throw inner;
        }
      }
    } catch (e) {
      notify.error?.(_displayErrorMessage(e));
      phase = 'idle'; _emit();
      return null;
    }
    const videoTrack = display.getVideoTracks?.()[0];
    if (!videoTrack) {
      _stopStream(display);
      notify.error?.('No screen video captured.');
      phase = 'idle'; _emit();
      return null;
    }
    return { display, videoTrack };
  }

  async function start(/** @type {string} */ pagePath) {
    if (phase !== 'idle') return;
    if (!mediaDevices || typeof mediaDevices.getUserMedia !== 'function'
        || typeof mediaDevices.getDisplayMedia !== 'function') {
      notify.error?.('Recording not supported here.');
      return;
    }
    const mime = pickRecorderMime(isTypeSupported);
    if (!mime) {
      notify.error?.('No recordable format found.');
      return;
    }

    /** @type {any} */ let mic, audioTrack, display, videoTrack;

    if (isSafari) {
      // Safari path — getDisplayMedia() FIRST (the very first async call
      // off the click), mic second. No mid-prompt mute-tracking here (no
      // analogous risk window — the screen-share picker's own "ended"
      // event is the Stop path's concern, not Start's); the mic's own
      // muted/no-track checks below still apply identically.
      const d = await _acquireDisplay();
      if (!d) return;
      ({ display, videoTrack } = d);
      const m = await _acquireMic();
      if (!m) { _stopStream(display); return; }
      ({ mic, audioTrack } = m);
    } else {
      // Default path (every other browser) — mic FIRST, so a muted/
      // missing mic is caught before the user ever sees the disruptive
      // screen-share picker.
      const m = await _acquireMic();
      if (!m) return;
      ({ mic, audioTrack } = m);

      // The display-share picker can sit open for seconds; the mic can
      // be muted (hardware switch, OS toggle) WHILE it's open. Track
      // that via the track's own `mute` event and re-check right before
      // we actually start recording.
      let micMutedMidPrompt = false;
      const onMicMute = () => { micMutedMidPrompt = true; };
      audioTrack.addEventListener?.('mute', onMicMute);

      const d = await _acquireDisplay();
      audioTrack.removeEventListener?.('mute', onMicMute);
      if (!d) { _stopStream(mic); return; }
      ({ display, videoTrack } = d);

      if (micMutedMidPrompt || audioTrack.muted
          || (audioTrack.readyState && audioTrack.readyState !== 'live')) {
        _stopStream(mic);
        _stopStream(display);
        notify.error?.('Mic muted — recording cancelled.');
        phase = 'idle'; _emit();
        return;
      }
    }

    videoTrack.addEventListener?.('ended', _onDisplayEnded);

    let combined;
    let rec;
    try {
      combined = new MediaStreamCtor([videoTrack, audioTrack]);
      rec = new MediaRecorderCtor(combined, { mimeType: mime });
    } catch {
      videoTrack.removeEventListener?.('ended', _onDisplayEnded);
      _stopStream(mic); _stopStream(display);
      notify.error?.('Could not start recorder.');
      phase = 'idle'; _emit();
      return;
    }

    micStream = mic;
    displayStream = display;
    combinedStream = combined;
    recorder = rec;
    currentVideoTrack = videoTrack;
    mimeUsed = mime;
    pagePathCaptured = pagePath || '';
    chunks = [];
    accumulatedActiveMs = 0;
    segmentStartMs = now();
    warned = false;

    recorder.ondataavailable = (/** @type {any} */ ev) => {
      if (ev?.data && ev.data.size > 0) chunks.push(ev.data);
    };
    recorder.onstop = () => _finalize();

    try {
      recorder.start();
    } catch {
      currentVideoTrack?.removeEventListener?.('ended', _onDisplayEnded);
      _stopStream(mic); _stopStream(display);
      micStream = null; displayStream = null; combinedStream = null; recorder = null; currentVideoTrack = null;
      notify.error?.('Could not start recording.');
      phase = 'idle'; _emit();
      return;
    }

    phase = 'recording';
    _scheduleTimers();
    _emit();
  }

  function pause() {
    if (phase !== 'recording') return;
    if (segmentStartMs != null) accumulatedActiveMs += Math.max(0, now() - segmentStartMs);
    segmentStartMs = null;
    _clearTimers();
    try { recorder?.pause(); } catch { /* already stopped */ }
    phase = 'paused';
    _emit();
  }

  function resume() {
    if (phase !== 'paused') return;
    segmentStartMs = now();
    try { recorder?.resume(); } catch { /* already stopped */ }
    phase = 'recording';
    _scheduleTimers();
    _emit();
  }

  function stop() {
    if (phase !== 'recording' && phase !== 'paused') return; // idempotent no-op
    if (phase === 'recording' && segmentStartMs != null) {
      accumulatedActiveMs += Math.max(0, now() - segmentStartMs);
      segmentStartMs = null;
    }
    _clearTimers();
    phase = 'finalizing';
    _emit();
    try {
      recorder.stop();
    } catch {
      _finalize();
    }
  }

  function _finalize() {
    currentVideoTrack?.removeEventListener?.('ended', _onDisplayEnded);
    const blob = new Blob(chunks, { type: mimeUsed || 'video/webm' });
    const filename = recordingFilename(new Date(now()), mimeUsed || 'video/webm');
    try {
      download?.(blob, filename);
      notify.success?.(`Saved — ${filename}`);
    } catch {
      notify.error?.('Recording download failed.');
    }
    _stopStream(micStream);
    _stopStream(displayStream);
    chunks = [];
    recorder = null;
    combinedStream = null;
    micStream = null;
    displayStream = null;
    currentVideoTrack = null;
    pagePathCaptured = '';
    mimeUsed = '';
    accumulatedActiveMs = 0;
    segmentStartMs = null;
    warned = false;
    phase = 'idle';
    _emit();
  }

  return {
    start,
    pause,
    resume,
    stop,
    getElapsedMs,
    get phase() { return phase; },
  };
}
