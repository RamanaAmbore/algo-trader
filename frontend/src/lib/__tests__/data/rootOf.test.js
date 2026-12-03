import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import {
  rootOf,
  rootOfLabel,
  resolveVirtual,
  isVirtualRootShape,
  seedRootMap,
  seedRootMapFromInstruments,
  formatPositionSymbol,
} from '$lib/data/rootOf.js';

// ── Test fixture helpers ─────────────────────────────────────────────────────

/**
 * Instrument fixture using short-form field names matching the Instrument struct:
 *   s = tradingsymbol
 *   e = exchange
 *   t = instrument_type
 *   u = name / underlying root
 *   x = expiry (YYYY-MM-DD)
 */
function makeInstrument(overrides = {}) {
  return {
    s: 'CRUDEOIL26JUNFUT',
    e: 'MCX',
    t: 'FUT',
    u: 'CRUDEOIL',
    x: '2026-06-19',
    ...overrides,
  };
}

// Seed a known deterministic map before each test
const FRONT = 'CRUDEOIL26JUNFUT';
const BACK  = 'CRUDEOIL26JULFUT';
const FAR   = 'CRUDEOIL26AUGFUT';

beforeEach(() => {
  // Reset to a known state: CRUDEOIL has front + back on MCX; CDS empty
  seedRootMap({ CRUDEOIL: [FRONT, BACK] }, {});
});

// ── rootOf ───────────────────────────────────────────────────────────────────

describe('rootOf', () => {
  it('front-month contract → bare root', () => {
    expect(rootOf(FRONT, 'MCX')).toBe('CRUDEOIL');
  });

  it('back-month contract → "ROOT_NEXT"', () => {
    expect(rootOf(BACK, 'MCX')).toBe('CRUDEOIL_NEXT');
  });

  it('far-month contract (not in map) → pass-through raw symbol', () => {
    expect(rootOf(FAR, 'MCX')).toBe(FAR);
  });

  it('non-FUT instrument (option symbol) → pass-through (MCX)', () => {
    // Options contain digits and letters but don't match FUT_RE
    expect(rootOf('CRUDEOIL2610050CE', 'MCX')).toBe('CRUDEOIL2610050CE');
  });

  it('equity symbol on non-MCX/CDS exchange → pass-through', () => {
    expect(rootOf('RELIANCE', 'NSE')).toBe('RELIANCE');
  });

  it('unknown exchange → pass-through', () => {
    expect(rootOf('CRUDEOIL26JUNFUT', 'NFO')).toBe('CRUDEOIL26JUNFUT');
  });

  it('empty string → empty string', () => {
    expect(rootOf('', 'MCX')).toBe('');
  });

  it('case-insensitive contract matching', () => {
    expect(rootOf(FRONT.toLowerCase(), 'MCX')).toBe('CRUDEOIL');
  });
});

// ── resolveVirtual ───────────────────────────────────────────────────────────

describe('resolveVirtual', () => {
  it('"CRUDEOIL" → front-month tradingsymbol', () => {
    expect(resolveVirtual('CRUDEOIL', 'MCX')).toBe(FRONT);
  });

  it('"CRUDEOIL_NEXT" → back-month tradingsymbol', () => {
    expect(resolveVirtual('CRUDEOIL_NEXT', 'MCX')).toBe(BACK);
  });

  it('unknown virtual (all-alpha, not in map) → returns input unchanged', () => {
    expect(resolveVirtual('UNKNOWN', 'MCX')).toBe('UNKNOWN');
  });

  it('non-virtual symbol (has digits) → pass-through', () => {
    expect(resolveVirtual('CRUDEOIL26JUNFUT', 'MCX')).toBe('CRUDEOIL26JUNFUT');
  });

  it('non-MCX/CDS exchange → pass-through', () => {
    expect(resolveVirtual('GOLD', 'NFO')).toBe('GOLD');
  });

  it('empty string → empty string', () => {
    expect(resolveVirtual('', 'MCX')).toBe('');
  });
});

