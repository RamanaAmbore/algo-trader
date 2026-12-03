import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import {
  createPageRecorder,
  pickRecorderMime,
  extForMime,
  slugifyPagePath,
  recordingFilenameStamp,
  recordingFilename,
  isRecordingSupported,
  RECORDER_MAX_ACTIVE_MS,
  RECORDER_WARN_BEFORE_MS,
} from '../../data/pageRecorder.js';

// ─────────────────────────────────────────────────────────────────────────
// Fakes — minimal stand-ins for the real Media APIs, each one a plain
// injectable function/class the factory never distinguishes from the
// real thing. No real getUserMedia/getDisplayMedia/MediaRecorder is ever
// touched (per this file's own `createPageRecorder` contract).
// ─────────────────────────────────────────────────────────────────────────

class FakeTrack {
  /** @param {'audio'|'video'} kind */
  constructor(kind, { muted = false, readyState = 'live' } = {}) {
    this.kind = kind;
    this.muted = muted;
    this.readyState = readyState;
    this.stopped = false;
    /** @type {Record<string, Function[]>} */
    this._listeners = {};
  }
  addEventListener(evt, fn) {
    (this._listeners[evt] ||= []).push(fn);
  }
  removeEventListener(evt, fn) {
    this._listeners[evt] = (this._listeners[evt] || []).filter((f) => f !== fn);
  }
  _fire(evt) {
    (this._listeners[evt] || []).forEach((fn) => fn());
  }
  stop() { this.stopped = true; }
}

class FakeStream {
  constructor(tracks) { this._tracks = tracks; }
  getTracks() { return this._tracks; }
  getAudioTracks() { return this._tracks.filter((t) => t.kind === 'audio'); }
  getVideoTracks() { return this._tracks.filter((t) => t.kind === 'video'); }
}

class FakeMediaStream {
  constructor(tracks) { this._tracks = tracks; }
  getTracks() { return this._tracks; }
}

class FakeMediaRecorder {
  constructor(stream, opts) {
    this.stream = stream;
    this.opts = opts;
    this.state = 'inactive';
    this.ondataavailable = null;
    this.onstop = null;
  }
  start() { this.state = 'recording'; }
  pause() { this.state = 'paused'; }
  resume() { this.state = 'recording'; }
  stop() {
    this.state = 'inactive';
    this.ondataavailable?.({ data: { size: 4 } });
    this.onstop?.();
  }
}

/** Drains N microtask turns — safe under `vi.useFakeTimers()` since fake
 *  timers only intercept timer-based scheduling (setTimeout/setInterval),
 *  never native Promise microtask resolution. */
async function flushMicrotasks(n = 5) {
  for (let i = 0; i < n; i++) await Promise.resolve();
}

function makeNotify() {
  return { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() };
}

/** Builds a controller with a working happy-path mic+display grant. */
function makeController(overrides = {}) {
  const micTrack = new FakeTrack('audio', { muted: false });
  const videoTrack = new FakeTrack('video');
  const micStream = new FakeStream([micTrack]);
  const displayStream = new FakeStream([videoTrack]);

  const getUserMedia = vi.fn().mockResolvedValue(micStream);
  const getDisplayMedia = vi.fn().mockResolvedValue(displayStream);
  const notify = makeNotify();
  const download = vi.fn();
  const updates = [];
  let nowMs = 0;

  const deps = {
    mediaDevices: { getUserMedia, getDisplayMedia },
    MediaRecorderCtor: FakeMediaRecorder,
    MediaStreamCtor: FakeMediaStream,
    isTypeSupported: () => true,
    now: () => nowMs,
    notify,
    download,
    onUpdate: (s) => updates.push(s),
    ...overrides,
  };
  const controller = createPageRecorder(deps);
  return {
    controller, notify, download, updates, getUserMedia, getDisplayMedia,
    micTrack, videoTrack, micStream, displayStream,
    advance: (ms) => { nowMs += ms; },
    setNow: (ms) => { nowMs = ms; },
  };
}

beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => { vi.useRealTimers(); });

