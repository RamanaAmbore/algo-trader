/**
 * page_recorder_control.spec.js
 *
 * Playwright coverage for the Record/Pause/Stop control added to
 * `AlgoTimestamp.svelte` (mounted via `PageRecorder.svelte`) — VISIBLE UI
 * behaviour only (button swaps Record -> Pause+Stop -> Resume+Stop,
 * elapsed-time display, feature-detect/mobile hide). The actual recording
 * state machine (mic-muted blocks start, 2-minute active-time cap,
 * pause/resume accounting, MIME fallback, cleanup-on-cancel) is covered
 * by `frontend/src/lib/__tests__/data/pageRecorder.test.js` (36 Vitest
 * unit tests against the pure `pageRecorder.js` module with fully
 * injected dependencies) — real `getUserMedia`/`getDisplayMedia`/
 * `MediaRecorder` are not reliably drivable in a headless browser
 * regardless of test runner, so this file does not attempt to.
 *
 * Media API mocking pattern (new precedent — no prior e2e spec in this
 * repo stubs `navigator.mediaDevices`/`MediaRecorder`; grepped for
 * `getUserMedia`/`getDisplayMedia`/`MediaRecorder` across `frontend/e2e`
 * before writing this, found none):
 *   - `getUserMedia`/`getDisplayMedia` are replaced (via `addInitScript`,
 *     so the stub exists before any page script runs) with functions
 *     that build REAL `MediaStreamTrack`s from `canvas.captureStream()`
 *     (video) and an `AudioContext` destination stream (audio) — real
 *     tracks, so the real `MediaStream` constructor and the real
 *     `MediaStreamTrack` event/property surface (`.muted`, `ended`, etc.)
 *     all work exactly as in production; only the PROMPT itself (the
 *     part that needs a human / is unreliable headless) is stubbed out.
 *   - `window.MediaRecorder` is replaced with a tiny synchronous fake —
 *     real codec encoding isn't the point of this spec and isn't
 *     reliably available headless; `isTypeSupported('video/webm')` is
 *     the only MIME this fake reports as supported, so
 *     `pickRecorderMime()` deterministically picks the plain `video/webm`
 *     candidate (3rd in `RECORDER_MIME_CANDIDATES`), giving every
 *     download in this file a `.webm` extension to assert on.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';
const DESKTOP_VIEWPORT = { width: 1400, height: 900 };

/**
 * @param {import('@playwright/test').Page} page
 * @param {{ denyDisplay?: boolean, noDisplaySupport?: boolean }} [opts]
 */
async function installMediaStubs(page, opts = {}) {
  const { denyDisplay = false, noDisplaySupport = false } = opts;
  await page.addInitScript(({ denyDisplay, noDisplaySupport }) => {
    function fakeAudioTrack() {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      const ctx = new Ctx();
      const dest = ctx.createMediaStreamDestination();
      return dest.stream.getAudioTracks()[0];
    }
    function fakeVideoTrack() {
      const canvas = document.createElement('canvas');
      canvas.width = 2;
      canvas.height = 2;
      const stream = canvas.captureStream(5);
      return stream.getVideoTracks()[0];
    }

    if (!navigator.mediaDevices) {
      // @ts-ignore — test-only shim
      navigator.mediaDevices = {};
    }
    navigator.mediaDevices.getUserMedia = async () => new MediaStream([fakeAudioTrack()]);

    if (noDisplaySupport) {
      // `delete` on an own-instance property that merely shadows an
      // INHERITED prototype method (MediaDevices.prototype.getDisplayMedia)
      // leaves the inherited method reachable again — assign `undefined`
      // instead, which creates/overwrites an own property that actually
      // shadows the prototype for every subsequent read.
      // @ts-ignore — simulate iOS Safari / unsupported browser
      navigator.mediaDevices.getDisplayMedia = undefined;
    } else {
      navigator.mediaDevices.getDisplayMedia = async () => {
        if (denyDisplay) {
          const e = new Error('cancelled');
          e.name = 'NotAllowedError';
          throw e;
        }
        return new MediaStream([fakeVideoTrack()]);
      };
    }

    class FakeMediaRecorder {
      constructor(stream, options) {
        this.stream = stream;
        this.options = options;
        this.state = 'inactive';
        this.ondataavailable = null;
        this.onstop = null;
      }
      start() { this.state = 'recording'; }
      pause() { this.state = 'paused'; }
      resume() { this.state = 'recording'; }
      stop() {
        this.state = 'inactive';
        this.ondataavailable?.({ data: new Blob(['rec'], { type: 'video/webm' }) });
        this.onstop?.();
      }
      static isTypeSupported(mime) { return mime === 'video/webm'; }
    }
    // @ts-ignore — test-only global replacement
    window.MediaRecorder = FakeMediaRecorder;
  }, { denyDisplay, noDisplaySupport });
}

