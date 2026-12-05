/**
 * dataStoreStaleHydration.test.js — BEHAVIOURAL Vitest coverage of
 * `createDataStore`'s stale-while-revalidate cold start (2026-12 "UI goes
 * blank on tab return" fix), exercising the REAL store lifecycle rather than
 * a mirrored predicate.
 *
 * Why this file can drive the real `createDataStore` when dataStore.test.js
 * cannot: `dataStore.svelte.js` uses exactly one rune, `$state(...)`, always
 * as a plain initialiser (`let x = $state(v)`), never `$derived`/`$effect`.
 * Installing `globalThis.$state = (v) => v` before a DYNAMIC import makes
 * every `$state(v)` evaluate to `v`, so the module's own getters/setters run
 * unchanged against plain `let` bindings. Reactivity is irrelevant here —
 * the assertions are about VALUES and ORDER, which is what the operator
 * sees. (Precedent for a global shim in this harness: vitest.setup.js's
 * localStorage substitute.)
 *
 * The incident, restated as the four behaviours each surface must have:
 *   1. the old value stays VISIBLE through the whole in-flight refetch
 *      window (never nulled/emptied before the response lands);
 *   2. a staleness indicator is raised while it is stale
 *      (`meta.hydratedStale` here — PositionStrip maps it onto its
 *      existing `.ps-stale` tint);
 *   3. the fresh value REPLACES it once the fetch resolves, and the
 *      indicator clears;
 *   4. a FAILED refetch leaves the stale value in place — never collapses
 *      to empty/error-only — and keeps the indicator up.
 *
 * Five quality dimensions:
 *  1. SSOT   — the shipped createDataStore + persistentCache, no mirrors
 *  2. Perf   — deferred promises, fake clock, no real timers left running
 *  3. Stale  — pins the exact regression (expired Tier-2 → "—"/empty)
 *  4. Reuse  — one mechanism; every store built on createDataStore
 *              (positions/holdings/funds/orders/movers/sparklines…) inherits
 *              every behaviour asserted here
 *  5. UX     — asserts the `meta` fields PositionStrip / portfolioStore
 *              actually branch on (`hydratedStale` vs `degraded`)
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';

// ── $state identity shim — MUST precede the dynamic import below ─────────
globalThis.$state = (v) => v;

const { createDataStore } = await import('$lib/data/dataStore.svelte.js');
const { cachedDelete, TTL } = await import('$lib/data/persistentCache.js');

const PREFIX = 'rbq.cache.';
let _n = 0;
const freshKey = () => `test.swr.store.${++_n}`;

/** Seed an expired (or fresh) Tier-2 entry exactly as cachedWrite stores it. */
function seedLs(key, value, ageMs, ttlMs = TTL.minute) {
  localStorage.setItem(PREFIX + key, JSON.stringify({ value, refreshed_at: Date.now() - ageMs, ttl_ms: ttlMs }));
}

/** A fetcher whose resolution the test controls. */
function deferredFetcher() {
  /** @type {Array<{resolve: (v: any) => void, reject: (e: any) => void}>} */
  const calls = [];
  const fetcher = vi.fn(() => new Promise((resolve, reject) => { calls.push({ resolve, reject }); }));
  return { fetcher, calls };
}

const STALE_ROWS = [{ tradingsymbol: 'GOLD26DEC125000PE', pnl: 3_23_900 }];
const FRESH_ROWS = [{ tradingsymbol: 'GOLD26DEC125000PE', pnl: 3_30_000 }];
const T0 = new Date('2026-12-05T15:00:00Z').getTime(); // Sat 20:30 IST — fully closed

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(T0);
  localStorage.clear();
});
afterEach(() => {
  vi.runOnlyPendingTimers();
  vi.useRealTimers();
});

