/**
 * historicalPnlByMonth.js — pure helpers for the "Historical Performance"
 * container on the public /performance page (PerformancePage.svelte),
 * gated behind the `view_audit` capability.
 *
 * Backend: GET /api/admin/history/pnl-by-account-month, sourced from the
 * broker_pnl_history table (see backend/api/algo/pnl_history.py and
 * backend/api/routes/history.py:PnlByAccountMonthResponse for the exact
 * contract).
 *
 * Kept as a plain .js file with NO import of api.js and NO import of any
 * .svelte.js rune file — this project's Vitest setup has no Svelte
 * compiler plugin, so a transitive rune import breaks every test that
 * imports this module (see CLAUDE.md "Frontend SWR extension" invariant
 * and realizedPnlHistory.js's own header for the same rule applied
 * elsewhere).
 *
 * Critical semantics (from the backend contract — read before editing):
 *   - `cells` is a FLAT list, not a 2D array. A (account, month) pair
 *     with no synced data is simply ABSENT from `cells` — it is NOT a
 *     0. `buildPivotRows()` renders an absent cell as `null`, and the
 *     caller must render `null` as '—', never '0' — a backfill is
 *     actively filling historical gaps, and a fabricated 0 would read
 *     as "confirmed flat" when it actually means "not synced yet".
 *   - A `realized_pnl` of exactly 0.0 IS a real value (a flat/break-even
 *     month) and must render as 0, not '—'. `buildPivotRows()`
 *     distinguishes "key present with value 0" from "key absent" via
 *     a Map (never `||`, which would treat a real 0 as falsy).
 *   - `accounts`/`months` on the response are the FILTERED column/row
 *     headers (already reflecting whatever accounts=/months= filter was
 *     sent). `available_accounts`/`available_months` are the FULL,
 *     unfiltered universe — those drive the two multiselect option
 *     lists, never the filtered set, so narrowing the current selection
 *     never also narrows what the operator can pick next.
 *   - Account codes arrive ALREADY MASKED (e.g. 'Z1####') — never mask
 *     them again client-side.
 *   - `segment_cells` (2026-11-28, operator-chosen "Option A" — the
 *     segment breakdown renders as COLUMNS per account, not a Segment
 *     picker that narrows/replaces `cells`) is a flat list, one entry
 *     per (account, segment, month). Same missing-vs-zero convention
 *     as `cells`: for a given (account, month), summing its
 *     `segment_cells` entries always equals `cells`' own combined
 *     value for that key — both come from the backend's identical
 *     ranked/latest rows (see `pnl_history.py`'s own docstring), never
 *     recomputed independently here. `buildPivotRows()` renders an
 *     absent (account, segment, month) combination as `null`, same as
 *     an absent `cells` entry.
 *   - `net_month_totals`/`net_account_totals`/`grand_net_total`
 *     (2026-11-28, Gross/Net Historical Performance columns) are Gross
 *     minus the P&L statement's own Summary-block Charges total (see
 *     `backend.api.algo.pnl_history.get_pnl_by_account_month()`'s own
 *     docstring). A month/account/grand total is `null` — never a
 *     partial sum — whenever any account contributing to that Gross
 *     figure lacks a synced Charges value for it; the frontend must
 *     render that as '—', never silently fall back to the Gross
 *     figure (that would misrepresent an unconfirmed Net as a
 *     confirmed zero-charges one). Charges itself is intentionally NOT
 *     exposed as its own grid column (operator decision, 2026-11-28) —
 *     only Gross and Net (and their running cumulative totals) render.
 *
 * Five quality dimensions (standing project convention):
 *  1. SSOT   — one param-builder, one response-normalizer, one pivot-
 *              builder, reused by both the real fetch call and tests.
 *  2. Perf   — pure synchronous functions, no I/O.
 *  3. Stale  — buildPnlByAccountMonthParams drops empty/undefined arrays
 *              the same way api.js's own _toQs drops empty/undefined
 *              values, so an unset filter can never silently become a
 *              param with an empty string value.
 *  4. Reuse  — normalizePnlByAccountMonthResponse degrades to a safe
 *              empty shape on any malformed/absent input, so a response-
 *              shape drift (or a transient fetch failure upstream) can
 *              never throw while building the pivot.
 *  5. UX     — buildPivotRows keeps "absent" (null) and "zero" (0)
 *              fully distinct end to end — the single most important
 *              invariant for this diagnostic surface.
 */

