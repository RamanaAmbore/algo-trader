/**
 * positionStripStaleHydration.test.js — wiring test for the NavStrip half of
 * the 2026-12 "UI goes blank on tab return" fix.
 *
 * PositionStrip.svelte is a Svelte component (not importable in this
 * plain-Node Vitest harness), so this is a source-scan test — the same
 * precedent underlyingSpotStore.test.js and several sibling specs use. It
 * pins the ONE wiring decision this fix made on the NavStrip: the five
 * stale-hydration flags (four book stores + the underlying-spot store) all
 * feed the EXISTING `_isStale` → `.ps-stale` amber tint + `STALE@HH:MM`
 * tooltip, rather than a new, parallel visual treatment.
 *
 * The behaviour itself — pills keep their last-known-good text while the
 * fetch is held, the tint/tooltip are present, both clear on landing, and a
 * failed refetch keeps value + tint — is asserted end-to-end in
 * e2e/swr_stale_cache_hydration_tab_return.spec.js. The store-level
 * semantics the flag reflects are asserted behaviourally in
 * dataStoreStaleHydration.test.js.
 */

import { describe, it, expect } from 'vitest';
import src from '$lib/PositionStrip.svelte?raw';

describe('PositionStrip.svelte — stale-hydration feeds the existing stale indicator (source scan)', () => {
  it('derives _anyHydratedStale from every book store AND the underlying-spot store', () => {
    const start = src.indexOf('const _anyHydratedStale = $derived(Boolean(');
    expect(start).toBeGreaterThan(-1);
    const block = src.slice(start, src.indexOf('));', start));
    for (const store of ['positionsStore', 'pulseHoldingsStore', 'holdingsStore', 'fundsStore']) {
      expect(block, `${store}.meta?.hydratedStale must feed _anyHydratedStale`).toContain(`${store}.meta?.hydratedStale`);
    }
    expect(block).toContain('underlyingSpotStore.hydratedStale');
  });

  it('_isStale ORs the hydrated flag into the pre-existing degraded/error gate — one indicator, not a new one', () => {
    expect(src).toMatch(/const _isStale = \$derived\(_anyDegraded \|\| _anyStoreError \|\| _anyHydratedStale\);/);
    // The single consumer of _isStale is unchanged: the .ps-stale strip class + STALE@ tooltip.
    expect(src).toMatch(/\(_isStale \? ' ps-stale' : ''\)/);
    expect(src).toMatch(/title=\{_isStale \? `Showing last-known-good — STALE@\$\{_staleSinceStr\}` : undefined\}/);
  });

  it('the STALE@HH:MM tooltip reads positionsStore.lastFetch — which the stale hydrate seeds with the snapshot\'s own refreshed_at', () => {
    const start = src.indexOf('const _staleSinceStr = $derived.by(() => {');
    expect(start).toBeGreaterThan(-1);
    expect(src.slice(start, start + 200)).toContain('positionsStore.lastFetch');
  });

  it('imports the underlyingSpotStore handle (not just loadUnderlyingSpots) for the spot flag', () => {
    expect(src).toMatch(/import \{ loadUnderlyingSpots, underlyingSpotStore \} from '\$lib\/data\/underlyingSpotStore\.svelte\.js';/);
  });

  it('no store value is ever nulled/emptied by the strip itself on a refetch (_load only calls .load())', () => {
    const start = src.indexOf('async function _load() {');
    const body = src.slice(start, src.indexOf('\n  }\n', start));
    expect(body).not.toMatch(/positions\s*=\s*\[\]|holdings\s*=\s*\[\]|\.invalidate\(\)|= null/);
  });
});