describe('createDataStore — cold start from an EXPIRED Tier-2 snapshot (the fix)', () => {
  it('(1)+(2) hydrates the expired snapshot as last-known-good and raises hydratedStale, not degraded', () => {
    const key = freshKey();
    seedLs(key, STALE_ROWS, 40 * 60 * 1000); // 40 min old vs 15-min TTL
    const { fetcher } = deferredFetcher();
    const store = createDataStore({ key, fetcher, ttl: TTL.minute });

    expect(store.value).toEqual(STALE_ROWS);            // NOT null → no "—"
    expect(store.lastFetch).toBe(T0 - 40 * 60 * 1000);  // real age for STALE@HH:MM
    expect(store.meta.hydratedStale).toBe(true);
    expect(store.meta.degraded).toBe(false);            // portfolioStore must still render it
    expect(store.meta.fetchFailed).toBe(false);
    expect(store.loading).toBe(false);
    expect(store.error).toBeNull();
    cachedDelete(key);
  });

  it('(1)+(2) the stale value and indicator persist through the WHOLE in-flight refetch window', async () => {
    const key = freshKey();
    seedLs(key, STALE_ROWS, 40 * 60 * 1000);
    const { fetcher, calls } = deferredFetcher();
    const store = createDataStore({ key, fetcher, ttl: TTL.minute });

    const p = store.load();                       // the tab-return / mount refetch
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(store.loading).toBe(true);
    // Mid-flight: nothing has been nulled, emptied or zeroed.
    expect(store.value).toEqual(STALE_ROWS);
    expect(store.meta.hydratedStale).toBe(true);
    expect(store.lastFetch).toBe(T0 - 40 * 60 * 1000);
    // Still mid-flight after time passes — the window has no "blank" phase.
    vi.advanceTimersByTime(10_000);
    expect(store.value).toEqual(STALE_ROWS);
    expect(store.meta.hydratedStale).toBe(true);

    calls[0].resolve(FRESH_ROWS);
    await p;
    cachedDelete(key);
  });

  it('(3) the fresh response REPLACES the stale value and clears the indicator', async () => {
    const key = freshKey();
    seedLs(key, STALE_ROWS, 40 * 60 * 1000);
    const { fetcher, calls } = deferredFetcher();
    const store = createDataStore({ key, fetcher, ttl: TTL.minute });

    const p = store.load();
    vi.advanceTimersByTime(2_000);
    calls[0].resolve(FRESH_ROWS);
    await p;

    expect(store.value).toEqual(FRESH_ROWS);
    expect(store.meta.hydratedStale).toBe(false);
    expect(store.meta.degraded).toBe(false);
    expect(store.lastFetch).toBe(T0 + 2_000);     // bumped to the landing time
    expect(store.loading).toBe(false);
    expect(store.error).toBeNull();
    cachedDelete(key);
  });

  it('(4) a FAILED refetch leaves the stale value painted, keeps the indicator, and never collapses to empty', async () => {
    const key = freshKey();
    seedLs(key, STALE_ROWS, 40 * 60 * 1000);
    const { fetcher, calls } = deferredFetcher();
    const store = createDataStore({ key, fetcher, ttl: TTL.minute });

    const p = store.load();
    calls[0].reject(new Error('502 Bad Gateway'));
    await p;

    expect(store.value).toEqual(STALE_ROWS);               // still there
    expect(store.error).toBe('502 Bad Gateway');           // surfaced, not hidden
    expect(store.meta.fetchFailed).toBe(true);
    expect(store.meta.degraded).toBe(true);                // whole-read failure
    expect(store.meta.hydratedStale).toBe(true);           // carried over — screen still shows the snapshot
    expect(store.lastFetch).toBe(T0 - 40 * 60 * 1000);     // age not falsely refreshed
    expect(store.loading).toBe(false);

    // …and a later SUCCESS still recovers cleanly.
    const p2 = store.load();
    calls[1].resolve(FRESH_ROWS);
    await p2;
    expect(store.value).toEqual(FRESH_ROWS);
    expect(store.meta.hydratedStale).toBe(false);
    expect(store.meta.fetchFailed).toBe(false);
    expect(store.error).toBeNull();
    cachedDelete(key);
  });

  it('a degraded-EMPTY response after a stale hydrate keeps the snapshot (existing keepStale guard composes)', async () => {
    const key = freshKey();
    seedLs(key, STALE_ROWS, 40 * 60 * 1000);
    const { fetcher, calls } = deferredFetcher();
    const store = createDataStore({
      key, fetcher, ttl: TTL.minute,
      parse: (r) => r?.rows ?? [],
      meta:  (r) => ({ staleAccounts: r?.stale_accounts ?? [], asOf: r?.as_of ?? null }),
    });
    const p = store.load();
    calls[0].resolve({ rows: [], stale_accounts: ['ZG####'] });
    await p;
    expect(store.value).toEqual(STALE_ROWS);
    expect(store.meta.degraded).toBe(true);      // marked stale via the backend signal now
    cachedDelete(key);
  });

  it('a genuinely EMPTY cached book ([]) hydrates too — empty is a real last-known value, not "unknown"', () => {
    const key = freshKey();
    seedLs(key, [], 40 * 60 * 1000);
    const store = createDataStore({ key, fetcher: deferredFetcher().fetcher, ttl: TTL.minute });
    expect(store.value).toEqual([]);
    expect(store.meta.hydratedStale).toBe(true);
    cachedDelete(key);
  });

  it('invalidate() (operator HARD reset) clears the hydrated snapshot and its flag', () => {
    const key = freshKey();
    seedLs(key, STALE_ROWS, 40 * 60 * 1000);
    const store = createDataStore({ key, fetcher: deferredFetcher().fetcher, ttl: TTL.minute });
    expect(store.meta.hydratedStale).toBe(true);
    store.invalidate();
    expect(store.value).toBeNull();
    expect(store.meta.hydratedStale).toBe(false);
  });
});

