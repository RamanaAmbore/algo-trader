/**
 * dataStore.test.js — Vitest unit tests for dataStore.svelte.js's
 * real-money "0 instead of last-known-good" guard (2026-09).
 *
 * dataStore.svelte.js uses Svelte 5 runes ($state) inside createDataStore()
 * and can't be exercised end-to-end in this harness (no svelte-compiler
 * plugin registered in vitest.config.js — see portfolioStore.test.js's
 * established local-mirror precedent). Three of the exports —
 * isEmptyValue(), extractStaleMeta(), and markFetchFailedMeta() — are
 * plain functions with NO rune usage (hoisted to module scope
 * specifically so they're directly importable/testable here); this file
 * exercises those directly, plus a pure-function mirror of the
 * degraded/empty guard predicate (_applyRaw's `dropEmpty` condition) for
 * the parts that DO depend on $state (`_value`, `keepStaleOnEmpty`,
 * `staleMeta.degraded`).
 *
 * Five quality dimensions:
 *  1. SSOT   — isEmptyValue/extractStaleMeta imported directly from the
 *              shipped source, not re-implemented
 *  2. Perf   — pure functions, no I/O, no timers
 *  3. Stale  — covers exactly the real-money bug: a backend response tagged
 *              degraded (non-empty stale_accounts) must not overwrite a
 *              populated store with an empty array; a genuinely empty +
 *              non-degraded response must still be allowed to zero out
 *  4. Reuse  — mirrors the "dropEmpty" predicate that both _fetch() and
 *              ingest() (via _applyRaw) share in the real store
 *  5. UX     — asserts store.meta shape drives PositionStrip's degraded
 *              vs confirmed-empty branch (see extractStaleMeta doc)
 */

import { describe, it, expect } from 'vitest';
import { isEmptyValue, extractStaleMeta, markFetchFailedMeta, resolveTier2Hydration } from '$lib/data/dataStore.svelte.js';

// ── isEmptyValue ─────────────────────────────────────────────────────────

describe('isEmptyValue', () => {
  it('treats null/undefined as empty', () => {
    expect(isEmptyValue(null)).toBe(true);
    expect(isEmptyValue(undefined)).toBe(true);
  });

  it('treats an empty array as empty', () => {
    expect(isEmptyValue([])).toBe(true);
  });

  it('treats a non-empty array as NOT empty', () => {
    expect(isEmptyValue([{ tradingsymbol: 'NIFTY25JANFUT' }])).toBe(false);
  });

  it('treats an empty plain object as empty', () => {
    expect(isEmptyValue({})).toBe(true);
  });

  it('treats a non-empty plain object as NOT empty', () => {
    expect(isEmptyValue({ NIFTY: [1, 2, 3] })).toBe(false);
  });

  it('treats primitives (0, false, "") as NOT empty', () => {
    // Only null/undefined/[]/{} are "empty" in this sense — a scalar 0 is
    // a legitimate value, not an absence of data.
    expect(isEmptyValue(0)).toBe(false);
    expect(isEmptyValue(false)).toBe(false);
    expect(isEmptyValue('')).toBe(false);
  });
});

// ── extractStaleMeta ─────────────────────────────────────────────────────