// ─────────────────────────────────────────────────────────────────────────
// Pure helpers
// ─────────────────────────────────────────────────────────────────────────
describe('pickRecorderMime', () => {
  // 2026-12-04 (operator): "change current recording format to mp4" —
  // MP4 is now preferred over WebM (social-platform compatibility), so a
  // browser offering both picks MP4, not the WebM variant.
  it('returns the first supported candidate in preference order — MP4 wins over WebM when both are supported', () => {
    const supported = new Set(['video/webm;codecs=vp8,opus', 'video/mp4']);
    const mime = pickRecorderMime((m) => supported.has(m));
    expect(mime).toBe('video/mp4');
  });
  it('prefers MP4 when it is the only thing supported (Safari)', () => {
    const mime = pickRecorderMime((m) => m === 'video/mp4');
    expect(mime).toBe('video/mp4');
  });
  it('falls back to WebM when no MP4 variant is supported (Firefox, most default Chromium)', () => {
    const mime = pickRecorderMime((m) => m === 'video/webm;codecs=vp9,opus');
    expect(mime).toBe('video/webm;codecs=vp9,opus');
  });
  it('returns empty string when nothing is supported', () => {
    expect(pickRecorderMime(() => false)).toBe('');
  });
  it('tolerates isTypeSupported throwing on an exotic candidate', () => {
    const mime = pickRecorderMime((m) => {
      if (m.includes('vp9')) throw new Error('boom');
      return m === 'video/webm';
    });
    expect(mime).toBe('video/webm');
  });
});

describe('extForMime', () => {
  it('mp4 mime -> mp4 extension', () => {
    expect(extForMime('video/mp4;codecs=h264,aac')).toBe('mp4');
  });
  it('webm mime -> webm extension', () => {
    expect(extForMime('video/webm;codecs=vp9,opus')).toBe('webm');
  });
  it('unknown/empty -> webm default, never throws', () => {
    expect(extForMime('')).toBe('webm');
    expect(extForMime(undefined)).toBe('webm');
  });
});

describe('slugifyPagePath', () => {
  it('nested route -> hyphen-joined slug', () => {
    expect(slugifyPagePath('/admin/derivatives')).toBe('admin-derivatives');
  });
  it('root path -> "home"', () => {
    expect(slugifyPagePath('/')).toBe('home');
    expect(slugifyPagePath('')).toBe('home');
  });
  it('dynamic segment with digits is preserved, not stripped', () => {
    expect(slugifyPagePath('/strategies/42')).toBe('strategies-42');
  });
});

describe('recordingFilenameStamp + recordingFilename', () => {
  it('formats a fixed instant as IST filename-safe YYYY-MM-DD-HHMMSS', () => {
    // 2026-12-01T08:30:22Z -> 14:00:22 IST (+05:30)
    const d = new Date('2026-12-01T08:30:22.000Z');
    expect(recordingFilenameStamp(d)).toBe('2026-12-01-140022');
  });

  // 2026-12-04 (operator): "the saved clip has some browser specific file
  // name. can we call it as ramboq_clip with timestamp suffixed" — the
  // page-slug prefix is gone; every recording shares one fixed name.
  // Same day, later: prefix changed ramboq_clip_ -> ramboq_vid_clip_ to
  // distinguish this screen+voice recording from the payoff transition
  // clip's own ramboq_<underlying>_clip_<timestamp> naming.
  it('assembles the fixed ramboq_vid_clip_ prefix + stamp + the ACTUAL recorded extension, not a hardcoded .webm', () => {
    const d = new Date('2026-12-01T08:30:22.000Z');
    expect(recordingFilename(d, 'video/mp4;codecs=h264,aac'))
      .toBe('ramboq_vid_clip_2026-12-01-140022.mp4');
    expect(recordingFilename(d, 'video/webm;codecs=vp9,opus'))
      .toBe('ramboq_vid_clip_2026-12-01-140022.webm');
  });

  it('is identical regardless of which page the recording was taken on', () => {
    const d = new Date('2026-12-01T08:30:22.000Z');
    // recordingFilename no longer takes a pathname — this pins that the
    // filename has no page-specific component at all, matching the
    // operator's "call it ramboq_clip" decision.
    expect(recordingFilename.length).toBe(2);
  });
});

describe('isRecordingSupported', () => {
  it('true only when getUserMedia + getDisplayMedia + MediaRecorder all exist', () => {
    expect(isRecordingSupported(
      { mediaDevices: { getUserMedia: () => {}, getDisplayMedia: () => {} } },
      { MediaRecorder: function () {} },
    )).toBe(true);
  });
  it('false when getDisplayMedia is missing (iOS Safari)', () => {
    expect(isRecordingSupported(
      { mediaDevices: { getUserMedia: () => {} } },
      { MediaRecorder: function () {} },
    )).toBe(false);
  });
  it('false when nav/win are absent (SSR)', () => {
    expect(isRecordingSupported(null, null)).toBe(false);
  });
});

