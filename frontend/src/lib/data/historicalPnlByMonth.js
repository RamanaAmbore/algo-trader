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
 * 2026-11-29 redesign (operator, verbatim): "the historical performance,
 * does not need monthly dropdown. you can remove it. you have columns,
 * account, month, gross commodity, net commodity, gross f&o, net f&o,
 * gross equity, net equity, total columns with values. the last row has
 * total row for the columns." This flattens the old account×month PIVOT
 * (one column-group per account, with a Month multiselect narrowing
 * rows) into a plain FLAT table: one row per (account, month) that has
 * real data, Gross/Net columns per segment ('commodities'/'derivatives'
 * ('F&O')/'equity'), a combined Gross "Total" column, and one pinned
 * grand-Total row at the bottom. The Month picker, the two-tier Account-
 * Total/Grand-Total rows, and the Cum. Gross/Cum. Net running-total
 * columns are gone with it — `buildPivotRows()` and `cumulativeByMonth()`
 * were removed in the same change (no remaining caller).
 *
 * Critical semantics (from the backend contract — read before editing):
 *   - `cells` is a FLAT list, one entry per (account, month) that has a
 *     synced `report_type='pnl'` row. This list IS the row set
 *     `buildFlatRows()` builds from — a (account, month) absent here
 *     never produces a row at all (never a fabricated 0-filled row).
 *   - `segment_cells` is a flat list, one entry per (account, segment,
 *     month) with a real GROSS figure. For a given (account, month),
 *     summing its `segment_cells` entries always equals that same
 *     (account, month)'s `cells` entry — both come from the backend's
 *     identical ranked/latest rows (see `pnl_history.py`'s own
 *     docstring), never recomputed independently here. A (account,
 *     segment, month) combination absent from `segment_cells` renders
 *     '—' in that segment's Gross column, never a fabricated 0.
 *   - `segment_net_cells` (2026-11-29) is the per-segment NET sibling of
 *     `segment_cells` — same flat (account, month, segment) shape, each
 *     entry's `realized_pnl` field holding that segment's Gross minus
 *     the P&L statement's own Summary-block Charges figure for that
 *     exact (account, segment, month) — present ONLY when a Charges
 *     figure has actually synced for that one segment leaf (never an
 *     all-or-nothing rule across segments — that rule governs the
 *     combined per-(account,month) Net the OLD pivot used to show,
 *     which this redesign no longer renders at all). Absent here means
 *     "charges not yet synced for this segment" and renders '—', never
 *     a silent fallback to Gross.
 *   - Account codes arrive ALREADY MASKED (e.g. 'Z1####') — never mask
 *     them again client-side (see `acctCellRenderer` in
 *     PerformancePage.svelte, which trusts the backend's mask and is
 *     reused verbatim for this grid's Account column too).
 *   - A `realized_pnl` of exactly 0.0 IS a real value (a flat/break-even
 *     month, or a segment that genuinely cost nothing net) and must
 *     render as 0, not '—'. `buildFlatRows()` distinguishes "key present
 *     with value 0" from "key absent" via a Map and `.has()` (never
 *     `||`/`??`-on-the-raw-value, which would treat a real 0 as falsy).
 *
 * 2026-12-03 (MTD row) — a per-account row for the CURRENT calendar
 * month (if the backend has already synced one) is additionally
 * flagged `isMtd: true`. The MONTH VALUE ITSELF IS NOT CHANGED (still
 * the raw 'YYYY-MM' key, same as every other row) — PerformancePage.svelte
 * reads the flag to relabel just the Month cell as "MTD" at render time,
 * same "format at render time" convention this file already uses for
 * `formatMonthLabel()`. No new row is fabricated and no existing row is
 * dropped — this is a relabel of whichever row already exists for
 * (account, currentMonth), if any. An account with no synced row for the
 * current month simply has no `isMtd` row, per this file's existing
 * "absent means no row" convention (see `cells` above). The current
 * month is the lexicographically largest 'YYYY-MM' key for a book with
 * no future-dated data, so the existing ascending account→month sort
 * already places it last per account — no separate sort rule was added
 * for this; see `currentMonthKey()`'s own comment.
 *
 * Five quality dimensions (standing project convention):
 *  1. SSOT   — one param-builder, one response-normalizer, one flat-row
 *              builder, one totals-row builder, reused by both the real
 *              fetch call and tests.
 *  2. Perf   — pure synchronous functions, no I/O.
 *  3. Stale  — buildPnlByAccountMonthParams drops an empty/undefined
 *              accounts array the same way api.js's own _toQs drops an
 *              empty/undefined param value, so an unset filter can never
 *              silently become a param with an empty string value.
 *  4. Reuse  — normalizePnlByAccountMonthResponse degrades to a safe
 *              empty shape on any malformed/absent input, so a response-
 *              shape drift (or a transient fetch failure upstream) can
 *              never throw while building the flat rows.
 *  5. UX     — buildFlatRows/buildTotalsRow keep "absent" (null) and
 *              "zero" (0) fully distinct end to end — the single most
 *              important invariant for this diagnostic surface.
 */

