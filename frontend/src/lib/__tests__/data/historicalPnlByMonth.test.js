/**
 * historicalPnlByMonth.test.js — Vitest unit tests for
 * $lib/data/historicalPnlByMonth.js, the pure helpers backing the
 * "Historical Performance" container on the public /performance page.
 *
 * Rewritten 2026-11-29 for the flat-table redesign (no Month picker, no
 * pivot, no Cum. Gross/Cum. Net) — see that module's own header for the
 * full contract this exercises.
 *
 * Five quality dimensions:
 *  1. SSOT   — imports and exercises the real shipped helper functions.
 *  2. Perf   — pure synchronous logic, no I/O.
 *  3. Stale  — buildPnlByAccountMonthParams never emits an empty/
 *              undefined key; normalizePnlByAccountMonthResponse never
 *              throws on a malformed/absent response.
 *  4. Reuse  — one param builder, one response normalizer, one flat-row
 *              builder, one totals-row builder, one month-label
 *              formatter — shared by the real fetch call and these
 *              tests.
 *  5. UX     — the single most important invariant for this surface:
 *              an ABSENT (account, month[, segment]) cell renders as
 *              null (→ '—' at the UI layer), while a genuine
 *              realized_pnl of 0.0 renders as 0 — never confused with
 *              each other.
 */

import { describe, it, expect } from 'vitest';
import {
  buildPnlByAccountMonthParams,
  normalizePnlByAccountMonthResponse,
  buildFlatRows,
  buildTotalsRow,
  formatMonthLabel,
  currentMonthKey,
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

  it('omits an undefined/null accounts array', () => {
    expect(buildPnlByAccountMonthParams({ accounts: undefined })).toEqual({});
    expect(buildPnlByAccountMonthParams({ accounts: null })).toEqual({});
  });

  it('comma-joins a single-value accounts array', () => {
    expect(buildPnlByAccountMonthParams({ accounts: ['Z1####'] })).toEqual({ accounts: 'Z1####' });
  });

  it('comma-joins a multi-value accounts array', () => {
    expect(buildPnlByAccountMonthParams({ accounts: ['Z1####', 'Z2####'] }))
      .toEqual({ accounts: 'Z1####,Z2####' });
  });

  it('never emits a months param — the Month picker was removed', () => {
    const out = buildPnlByAccountMonthParams({ accounts: ['Z1####'], months: ['2026-10'] });
    expect(out).toEqual({ accounts: 'Z1####' });
    expect(Object.keys(out)).toEqual(['accounts']);
  });
});

