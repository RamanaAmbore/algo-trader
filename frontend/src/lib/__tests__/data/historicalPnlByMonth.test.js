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
  cumulativeByMonth,
  HIST_PNL_SEGMENTS,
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
    cells: [], segment_cells: [], accounts: [], months: [],
    available_accounts: [], available_months: [],
    month_totals: {}, account_totals: {}, grand_total: 0,
    net_month_totals: {}, net_account_totals: {}, grand_net_total: null,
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
      segment_cells: 'also-not-an-array',
      accounts: ['Z1####'],
      months: null,
      available_accounts: ['Z1####', 'Z2####'],
      available_months: undefined,
      month_totals: 'bad',
      account_totals: { 'Z1####': 100 },
      grand_total: 'NaN-ish',
    });
    expect(out.cells).toEqual([]);
    expect(out.segment_cells).toEqual([]);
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
      segment_cells: [{ account: 'Z1####', month: '2026-10', segment: 'commodities', realized_pnl: 50000 }],
      accounts: ['Z1####'],
      months: ['2026-10'],
      available_accounts: ['Z1####', 'Z2####'],
      available_months: ['2026-10', '2026-11'],
      month_totals: { '2026-10': 50000 },
      account_totals: { 'Z1####': 50000 },
      grand_total: 50000,
      net_month_totals: { '2026-10': 49500 },
      net_account_totals: { 'Z1####': 49500 },
      grand_net_total: 49500,
    };
    expect(normalizePnlByAccountMonthResponse(resp)).toEqual(resp);
  });

  it('a genuine grand_total of 0.0 survives (is finite, not falsy-coerced away)', () => {
    const out = normalizePnlByAccountMonthResponse({ grand_total: 0 });
    expect(out.grand_total).toBe(0);
  });

  it('a genuine grand_net_total of 0.0 survives (is finite, not falsy-coerced away)', () => {
    const out = normalizePnlByAccountMonthResponse({ grand_net_total: 0 });
    expect(out.grand_net_total).toBe(0);
  });

  it('a real null grand_net_total (all-or-nothing rule) is preserved, not coerced to 0', () => {
    const out = normalizePnlByAccountMonthResponse({ grand_total: 50000, grand_net_total: null });
    expect(out.grand_net_total).toBeNull();
  });

  it('a malformed net_month_totals/net_account_totals degrades to its own empty default', () => {
    const out = normalizePnlByAccountMonthResponse({
      net_month_totals: 'not-an-object', net_account_totals: 123,
    });
    expect(out.net_month_totals).toEqual({});
    expect(out.net_account_totals).toEqual({});
  });
});