import { todayIST } from '../dateFormat.js';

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
 *   segment_net_cells: PnlBySegmentCell[],
 *   grand_net_total: number|null,
 *   net_account_totals: Record<string, number>,
 * }} PnlByAccountMonthResponse
 */

/**
 * Current calendar month's 'YYYY-MM' key, IST. Reuses `todayIST()`
 * (dateFormat.js's own IST-date SSOT) rather than a new `new Date()`-
 * based computation, per this codebase's "reuse an existing date
 * helper, don't reinvent one" convention.
 *
 * Deliberately NOT `tradingSessionDateIST()` (the 08:00 IST
 * trading-session rollover used elsewhere in this app for F&O-expiry-
 * style decisions) — that would mislabel the month that JUST ended as
 * "MTD" for the first 8 hours of the 1st of a new month. "MTD" here
 * means the plain calendar month, matching how every other row's
 * 'YYYY-MM' key is already assigned by the backend's own calendar-month
 * P&L sync.
 *
 * @param {string} [todayIso] 'YYYY-MM-DD', defaults to `todayIST()`
 * @returns {string} 'YYYY-MM'
 */
export function currentMonthKey(todayIso = todayIST()) {
  return todayIso.slice(0, 7);
}

/** The fixed segment vocabulary — a closed set (see
 *  scripts/kite_console_pnl_sync.py's own `--segment` choices), not
 *  server-discovered the way accounts/months are. Shared by
 *  `buildFlatRows()` and PerformancePage.svelte's column builder so
 *  both iterate the segments in the SAME order. */
export const HIST_PNL_SEGMENTS = ['commodities', 'derivatives', 'equity'];

/** Safe empty-shape default — used whenever the real response is
 *  missing, malformed, or hasn't landed yet. Every array field is
 *  present (never undefined) so a caller never has to null-guard twice. */
function _emptyResponse() {
  return {
    cells: [], segment_cells: [], segment_net_cells: [], grand_net_total: null,
    // 2026-12-01 (NavCard Realized-breakdown popup) — per-account NET
    // total, keyed by account, same `backend/api/routes/history.py:
    // PnlByAccountMonthResponse.net_account_totals` field `grand_net_total`
    // is derived from (all-or-nothing — see that field's own backend
    // docstring). Object, never array; empty object (never undefined)
    // so a caller never has to null-guard twice, same convention as
    // every other field here.
    net_account_totals: {},
  };
}

/**
 * Build the query-param object for GET /admin/history/pnl-by-account-month
 * from the page's own account filter. Mirrors api.js's own `_toQs`
 * convention: `accounts` is included only when the array is non-empty;
 * an empty/undefined array is simply omitted (never sent as '' or the
 * literal string "undefined") — omitted means "all accounts" on this
 * endpoint. There is no `months` param any more — the Month multiselect
 * was removed (2026-11-29); every month the backend has for the current
 * account filter is always returned and rendered.
 *
 * @param {{ accounts?: string[]|null, [key: string]: unknown }} filters
 * @returns {{ accounts?: string }}
 */