describe('normalizePnlByAccountMonthResponse', () => {
  const EMPTY_SHAPE = {
    cells: [], segment_cells: [], segment_net_cells: [], grand_net_total: null,
    net_account_totals: {},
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
      segment_net_cells: 123,
    });
    expect(out.cells).toEqual([]);
    expect(out.segment_cells).toEqual([]);
    expect(out.segment_net_cells).toEqual([]);
  });

  it('passes a well-formed response through unchanged', () => {
    const resp = {
      cells: [{ account: 'Z1####', month: '2026-10', realized_pnl: 50000 }],
      segment_cells: [{ account: 'Z1####', month: '2026-10', segment: 'commodities', realized_pnl: 50000 }],
      segment_net_cells: [{ account: 'Z1####', month: '2026-10', segment: 'commodities', realized_pnl: 48500 }],
      grand_net_total: 48500,
      net_account_totals: { 'Z1####': 48500 },
    };
    expect(normalizePnlByAccountMonthResponse(resp)).toEqual(resp);
  });

  it('ignores extra/legacy fields a stale caller or mock might still send', () => {
    const out = normalizePnlByAccountMonthResponse({
      cells: [], segment_cells: [], segment_net_cells: [],
      // Pre-redesign fields — must not resurrect anything.
      available_accounts: ['Z1####'], available_months: ['2026-10'],
      month_totals: { '2026-10': 1 }, grand_total: 1,
      net_month_totals: { '2026-10': 1 },
    });
    expect(out).toEqual({
      cells: [], segment_cells: [], segment_net_cells: [], grand_net_total: null,
      net_account_totals: {},
    });
  });

  // 2026-11-29 — grand_net_total (the server-computed firm-wide realized
  // total, across every account+month the query matched) is kept, not
  // discarded — the NAV card's new Realized/Unrealized split depends on
  // this field surviving normalization. See PerformancePage.svelte's
  // `_loadRealizedSinceInception()`.
  it('keeps a numeric grand_net_total', () => {
    const out = normalizePnlByAccountMonthResponse({
      cells: [], segment_cells: [], segment_net_cells: [], grand_net_total: -12345.67,
    });
    expect(out.grand_net_total).toBe(-12345.67);
  });

  it('keeps a genuine zero grand_net_total — never confused with absent', () => {
    const out = normalizePnlByAccountMonthResponse({
      cells: [], segment_cells: [], segment_net_cells: [], grand_net_total: 0,
    });
    expect(out.grand_net_total).toBe(0);
  });

  it('degrades a missing/non-numeric grand_net_total to null, never 0', () => {
    expect(normalizePnlByAccountMonthResponse({ cells: [] }).grand_net_total).toBeNull();
    expect(normalizePnlByAccountMonthResponse({ cells: [], grand_net_total: 'nope' }).grand_net_total).toBeNull();
    expect(normalizePnlByAccountMonthResponse({ cells: [], grand_net_total: null }).grand_net_total).toBeNull();
  });

  // 2026-12-01 — net_account_totals (backend/api/routes/history.py:
  // PnlByAccountMonthResponse.net_account_totals) now survives
  // normalization. NavCard's Realized-breakdown popup depends on this
  // field for its per-account rows — see $lib/data/navCardBreakdown.js.
  it('keeps a well-formed net_account_totals object, including a genuine zero entry', () => {
    const out = normalizePnlByAccountMonthResponse({
      cells: [], segment_cells: [], segment_net_cells: [],
      net_account_totals: { 'Z1####': 12345.6, 'Z2####': 0 },
    });
    expect(out.net_account_totals).toEqual({ 'Z1####': 12345.6, 'Z2####': 0 });
  });

  it('degrades a missing/malformed net_account_totals to {}, never throws', () => {
    expect(normalizePnlByAccountMonthResponse({ cells: [] }).net_account_totals).toEqual({});
    expect(normalizePnlByAccountMonthResponse({ cells: [], net_account_totals: 'nope' }).net_account_totals).toEqual({});
    expect(normalizePnlByAccountMonthResponse({ cells: [], net_account_totals: [] }).net_account_totals).toEqual({});
    expect(normalizePnlByAccountMonthResponse({ cells: [], net_account_totals: null }).net_account_totals).toEqual({});
  });
});