describe('extractStaleMeta', () => {
  it('returns degraded=false when no metaFn is supplied (default, non-book stores)', () => {
    const meta = extractStaleMeta({ rows: [], stale_accounts: ['ZG0790'] }, undefined);
    expect(meta).toEqual({ degraded: false, staleAccounts: [], asOf: null, fetchFailed: false, hydratedStale: false });
  });

  it('returns degraded=false when metaFn reports an empty stale_accounts list', () => {
    const metaFn = (r) => ({ staleAccounts: r?.stale_accounts ?? [], asOf: r?.as_of ?? null });
    const meta = extractStaleMeta({ rows: [{ x: 1 }], stale_accounts: [], as_of: null }, metaFn);
    expect(meta.degraded).toBe(false);
    expect(meta.staleAccounts).toEqual([]);
  });

  it('returns degraded=true when metaFn reports a non-empty stale_accounts list', () => {
    const metaFn = (r) => ({ staleAccounts: r?.stale_accounts ?? [], asOf: r?.as_of ?? null });
    const meta = extractStaleMeta(
      { rows: [], stale_accounts: ['ZG0790'], as_of: null },
      metaFn
    );
    expect(meta.degraded).toBe(true);
    expect(meta.staleAccounts).toEqual(['ZG0790']);
  });

  it('carries through as_of when present (persisted off-hours snapshot)', () => {
    const metaFn = (r) => ({ staleAccounts: r?.stale_accounts ?? [], asOf: r?.as_of ?? null });
    const meta = extractStaleMeta(
      { rows: [], stale_accounts: [], as_of: '2026-09-25T02:30:00+00:00' },
      metaFn
    );
    expect(meta.asOf).toBe('2026-09-25T02:30:00+00:00');
    expect(meta.degraded).toBe(false);
  });

  it('defensively defaults staleAccounts to [] when metaFn returns a non-array', () => {
    // Deliberately malformed return shape (staleAccounts as a string, not
    // an array) to exercise extractStaleMeta's defensive Array.isArray(...)
    // guard at runtime — cast via `any` so TS doesn't flag the intentional
    // mismatch (a real-world malformed backend response wouldn't be typed
    // correctly either — that's exactly the runtime case being guarded).
    const metaFn = /** @type {any} */ (() => ({ staleAccounts: 'not-an-array', asOf: null }));
    const meta = extractStaleMeta({}, metaFn);
    expect(meta.staleAccounts).toEqual([]);
    expect(meta.degraded).toBe(false);
  });

  it('defensively handles metaFn returning null/undefined', () => {
    const metaFn = () => null;
    const meta = extractStaleMeta({}, metaFn);
    expect(meta).toEqual({ degraded: false, staleAccounts: [], asOf: null, fetchFailed: false, hydratedStale: false });
  });

  it('always sets fetchFailed=false — only markFetchFailedMeta sets it true', () => {
    const metaFn = (r) => ({ staleAccounts: r?.stale_accounts ?? [], asOf: null });
    const meta = extractStaleMeta({ stale_accounts: ['ZG0790'] }, metaFn);
    expect(meta.fetchFailed).toBe(false);
  });
});

// ── markFetchFailedMeta ──────────────────────────────────────────────────
//
// 2026-09 error-path gap fix: _fetch()'s catch handler used to leave
// `_meta` untouched, so `meta.degraded` could stay `false` (whatever the
// LAST SUCCESSFUL fetch reported) even while a fetch was actively
// throwing. markFetchFailedMeta is the pure merge helper the catch
// handler now calls — see dataStore.svelte.js's doc comment for why a
// thrown exception must flip `degraded` unconditionally (not attributable
// to specific accounts the way a partial stale_accounts substitution is).

describe('markFetchFailedMeta', () => {
  it('flips degraded=true even when the previous meta was healthy', () => {
    const prev = { degraded: false, staleAccounts: [], asOf: null, fetchFailed: false };
    const next = markFetchFailedMeta(prev);
    expect(next.degraded).toBe(true);
  });

  it('sets fetchFailed=true to distinguish a whole-read failure from a partial substitution', () => {
    const prev = { degraded: false, staleAccounts: [], asOf: null, fetchFailed: false };
    const next = markFetchFailedMeta(prev);
    expect(next.fetchFailed).toBe(true);
  });

  it('preserves the previous staleAccounts/asOf — does not fabricate account attribution', () => {
    const prev = { degraded: true, staleAccounts: ['ZG0790'], asOf: '2026-09-25T02:30:00+00:00', fetchFailed: false };
    const next = markFetchFailedMeta(prev);
    expect(next.staleAccounts).toEqual(['ZG0790']);
    expect(next.asOf).toBe('2026-09-25T02:30:00+00:00');
  });

  it('defensively handles a null/undefined previous meta (first-ever fetch throws)', () => {
    expect(markFetchFailedMeta(null)).toEqual({
      degraded: true, staleAccounts: [], asOf: null, fetchFailed: true, hydratedStale: false,
    });
    expect(markFetchFailedMeta(undefined)).toEqual({
      degraded: true, staleAccounts: [], asOf: null, fetchFailed: true, hydratedStale: false,
    });
  });
});

// ── _applyRaw's dropEmpty predicate (pure-function mirror) ────────────────
//
// Mirrors the exact condition inside dataStore.svelte.js's _applyRaw:
//   const dropEmpty = (keepStaleOnEmpty || staleMeta.degraded)
//     && _isEmpty(next) && _value != null && !_isEmpty(_value);
// Local mirror (not the rune-bearing real function) per the file-header
// note — see portfolioStore.test.js for the established precedent.

function computeDropEmpty({ keepStaleOnEmpty, degraded, next, prevValue }) {
  return Boolean(
    (keepStaleOnEmpty || degraded)
    && isEmptyValue(next)
    && prevValue != null
    && !isEmptyValue(prevValue)
  );
}

