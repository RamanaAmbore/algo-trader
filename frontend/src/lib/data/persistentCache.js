/**
 * persistentCache — three-tier cache that survives BOTH within-session
 * navigation AND a full page reload (which is what happens on every
 * deploy when SvelteKit hands the browser a fresh JS bundle).
 *
 * Tiers, in read-order:
 *   1. In-memory Map   — instant; survives page navigation in the same
 *                        SvelteKit session (~0 cost)
 *   2. localStorage    — JSON-serialised; survives reload + deploy +
 *                        browser close (~1-3 ms read)
 *   3. Caller fetcher  — source of truth; runs in background and
 *                        updates both tiers on success
 *
 * Use case (operator: "when I switch pages, pulse doesn't show the
 * data immediately... is it possible to cache the data on frontend?
 * the data is retained during deployment"): MarketPulse, PositionStrip,
 * and any other dense data page paint immediately from cache while a
 * background fetcher refreshes. The grid stays interactive throughout.
 *
 * Industry analog: TradingView, IBKR TWS web, Sensibull, Streak all
 * use the same pattern — module-level in-memory + localStorage for
 * watchlists / sparklines / reference data; live position state still
 * always re-fetches on mount (canonical broker truth).
 *
 * NOT for live tick / SSE state — that lives in $lib/data/quoteStream
 * and reconnects from the WebSocket every mount.
 */

/** @type {Map<string, {value: any, refreshed_at: number, ttl_ms: number}>} */
const _mem = new Map();

/** Per-key pending localStorage write timers. Cleared + replaced on each
 *  cachedWrite call so rapid successive writes coalesce into one fsync. */
/** @type {Map<string, ReturnType<typeof setTimeout>>} */
const _lsTimers = new Map();

const PREFIX = 'rbq.cache.';

/**
 * Default TTL buckets (milliseconds). Picks match how stale the data
 * can safely be before the operator would be misled:
 *
 *   week     7 d — closing-value preservation across weekends + holiday
 *                   clusters (Diwali = up to 5 trading days dark). Market
 *                   data caches (watchQuotes / movers / symbolStore disk
 *                   blob) use this so a page reload during the closed
 *                   window paints from cache instead of flashing empty.
 *                   Operator: "all stats should show closing values
 *                   after the market is closed until it reopens."
 *   day      24 h — past-N-day closes, sparkline static portion. Static
 *                   until IST midnight rollover.
 *   hour      1 h — watchlist OHLC reference. Refreshes naturally.
 *   minute   15 m — positions / holdings / funds. Aggressively refreshed
 *                   on mount; the cache is only for instant paint.
 *   short     2 m — tighter window for live-ish data when freshness
 *                   matters more than off-hours persistence.
 */
export const TTL = {
  week:    7 * 24 * 60 * 60 * 1000,
  day:        24 * 60 * 60 * 1000,
  hour:            60 * 60 * 1000,
  minute: 15 *          60 * 1000,
  short:   2 *          60 * 1000,
};

function _now() { return Date.now(); }

/** Check if a cache entry has expired. Entries with ttl_ms=0 never expire. */
function _isExpired(entry) {
  if (!entry || typeof entry !== 'object') return true;
  if (!entry.ttl_ms) return false;
  return (_now() - (entry.refreshed_at || 0)) > entry.ttl_ms;
}

/**
 * Stale-while-revalidate ceiling for `cachedRead(key, { allowStale: true })`.
 *
 * Why a stale read exists at all (2026-12 "UI goes blank on tab return"
 * fix): a cold start — a deploy-triggered reload that quoteStream.js
 * defers until the tab is visible again, a Safari background-tab
 * eviction, or a plain F5 — hydrates every createDataStore from this
 * tier. `cachedRead`'s default path drops (and DELETES) any entry past
 * its TTL, so positions/holdings/funds (`TTL.minute`, 15 min) and the
 * derivatives strategy snapshot (5 min) came back `null` whenever the
 * operator had been away longer than that — which is the common case
 * off-hours, when the pollers deliberately skip and nothing refreshes
 * the entry. Every consumer then painted "—"/0/empty until the first
 * network fetch landed. That contradicts the codebase's own SWR rule
 * (CLAUDE.md "Staleness indicator freeze rule"): show the LAST KNOWN GOOD
 * value, visibly marked stale, until fresh data arrives.
 *
 * The ceiling bounds how old "last known good" may be. `TTL.week` matches
 * the operator's standing instruction that closing values must survive a
 * weekend / holiday cluster (see the TTL table above) — anything older is
 * genuinely ancient and is still dropped exactly as before.
 */
export const STALE_READ_MAX_MS = TTL.week;

/**
 * Pure classifier behind the stale-read path — hoisted (and exported) so
 * it is unit-testable without a localStorage round-trip.
 *
 *   'fresh'  — within its own TTL (or ttl_ms=0 never-expire)
 *   'stale'  — past its TTL but within `maxStaleMs`; servable when the
 *              caller opted in via `allowStale`
 *   'drop'   — past `maxStaleMs`, malformed, or missing — never served
 *
 * @param {{refreshed_at?: number, ttl_ms?: number} | null | undefined} entry
 * @param {number} now
 * @param {number} [maxStaleMs]
 * @returns {'fresh' | 'stale' | 'drop'}
 */
