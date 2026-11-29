/**
 * historicalPnlByMonth.test.js — Vitest unit tests for
 * $lib/data/historicalPnlByMonth.js, the pure helpers backing the
 * "Historical Performance" container on the public /performance page.
 *
 * Five quality dimensions:
 *  1. SSOT   — imports and exercises the real shipped helper functions.
 *  2. Perf   — pure synchronous logic, no I/O.
 *  3. Stale  — buildPnlByAccountMonthParams never emits an empty/
 *              undefined key; normalizePnlByAccountMonthResponse never
 *              throws on a malformed/absent response.
 *  4. Reuse  — one param builder, one response normalizer, one pivot
 *              builder, one month-label formatter — shared by the real
 *              fetch call and these tests.
 *  5. UX     — the single most important invariant for this surface:
 *              an ABSENT (account, month) cell renders as null (→ '—'
 *              at the UI layer), while a genuine realized_pnl of 0.0
 *              renders as 0 — never confused with each other.
 */

import { describe, it, expect } from 'vitest';
import {
  buildPnlByAccountMonthParams,
  normalizePnlByAccountMonthResponse,
  buildPivotRows,
  formatMonthLabel,
} from '$lib/data/historicalPnlByMonth.js';

describe('buildPnlByAccountMonthParams', () => {
  it('returns an empty object when no filters are set', () => {
    expect(buildPnlByAccountMonthParams({})).toEqual({});
    expect(buildPnlByAccountMonthParams()).toEqual({});
  });

  it('omits an empty accounts array', () => {
    expect(buildPnlByAccountMonthParams({ accounts: [] })).toEqual({});
  });

  it('omits an empty months array', () => {
    expect(buildPnlByAccountMonthParams({ months: [] })).toEqual({});
  });

  it('omits undefined/null arrays', () => {
    expect(buildPnlByAccountMonthParams({ accounts: undefined, months: null })).toEqual({});
  });

  it('comma-joins a single-value accounts array', () => {
    expect(buildPnlByAccountMonthParams({ accounts: ['Z1####'] })).toEqual({ accounts: 'Z1####' });
  });

  it('comma-joins a multi-value accounts array', () => {
    expect(buildPnlByAccountMonthParams({ accounts: ['Z1####', 'Z2####'] }))
      .toEqual({ accounts: 'Z1####,Z2####' });
  });

  it('comma-joins a multi-value months array', () => {
    expect(buildPnlByAccountMonthParams({ months: ['2026-10', '2026-11'] }))
      .toEqual({ months: '2026-10,2026-11' });
  });

  it('builds both params together when both filters are set', () => {
    expect(buildPnlByAccountMonthParams({ accounts: ['Z1####'], months: ['2026-10'] }))
      .toEqual({ accounts: 'Z1####', months: '2026-10' });
  });
});

describe('normalizePnlByAccountMonthResponse', () => {
  const EMPTY_SHAPE = {
    cells: [], accounts: [], months: [],
    available_accounts: [], available_months: [],
    month_totals: {}, account_totals: {}, grand_total: 0,
  };

  it('degrades to the empty shape for null/undefined input', () => {
    expect(normalizePnlByAccountMonthResponse(null)).toEqual(EMPTY_SHAPE);
    expect(normalizePnlByAccountMonthResponse(undefined)).toEqual(EMPTY_SHAPE);
  });

  it('degrades to the empty shape for a non-object input', () => {
    expect(normalizePnlByAccountMonthResponse('nope')).toEqual(EMPTY_SHAPE);
    expect(normalizePnlByAccountMonthResponse(42)).toEqual(EMPTY_SHAPE);
    expect(normalizePnlByAccountMonthResponse([])).toEqual(EMPTY_SHAPE);
  });

  it('degrades individual malformed fields to their own empty default, not the whole response', () => {
    const out = normalizePnlByAccountMonthResponse({
      cells: 'not-an-array',
      accounts: ['Z1####'],
      months: null,
      available_accounts: ['Z1####', 'Z2####'],
      available_months: undefined,
      month_totals: 'bad',
      account_totals: { 'Z1####': 100 },
      grand_total: 'NaN-ish',
    });
    expect(out.cells).toEqual([]);
    expect(out.accounts).toEqual(['Z1####']);
    expect(out.months).toEqual([]);
    expect(out.available_accounts).toEqual(['Z1####', 'Z2####']);
    expect(out.available_months).toEqual([]);
    expect(out.month_totals).toEqual({});
    expect(out.account_totals).toEqual({ 'Z1####': 100 });
    expect(out.grand_total).toBe(0);
  });

  it('passes a well-formed response through unchanged', () => {
    const resp = {
      cells: [{ account: 'Z1####', month: '2026-10', realized_pnl: 50000 }],
      accounts: ['Z1####'],
      months: ['2026-10'],
      available_accounts: ['Z1####', 'Z2####'],
      available_months: ['2026-10', '2026-11'],
      month_totals: { '2026-10': 50000 },
      account_totals: { 'Z1####': 50000 },
      grand_total: 50000,
    };
    expect(normalizePnlByAccountMonthResponse(resp)).toEqual(resp);
  });

  it('a genuine grand_total of 0.0 survives (is finite, not falsy-coerced away)', () => {
    const out = normalizePnlByAccountMonthResponse({ grand_total: 0 });
    expect(out.grand_total).toBe(0);
  });
});

