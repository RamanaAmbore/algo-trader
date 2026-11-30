// IST-aware date helpers — canonical SSOT for date formatting across all pages.
// All functions use Asia/Kolkata timezone.

// Module-level cached formatters (2026-11-27 perf fix) — `todayIST()`,
// `tradingSessionDateIST()`, `_firstWeekdayIsoAfter()` and
// `lastWeekdayIsoBefore()` each used to construct a brand-new
// `Intl.DateTimeFormat` on EVERY call. These are real hot paths: a
// position/tick-driven caller (`portfolioStore.svelte.js`'s
// `isExpiredHeldContract` check, per position per poll) and an
// MCX-row-driven caller (`rootOf.js`/`instruments.js`) both reach one
// of these functions per row, per tick. `Intl.DateTimeFormat`
// construction (locale/timezone data resolution) is non-trivial work
// that doesn't change across calls — the locale, timeZone and format
// options below are fixed constants, never parameterised by a caller.
// Constructed once here and reused everywhere below.
const _IST_YMD_FMT = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Kolkata',
  year: 'numeric', month: '2-digit', day: '2-digit',
});
const _IST_WEEKDAY_FMT = new Intl.DateTimeFormat('en-US', {
  timeZone: 'Asia/Kolkata', weekday: 'short',
});

/** @returns {string} Today's date in IST as YYYY-MM-DD */
export function todayIST() {
  return _IST_YMD_FMT.format(new Date());
}

/**
 * Epoch-ms of today's session boundary — 00:00 IST (Asia/Kolkata has no DST,
 * so this is a fixed UTC+05:30 offset). Reuses `todayIST()` as the SSOT for
 * "what date is it right now in IST".
 *
 * @returns {number} epoch-ms of 00:00 IST today
 */
export function startOfTodayIST() {
  return Date.parse(`${todayIST()}T00:00:00+05:30`);
}

/**
 * Today's TRADING-SESSION date in IST — like `todayIST()` but rolls over at
 * 08:00 IST (this app's session boundary — see CLAUDE.md "Market daily
 * window", 08:00–23:31 IST, and the backend's own 08:00 IST session-anchor
 * convention in positions.py's `_SESSION_ANCHOR_CUTOFF_TS_SQL`) instead of
 * midnight.
 *
 * Anything before 08:00 IST still returns YESTERDAY's date — the overnight
 * closed window (00:00–08:00) belongs to the trading day that just ended,
 * not a new one. Use this (not `todayIST()`) for any "has the NEXT trading
 * day actually begun" decision — e.g. whether an expired F&O contract has
 * rolled past its last live-spot window. A bare midnight rollover fires
 * hours before the next session opens (~09:15 IST) and several hours
 * before market close even finishes for some segments, which is too early
 * for that kind of decision.
 *
 * @param {number} [nowMs] epoch-ms to evaluate (defaults to `Date.now()`) —
 *   accepting this lets callers ask "what trading-session-date does THIS
 *   timestamp belong to", not just "today's", so the same 08:00 IST
 *   rollover rule can classify an arbitrary row timestamp (see
 *   `isCurrentTradingSession` below).
 * @returns {string} YYYY-MM-DD
 */
export function tradingSessionDateIST(nowMs = Date.now()) {
  const shifted = new Date(nowMs - 8 * 60 * 60 * 1000);
  return _IST_YMD_FMT.format(shifted);
}

/**
 * True when an epoch-ms timestamp falls in the CURRENT trading session —
 * same trading-session-date as `tradingSessionDateIST()`'s 08:00 IST
 * rollover convention (this app's session boundary; see CLAUDE.md "Market
 * daily window" and `positions.py`'s `_SESSION_ANCHOR_CUTOFF_TS_SQL`).
 * Used to drop stale prior-session rows from live views (e.g. Order Book)
 * without re-deriving the boundary per-caller.
 *
 * @param {number} ms epoch-ms
 * @returns {boolean} false for unparseable/NaN input — caller decides
 *   whether "can't tell" should mean keep or drop.
 */