describe('createDataStore — unchanged cold-start paths (regression guards)', () => {
  it('a FRESH Tier-2 entry hydrates with hydratedStale:false (pre-fix behaviour, now with the flag)', () => {
    const key = freshKey();
    seedLs(key, STALE_ROWS, 60_000);
    const store = createDataStore({ key, fetcher: deferredFetcher().fetcher, ttl: TTL.minute });
    expect(store.value).toEqual(STALE_ROWS);
    expect(store.meta.hydratedStale).toBe(false);
    expect(store.lastFetch).toBe(T0 - 60_000);
    cachedDelete(key);
  });

  it('no Tier-2 entry at all → boots empty exactly as before (null value, no flags)', () => {
    const key = freshKey();
    const store = createDataStore({ key, fetcher: deferredFetcher().fetcher, ttl: TTL.minute });
    expect(store.value).toBeNull();
    expect(store.lastFetch).toBe(0);
    expect(store.meta).toEqual({ degraded: false, staleAccounts: [], asOf: null, fetchFailed: false, hydratedStale: false });
  });

  it('an entry older than the one-week stale ceiling is NOT hydrated (ancient data stays dropped)', () => {
    const key = freshKey();
    seedLs(key, STALE_ROWS, 8 * 24 * 60 * 60 * 1000);
    const store = createDataStore({ key, fetcher: deferredFetcher().fetcher, ttl: TTL.minute });
    expect(store.value).toBeNull();
    expect(store.meta.hydratedStale).toBe(false);
    expect(localStorage.getItem(PREFIX + key)).toBeNull();
  });
});

describe('createDataStore — request-generation guard still protects the tab-return refetch race', () => {
  it('a fast forced refetch racing a slower earlier one: the slower (older) response is discarded', async () => {
    const key = freshKey();
    seedLs(key, STALE_ROWS, 40 * 60 * 1000);
    const { fetcher, calls } = deferredFetcher();
    const store = createDataStore({ key, fetcher, ttl: TTL.minute });

    const slow = store.load();                     // gen 1 (e.g. mount kick)
    const fast = store.load({ force: true });      // gen 2 (visibility-regain refire)
    expect(fetcher).toHaveBeenCalledTimes(2);
    // Stale value still painted while BOTH are in flight.
    expect(store.value).toEqual(STALE_ROWS);
    expect(store.meta.hydratedStale).toBe(true);

    calls[1].resolve(FRESH_ROWS);                  // newer lands first
    await fast;
    expect(store.value).toEqual(FRESH_ROWS);
    expect(store.meta.hydratedStale).toBe(false);

    calls[0].resolve([{ tradingsymbol: 'OLDER', pnl: 1 }]); // older lands later
    await slow;
    expect(store.value).toEqual(FRESH_ROWS);       // not clobbered
    expect(store.meta.hydratedStale).toBe(false);
    expect(store.loading).toBe(false);
    cachedDelete(key);
  });
});