test.describe('PageRecorder — idle state renders on AlgoTimestamp', () => {
  test('Record control is visible on a representative page at desktop width', async ({ page }) => {
    await page.setViewportSize(DESKTOP_VIEWPORT);
    await installMediaStubs(page);
    await loginAsAdmin(page);
    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded', timeout: 30_000 });

    const start = page.locator('[data-testid="algo-ts-record-start"]').first();
    await expect(start).toBeVisible({ timeout: 15_000 });
    await expect(start).toContainText('Rec');
  });

  test('sits inside .ats-scroll, alongside the market badge and clock', async ({ page }) => {
    await page.setViewportSize(DESKTOP_VIEWPORT);
    await installMediaStubs(page);
    await loginAsAdmin(page);
    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded', timeout: 30_000 });
    await expect(page.locator('[data-testid="algo-ts-recorder"]').first()).toBeVisible({ timeout: 15_000 });

    const inScroll = await page.evaluate(() => {
      const rec = document.querySelector('[data-testid="algo-ts-recorder"]');
      return !!rec?.closest('.ats-scroll');
    });
    expect(inScroll).toBe(true);
  });
});

test.describe('PageRecorder — feature-detect hide', () => {
  test('hidden entirely when getDisplayMedia is unsupported (e.g. iOS Safari)', async ({ page }) => {
    await page.setViewportSize(DESKTOP_VIEWPORT);
    await installMediaStubs(page, { noDisplaySupport: true });
    await loginAsAdmin(page);
    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded', timeout: 30_000 });

    // The rest of the header still renders fine.
    await expect(page.locator('[data-testid="algo-ts-market-badge"]').first()).toBeVisible({ timeout: 15_000 });
    await expect(page.locator('[data-testid="algo-ts-recorder"]')).toHaveCount(0);
  });
});