export function isCurrentTradingSession(ms) {
  if (!Number.isFinite(ms)) return false;
  return tradingSessionDateIST(ms) === tradingSessionDateIST();
}

/**
 * First WEEKDAY (Mon–Fri, IST) strictly AFTER `dateIso` (YYYY-MM-DD),
 * returned as YYYY-MM-DD. Used by `isMcxFutureStillCurrent` below to
 * approximate the backend's holiday-aware `next_market_open_ist` without
 * a client-side holiday calendar (see that function's docstring for the
 * known residual gap this leaves).
 *
 * @param {string} dateIso
 * @returns {string}
 */
function _firstWeekdayIsoAfter(dateIso) {
  let d = new Date(`${dateIso}T00:00:00+05:30`);
  // Bounded loop (7 iterations always finds a weekday) — defensive against
  // an unexpected Intl/Date edge case rather than looping forever.
  for (let i = 0; i < 7; i++) {
    d = new Date(d.getTime() + 24 * 60 * 60 * 1000);
    const wd = _IST_WEEKDAY_FMT.format(d);
    if (wd !== 'Sat' && wd !== 'Sun') return _IST_YMD_FMT.format(d);
  }
  return _IST_YMD_FMT.format(d);
}

/**
 * Last WEEKDAY (Mon–Fri, IST) strictly BEFORE `dateIso` (YYYY-MM-DD),
 * returned as YYYY-MM-DD. Symmetric sibling of `_firstWeekdayIsoAfter`
 * above — used by `isExpiredHeldContract`'s (`expiryPnl.js`) root-
 * authoritative instruments-cache-miss branch to derive the LATEST date
 * an already-purged contract's real expiry can possibly be (a daily
 * instruments refresh only purges a contract once its own expiry day has
 * fully elapsed, so if it's missing as of `dateIso`'s session, its real
 * expiry is no later than the last real weekday before that session).
 *
 * @param {string} dateIso
 * @returns {string}
 */
export function lastWeekdayIsoBefore(dateIso) {
  let d = new Date(`${dateIso}T00:00:00+05:30`);
  for (let i = 0; i < 7; i++) {
    d = new Date(d.getTime() - 24 * 60 * 60 * 1000);
    const wd = _IST_WEEKDAY_FMT.format(d);
    if (wd !== 'Sat' && wd !== 'Sun') return _IST_YMD_FMT.format(d);
  }
  return _IST_YMD_FMT.format(d);
}

/**
 * Exchange-agnostic (NFO and MCX alike) weekend-aware equivalent of the
 * bare `expiryIso < tradingSessionDateIST()` compare used throughout the
 * expiry-freeze display logic (Payoff chart, Legs grid, Snapshot grid,
 * NavStrip P-pill). True once the trading session has rolled PAST the
 * first real weekday that follows `expiryIso` — i.e. the contract's
 * freeze/grace window has ended and display must flip from "still
 * current / theoretical" to "frozen / settled".
 *
 * 2026-11-27 incident: every caller of `tradingSessionDateIST()` for an
 * expiry-freeze decision compared the bare session date directly against
 * an expiry date, which rolled the freeze decision at the very FIRST
 * Saturday 08:00 IST session-boundary tick after a Friday expiry — two
 * full days before the real next-trading-day boundary (Monday 08:00
 * IST). Mirrors `isMcxFutureStillCurrent`'s own `_firstWeekdayIsoAfter`
 * pattern below, generalized to EVERY exchange — the weekday-skip here
 * is a calendar fact, not an MCX-specific business rule (contrast with
 * `isMcxFutureStillCurrent`, which layers MCX-only virtual-root
 * selection semantics on top of this same date math). Matches the
 * backend's `expiry_freeze.py:next_market_open_ist`-driven weekday skip
 * for the common (non-holiday) case — see
 * `expiry_freeze.py:is_live_row_past_freeze_window`, which applies that
 * same boundary to F&O rows of any exchange, not just MCX.
 *
 * `sessionToday` is an explicit parameter (not re-derived internally via
 * `tradingSessionDateIST()`) so an already-resolved/mocked session date
 * is reused verbatim by a caller — important across a `vi.mock` boundary,
 * where a default-parameter expression inside THIS module would bind to
 * the real (unmocked) `tradingSessionDateIST`, not a consumer's override.
 *
 * KNOWN GAP: no client-side holiday calendar (same accepted residual as
 * `isMcxFutureStillCurrent` below) — a holiday landing immediately after
 * expiry still rolls at that holiday's own 08:00 instead of the next
 * REAL trading day. Weekends are the overwhelming common case and ARE
 * handled exactly.
 *
 * @param {string|null|undefined} expiryIso YYYY-MM-DD
 * @param {string} [sessionToday] defaults to `tradingSessionDateIST()` (now)
 * @returns {boolean} true once the freeze/grace window has ended
 */
