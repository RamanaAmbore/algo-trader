import { describe, it, expect } from 'vitest';
import {
  currentTotalProfit,
  positionUnrealizedOnly,
  baseDayPnlForPosition,
  isBaselineGap,
  baselineGapDayPnlSubstitute,
  aggregateDayPnlForPositions,
  sumModelDayPnl,
  modelDayPnlContribution,
  navTotalRow,
  positionsPnlFiltered,
  dayChangePct,
  combineFirmDayPnlLegs,
} from '$lib/data/nav.js';
// navByAccount/navRowForAccount removed 2026-09 (NAV SSOT consolidation) —
// the per-account NAV formula they duplicated now lives ONLY in
// backend/api/algo/nav.py:compute_firm_nav(), served via
// GET /api/nav/by-account. Coverage for that formula moved to
// backend/tests/test_nav_by_account.py. navTotalRow (below) is the only
// nav.js function that ever touched per-account rows and it remains —
// it's pure row summation over already-server-computed data, not a
// formula.

// ── currentTotalProfit ───────────────────────────────────────────────────────

describe('currentTotalProfit', () => {
  it('realised + unrealised when both present and finite', () => {
    expect(currentTotalProfit({ realised: 200, unrealised: 300, pnl: 999 })).toBe(500);
  });

  // Mirrors backend's resolve_realised_unrealised (pnl_math.py) EXACTLY:
  // only fall back to `pnl` when BOTH legs are exactly 0/missing — a
  // legitimately-zero SINGLE leg (fresh open position, realised=0,
  // unrealised>0, or vice versa) must NOT trigger the fallback.

  it('does not fall back to pnl when only unrealised is present (realised missing→0)', () => {
    expect(currentTotalProfit({ unrealised: 300, pnl: 150 })).toBe(300);
  });

  it('does not fall back to pnl when only realised is present (unrealised missing→0)', () => {
    expect(currentTotalProfit({ realised: 200, pnl: 150 })).toBe(200);
  });

  it('falls back to pnl when both are absent (cached/closed-hours row)', () => {
    expect(currentTotalProfit({ pnl: 750 })).toBe(750);
  });

  it('falls back to pnl when realised=0 and unrealised=0 (not split / not populated)', () => {
    expect(currentTotalProfit({ realised: 0, unrealised: 0, pnl: 999 })).toBe(999);
  });

  it('no fields at all → 0', () => {
    expect(currentTotalProfit({})).toBe(0);
    expect(currentTotalProfit(null)).toBe(0);
  });
});

// ── positionUnrealizedOnly ───────────────────────────────────────────────────
// 2026-11-29 — built for the NAV card's Realized/Unrealized split
// (PerformancePage.svelte). Same missing-vs-zero fallback rule as
// currentTotalProfit, but returns ONLY the unrealized leg — never
// realised+unrealised, and never pnl in the real-split case (pnl also
// carries a same-position partial-close's realised leg, which would
// double-count against Historical Performance's own realized total).

describe('positionUnrealizedOnly', () => {
  it('returns unrealised alone when both legs are present and finite — never realised+unrealised', () => {
    expect(positionUnrealizedOnly({ realised: 200, unrealised: 300, pnl: 999 })).toBe(300);
  });

  it('does not fall back to pnl when only unrealised is present (realised missing→0)', () => {
    expect(positionUnrealizedOnly({ unrealised: 300, pnl: 150 })).toBe(300);
  });

  it('returns 0 (not pnl) when only realised is present — the whole row is realised, not unrealized', () => {
    expect(positionUnrealizedOnly({ realised: 200, pnl: 150 })).toBe(0);
  });

  it('falls back to the whole pnl when both legs are absent (cached/closed-hours row, still open)', () => {
    expect(positionUnrealizedOnly({ pnl: 750 })).toBe(750);
  });

  it('falls back to pnl when realised=0 and unrealised=0 (not split / not populated)', () => {
    expect(positionUnrealizedOnly({ realised: 0, unrealised: 0, pnl: 999 })).toBe(999);
  });

  it('no fields at all → 0', () => {
    expect(positionUnrealizedOnly({})).toBe(0);
    expect(positionUnrealizedOnly(null)).toBe(0);
  });

  it('a fully realised closed-out leg (unrealised=0, realised nonzero) contributes 0 unrealized', () => {
    // e.g. a same-day full exit: realised carries the whole gain,
    // unrealised correctly drops to 0 once flat — must not leak into
    // the Unrealized bucket (Historical Performance will pick this up
    // as realized once synced).
    expect(positionUnrealizedOnly({ realised: 5000, unrealised: 0, pnl: 5000 })).toBe(0);
  });
});