export function classifyCacheEntry(entry, now, maxStaleMs = STALE_READ_MAX_MS) {
  if (!entry || typeof entry !== 'object') return 'drop';
  const age = now - (entry.refreshed_at || 0);
  if (!entry.ttl_ms || age <= entry.ttl_ms) return 'fresh';
  if (age <= maxStaleMs) return 'stale';
  return 'drop';
}

/**
 * localStorage read with parse + expiry check.
 *
 * @param {string} key
 * @param {{ allowStale?: boolean, maxStaleMs?: number }} [opts]
 * @returns {{value: any, refreshed_at: number, ttl_ms: number, stale: boolean} | null}
 */
function _readLs(key, opts) {
  if (typeof localStorage === 'undefined') return null;
  try {
    const raw = localStorage.getItem(PREFIX + key);
    if (!raw) return null;
    const entry = JSON.parse(raw);
    const cls = classifyCacheEntry(entry, _now(), opts?.maxStaleMs);
    if (cls === 'fresh') return { ...entry, stale: false };
    if (cls === 'stale' && opts?.allowStale) return { ...entry, stale: true };
    // Expired (default path) or past the stale ceiling — drop it, exactly
    // as before this option existed.
    try { localStorage.removeItem(PREFIX + key); } catch {}
    return null;
  } catch {
    return null;
  }
}

/** localStorage write — silent on quota exceeded so the page never crashes. */
function _writeLs(key, entry) {
  if (typeof localStorage === 'undefined') return;
  try {
    localStorage.setItem(PREFIX + key, JSON.stringify(entry));
  } catch (e) {
    // QuotaExceededError most likely. Skip persistence; in-memory still works.
    // No retry, no logging — operator notification would be noisier than
    // the actual problem.
  }
}

/**
 * Read from cache (memory → localStorage). Returns null when not cached
 * or expired. Promotes localStorage hits into the in-memory map so
 * subsequent reads in the same session skip the parse cost.
 *
 * `opts.allowStale` (2026-12, stale-while-revalidate cold start — see
 * STALE_READ_MAX_MS above): also return an entry that is past its own TTL
 * but within `opts.maxStaleMs` (default STALE_READ_MAX_MS), flagged
 * `stale: true`, instead of dropping it. The entry is NOT deleted and NOT
 * promoted into the in-memory tier (a later default-path read of the same
 * key must still see it as expired). Fresh hits carry `stale: false` so
 * every caller gets a stable shape. Default behaviour (no opts) is
 * byte-for-byte unchanged apart from the added `stale: false` field.
 *
 * @param {string} key
 * @param {{ allowStale?: boolean, maxStaleMs?: number }} [opts]
 * @returns {{value: any, refreshed_at: number, stale: boolean} | null}
 */
export function cachedRead(key, opts) {
  const m = _mem.get(key);
  if (m && !_isExpired(m)) return { ...m, stale: false };
  if (m) {
    _mem.delete(key);
    // Expired in-memory copy — the stale path may still serve it (it is
    // the freshest copy this process has; localStorage lags it by the
    // 200 ms debounce at most and is never newer).
    if (opts?.allowStale && classifyCacheEntry(m, _now(), opts?.maxStaleMs) === 'stale') {
      return { ...m, stale: true };
    }
  }

  const ls = _readLs(key, opts);
  if (ls) {
    if (!ls.stale) _mem.set(key, ls);
    return ls;
  }
  return null;
}

/**
 * Write to both tiers. The in-memory Map is updated synchronously
 * (instant hot path). The localStorage write is debounced by 200ms
 * per key so rapid successive writes (e.g. MarketPulse calling
 * cachedWrite 5× per cycle) coalesce into a single synchronous
 * JSON.stringify + setItem — avoiding main-thread jank on mobile
 * Safari where localStorage writes block the event loop.
 *
 * Pass ttl_ms=0 for never-expire entries (rare — most data should
 * pick from TTL above).
 *
 * @param {string} key
 * @param {any} value
 * @param {number} ttl_ms
 */
export function cachedWrite(key, value, ttl_ms = TTL.minute) {
  const entry = { value, refreshed_at: _now(), ttl_ms };
  // Synchronous in-memory update — callers read from here on the hot path.
  _mem.set(key, entry);
  // Debounced localStorage write — cancel any pending write for this key
  // and schedule a fresh one. The closure captures `entry` by reference
  // so if another write lands within 200ms, we overwrite the timer with
  // the newer entry (clearTimeout + re-schedule).
  const existing = _lsTimers.get(key);
  if (existing !== undefined) clearTimeout(existing);
  _lsTimers.set(key, setTimeout(() => {
    _writeLs(key, entry);
    _lsTimers.delete(key);
  }, 200));
}

/**
 * Delete a single key from both tiers.
 *
 * @param {string} key
 */
export function cachedDelete(key) {
  _mem.delete(key);
  // Race fix: if a debounced cachedWrite is pending for this key, the
  // timer would still fire after the delete and re-write the now-
  // cleared key with the prior value. Cancel it.
  const pending = _lsTimers.get(key);
  if (pending !== undefined) {
    clearTimeout(pending);
    _lsTimers.delete(key);
  }
  if (typeof localStorage === 'undefined') return;
  try { localStorage.removeItem(PREFIX + key); } catch {}
}

// staleStamp was spec-tested and dropped (zero callers in codebase).
// cachedDelete is kept for future use (e.g. cache invalidation on logout).
