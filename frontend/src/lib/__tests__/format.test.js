import { describe, it, expect } from 'vitest';
import {
  priceFmt,
  aggCompact,
  qtyFmt,
  directional,
  fmtPctScaled,
  fmtPctFraction,
  ltpDayClass,
  signCls,
  inrCompact,
} from '$lib/format.js';

// ── priceFmt ────────────────────────────────────────────────────────────────

describe('priceFmt', () => {
  it('formats small prices with 2 decimals', () => {
    expect(priceFmt(552.30)).toBe('552.30');
  });

  it('formats large prices with 2 decimals (always 2dp)', () => {
    expect(priceFmt(22000)).toBe('22,000.00');
  });

  it('formats negative prices', () => {
    expect(priceFmt(-50.5)).toBe('-50.50');
  });

  it('formats zero', () => {
    expect(priceFmt(0)).toBe('0.00');
  });

  it('returns em-dash for null', () => {
    expect(priceFmt(null)).toBe('—');
  });

  it('returns em-dash for undefined', () => {
    expect(priceFmt(undefined)).toBe('—');
  });

  it('returns em-dash for NaN', () => {
    expect(priceFmt(NaN)).toBe('—');
  });

  it('returns em-dash for Infinity', () => {
    expect(priceFmt(Infinity)).toBe('—');
  });

  it('returns em-dash for -Infinity', () => {
    expect(priceFmt(-Infinity)).toBe('—');
  });
});

// ── aggCompact ──────────────────────────────────────────────────────────────

describe('aggCompact', () => {
  // < 1K — applies decimal rule (|v| < 100 → 2dp, |v| ≥ 100 → 0dp)
  it('< 100 uses decimal rule (2dp)', () => {
    expect(aggCompact(50)).toBe('50.00');
  });

  it('≥ 100 and < 1K uses decimal rule (0dp, no suffix)', () => {
    expect(aggCompact(500)).toBe('500');
  });

  it('< 100, negative', () => {
    expect(aggCompact(-50)).toBe('-50.00');
  });

  it('≥ 100 and < 1K, negative', () => {
    expect(aggCompact(-500)).toBe('-500');
  });

  // 1K–1L range → "K" suffix (rounded, no decimal)
  it('1000 → "1K"', () => {
    expect(aggCompact(1000)).toBe('1K');
  });

  it('1500 → "2K" (rounded)', () => {
    expect(aggCompact(1500)).toBe('2K');
  });

  it('negative 1000 → "-1K"', () => {
    expect(aggCompact(-1000)).toBe('-1K');
  });

  // 1L–1Cr range → "X.XXL"
  it('100000 → "1.00L"', () => {
    expect(aggCompact(100000)).toBe('1.00L');
  });

  it('150000 → "1.50L"', () => {
    expect(aggCompact(150000)).toBe('1.50L');
  });

  it('negative lakh', () => {
    expect(aggCompact(-100000)).toBe('-1.00L');
  });

  // ≥ 1Cr → "X.XXC"
  it('10000000 → "1.00C"', () => {
    expect(aggCompact(10000000)).toBe('1.00C');
  });

  it('25000000 → "2.50C"', () => {
    expect(aggCompact(25000000)).toBe('2.50C');
  });

  it('negative crore', () => {
    expect(aggCompact(-10000000)).toBe('-1.00C');
  });

  // Edge cases
  it('zero → "0.00"', () => {
    expect(aggCompact(0)).toBe('0.00');
  });

  it('null → "—"', () => {
    expect(aggCompact(null)).toBe('—');
  });

  it('NaN → "—"', () => {
    expect(aggCompact(NaN)).toBe('—');
  });

  it('Infinity → "—"', () => {
    expect(aggCompact(Infinity)).toBe('—');
  });
});

// ── qtyFmt ──────────────────────────────────────────────────────────────────

describe('qtyFmt', () => {
  it('formats integer qty', () => {
    expect(qtyFmt(100)).toBe('100');
  });

  it('rounds fractional quantities', () => {
    expect(qtyFmt(100.7)).toBe('101');
  });

  it('formats large qty with Indian grouping', () => {
    expect(qtyFmt(150432)).toBe('1,50,432');
  });

  it('zero', () => {
    expect(qtyFmt(0)).toBe('0');
  });

  it('negative qty', () => {
    expect(qtyFmt(-50)).toBe('-50');
  });

  it('null → "—"', () => {
    expect(qtyFmt(null)).toBe('—');
  });

  it('NaN → "—"', () => {
    expect(qtyFmt(NaN)).toBe('—');
  });
});

// ── directional ─────────────────────────────────────────────────────────────

