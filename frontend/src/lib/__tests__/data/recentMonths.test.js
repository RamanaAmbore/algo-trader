/**
 * recentMonths.test.js — Vitest unit tests for $lib/data/recentMonths.js.
 *
 * Audit fix (2026-11-29, P2) — this file (added in commit 2b4a5d7af) had
 * only an e2e spec touching it indirectly (admin_history_tradebook_ledger.
 * spec.js) and zero Vitest coverage, despite CLAUDE.md's hard test-
 * location gate for `frontend/src/lib/data/*.js`. Covers all 3 exported
 * helpers (`buildRecentMonthOptions`, `monthKeyToDateRange`,
 * `currentMonthKey`) plus the re-exported `formatMonthLabel`.
 *
 * Five quality dimensions:
 *  1. SSOT   — imports and exercises the real shipped helpers; no
 *              hand-duplicated month-math in the test.
 *  2. Perf   — pure synchronous logic, no I/O.
 *  3. Stale  — a malformed/garbage month key returns `null`
 *              (`monthKeyToDateRange`), never a silently-wrong range —
 *              callers must not send a garbage range to the server.
 *  4. Reuse  — `formatMonthLabel` is asserted to be the SAME function
 *              object re-exported from historicalPnlByMonth.js, not a
 *              second, independently-maintained copy.
 *  5. UX     — month boundaries use LOCAL date components throughout
 *              (never `.toISOString()`/UTC-shifted), so a caller west of
 *              UTC never sees a date shifted by a day; `monthKeyToDateRange`
 *              covers a leap-year February and a December→January
 *              year-boundary month correctly.
 */

import { describe, it, expect } from 'vitest';
import {
  buildRecentMonthOptions, monthKeyToDateRange, currentMonthKey, formatMonthLabel,
} from '$lib/data/recentMonths.js';
import { formatMonthLabel as formatMonthLabelFromSource } from '$lib/data/historicalPnlByMonth.js';

describe('buildRecentMonthOptions', () => {
  it('returns 24 months by default, most-recent first, anchored on "now"', () => {
    const anchor = new Date(2026, 10, 15); // Nov 2026 (0-indexed month)
    const opts = buildRecentMonthOptions(24, anchor);
    expect(opts).toHaveLength(24);
    expect(opts[0]).toEqual({ value: '2026-11', label: 'Nov 2026' });
    expect(opts[1]).toEqual({ value: '2026-10', label: 'Oct 2026' });
  });

  it('rolls across a calendar-year boundary (Nov/Dec -> Jan/Feb of the prior year)', () => {
    const anchor = new Date(2026, 0, 10); // Jan 2026
    const opts = buildRecentMonthOptions(3, anchor);
    expect(opts.map(o => o.value)).toEqual(['2026-01', '2025-12', '2025-11']);
    expect(opts.map(o => o.label)).toEqual(['Jan 2026', 'Dec 2025', 'Nov 2025']);
  });

  it('clamps n to at least 1 — a zero or negative n still returns the current month', () => {
    const anchor = new Date(2026, 5, 1);
    expect(buildRecentMonthOptions(0, anchor)).toEqual([{ value: '2026-06', label: 'Jun 2026' }]);
    expect(buildRecentMonthOptions(-5, anchor)).toEqual([{ value: '2026-06', label: 'Jun 2026' }]);
  });

  it('defaults n to 24 when omitted', () => {
    expect(buildRecentMonthOptions(undefined, new Date(2026, 0, 1))).toHaveLength(24);
  });

  it('every option value matches the YYYY-MM shape the rest of the module expects', () => {
    const opts = buildRecentMonthOptions(12, new Date(2026, 10, 1));
    for (const o of opts) expect(o.value).toMatch(/^\d{4}-\d{2}$/);
  });
});

describe('monthKeyToDateRange', () => {
  it('returns the first and last calendar day of an ordinary month', () => {
    expect(monthKeyToDateRange('2026-11')).toEqual({ from_date: '2026-11-01', to_date: '2026-11-30' });
  });

  it('handles a 31-day month correctly', () => {
    expect(monthKeyToDateRange('2026-01')).toEqual({ from_date: '2026-01-01', to_date: '2026-01-31' });
  });

  it('handles February in a leap year (2028) correctly', () => {
    expect(monthKeyToDateRange('2028-02')).toEqual({ from_date: '2028-02-01', to_date: '2028-02-29' });
  });

  it('handles February in a non-leap year (2026) correctly', () => {
    expect(monthKeyToDateRange('2026-02')).toEqual({ from_date: '2026-02-01', to_date: '2026-02-28' });
  });

  it('handles December without rolling into the next year', () => {
    expect(monthKeyToDateRange('2026-12')).toEqual({ from_date: '2026-12-01', to_date: '2026-12-31' });
  });

  it('returns null for a malformed key — callers must never send a garbage range', () => {
    expect(monthKeyToDateRange('')).toBeNull();
    expect(monthKeyToDateRange(null)).toBeNull();
    expect(monthKeyToDateRange(undefined)).toBeNull();
    expect(monthKeyToDateRange('garbage')).toBeNull();
    expect(monthKeyToDateRange('2026-13')).toBeNull(); // month out of range
    expect(monthKeyToDateRange('2026-00')).toBeNull(); // month out of range
    expect(monthKeyToDateRange('26-11')).toBeNull(); // wrong year width
    expect(monthKeyToDateRange('2026/11')).toBeNull(); // wrong separator
  });
});

describe('currentMonthKey', () => {
  it('returns the real current calendar month as YYYY-MM', () => {
    const now = new Date();
    const expected = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`;
    expect(currentMonthKey()).toBe(expected);
  });

  it('matches the YYYY-MM shape monthKeyToDateRange expects as input', () => {
    expect(monthKeyToDateRange(currentMonthKey())).not.toBeNull();
  });
});

describe('formatMonthLabel re-export', () => {
  it('is re-exported verbatim from historicalPnlByMonth.js — not a second, duplicated implementation', () => {
    expect(formatMonthLabel).toBe(formatMonthLabelFromSource);
  });

  it('renders a YYYY-MM key as "Mon YYYY"', () => {
    expect(formatMonthLabel('2026-11')).toBe('Nov 2026');
  });
});