export function buildPnlByAccountMonthParams(filters = {}) {
  const { accounts } = filters;
  /** @type {{ accounts?: string }} */
  const out = {};
  if (Array.isArray(accounts) && accounts.length > 0) out.accounts = accounts.join(',');
  return out;
}

/**
 * Normalize the pnl-by-account-month endpoint's response into the full
 * shape, defensively. Never throws — a missing/malformed field falls
 * back to its empty default ([]), so a partial or genuinely malformed
 * payload degrades to "nothing to show" rather than crashing the row
 * builder.
 *
 * @param {unknown} response
 * @returns {PnlByAccountMonthResponse}
 */
export function normalizePnlByAccountMonthResponse(response) {
  const empty = _emptyResponse();
  if (!response || typeof response !== 'object') return empty;
  const r = /** @type {any} */ (response);
  return {
    cells:             Array.isArray(r.cells) ? r.cells : empty.cells,
    segment_cells:     Array.isArray(r.segment_cells) ? r.segment_cells : empty.segment_cells,
    segment_net_cells: Array.isArray(r.segment_net_cells) ? r.segment_net_cells : empty.segment_net_cells,
    // Server-computed grand total, across every account+month the
    // query matched — NOT re-derived from `cells`/`segment_net_cells`
    // client-side, so it can never silently disagree with the backend's
    // own figure. `null` (not 0) when absent/malformed — this is the
    // "genuinely unknown" case, never a confirmed-zero realized total.
    grand_net_total: typeof r.grand_net_total === 'number' ? r.grand_net_total : empty.grand_net_total,
    // Passthrough, defensive — degrades to {} on a malformed/absent
    // field rather than throwing. See `_emptyResponse()`'s own comment
    // for the backend field this mirrors.
    net_account_totals: (r.net_account_totals && typeof r.net_account_totals === 'object' && !Array.isArray(r.net_account_totals))
      ? r.net_account_totals : empty.net_account_totals,
  };
}

/**
 * Build one flat grid row per (account, month) pair present in `cells`
 * — the row set `cells` itself defines; a pair with no synced gross
 * data never produces a row at all.
 *
 * Each row carries:
 *   - `account`, `month` ('YYYY-MM', raw — format at render time via
 *     `formatMonthLabel()`, never pre-formatted here, so a Month sort
 *     stays chronological and a CSV export carries the raw key).
 *   - `total` — that (account, month)'s combined Gross, straight from
 *     `cells` (never re-summed from the per-segment entries, so a
 *     frontend summing bug could never silently disagree with the
 *     backend's own combined figure).
 *   - `{segment}_gross` / `{segment}_net` for each of `HIST_PNL_SEGMENTS`
 *     — `null` when that exact (account, segment, month) combination is
 *     absent from `segment_cells`/`segment_net_cells` respectively
 *     (renders '—'), the real number (including a genuine 0) when
 *     present.
 *
 * Sorted by account, then month, both ascending — a stable, predictable
 * reading order regardless of the backend's own row order. This
 * ascending month sort is also what places the current month's row
 * last within its account (see `isMtd` below) — the current month's
 * 'YYYY-MM' key is the lexicographic maximum for a book with no
 * future-dated data, so no separate "pin MTD last" sort rule is added
 * on top of it.
 *
 * Each row additionally carries:
 *   - `isMtd` — `true` when this row's `month` equals the current
 *     calendar month (`currentMonth`, 'YYYY-MM'), else `false`.
 *     PerformancePage.svelte reads this to relabel just that row's
 *     Month cell as "MTD" at render time — `month` itself is never
 *     rewritten (see this module's own 2026-12-03 header note).
 *
 * @param {unknown} response
 * @param {{ currentMonth?: string }} [opts] `currentMonth` ('YYYY-MM')
 *   defaults to `currentMonthKey()` (today, IST) — overridable so a
 *   caller (tests) can pin "today" without depending on the wall clock.
 * @returns {Array<Record<string, any>>}
 */
