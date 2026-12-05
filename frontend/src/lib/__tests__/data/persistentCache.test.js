/**
 * persistentCache.test.js — Vitest unit tests for the stale-while-
 * revalidate cold-start read added to `cachedRead` (2026-12 "UI goes
 * blank on tab return" fix).
 *
 * Incident: a deploy-triggered reload that quoteStream.js defers until the
 * tab is visible again (or a Safari background-tab eviction) cold-starts
 * every createDataStore from Tier 2. `cachedRead` dropped (and DELETED)
 * any entry past its TTL, so after an off-hours absence — when the
 * pollers deliberately skip and nothing refreshes the entry — NavStrip
 * painted "—" and the derivatives page came up empty until the first
 * fetch landed. `cachedRead(key, { allowStale: true })` now serves the
 * expired snapshot (within STALE_READ_MAX_MS) flagged `stale: true`.
 *
 * Five quality dimensions:
 *  1. SSOT   — exercises the shipped `cachedRead` / `cachedWrite` /
 *              `classifyCacheEntry` directly; no re-implementation
 *  2. Perf   — pure functions + the vitest.setup.js localStorage mock,
 *              fake clock, no timers left running
 *  3. Stale  — pins the exact regression: an expired entry must be
 *              SERVED (and kept) on the opt-in path, DROPPED on the
 *              default path, and dropped past the week ceiling
 *  4. Reuse  — the same option is what createDataStore, LogPanel,
 *              underlyingSpotStore and the derivatives cache all call
 *  5. UX     — `stale: false` on fresh hits keeps the result shape stable
 *              so every consumer can branch on one field
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import {
  cachedRead, cachedWrite, cachedDelete, classifyCacheEntry, STALE_READ_MAX_MS, TTL,
} from '$lib/data/persistentCache.js';

const PREFIX = 'rbq.cache.';
const KEY = 'test.swr.positions';

/** Write a raw localStorage entry with a chosen age, bypassing the
 *  in-memory tier — mirrors what a cold start actually reads. */
function seedLs(key, value, ageMs, ttlMs) {
  localStorage.setItem(PREFIX + key, JSON.stringify({
    value, refreshed_at: Date.now() - ageMs, ttl_ms: ttlMs,
  }));
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date('2026-12-05T10:00:00Z'));
  cachedDelete(KEY);
  localStorage.clear();
});
afterEach(() => {
  vi.runOnlyPendingTimers();
  vi.useRealTimers();
});

// ── classifyCacheEntry ───────────────────────────────────────────────────

describe('classifyCacheEntry', () => {
  const now = 1_000_000_000;
  it('fresh within its own TTL', () => {
    expect(classifyCacheEntry({ refreshed_at: now - 1000, ttl_ms: 5000 }, now)).toBe('fresh');
    expect(classifyCacheEntry({ refreshed_at: now - 5000, ttl_ms: 5000 }, now)).toBe('fresh');
  });
  it('never-expire (ttl_ms=0) is always fresh', () => {
    expect(classifyCacheEntry({ refreshed_at: 0, ttl_ms: 0 }, now)).toBe('fresh');
  });
  it('stale past TTL but within the ceiling', () => {
    expect(classifyCacheEntry({ refreshed_at: now - 5001, ttl_ms: 5000 }, now)).toBe('stale');
    expect(classifyCacheEntry({ refreshed_at: now - STALE_READ_MAX_MS, ttl_ms: 5000 }, now)).toBe('stale');
  });
  it('drop past the ceiling, malformed or missing', () => {
    expect(classifyCacheEntry({ refreshed_at: now - STALE_READ_MAX_MS - 1, ttl_ms: 5000 }, now)).toBe('drop');
    expect(classifyCacheEntry(null, now)).toBe('drop');
    expect(classifyCacheEntry(undefined, now)).toBe('drop');
    expect(classifyCacheEntry(/** @type {any} */ ('junk'), now)).toBe('drop');
  });
  it('honours a custom ceiling', () => {
    expect(classifyCacheEntry({ refreshed_at: now - 9000, ttl_ms: 5000 }, now, 10_000)).toBe('stale');
    expect(classifyCacheEntry({ refreshed_at: now - 11_000, ttl_ms: 5000 }, now, 10_000)).toBe('drop');
  });
  it('ceiling defaults to the one-week TTL (weekend / holiday-cluster closing values)', () => {
    expect(STALE_READ_MAX_MS).toBe(TTL.week);
  });
});