/**
 * @typedef {{ account: string, month: string, realized_pnl: number }} PnlByAccountMonthCell
 */

/**
 * @typedef {{ account: string, month: string, segment: string, realized_pnl: number }} PnlBySegmentCell
 */

/**
 * @typedef {{
 *   cells: PnlByAccountMonthCell[],
 *   segment_cells: PnlBySegmentCell[],
 *   accounts: string[],
 *   months: string[],
 *   available_accounts: string[],
 *   available_months: string[],
 *   month_totals: Record<string, number>,
 *   account_totals: Record<string, number>,
 *   grand_total: number,
 *   net_month_totals: Record<string, number>,
 *   net_account_totals: Record<string, number>,
 *   grand_net_total: number|null,
 * }} PnlByAccountMonthResponse
 */

/** The fixed segment vocabulary — a closed set (see
 *  scripts/kite_console_pnl_sync.py's own `--segment` choices), not
 *  server-discovered the way accounts/months are. Shared by
 *  `buildPivotRows()` and PerformancePage.svelte's column builder so
 *  both iterate the segments in the SAME order. */
export const HIST_PNL_SEGMENTS = ['commodities', 'derivatives', 'equity'];

/** Safe empty-shape default — used whenever the real response is
 *  missing, malformed, or hasn't landed yet. Every array/object field is
 *  present (never undefined) so a caller never has to null-guard twice. */
function _emptyResponse() {
  return {
    cells: [],
    segment_cells: [],
    accounts: [],
    months: [],
    available_accounts: [],
    available_months: [],
    month_totals: {},
    account_totals: {},
    grand_total: 0,
    net_month_totals: {},
    net_account_totals: {},
    // Unlike `grand_total` (always a confirmed real sum, defaults to
    // 0), `grand_net_total` can be LEGITIMATELY `null` even on a real
    // response (the all-or-nothing rule) — its empty/absent default is
    // therefore `null`, not `0`, so "field missing from the response"
    // and "field present but genuinely unconfirmed" render identically.
    grand_net_total: null,
  };
}

/**
 * Build the query-param object for GET /admin/history/pnl-by-account-month
 * from the page's own multiselect state. Mirrors api.js's own `_toQs`
 * convention: a param is included only when its array is non-empty;
 * an empty/undefined array is simply omitted (never sent as '' or the
 * literal string "undefined") — empty means "all" on this endpoint.
 *
 * @param {{ accounts?: string[]|null, months?: string[]|null }} filters
 * @returns {{ accounts?: string, months?: string }}
 */
export function buildPnlByAccountMonthParams(filters = {}) {
  const { accounts, months } = filters;
  /** @type {{ accounts?: string, months?: string }} */
  const out = {};
  if (Array.isArray(accounts) && accounts.length > 0) out.accounts = accounts.join(',');
  if (Array.isArray(months) && months.length > 0)     out.months   = months.join(',');
  return out;
}

/**
 * Normalize the pnl-by-account-month endpoint's response into the full
 * shape, defensively. Never throws — a missing/malformed field falls
 * back to its empty default (array → [], object → {}, number → 0), so
 * a partial or genuinely malformed payload degrades to "nothing to
 * show" rather than crashing the pivot builder.
 *
 * @param {unknown} response
 * @returns {PnlByAccountMonthResponse}
 */
export function normalizePnlByAccountMonthResponse(response) {
  const empty = _emptyResponse();
  if (!response || typeof response !== 'object') return empty;
  const r = /** @type {any} */ (response);
  return {
    cells:              Array.isArray(r.cells) ? r.cells : empty.cells,
    segment_cells:      Array.isArray(r.segment_cells) ? r.segment_cells : empty.segment_cells,
    accounts:           Array.isArray(r.accounts) ? r.accounts : empty.accounts,
    months:             Array.isArray(r.months) ? r.months : empty.months,
    available_accounts: Array.isArray(r.available_accounts) ? r.available_accounts : empty.available_accounts,
    available_months:   Array.isArray(r.available_months) ? r.available_months : empty.available_months,
    month_totals:       (r.month_totals && typeof r.month_totals === 'object') ? r.month_totals : empty.month_totals,
    account_totals:     (r.account_totals && typeof r.account_totals === 'object') ? r.account_totals : empty.account_totals,
    grand_total:        Number.isFinite(r.grand_total) ? r.grand_total : empty.grand_total,
    net_month_totals:   (r.net_month_totals && typeof r.net_month_totals === 'object') ? r.net_month_totals : empty.net_month_totals,
    net_account_totals: (r.net_account_totals && typeof r.net_account_totals === 'object') ? r.net_account_totals : empty.net_account_totals,
    // A real, present `null` (the all-or-nothing rule) is preserved
    // as-is — only a genuinely absent/non-numeric field falls back to
    // `empty.grand_net_total` (also `null`, but kept as a distinct
    // branch so a future change to the empty default can't silently
    // also change what "a confirmed null from the server" means).
    grand_net_total:    (r.grand_net_total === null || Number.isFinite(r.grand_net_total))
      ? r.grand_net_total : empty.grand_net_total,
  };
}