// ── baseDayPnlForPosition ────────────────────────────────────────────────────
// Atomic formula: current_total_profit − base_pnl (base_pnl = prev_settlement_pnl,
// defaulting to 0 when absent/non-finite — e.g. a position opened today with no
// prior close-reset snapshot).

describe('baseDayPnlForPosition', () => {
  it('realised+unrealised present, prev_settlement_pnl finite → total − base', () => {
    const p = { realised: 3000, unrealised: 2000, prev_settlement_pnl: 3000 };
    expect(baseDayPnlForPosition(p)).toBe(2000);
  });

  it('pnl fallback, prev_settlement_pnl finite → pnl − base', () => {
    const p = { pnl: 5000, prev_settlement_pnl: 3000 };
    expect(baseDayPnlForPosition(p)).toBe(2000);
  });

  it('prev_settlement_pnl = 0 (falsy but finite) → total − 0', () => {
    const p = { pnl: 1500, prev_settlement_pnl: 0 };
    expect(baseDayPnlForPosition(p)).toBe(1500);
  });

  it('prev_settlement_pnl null → base defaults to 0 (new position, no prior snapshot)', () => {
    const p = { pnl: 1000, prev_settlement_pnl: null };
    expect(baseDayPnlForPosition(p)).toBe(1000);
  });

  it('prev_settlement_pnl absent → base defaults to 0', () => {
    const p = { pnl: 2000 };
    expect(baseDayPnlForPosition(p)).toBe(2000);
  });

  it('all zeros → returns 0', () => {
    const p = { pnl: 0, prev_settlement_pnl: 0 };
    expect(baseDayPnlForPosition(p)).toBe(0);
  });

  it('NaN prev_settlement_pnl → base defaults to 0 (not finite)', () => {
    const p = { pnl: 1000, prev_settlement_pnl: NaN };
    expect(baseDayPnlForPosition(p)).toBe(1000);
  });

  it('short position (negative qty is irrelevant to the formula — pnl already signed)', () => {
    const p = { pnl: -2000, prev_settlement_pnl: -500 };
    expect(baseDayPnlForPosition(p)).toBe(-1500);
  });

  it('closed-today position (qty=0): realised carries the full day move', () => {
    const p = { realised: 750, unrealised: 0, prev_settlement_pnl: 0 };
    expect(baseDayPnlForPosition(p)).toBe(750);
  });

  it('holdings-sold-into-positions: base_pnl from prior kind carries through prev_settlement_pnl', () => {
    // Backend resolves prev_settlement_pnl across kind='positions'/'holdings' —
    // frontend just consumes whatever baseline the backend supplies.
    const p = { pnl: 9000, prev_settlement_pnl: 8500 };
    expect(baseDayPnlForPosition(p)).toBe(500);
  });
});

// ── isBaselineGap / baseline_stale (2026-11 Day P&L audit; 6D follow-up
// fixed a critical-tier loss-guard blind spot in the substitute value —
// mirrors backend commit for `pnl_math.baseline_gap_day_pnl_substitute`) ──
//
// `prev_settlement_pnl: null` is ambiguous on its own: it means "genuinely
// new position" OR "daily_book snapshot-writer gap". The backend sets
// `baseline_stale: true` on a row only for the latter — the broker confirmed
// a non-zero overnight carry-over but no baseline was resolved. Without this
// guard, baseDayPnlForPosition would silently render the row's full LIFETIME
// P&L as if it were TODAY's P&L (current_total_profit − 0).
//
// A PRIOR revision of this fix substituted a hard 0.0 for a gap row's
// contribution instead — which traded one bug for another: it silently
// read a position that is genuinely losing real money today as "no loss"
// in exactly the aggregate the critical-tier `loss-positions-total` agent
// reads, violating CLAUDE.md's "Staleness indicator freeze rule" ("never
// silently collapse to 0/blank"). The current, correct behaviour
// substitutes the row's own lifetime `pnl` instead — mirroring the
// backend's `baseline_gap_day_pnl_substitute` exactly.

describe('isBaselineGap', () => {
  it('true when baseline_stale is explicitly true', () => {
    expect(isBaselineGap({ baseline_stale: true })).toBe(true);
  });

  it('false when baseline_stale is false/absent/not strictly true', () => {
    expect(isBaselineGap({ baseline_stale: false })).toBe(false);
    expect(isBaselineGap({})).toBe(false);
    expect(isBaselineGap(null)).toBe(false);
    // strict === true only — a truthy-but-not-boolean value must not pass.
    expect(isBaselineGap({ baseline_stale: /** @type {any} */ (1) })).toBe(false);
  });
});