export function buildFlatRows(response, { currentMonth = currentMonthKey() } = {}) {
  const r = normalizePnlByAccountMonthResponse(response);

  const grossSegMap = new Map();
  for (const c of r.segment_cells) {
    if (!c || typeof c !== 'object') continue;
    grossSegMap.set(`${c.account}|${c.segment}|${c.month}`, c.realized_pnl);
  }
  const netSegMap = new Map();
  for (const c of r.segment_net_cells) {
    if (!c || typeof c !== 'object') continue;
    netSegMap.set(`${c.account}|${c.segment}|${c.month}`, c.realized_pnl);
  }

  const rows = r.cells
    .filter((c) => c && typeof c === 'object')
    .map((c) => {
      /** @type {Record<string, any>} */
      const row = {
        account: c.account, month: c.month, total: c.realized_pnl,
        isMtd: c.month === currentMonth,
      };
      for (const seg of HIST_PNL_SEGMENTS) {
        const segKey = `${c.account}|${seg}|${c.month}`;
        row[`${seg}_gross`] = grossSegMap.has(segKey) ? grossSegMap.get(segKey) : null;
        row[`${seg}_net`]   = netSegMap.has(segKey) ? netSegMap.get(segKey) : null;
      }
      return row;
    });

  rows.sort((a, b) => {
    if (a.account !== b.account) return a.account < b.account ? -1 : 1;
    if (a.month !== b.month) return a.month < b.month ? -1 : 1;
    return 0;
  });
  return rows;
}

/**
 * Build the single grand-Total row from the already-built flat rows
 * (never re-derived from the raw response — one computation, reused by
 * both the grid and anything that wants to sanity-check it).
 *
 * `total` (the combined-Gross column) is an "include what's there"
 * partial sum — same convention `fundsAggregate.js` uses for margin/cash
 * totals elsewhere in this app: a row simply contributes its own value,
 * there is nothing to withhold.
 *
 * Each segment's Gross total (`{segment}_gross`) is the SAME partial
 * sum — summed across every row that has a value for that segment,
 * `null` only when NO row contributed one.
 *
 * Each segment's Net total (`{segment}_net`) uses an ALL-OR-NOTHING rule
 * instead, deliberately NOT a partial sum: it is populated only when
 * EVERY row that contributed to that segment's Gross total ALSO has a
 * Net value for it. Otherwise it is `null` ('—'). This mirrors the
 * backend's own all-or-nothing rule for its (now-removed) combined Net
 * column (see `pnl_history.py:get_pnl_by_account_month()`'s own
 * docstring) — a partial sum here would silently imply "Gross − Charges
 * = Net" for a segment where some months' Charges haven't synced yet,
 * which would be a wrong number dressed up as a confirmed one.
 *
 * @param {ReturnType<typeof buildFlatRows>} rows
 * @returns {Record<string, any>}
 */
export function buildTotalsRow(rows) {
  /** @type {Record<string, any>} */
  const totalsRow = { account: 'TOTAL', month: '' };

  let totalSum = /** @type {number|null} */ (null);
  for (const row of rows) {
    if (row.total != null) totalSum = (totalSum ?? 0) + row.total;
  }
  totalsRow.total = totalSum;

  for (const seg of HIST_PNL_SEGMENTS) {
    const grossKey = `${seg}_gross`;
    const netKey = `${seg}_net`;
    let grossSum = /** @type {number|null} */ (null);
    let netSum = /** @type {number|null} */ (null);
    let netConfirmedForEveryContributor = true;
    for (const row of rows) {
      const g = row[grossKey];
      if (g == null) continue;
      grossSum = (grossSum ?? 0) + g;
      const n = row[netKey];
      if (n != null) {
        netSum = (netSum ?? 0) + n;
      } else {
        netConfirmedForEveryContributor = false;
      }
    }
    totalsRow[grossKey] = grossSum;
    totalsRow[netKey] = (grossSum != null && netConfirmedForEveryContributor) ? netSum : null;
  }

  return totalsRow;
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
 * Returns the raw key unchanged if it doesn't parse as YYYY-MM (this
 * also covers the pinned Totals row's own `month: ''`, which returns
 * '' unchanged — rendered blank, never a parse error).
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