/**
 * Build the pivot-table row shape from a (normalized) response.
 *
 * `monthRows` is sorted ascending by month — trusts the response's own
 * `months` array ordering (already sorted ascending per the backend's
 * own contract) rather than re-sorting with a possibly different rule.
 *
 * `cellsByAccount[account]` is `null` when that (account, month) pair
 * is absent from `cells` (render as '—'), or the real number — INCLUDING
 * a genuine 0 — when present. Built via a `Map` keyed on `account|month`
 * and `.has()`, so a real 0.0 is never mistaken for "absent" the way a
 * `||` fallback would.
 *
 * `monthTotal` comes straight from `month_totals[month]`, `null` only
 * if that key is genuinely absent (defensive — should not normally
 * happen when `months` includes the month).
 *
 * `cellsByAccountSegment[account][segment]` (2026-11-28, "Option A"
 * segment columns) is the SAME null-vs-zero convention as
 * `cellsByAccount`, one level deeper — `null` when that exact
 * (account, segment, month) combination is absent from
 * `segment_cells`. `monthTotalBySegment[segment]` is that segment's
 * own total for this month, summed ACROSS ACCOUNTS from
 * `cellsByAccountSegment` — `null` only when NO account contributed a
 * real value for that segment this month (an "include what's there"
 * partial sum, same convention `fundsAggregate.js` uses for margin/
 * cash totals — never silently 0 just because one account is absent).
 *
 * `accountSegmentTotals[account][segment]` and `grandTotalBySegment`
 * are the Account-Total-row and Grand-Total-row equivalents, summed
 * ACROSS MONTHS (not accounts) — same partial-sum convention.
 *
 * @param {unknown} response
 * @returns {{
 *   monthRows: Array<{
 *     month: string,
 *     cellsByAccount: Record<string, number|null>,
 *     cellsByAccountSegment: Record<string, Record<string, number|null>>,
 *     monthTotal: number|null,
 *     netTotal: number|null,
 *     monthTotalBySegment: Record<string, number|null>,
 *   }>,
 *   accounts: string[],
 *   accountSegmentTotals: Record<string, Record<string, number|null>>,
 *   grandTotalBySegment: Record<string, number|null>,
 * }}
 */