describe('baselineGapDayPnlSubstitute', () => {
  it('returns the row\'s own lifetime pnl', () => {
    expect(baselineGapDayPnlSubstitute({ pnl: 48250 })).toBe(48250);
  });

  it('a large negative lifetime pnl is never masked to 0 (the exact bug this fixes)', () => {
    expect(baselineGapDayPnlSubstitute({ pnl: -250000 })).toBe(-250000);
  });

  it('missing pnl falls back to 0.0 (no real-pnl signal available either way)', () => {
    expect(baselineGapDayPnlSubstitute({})).toBe(0);
    expect(baselineGapDayPnlSubstitute(null)).toBe(0);
  });

  it('never recomputes realised+unrealised — reads the raw pnl field directly, matching the backend exactly', () => {
    // If this read currentTotalProfit(p) instead of p.pnl, split pieces
    // (expiryPnl.js:splitClosedReopened) that explicitly set realised/
    // unrealised to something OTHER than pnl would sum to a different
    // total than the backend's own row.pnl-based substitute.
    const p = { pnl: 5000, realised: 1, unrealised: 1 };
    expect(baselineGapDayPnlSubstitute(p)).toBe(5000);
  });
});

describe('baseDayPnlForPosition — baseline gap handling', () => {
  it('a daily_book gap row (baseline_stale=true) returns the lifetime pnl, NEVER a hard 0', () => {
    // Position carried a large lifetime gain (e.g. unrealised=48250) with no
    // resolved baseline. The pre-6D-fix bug substituted a hard 0.0 here,
    // which would have silently masked a genuinely large loss instead.
    const p = {
      realised: 0,
      unrealised: 48250,
      pnl: 48250,
      prev_settlement_pnl: null,
      baseline_stale: true,
    };
    expect(baseDayPnlForPosition(p)).toBe(48250);
  });

  it('a large negative lifetime pnl on a gap row reaches the caller — the critical-tier loss guard must never go blind', () => {
    const p = {
      realised: 0,
      unrealised: -250000,
      pnl: -250000,
      prev_settlement_pnl: null,
      baseline_stale: true,
    };
    expect(baseDayPnlForPosition(p)).toBe(-250000);
  });

  it('a genuinely new position (baseline_stale=false, prev_settlement_pnl=null) is unchanged', () => {
    const p = { pnl: 1000, prev_settlement_pnl: null, baseline_stale: false };
    expect(baseDayPnlForPosition(p)).toBe(1000);
  });

  it('a row with no baseline_stale field at all behaves exactly as before this fix', () => {
    const p = { pnl: 2000, prev_settlement_pnl: null };
    expect(baseDayPnlForPosition(p)).toBe(2000);
  });

  it('a resolved baseline is never short-circuited, even if baseline_stale were somehow true', () => {
    // Defensive: the backend never sets baseline_stale=true alongside a
    // resolved prev_settlement_pnl, but the frontend guard must still take
    // baseline_stale as authoritative over the (should-be-unreachable) combo
    // — this documents the guard's priority, not a real backend state. The
    // substitute reads row.pnl directly (9000), not total-minus-base (500).
    const p = { pnl: 9000, prev_settlement_pnl: 8500, baseline_stale: true };
    expect(baseDayPnlForPosition(p)).toBe(9000);
  });
});

describe('aggregateDayPnlForPositions — baseline gap rows contribute their real lifetime pnl, not a hard 0', () => {
  it('a mix of a gap row and a normal row sums both, using the substitute for the gap row', () => {
    const rows = [
      { pnl: 5000, prev_settlement_pnl: 3000 },                                   // → 2000
      { pnl: 48250, prev_settlement_pnl: null, baseline_stale: true },            // gap → 48250 (lifetime pnl substitute)
    ];
    expect(aggregateDayPnlForPositions(rows)).toBe(50250);
  });

  it('a gap row with a large real loss reaches the aggregate — the exact scenario the 6D fix exists for', () => {
    const rows = [
      { pnl: 1000, prev_settlement_pnl: 0 },
      { pnl: -250000, prev_settlement_pnl: null, baseline_stale: true },
    ];
    expect(aggregateDayPnlForPositions(rows)).toBe(-249000);
  });
});

// ── aggregateDayPnlForPositions ──────────────────────────────────────────────