describe('buildFlatRows', () => {
  it('returns no rows for a null/empty response', () => {
    expect(buildFlatRows(null)).toEqual([]);
  });

  it('builds one row per (account, month) in cells, with total from cells directly', () => {
    const resp = {
      cells: [
        { account: 'Z1####', month: '2026-10', realized_pnl: 50000 },
        { account: 'Z1####', month: '2026-11', realized_pnl: -11000 },
      ],
      segment_cells: [], segment_net_cells: [],
    };
    const rows = buildFlatRows(resp);
    expect(rows).toHaveLength(2);
    expect(rows[0]).toMatchObject({ account: 'Z1####', month: '2026-10', total: 50000 });
    expect(rows[1]).toMatchObject({ account: 'Z1####', month: '2026-11', total: -11000 });
  });

  it('a (account, month) absent from cells never produces a row', () => {
    const resp = {
      cells: [{ account: 'Z1####', month: '2026-10', realized_pnl: 50000 }],
      // Z2#### never appears in cells at all this month.
      segment_cells: [{ account: 'Z2####', month: '2026-10', segment: 'equity', realized_pnl: 9000 }],
      segment_net_cells: [],
    };
    const rows = buildFlatRows(resp);
    expect(rows).toHaveLength(1);
    expect(rows.find((r) => r.account === 'Z2####')).toBeUndefined();
  });

  it('a genuine total of 0.0 renders as 0, not null', () => {
    const resp = {
      cells: [{ account: 'Z1####', month: '2026-10', realized_pnl: 0 }],
      segment_cells: [], segment_net_cells: [],
    };
    const rows = buildFlatRows(resp);
    expect(rows[0].total).toBe(0);
  });

  it('per-segment gross: present (including a real 0) renders through; absent renders null', () => {
    const resp = {
      cells: [{ account: 'Z1####', month: '2026-10', realized_pnl: 30000 }],
      segment_cells: [
        { account: 'Z1####', month: '2026-10', segment: 'commodities', realized_pnl: 30000 },
        { account: 'Z1####', month: '2026-10', segment: 'equity', realized_pnl: 0 },
      ],
      segment_net_cells: [],
    };
    const rows = buildFlatRows(resp);
    expect(rows[0].commodities_gross).toBe(30000);
    expect(rows[0].equity_gross).toBe(0);
    expect(rows[0].derivatives_gross).toBeNull();
  });

  it('per-segment net: present (including a real 0) renders through; absent renders null — independent of gross', () => {
    const resp = {
      cells: [{ account: 'Z1####', month: '2026-10', realized_pnl: 30000 }],
      segment_cells: [
        { account: 'Z1####', month: '2026-10', segment: 'commodities', realized_pnl: 30000 },
      ],
      segment_net_cells: [
        { account: 'Z1####', month: '2026-10', segment: 'commodities', realized_pnl: 0 }, // genuine zero net
      ],
    };
    const rows = buildFlatRows(resp);
    expect(rows[0].commodities_net).toBe(0);
    // Net absent for a segment that HAS a gross value — charges not synced yet.
    expect(rows[0].derivatives_net).toBeNull();
  });

  it('sorts by account, then month, both ascending', () => {
    const resp = {
      cells: [
        { account: 'Z2####', month: '2026-10', realized_pnl: 1 },
        { account: 'Z1####', month: '2026-11', realized_pnl: 2 },
        { account: 'Z1####', month: '2026-10', realized_pnl: 3 },
      ],
      segment_cells: [], segment_net_cells: [],
    };
    const rows = buildFlatRows(resp);
    expect(rows.map((r) => `${r.account}|${r.month}`)).toEqual([
      'Z1####|2026-10', 'Z1####|2026-11', 'Z2####|2026-10',
    ]);
  });

  it('every row carries a null for every segment when segment_cells/segment_net_cells are empty', () => {
    const resp = {
      cells: [{ account: 'Z1####', month: '2026-10', realized_pnl: 1000 }],
      segment_cells: [], segment_net_cells: [],
    };
    const rows = buildFlatRows(resp);
    for (const seg of HIST_PNL_SEGMENTS) {
      expect(rows[0][`${seg}_gross`]).toBeNull();
      expect(rows[0][`${seg}_net`]).toBeNull();
    }
  });
});

describe('currentMonthKey', () => {
  it('slices a YYYY-MM-DD string down to its YYYY-MM month', () => {
    expect(currentMonthKey('2026-12-03')).toBe('2026-12');
    expect(currentMonthKey('2026-01-31')).toBe('2026-01');
  });

  it('defaults to a real IST-derived value when called with no argument', () => {
    // Not asserting a specific value (the wall clock) — just that it
    // resolves to a well-formed YYYY-MM key with no throw.
    expect(currentMonthKey()).toMatch(/^\d{4}-\d{2}$/);
  });
});

