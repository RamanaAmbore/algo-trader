/**
 * navCardBreakdown.js — pure per-account row-building helpers for the
 * FIRM NAV panel's three click-to-explain popups (Day P&L / Realized /
 * Unrealized) on the public /performance page's NavCard.svelte.
 *
 * Each popup shows a two-leg account breakdown: two source legs (e.g.
 * "Positions" + "Holdings") outer-joined by account, plus a combined
 * column. `buildBreakdownRows` is the one entry point NavCard.svelte
 * calls for all three popups — it never lets the popup's own rows
 * silently disagree with the figure already displayed on the card:
 *
 *   - `buildTwoLegAccountRows` outer-joins the two per-account maps (a
 *     row exists whenever EITHER leg has an entry for that account —
 *     never requires both; a leg absent for a present account renders
 *     as `null`, never a fabricated 0).
 *   - `buildBreakdownRows` then reconciles the rows' own combined sum
 *     against the authoritative `cardTotal` the operator already sees
 *     (e.g. `combineFirmDayPnlLegs(...)`, `portfolioAggregates.
 *     unrealizedTotal`, or the page's own `_realizedTotal`). Any
 *     residual (e.g. a source row that carried no account field, so it
 *     was never bucketed by either leg map) is surfaced as a single
 *     synthetic "Unattributed" row rather than silently dropped — this
 *     guarantees the popup's rows always sum to the card's own number
 *     BY CONSTRUCTION, never two independently-computed totals that
 *     could drift apart.
 *
 * No Svelte/rune import — plain, pure, synchronous functions only, so
 * this file is directly importable by Vitest (see CLAUDE.md's
 * "Frontend SWR extension" / reactive-safety invariant: a `.svelte.js`
 * rune module can't be imported into this project's Vitest harness).
 */

/** Keys never treated as a real account — aggregate sentinels some
 *  source maps (e.g. `positionsDayPnlStore.byAccount`,
 *  `holdingsDayPnlStore.byAccount`) carry alongside real per-account
 *  entries ('TOTAL'), plus the literal `''` bucket
 *  `portfolioStore.svelte.js`'s per-account maps use for a source row
 *  that carried no `account` field at all (never silently dropped from
 *  the map's own full sum — see that file's `_positionsUnrealizedByAccount`
 *  / `_liveHoldingsTotalByAccount` / `_todaysClosedRealizedByAccount`
 *  comments). Excluding `''` from the outer-join DISPLAY still lets its
 *  value flow into `buildBreakdownRows`'s own reconciliation residual
 *  below, surfacing as a genuine "Unattributed" row — never silently
 *  dropped, never shown as a fake blank-named "account" row either. */
const _EXCLUDE_DEFAULT = ['TOTAL', ''];

/**
 * Uppercases every key of a per-account map — defensive normalization
 * for a source whose casing convention isn't guaranteed to match this
 * app's own `.toUpperCase()` account-key convention (e.g. an admin-
 * unmasked real broker code from `net_account_totals`, as opposed to
 * `positionsDayPnlStore.byAccount` / `portfolioAggregates.*ByAccount`,
 * which are already built with `.toUpperCase()` keys at the source).
 * Without this, the SAME account could silently split into two rows
 * in an outer join purely due to a casing mismatch between the two
 * legs. Collisions (two differently-cased input keys that uppercase to
 * the same key) sum together — never silently drop one.
 *
 * @param {Record<string, number>|null|undefined} map
 * @returns {Record<string, number>}
 */
export function uppercaseKeys(map) {
  if (!map) return {};
  /** @type {Record<string, number>} */
  const out = {};
  for (const [k, v] of Object.entries(map)) {
    const key = String(k).toUpperCase();
    out[key] = (out[key] ?? 0) + (Number(v) || 0);
  }
  return out;
}

/**
 * Outer-join two per-account numeric maps into one row per account
 * present in EITHER map.
 *
 * @param {Record<string, number>|null|undefined} legA
 * @param {Record<string, number>|null|undefined} legB
 * @param {{ legAKey?: string, legBKey?: string, exclude?: string[] }} [opts]
 * @returns {{ rows: Array<Record<string, any>>, combinedSum: number }}
 */
export function buildTwoLegAccountRows(legA, legB, opts = {}) {
  const legAKey = opts.legAKey ?? 'legA';
  const legBKey = opts.legBKey ?? 'legB';
  const exclude = new Set(opts.exclude ?? _EXCLUDE_DEFAULT);
  const a = legA || {};
  const b = legB || {};

  const accounts = new Set();
  for (const k of Object.keys(a)) if (!exclude.has(k)) accounts.add(k);
  for (const k of Object.keys(b)) if (!exclude.has(k)) accounts.add(k);

  const rows = [];
  let combinedSum = 0;
  for (const account of accounts) {
    const hasA = Object.prototype.hasOwnProperty.call(a, account);
    const hasB = Object.prototype.hasOwnProperty.call(b, account);
    const av = hasA ? a[account] : null;
    const bv = hasB ? b[account] : null;
    const combined = (av == null && bv == null) ? null : (Number(av) || 0) + (Number(bv) || 0);
    if (combined != null) combinedSum += combined;
    rows.push({ account, [legAKey]: av, [legBKey]: bv, combined });
  }

  rows.sort((x, y) => (x.account < y.account ? -1 : x.account > y.account ? 1 : 0));
  return { rows, combinedSum };
}

/**
 * Builds the final row set + pinned total for a NavCard breakdown
 * popup. `cardTotal == null` means "genuinely unknown" (the caller
 * should gate the popup's own clickability on this, same missing-vs-
 * zero convention used everywhere else in this codebase) — returns
 * `{ rows, total: null }` rather than throwing.
 *
 * @param {Record<string, number>|null|undefined} legA
 * @param {Record<string, number>|null|undefined} legB
 * @param {number|null|undefined} cardTotal
 * @param {{ legAKey?: string, legBKey?: string, exclude?: string[], epsilon?: number }} [opts]
 * @returns {{ rows: Array<Record<string, any>>, total: number|null }}
 */
export function buildBreakdownRows(legA, legB, cardTotal, opts = {}) {
  const { rows, combinedSum } = buildTwoLegAccountRows(legA, legB, opts);
  if (cardTotal == null) return { rows, total: null };

  const epsilon = opts.epsilon ?? 0.01;
  const legAKey = opts.legAKey ?? 'legA';
  const legBKey = opts.legBKey ?? 'legB';
  const residual = cardTotal - combinedSum;

  const finalRows = Math.abs(residual) > epsilon
    ? [...rows, { account: 'Unattributed', [legAKey]: null, [legBKey]: null, combined: residual }]
    : rows;

  return { rows: finalRows, total: cardTotal };
}
