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
 * @typedef {{
 *   cells: PnlByAccountMonthCell[],
 *   accounts: string[],
 *   months: string[],
 *   available_accounts: string[],
 *   available_months: string[],
 *   month_totals: Record<string, number>,
 *   account_totals: Record<string, number>,
 *   grand_total: number,
 * }} PnlByAccountMonthResponse
 */

/** Safe empty-shape default — used whenever the real response is
 *  missing, malformed, or hasn't landed yet. Every array/object field is
 *  present (never undefined) so a caller never has to null-guard twice. */
function _emptyResponse() {
  return {
    cells: [],
    accounts: [],
    months: [],
    available_accounts: [],
    available_months: [],
    month_totals: {},
    account_totals: {},
    grand_total: 0,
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
    accounts:           Array.isArray(r.accounts) ? r.accounts : empty.accounts,
    months:             Array.isArray(r.months) ? r.months : empty.months,
    available_accounts: Array.isArray(r.available_accounts) ? r.available_accounts : empty.available_accounts,
    available_months:   Array.isArray(r.available_months) ? r.available_months : empty.available_months,
    month_totals:       (r.month_totals && typeof r.month_totals === 'object') ? r.month_totals : empty.month_totals,
    account_totals:     (r.account_totals && typeof r.account_totals === 'object') ? r.account_totals : empty.account_totals,
    grand_total:        Number.isFinite(r.grand_total) ? r.grand_total : empty.grand_total,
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
 * @param {unknown} response
 * @returns {{ monthRows: Array<{ month: string, cellsByAccount: Record<string, number|null>, monthTotal: number|null }>, accounts: string[] }}
 */
export function buildPivotRows(response) {
  const r = normalizePnlByAccountMonthResponse(response);
  const cellMap = new Map();
  for (const c of r.cells) {
    if (!c || typeof c !== 'object') continue;
    cellMap.set(`${c.account}|${c.month}`, c.realized_pnl);
  }
  const monthRows = r.months.map((month) => {
    /** @type {Record<string, number|null>} */
    const cellsByAccount = {};
    for (const account of r.accounts) {
      const key = `${account}|${month}`;
      cellsByAccount[account] = cellMap.has(key) ? cellMap.get(key) : null;
    }
    const monthTotal = Object.prototype.hasOwnProperty.call(r.month_totals, month)
      ? r.month_totals[month]
      : null;
    return { month, cellsByAccount, monthTotal };
  });
  return { monthRows, accounts: r.accounts };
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