describe('directional', () => {
  it('long position passes through positive value', () => {
    expect(directional(1.5, 10)).toBe(1.5);
  });

  it('no position (netQty=0) passes through value', () => {
    expect(directional(1.5, 0)).toBe(1.5);
  });

  it('short position negates positive value', () => {
    expect(directional(1.5, -5)).toBe(-1.5);
  });

  it('short position negates a negative value (double-negate → positive)', () => {
    expect(directional(-2.0, -5)).toBe(2.0);
  });

  it('null value returns null', () => {
    expect(directional(null, 10)).toBeNull();
  });

  it('undefined value returns undefined', () => {
    expect(directional(undefined, 10)).toBeUndefined();
  });

  it('NaN value is returned as-is (non-finite pass-through)', () => {
    expect(directional(NaN, 10)).toBeNaN();
  });

  it('zero value, short position → -0 (IEEE 754 negation of 0)', () => {
    // -Number(0) is -0 in IEEE 754; Object.is distinguishes -0 from +0
    const result = directional(0, -5);
    expect(Object.is(result, -0)).toBe(true);
  });
});

// ── fmtPctScaled ────────────────────────────────────────────────────────────

describe('fmtPctScaled', () => {
  it('5.0 → "5.00%"', () => {
    expect(fmtPctScaled(5.0)).toBe('5.00%');
  });

  it('precision override: 5.0, decimals=1 → "5.0%"', () => {
    expect(fmtPctScaled(5.0, 1)).toBe('5.0%');
  });

  it('signed=true, positive: +5.0%', () => {
    expect(fmtPctScaled(5.0, 1, true)).toBe('+5.0%');
  });

  it('signed=true, zero: +0.0%', () => {
    expect(fmtPctScaled(0, 1, true)).toBe('+0.0%');
  });

  it('signed=true, negative: no double sign', () => {
    expect(fmtPctScaled(-3.5, 1, true)).toBe('-3.5%');
  });

  it('large value uses 0dp via decimal rule', () => {
    expect(fmtPctScaled(120)).toBe('120%');
  });

  it('null → "—"', () => {
    expect(fmtPctScaled(null)).toBe('—');
  });

  it('NaN → "—"', () => {
    expect(fmtPctScaled(NaN)).toBe('—');
  });
});

// ── fmtPctFraction ──────────────────────────────────────────────────────────

describe('fmtPctFraction', () => {
  it('0.05 → "5.00%"', () => {
    expect(fmtPctFraction(0.05)).toBe('5.00%');
  });

  it('0 → "0.00%"', () => {
    expect(fmtPctFraction(0)).toBe('0.00%');
  });

  it('precision override: 0.05, decimals=1 → "5.0%"', () => {
    expect(fmtPctFraction(0.05, 1)).toBe('5.0%');
  });

  it('signed=true, positive fraction', () => {
    expect(fmtPctFraction(0.05, 1, true)).toBe('+5.0%');
  });

  it('negative fraction', () => {
    expect(fmtPctFraction(-0.03, 1)).toBe('-3.0%');
  });

  it('null → "—"', () => {
    expect(fmtPctFraction(null)).toBe('—');
  });
});

// ── ltpDayClass ─────────────────────────────────────────────────────────────

describe('ltpDayClass', () => {
  // Flat: null, undefined, 0, NaN, ±Infinity
  it('null → ltp-day-flat', () => {
    expect(ltpDayClass(null)).toBe('ltp-day-flat');
  });

  it('undefined → ltp-day-flat', () => {
    expect(ltpDayClass(undefined)).toBe('ltp-day-flat');
  });

  it('0 → ltp-day-flat', () => {
    expect(ltpDayClass(0)).toBe('ltp-day-flat');
  });

  it('NaN → ltp-day-flat', () => {
    expect(ltpDayClass(NaN)).toBe('ltp-day-flat');
  });

  it('Infinity → ltp-day-flat', () => {
    expect(ltpDayClass(Infinity)).toBe('ltp-day-flat');
  });

  it('-Infinity → ltp-day-flat', () => {
    expect(ltpDayClass(-Infinity)).toBe('ltp-day-flat');
  });

  // Positive — all magnitudes return ltp-day-pos
  it('small positive 0.3% → ltp-day-pos', () => {
    expect(ltpDayClass(0.3)).toBe('ltp-day-pos');
  });

  it('positive 1.0% → ltp-day-pos', () => {
    expect(ltpDayClass(1.0)).toBe('ltp-day-pos');
  });

  it('large positive 5.0% → ltp-day-pos', () => {
    expect(ltpDayClass(5.0)).toBe('ltp-day-pos');
  });

  it('extreme positive 50.0% → ltp-day-pos', () => {
    expect(ltpDayClass(50.0)).toBe('ltp-day-pos');
  });

  // Negative — all magnitudes return ltp-day-neg
  it('small negative -0.3% → ltp-day-neg', () => {
    expect(ltpDayClass(-0.3)).toBe('ltp-day-neg');
  });

  it('negative -1.0% → ltp-day-neg', () => {
    expect(ltpDayClass(-1.0)).toBe('ltp-day-neg');
  });

  it('large negative -5.0% → ltp-day-neg', () => {
    expect(ltpDayClass(-5.0)).toBe('ltp-day-neg');
  });

  it('extreme negative -50.0% → ltp-day-neg', () => {
    expect(ltpDayClass(-50.0)).toBe('ltp-day-neg');
  });
});