describe('aggregateDayPnlForPositions', () => {
  it('sums baseDayPnlForPosition across rows', () => {
    const rows = [
      { pnl: 5000, prev_settlement_pnl: 3000 },  // → 2000
      { pnl: 1000, prev_settlement_pnl: null },  // new pos, no baseline → 1000
    ];
    expect(aggregateDayPnlForPositions(rows)).toBe(3000);
  });

  it('empty array → 0', () => {
    expect(aggregateDayPnlForPositions([])).toBe(0);
  });

  it('handles single row', () => {
    const rows = [{ pnl: 800, prev_settlement_pnl: 300 }];
    expect(aggregateDayPnlForPositions(rows)).toBe(500);
  });
});

// ── sumModelDayPnl ─────────────────────────────────────────────────────────
//
// 2026-12-01 redesign: `PositionRow.model_day_pnl` now lives on each
// position row (replacing a backend-cached, restart-fragile portfolio-wide
// scalar). This helper is the SSOT summation `portfolioAggregates.
// modelDayPnl` (portfolioStore.svelte.js) delegates to. `null` (not `0`)
// only when ZERO rows make a contribution.
//
// 2026-12-03 operator decision: a row with a null/unresolved
// `model_day_pnl` is no longer unconditionally skipped. Per
// `modelDayPnlContribution`'s own doc, an F&O row (`isFOSymbol`) falls
// back to its own actual market Day P&L (`baseDayPnlForPosition`) so this
// aggregate roughly reconciles with NavStrip P:1 instead of silently
// under-reporting. A non-F&O (equity) row is unaffected by the fallback —
// it still contributes nothing, preserving the "pure-equity book renders
// null" contract tested below.