export function isPastExpiryFreezeWindow(expiryIso, sessionToday = tradingSessionDateIST()) {
  if (!expiryIso) return false;
  if (expiryIso >= sessionToday) return false;
  const boundaryIso = _firstWeekdayIsoAfter(expiryIso);
  return sessionToday >= boundaryIso;
}

/**
 * MCX-only: true when a future whose REAL listed expiry is `expiryIso`
 * (YYYY-MM-DD, straight from the instruments cache's own `x` field) should
 * still be treated as the live/front-month contract right now.
 *
 * Mirrors the backend's `is_mcx_future_still_current`
 * (`backend/api/algo/expiry_freeze.py`, 2026-10-16 incident fix): a
 * contract stays current through its own ENTIRE expiry day and the whole
 * closed overnight window (23:31→08:00 IST), rolling only once the next
 * trading day's 08:00 IST open has passed — not at bare midnight of the
 * expiry date, which is what `findNearestFuture`/`seedRootMapFromInstruments`
 * used to do (2026-10-23 fix, frontend/backend front-month disagreement).
 *
 * Weekend-aware: a Friday expiry stays current through Saturday and Sunday,
 * rolling only at the following Monday's 08:00 IST (via
 * `_firstWeekdayIsoAfter`), not at Saturday 08:00 — matching the backend's
 * `next_market_open_ist` weekend-skip for the common (non-holiday) case.
 *
 * KNOWN GAP: this module has no client-side holiday calendar (unlike the
 * backend's `next_market_open_ist`, which also consults `market_holidays` +
 * `market_special_sessions`) — a holiday landing immediately after expiry
 * (e.g. a Thursday-expiry Friday-holiday) still rolls at that holiday's own
 * 08:00 instead of waiting for the next REAL trading day. Accepted residual
 * — see CLAUDE.md's "Frontend/backend disagree on front-month MCX contract"
 * entry. Weekends are the overwhelming common case and ARE handled exactly.
 *
 * MCX-only by design, matching the backend ("virtual root anyway will not
 * app[l]y to non-mcx" — operator). Callers for other exchanges (NFO, CDS)
 * must keep their own plain `expiry > today` compare unchanged.
 *
 * @param {string|null|undefined} expiryIso
 * @param {number} [nowMs] epoch-ms to evaluate (defaults to `Date.now()`).
 * @returns {boolean}
 */
export function isMcxFutureStillCurrent(expiryIso, nowMs = Date.now()) {
  if (!expiryIso) return false;
  // Thin wrapper over the exchange-agnostic `isPastExpiryFreezeWindow`
  // above (same date math, byte-for-byte) — this function's own value-add
  // is purely the MCX-only virtual-root-selection framing in its
  // docstring, not a separate boundary calculation.
  return !isPastExpiryFreezeWindow(expiryIso, tradingSessionDateIST(nowMs));
}