describe('_applyRaw dropEmpty guard — real-money "0 instead of last-known-good" fix', () => {
  const NON_EMPTY_POS = [{ tradingsymbol: 'NIFTY25JANFUT', pnl: 1250 }];

  it('drops an empty+degraded response when a populated prior value exists (the core fix)', () => {
    const drop = computeDropEmpty({
      keepStaleOnEmpty: false, // positions/holdings/funds do NOT set this blanket flag
      degraded: true,          // backend tagged stale_accounts non-empty
      next: [],
      prevValue: NON_EMPTY_POS,
    });
    expect(drop).toBe(true);
  });

  it('does NOT drop a genuinely empty, non-degraded response (confirmed empty book)', () => {
    // e.g. operator closed everything, or the 08:00 daily rollover — a
    // real 0 must be allowed through, per the plan's explicit warning
    // against a blanket keepStaleOnEmpty.
    const drop = computeDropEmpty({
      keepStaleOnEmpty: false,
      degraded: false,
      next: [],
      prevValue: NON_EMPTY_POS,
    });
    expect(drop).toBe(false);
  });

  it('does NOT drop when there is no prior value to fall back to (cold start)', () => {
    const drop = computeDropEmpty({
      keepStaleOnEmpty: false,
      degraded: true,
      next: [],
      prevValue: null,
    });
    expect(drop).toBe(false);
  });

  it('does NOT drop when the fresh response is non-empty, even if degraded (partial substitution)', () => {
    // R1 case: some accounts substituted, others healthy — the response
    // itself carries real rows; the store still writes it through (meta
    // flags it degraded for the UI badge, but the value updates).
    const drop = computeDropEmpty({
      keepStaleOnEmpty: false,
      degraded: true,
      next: [{ tradingsymbol: 'BANKNIFTY25JANFUT', pnl: -400 }],
      prevValue: NON_EMPTY_POS,
    });
    expect(drop).toBe(false);
  });

  it('keepStaleOnEmpty alone (non-degraded) still drops an empty response — existing movers/sparklines behaviour preserved', () => {
    const drop = computeDropEmpty({
      keepStaleOnEmpty: true,
      degraded: false,
      next: [],
      prevValue: [{ tradingsymbol: 'NIFTY' }],
    });
    expect(drop).toBe(true);
  });
});

// ── _fetch() request-generation guard — pure-function mirror ───────────────
// Same rationale as computeDropEmpty above: _fetch() lives inside
// createDataStore() and reads/writes $state, so it can't be driven
// end-to-end here. This mirrors its exact generation-comparison decision
// (2026-09-28 audit fix, "createDataStore missing request-generation
// guard") — a load() call with DIFFERENT args than the current in-flight
// one starts a fresh fetch without cancelling the old one; the older
// fetch resolving AFTER a newer one must be discarded, not applied, and
// must not clear the in-flight bookkeeping out from under the still-
// pending newer request.

/**
 * Mirrors _fetch()'s two generation checks: whether a response landing
 * for `myGen` should be applied to store state, and whether it should
 * clear _inflight/_inflightArgsKey, given whatever `_generation` is when
 * the response actually resolves.
 */
function shouldApplyFetchResult(myGen, generationAtResolution) {
  return myGen === generationAtResolution;
}

describe('_fetch() request-generation guard — out-of-order response race', () => {
  it('an older request resolving after a newer one is discarded, not applied', () => {
    // load(argsA) starts → gen becomes 1. Before it resolves, load(argsB)
    // starts → gen becomes 2. argsA's slower response lands while gen=2.
    const genAtStart_A = 1;
    const genAtResolution_whenB_alreadyStarted = 2;
    expect(shouldApplyFetchResult(genAtStart_A, genAtResolution_whenB_alreadyStarted)).toBe(false);
  });

  it('the newer request is applied when it resolves (even if the older one is still pending)', () => {
    const genAtStart_B = 2;
    const genAtResolution_B = 2; // nothing newer started since B began
    expect(shouldApplyFetchResult(genAtStart_B, genAtResolution_B)).toBe(true);
  });

  it('a single, non-raced request is always applied', () => {
    expect(shouldApplyFetchResult(1, 1)).toBe(true);
  });

  it('three interleaved requests: only the LAST one to resolve while still current wins', () => {
    // Model the full sequence: gen 1, 2, 3 start (in that order); they
    // resolve out of order 2, 1, 3. Only gen 3's resolution should apply
    // — by the time gens 1 and 2 resolve, gen is already 3.
    let currentGen = 0;
    const gen1 = ++currentGen; // load(A)
    const gen2 = ++currentGen; // load(B) — A still pending
    const gen3 = ++currentGen; // load(C) — A, B still pending
    // Resolution order: B, A, C.
    expect(shouldApplyFetchResult(gen2, currentGen)).toBe(false); // B stale
    expect(shouldApplyFetchResult(gen1, currentGen)).toBe(false); // A stale
    expect(shouldApplyFetchResult(gen3, currentGen)).toBe(true);  // C current
  });
});