describe('sumModelDayPnl', () => {
  it('(a) sums only rows with a real number, skipping null/undefined ones', () => {
    const rows = [
      { model_day_pnl: 1500 },
      { model_day_pnl: null },       // gapped leg — skipped, not zero-filled
      { model_day_pnl: undefined },  // missing field — skipped
      { model_day_pnl: -500 },
    ];
    expect(sumModelDayPnl(rows)).toBe(1000);
  });

  it('(b) returns null when zero rows have a resolvable value', () => {
    const rows = [
      { model_day_pnl: null },
      { model_day_pnl: null },
    ];
    expect(sumModelDayPnl(rows)).toBeNull();
  });

  it('(b) returns null for an empty array', () => {
    expect(sumModelDayPnl([])).toBeNull();
  });

  it('(b) returns null for null/undefined input (no poll yet)', () => {
    expect(sumModelDayPnl(null)).toBeNull();
    expect(sumModelDayPnl(undefined)).toBeNull();
  });

  it('(c) sums across multiple contributing F&O rows (not average, not first-match)', () => {
    const rows = [
      { model_day_pnl: 2000 },
      { model_day_pnl: 3000 },
      { model_day_pnl: -1500 },
      { model_day_pnl: 750 },
    ];
    expect(sumModelDayPnl(rows)).toBe(4250);
  });

  it('(d) a pure-equity row (no field, or explicitly null) is excluded without breaking the sum of other rows', () => {
    const rows = [
      { tradingsymbol: 'RELIANCE', exchange: 'NSE' },                       // no field at all
      { tradingsymbol: 'TCS', exchange: 'NSE', model_day_pnl: null }, // explicit null
      { tradingsymbol: 'NIFTY25DEC25000CE', model_day_pnl: 4200 },
      { tradingsymbol: 'BANKNIFTY25DEC50000PE', model_day_pnl: -1200 },
    ];
    expect(sumModelDayPnl(rows)).toBe(3000);
  });

  it('confirmed-flat F&O book still returns a real 0, not null (at least one row resolved)', () => {
    const rows = [
      { model_day_pnl: 1000 },
      { model_day_pnl: -1000 },
    ];
    expect(sumModelDayPnl(rows)).toBe(0);
  });

  it('a NaN model_day_pnl is excluded (Number.isFinite guard, never poisons the sum)', () => {
    const rows = [
      { model_day_pnl: NaN },
      { model_day_pnl: 500 },
    ];
    expect(sumModelDayPnl(rows)).toBe(500);
  });

  it('a non-numeric model_day_pnl (string) is excluded, never coerced', () => {
    // Intentionally wrong type to exercise the runtime `typeof v === 'number'`
    // guard (a malformed/legacy-cache row) — cast via `any` rather than
    // `@ts-expect-error` since the union-typed array literal's error surfaces
    // at the call site below, not at this declaration.
    const rows = /** @type {any[]} */ ([
      { model_day_pnl: '1000' },
      { model_day_pnl: 250 },
    ]);
    expect(sumModelDayPnl(rows)).toBe(250);
  });

  // ── 2026-12-03 operator decision: F&O-scoped actual-Day-P&L fallback ──

  it('(a) an F&O row with null model_day_pnl falls back to its own actual Day P&L (baseDayPnlForPosition)', () => {
    const gappedLeg = {
      tradingsymbol: 'NIFTY25DEC25000CE',
      model_day_pnl: null,           // no model baseline yet (opened today)
      realised: 0, unrealised: 1800, // baseDayPnlForPosition(gappedLeg) === 1800 (prev_settlement_pnl absent -> base 0)
    };
    expect(modelDayPnlContribution(gappedLeg)).toBe(baseDayPnlForPosition(gappedLeg));
    expect(modelDayPnlContribution(gappedLeg)).toBe(1800);
    expect(sumModelDayPnl([gappedLeg])).toBe(1800);
  });

  it('(a) the fallback value is the IDENTICAL baseDayPnlForPosition figure, including a non-zero base_pnl', () => {
    const leg = {
      tradingsymbol: 'BANKNIFTY25DEC50000PE',
      model_day_pnl: undefined,       // field missing entirely (legacy cache)
      realised: 500, unrealised: -300,
      prev_settlement_pnl: 1000,
    };
    // currentTotalProfit = 500 + -300 = 200; day P&L = 200 - 1000 = -800
    expect(baseDayPnlForPosition(leg)).toBe(-800);
    expect(modelDayPnlContribution(leg)).toBe(-800);
  });

  it('(b) a non-F&O (equity) row with no model_day_pnl has no fallback — contributes nothing, excluded from the sum', () => {
    // Equity has no model concept at all (this pill is F&O-only), so even
    // though a real actual Day P&L IS resolvable for this row, it must NOT
    // be pulled in — only an F&O row gets the fallback. Decided per the
    // operator's framing ("SKIPS any F&O leg...") and the pill's own
    // tooltip ("F&O-only ... Blind to equity P&L").
    const equityRow = {
      tradingsymbol: 'RELIANCE', exchange: 'NSE',
      model_day_pnl: null,
      realised: 0, unrealised: 5000, prev_settlement_pnl: 1000,
    };
    expect(modelDayPnlContribution(equityRow)).toBeNull();
    expect(sumModelDayPnl([equityRow])).toBeNull();
  });

  it('(c) a row WITH a real model_day_pnl still uses that model value, unaffected by the fallback (regression guard)', () => {
    const row = {
      tradingsymbol: 'NIFTY25DEC25000CE',
      model_day_pnl: 777,
      realised: 0, unrealised: 999999, // would give a wildly different actual day P&L if (wrongly) used
      prev_settlement_pnl: 0,
    };
    expect(modelDayPnlContribution(row)).toBe(777);
    expect(sumModelDayPnl([row])).toBe(777);
  });

  it('(d) a mixed-row fixture: the aggregate now sums closer to (and here exactly matches, since every F&O leg falls back) P:1\'s own per-row actual Day P&L total, while the equity leg stays excluded', () => {
    // realised+unrealised chosen so this leg's own ACTUAL day P&L (500)
    // happens to equal its model value — isolates the remaining P1/P2 gap
    // to exactly the excluded equity leg's contribution (asserted below).
    const resolvedFo = { tradingsymbol: 'NIFTY25DEC25000CE', model_day_pnl: 500, realised: 0, unrealised: 500 };
    const gappedFoOpenedToday = {
      tradingsymbol: 'BANKNIFTY25DEC50000PE', model_day_pnl: null,
      realised: 0, unrealised: 1200, // actual day P&L = 1200
    };
    const gappedFoClosedToday = {
      tradingsymbol: 'CRUDEOIL25DECFUT', model_day_pnl: null,
      realised: -400, unrealised: 0, // actual day P&L = -400
    };
    const equityRow = {
      tradingsymbol: 'TCS', exchange: 'NSE', model_day_pnl: null,
      realised: 0, unrealised: 9000, // actual Day P&L exists but must NOT contribute to P:2
    };
    const rows = [resolvedFo, gappedFoOpenedToday, gappedFoClosedToday, equityRow];

    // P:1 (slot 1, NavStrip "Day Market P&L") sums EVERY row's actual Day
    // P&L, including equity — this is the exact per-row formula
    // portfolioStore.svelte.js's `_posTier2` applies for P:1.
    const p1Total = rows.reduce((s, r) => s + baseDayPnlForPosition(r), 0); // 500+1200-400+9000 = 10300

    // P:2 (this aggregate) sums: model value where resolved, else the F&O
    // fallback, excluding the equity row entirely.
    const p2Total = sumModelDayPnl(rows); // 500 + 1200 - 400 = 1300

    expect(p2Total).toBe(500 + 1200 - 400);
    // P:2 is closer to P:1 than the OLD skip-only behaviour would have
    // been (which would have summed only `resolvedFo` -> 500, a gap of
    // 9800 against P:1's 10300) — the fallback narrows that gap down to
    // just the excluded equity leg's own actual contribution (9000),
    // which is the one gap this fix deliberately leaves in place.
    const oldSkipOnlyP2 = 500; // pre-fix behaviour: only resolvedFo counted
    expect(Math.abs(p2Total - p1Total)).toBeLessThan(Math.abs(oldSkipOnlyP2 - p1Total));
    expect(p1Total - p2Total).toBe(equityRow.unrealised); // the only remaining gap is the excluded equity leg
  });
});