describe('buildPivotRows', () => {
  it('returns no rows for a null/empty response', () => {
    expect(buildPivotRows(null)).toEqual({
      monthRows: [], accounts: [], accountSegmentTotals: {},
      // No accounts to sum across → each segment's grand total is
      // null (nothing contributed), not 0 and not omitted.
      grandTotalBySegment: { commodities: null, derivatives: null, equity: null },
    });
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

  // ── Net Total (2026-11-28, Gross/Net Historical Performance
  // columns) ─────────────────────────────────────────────────────────

  it('netTotal: a present net_month_totals entry (including a real 0) renders through', () => {
    const resp = {
      cells: [{ account: 'Z1####', month: '2026-10', realized_pnl: 50000 }],
      accounts: ['Z1####'], months: ['2026-10'],
      available_accounts: ['Z1####'], available_months: ['2026-10'],
      month_totals: { '2026-10': 50000 }, account_totals: { 'Z1####': 50000 }, grand_total: 50000,
      net_month_totals: { '2026-10': 48500 },
      net_account_totals: { 'Z1####': 48500 }, grand_net_total: 48500,
    };
    const { monthRows } = buildPivotRows(resp);
    expect(monthRows[0].netTotal).toBe(48500);
  });

  it('netTotal: a genuine zero net survives (is not confused with "absent")', () => {
    const resp = {
      cells: [{ account: 'Z1####', month: '2026-10', realized_pnl: 500 }],
      accounts: ['Z1####'], months: ['2026-10'],
      available_accounts: ['Z1####'], available_months: ['2026-10'],
      month_totals: { '2026-10': 500 }, account_totals: { 'Z1####': 500 }, grand_total: 500,
      net_month_totals: { '2026-10': 0 },
      net_account_totals: { 'Z1####': 0 }, grand_net_total: 0,
    };
    const { monthRows } = buildPivotRows(resp);
    expect(monthRows[0].netTotal).toBe(0);
  });

  it('netTotal: absent from net_month_totals (all-or-nothing rule) renders null, not Gross', () => {
    const resp = {
      cells: [{ account: 'Z1####', month: '2026-10', realized_pnl: 50000 }],
      accounts: ['Z1####'], months: ['2026-10'],
      available_accounts: ['Z1####'], available_months: ['2026-10'],
      month_totals: { '2026-10': 50000 }, account_totals: { 'Z1####': 50000 }, grand_total: 50000,
      // No net_month_totals entry for this month at all — charges not
      // yet synced for it.
      net_month_totals: {}, net_account_totals: {}, grand_net_total: null,
    };
    const { monthRows } = buildPivotRows(resp);
    expect(monthRows[0].netTotal).toBeNull();
    expect(monthRows[0].netTotal).not.toBe(monthRows[0].monthTotal);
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
  // ── segment breakdown (2026-11-28, operator-chosen "Option A" —
  // segment columns, not a picker) ──────────────────────────────────

  it('cellsByAccountSegment: a present segment cell with a real value of 0 renders as 0', () => {
    const resp = {
      cells: [{ account: 'Z1####', month: '2026-10', realized_pnl: 0 }],
      segment_cells: [{ account: 'Z1####', month: '2026-10', segment: 'equity', realized_pnl: 0 }],
      accounts: ['Z1####'], months: ['2026-10'],
      available_accounts: ['Z1####'], available_months: ['2026-10'],
      month_totals: { '2026-10': 0 }, account_totals: { 'Z1####': 0 }, grand_total: 0,
    };
    const { monthRows } = buildPivotRows(resp);
    expect(monthRows[0].cellsByAccountSegment['Z1####'].equity).toBe(0);
    // Segments the response never mentions for this account/month stay null.
    expect(monthRows[0].cellsByAccountSegment['Z1####'].commodities).toBeNull();
    expect(monthRows[0].cellsByAccountSegment['Z1####'].derivatives).toBeNull();
  });

  it('cellsByAccountSegment: an absent (account, segment, month) combination renders null', () => {
    const resp = {
      cells: [{ account: 'Z1####', month: '2026-10', realized_pnl: 10000 }],
      segment_cells: [{ account: 'Z1####', month: '2026-10', segment: 'derivatives', realized_pnl: 10000 }],
      accounts: ['Z1####'], months: ['2026-10'],
      available_accounts: ['Z1####'], available_months: ['2026-10'],
      month_totals: { '2026-10': 10000 }, account_totals: { 'Z1####': 10000 }, grand_total: 10000,
    };
    const { monthRows } = buildPivotRows(resp);
    expect(monthRows[0].cellsByAccountSegment['Z1####'].derivatives).toBe(10000);
    expect(monthRows[0].cellsByAccountSegment['Z1####'].commodities).toBeNull();
    expect(monthRows[0].cellsByAccountSegment['Z1####'].equity).toBeNull();
  });

  it('segment_cells for the same (account, month) sum to the combined cellsByAccount value', () => {
    const resp = {
      cells: [{ account: 'Z1####', month: '2026-10', realized_pnl: 36000 }],
      segment_cells: [
        { account: 'Z1####', month: '2026-10', segment: 'commodities', realized_pnl: 30000 },
        { account: 'Z1####', month: '2026-10', segment: 'derivatives', realized_pnl: 5000 },
        { account: 'Z1####', month: '2026-10', segment: 'equity', realized_pnl: 1000 },
      ],
      accounts: ['Z1####'], months: ['2026-10'],
      available_accounts: ['Z1####'], available_months: ['2026-10'],
      month_totals: { '2026-10': 36000 }, account_totals: { 'Z1####': 36000 }, grand_total: 36000,
    };
    const { monthRows } = buildPivotRows(resp);
    const bySeg = monthRows[0].cellsByAccountSegment['Z1####'];
    const sum = HIST_PNL_SEGMENTS.reduce((s, seg) => s + (bySeg[seg] ?? 0), 0);
    expect(sum).toBe(monthRows[0].cellsByAccount['Z1####']);
  });

  it('monthTotalBySegment sums that segment ACROSS accounts for the month — partial sum, not all-or-nothing', () => {
    const resp = {
      cells: [
        { account: 'Z1####', month: '2026-10', realized_pnl: 30000 },
        { account: 'Z2####', month: '2026-10', realized_pnl: 9000 },
      ],
      segment_cells: [
        { account: 'Z1####', month: '2026-10', segment: 'commodities', realized_pnl: 30000 },
        { account: 'Z2####', month: '2026-10', segment: 'commodities', realized_pnl: 9000 },
        // Z1#### only — Z2#### has no derivatives cell this month.
        { account: 'Z1####', month: '2026-10', segment: 'derivatives', realized_pnl: 500 },
      ],
      accounts: ['Z1####', 'Z2####'], months: ['2026-10'],
      available_accounts: ['Z1####', 'Z2####'], available_months: ['2026-10'],
      month_totals: { '2026-10': 39000 },
      account_totals: { 'Z1####': 30000, 'Z2####': 9000 }, grand_total: 39000,
    };
    const { monthRows } = buildPivotRows(resp);
    expect(monthRows[0].monthTotalBySegment.commodities).toBe(39000);
    // Partial sum: Z1#### alone contributes, Z2####'s absence doesn't
    // zero this out or make it null.
    expect(monthRows[0].monthTotalBySegment.derivatives).toBe(500);
    // No account contributed an equity cell this month → null, not 0.
    expect(monthRows[0].monthTotalBySegment.equity).toBeNull();
  });

  it('accountSegmentTotals sums that account+segment ACROSS months', () => {
    const resp = {
      cells: [
        { account: 'Z1####', month: '2026-10', realized_pnl: 30000 },
        { account: 'Z1####', month: '2026-11', realized_pnl: 5000 },
      ],
      segment_cells: [
        { account: 'Z1####', month: '2026-10', segment: 'commodities', realized_pnl: 30000 },
        { account: 'Z1####', month: '2026-11', segment: 'commodities', realized_pnl: 5000 },
      ],
      accounts: ['Z1####'], months: ['2026-10', '2026-11'],
      available_accounts: ['Z1####'], available_months: ['2026-10', '2026-11'],
      month_totals: { '2026-10': 30000, '2026-11': 5000 },
      account_totals: { 'Z1####': 35000 }, grand_total: 35000,
    };
    const { accountSegmentTotals } = buildPivotRows(resp);
    expect(accountSegmentTotals['Z1####'].commodities).toBe(35000);
    // No row ever carried a derivatives/equity segment_cell for this
    // account → null, never a fabricated 0.
    expect(accountSegmentTotals['Z1####'].derivatives).toBeNull();
    expect(accountSegmentTotals['Z1####'].equity).toBeNull();
  });

  it('grandTotalBySegment sums accountSegmentTotals across every account', () => {
    const resp = {
      cells: [
        { account: 'Z1####', month: '2026-10', realized_pnl: 30000 },
        { account: 'Z2####', month: '2026-10', realized_pnl: 9000 },
      ],
      segment_cells: [
        { account: 'Z1####', month: '2026-10', segment: 'commodities', realized_pnl: 30000 },
        { account: 'Z2####', month: '2026-10', segment: 'commodities', realized_pnl: 9000 },
      ],
      accounts: ['Z1####', 'Z2####'], months: ['2026-10'],
      available_accounts: ['Z1####', 'Z2####'], available_months: ['2026-10'],
      month_totals: { '2026-10': 39000 },
      account_totals: { 'Z1####': 30000, 'Z2####': 9000 }, grand_total: 39000,
    };
    const { grandTotalBySegment } = buildPivotRows(resp);
    expect(grandTotalBySegment.commodities).toBe(39000);
    expect(grandTotalBySegment.derivatives).toBeNull();
  });
});

describe('cumulativeByMonth', () => {
  it('returns an empty array for no rows', () => {
    expect(cumulativeByMonth([], 'monthTotal')).toEqual([]);
  });

  it('accumulates a real value forward, running total', () => {
    const rows = [{ monthTotal: 50000 }, { monthTotal: -11000 }, { monthTotal: 9000 }];
    expect(cumulativeByMonth(rows, 'monthTotal')).toEqual([50000, 39000, 48000]);
  });

  it('a null row does not add to the running total — it carries forward unchanged', () => {
    const rows = [{ monthTotal: 50000 }, { monthTotal: null }, { monthTotal: 9000 }];
    expect(cumulativeByMonth(rows, 'monthTotal')).toEqual([50000, 50000, 59000]);
  });

  it('stays null until the first real value is seen — a leading null never reads as a confirmed 0', () => {
    const rows = [{ monthTotal: null }, { monthTotal: null }, { monthTotal: 5000 }];
    expect(cumulativeByMonth(rows, 'monthTotal')).toEqual([null, null, 5000]);
  });

  it('a genuine 0.0 value IS a real value and counts toward "seen"', () => {
    const rows = [{ monthTotal: 0 }, { monthTotal: null }, { monthTotal: 100 }];
    expect(cumulativeByMonth(rows, 'monthTotal')).toEqual([0, 0, 100]);
  });

  it('works for an arbitrary key, not just monthTotal — e.g. a future net-P&L field', () => {
    const rows = [{ net: 1000 }, { net: -200 }];
    expect(cumulativeByMonth(rows, 'net')).toEqual([1000, 800]);
  });

  it('every row still null when no row ever has a real value', () => {
    const rows = [{ monthTotal: null }, { monthTotal: undefined }, {}];
    expect(cumulativeByMonth(rows, 'monthTotal')).toEqual([null, null, null]);
  });

  it('Cum. Net (2026-11-28): a month with unconfirmed Net (null, all-or-nothing rule) freezes the running total, not a reset to zero', () => {
    const rows = [
      { netTotal: 48500 }, { netTotal: null }, { netTotal: -2000 },
    ];
    expect(cumulativeByMonth(rows, 'netTotal')).toEqual([48500, 48500, 46500]);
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