// ── signCls (2026-11-29 audit addition) ─────────────────────────────────────

describe('signCls', () => {
  const classes = { pos: 'cell-pos', neg: 'cell-neg', flat: 'cell-flat' };

  it('positive → pos', () => {
    expect(signCls(5, classes)).toBe('cell-pos');
  });
  it('negative → neg', () => {
    expect(signCls(-5, classes)).toBe('cell-neg');
  });
  it('zero → flat (not pos)', () => {
    expect(signCls(0, classes)).toBe('cell-flat');
  });
  it('null/undefined → flat', () => {
    expect(signCls(null, classes)).toBe('cell-flat');
    expect(signCls(undefined, classes)).toBe('cell-flat');
  });
  it('NaN/Infinity → flat', () => {
    expect(signCls(NaN, classes)).toBe('cell-flat');
    expect(signCls(Infinity, classes)).toBe('cell-flat');
    expect(signCls(-Infinity, classes)).toBe('cell-flat');
  });
  it('matches dirCls behaviour exactly when given dirCls\'s own class triple', () => {
    const dirClasses = { pos: 'cell-pos', neg: 'cell-neg', flat: 'cell-flat' };
    for (const v of [5, -5, 0, null, undefined]) {
      expect(signCls(v, dirClasses)).toBe(
        v == null ? 'cell-flat' : v > 0 ? 'cell-pos' : v < 0 ? 'cell-neg' : 'cell-flat',
      );
    }
  });
  it('honours a caller-supplied custom class triple (the whole point of this helper over dirCls)', () => {
    const custom = { pos: 'dir-gain', neg: 'dir-loss-red', flat: 'dir-flat' };
    expect(signCls(10, custom)).toBe('dir-gain');
    expect(signCls(-10, custom)).toBe('dir-loss-red');
    expect(signCls(0, custom)).toBe('dir-flat');
  });
});

// ── inrCompact (2026-11-29 audit addition) ──────────────────────────────────

describe('inrCompact', () => {
  it('null/undefined/NaN/±Infinity → "—"', () => {
    expect(inrCompact(null)).toBe('—');
    expect(inrCompact(undefined)).toBe('—');
    expect(inrCompact(NaN)).toBe('—');
    expect(inrCompact(Infinity)).toBe('—');
  });
  it('sub-1000 value uses the decimal rule (|v|<100 -> 2dp, 100<=|v|<1000 -> 0dp), ₹-prefixed', () => {
    expect(inrCompact(42)).toBe('₹42.00');
    expect(inrCompact(42.5)).toBe('₹42.50');
    expect(inrCompact(500)).toBe('₹500');
  });
  it('wraps aggCompact\'s K/L/C suffixes with a ₹ prefix', () => {
    expect(inrCompact(45_000)).toBe('₹45K');
    expect(inrCompact(150_000)).toBe('₹1.50L');
    expect(inrCompact(20_000_000)).toBe('₹2.00C');
  });
  it('negative — minus sign goes BEFORE the ₹, not between ₹ and the number', () => {
    expect(inrCompact(-150_000)).toBe('-₹1.50L');
    expect(inrCompact(-42)).toBe('-₹42.00');
  });
  it('signed: true prepends + for a positive value, never for zero or negative', () => {
    expect(inrCompact(150_000, { signed: true })).toBe('+₹1.50L');
    expect(inrCompact(-150_000, { signed: true })).toBe('-₹1.50L');
    expect(inrCompact(0, { signed: true })).toBe('₹0.00');
  });
  it('spaced: true inserts a space before a K/L/C suffix but not below the compacting threshold', () => {
    expect(inrCompact(150_000, { spaced: true })).toBe('₹ 1.50L');
    expect(inrCompact(42, { spaced: true })).toBe('₹42.00');
  });
});