// 2026-12-03 — "MTD" (month-to-date) row support. `buildFlatRows`'
// `currentMonth` override (an injectable param, same shape as
// `tradingSessionDateIST(nowMs)` elsewhere in this app) lets these tests
// pin "today" instead of depending on the real wall clock.
describe('buildFlatRows — isMtd flag and MTD-last ordering', () => {
  it('flags only the row matching currentMonth as isMtd; a prior month stays unflagged', () => {
    const resp = {
      cells: [
        { account: 'Z1####', month: '2026-10', realized_pnl: 50000 },
        { account: 'Z1####', month: '2026-11', realized_pnl: -11000 },
      ],
      segment_cells: [], segment_net_cells: [],
    };
    const rows = buildFlatRows(resp, { currentMonth: '2026-11' });
    const oct = rows.find((r) => r.month === '2026-10');
    const nov = rows.find((r) => r.month === '2026-11');
    expect(oct.isMtd).toBe(false);
    expect(nov.isMtd).toBe(true);
  });

  it('an account with no synced row for currentMonth gets no MTD row — row count unchanged', () => {
    const resp = {
      cells: [
        { account: 'Z1####', month: '2026-10', realized_pnl: 50000 },
        { account: 'Z2####', month: '2026-09', realized_pnl: 1000 },
      ],
      segment_cells: [], segment_net_cells: [],
    };
    const rows = buildFlatRows(resp, { currentMonth: '2026-12' });
    expect(rows).toHaveLength(2);
    expect(rows.every((r) => r.isMtd === false)).toBe(true);
  });

  it('MTD sorts last per account even when the backend returns rows out of order', () => {
    const resp = {
      cells: [
        // Z1#### rows arrive with the current month FIRST, deliberately
        // out of chronological order — the existing ascending month
        // sort (not a new "pin MTD" comparator) must still place it last.
        { account: 'Z1####', month: '2026-11', realized_pnl: -5000 },
        { account: 'Z1####', month: '2026-09', realized_pnl: 1000 },
        { account: 'Z1####', month: '2026-10', realized_pnl: 2000 },
        { account: 'Z2####', month: '2026-11', realized_pnl: 7000 },
        { account: 'Z2####', month: '2026-08', realized_pnl: 500 },
      ],
      segment_cells: [], segment_net_cells: [],
    };
    const rows = buildFlatRows(resp, { currentMonth: '2026-11' });

    const z1 = rows.filter((r) => r.account === 'Z1####');
    expect(z1.map((r) => r.month)).toEqual(['2026-09', '2026-10', '2026-11']);
    expect(z1[z1.length - 1].isMtd).toBe(true);
    expect(z1.slice(0, -1).every((r) => r.isMtd === false)).toBe(true);

    const z2 = rows.filter((r) => r.account === 'Z2####');
    expect(z2.map((r) => r.month)).toEqual(['2026-08', '2026-11']);
    expect(z2[z2.length - 1].isMtd).toBe(true);
  });

  it('month value itself is never rewritten to "MTD" — only the isMtd flag is added', () => {
    const resp = {
      cells: [{ account: 'Z1####', month: '2026-11', realized_pnl: 100 }],
      segment_cells: [], segment_net_cells: [],
    };
    const rows = buildFlatRows(resp, { currentMonth: '2026-11' });
    expect(rows[0].month).toBe('2026-11');
    expect(rows[0].isMtd).toBe(true);
  });

  it('defaults currentMonth to currentMonthKey() when no override is passed', () => {
    const resp = {
      cells: [{ account: 'Z1####', month: currentMonthKey(), realized_pnl: 100 }],
      segment_cells: [], segment_net_cells: [],
    };
    const rows = buildFlatRows(resp);
    expect(rows[0].isMtd).toBe(true);
  });

  it('totals (via buildTotalsRow) are unaffected by the isMtd flag', () => {
    const resp = {
      cells: [
        { account: 'Z1####', month: '2026-10', realized_pnl: 50000 },
        { account: 'Z1####', month: '2026-11', realized_pnl: -11000 },
      ],
      segment_cells: [], segment_net_cells: [],
    };
    const rows = buildFlatRows(resp, { currentMonth: '2026-11' });
    expect(buildTotalsRow(rows).total).toBe(39000);
  });
});

