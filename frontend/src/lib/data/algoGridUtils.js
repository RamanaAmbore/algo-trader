/**
 * algoGridUtils.js — shared ag-Grid helpers for the algo dark theme.
 *
 * Centralises column header class, value formatters, direction cellClass,
 * and the common base grid options so every algo-palette grid (dashboard,
 * NavBreakdown, derivatives, etc.) reads from one source and stays
 * visually consistent.
 *
 * Usage:
 *   import { NUMERIC_HDR, agNumFmt, agAggFmt, agPctFmt, agDirCell, agDirCellText, mkBaseGridOpts }
 *     from '$lib/data/algoGridUtils.js';
 */

import { priceFmt, pctFmt, aggCompact } from '$lib/format';

/** True when the viewport is narrow (≤720px) at module evaluation time.
 *  Used to set rowHeight so CSS and JS stay in sync on mobile. */
const _isMobile = typeof window !== 'undefined' && window.innerWidth <= 720;

/** Header class for right-aligned numeric columns. */
export const NUMERIC_HDR = 'ag-right-aligned-header';

/**
 * Canonical 3-state column-sort cycle — asc → desc → unsorted (null
 * restores natural row order). SSOT for every ag-Grid instance's
 * `sortingOrder` AND for the hand-rolled (non-ag-Grid) column-sort
 * utility (`columnSort.js`), so a click cycles through the exact same
 * states everywhere in the app — mechanism, not just look.
 */
export const SORT_CYCLE = /** @type {('asc'|'desc'|null)[]} */ (['asc', 'desc', null]);

/**
 * Canonical defaultColDef shape shared by every algo dark-palette
 * ag-Grid instance. `mkBaseGridOpts()` spreads a fresh copy of this
 * into its own `defaultColDef` below.
 */
export const DEFAULT_COL_DEF = /** @type {import('ag-grid-community').ColDef} */ ({
  resizable: true,
  sortable: true,
  suppressMovable: true,
  suppressHeaderMenuButton: true,
});

/**
 * valueFormatter — en-IN price format (₹X,XX,XXX.XX).
 * '—' for null / undefined.
 * @param {{ value: any }} p
 */
export const agNumFmt = ({ value }) =>
  value == null ? '—' : priceFmt(value);

/**
 * valueFormatter — compact aggregate format (1.23L, 45.6K, etc.).
 * '—' for null / undefined.
 * @param {{ value: any }} p
 */
export const agAggFmt = ({ value }) =>
  value == null ? '—' : aggCompact(value);

/**
 * valueFormatter — percentage with a '%' suffix.
 * '—' for null / undefined.
 * @param {{ value: any }} p
 */
export const agPctFmt = ({ value }) =>
  value == null ? '—' : `${pctFmt(value)}%`;

/**
 * cellClass factory — direction-coloured numeric cell.
 * Returns the ag-Grid right-align class + the algo theme's
 * pnl-gain / pnl-loss / pnl-zero colour class.
 * @param {import('ag-grid-community').CellClassParams} p
 */
export const agDirCell = (p) =>
  `ag-right-aligned-cell ${p.value > 0 ? 'pnl-gain' : p.value < 0 ? 'pnl-loss' : 'pnl-zero'}`;

/**
 * cellClass factory — direction-coloured text only (no background tint).
 * Uses dir-gain / dir-loss / dir-flat CSS classes (text-only with !important,
 * overriding the base .ag-cell !important rule by last-declaration order).
 *
 * 2026-09 audit: this default (amber-for-negative) does NOT match
 * PositionStrip's actual `.ps-neg` convention (red, var(--c-short)) for
 * genuine P&L columns — it was a NavBreakdown-only choice that got
 * over-applied to Day P&L / Lifetime P&L (see mkDirCellText below, which
 * NavBreakdown's Day/Lifetime P&L columns now use instead). This default
 * remains correct/unchanged for every OTHER caller (margin, cash,
 * holdings value, and NavBreakdown's Expiry P&L column, which is
 * genuinely amber-flavoured regardless of sign on PositionStrip's own
 * `.ps-exp` pill) — none of those were asked to change in this pass.
 *   positive → --algo-green, negative → --algo-amber, zero/neutral → --algo-dim (muted;
 *   app.css's .dir-flat rule — kept in sync with pnl-zero's identical muted-zero choice)
 * @param {import('ag-grid-community').CellClassParams} p
 * @returns {string}
 */
export const agDirCellText = (p) => {
  const v = p.value ?? 0;
  return `ag-right-aligned-cell ${v > 0 ? 'dir-gain' : v < 0 ? 'dir-loss' : 'dir-flat'}`;
};

/**
 * cellClass factory — parameterised variant of agDirCellText. Default
 * (no options / `{}`) is byte-identical behaviour to agDirCellText
 * (amber-for-negative) — every existing caller is unaffected. Pass
 * `{ lossRed: true }` for genuine P&L columns where negative should read
 * as a LOSS (red, var(--c-short) via the `dir-loss-red` class) — matching
 * PositionStrip's `.ps-neg` convention (A6, 2026-09 audit: NavBreakdown's
 * Day P&L / Lifetime P&L columns were wrongly using the amber-for-
 * negative default, a misapplication of the Expiry P&L column's
 * genuinely-flat-amber-regardless-of-sign exception to columns that
 * should behave like every other P&L surface).
 * @param {{ lossRed?: boolean }} [opts]
 * @returns {(p: import('ag-grid-community').CellClassParams) => string}
 */