test.describe('PageRecorder — mobile icon-only (2026-12-01 revision)', () => {
  // Operator revision, 2026-12-01: "if the space is not available on
  // mobile after timestamp, make it a shorter button on mobile with no
  // text" — superseding the control's original full-hide-on-mobile
  // behaviour (the `.ats-rec-idle { display: none }` rule it used to
  // assert). Below the 640px breakpoint the idle Record button now
  // stays VISIBLE with a real, tappable bounding box — only its text
  // label ("Rec") is visually hidden, never the button itself.
  test('idle Record button stays visible (icon-only, no text) at/below the 640px breakpoint', async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 800 });
    await installMediaStubs(page);
    await loginAsAdmin(page);
    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded', timeout: 30_000 });

    await expect(page.locator('[data-testid="algo-ts-market-badge"]').first()).toBeVisible({ timeout: 15_000 });
    const rec = page.locator('[data-testid="algo-ts-recorder"]');
    await expect(rec).toHaveCount(1);
    await expect(rec).toBeVisible();

    const start = page.locator('[data-testid="algo-ts-record-start"]').first();
    await expect(start).toBeVisible();
    const box = await start.boundingBox();
    expect(box, 'Record button must have a real, non-zero bounding box on mobile').not.toBeNull();
    expect(box.width).toBeGreaterThan(0);
    expect(box.height).toBeGreaterThan(0);

    // The text label is present in the DOM (so screen readers/tests can
    // still reach it) but visually hidden — `display: none` collapses
    // it to a zero-size box, distinct from the whole button being hidden.
    const label = start.locator('.ats-rec-label');
    await expect(label).toHaveCount(1);
    await expect(label).toBeHidden();
  });

  // 2026-12-04 (operator): "the recording options don't have space on
  // mobile ... show pause and stop buttons in hover button group on
  // mobile" — resolved by dropping Pause/Resume from mobile entirely
  // (desktop unaffected) rather than building a new tap-reveal
  // component. Starting and stopping are the two essential actions;
  // pausing a quick capture is rarely needed. This also closes most of
  // the companion "can't scroll to see Stop" complaint by shrinking the
  // row's real content width.
  test('a recording STARTED at mobile width shows Stop but never Pause; the row stays reachable without scrolling', async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 800 });
    await installMediaStubs(page);
    await loginAsAdmin(page);
    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded', timeout: 30_000 });

    await page.locator('[data-testid="algo-ts-record-start"]').first().click();
    const stopBtn = page.locator('[data-testid="algo-ts-record-stop"]').first();
    await expect(stopBtn).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('[data-testid="algo-ts-record-pause"]').first()).toBeHidden();

    // Stop must be reachable WITHOUT needing the row's own horizontal
    // scroll — i.e. it sits within the visible viewport, not just
    // present-but-scrolled-off. `.ats-scroll`'s own scroll affordance is
    // real but deliberately invisible (hidden scrollbar, app-wide
    // convention) and must not be the only way to reach Stop.
    const box = await stopBtn.boundingBox();
    expect(box, 'Stop button must have a real bounding box').not.toBeNull();
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(375);
  });

  test('an IN-PROGRESS recording (started at desktop width) keeps Stop reachable after the window narrows below 640px', async ({ page }) => {
    await page.setViewportSize(DESKTOP_VIEWPORT);
    await installMediaStubs(page);
    await loginAsAdmin(page);
    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded', timeout: 30_000 });

    await page.locator('[data-testid="algo-ts-record-start"]').first().click();
    await expect(page.locator('[data-testid="algo-ts-record-stop"]').first()).toBeVisible({ timeout: 10_000 });

    // Narrow below the mobile breakpoint mid-recording — the 2-minute
    // cap and the browser's own "stop sharing" control are backstops,
    // not the only way out; the operator must still be able to press
    // Stop from the page itself. Pause is intentionally DROPPED on
    // mobile (2026-12-04, operator: no room for it, and Stop must
    // never be buried) — it existing at desktop width before the
    // narrow is irrelevant; the CSS hides it unconditionally below
    // 640px regardless of when recording started.
    await page.setViewportSize({ width: 375, height: 800 });
    await expect(page.locator('[data-testid="algo-ts-record-stop"]').first()).toBeVisible();
    await expect(page.locator('[data-testid="algo-ts-record-pause"]').first()).toBeHidden();
  });
});