// ─────────────────────────────────────────────────────────────────────────
// State machine — happy path
// ─────────────────────────────────────────────────────────────────────────
describe('createPageRecorder — happy path', () => {
  it('idle -> starting-mic -> starting-display -> recording, mic requested before display', async () => {
    const { controller, updates, getUserMedia, getDisplayMedia } = makeController();
    const p = controller.start('/pulse');
    expect(controller.phase).toBe('starting-mic');
    await p;
    expect(controller.phase).toBe('recording');
    expect(getUserMedia).toHaveBeenCalledWith({ audio: true });
    expect(getDisplayMedia).toHaveBeenCalled();
    // Mic resolved strictly before display was requested.
    const micCallOrder = getUserMedia.mock.invocationCallOrder[0];
    const displayCallOrder = getDisplayMedia.mock.invocationCallOrder[0];
    expect(micCallOrder).toBeLessThan(displayCallOrder);
    expect(updates.map((u) => u.phase)).toEqual([
      'starting-mic', 'starting-display', 'recording',
    ]);
  });

  it('display-media constraints request video only, audio:false (mic stream carries voice separately)', async () => {
    const { controller, getDisplayMedia } = makeController();
    await controller.start('/pulse');
    expect(getDisplayMedia).toHaveBeenCalledWith(expect.objectContaining({ audio: false }));
  });

  it('pause -> button state is "paused"; resume returns to "recording"; stop is available in both', async () => {
    const { controller } = makeController();
    await controller.start('/pulse');
    controller.pause();
    expect(controller.phase).toBe('paused');
    controller.resume();
    expect(controller.phase).toBe('recording');
  });

  it('manual stop finalizes: builds a blob, downloads it, stops all tracks, reverts to idle', async () => {
    const { controller, download, micTrack, videoTrack, notify } = makeController();
    await controller.start('/admin/derivatives');
    controller.stop();
    expect(controller.phase).toBe('idle');
    expect(download).toHaveBeenCalledTimes(1);
    const [blob, filename] = download.mock.calls[0];
    expect(blob).toBeInstanceOf(Blob);
    expect(filename).toMatch(/^ramboq_vid_clip_\d{4}-\d{2}-\d{2}-\d{6}\.(webm|mp4)$/);
    expect(micTrack.stopped).toBe(true);
    expect(videoTrack.stopped).toBe(true);
    expect(notify.error).not.toHaveBeenCalled();
  });

  it('stop() while paused still finalizes (Stop remains available while paused)', async () => {
    const { controller, download } = makeController();
    await controller.start('/pulse');
    controller.pause();
    controller.stop();
    expect(controller.phase).toBe('idle');
    expect(download).toHaveBeenCalledTimes(1);
  });

  it('stop() is idempotent — a second call while idle/finalizing is a no-op', async () => {
    const { controller, download } = makeController();
    await controller.start('/pulse');
    controller.stop();
    controller.stop();
    controller.stop();
    expect(download).toHaveBeenCalledTimes(1);
  });

  it('the browser\'s own native "stop sharing" (video track ended) finalizes exactly like our Stop button', async () => {
    const { controller, videoTrack, download, micTrack } = makeController();
    await controller.start('/pulse');
    videoTrack._fire('ended');
    expect(controller.phase).toBe('idle');
    expect(download).toHaveBeenCalledTimes(1);
    expect(micTrack.stopped).toBe(true);
  });
});