// ── livePositionDayPnl removal regression guard ─────────────────────────────
//
// §1 (positions/holdings LTP-source redesign): the live-tick delta wrapper
// `livePositionDayPnl` was removed from nav.js — positions/holdings Day P&L
// is now purely poll-driven via `baseDayPnlForPosition` alone, with NO
// `(liveLtp − pollLtp) × qty` adjustment layered on top. These tests guard
// against the delta term being reintroduced: baseDayPnlForPosition's result
// must be identical regardless of any "live LTP" context a caller might have
// (there is no live-LTP parameter left to pass — the function signature
// itself is the guard).
describe('baseDayPnlForPosition — no live-tick sensitivity (§1 regression guard)', () => {
  it('base = pnl − prev_settlement_pnl, independent of any live-price context', () => {
    const dcvRow = { pnl: 110, prev_settlement_pnl: 100 };
    expect(baseDayPnlForPosition(dcvRow)).toBe(10);
  });

  it('short position: base is signed pnl-diff only, no qty-scaled tick delta', () => {
    const dcvRow = { pnl: -10, prev_settlement_pnl: -20 };
    expect(baseDayPnlForPosition(dcvRow)).toBe(10);
  });

  it('new position (no prev_settlement_pnl): base = pnl, no tick adjustment possible', () => {
    const dcvRow = { pnl: 0, prev_settlement_pnl: null };
    expect(baseDayPnlForPosition(dcvRow)).toBe(0);
  });

  it('flat settlement (pnl = prev_settlement_pnl): base is honestly 0', () => {
    const dcvRow = { pnl: -5000, prev_settlement_pnl: -5000 };
    expect(baseDayPnlForPosition(dcvRow)).toBe(0);
  });

  it('function signature takes only the row — no liveLtp/pollLtp/marketOpen params', () => {
    expect(baseDayPnlForPosition.length).toBe(1);
  });
});

// ── navTotalRow ──────────────────────────────────────────────────────────────