test.describe('PageRecorder — Record -> Pause/Stop -> Resume -> Stop flow', () => {
  test('Record swaps to Pause+Stop with a live elapsed-time indicator', async ({ page }) => {
    await page.setViewportSize(DESKTOP_VIEWPORT);
    await installMediaStubs(page);
    await loginAsAdmin(page);
    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded', timeout: 30_000 });

    await page.locator('[data-testid="algo-ts-record-start"]').first().click();

    const pauseBtn = page.locator('[data-testid="algo-ts-record-pause"]').first();
    const stopBtn = page.locator('[data-testid="algo-ts-record-stop"]').first();
    await expect(pauseBtn).toBeVisible({ timeout: 10_000 });
    await expect(stopBtn).toBeVisible();
    await expect(page.locator('[data-testid="algo-ts-record-start"]')).toHaveCount(0);

    const elapsed = page.locator('[data-testid="algo-ts-record-elapsed"]').first();
    await expect(elapsed).toBeVisible();
    await expect(elapsed).toContainText(/\d:\d{2}/);
  });

  // 2026-12-04 (operator): keep the row's left-to-right order unchanged,
  // just make the ACTIVE recording dot harder to miss — a slow pulse,
  // distinct from the "starting…" blink, that stops while paused.
  test('the active-recording dot pulses; pausing stops the pulse', async ({ page }) => {
    await page.setViewportSize(DESKTOP_VIEWPORT);
    await installMediaStubs(page);
    await loginAsAdmin(page);
    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded', timeout: 30_000 });

    await page.locator('[data-testid="algo-ts-record-start"]').first().click();
    const dot = page.locator('[data-testid="algo-ts-record-elapsed"] .ats-rec-dot').first();
    await expect(dot).toBeVisible({ timeout: 10_000 });
    // Svelte scopes the keyframes name with its own generated prefix
    // (e.g. "s-LgVjq4WNw7r0-ats-rec-pulse") — match the suffix, not an
    // exact string.
    await expect(dot).toHaveCSS('animation-name', /ats-rec-pulse$/);

    await page.locator('[data-testid="algo-ts-record-pause"]').first().click();
    // Same element, now also carrying .ats-rec-dot-paused — the pulse
    // must stop (animation-name: none), not merely "pause" visually.
    await expect(dot).toHaveCSS('animation-name', 'none');
  });

  test('Pause swaps Pause -> Resume IN PLACE (no third button); Stop stays available', async ({ page }) => {
    await page.setViewportSize(DESKTOP_VIEWPORT);
    await installMediaStubs(page);
    await loginAsAdmin(page);
    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded', timeout: 30_000 });

    await page.locator('[data-testid="algo-ts-record-start"]').first().click();
    await expect(page.locator('[data-testid="algo-ts-record-pause"]').first()).toBeVisible({ timeout: 10_000 });

    await page.locator('[data-testid="algo-ts-record-pause"]').first().click();
    const resumeBtn = page.locator('[data-testid="algo-ts-record-resume"]').first();
    await expect(resumeBtn).toBeVisible();
    await expect(page.locator('[data-testid="algo-ts-record-pause"]')).toHaveCount(0);
    // Exactly one of Pause/Resume is ever rendered — never both.
    await expect(page.locator('[data-testid="algo-ts-record-stop"]').first()).toBeVisible();

    await resumeBtn.click();
    await expect(page.locator('[data-testid="algo-ts-record-pause"]').first()).toBeVisible();
    await expect(page.locator('[data-testid="algo-ts-record-resume"]')).toHaveCount(0);
  });

  test('Stop triggers a download and reverts to the plain Record button', async ({ page }) => {
    await page.setViewportSize(DESKTOP_VIEWPORT);
    await installMediaStubs(page);
    await loginAsAdmin(page);
    await page.goto(`${BASE}/admin/derivatives`, { waitUntil: 'domcontentloaded', timeout: 30_000 });

    await page.locator('[data-testid="algo-ts-record-start"]').first().click();
    await expect(page.locator('[data-testid="algo-ts-record-stop"]').first()).toBeVisible({ timeout: 10_000 });

    const [download] = await Promise.all([
      page.waitForEvent('download', { timeout: 10_000 }),
      page.locator('[data-testid="algo-ts-record-stop"]').first().click(),
    ]);

    // 2026-12-04 (operator): fixed "ramboq_vid_clip_" prefix, no page-slug.
    expect(download.suggestedFilename()).toMatch(/^ramboq_vid_clip_\d{4}-\d{2}-\d{2}-\d{6}\.webm$/);

    await expect(page.locator('[data-testid="algo-ts-record-start"]').first()).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('[data-testid="algo-ts-record-elapsed"]')).toHaveCount(0);
  });

  test('Stop while paused still finalizes and downloads (Stop remains available while paused)', async ({ page }) => {
    await page.setViewportSize(DESKTOP_VIEWPORT);
    await installMediaStubs(page);
    await loginAsAdmin(page);
    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded', timeout: 30_000 });

    await page.locator('[data-testid="algo-ts-record-start"]').first().click();
    await expect(page.locator('[data-testid="algo-ts-record-pause"]').first()).toBeVisible({ timeout: 10_000 });
    await page.locator('[data-testid="algo-ts-record-pause"]').first().click();
    await expect(page.locator('[data-testid="algo-ts-record-resume"]').first()).toBeVisible();

    const [download] = await Promise.all([
      page.waitForEvent('download', { timeout: 10_000 }),
      page.locator('[data-testid="algo-ts-record-stop"]').first().click(),
    ]);
    expect(download.suggestedFilename()).toMatch(/\.webm$/);
    await expect(page.locator('[data-testid="algo-ts-record-start"]').first()).toBeVisible({ timeout: 10_000 });
  });
});