// ── isVirtualRootShape ────────────────────────────────────────────────────────
//
// 2026-12-03 — shared predicate ("is this still a bare, unresolved virtual
// root, not a real dated contract") factored out of resolveVirtual()'s own
// internal `/^[A-Z]+$/` test so two independent click-to-trade fixes share
// ONE source of truth:
//   - the derivatives Legs-grid underlying-anchor row click guard
//     (+page.svelte:_anchorIsTradable)
//   - MarketPulse's bare-root ticket-open guard
//     (MarketPulse.svelte:_resolveRowTicketSymbol)
// This covers the exact scenarios those two guards depend on, including the
// composition with resolveVirtual() itself (a symbol unchanged by
// resolveVirtual() AND shaped like a virtual root is the "genuinely
// unresolvable — skip" case both fixes key off).

describe('isVirtualRootShape', () => {
  it('bare MCX root (no listed contract, map empty) → true', () => {
    expect(isVirtualRootShape('UNKNOWN', 'MCX')).toBe(true);
  });

  it('bare CDS root → true', () => {
    expect(isVirtualRootShape('USDINR', 'CDS')).toBe(true);
  });

  it('bare root with _NEXT suffix → true (back-month slot, still unresolved)', () => {
    expect(isVirtualRootShape('CRUDEOIL_NEXT', 'MCX')).toBe(true);
  });

  it('a real dated MCX contract (has digits) → false', () => {
    expect(isVirtualRootShape('GOLD26DECFUT', 'MCX')).toBe(false);
  });

  it('a real dated CDS contract (has digits) → false', () => {
    expect(isVirtualRootShape('USDINR26DECFUT', 'CDS')).toBe(false);
  });

  it('an NSE equity symbol, even though it is pure letters → false (not MCX/CDS at all)', () => {
    expect(isVirtualRootShape('RELIANCE', 'NSE')).toBe(false);
  });

  it('an NSE/NFO index root → false (exchange gate excludes it outright)', () => {
    expect(isVirtualRootShape('NIFTY', 'NFO')).toBe(false);
  });

  it('empty symbol → false', () => {
    expect(isVirtualRootShape('', 'MCX')).toBe(false);
  });

  it('empty exchange → false', () => {
    expect(isVirtualRootShape('GOLD', '')).toBe(false);
  });

  it('lowercase input is normalised the same as resolveVirtual() — bare root still detected', () => {
    expect(isVirtualRootShape('gold', 'mcx')).toBe(true);
  });

  it('composition with resolveVirtual(): an unresolved root that resolveVirtual() leaves unchanged is exactly the "skip — don\'t open a ticket" case both fixes guard against', () => {
    const sym = 'UNKNOWN';
    const exch = 'MCX';
    const resolved = resolveVirtual(sym, exch);
    expect(resolved).toBe(sym); // resolveVirtual passthrough — map has no entry
    expect(isVirtualRootShape(sym, exch)).toBe(true); // predicate correctly flags it unresolved
  });

  it('composition with resolveVirtual(): a seeded root that DOES resolve is never flagged as still-virtual once resolved', () => {
    const resolved = resolveVirtual('CRUDEOIL', 'MCX');
    expect(resolved).toBe(FRONT);
    expect(isVirtualRootShape(resolved, 'MCX')).toBe(false);
  });
});

// ── rootOfLabel ──────────────────────────────────────────────────────────────

describe('rootOfLabel', () => {
  it('front-month → bare root label, no suffix', () => {
    expect(rootOfLabel(FRONT, 'MCX')).toBe('CRUDEOIL');
  });

  it('"_NEXT" internal suffix → ".NEXT" display suffix', () => {
    expect(rootOfLabel(BACK, 'MCX')).toBe('CRUDEOIL.NEXT');
  });

  it('far-month → raw symbol as label', () => {
    expect(rootOfLabel(FAR, 'MCX')).toBe(FAR);
  });
});

// ── seedRootMapFromInstruments ────────────────────────────────────────────────