// ─────────────────────────────────────────────────────────────────────────
// Mic-muted-blocks-start rule
// ─────────────────────────────────────────────────────────────────────────
describe('createPageRecorder — mic-muted-blocks-start rule', () => {
  it('mic muted at grant time refuses to start and NEVER requests display capture', async () => {
    const micTrack = new FakeTrack('audio', { muted: true });
    const micStream = new FakeStream([micTrack]);
    const getUserMedia = vi.fn().mockResolvedValue(micStream);
    const getDisplayMedia = vi.fn();
    const notify = makeNotify();
    const controller = createPageRecorder({
      mediaDevices: { getUserMedia, getDisplayMedia },
      MediaRecorderCtor: FakeMediaRecorder,
      MediaStreamCtor: FakeMediaStream,
      isTypeSupported: () => true,
      notify,
    });
    await controller.start('/pulse');
    expect(controller.phase).toBe('idle');
    expect(getDisplayMedia).not.toHaveBeenCalled();
    expect(notify.error).toHaveBeenCalledTimes(1);
    expect(micTrack.stopped).toBe(true);
  });

  it('mic becomes muted (via the "mute" event) WHILE the display picker is open -> blocks start, cleans up both streams', async () => {
    const { controller, micTrack, videoTrack, notify, getDisplayMedia } = makeController();
    // Resolve getDisplayMedia only after we fire the mute event mid-flight.
    /** @type {(v: any) => void} */
    let resolveDisplay = () => {};
    getDisplayMedia.mockImplementation(() => new Promise((res) => { resolveDisplay = res; }));
    const p = controller.start('/pulse');
    await flushMicrotasks(); // let the mic grant resolve + listener attach
    expect(getDisplayMedia).toHaveBeenCalled();
    micTrack._fire('mute');
    resolveDisplay(new FakeStream([videoTrack]));
    await p;
    expect(controller.phase).toBe('idle');
    expect(notify.error).toHaveBeenCalledTimes(1);
    expect(micTrack.stopped).toBe(true);
  });

  it('no audio track on the mic stream at all -> refused, display never requested', async () => {
    const micStream = new FakeStream([]); // no tracks
    const getUserMedia = vi.fn().mockResolvedValue(micStream);
    const getDisplayMedia = vi.fn();
    const notify = makeNotify();
    const controller = createPageRecorder({
      mediaDevices: { getUserMedia, getDisplayMedia },
      MediaRecorderCtor: FakeMediaRecorder,
      MediaStreamCtor: FakeMediaStream,
      isTypeSupported: () => true,
      notify,
    });
    await controller.start('/pulse');
    expect(controller.phase).toBe('idle');
    expect(getDisplayMedia).not.toHaveBeenCalled();
    expect(notify.error).toHaveBeenCalledTimes(1);
  });

  it('mic permission denied (NotAllowedError) -> refused before any display request', async () => {
    const err = Object.assign(new Error('denied'), { name: 'NotAllowedError' });
    const getUserMedia = vi.fn().mockRejectedValue(err);
    const getDisplayMedia = vi.fn();
    const notify = makeNotify();
    const controller = createPageRecorder({
      mediaDevices: { getUserMedia, getDisplayMedia },
      MediaRecorderCtor: FakeMediaRecorder,
      MediaStreamCtor: FakeMediaStream,
      isTypeSupported: () => true,
      notify,
    });
    await controller.start('/pulse');
    expect(controller.phase).toBe('idle');
    expect(getDisplayMedia).not.toHaveBeenCalled();
    expect(notify.error).toHaveBeenCalledWith(expect.stringContaining('permission'));
  });
});

// ─────────────────────────────────────────────────────────────────────────
// Safari-only reorder (2026-12-04, operator-reported) — getDisplayMedia()
// must be the first async call off the click in Safari specifically;
// every other browser keeps the default mic-first order untouched (see
// the "happy path" describe block above, unaffected by isSafari: false).
// ─────────────────────────────────────────────────────────────────────────
describe('createPageRecorder — isSafari: true reorders to display-first', () => {
  it('requests display BEFORE mic, phase goes starting-display -> starting-mic -> recording', async () => {
    const { controller, updates, getUserMedia, getDisplayMedia } =
      makeController({ isSafari: true });
    const p = controller.start('/pulse');
    expect(controller.phase).toBe('starting-display');
    await p;
    expect(controller.phase).toBe('recording');
    const micCallOrder = getUserMedia.mock.invocationCallOrder[0];
    const displayCallOrder = getDisplayMedia.mock.invocationCallOrder[0];
    expect(displayCallOrder).toBeLessThan(micCallOrder);
    expect(updates.map((u) => u.phase)).toEqual([
      'starting-display', 'starting-mic', 'recording',
    ]);
  });

  it('mic muted (granted AFTER display) -> refused, display stream is stopped too, never left dangling', async () => {
    const micTrack = new FakeTrack('audio', { muted: true });
    const videoTrack = new FakeTrack('video');
    const { controller, notify } = makeController({
      isSafari: true,
      mediaDevices: {
        getUserMedia: vi.fn().mockResolvedValue(new FakeStream([micTrack])),
        getDisplayMedia: vi.fn().mockResolvedValue(new FakeStream([videoTrack])),
      },
    });
    await controller.start('/pulse');
    expect(controller.phase).toBe('idle');
    expect(videoTrack.stopped).toBe(true);
    expect(micTrack.stopped).toBe(true);
    expect(notify.error).toHaveBeenCalledWith('Mic muted — unmute first.');
  });

  it('display-share cancelled -> refused before mic is ever requested (no dangling mic prompt)', async () => {
    const err = Object.assign(new Error('cancelled'), { name: 'NotAllowedError' });
    const getUserMedia = vi.fn();
    const getDisplayMedia = vi.fn().mockRejectedValue(err);
    const { controller, notify } = makeController({
      isSafari: true,
      mediaDevices: { getUserMedia, getDisplayMedia },
    });
    await controller.start('/pulse');
    expect(controller.phase).toBe('idle');
    expect(getUserMedia).not.toHaveBeenCalled();
    expect(notify.error).toHaveBeenCalledWith('Screen share cancelled.');
  });

  it('full flow still produces a working recording -> stop -> download, identical to the default path', async () => {
    const { controller, download } = makeController({ isSafari: true });
    await controller.start('/pulse');
    expect(controller.phase).toBe('recording');
    controller.stop();
    await vi.waitFor(() => expect(download).toHaveBeenCalled());
    expect(controller.phase).toBe('idle');
  });
});