// ── resolveTier2Hydration — cold-start stale-while-revalidate (2026-12) ──
//
// Incident: a deploy-reload deferred to tab-return (quoteStream.js's
// `version` handler) or a Safari background-tab eviction cold-started
// every createDataStore from Tier 2; `cachedRead` dropped any entry past
// its TTL, so after an off-hours absence the NavStrip painted "—" and the
// derivatives page came up empty until the first fetch landed.
// `_initFromCache` now reads `cachedRead(key, { allowStale: true })` and
// maps it through this pure helper.

describe('resolveTier2Hydration — cold-start hydration from Tier 2', () => {
  it('returns null when nothing is cached (store boots empty, exactly as before)', () => {
    expect(resolveTier2Hydration(null)).toBeNull();
    expect(resolveTier2Hydration(undefined)).toBeNull();
    expect(resolveTier2Hydration({ value: null, refreshed_at: 1, stale: false })).toBeNull();
    expect(resolveTier2Hydration({ value: undefined, refreshed_at: 1, stale: false })).toBeNull();
  });

  it('a fresh entry hydrates value + its own refreshed_at, not flagged stale', () => {
    const r = resolveTier2Hydration({ value: [{ pnl: 12 }], refreshed_at: 1_700_000_000_000, stale: false });
    expect(r).toEqual({ value: [{ pnl: 12 }], last: 1_700_000_000_000, hydratedStale: false });
  });

  it('an EXPIRED entry is still served as last-known-good, flagged hydratedStale (the fix)', () => {
    const r = resolveTier2Hydration({ value: [{ pnl: 12 }], refreshed_at: 1_700_000_000_000, stale: true });
    expect(r?.value).toEqual([{ pnl: 12 }]);
    // `last` is the snapshot's OWN timestamp so STALE@HH:MM shows the real age.
    expect(r?.last).toBe(1_700_000_000_000);
    expect(r?.hydratedStale).toBe(true);
  });

  it('a genuinely empty cached book ([]) still hydrates — empty is a real last-known value', () => {
    const r = resolveTier2Hydration({ value: [], refreshed_at: 5, stale: true });
    expect(r?.value).toEqual([]);
    expect(r?.hydratedStale).toBe(true);
  });

  it('missing refreshed_at falls back to 0 (never "now")', () => {
    expect(resolveTier2Hydration({ value: [1] })?.last).toBe(0);
  });
});

describe('meta.hydratedStale lifecycle across the meta helpers', () => {
  it('extractStaleMeta always reports hydratedStale:false — a landed response replaces the snapshot', () => {
    expect(extractStaleMeta({ rows: [] }, () => ({ staleAccounts: [], asOf: null })).hydratedStale).toBe(false);
    expect(extractStaleMeta({ rows: [] }, () => ({ staleAccounts: ['ZG####'], asOf: null })).hydratedStale).toBe(false);
    expect(extractStaleMeta({}, undefined).hydratedStale).toBe(false);
  });

  it('markFetchFailedMeta carries hydratedStale over — a failed fetch landed nothing, so the screen still shows the snapshot', () => {
    const prev = { degraded: false, staleAccounts: [], asOf: null, fetchFailed: false, hydratedStale: true };
    expect(markFetchFailedMeta(prev).hydratedStale).toBe(true);
    expect(markFetchFailedMeta({ ...prev, hydratedStale: false }).hydratedStale).toBe(false);
    expect(markFetchFailedMeta(null).hydratedStale).toBe(false);
    expect(markFetchFailedMeta(undefined).hydratedStale).toBe(false);
  });

  it('hydratedStale is NOT the same signal as degraded — a hydrated snapshot must still render (portfolioStore hides degraded slices)', () => {
    // resolveTier2Hydration never produces a `degraded` verdict; the two
    // flags are independent by design (see its doc comment).
    const r = resolveTier2Hydration({ value: [{ pnl: 1 }], refreshed_at: 1, stale: true });
    expect(r).not.toHaveProperty('degraded');
    expect(r?.hydratedStale).toBe(true);
  });
});