/** @param {Date|string|number} d @returns {string} e.g. "21 Jul" */
export function formatDateShort(d) {
  return new Intl.DateTimeFormat('en-IN', {
    timeZone: 'Asia/Kolkata',
    day: '2-digit', month: 'short',
  }).format(new Date(d));
}

/** @param {Date|string|number} d @param {Intl.DateTimeFormatOptions} [opts] @returns {string} */
export function formatDateIST(d, opts = {}) {
  return new Intl.DateTimeFormat('en-IN', { timeZone: 'Asia/Kolkata', ...opts }).format(new Date(d));
}

// ─── fmtTsIST — IST-pinned timestamp formatter (2026-11-29 audit fix) ──────
//
// Four call sites (admin/statements, RecordingsPanel, ReplayScrubber,
// admin/mcp) each rolled their own "format this ISO timestamp" helper
// using the BROWSER'S local timezone (bare `new Date(iso).toLocaleString()`
// / `d.getHours()` with no `timeZone` option) instead of pinning to IST
// like every sibling timestamp formatter in this app does. An operator
// viewing from outside IST (or a CI/test run whose host TZ isn't IST) saw
// a wrong clock time. Each preset below reproduces that SAME call site's
// pre-existing DISPLAY SHAPE exactly — only the timezone is corrected, not
// the format — so this is a pure bugfix, not a redesign.
//
// `hourCycle: 'h23'` (not `hour12: false`) for the 24-hour presets —
// `hour12: false` can render midnight as "24:xx" on some ICU versions;
// `hourCycle: 'h23'` is the explicit, correct way to ask for 00-23.
const _TS_PRESETS = /** @type {Record<string, Intl.DateTimeFormatOptions>} */ ({
  // admin/statements `_fmtTs` — single combined call, en-IN 12-hour
  // (am/pm), comma-separated date+time — byte-identical to the original
  // `new Date(iso).toLocaleString('en-IN', {...})` shape, just IST-pinned.
  dmhm: { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' },
  // RecordingsPanel `_fmtDate` — `dateStyle`/`timeStyle` combined call,
  // e.g. "22/07/26, 12:30 am" — same shape as the original
  // `d.toLocaleString('en-IN', { dateStyle: 'short', timeStyle: 'short' })`.
  shortDateTime: { dateStyle: 'short', timeStyle: 'short' },
  // ReplayScrubber `_fmtTs` — zero-padded 24-hour HH:MM:SS, no date part —
  // same shape as the original manual `d.getHours()/getMinutes()/getSeconds()`
  // string-building.
  hms24: { hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' },
});

/**
 * IST-pinned timestamp formatter — presets mirror each call site's
 * PRE-EXISTING display shape exactly, only correcting the timezone to
 * Asia/Kolkata (see the block comment above). Built on `formatDateIST()`.
 *
 * `'dateSpaceTime24'` is NOT a single combined Intl call — it composes two
 * separate `formatDateIST()` calls (date-only, then time-only) joined by a
 * single space with no comma, because admin/mcp's original `_fmtDate`
 * built its string that way (`formatDateShort(d) + ' ' + <24h time>`); a
 * single combined Intl call would insert a locale comma between the date
 * and time parts, changing the display.
 *
 * @param {string|number|Date|null|undefined} iso
 * @param {'dmhm'|'shortDateTime'|'hms24'|'dateSpaceTime24'} preset
 * @returns {string} '—' for null/undefined/empty/invalid input or an
 *   unrecognised preset.
 */
export function fmtTsIST(iso, preset) {
  if (iso == null || iso === '') return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  try {
    if (preset === 'dateSpaceTime24') {
      return formatDateIST(d, { day: '2-digit', month: 'short' })
        + ' ' + formatDateIST(d, { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
    }
    const opts = _TS_PRESETS[preset];
    if (!opts) return '—';
    return formatDateIST(d, opts);
  } catch {
    return '—';
  }
}