// ── cachedRead default path (unchanged behaviour) ────────────────────────

describe('cachedRead — default path is unchanged', () => {
  it('fresh entry is returned with stale:false', () => {
    seedLs(KEY, { rows: [1] }, 60_000, TTL.minute);
    const r = cachedRead(KEY);
    expect(r?.value).toEqual({ rows: [1] });
    expect(r?.stale).toBe(false);
  });
  it('expired entry is dropped AND deleted from localStorage (the pre-fix behaviour)', () => {
    seedLs(KEY, { rows: [1] }, TTL.minute + 1, TTL.minute);
    expect(cachedRead(KEY)).toBeNull();
    expect(localStorage.getItem(PREFIX + KEY)).toBeNull();
  });
});

// ── cachedRead stale-while-revalidate path ───────────────────────────────

describe('cachedRead — { allowStale: true } (cold-start hydration)', () => {
  it('serves an expired positions snapshot as last-known-good, flagged stale, and keeps it', () => {
    // 20 min old vs the 15-min `TTL.minute` positions/holdings/funds use —
    // the exact off-hours absence that used to blank the NavStrip.
    seedLs(KEY, { rows: [{ tradingsymbol: 'GOLD26DEC125000PE' }] }, 20 * 60 * 1000, TTL.minute);
    const r = cachedRead(KEY, { allowStale: true });
    expect(r?.stale).toBe(true);
    expect(r?.value?.rows?.[0]?.tradingsymbol).toBe('GOLD26DEC125000PE');
    // Carries the entry's OWN refreshed_at so STALE@HH:MM badges show the real age.
    expect(r?.refreshed_at).toBe(Date.now() - 20 * 60 * 1000);
    // Not deleted — a later cold start inside the ceiling can still use it.
    expect(localStorage.getItem(PREFIX + KEY)).not.toBeNull();
  });

  it('a stale localStorage hit is NOT promoted into the in-memory tier', () => {
    seedLs(KEY, { rows: [1] }, 20 * 60 * 1000, TTL.minute);
    expect(cachedRead(KEY, { allowStale: true })?.stale).toBe(true);
    // A default-path read right after must still see it as expired (and
    // drop it) — the stale read must not leak into the strict path.
    expect(cachedRead(KEY)).toBeNull();
  });

  it('a fresh hit reports stale:false on the opt-in path too', () => {
    seedLs(KEY, { rows: [1] }, 1000, TTL.minute);
    const r = cachedRead(KEY, { allowStale: true });
    expect(r?.stale).toBe(false);
    expect(r?.value).toEqual({ rows: [1] });
  });

  it('drops an entry past the week ceiling even on the opt-in path', () => {
    seedLs(KEY, { rows: [1] }, STALE_READ_MAX_MS + 1, TTL.minute);
    expect(cachedRead(KEY, { allowStale: true })).toBeNull();
    expect(localStorage.getItem(PREFIX + KEY)).toBeNull();
  });

  it('honours a caller-supplied maxStaleMs', () => {
    seedLs(KEY, { rows: [1] }, 10 * 60 * 1000, 5 * 60 * 1000);
    expect(cachedRead(KEY, { allowStale: true, maxStaleMs: 8 * 60 * 1000 })).toBeNull();
    seedLs(KEY, { rows: [1] }, 10 * 60 * 1000, 5 * 60 * 1000);
    expect(cachedRead(KEY, { allowStale: true, maxStaleMs: 12 * 60 * 1000 })?.stale).toBe(true);
  });

  it('serves an EXPIRED in-memory copy on the opt-in path (same-process cold restart)', () => {
    cachedWrite(KEY, { rows: [7] }, 5000);
    vi.runOnlyPendingTimers(); // flush the 200 ms debounced LS write
    vi.setSystemTime(Date.now() + 6000);
    const r = cachedRead(KEY, { allowStale: true });
    expect(r?.stale).toBe(true);
    expect(r?.value).toEqual({ rows: [7] });
  });

  it('a fresh cachedWrite clears the stale verdict on the next read', () => {
    seedLs(KEY, { rows: [1] }, 20 * 60 * 1000, TTL.minute);
    expect(cachedRead(KEY, { allowStale: true })?.stale).toBe(true);
    cachedWrite(KEY, { rows: [2] }, TTL.minute);
    const r = cachedRead(KEY, { allowStale: true });
    expect(r?.stale).toBe(false);
    expect(r?.value).toEqual({ rows: [2] });
  });
});