describe('seedRootMapFromInstruments', () => {
  /**
   * Build a set of instruments with controllable expiry dates.
   * We use a far-future year so tests don't expire.
   */
  const futureExpiry1 = '2099-06-19';
  const futureExpiry2 = '2099-07-19';
  const futureExpiry3 = '2099-08-19';

  // Kite FUT format: ROOT + YY + MON + FUT  (e.g. GOLD99JUNFUT)
  const instruments = [
    makeInstrument({ s: 'GOLD99JUNFUT', u: 'GOLD', e: 'MCX', t: 'FUT', x: futureExpiry1 }),
    makeInstrument({ s: 'GOLD99JULFUT', u: 'GOLD', e: 'MCX', t: 'FUT', x: futureExpiry2 }),
    makeInstrument({ s: 'GOLD99AUGFUT', u: 'GOLD', e: 'MCX', t: 'FUT', x: futureExpiry3 }),
    // CDS instrument
    makeInstrument({ s: 'USDINR99JUNFUT',  u: 'USDINR', e: 'CDS', t: 'FUT', x: futureExpiry1 }),
    // Non-FUT (option) — should be skipped
    makeInstrument({ s: 'CRUDEOIL2699CE',  u: 'CRUDEOIL', e: 'MCX', t: 'CE',  x: futureExpiry1 }),
    // No underlying — should be skipped
    makeInstrument({ s: 'UNKNOWNFUT',      u: '',        e: 'MCX', t: 'FUT', x: futureExpiry1 }),
  ];

  beforeEach(() => {
    seedRootMapFromInstruments(instruments);
  });

  it('filters by FUT type and seeded MCX front slot', () => {
    // GOLD front month is the one with earliest expiry
    expect(rootOf('GOLD99JUNFUT', 'MCX')).toBe('GOLD');
  });

  it('back-month slot is second by expiry', () => {
    expect(rootOf('GOLD99JULFUT', 'MCX')).toBe('GOLD_NEXT');
  });

  it('keeps at most 2 slots — third expiry is pass-through', () => {
    expect(rootOf('GOLD99AUGFUT', 'MCX')).toBe('GOLD99AUGFUT');
  });

  it('CDS futures also seeded', () => {
    expect(resolveVirtual('USDINR', 'CDS')).toBe('USDINR99JUNFUT');
  });

  it('CE options skipped (not FUT)', () => {
    // CRUDEOIL has no FUT in this set (only CE), so nothing seeded
    expect(rootOf('CRUDEOIL2699CE', 'MCX')).toBe('CRUDEOIL2699CE');
  });

  it('skips contracts with missing underlying', () => {
    // No crash — just no entry for empty root
    expect(() => rootOf('UNKNOWNFUT', 'MCX')).not.toThrow();
  });

  it('skips settling-today contracts (expiry <= today)', () => {
    // Today is 2026-07-18 per env; past expiry contract should not appear in map
    const pastItems = [
      makeInstrument({ s: 'SILVERM26JUNFUT', u: 'SILVERM', e: 'MCX', t: 'FUT', x: '2026-06-01' }),
    ];
    seedRootMapFromInstruments(pastItems);
    // Should pass through (no slot for SILVERM)
    expect(rootOf('SILVERM26JUNFUT', 'MCX')).toBe('SILVERM26JUNFUT');
  });

  it('non-array input does not throw', () => {
    expect(() => seedRootMapFromInstruments(null)).not.toThrow();
    expect(() => seedRootMapFromInstruments(undefined)).not.toThrow();
  });
});

// ── seedRootMapFromInstruments — MCX session-boundary fix (3B, 2026-10-23) ──
//
// `seedRootMapFromInstruments` is a pure, synchronous function with no
// IndexedDB/cache dependency — directly testable with fake timers, unlike
// `findNearestFuture` (see mcxFutureRollover.test.js for that one).

