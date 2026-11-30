/**
 * recentMonths.js — pure helper for a client-side "recent calendar
 * months" picker.
 *
 * Unlike `historicalPnlByMonth.js`'s `available_months` (server-
 * computed, from the broker_pnl_history table's own distinct months),
 * `/admin/history/tradebook` and `/ledger` have no distinct-months
 * endpoint — they take a plain `from_date`/`to_date` range. Rather
 * than add a new backend aggregate, this module generates a rolling
 * window of calendar months ending at "now" and converts a picked
 * month into the `{from_date, to_date}` shape those two routes
 * already accept. A month with genuinely no rows just renders the
 * page's existing empty state — no backend change needed.
 *
 * `formatMonthLabel` is imported (not duplicated) from
 * historicalPnlByMonth.js — a plain .js file with no Svelte-rune
 * import, same "safe to import from test files" guarantee that
 * module's own header documents — so this module's own Month picker
 * (`/admin/history`'s Tradebook/Ledger tabs — see
 * buildRecentMonthOptions' own caller) renders the identical
 * 'Mon YYYY' label historicalPnlByMonth.js's own callers use, with no
 * second, independently-maintained formatter.
 *
 * (2026-11-29 correction — this comment used to say "both month
 * pickers in the app". Commit ca0a107dc removed the Historical
 * Performance container's own Month picker entirely; `/admin/history`
 * is this module's only real consumer today. `statements/+page.svelte`
 * and `investor/[token]/+page.svelte` each carry their own bespoke
 * `_recentMonths()` helper, not this module.)
 */

import { formatMonthLabel } from './historicalPnlByMonth.js';

export { formatMonthLabel };

/** @param {Date} d
 *  @returns {string} 'YYYY-MM', built from the Date's own local
 *  year/month components — never string-parsed, so there's no
 *  timezone-shift risk the way `new Date('YYYY-MM')` has. */
function _monthKey(d) {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  return `${y}-${m}`;
}

/** @param {Date} d @returns {string} 'YYYY-MM-DD' from LOCAL
 *  components (never `.toISOString()`, which converts to UTC first
 *  and can shift the calendar date by up to a day for a caller west
 *  of UTC). */
function _isoLocal(d) {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

/**
 * Build the last `n` calendar months (including the current one),
 * most-recent first — the option list for a single-select Month
 * picker.
 *
 * @param {number} [n]
 * @param {Date} [anchor] defaults to now; exposed for tests.
 * @returns {{value:string, label:string}[]}
 */
export function buildRecentMonthOptions(n = 24, anchor = new Date()) {
  const base = new Date(anchor.getFullYear(), anchor.getMonth(), 1);
  const out = [];
  for (let i = 0; i < Math.max(1, n); i++) {
    const d = new Date(base.getFullYear(), base.getMonth() - i, 1);
    const key = _monthKey(d);
    out.push({ value: key, label: formatMonthLabel(key) });
  }
  return out;
}

/**
 * Convert a 'YYYY-MM' key into the `{from_date, to_date}` ISO-date
 * range covering that whole calendar month (first day → last day),
 * in the shape `/admin/history/tradebook` and `/ledger` already
 * accept via their existing `from_date`/`to_date` params.
 *
 * @param {string} monthKey
 * @returns {{from_date:string, to_date:string}|null} null for a
 *  malformed key — callers must treat that as "no date filter",
 *  never send a garbage range to the server.
 */
export function monthKeyToDateRange(monthKey) {
  const m = /^(\d{4})-(\d{2})$/.exec(String(monthKey || ''));
  if (!m) return null;
  const y = Number(m[1]);
  const mo = Number(m[2]);
  if (!(mo >= 1 && mo <= 12)) return null;
  const from = new Date(y, mo - 1, 1);
  const to   = new Date(y, mo, 0); // day 0 of next month = last day of this month
  return { from_date: _isoLocal(from), to_date: _isoLocal(to) };
}

/** @returns {string} current calendar month as 'YYYY-MM'. */
export function currentMonthKey() {
  return _monthKey(new Date());
}
