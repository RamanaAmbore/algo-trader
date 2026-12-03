/**
 * derivativesMath.test.js — Vitest tests for annotateOptionCandidates and
 * related helpers in derivativesMath.js.
 *
 * Five quality dimensions:
 *  1. SSOT  — exercises the same module path used by +page.svelte
 *  2. Perf  — all synchronous; no I/O
 *  3. Stale — guards against regressions in the qty=0 / expFilter guard
 *  4. Reuse — same helpers used by the derivatives expiry-close analysis
 *  5. UX    — zero-qty (closed) positions must not appear in expiry bands
 */

import { describe, it, expect } from 'vitest';
import { annotateOptionCandidates, computeExpiryBands, rollupByUnderlying, perRootReduce, buildStrategyMatcher, interpAt, legPnlDisplay, legPnlTotal, isFOSymbol, equityLinearLeg, curveBasisEqValue, isDraftLegIncluded, legPnlPct, legCaptPct, legIsClosed, legDisplayQty } from '$lib/data/derivativesMath.js';
import { legExtrinsicDisplay } from '$lib/data/expiryPnl.js';

// ─────────────────────────────────────────────────────────────────────────────
// Minimal fixture helpers
// ─────────────────────────────────────────────────────────────────────────────

/** Build a minimal instrument record for a CE/PE option. */
function makeInst(optType, strike, underlying, expiry = '2026-08-28') {
  return { t: optType, k: strike, u: underlying, x: expiry };
}

/** Build a minimal candidate row. */
function makeCand(sym, qty, extra = {}) {
  return { symbol: sym, qty, account: 'ZG0790', source: 'live', ...extra };
}

const SPOT_800 = 800;
const MCX_EMPTY = new Set();

// ─────────────────────────────────────────────────────────────────────────────
// annotateOptionCandidates — qty=0 guard
// ─────────────────────────────────────────────────────────────────────────────