describe('seedRootMapFromInstruments — MCX stays current through expiry day + overnight', () => {
  /** Set the fake system clock to a specific IST wall-clock instant. */
  function setISTTime(/** @type {string} */ isoDateNoOffset) {
    vi.setSystemTime(new Date(`${isoDateNoOffset}+05:30`));
  }

  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => { vi.useRealTimers(); });

  const EXPIRING = 'CRUDEOIL26OCTFUT';
  const NEXT     = 'CRUDEOIL26NOVFUT';
  const items = [
    makeInstrument({ s: EXPIRING, u: 'CRUDEOIL', e: 'MCX', t: 'FUT', x: '2026-10-15' }),
    makeInstrument({ s: NEXT,     u: 'CRUDEOIL', e: 'MCX', t: 'FUT', x: '2026-11-19' }),
  ];

  it('THE BUG THIS FIXES: just after midnight the day after expiry, the expiring contract is still the seeded front-month slot', () => {
    setISTTime('2026-10-16T00:30:00');
    seedRootMapFromInstruments(items);
    expect(rootOf(EXPIRING, 'MCX')).toBe('CRUDEOIL');
    expect(rootOf(NEXT, 'MCX')).toBe('CRUDEOIL_NEXT');
  });

  it('right up to 07:59 IST next day, still seeded as front-month', () => {
    setISTTime('2026-10-16T07:59:00');
    seedRootMapFromInstruments(items);
    expect(rootOf(EXPIRING, 'MCX')).toBe('CRUDEOIL');
  });

  it('at the next trading day 08:00 IST boundary, rolls — expiring contract drops out of the map', () => {
    setISTTime('2026-10-16T08:00:00');
    seedRootMapFromInstruments(items);
    // No longer seeded — passes through raw (not a recognised virtual root slot).
    expect(rootOf(EXPIRING, 'MCX')).toBe(EXPIRING);
    expect(rootOf(NEXT, 'MCX')).toBe('CRUDEOIL');
  });

  it('a Friday-expiry MCX contract survives the whole weekend as the seeded front-month', () => {
    const fridayItems = [
      makeInstrument({ s: 'GOLDM26OCTFUT', u: 'GOLDM', e: 'MCX', t: 'FUT', x: '2026-10-16' }),
      makeInstrument({ s: 'GOLDM26NOVFUT', u: 'GOLDM', e: 'MCX', t: 'FUT', x: '2026-11-20' }),
    ];
    setISTTime('2026-10-18T12:00:00'); // Sunday
    seedRootMapFromInstruments(fridayItems);
    expect(rootOf('GOLDM26OCTFUT', 'MCX')).toBe('GOLDM');
  });
});

// ── formatPositionSymbol ─────────────────────────────────────────────────────
//
// Shared symbol-display helper (2026-10-18) — extracted from MarketPulse's
// own `_pulseFmtSym` so the derivatives Legs grid's underlying-anchor row
// shows the SAME "GOLD" virtual-root label MarketPulse's Positions grid
// anchor row shows, instead of the raw dated contract
// ("GOLD-04DEC26-FUT").

describe('formatPositionSymbol — shared virtual-root display label', () => {
  it('front-month MCX future shows the bare virtual root (matches MarketPulse)', () => {
    expect(formatPositionSymbol(FRONT, 'MCX')).toBe('CRUDEOIL');
  });

  it('back-month MCX future shows the dot-suffixed virtual root', () => {
    expect(formatPositionSymbol(BACK, 'MCX')).toBe('CRUDEOIL.NEXT');
  });

  it('far-month MCX future (no virtual slot) falls through to the hyphenated formatter', () => {
    const v = formatPositionSymbol('CRUDEOIL26AUGFUT', 'MCX');
    expect(v).not.toBe('CRUDEOIL');
    expect(v.length).toBeGreaterThan(0);
  });

  it('a non-MCX/CDS symbol (e.g. NFO option) always uses the hyphenated formatter', () => {
    const v = formatPositionSymbol('NIFTY26JUN24000CE', 'NFO');
    expect(v).not.toBe('NIFTY');
    expect(v.length).toBeGreaterThan(0);
  });

  it('empty/null contract returns an empty string, never throws', () => {
    expect(formatPositionSymbol('', 'MCX')).toBe('');
    expect(formatPositionSymbol(null, 'MCX')).toBe('');
    expect(() => formatPositionSymbol(undefined, 'MCX')).not.toThrow();
  });

  it('exchange defaults to empty string when omitted (non-MCX path)', () => {
    expect(() => formatPositionSymbol(FRONT)).not.toThrow();
  });
});