test.describe('PageRecorder — module-level singleton survives a client-side route nav', () => {
  test('an in-progress recording survives navigating via the in-app navbar, not a full reload', async ({ page }) => {
    await page.setViewportSize(DESKTOP_VIEWPORT);
    await installMediaStubs(page);
    await loginAsAdmin(page);
    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded', timeout: 30_000 });

    await page.locator('[data-testid="algo-ts-record-start"]').first().click();
    await expect(page.locator('[data-testid="algo-ts-record-pause"]').first()).toBeVisible({ timeout: 10_000 });

    // Client-side nav via the in-app navbar button (`onclick={() =>
    // goto(link.href)}` — SvelteKit's client-side router, NOT a full
    // page.goto()/reload, which would reset the module just like any
    // other reload and prove nothing about the singleton).
    await page.locator('.algo-nav-btn', { hasText: 'Dashboard' }).first().click();
    await page.waitForURL('**/dashboard', { timeout: 15_000 });

    // AlgoTimestamp (and the PageRecorder child it mounts) remounted on
    // the new page, but the module-level singleton controller is the
    // SAME object — the in-progress recording must still show as
    // Pause+Stop with its elapsed clock intact, not revert to idle.
    await expect(page.locator('[data-testid="algo-ts-record-pause"]').first()).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('[data-testid="algo-ts-record-stop"]').first()).toBeVisible();
    await expect(page.locator('[data-testid="algo-ts-record-elapsed"]').first()).toContainText(/\d:\d{2}/);

    // 2026-12-04 (operator): the filename has no page-slug component at
    // all anymore (fixed "ramboq_vid_clip_" prefix) — this just confirms
    // Stop pressed from /dashboard still finalizes correctly.
    const [download] = await Promise.all([
      page.waitForEvent('download', { timeout: 10_000 }),
      page.locator('[data-testid="algo-ts-record-stop"]').first().click(),
    ]);
    expect(download.suggestedFilename()).toMatch(/^ramboq_vid_clip_\d{4}-\d{2}-\d{2}-\d{6}\.webm$/);
  });
});

test.describe('PageRecorder — display-share cancel', () => {
  test('cancelling the screen-share prompt shows an error toast and reverts to the plain Record button', async ({ page }) => {
    await page.setViewportSize(DESKTOP_VIEWPORT);
    await installMediaStubs(page, { denyDisplay: true });
    await loginAsAdmin(page);
    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded', timeout: 30_000 });

    await page.locator('[data-testid="algo-ts-record-start"]').first().click();

    // Toast system renders error toasts as `.rbq-toast` (sticky by
    // default — see `toastStore.svelte.js`'s DEFAULT_TIMEOUT, error: 0).
    await expect(page.locator('.rbq-toast').first()).toBeVisible({ timeout: 10_000 });

    await expect(page.locator('[data-testid="algo-ts-record-start"]').first()).toBeVisible({ timeout: 10_000 });
  });
});