export function buildPivotRows(response) {
  const r = normalizePnlByAccountMonthResponse(response);
  const cellMap = new Map();
  for (const c of r.cells) {
    if (!c || typeof c !== 'object') continue;
    cellMap.set(`${c.account}|${c.month}`, c.realized_pnl);
  }
  const segCellMap = new Map();
  for (const c of r.segment_cells) {
    if (!c || typeof c !== 'object') continue;
    segCellMap.set(`${c.account}|${c.segment}|${c.month}`, c.realized_pnl);
  }

  /** Sums `values` (an array that may contain `null`), include-not-
   *  exclude — a `null` entry contributes nothing, and the result is
   *  `null` only when EVERY entry was `null` (nothing to sum at all). */
  const _partialSum = (/** @type {Array<number|null>} */ values) => {
    let sum = /** @type {number|null} */ (null);
    for (const v of values) {
      if (v != null) sum = (sum ?? 0) + v;
    }
    return sum;
  };

  const monthRows = r.months.map((month) => {
    /** @type {Record<string, number|null>} */
    const cellsByAccount = {};
    /** @type {Record<string, Record<string, number|null>>} */
    const cellsByAccountSegment = {};
    for (const account of r.accounts) {
      const key = `${account}|${month}`;
      cellsByAccount[account] = cellMap.has(key) ? cellMap.get(key) : null;
      /** @type {Record<string, number|null>} */
      const bySeg = {};
      for (const seg of HIST_PNL_SEGMENTS) {
        const segKey = `${account}|${seg}|${month}`;
        bySeg[seg] = segCellMap.has(segKey) ? segCellMap.get(segKey) : null;
      }
      cellsByAccountSegment[account] = bySeg;
    }
    const monthTotal = Object.prototype.hasOwnProperty.call(r.month_totals, month)
      ? r.month_totals[month]
      : null;
    // Net Total (2026-11-28) — same "absent means unconfirmed, never
    // 0" rule as `monthTotal`. A key genuinely absent from
    // `net_month_totals` (the all-or-nothing rule in
    // `get_pnl_by_account_month()` left it out) renders '—', not a
    // silent fallback to the Gross figure.
    const netTotal = Object.prototype.hasOwnProperty.call(r.net_month_totals, month)
      ? r.net_month_totals[month]
      : null;
    /** @type {Record<string, number|null>} */
    const monthTotalBySegment = {};
    for (const seg of HIST_PNL_SEGMENTS) {
      monthTotalBySegment[seg] = _partialSum(
        r.accounts.map((account) => cellsByAccountSegment[account][seg]),
      );
    }
    return { month, cellsByAccount, cellsByAccountSegment, monthTotal, netTotal, monthTotalBySegment };
  });

  /** @type {Record<string, Record<string, number|null>>} */
  const accountSegmentTotals = {};
  for (const account of r.accounts) {
    /** @type {Record<string, number|null>} */
    const bySeg = {};
    for (const seg of HIST_PNL_SEGMENTS) {
      bySeg[seg] = _partialSum(
        r.months.map((month) => segCellMap.get(`${account}|${seg}|${month}`) ?? null),
      );
    }
    accountSegmentTotals[account] = bySeg;
  }

  /** @type {Record<string, number|null>} */
  const grandTotalBySegment = {};
  for (const seg of HIST_PNL_SEGMENTS) {
    grandTotalBySegment[seg] = _partialSum(
      r.accounts.map((account) => accountSegmentTotals[account][seg]),
    );
  }

  return { monthRows, accounts: r.accounts, accountSegmentTotals, grandTotalBySegment };
}

/**
 * Running cumulative sum of `rows[i][key]`, in the given (assumed
 * chronological) order — the "Cum. Gross" / "Cum. Net" column behind
 * each month row. Pure, no I/O.
 *
 * A row whose value is `null`/not-a-finite-number does NOT add to the
 * running total — the total simply carries forward unchanged from the
 * previous row — and the column itself stays `null` until the FIRST
 * real value is seen, so a month before any data exists renders '—',
 * never a confirmed 0.
 *
 * @param {Array<Record<string, unknown>>} rows
 * @param {string} key
 * @returns {Array<number|null>} one cumulative value per row, same length/order as `rows`
 */
export function cumulativeByMonth(rows, key) {
  let seenAny = false;
  let running = 0;
  return rows.map((row) => {
    const v = row?.[key];
    if (typeof v === 'number' && Number.isFinite(v)) {
      seenAny = true;
      running += v;
    }
    return seenAny ? running : null;
  });
}

/** Static month-name array (NOT `new Date('2026-04')`-based) so the
 *  label is never off-by-one from a local-timezone shift around
 *  midnight on the 1st of the month — a known footgun with
 *  Date-based month formatting for a plain 'YYYY-MM' string. */
const _MONTH_NAMES = [
  'Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
  'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec',
];

/**
 * Format a 'YYYY-MM' key as 'Mon YYYY', e.g. '2026-04' → 'Apr 2026'.
 * Returns the raw key unchanged if it doesn't parse as YYYY-MM.
 *
 * @param {string} monthKey
 * @returns {string}
 */
export function formatMonthLabel(monthKey) {
  if (typeof monthKey !== 'string') return String(monthKey ?? '');
  const m = /^(\d{4})-(\d{2})$/.exec(monthKey.trim());
  if (!m) return monthKey;
  const year = m[1];
  const monthIdx = Number(m[2]) - 1;
  const name = _MONTH_NAMES[monthIdx];
  if (!name) return monthKey;
  return `${name} ${year}`;
}