describe('navTotalRow', () => {
  it('sums nav fields across rows', () => {
    const rows = [
      { account: 'AA1111', cash: 50000, pos_m2m: 10000, holdings_mtm: 20000, nav: 80000 },
      { account: 'BB2222', cash: 30000, pos_m2m:  5000, holdings_mtm: 15000, nav: 50000 },
    ];
    const total = navTotalRow(rows);
    expect(total.account).toBe('TOTAL');
    expect(total.cash).toBe(80000);
    expect(total.pos_m2m).toBe(15000);
    expect(total.holdings_mtm).toBe(35000);
    expect(total.nav).toBe(130000);
  });

  it('empty array → null', () => {
    expect(navTotalRow([])).toBeNull();
  });

  it('null → null', () => {
    expect(navTotalRow(null)).toBeNull();
  });

  it('single row → total equals that row', () => {
    const rows = [{ account: 'X', cash: 1000, pos_m2m: 200, holdings_mtm: 300, nav: 1500 }];
    const total = navTotalRow(rows);
    expect(total.nav).toBe(1500);
  });

  // ── nav_cash / nav_positions (2026-12-04, Kite real-cash NAV fix) ──────────
  //
  // Real ZG0790 figures from the 2026-12-03 live prod probe (backend/tests/
  // test_nav_kite_real_cash_fix_2026_12_03.py's `_ZG0790_MARGINS`/
  // `_ZG0790_POSITIONS`/`_ZG0790_HOLDINGS_MTM` and
  // `test_fix_reproduces_confirmed_live_numbers`, which pins
  // `nav == nav_cash + nav_positions + holdings_mtm` against this exact
  // account). `cash`/`pos_m2m` are the OLD informational pair, computed
  // from the SAME raw rows, included to prove they do NOT reconcile —
  // the PerformancePage/pulseColumns display bug this fix corrects.
  const ZG0790_ROW = {
    account: 'ZG0790',
    cash: 5023834.6,       // opening_balance + option_premium (informational)
    pos_m2m: -813000.0,    // Σ unrealised (qty != 0) only (informational)
    holdings_mtm: 9487056.25,
    nav_cash: 6597734.6,       // opening_balance - option_premium
    nav_positions: -4316230.0, // Σ(option qty × last_price) + future pnl
    nav: 11768560.85,
    nav_formula: 'v5',
  };

  it('a real Kite ("v5") row: nav_cash + nav_positions + holdings_mtm reconciles to nav; the OLD cash + pos_m2m + holdings_mtm pair does not', () => {
    const total = navTotalRow([ZG0790_ROW]);
    expect(total.nav_cash + total.nav_positions + total.holdings_mtm)
      .toBeCloseTo(total.nav, 2);
    expect(total.cash + total.pos_m2m + total.holdings_mtm)
      .not.toBeCloseTo(total.nav, 2);
  });

  it('a Dhan/Groww ("v4_fallback") row with a same-day-closed leg: nav_positions includes the realised leg pos_m2m omits, but nav itself is unaffected by the Kite fix', () => {
    // pos_m2m = unrealised-only (2000); nav_positions = unrealised +
    // realised (2000 + 1500 = 3500) — the realised leg the OLD display
    // (cash + pos_m2m + holdings_mtm) silently dropped, per nav.py's own
    // docstring ("held only approximately... with a partial exit this
    // session"). nav = cash + nav_positions + holdings_mtm, unchanged
    // formula for a non-Kite account.
    const dhanRow = {
      account: 'DH6847', cash: 50000, pos_m2m: 2000, holdings_mtm: 3000,
      nav_cash: 50000, nav_positions: 3500, nav: 56500, nav_formula: 'v4_fallback',
    };
    const total = navTotalRow([dhanRow]);
    expect(total.nav_cash + total.nav_positions + total.holdings_mtm)
      .toBeCloseTo(total.nav, 2);
    // The OLD pair is off by exactly the 1500 realised leg — a
    // pre-existing (not Kite-specific) partial-exit gap this fix also
    // happens to correct for the display, even though the Dhan/Groww
    // NAV FORMULA itself is byte-identical to before.
    expect(total.nav - (total.cash + total.pos_m2m + total.holdings_mtm))
      .toBeCloseTo(1500, 2);
  });

  it('nav_cash/nav_positions default to 0 (never NaN) for a row from before this fix shipped', () => {
    const legacyRow = { account: 'OLD1', cash: 1000, pos_m2m: 200, holdings_mtm: 300, nav: 1500 };
    const total = navTotalRow([legacyRow]);
    expect(total.nav_cash).toBe(0);
    expect(total.nav_positions).toBe(0);
    expect(Number.isNaN(total.nav_cash)).toBe(false);
    expect(Number.isNaN(total.nav_positions)).toBe(false);
  });

  it('TOTAL row over both a Kite and a Dhan/Groww row: nav_cash + nav_positions + holdings_mtm reconciles to the summed nav', () => {
    const dhanRow = {
      account: 'DH6847', cash: 50000, pos_m2m: 2000, holdings_mtm: 3000,
      nav_cash: 50000, nav_positions: 3500, nav: 56500, nav_formula: 'v4_fallback',
    };
    const total = navTotalRow([ZG0790_ROW, dhanRow]);
    expect(total.nav).toBeCloseTo(11768560.85 + 56500, 2);
    expect(total.nav_cash + total.nav_positions + total.holdings_mtm)
      .toBeCloseTo(total.nav, 2);
  });
});

// ── positionsPnlFiltered ─────────────────────────────────────────────────────