// ─────────────────────────────────────────────────────────────────────────
// Cleanup-on-cancel (display denied after mic already granted)
// ─────────────────────────────────────────────────────────────────────────
describe('createPageRecorder — cleanup on display-share cancel/deny', () => {
  it('user cancels the display-share prompt -> mic stream stopped, back to idle with an error toast', async () => {
    const err = Object.assign(new Error('cancelled'), { name: 'NotAllowedError' });
    const { controller, getDisplayMedia, micTrack, notify } = makeController();
    getDisplayMedia.mockRejectedValue(err);
    await controller.start('/pulse');
    expect(controller.phase).toBe('idle');
    expect(micTrack.stopped).toBe(true);
    expect(notify.error).toHaveBeenCalledTimes(1);
  });

  it('retries once with plain constraints on a TypeError (unsupported constraint dict), never on NotAllowedError', async () => {
    const { controller, getDisplayMedia, displayStream } = makeController();
    const typeErr = Object.assign(new Error('bad constraint'), { name: 'TypeError' });
    getDisplayMedia
      .mockRejectedValueOnce(typeErr)
      .mockResolvedValueOnce(displayStream);
    await controller.start('/pulse');
    expect(controller.phase).toBe('recording');
    expect(getDisplayMedia).toHaveBeenCalledTimes(2);
    expect(getDisplayMedia.mock.calls[1][0]).toEqual({ video: true, audio: false });
  });

  it('does not retry at all on NotAllowedError (would pop a second native picker)', async () => {
    const { controller, getDisplayMedia, micTrack } = makeController();
    const err = Object.assign(new Error('denied'), { name: 'NotAllowedError' });
    getDisplayMedia.mockRejectedValue(err);
    await controller.start('/pulse');
    expect(getDisplayMedia).toHaveBeenCalledTimes(1);
    expect(controller.phase).toBe('idle');
    expect(micTrack.stopped).toBe(true);
  });

  // _displayErrorMessage() isn't exported (same module-private convention
  // as _micErrorMessage above) — exercised black-box through the public
  // controller API, same as every other case in this describe block.
  it('NotFoundError (macOS Screen Recording permission missing — Safari or any other browser) shows the permission hint, never the generic fallback', async () => {
    const err = Object.assign(new Error('not found'), { name: 'NotFoundError' });
    const { controller, getDisplayMedia, micTrack, notify } = makeController();
    getDisplayMedia.mockRejectedValue(err);
    await controller.start('/pulse');
    expect(controller.phase).toBe('idle');
    expect(micTrack.stopped).toBe(true);
    expect(notify.error).toHaveBeenCalledTimes(1);
    expect(notify.error).toHaveBeenCalledWith(
      expect.stringContaining('Screen Recording permission'),
    );
    // Never the generic fallback text when the specific hint applies.
    expect(notify.error).not.toHaveBeenCalledWith('Could not start screen share.');
  });

  it('an unrecognized error name falls back to the generic message', async () => {
    const err = Object.assign(new Error('boom'), { name: 'SomeWeirdError' });
    const { controller, getDisplayMedia, notify } = makeController();
    getDisplayMedia.mockRejectedValue(err);
    await controller.start('/pulse');
    expect(controller.phase).toBe('idle');
    expect(notify.error).toHaveBeenCalledWith('Could not start screen share.');
  });
});