describe('annotateOptionCandidates — qty=0 guard', () => {
  it('skips qty=0 rows when expFilter is empty', () => {
    const getInstrument = (sym) =>
      sym === 'NIFTY26AUG800CE' ? makeInst('CE', 800, 'NIFTY') : null;
    const candidates = [makeCand('NIFTY26AUG800CE', 0)];
    const result = annotateOptionCandidates({
      candidates,
      spot: SPOT_800,
      expFilter: [],
      mcxUnderlyings: MCX_EMPTY,
      legAnalytics: {},
      getInstrument,
    });
    expect(result).toHaveLength(0);
  });

  it('skips qty=0 rows even when expFilter is non-empty (regression: Bug 2)', () => {
    // Before the fix, `qty === 0 && !expFilter.length` would pass qty=0 rows
    // through when expFilter was set (e.g. ['2026-08-28']).
    const getInstrument = (sym) =>
      sym === 'NIFTY26AUG800CE' ? makeInst('CE', 800, 'NIFTY') : null;
    const candidates = [makeCand('NIFTY26AUG800CE', 0)];
    const result = annotateOptionCandidates({
      candidates,
      spot: SPOT_800,
      expFilter: ['2026-08-28'],
      mcxUnderlyings: MCX_EMPTY,
      legAnalytics: {},
      getInstrument,
    });
    expect(result).toHaveLength(0);
  });

  it('includes non-zero qty rows when expFilter is non-empty', () => {
    const getInstrument = (sym) =>
      sym === 'NIFTY26AUG800CE' ? makeInst('CE', 800, 'NIFTY') : null;
    const candidates = [makeCand('NIFTY26AUG800CE', 50)];
    const result = annotateOptionCandidates({
      candidates,
      spot: SPOT_800,
      expFilter: ['2026-08-28'],
      mcxUnderlyings: MCX_EMPTY,
      legAnalytics: {},
      getInstrument,
    });
    expect(result).toHaveLength(1);
    expect(result[0]._qty).toBe(50);
  });

  it('includes non-zero qty rows when expFilter is empty', () => {
    const getInstrument = (sym) =>
      sym === 'NIFTY26AUG800PE' ? makeInst('PE', 800, 'NIFTY') : null;
    const candidates = [makeCand('NIFTY26AUG800PE', -50)];
    const result = annotateOptionCandidates({
      candidates,
      spot: SPOT_800,
      expFilter: [],
      mcxUnderlyings: MCX_EMPTY,
      legAnalytics: {},
      getInstrument,
    });
    expect(result).toHaveLength(1);
    expect(result[0]._qty).toBe(-50);
  });

  it('skips draft-source rows regardless of qty', () => {
    const getInstrument = (sym) =>
      sym === 'NIFTY26AUG800CE' ? makeInst('CE', 800, 'NIFTY') : null;
    const candidates = [makeCand('NIFTY26AUG800CE', 50, { source: 'draft' })];
    const result = annotateOptionCandidates({
      candidates,
      spot: SPOT_800,
      expFilter: ['2026-08-28'],
      mcxUnderlyings: MCX_EMPTY,
      legAnalytics: {},
      getInstrument,
    });
    expect(result).toHaveLength(0);
  });

  it('falls back to decomposeSymbol (not dropped) when getInstrument returns null '
     + 'but the symbol still parses as an option — 2026-09 Exp-close-tab fix, '
     + 'sibling to buildCandidatePositions\' isUnresolvable handling: an expired '
     + 'contract Kite has already purged from its instruments dump must still '
     + 'surface here (previously silently dropped — the operator-reported '
     + '"goldm symbol legs has data, but not exp close" bug)', () => {
    const candidates = [makeCand('UNKNOWN24AUG800CE', 50)];
    const result = annotateOptionCandidates({
      candidates,
      spot: SPOT_800,
      expFilter: ['2026-08-28'],
      mcxUnderlyings: MCX_EMPTY,
      legAnalytics: {},
      getInstrument: () => null,
    });
    expect(result).toHaveLength(1);
    expect(result[0]._optType).toBe('CE');
    expect(result[0]._strike).toBe(800);
    expect(result[0]._underlying).toBe('UNKNOWN');
    expect(result[0]._isITM).toBe(true);
    expect(result[0]._spotUnavailable).toBe(true);
    expect(result[0]._expiredFrozen).toBe(true);
  });

  it('still skips a row that is genuinely unparseable (not F&O-shaped at all) '
     + 'even when getInstrument returns null', () => {
    const candidates = [makeCand('RELIANCE', 50)];
    const result = annotateOptionCandidates({
      candidates,
      spot: SPOT_800,
      expFilter: [],
      mcxUnderlyings: MCX_EMPTY,
      legAnalytics: {},
      getInstrument: () => null,
    });
    expect(result).toHaveLength(0);
  });

  it('correctly mixes zero and non-zero qty rows — only non-zero passes', () => {
    const getInstrument = (sym) => {
      if (sym === 'NIFTY26AUG800CE') return makeInst('CE', 800, 'NIFTY');
      if (sym === 'NIFTY26AUG750PE') return makeInst('PE', 750, 'NIFTY');
      return null;
    };
    const candidates = [
      makeCand('NIFTY26AUG800CE', 0),   // closed — should be skipped
      makeCand('NIFTY26AUG750PE', -50), // open short — should pass
    ];
    const result = annotateOptionCandidates({
      candidates,
      spot: SPOT_800,
      expFilter: ['2026-08-28'],
      mcxUnderlyings: MCX_EMPTY,
      legAnalytics: {},
      getInstrument,
    });
    expect(result).toHaveLength(1);
    expect(result[0].symbol).toBe('NIFTY26AUG750PE');
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// annotateOptionCandidates / computeExpiryBands — spot-unavailable guard
// (2026-09, Commit 4). Without this guard, a naive `candSpot < strike`
// comparison against a fabricated 0 spot classifies EVERY PE as ITM (0 is
// always less than a positive strike) — a dangerous false positive, since
// ITM drives the "close before expiry" action band (real broker-settlement
// risk messaging shown to the operator).
// ─────────────────────────────────────────────────────────────────────────────

describe('annotateOptionCandidates — spot-unavailable guard', () => {
  it('a PE with an unresolvable spot (resolver returns 0) is NEVER classified ITM', () => {
    const getInstrument = (sym) =>
      sym === 'NIFTY26AUG800PE' ? makeInst('PE', 800, 'NIFTY') : null;
    const candidates = [makeCand('NIFTY26AUG800PE', 50)];
    const result = annotateOptionCandidates({
      candidates,
      spot: () => 0, // unresolvable
      expFilter: [],
      mcxUnderlyings: MCX_EMPTY,
      legAnalytics: {},
      getInstrument,
    });
    expect(result).toHaveLength(1);
    expect(result[0]._isITM).toBe(false);
    expect(result[0]._spotUnavailable).toBe(true);
    expect(result[0]._otmDist).toBeNull();
  });

  it('a CE with an unresolvable spot (resolver returns NaN) is also never ITM', () => {
    const getInstrument = (sym) =>
      sym === 'NIFTY26AUG800CE' ? makeInst('CE', 800, 'NIFTY') : null;
    const candidates = [makeCand('NIFTY26AUG800CE', 50)];
    const result = annotateOptionCandidates({
      candidates,
      spot: () => NaN,
      expFilter: [],
      mcxUnderlyings: MCX_EMPTY,
      legAnalytics: {},
      getInstrument,
    });
    expect(result[0]._isITM).toBe(false);
    expect(result[0]._spotUnavailable).toBe(true);
  });

  it('a resolvable spot (unaffected by the guard) still classifies ITM/OTM normally', () => {
    const getInstrument = (sym) =>
      sym === 'NIFTY26AUG800PE' ? makeInst('PE', 800, 'NIFTY') : null;
    const candidates = [makeCand('NIFTY26AUG800PE', 50)];
    const result = annotateOptionCandidates({
      candidates,
      spot: SPOT_800, // 800 == strike, PE ITM requires spot < strike, so OTM here
      expFilter: [],
      mcxUnderlyings: MCX_EMPTY,
      legAnalytics: {},
      getInstrument,
    });
    expect(result[0]._spotUnavailable).toBe(false);
    expect(result[0]._otmDist).not.toBeNull();
  });
});

describe('computeExpiryBands — spot-unavailable rows land in the existing "otm" band with a "Spot unavailable" reason, never a new band value', () => {
  it('equity: a spot-unavailable row is banded "otm" (not "close"), reason "Spot unavailable"', () => {
    const getInstrument = (sym) =>
      sym === 'RELIANCE26AUG2500PE' ? makeInst('PE', 2500, 'RELIANCE') : null;
    const candidates = [makeCand('RELIANCE26AUG2500PE', 10)];
    const annotated = annotateOptionCandidates({
      candidates,
      spot: () => 0,
      expFilter: [],
      mcxUnderlyings: MCX_EMPTY,
      legAnalytics: {},
      getInstrument,
    });
    const bands = computeExpiryBands({ annotated });
    expect(bands.equity).toHaveLength(1);
    expect(bands.equity[0]._band).toBe('otm');
    expect(bands.equity[0]._reason).toBe('Spot unavailable');
  });

  it('commodity: a spot-unavailable row is banded "otm", never entering the ITM netting/close path', () => {
    const getInstrument = (sym) =>
      sym === 'CRUDEOIL26OCT5800PE' ? makeInst('PE', 5800, 'CRUDEOIL') : null;
    const candidates = [makeCand('CRUDEOIL26OCT5800PE', 1)];
    const annotated = annotateOptionCandidates({
      candidates,
      spot: () => 0,
      expFilter: [],
      mcxUnderlyings: new Set(['CRUDEOIL']),
      legAnalytics: {},
      getInstrument,
    });
    const bands = computeExpiryBands({ annotated });
    expect(bands.commodity).toHaveLength(1);
    expect(bands.commodity[0]._band).toBe('otm');
    expect(bands.commodity[0]._reason).toBe('Spot unavailable');
  });

  it('a normally-resolvable OTM row keeps the numeric "OTM by ₹X" reason, unaffected by the guard', () => {
    const getInstrument = (sym) =>
      sym === 'NIFTY26AUG800PE' ? makeInst('PE', 800, 'NIFTY') : null;
    const candidates = [makeCand('NIFTY26AUG800PE', 50)];
    const annotated = annotateOptionCandidates({
      candidates,
      spot: SPOT_800,
      expFilter: [],
      mcxUnderlyings: MCX_EMPTY,
      legAnalytics: {},
      getInstrument,
    });
    const bands = computeExpiryBands({ annotated });
    expect(bands.equity[0]._reason).toMatch(/^OTM by ₹/);
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// annotateOptionCandidates / computeExpiryBands — expired-and-cache-purged
// contract still surfaces in the "Exp close" tab (2026-09 fix). Real
// production shape: GOLDM26SEP155000PE (account ZJ6294) — the contract's
// own expiry has passed and Kite's daily instruments dump no longer lists
// it (getInstrument returns null), but the backend's expiry-day-final
// freeze (backend/api/algo/expiry_freeze.py, commit 4fa0d711) keeps the
// daily_book row — and therefore the Legs tab's candidatePositions row —
// alive. Before this fix, `annotateOptionCandidates`'s `if (!inst) continue`
// silently dropped the SAME row from the "Exp close" tab specifically —
// the operator's exact report: "goldm symbol legs has data, but not exp
// close".
// ─────────────────────────────────────────────────────────────────────────────

describe('annotateOptionCandidates / computeExpiryBands — expired-and-cache-purged contract surfaces in Exp-close tab', () => {
  it('a GOLDM leg with no instrument-cache entry lands in the commodity "close" band, not dropped', () => {
    const candidates = [makeCand('GOLDM26SEP155000PE', -100, { account: 'ZJ6294' })];
    const annotated = annotateOptionCandidates({
      candidates,
      spot: () => 0,   // front-month spot would be economically unrelated anyway
      expFilter: [],
      mcxUnderlyings: new Set(['GOLDM']),
      legAnalytics: {},
      getInstrument: () => null,  // Kite has purged the expired contract
    });
    expect(annotated).toHaveLength(1);
    expect(annotated[0]._expiredFrozen).toBe(true);
    expect(annotated[0]._segment).toBe('commodity');

    const bands = computeExpiryBands({ annotated });
    expect(bands.equity).toHaveLength(0);
    expect(bands.commodity).toHaveLength(1);
    expect(bands.commodity[0]._band).toBe('close');
    expect(bands.commodity[0]._reason).toBe('Expired — frozen at last settlement');
  });

  it('an expired equity/NFO-shaped leg lands in the equity "close" band with the frozen reason', () => {
    const candidates = [makeCand('NIFTY24AUG20000CE', 50)];
    const annotated = annotateOptionCandidates({
      candidates,
      spot: () => 0,
      expFilter: [],
      mcxUnderlyings: MCX_EMPTY,
      legAnalytics: {},
      getInstrument: () => null,
    });
    const bands = computeExpiryBands({ annotated });
    expect(bands.equity).toHaveLength(1);
    expect(bands.equity[0]._band).toBe('close');
    expect(bands.equity[0]._reason).toBe('Expired — frozen at last settlement');
  });

  it('a resolvable (live) row is completely unaffected — no _expiredFrozen tag, normal ITM math runs', () => {
    const getInstrument = (sym) =>
      sym === 'NIFTY26AUG800CE' ? makeInst('CE', 800, 'NIFTY') : null;
    const candidates = [makeCand('NIFTY26AUG800CE', 50)];
    const annotated = annotateOptionCandidates({
      candidates,
      spot: SPOT_800 + 100,
      expFilter: [],
      mcxUnderlyings: MCX_EMPTY,
      legAnalytics: {},
      getInstrument,
    });
    expect(annotated[0]._expiredFrozen).toBeUndefined();
    expect(annotated[0]._isITM).toBe(true);
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// rollupByUnderlying — holdingsDayPnlByKey param
// ─────────────────────────────────────────────────────────────────────────────

describe('rollupByUnderlying — holdingsDayPnlByKey param', () => {
  /**
   * Build a minimal position row for rollupByUnderlying input.
   * Symbols should be F&O (futures/options) with format UNDERLYING+EXPIRY+TYPE.
   * @param {string} sym  F&O symbol (e.g., 'NIFTY25SEPFUT', 'TCS25SEPFUT')
   * @param {number} qty
   * @param {Partial<any>} extra
   * @returns {any}
   */
  function makePos(sym, qty, extra = {}) {
    return {
      symbol: sym,
      tradingsymbol: sym,
      quantity: qty,
      pnl: 500,
      source: 'live',
      account: 'ACC1',
      ...extra,
    };
  }

  /**
   * Build a minimal holding row for rollupByUnderlying input.
   * @param {string} sym
   * @param {number} qty
   * @param {Partial<any>} extra
   * @returns {any}
   */
  function makeHold(sym, qty, extra = {}) {
    return {
      symbol: sym,
      tradingsymbol: sym,
      quantity: qty,
      opening_quantity: qty,
      pnl: 1000,
      day_change_val: 100,
      account: 'ACC1',
      ...extra,
    };
  }

  /**
   * Mock baseDayPnlForPosition that just returns a day_pnl from the position.
   * @param {any} p
   * @returns {number}
   */
  function mockBaseDayPnlForPosition(p) {
    return Number(p.day_change_val ?? p.day_pnl ?? 0);
  }

  it('uses holdingsDayPnlByKey[sym] when present, overrides day_change_val', () => {
    // Holdings row with day_change_val: 100, but holdingsDayPnlByKey['TCS']: 250
    // Expected: day_with in rollup uses 250 (from override), not 100.
    const holdings = [makeHold('TCS', 100, { day_change_val: 100 })];
    const positions = [makePos('TCS25SEPFUT', 50)]; // TCS future to satisfy legs_without > 0 for TCS root
    const result = rollupByUnderlying({
      positions,
      holdings,
      wantedSource: 'live',
      matchAccount: () => true,
      matchStrategy: () => true,
      filterQ: '',
      decomposeSymbol: (sym) => {
        const m = /^([A-Z&]+?)\d+/.exec(sym);
        return { root: m ? m[1] : sym };
      },
      targetsForProxy: (sym) => [],
      getOptionUnderlyingLot: (root) => (root === 'TCS' ? 1 : 0),
      baseDayPnlForPosition: mockBaseDayPnlForPosition,
      holdingsDayPnlByKey: { TCS: 250 }, // Override 100 with 250
    });

    const tcsGroup = result.find((g) => g.underlying === 'TCS');
    expect(tcsGroup).toBeDefined();
    expect(tcsGroup.day_with).toBe(250);
    expect(tcsGroup.day_with).not.toBe(100);
  });

  it('falls back to day_change_val when holdingsDayPnlByKey missing the symbol', () => {
    // Holdings row with day_change_val: 200. holdingsDayPnlByKey: {} (empty)
    // Expected: day_with uses 200 (fallback).
    const holdings = [makeHold('INFY', 50, { day_change_val: 200 })];
    const positions = [makePos('INFY25SEPFUT', 50)]; // INFY future
    const result = rollupByUnderlying({
      positions,
      holdings,
      wantedSource: 'live',
      matchAccount: () => true,
      matchStrategy: () => true,
      filterQ: '',
      decomposeSymbol: (sym) => {
        const m = /^([A-Z&]+?)\d+/.exec(sym);
        return { root: m ? m[1] : sym };
      },
      targetsForProxy: (sym) => [],
      getOptionUnderlyingLot: (root) => (root === 'INFY' ? 1 : 0),
      baseDayPnlForPosition: mockBaseDayPnlForPosition,
      holdingsDayPnlByKey: {}, // Empty map — fallback to day_change_val
    });

    const infyGroup = result.find((g) => g.underlying === 'INFY');
    expect(infyGroup).toBeDefined();
    expect(infyGroup.day_with).toBe(200);
  });

  it('defaults to empty holdingsDayPnlByKey when param is omitted', () => {
    // Same as above, but param is not passed — should still use day_change_val.
    const holdings = [makeHold('RELIANCE', 75, { day_change_val: 300 })];
    const positions = [makePos('RELIANCE25SEPFUT', 50)];
    const result = rollupByUnderlying({
      positions,
      holdings,
      wantedSource: 'live',
      matchAccount: () => true,
      matchStrategy: () => true,
      filterQ: '',
      decomposeSymbol: (sym) => {
        const m = /^([A-Z&]+?)\d+/.exec(sym);
        return { root: m ? m[1] : sym };
      },
      targetsForProxy: (sym) => [],
      getOptionUnderlyingLot: (root) => (root === 'RELIANCE' ? 1 : 0),
      baseDayPnlForPosition: mockBaseDayPnlForPosition,
      // holdingsDayPnlByKey is omitted
    });

    const relianceGroup = result.find((g) => g.underlying === 'RELIANCE');
    expect(relianceGroup).toBeDefined();
    expect(relianceGroup.day_with).toBe(300);
  });

  it('holdingsDayPnlByKey = 0 for a symbol: uses 0, not day_change_val', () => {
    // Holdings row with day_change_val: 500, but holdingsDayPnlByKey['HCLTECH']: 0
    // Nullish coalescing: 0 ?? 500 → 0 (0 is not null/undefined)
    // Expected: day_with uses 0.
    const holdings = [makeHold('HCLTECH', 60, { day_change_val: 500 })];
    const positions = [makePos('HCLTECH25SEPFUT', 50)];
    const result = rollupByUnderlying({
      positions,
      holdings,
      wantedSource: 'live',
      matchAccount: () => true,
      matchStrategy: () => true,
      filterQ: '',
      decomposeSymbol: (sym) => {
        const m = /^([A-Z&]+?)\d+/.exec(sym);
        return { root: m ? m[1] : sym };
      },
      targetsForProxy: (sym) => [],
      getOptionUnderlyingLot: (root) => (root === 'HCLTECH' ? 1 : 0),
      baseDayPnlForPosition: mockBaseDayPnlForPosition,
      holdingsDayPnlByKey: { HCLTECH: 0 }, // Override with 0
    });

    const hlcGroup = result.find((g) => g.underlying === 'HCLTECH');
    expect(hlcGroup).toBeDefined();
    expect(hlcGroup.day_with).toBe(0);
    expect(hlcGroup.day_with).not.toBe(500);
  });

  it('multiple holdings with mixed override/fallback', () => {
    // TCS gets override (250), INFY gets fallback (200), RELIANCE gets fallback (300).
    const holdings = [
      makeHold('TCS', 100, { day_change_val: 100 }),
      makeHold('INFY', 50, { day_change_val: 200 }),
      makeHold('RELIANCE', 75, { day_change_val: 300 }),
    ];
    const positions = [
      makePos('TCS25SEPFUT', 50),
      makePos('INFY25SEPFUT', 50),
      makePos('RELIANCE25SEPFUT', 50),
    ];
    const result = rollupByUnderlying({
      positions,
      holdings,
      wantedSource: 'live',
      matchAccount: () => true,
      matchStrategy: () => true,
      filterQ: '',
      decomposeSymbol: (sym) => {
        const m = /^([A-Z&]+?)\d+/.exec(sym);
        return { root: m ? m[1] : sym };
      },
      targetsForProxy: (sym) => [],
      getOptionUnderlyingLot: (root) => {
        if (root === 'TCS') return 1;
        if (root === 'INFY') return 1;
        if (root === 'RELIANCE') return 1;
        return 0;
      },
      baseDayPnlForPosition: mockBaseDayPnlForPosition,
      holdingsDayPnlByKey: { TCS: 250 }, // Only TCS overridden
    });

    const tcsGroup = result.find((g) => g.underlying === 'TCS');
    const infyGroup = result.find((g) => g.underlying === 'INFY');
    const relianceGroup = result.find((g) => g.underlying === 'RELIANCE');

    expect(tcsGroup.day_with).toBe(250);
    expect(infyGroup.day_with).toBe(200);
    expect(relianceGroup.day_with).toBe(300);
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// rollupByUnderlying — 3E fix (2026-10-23): equity-in-F&O-position
// misclassification via the bare /(CE|PE)$/ regex. isFOSymbol was
// introduced specifically to fix this class of bug elsewhere (the TOTAL
// row via _accumulateFnOTotal) — this proves the same gate is now applied
// here too.
// ─────────────────────────────────────────────────────────────────────────────

describe('rollupByUnderlying — equity position ending in CE/PE is never misclassified as F&O (3E fix)', () => {
  function makePos(sym, qty, extra = {}) {
    return { symbol: sym, tradingsymbol: sym, quantity: qty, pnl: 500, source: 'live', account: 'ACC1', ...extra };
  }
  const identityDecompose = (sym) => ({ root: sym });

  it('THE BUG THIS FIXES: an equity intraday position in RELIANCE (ends in "CE") does not create a spurious underlying group', () => {
    const positions = [makePos('RELIANCE', 10)];
    const result = rollupByUnderlying({
      positions,
      holdings: [],
      wantedSource: 'live',
      matchAccount: () => true,
      matchStrategy: () => true,
      filterQ: '',
      decomposeSymbol: identityDecompose,
      targetsForProxy: () => [],
      getOptionUnderlyingLot: () => 0,
      baseDayPnlForPosition: () => 0,
    });
    expect(result.find((g) => g.underlying === 'RELIANCE')).toBeUndefined();
  });

  it('a genuine F&O position (TCS future) still produces a group', () => {
    const positions = [makePos('TCS25SEPFUT', 50)];
    const result = rollupByUnderlying({
      positions,
      holdings: [],
      wantedSource: 'live',
      matchAccount: () => true,
      matchStrategy: () => true,
      filterQ: '',
      decomposeSymbol: (sym) => {
        const m = /^([A-Z&]+?)\d+/.exec(sym);
        return { root: m ? m[1] : sym };
      },
      targetsForProxy: () => [],
      getOptionUnderlyingLot: () => 0,
      baseDayPnlForPosition: () => 0,
    });
    expect(result.find((g) => g.underlying === 'TCS')).toBeDefined();
  });

  it('BAJFINANCE (also ends in "CE") does not create a spurious underlying group', () => {
    const positions = [makePos('BAJFINANCE', 5)];
    const result = rollupByUnderlying({
      positions,
      holdings: [],
      wantedSource: 'live',
      matchAccount: () => true,
      matchStrategy: () => true,
      filterQ: '',
      decomposeSymbol: identityDecompose,
      targetsForProxy: () => [],
      getOptionUnderlyingLot: () => 0,
      baseDayPnlForPosition: () => 0,
    });
    expect(result.find((g) => g.underlying === 'BAJFINANCE')).toBeUndefined();
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// perRootReduce — item-2 fix (round 4): per-row accessor, no double-counting
// across accounts holding the same symbol. Confirmed worked example:
// CRUDEOIL CE held in ACCT_A and ACCT_B, real per-account extrinsic −3,000
// each (real cross-account total −6,000, per-account share −3,000).
// ─────────────────────────────────────────────────────────────────────────────

describe('perRootReduce — Extrinsic, multi-account same-symbol (item-2 fix)', () => {
  // strike 6000, pollAnchor (underlying poll-time spot) 6100 → intrinsic 100.
  // ltp (option's own poll price) 130, qty 100 per account → extrinsic
  // (intrinsic - ltp) * qty = (100 - 130) * 100 = -3000 per row.
  const rowFor = (account) => ({
    symbol: 'CRUDEOIL6000CE', account, source: 'live',
    qty: 100, avg_cost: 125, ltp: 130, underlying_ltp: 6100,
  });
  const positions = [rowFor('ACCT_A'), rowFor('ACCT_B')];

  const reduceParams = (matchAccount) => ({
    positions,
    wantedSource: /** @type {'live'} */ ('live'),
    matchAccount,
    matchStrategy: () => true,
    decomposeSymbol: () => ({ root: 'CRUDEOIL' }),
    getSpot: () => 0, // unused — legExtrinsicDisplay reads c.underlying_ltp, not the getSpot-resolved value
    accessor: (c) => legExtrinsicDisplay(c, Number(c?.underlying_ltp) || 0),
  });

  it('sums real per-account contributions across both accounts: -3000 + -3000 = -6000 (NOT -12000)', () => {
    const out = perRootReduce(reduceParams(() => true));
    expect(out.CRUDEOIL).toBe(-6000);
  });

  it('filtered to ACCT_A alone: shows that account\'s own share (-3000), not the whole-book cross-account sum', () => {
    const out = perRootReduce(reduceParams((a) => a === 'ACCT_A'));
    expect(out.CRUDEOIL).toBe(-3000);
  });

  it('round-trip against the pre-fix bug: an accessor that returns a value ALREADY pre-summed across every account (simulating positionsDerivedStore.get(sym).extrinsic, keyed by symbol only) double-counts when perRootReduce walks per-account rows', () => {
    // This reproduces the exact round-3 defect: positionsDerivedStore's
    // byKey/byRoot maps are pre-summed across every account for a given
    // symbol — indexing that pre-summed value from INSIDE a per-account
    // row walk adds the same total once per account row touched.
    const preSummedCrossAccountTotal = -6000; // what the store would report for this symbol
    const oldBuggyAccessor = () => preSummedCrossAccountTotal;
    const out = perRootReduce({ ...reduceParams(() => true), accessor: oldBuggyAccessor });
    // Confirms the bug: sums to -12000 (2x the real -6000) when the
    // accessor doesn't compute per-row — proving this suite WOULD have
    // caught the round-3 regression had it existed at the time.
    expect(out.CRUDEOIL).toBe(-12000);
    expect(out.CRUDEOIL).not.toBe(-6000);
  });

  it('strategy filter (buildStrategyMatcher): excludes a symbol not in the strategy\'s open legs, matching the Exp P&L filter basis (item-3)', () => {
    const matchStrategy = buildStrategyMatcher('strat-1', new Set(['CRUDEOIL6000CE']));
    const outIncluded = perRootReduce({ ...reduceParams(() => true), matchStrategy });
    expect(outIncluded.CRUDEOIL).toBe(-6000);

    const matchStrategyExcluding = buildStrategyMatcher('strat-1', new Set(['CRUDEOIL6500PE']));
    const outExcluded = perRootReduce({ ...reduceParams(() => true), matchStrategy: matchStrategyExcluding });
    expect(outExcluded.CRUDEOIL).toBeUndefined();
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// perRootReduce — 3E fix (2026-10-23): same equity-misclassification bug as
// rollupByUnderlying above, via the bare /(CE|PE)$/ regex.
// ─────────────────────────────────────────────────────────────────────────────

describe('perRootReduce — equity position ending in CE/PE is never misclassified as F&O (3E fix)', () => {
  it('THE BUG THIS FIXES: RELIANCE (ends in "CE") contributes nothing to the output map', () => {
    const positions = [{ symbol: 'RELIANCE', account: 'A', source: 'live', qty: 10, avg_cost: 100, ltp: 110 }];
    const out = perRootReduce({
      positions,
      wantedSource: 'live',
      matchAccount: () => true,
      matchStrategy: () => true,
      decomposeSymbol: (sym) => ({ root: sym }),
      getSpot: () => 0,
      accessor: () => 1, // would contribute 1 if (wrongly) included
    });
    expect(out.RELIANCE).toBeUndefined();
    expect(Object.keys(out)).toHaveLength(0);
  });

  it('a genuine option position (CRUDEOIL6000CE) still contributes', () => {
    const positions = [{ symbol: 'CRUDEOIL6000CE', account: 'A', source: 'live', qty: 100, avg_cost: 125, ltp: 130, underlying_ltp: 6100 }];
    const out = perRootReduce({
      positions,
      wantedSource: 'live',
      matchAccount: () => true,
      matchStrategy: () => true,
      decomposeSymbol: () => ({ root: 'CRUDEOIL' }),
      getSpot: () => 0,
      accessor: () => 1,
    });
    expect(out.CRUDEOIL).toBe(1);
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// interpAt — payoff-curve linear interpolation (C4 fix)
// ─────────────────────────────────────────────────────────────────────────────
describe('interpAt', () => {
  const grid = [
    { spot: 100, today_value: -500, expiry_value: -1000 },
    { spot: 110, today_value: 0,    expiry_value: 0 },
    { spot: 120, today_value: 500,  expiry_value: 1000 },
  ];

  it('interpolates linearly between two bracketing grid points (not nearest-point snap)', () => {
    // Nearest-point would snap 105 -> either 100 or 110 exactly; interpolation
    // must land exactly halfway: (-500 + 0) / 2 = -250.
    expect(interpAt(grid, 105, 'today_value')).toBe(-250);
    expect(interpAt(grid, 105, 'expiry_value')).toBe(-500);
  });

  it('returns the exact grid value when x lands exactly on a grid point', () => {
    expect(interpAt(grid, 110, 'today_value')).toBe(0);
    expect(interpAt(grid, 120, 'expiry_value')).toBe(1000);
  });

  it('clamps to the nearest edge value rather than extrapolating out-of-range', () => {
    expect(interpAt(grid, 50, 'today_value')).toBe(-500);
    expect(interpAt(grid, 500, 'today_value')).toBe(500);
  });

  it('returns null when either bracketing point has a null value (client stub today_value before BS pricing lands)', () => {
    const stubGrid = [
      { spot: 100, today_value: null, expiry_value: -1000 },
      { spot: 110, today_value: null, expiry_value: 0 },
    ];
    expect(interpAt(stubGrid, 105, 'today_value')).toBeNull();
    expect(interpAt(stubGrid, 105, 'expiry_value')).toBe(-500);
  });

  it('returns null for an empty array or a non-finite x', () => {
    expect(interpAt([], 100, 'today_value')).toBeNull();
    expect(interpAt(grid, null, 'today_value')).toBeNull();
    expect(interpAt(grid, NaN, 'today_value')).toBeNull();
  });

  it('handles a single-point array without dividing by zero', () => {
    expect(interpAt([{ spot: 100, today_value: 42, expiry_value: 7 }], 100, 'today_value')).toBe(42);
    expect(interpAt([{ spot: 100, today_value: 42, expiry_value: 7 }], 999, 'today_value')).toBe(42);
  });

  it('matches nearest-point behaviour exactly ON a grid point (regression guard vs the old snap logic)', () => {
    // At x==grid[i].spot exactly, both interpolation and nearest-point agree —
    // this is the case that masked C4's bug for NSE before the C2 live-tick fix
    // (payoffSpot used to equal a grid point exactly).
    for (const p of grid) {
      expect(interpAt(grid, p.spot, 'today_value')).toBe(p.today_value);
    }
  });
});

// ============================================================================
// legPnlDisplay / legPnlTotal — Legs-grid per-row lifetime P&L cell + TOTAL
// (2026-09 fix, Commit 3, REVISED after an advisor review caught a second
// bug in the first attempt).
//
// CandidateLegRow.svelte's old `pnl` $derived preferred
// positionsDerivedStore.get(c.symbol).pnl (summed across EVERY account
// holding that symbol AND across a closed/open split's two rows) whenever
// available — a per-row cell reading a cross-account/cross-split aggregate
// diverges from the Legs TOTAL row, which sums row-own `c.pnl` directly.
//
// The FIRST fix attempt over-corrected: it made the CELL always compute a
// live-price formula, which ticks on every price update while the TOTAL
// still sums the poll-time `c.pnl` field — the two would diverge on every
// tick. The revised fix: non-residual rows read `c.pnl` directly (matching
// the TOTAL by construction); ONLY `_residualQty`-carrying rows (Expiry-tab
// MCX netting-pass synthetic rows) keep the original live-formula-first
// behavior, since those never had a reliable standalone `pnl` to prefer.
// ============================================================================

describe('legPnlDisplay — non-residual rows read c.pnl directly (agrees with legPnlTotal by construction)', () => {
  it('two accounts holding the SAME symbol: each row reads its OWN c.pnl (already the correct per-row/per-account value from splitClosedReopened), never a shared cross-account aggregate', () => {
    // Two rows for the same symbol, different accounts — each carries its
    // OWN distinct `pnl` (as produced by buildCandidatePositions/
    // splitClosedReopened, already per-row/per-account correct). The old
    // store-first behavior would have both rows read the SAME
    // summed-across-accounts value instead; the fix must keep them distinct.
    const rowA = { pnl: 100 };
    const rowB = { pnl: 250 };
    const pnlA = legPnlDisplay(rowA, /* ltp */ 110, /* cost */ 100, /* displayQty */ 10);
    const pnlB = legPnlDisplay(rowB, /* ltp */ 110, /* cost */ 100, /* displayQty */ 25);
    expect(pnlA).toBe(100);
    expect(pnlB).toBe(250);
    expect(pnlA).not.toBe(pnlB);
    expect(pnlA + pnlB).toBe(legPnlTotal([rowA, rowB]));
  });

  it('closed/open split rows for the same symbol: each split piece reads its own pnl (post-split, already correctly sized), matching legPnlTotal', () => {
    const closedRow = { pnl: 500 };
    const openRow   = { pnl: 200 };
    const closedPnl = legPnlDisplay(closedRow, null, null, 0);
    const openPnl   = legPnlDisplay(openRow, 130, 100, 5);
    expect(closedPnl).toBe(500);
    expect(openPnl).toBe(200); // reads c.pnl directly — the live formula is NOT used for non-residual rows
    expect(closedPnl + openPnl).toBe(legPnlTotal([closedRow, openRow]));
  });

  it('non-residual row: c.pnl wins even when ltp/cost/displayQty would produce a DIFFERENT live-formula number', () => {
    // Deliberately mismatched inputs to prove the live formula is NOT taken
    // for a non-residual row, even when it's fully computable.
    const c = { pnl: 42, realised: 999 };
    expect(legPnlDisplay(c, 110, 100, 10)).toBe(42);
  });

  it('falls back to the live-price formula only when c.pnl is null/absent (non-residual row with no pnl field at all)', () => {
    const c = { realised: 20 };
    expect(legPnlDisplay(c, 110, 100, 10)).toBe(120); // (110-100)*10 + 20
  });

  it('returns null when c.pnl is absent AND the live-price formula is unusable (ltp/cost null)', () => {
    expect(legPnlDisplay({}, null, null, 0)).toBeNull();
  });
});

describe('legPnlDisplay — residual rows (Expiry-tab MCX netting pass) keep the ORIGINAL live-formula-first behavior, unchanged', () => {
  it('uses (ltp - cost) * displayQty + realised even when c.pnl is present, for a residual row', () => {
    const c = { pnl: 999, realised: 20 }; // pnl deliberately wrong/stale — must be ignored for residual rows
    expect(legPnlDisplay(c, 110, 100, 10, false, /* isResidual */ true)).toBe(120); // (10*10) + 20
  });

  it('falls back to c.pnl when ltp is a synthesised avg_cost fallback price (no real market price yet)', () => {
    const c = { pnl: 42, realised: 20 };
    expect(legPnlDisplay(c, 100, 100, 10, /* ltpFromFallback */ true, /* isResidual */ true)).toBe(42);
  });

  it('falls back to c.pnl when ltp or cost is null', () => {
    expect(legPnlDisplay({ pnl: 42 }, null, 100, 10, false, true)).toBe(42);
    expect(legPnlDisplay({ pnl: 42 }, 100, null, 10, false, true)).toBe(42);
  });

  it('returns null when neither the live-price formula nor c.pnl is usable', () => {
    expect(legPnlDisplay({}, null, null, 0, false, true)).toBeNull();
  });
});

describe('legPnlTotal', () => {
  it('sums row-own c.pnl across rows, treating missing pnl as 0', () => {
    expect(legPnlTotal([{ pnl: 100 }, { pnl: 250 }, {}])).toBe(350);
  });

  it('matches Σ(legPnlDisplay(row)) for a mixed set of non-residual rows — the cell and TOTAL agree by construction', () => {
    const rows = [
      { pnl: 100 },
      { pnl: -50 },
      { pnl: 0 },
    ];
    const sumOfCells = rows.reduce((s, r) => s + legPnlDisplay(r, null, null, 0), 0);
    expect(sumOfCells).toBe(legPnlTotal(rows));
  });

  it('returns 0 for an empty array', () => {
    expect(legPnlTotal([])).toBe(0);
  });
});

// ============================================================================
// isFOSymbol — single shared F&O classification predicate (Commit 7, 2026-09).
// Exchange-independent (unlike portfolioStore's old `exchange ∈ {NFO,MCX,
// CDS,BFO}` gate) so a Groww-sourced row whose adapter passes `exchange`
// through unchanged can't be excluded while the page's own gate includes it.
// ============================================================================

describe('isFOSymbol', () => {
  it('matches monthly and weekly option symbols (digit immediately before CE/PE)', () => {
    expect(isFOSymbol('NIFTY25SEP24000CE')).toBe(true);
    expect(isFOSymbol('NIFTY2592324000PE')).toBe(true);
    expect(isFOSymbol('SENSEX2591281000CE')).toBe(true);
  });

  it('matches futures (YY+3-letter-month tail immediately before FUT)', () => {
    expect(isFOSymbol('GOLDM24SEPFUT')).toBe(true);
    expect(isFOSymbol('CRUDEOIL25OCTFUT')).toBe(true);
    expect(isFOSymbol('NIFTY25SEPFUT')).toBe(true);
  });

  it('rejects "ACE" — a real NSE equity that matched the old bare /(CE|PE|FUT)$/ suffix regex', () => {
    expect(isFOSymbol('ACE')).toBe(false);
  });

  it('rejects other plain equity symbols', () => {
    expect(isFOSymbol('RELIANCE')).toBe(false);
    expect(isFOSymbol('TCS')).toBe(false);
    expect(isFOSymbol('IDFCFIRSTB')).toBe(false);
  });

  it('rejects null/undefined/empty input', () => {
    expect(isFOSymbol(null)).toBe(false);
    expect(isFOSymbol(undefined)).toBe(false);
    expect(isFOSymbol('')).toBe(false);
  });

  it('is case-insensitive', () => {
    expect(isFOSymbol('niftym24sepfut')).toBe(true);
    expect(isFOSymbol('nifty25sep24000ce')).toBe(true);
  });
});

// ============================================================================
// equityLinearLeg — proxy-hedge basis-consistency fix (2026-09, deferred out
// of Commit 4, landed alongside Commit 5). The old code baked effQty/effCost
// at a FIXED strategy.spot regardless of which spot the caller ultimately
// valued the leg at (liveSpot for the Legs TOTAL, payoffSpot for the chart)
// — mixing the anchor price with a different valuation spot on contango MCX
// roots. The fix: `targetSpot` must be the SAME spot the caller values at.
// ============================================================================

describe('equityLinearLeg', () => {
  const getProxyRow = () => ({ beta: 1.5 });

  it('proxy leg: (targetSpot − cost) × qty is INDEPENDENT of targetSpot\'s actual value when the caller values at the SAME targetSpot (basis-consistency property)', () => {
    const eq = { symbol: 'GOLDBEES', proxy_for: 'GOLDM', qty: 500, avg_cost: 60, ltp: 124.43 };
    const beta = 1.5;
    const expected = beta * 500 * 124.43 - 500 * 60; // β·MV − investment

    for (const targetSpot of [150736, 148000, 160000]) {
      const leg = equityLinearLeg(eq, targetSpot, getProxyRow);
      expect(leg).not.toBeNull();
      const valuedAtSameSpot = (targetSpot - leg.cost) * leg.qty;
      expect(valuedAtSameSpot).toBeCloseTo(expected, 4);
    }
  });

  it('regression: valuing at a DIFFERENT spot than the one effQty/effCost were scaled at produces the WRONG (basis-mismatched) number — this is the bug the fix closes', () => {
    const eq = { symbol: 'GOLDBEES', proxy_for: 'GOLDM', qty: 500, avg_cost: 60, ltp: 124.43 };
    const scaledAt = 150736; // e.g. strategy.spot (anchor future)
    const valuedAt = 160000; // e.g. liveSpot (front-month) on a contango root — deliberately different
    const leg = equityLinearLeg(eq, scaledAt, getProxyRow);
    const mismatchedValue = (valuedAt - leg.cost) * leg.qty;
    const correctValue = equityLinearLeg(eq, valuedAt, getProxyRow);
    const correctValuedAtOwnSpot = (valuedAt - correctValue.cost) * correctValue.qty;
    expect(mismatchedValue).not.toBeCloseTo(correctValuedAtOwnSpot, 0);
  });

  it('beta defaults to 1.0 when the proxy table has no row for this pair', () => {
    const eq = { symbol: 'GOLDBEES', proxy_for: 'GOLDM', qty: 500, avg_cost: 60, ltp: 124.43 };
    const leg = equityLinearLeg(eq, 150736, () => null);
    const expectedQty = (1.0 * 500 * 124.43) / 150736;
    expect(leg.qty).toBeCloseTo(expectedQty, 6);
  });

  it('non-proxy equity leg passes through at its own raw (qty, cost) — targetSpot irrelevant', () => {
    const eq = { symbol: 'RELIANCE', qty: 10, avg_cost: 2500 };
    const leg = equityLinearLeg(eq, 0, getProxyRow); // targetSpot=0 would fail a proxy leg, but this isn't one
    expect(leg).toEqual({ qty: 10, cost: 2500 });
  });

  it('returns null when cost is unusable', () => {
    expect(equityLinearLeg({ qty: 10 }, 100, getProxyRow)).toBeNull();
  });

  it('returns null when qty is zero (both qty and opening_qty)', () => {
    expect(equityLinearLeg({ qty: 0, opening_qty: 0, avg_cost: 100 }, 100, getProxyRow)).toBeNull();
  });

  it('proxy leg returns null when proxyLtp or targetSpot is unusable (cold start)', () => {
    const eq = { symbol: 'GOLDBEES', proxy_for: 'GOLDM', qty: 500, avg_cost: 60, ltp: 0 };
    expect(equityLinearLeg(eq, 150736, getProxyRow)).toBeNull();
    const eq2 = { symbol: 'GOLDBEES', proxy_for: 'GOLDM', qty: 500, avg_cost: 60, ltp: 124.43 };
    expect(equityLinearLeg(eq2, 0, getProxyRow)).toBeNull();
  });

  it('opening_qty fallback when qty is absent (sold-today display quantity)', () => {
    const eq = { symbol: 'RELIANCE', opening_qty: 10, avg_cost: 2500 };
    const leg = equityLinearLeg(eq, 0, getProxyRow);
    expect(leg).toEqual({ qty: 10, cost: 2500 });
  });
});

// ============================================================================
// curveBasisEqValue — D4(b) post-ship audit fix (C1 invariant: "chart
// marker position = chart number"). The on-chart Exp P&L readout for a
// proxy/equity leg must use the SAME (S0-scaled, payoffSpot-valued) basis
// _mergedPayoff's own curve uses, not re-derive a spot-independent value
// scaled and valued both at payoffSpot.
// ============================================================================

describe('curveBasisEqValue', () => {
  const getProxyRow = () => ({ beta: 1.5 });
  const eq = { symbol: 'GOLDBEES', proxy_for: 'GOLDM', qty: 500, avg_cost: 60, ltp: 124.43 };

  it('equals the _mergedPayoff curve formula at payoffSpot in a contango case: (payoffSpot − leg.cost) × leg.qty, where leg is scaled at S0 (strategy.spot)', () => {
    const S0 = 150736;        // strategy.spot — the curve's own anchor basis
    const payoffSpot = 160000; // deliberately different (contango root)
    const result = curveBasisEqValue(eq, S0, payoffSpot, getProxyRow);

    // Reproduce _mergedPayoff's OWN formula exactly, independently:
    // leg = equityLinearLeg(eq, S0, getProxyRow); add = (pt.spot − leg.cost) × leg.qty at pt.spot=payoffSpot.
    const leg = equityLinearLeg(eq, S0, getProxyRow);
    const curveFormula = (payoffSpot - leg.cost) * leg.qty;
    expect(result).toBeCloseTo(curveFormula, 6);
  });

  it('is NOT equal to the spot-independent value (equityLinearLeg scaled AND valued at payoffSpot) when S0 and payoffSpot diverge — this is the gap D4(b) closes', () => {
    const S0 = 150736;
    const payoffSpot = 160000;
    const result = curveBasisEqValue(eq, S0, payoffSpot, getProxyRow);

    const spotIndependentLeg = equityLinearLeg(eq, payoffSpot, getProxyRow);
    const spotIndependentValue = (payoffSpot - spotIndependentLeg.cost) * spotIndependentLeg.qty;
    expect(result).not.toBeCloseTo(spotIndependentValue, 0);
  });

  it('when S0 === payoffSpot (no divergence), the curve-basis value and the spot-independent value coincide', () => {
    const spot = 150736;
    const curveBasis = curveBasisEqValue(eq, spot, spot, getProxyRow);
    const leg = equityLinearLeg(eq, spot, getProxyRow);
    const spotIndependent = (spot - leg.cost) * leg.qty;
    expect(curveBasis).toBeCloseTo(spotIndependent, 6);
  });

  it('returns null when valueSpot is null (no payoff spot resolved yet)', () => {
    expect(curveBasisEqValue(eq, 150736, null, getProxyRow)).toBeNull();
  });

  it('returns null when the leg itself is unusable at curveSpot (e.g. curveSpot <= 0, cold start)', () => {
    expect(curveBasisEqValue(eq, 0, 160000, getProxyRow)).toBeNull();
  });
});

// ============================================================================
// isDraftLegIncluded — derivatives page's per-underlying payoff draft
// toggle (2026-10 round 2). Pure gate extracted from the page's own
// `_isLegEnabled` so the draft-map branch has a unit-testable surface
// independent of the page-local checkbox/eq-memory state.
// ============================================================================

describe('isDraftLegIncluded', () => {
  it('a non-draft leg is always included, regardless of the map', () => {
    const map = new Map([['NIFTY', false]]);
    expect(isDraftLegIncluded({ source: 'live' }, map, 'NIFTY')).toBe(true);
    expect(isDraftLegIncluded({ source: 'sim' },  map, 'NIFTY')).toBe(true);
    expect(isDraftLegIncluded({},                 map, 'NIFTY')).toBe(true);
  });

  it('a draft leg defaults to included when the underlying has no map entry (missing key = ON)', () => {
    const map = new Map();
    expect(isDraftLegIncluded({ source: 'draft' }, map, 'NIFTY')).toBe(true);
  });

  it('a draft leg is excluded once its underlying is explicitly toggled OFF', () => {
    const map = new Map([['NIFTY', false]]);
    expect(isDraftLegIncluded({ source: 'draft' }, map, 'NIFTY')).toBe(false);
  });

  it('the toggle is scoped per-underlying — a draft leg on a DIFFERENT underlying is unaffected', () => {
    const map = new Map([['NIFTY', false]]);
    expect(isDraftLegIncluded({ source: 'draft' }, map, 'CRUDEOIL')).toBe(true);
  });

  it('a draft leg is included again once the key is removed (toggle back ON deletes, not sets true)', () => {
    const map = new Map([['NIFTY', false]]);
    map.delete('NIFTY');
    expect(isDraftLegIncluded({ source: 'draft' }, map, 'NIFTY')).toBe(true);
  });

  it('works with a map-like object exposing only .get (e.g. SvelteMap) — never calls .delete/.set', () => {
    const fakeMap = { get: (k) => (k === 'NIFTY' ? false : undefined) };
    expect(isDraftLegIncluded({ source: 'draft' }, fakeMap, 'NIFTY')).toBe(false);
    expect(isDraftLegIncluded({ source: 'draft' }, fakeMap, 'CRUDEOIL')).toBe(true);
  });

  it('tolerates a null/undefined map (never throws) and defaults to included', () => {
    expect(isDraftLegIncluded({ source: 'draft' }, null, 'NIFTY')).toBe(true);
    expect(isDraftLegIncluded({ source: 'draft' }, undefined, 'NIFTY')).toBe(true);
  });
});

describe('legPnlPct — P&L as a % of cost basis (|avg × qty|), same ratio Pulse computes', () => {
  it('computes pnl / |cost * qty| * 100 for a simple long position', () => {
    expect(legPnlPct(500, 200, 50)).toBeCloseTo(5, 6); // 500 / 10000 * 100
  });

  it('uses the ABSOLUTE value of cost * qty, so a short position (negative qty) still yields a positive-scale % for a positive pnl', () => {
    expect(legPnlPct(500, 200, -50)).toBeCloseTo(5, 6);
  });

  it('returns null when pnl is null/undefined', () => {
    expect(legPnlPct(null, 200, 50)).toBeNull();
    expect(legPnlPct(undefined, 200, 50)).toBeNull();
  });

  it('returns null when cost is null/undefined', () => {
    expect(legPnlPct(500, null, 50)).toBeNull();
  });

  it('returns null when displayQty is null/undefined', () => {
    expect(legPnlPct(500, 200, null)).toBeNull();
  });

  it('returns null (never Infinity/NaN) when cost basis is exactly 0', () => {
    expect(legPnlPct(500, 0, 50)).toBeNull();
    expect(legPnlPct(500, 200, 0)).toBeNull();
  });

  it('returns null when pnl is not a finite number', () => {
    expect(legPnlPct(NaN, 200, 50)).toBeNull();
    expect(legPnlPct(Infinity, 200, 50)).toBeNull();
  });

  it('handles a losing position (negative pnl) correctly', () => {
    expect(legPnlPct(-300, 200, 50)).toBeCloseTo(-3, 6); // -300 / 10000 * 100
  });
});

describe('legCaptPct — lifetime P&L as a % of theoretical Exp P&L ("captured so far")', () => {
  it('computes pnl / expPnl * 100 for a simple case', () => {
    expect(legCaptPct(450, 900)).toBeCloseTo(50, 6);
  });

  it('returns null when pnl is null/undefined', () => {
    expect(legCaptPct(null, 900)).toBeNull();
    expect(legCaptPct(undefined, 900)).toBeNull();
  });

  it('returns null when expPnl is null/undefined', () => {
    expect(legCaptPct(450, null)).toBeNull();
    expect(legCaptPct(450, undefined)).toBeNull();
  });

  it('returns null (never Infinity) when |expPnl| is below the epsilon — e.g. a freshly opened ATM leg with ~zero theoretical payoff', () => {
    expect(legCaptPct(450, 0)).toBeNull();
    expect(legCaptPct(450, 0.5)).toBeNull();
    expect(legCaptPct(450, -0.5)).toBeNull();
  });

  it('a negative expPnl (losing theoretical payoff) still divides correctly, not null-guarded just for being negative', () => {
    expect(legCaptPct(-450, -900)).toBeCloseTo(50, 6);
  });

  it('returns null when pnl/expPnl are not finite numbers', () => {
    expect(legCaptPct(NaN, 900)).toBeNull();
    expect(legCaptPct(450, Infinity)).toBeNull();
  });

  it('can exceed 100% when the position has already captured more than the current theoretical payoff implies (e.g. decayed from a higher peak)', () => {
    expect(legCaptPct(1000, 500)).toBeCloseTo(200, 6);
  });
});

// ── legIsClosed / legDisplayQty — closed-position Qty/Lots fix (2026-12-03) ──
//
// Operator: "closed position qty and lots is not correct in positions grids
// of derivatives... fix the issue in all position surfaces, where the
// closed positions also show up." Root cause: the Qty cell on the
// derivatives Legs grid (CandidateLegRow.svelte) used to render a
// hardcoded literal 0 for a closed leg instead of legDisplayQty's own
// restored entry size — inconsistent with the Lots/Avg/P&L cells on the
// SAME row, which already read that value. legIsClosed itself is
// unchanged (still gates row dimming / Close-button availability); only
// the Qty cell's own markup (not tested here — see the Playwright spec)
// now reads legDisplayQty like every sibling cell.

describe('legIsClosed', () => {
  it('true when qty is exactly 0', () => {
    expect(legIsClosed({ qty: 0 })).toBe(true);
  });
  it('true when qty is absent (treated as 0)', () => {
    expect(legIsClosed({})).toBe(true);
  });
  it('false for a non-zero open long or short position', () => {
    expect(legIsClosed({ qty: 75 })).toBe(false);
    expect(legIsClosed({ qty: -75 })).toBe(false);
  });
});

describe('legDisplayQty — closed F&O leg restoration (the Qty cell\'s own SSOT)', () => {
  it('a closed F&O leg (qty=0, backend-restored c.lots present) returns a non-zero entry size, never a bare 0', () => {
    // Cold/unresolved instruments cache in this Vitest environment falls
    // back to lot_size=1 (legDisplayQty's own `|| 1` guard) — the
    // restoration multiplier itself (c.lots * lot_size) is what this test
    // pins, not a specific real lot_size. See lotsForRow.test.js's
    // pulseDisplayQty suite for the lot_size-aware parity assertion
    // against the SAME backend-restored `lots` value.
    const c = { kind: 'opt', qty: 0, lots: 2, symbol: 'NIFTY26DEC25000CE' };
    const displayQty = legDisplayQty(c);
    expect(displayQty).not.toBe(0);
    expect(displayQty).toBe(2); // 2 lots * cold-cache lot_size fallback (1)
  });

  it('a closed F&O leg with NO restored lots (lots null/absent) falls back to the real (zero) qty — never fabricates a size', () => {
    expect(legDisplayQty({ kind: 'opt', qty: 0, lots: null, symbol: 'NIFTY26DEC25000CE' })).toBe(0);
    expect(legDisplayQty({ kind: 'opt', qty: 0, symbol: 'NIFTY26DEC25000CE' })).toBe(0);
  });

  it('an OPEN F&O leg (qty != 0) always returns the real raw qty, regardless of any stray `lots` value', () => {
    expect(legDisplayQty({ kind: 'opt', qty: 75, lots: 999, symbol: 'NIFTY26DEC25000CE' })).toBe(75);
  });

  it('a closed equity leg (sold today) restores opening_qty, the equity-side sibling of the F&O lots restoration', () => {
    expect(legDisplayQty({ kind: 'eq', qty: 0, opening_qty: 100, symbol: 'RELIANCE' })).toBe(100);
  });

  it('_residualQty (expiry-tab MCX netting) always wins over either restoration path', () => {
    expect(legDisplayQty({ kind: 'opt', qty: 0, lots: 2, _residualQty: 5, symbol: 'NIFTY26DEC25000CE' })).toBe(5);
  });
});