describe('positionsPnlFiltered', () => {
  it('is exported as a function', () => {
    expect(typeof positionsPnlFiltered).toBe('function');
  });

  it('sums pnl + dayTotal for F&O symbols only (option/future shape, any exchange)', () => {
    const positions = [
      { tradingsymbol: 'NIFTY25JAN24500CE', exchange: 'NFO', pnl: 3000, prev_settlement_pnl: 1000 }, // dayTotal = 3000 - 1000 = 2000
      { tradingsymbol: 'CRUDEOIL24SEPFUT',  exchange: 'MCX', pnl: 1500, prev_settlement_pnl: 500 },  // dayTotal = 1500 - 500 = 1000
      { tradingsymbol: 'RELIANCE', exchange: 'NSE', pnl: 999, prev_settlement_pnl: 0 },              // excluded (equity)
    ];
    const { pnlTotal, dayTotal } = positionsPnlFiltered(positions);
    expect(pnlTotal).toBe(4500);  // 3000 + 1500
    expect(dayTotal).toBe(3000);  // 2000 + 1000
  });

  it('excludes equity symbols regardless of exchange field', () => {
    const positions = [
      { tradingsymbol: 'RELIANCE', exchange: 'NSE', pnl: 10000, prev_settlement_pnl: 0 },
      { tradingsymbol: 'TATASTEEL', exchange: 'BSE', pnl: 5000,  prev_settlement_pnl: 0 },
    ];
    const { pnlTotal, dayTotal } = positionsPnlFiltered(positions);
    expect(pnlTotal).toBe(0);
    expect(dayTotal).toBe(0);
  });

  // 2026-09 R4 post-ship audit fix: classification switched from the
  // exchange-set gate FO_EXCHANGES={NFO,MCX,CDS,BFO} to the shared
  // isFOSymbol predicate — a Groww-sourced F&O row whose adapter passes
  // `exchange` through unchanged (e.g. reporting 'NSE' for an actual NFO
  // option contract) must still be included, matching every other
  // F&O-classification site in the app (Commit 7).
  it('includes a Groww-sourced F&O row with exchange:"NSE" via the shared symbol predicate', () => {
    const positions = [
      { tradingsymbol: 'NIFTY25JAN24500CE', exchange: 'NSE', pnl: 2000, prev_settlement_pnl: 500 },
    ];
    const { pnlTotal, dayTotal } = positionsPnlFiltered(positions);
    expect(pnlTotal).toBe(2000);
    expect(dayTotal).toBe(1500);
  });

  it('null / undefined positions → zeros', () => {
    expect(positionsPnlFiltered(null)).toEqual({ pnlTotal: 0, dayTotal: 0 });
    expect(positionsPnlFiltered(undefined)).toEqual({ pnlTotal: 0, dayTotal: 0 });
  });

  it('empty array → zeros', () => {
    expect(positionsPnlFiltered([])).toEqual({ pnlTotal: 0, dayTotal: 0 });
  });
});

// ── dayChangePct ─────────────────────────────────────────────────────────────

describe('dayChangePct', () => {
  it('returns (dayPnl / prevMv) * 100 for valid inputs', () => {
    expect(dayChangePct(500, 10000)).toBeCloseTo(5);
  });

  it('returns null when prevMv is 0', () => {
    expect(dayChangePct(500, 0)).toBeNull();
  });

  it('returns null when prevMv is negative', () => {
    expect(dayChangePct(500, -1000)).toBeNull();
  });

  it('returns null when dayPnl is not finite (NaN)', () => {
    expect(dayChangePct(NaN, 10000)).toBeNull();
  });

  it('returns null when dayPnl is not finite (Infinity)', () => {
    expect(dayChangePct(Infinity, 10000)).toBeNull();
  });

  it('handles negative dayPnl (loss)', () => {
    expect(dayChangePct(-300, 10000)).toBeCloseTo(-3);
  });

  it('zero dayPnl returns 0% not null', () => {
    expect(dayChangePct(0, 5000)).toBeCloseTo(0);
  });
});

// ── combineFirmDayPnlLegs ──────────────────────────────────────────────────
// Real-money fix (2026-10): NavCard's firmDayPnl = positions leg + holdings
// leg must never silently drop a leg that's genuinely null (no poll landed
// yet this session) via JS's `null + number === number` coercion.

describe('combineFirmDayPnlLegs', () => {
  it('returns null when BOTH legs are null (nothing known at all)', () => {
    expect(combineFirmDayPnlLegs(null, null)).toBeNull();
  });

  it('sums both legs when both are real numbers', () => {
    expect(combineFirmDayPnlLegs(500, 300)).toBe(800);
  });

  it('sums both legs when both are a real confirmed zero', () => {
    expect(combineFirmDayPnlLegs(0, 0)).toBe(0);
  });

  it('positions leg null, holdings leg real — includes the known leg, does NOT silently drop to just that leg being mistaken for the total of an unrelated null', () => {
    expect(combineFirmDayPnlLegs(null, 300)).toBe(300);
  });

  it('holdings leg null, positions leg real — includes the known leg', () => {
    expect(combineFirmDayPnlLegs(500, null)).toBe(500);
  });

  it('a null leg contributes 0 to the sum, never excludes the whole total (include-not-exclude, matching fundsAggregate.js idiom)', () => {
    expect(combineFirmDayPnlLegs(null, -200)).toBe(-200);
    expect(combineFirmDayPnlLegs(-200, null)).toBe(-200);
  });

  it('treats undefined the same as null for either leg', () => {
    expect(combineFirmDayPnlLegs(undefined, undefined)).toBeNull();
    expect(combineFirmDayPnlLegs(undefined, 100)).toBe(100);
  });
});
