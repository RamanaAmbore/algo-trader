/**
 * navCardBreakdown.test.js — pure-function coverage for the NavCard
 * breakdown-popup row builders (`$lib/data/navCardBreakdown.js`).
 *
 * Five quality dimensions:
 *  1. SSOT   — asserts the reconciled rows' own combined sum always
 *              equals `cardTotal` (the exact invariant the popup design
 *              depends on to never drift from the already-displayed
 *              card figure).
 *  2. Perf   — pure synchronous functions, no I/O, no Svelte compiler.
 *  3. Stale  — covers the 'TOTAL' exclusion (a sentinel some source
 *              maps carry) and the null-vs-zero distinction so a
 *              genuinely-missing leg never renders as a fabricated 0.
 *  4. Reuse  — one shared outer-join helper is exercised directly, not
 *              re-implemented per test.
 *  5. UX     — the "Unattributed" reconciliation row (never silently
 *              dropping a residual) is asserted explicitly.
 */
import { describe, it, expect } from 'vitest';
import { buildTwoLegAccountRows, buildBreakdownRows, uppercaseKeys } from '$lib/data/navCardBreakdown.js';

describe('uppercaseKeys', () => {
  it('uppercases every key', () => {
    expect(uppercaseKeys({ z1: 10, Z2: 20 })).toEqual({ Z1: 10, Z2: 20 });
  });

  it('sums colliding keys that uppercase to the same account, never drops one', () => {
    expect(uppercaseKeys({ z1: 10, Z1: 5 })).toEqual({ Z1: 15 });
  });

  it('degrades null/undefined to {}, never throws', () => {
    expect(uppercaseKeys(null)).toEqual({});
    expect(uppercaseKeys(undefined)).toEqual({});
  });

  it('preserves a genuine zero value', () => {
    expect(uppercaseKeys({ z1: 0 })).toEqual({ Z1: 0 });
  });
});

describe('buildTwoLegAccountRows', () => {
  it('outer-joins accounts present in either leg — never requires both', () => {
    const { rows } = buildTwoLegAccountRows(
      { Z1: 100, Z2: 50 },
      { Z1: 10 },
    );
    expect(rows).toHaveLength(2);
    const z1 = rows.find((r) => r.account === 'Z1');
    const z2 = rows.find((r) => r.account === 'Z2');
    expect(z1).toEqual({ account: 'Z1', legA: 100, legB: 10, combined: 110 });
    // Z2 has no legB entry at all — combined still sums the present leg,
    // legB stays null (never coerced to 0 and hidden).
    expect(z2).toEqual({ account: 'Z2', legA: 50, legB: null, combined: 50 });
  });

  it('both legs null for an account (should not happen via outer-join, but defends combined=null when it does)', () => {
    const { rows } = buildTwoLegAccountRows({ Z1: null }, {});
    expect(rows).toEqual([{ account: 'Z1', legA: null, legB: null, combined: null }]);
  });

  it('excludes the TOTAL sentinel key by default', () => {
    const { rows, combinedSum } = buildTwoLegAccountRows(
      { Z1: 100, TOTAL: 100 },
      { Z1: 10, TOTAL: 10 },
    );
    expect(rows).toHaveLength(1);
    expect(rows[0].account).toBe('Z1');
    expect(combinedSum).toBe(110);
  });

  it('a real confirmed-zero leg value renders as 0, not null', () => {
    const { rows } = buildTwoLegAccountRows({ Z1: 0 }, { Z1: 5 });
    expect(rows[0].legA).toBe(0);
    expect(rows[0].combined).toBe(5);
  });

  it('respects custom legAKey/legBKey field names', () => {
    const { rows } = buildTwoLegAccountRows(
      { Z1: 10 }, { Z1: 20 },
      { legAKey: 'historical', legBKey: 'todayClosed' },
    );
    expect(rows[0]).toEqual({ account: 'Z1', historical: 10, todayClosed: 20, combined: 30 });
  });

  it('respects a custom exclude list', () => {
    const { rows } = buildTwoLegAccountRows(
      { Z1: 10, FOO: 5 }, {},
      { exclude: ['FOO'] },
    );
    expect(rows.map((r) => r.account)).toEqual(['Z1']);
  });

  it('null/undefined leg maps degrade to an empty outer-join, never throw', () => {
    expect(buildTwoLegAccountRows(null, undefined)).toEqual({ rows: [], combinedSum: 0 });
  });

  it('sorts rows by account ascending', () => {
    const { rows } = buildTwoLegAccountRows({ Z2: 1, Z1: 1, Z3: 1 }, {});
    expect(rows.map((r) => r.account)).toEqual(['Z1', 'Z2', 'Z3']);
  });
});

describe('buildBreakdownRows — card-total reconciliation', () => {
  it('returns total:null and the bare rows when cardTotal is null (genuinely unknown)', () => {
    const { rows, total } = buildBreakdownRows({ Z1: 10 }, { Z1: 5 }, null);
    expect(total).toBeNull();
    expect(rows).toEqual([{ account: 'Z1', legA: 10, legB: 5, combined: 15 }]);
  });

  it('no Unattributed row when the per-account rows already sum to cardTotal', () => {
    const { rows, total } = buildBreakdownRows({ Z1: 10, Z2: 20 }, {}, 30);
    expect(total).toBe(30);
    expect(rows).toHaveLength(2);
    expect(rows.some((r) => r.account === 'Unattributed')).toBe(false);
  });

  it('appends an Unattributed row carrying the exact residual when rows under-count the card total', () => {
    // e.g. a source row with no account field contributed to cardTotal
    // but was never bucketed into either leg map.
    const { rows, total } = buildBreakdownRows({ Z1: 10 }, {}, 30);
    expect(total).toBe(30);
    const unattributed = rows.find((r) => r.account === 'Unattributed');
    expect(unattributed).toEqual({ account: 'Unattributed', legA: null, legB: null, combined: 20 });
    // SSOT invariant: the full row set (real accounts + reconciliation
    // row) always sums to cardTotal — this is the entire point of the
    // design (popup rows can never silently drift from the card figure).
    const sum = rows.reduce((s, r) => s + (r.combined ?? 0), 0);
    expect(sum).toBeCloseTo(total, 6);
  });

  it('appends a negative Unattributed row when rows over-count the card total', () => {
    const { rows, total } = buildBreakdownRows({ Z1: 50 }, {}, 30);
    const unattributed = rows.find((r) => r.account === 'Unattributed');
    expect(unattributed.combined).toBeCloseTo(-20, 6);
    const sum = rows.reduce((s, r) => s + (r.combined ?? 0), 0);
    expect(sum).toBeCloseTo(total, 6);
  });

  it('a sub-epsilon rounding residual does not spawn a spurious Unattributed row', () => {
    const { rows } = buildBreakdownRows({ Z1: 10.004 }, {}, 10.005);
    expect(rows.some((r) => r.account === 'Unattributed')).toBe(false);
  });

  it('every real-data case in this file sums to cardTotal when cardTotal is non-null', () => {
    const cases = [
      { legA: { Z1: 100, Z2: -40 }, legB: { Z1: 10, Z3: 5 }, cardTotal: 75 },
      { legA: {}, legB: {}, cardTotal: 0 },
      { legA: { Z1: 0 }, legB: { Z1: 0 }, cardTotal: 0 },
    ];
    for (const { legA, legB, cardTotal } of cases) {
      const { rows, total } = buildBreakdownRows(legA, legB, cardTotal);
      const sum = rows.reduce((s, r) => s + (r.combined ?? 0), 0);
      expect(sum).toBeCloseTo(/** @type {number} */ (total), 6);
    }
  });
});