describe('buildPivotRows', () => {
  it('returns no rows for a null/empty response', () => {
    expect(buildPivotRows(null)).toEqual({ monthRows: [], accounts: [] });
  });

  it('a present cell with a real value of 0 renders as 0, not null', () => {
    const resp = {
      cells: [{ account: 'Z1####', month: '2026-10', realized_pnl: 0 }],
      accounts: ['Z1####'],
      months: ['2026-10'],
      available_accounts: ['Z1####'],
      available_months: ['2026-10'],
      month_totals: { '2026-10': 0 },
      account_totals: { 'Z1####': 0 },
      grand_total: 0,
    };
    const { monthRows } = buildPivotRows(resp);
    expect(monthRows).toHaveLength(1);
    expect(monthRows[0].cellsByAccount['Z1####']).toBe(0);
    expect(monthRows[0].monthTotal).toBe(0);
  });

  it('an absent (account, month) pair renders as null (never 0, never fabricated)', () => {
    const resp = {
      cells: [{ account: 'Z1####', month: '2026-10', realized_pnl: 50000 }],
      // Z2#### has no cell for 2026-10 — it exists as a column (present
      // in a DIFFERENT month) but is absent for THIS month.
      accounts: ['Z1####', 'Z2####'],
      months: ['2026-10'],
      available_accounts: ['Z1####', 'Z2####'],
      available_months: ['2026-10'],
      month_totals: { '2026-10': 50000 },
      account_totals: { 'Z1####': 50000, 'Z2####': 0 },
      grand_total: 50000,
    };
    const { monthRows } = buildPivotRows(resp);
    expect(monthRows[0].cellsByAccount['Z1####']).toBe(50000);
    expect(monthRows[0].cellsByAccount['Z2####']).toBeNull();
  });

  it('a month with no month_totals entry renders monthTotal as null, defensively', () => {
    const resp = {
      cells: [{ account: 'Z1####', month: '2026-10', realized_pnl: 50000 }],
      accounts: ['Z1####'],
      months: ['2026-10'],
      available_accounts: ['Z1####'],
      available_months: ['2026-10'],
      month_totals: {},
      account_totals: {},
      grand_total: 0,
    };
    const { monthRows } = buildPivotRows(resp);
    expect(monthRows[0].monthTotal).toBeNull();
  });

  it('trusts the response\'s own months ordering (already ascending) rather than re-sorting', () => {
    const resp = {
      cells: [],
      accounts: [],
      // Deliberately NOT ascending here — buildPivotRows must not
      // silently re-sort; it is the backend's job to send them sorted.
      months: ['2026-11', '2026-10'],
      available_accounts: [],
      available_months: [],
      month_totals: {},
      account_totals: {},
      grand_total: 0,
    };
    const { monthRows } = buildPivotRows(resp);
    expect(monthRows.map((r) => r.month)).toEqual(['2026-11', '2026-10']);
  });

  it('passes account_totals/grand_total through via the normalized response (not re-derived)', () => {
    const resp = {
      cells: [
        { account: 'Z1####', month: '2026-10', realized_pnl: 30000 },
        { account: 'Z2####', month: '2026-10', realized_pnl: 9000 },
      ],
      accounts: ['Z1####', 'Z2####'],
      months: ['2026-10'],
      available_accounts: ['Z1####', 'Z2####'],
      available_months: ['2026-10'],
      month_totals: { '2026-10': 39000 },
      account_totals: { 'Z1####': 30000, 'Z2####': 9000 },
      grand_total: 39000,
    };
    const { accounts } = buildPivotRows(resp);
    expect(accounts).toEqual(['Z1####', 'Z2####']);
    expect(normalizePnlByAccountMonthResponse(resp).account_totals).toEqual({ 'Z1####': 30000, 'Z2####': 9000 });
    expect(normalizePnlByAccountMonthResponse(resp).grand_total).toBe(39000);
  });

  it('builds one row per month across multiple months', () => {
    const resp = {
      cells: [
        { account: 'Z1####', month: '2026-10', realized_pnl: 50000 },
        { account: 'Z1####', month: '2026-11', realized_pnl: -11000 },
      ],
      accounts: ['Z1####'],
      months: ['2026-10', '2026-11'],
      available_accounts: ['Z1####'],
      available_months: ['2026-10', '2026-11'],
      month_totals: { '2026-10': 50000, '2026-11': -11000 },
      account_totals: { 'Z1####': 39000 },
      grand_total: 39000,
    };
    const { monthRows } = buildPivotRows(resp);
    expect(monthRows).toHaveLength(2);
    expect(monthRows[0].cellsByAccount['Z1####']).toBe(50000);
    expect(monthRows[1].cellsByAccount['Z1####']).toBe(-11000);
  });
});

describe('formatMonthLabel', () => {
  it('formats a well-formed YYYY-MM key', () => {
    expect(formatMonthLabel('2026-04')).toBe('Apr 2026');
    expect(formatMonthLabel('2026-01')).toBe('Jan 2026');
    expect(formatMonthLabel('2026-12')).toBe('Dec 2026');
    expect(formatMonthLabel('2026-10')).toBe('Oct 2026');
  });

  it('returns the raw key unchanged for a malformed key', () => {
    expect(formatMonthLabel('not-a-month')).toBe('not-a-month');
    expect(formatMonthLabel('2026-13')).toBe('2026-13'); // out-of-range month index
    expect(formatMonthLabel('2026')).toBe('2026');
  });

  it('handles a non-string input defensively', () => {
    expect(formatMonthLabel(null)).toBe('');
    expect(formatMonthLabel(undefined)).toBe('');
  });
});