export function mkDirCellText(opts = {}) {
  const lossClass = opts.lossRed ? 'dir-loss-red' : 'dir-loss';
  return (p) => {
    const v = p.value ?? 0;
    return `ag-right-aligned-cell ${v > 0 ? 'dir-gain' : v < 0 ? lossClass : 'dir-flat'}`;
  };
}

/**
 * mkBaseGridOpts — returns a fresh base config object for every ag-Grid
 * instance on the algo dark palette pages. Merges in `overrides` on top
 * so callers can extend without spreading the whole object manually.
 *
 * Includes:
 *   - theme: 'legacy' (required for ag-theme-quartz + ag-theme-algo class combo)
 *   - defaultColDef: resizable, sortable, non-movable, no header menu
 *   - sortingOrder: ['asc', 'desc', null] — matches the historical dashboard
 *     _baseGridOpts so W/L grid column sorts don't regress
 *   - rowHeight: 26 (desktop) / 34 (mobile) — must match --ag-row-height CSS var
 *     (app.css `--grid-row-height`, the Derivatives Legs-grid-based SSOT,
 *     2026-10). Callers MUST also set
 *     el.style.setProperty('--ag-row-height', `${rowH}px`) on
 *     the grid container element to keep JS rowHeight and CSS centering var in sync.
 *   - getRowId: symbol → account → '' (for in-place rowData updates)
 *
 * @param {object} [overrides]
 * @returns {object}
 */
export function mkBaseGridOpts(overrides = {}) {
  return {
    theme: 'legacy',
    defaultColDef: { ...DEFAULT_COL_DEF },
    sortingOrder: SORT_CYCLE,
    rowHeight: _isMobile ? 34 : 26,
    // headerHeight mirrors rowHeight (2026-10-18) — header row was never
    // explicitly sized anywhere in the codebase, defaulting to ag-Grid's
    // own taller built-in header height and visually mismatching the
    // data rows beneath it.
    headerHeight: _isMobile ? 34 : 26,
    getRowId: ({ data }) => {
      if (!data) return '';
      if (data.symbol)  return String(data.symbol);
      if (data.account) return String(data.account);
      return '';
    },
    ...overrides,
  };
}

/**
 * pinColumnsThrough — returns a NEW column-def array with every column
 * from the start UP TO AND INCLUDING the one matching `throughField`
 * (matched against `field` or `colId`) marked `pinned: 'left'`. Columns
 * after that point are returned UNCHANGED — including their own
 * `pinned` value, if any, so a column pinned for an unrelated reason
 * further along the array is never silently un-pinned by this call.
 *
 * Built 2026-11-29 (operator: "you specify a column all the columns
 * including the specified column is pinned... this is reusable code...
 * this can be applied to algo site") to replace hand-adding `pinned:
 * 'left'` to each individual column def one at a time — the pattern
 * every pinned-column grid on PerformancePage.svelte used before this
 * (and that any algo-site grid can now reuse the same way, passing its
 * own column-def array and the field/colId it wants pinning to stop
 * at — e.g. 'account' for a grid that leads with Account, or
 * 'tradingsymbol' for one that leads with Symbol).
 *
 * Never mutates the input array or its column-def objects (each
 * returned entry up to and including the match is a shallow copy) —
 * safe to call on a `$derived`'s own column-def array without the
 * original surviving as a stale alias elsewhere.
 *
 * If `throughField` matches no column, every column in the array is
 * returned pinned (fails toward "more pinned", not silently inert) —
 * call it with a field you've confirmed exists in the array, the same
 * way every hand-written `pinned: 'left'` call site already had to.
 *
 * @param {Array<object>} colDefs
 * @param {string} throughField - a `field` or `colId` value present in `colDefs`
 * @returns {Array<object>}
 */
export function pinColumnsThrough(colDefs, throughField) {
  let reached = false;
  return colDefs.map((col) => {
    if (reached) return col;
    const isMatch = col.field === throughField || col.colId === throughField;
    if (isMatch) reached = true;
    return { ...col, pinned: /** @type {'left'} */ ('left') };
  });
}

/**
 * syncGridRowHeightVar — sets the --ag-row-height CSS custom property on
 * a grid container element to match the JS rowHeight. Call this immediately
 * after createGrid() to ensure ag-Grid's legacy theme line-height derivation
 * (used for cell text vertical centering) stays in sync with the actual row height.
 *
 * Usage:
 *   const grid = createGrid(el, mkBaseGridOpts());
 *   syncGridRowHeightVar(el);
 *
 * @param {HTMLElement} gridEl - The grid container element (passed to createGrid)
 */
export function syncGridRowHeightVar(gridEl) {
  const rowH = _isMobile ? 34 : 26;
  gridEl.style.setProperty('--ag-row-height', `${rowH}px`);
}