// ─────────────────────────────────────────────────────────────────────────
// 2-minute auto-stop cap + warning, via fake timers (never real 2 minutes)
// ─────────────────────────────────────────────────────────────────────────
describe('createPageRecorder — 2-minute active-time cap', () => {
  it('auto-stops at exactly RECORDER_MAX_ACTIVE_MS of active recording', async () => {
    const { controller, download, advance } = makeController();
    await controller.start('/pulse');
    advance(RECORDER_MAX_ACTIVE_MS);
    vi.advanceTimersByTime(RECORDER_MAX_ACTIVE_MS);
    expect(controller.phase).toBe('idle');
    expect(download).toHaveBeenCalledTimes(1);
  });

  it('fires the warning toast once, ~RECORDER_WARN_BEFORE_MS before the cap', async () => {
    const { controller, notify, advance } = makeController();
    await controller.start('/pulse');
    advance(RECORDER_MAX_ACTIVE_MS - RECORDER_WARN_BEFORE_MS - 1);
    vi.advanceTimersByTime(RECORDER_MAX_ACTIVE_MS - RECORDER_WARN_BEFORE_MS - 1);
    expect(notify.warning).not.toHaveBeenCalled();
    advance(2);
    vi.advanceTimersByTime(2);
    expect(notify.warning).toHaveBeenCalledTimes(1);
  });

  it('pause/resume excludes paused wall-clock time from the active-duration budget — no early auto-stop', async () => {
    const { controller, download, advance } = makeController();
    await controller.start('/pulse');

    advance(30_000);
    vi.advanceTimersByTime(30_000);
    controller.pause();
    expect(controller.getElapsedMs()).toBe(30_000);

    // A long WALL-CLOCK gap while paused must not count as active time.
    advance(10 * 60_000);
    vi.advanceTimersByTime(10 * 60_000);
    expect(controller.getElapsedMs()).toBe(30_000); // unchanged while paused
    expect(download).not.toHaveBeenCalled(); // no auto-stop while paused

    controller.resume();
    // 89s more active recording lands just under the 120s cap.
    advance(89_000);
    vi.advanceTimersByTime(89_000);
    expect(controller.phase).toBe('recording');
    expect(download).not.toHaveBeenCalled();

    // One more second crosses the cap (30 + 89 + 1 = 120).
    advance(1_000);
    vi.advanceTimersByTime(1_000);
    expect(controller.phase).toBe('idle');
    expect(download).toHaveBeenCalledTimes(1);
  });

  it('resuming past the warn mark does not re-fire the warning a second time', async () => {
    const { controller, notify, advance } = makeController();
    await controller.start('/pulse');
    advance(110_000); // past the 1:45 warn mark (105s)
    vi.advanceTimersByTime(110_000);
    expect(notify.warning).toHaveBeenCalledTimes(1);
    controller.pause();
    controller.resume();
    advance(5_000);
    vi.advanceTimersByTime(5_000);
    expect(notify.warning).toHaveBeenCalledTimes(1); // still just once
  });

  it('getElapsedMs() during "recording" reflects live wall-clock progress; during "paused" it freezes', async () => {
    const { controller, advance } = makeController();
    await controller.start('/pulse');
    advance(5_000);
    expect(controller.getElapsedMs()).toBe(5_000);
    controller.pause();
    advance(1_000_000);
    expect(controller.getElapsedMs()).toBe(5_000);
    controller.resume();
    advance(3_000);
    expect(controller.getElapsedMs()).toBe(8_000);
  });
});

// ─────────────────────────────────────────────────────────────────────────
// MIME-type fallback selection, end to end through the controller
// ─────────────────────────────────────────────────────────────────────────
describe('createPageRecorder — MIME fallback end to end', () => {
  it('no supported MIME type at all -> refuses to start, never requests the mic', async () => {
    const getUserMedia = vi.fn();
    const getDisplayMedia = vi.fn();
    const notify = makeNotify();
    const controller = createPageRecorder({
      mediaDevices: { getUserMedia, getDisplayMedia },
      MediaRecorderCtor: FakeMediaRecorder,
      MediaStreamCtor: FakeMediaStream,
      isTypeSupported: () => false,
      notify,
    });
    await controller.start('/pulse');
    expect(getUserMedia).not.toHaveBeenCalled();
    expect(notify.error).toHaveBeenCalledTimes(1);
  });

  it('a Safari-only runtime (MP4 supported, no WebM) still records end to end', async () => {
    const { controller, download } = makeController({
      isTypeSupported: (m) => m === 'video/mp4',
    });
    await controller.start('/pulse');
    controller.stop();
    const [, filename] = download.mock.calls[0];
    expect(filename.endsWith('.mp4')).toBe(true);
  });
});