describe('buildTotalsRow', () => {
  it('account is the literal TOTAL sentinel; month is blank', () => {
    const row = buildTotalsRow([]);
    expect(row.account).toBe('TOTAL');
    expect(row.month).toBe('');
  });

  it('no rows at all → total is null, every segment is null', () => {
    const row = buildTotalsRow([]);
    expect(row.total).toBeNull();
    for (const seg of HIST_PNL_SEGMENTS) {
      expect(row[`${seg}_gross`]).toBeNull();
      expect(row[`${seg}_net`]).toBeNull();
    }
  });

  it('total sums every row\'s own total (combined Gross), include-what\'s-there', () => {
    const rows = buildFlatRows({
      cells: [
        { account: 'Z1####', month: '2026-10', realized_pnl: 50000 },
        { account: 'Z1####', month: '2026-11', realized_pnl: -11000 },
        { account: 'Z2####', month: '2026-10', realized_pnl: 9000 },
      ],
      segment_cells: [], segment_net_cells: [],
    });
    expect(buildTotalsRow(rows).total).toBe(48000);
  });

  it('a genuine total of 0.0 across all rows still sums to 0, not null', () => {
    const rows = buildFlatRows({
      cells: [{ account: 'Z1####', month: '2026-10', realized_pnl: 0 }],
      segment_cells: [], segment_net_cells: [],
    });
    expect(buildTotalsRow(rows).total).toBe(0);
  });

  it('per-segment Gross total: partial sum across whichever rows have that segment', () => {
    const rows = buildFlatRows({
      cells: [
        { account: 'Z1####', month: '2026-10', realized_pnl: 30000 },
        { account: 'Z2####', month: '2026-10', realized_pnl: 9000 },
      ],
      segment_cells: [
        { account: 'Z1####', month: '2026-10', segment: 'commodities', realized_pnl: 30000 },
        { account: 'Z2####', month: '2026-10', segment: 'equity', realized_pnl: 9000 },
      ],
      segment_net_cells: [],
    });
    const total = buildTotalsRow(rows);
    expect(total.commodities_gross).toBe(30000);
    expect(total.equity_gross).toBe(9000);
    // No row carries a derivatives figure at all.
    expect(total.derivatives_gross).toBeNull();
  });

  it('per-segment Net total: populated ONLY when every contributing row also has Net for that segment', () => {
    const rows = buildFlatRows({
      cells: [
        { account: 'Z1####', month: '2026-10', realized_pnl: 30000 },
        { account: 'Z1####', month: '2026-11', realized_pnl: 5000 },
      ],
      segment_cells: [
        { account: 'Z1####', month: '2026-10', segment: 'commodities', realized_pnl: 30000 },
        { account: 'Z1####', month: '2026-11', segment: 'commodities', realized_pnl: 5000 },
      ],
      // Only October's charges have synced — November's have not.
      segment_net_cells: [
        { account: 'Z1####', month: '2026-10', segment: 'commodities', realized_pnl: 28500 },
      ],
    });
    const total = buildTotalsRow(rows);
    // Gross total is still a confirmed, full partial sum.
    expect(total.commodities_gross).toBe(35000);
    // Net total is unconfirmed overall — one of the two contributing
    // rows has no synced Net for this segment — so it must be null,
    // never silently equal to the (wrong, partial) 28500 and never
    // silently fall back to the Gross figure.
    expect(total.commodities_net).toBeNull();
  });

  it('per-segment Net total: a genuine 0.0 net survives when every contributor has one', () => {
    const rows = buildFlatRows({
      cells: [{ account: 'Z1####', month: '2026-10', realized_pnl: 500 }],
      segment_cells: [
        { account: 'Z1####', month: '2026-10', segment: 'equity', realized_pnl: 500 },
      ],
      segment_net_cells: [
        { account: 'Z1####', month: '2026-10', segment: 'equity', realized_pnl: 0 },
      ],
    });
    expect(buildTotalsRow(rows).equity_net).toBe(0);
  });

  it('a segment with zero Gross contributors has a null Net total too, even if segment_net_cells is non-empty for a different segment', () => {
    const rows = buildFlatRows({
      cells: [{ account: 'Z1####', month: '2026-10', realized_pnl: 500 }],
      segment_cells: [
        { account: 'Z1####', month: '2026-10', segment: 'equity', realized_pnl: 500 },
      ],
      segment_net_cells: [
        { account: 'Z1####', month: '2026-10', segment: 'equity', realized_pnl: 400 },
      ],
    });
    const total = buildTotalsRow(rows);
    expect(total.derivatives_gross).toBeNull();
    expect(total.derivatives_net).toBeNull();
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

  it('returns an empty string unchanged — the pinned Totals row\'s own blank month', () => {
    expect(formatMonthLabel('')).toBe('');
  });

  it('handles a non-string input defensively', () => {
    expect(formatMonthLabel(null)).toBe('');
    expect(formatMonthLabel(undefined)).toBe('');
  });
});
