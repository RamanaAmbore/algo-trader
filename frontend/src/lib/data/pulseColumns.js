// pulseColumns.js — ag-Grid column-definition factories for MarketPulse.
//
// Every factory accepts ACCESSOR FUNCTIONS (getters) for any reactive
// state that is reassigned in the Svelte component (e.g. _ltpFlashUp
// is `$state(new Set())` and gets reassigned each tick). Plain values
// are accepted for stable references (_mpFlash, formatters, RA const).
//
// Pattern:
//   mkLtpCol({ getLiveLtpSnap, getLtpFlashUp, getLtpFlashDown, ... })
//   NOT: mkLtpCol({ liveLtpSnap, ltpFlashUp, ... })  ← frozen snapshot
//
// The factories are called ONCE at onMount (inside mountGrid) and the
// column-definition objects are handed to ag-Grid, which holds onto the
// closures. Accessors ensure the closures see the current $state value
// on every ag-Grid redraw — not the stale binding captured at mount.

import { aggCompact, ltpDayClass, pctFmtGrid as _pctFmtGrid } from '$lib/format.js';
import { dayChangePct } from '$lib/data/nav.js';
import { positionStateBadge } from '$lib/data/positionStateBadge.js';
import { pulseDisplayQty } from '$lib/data/lotsForRow.js';
import { getInstrument } from '$lib/data/instruments';

/** Minimal HTML-escape for values interpolated into a cellRenderer's
 *  returned string (ag-Grid sets it via innerHTML) — the glyph is a
 *  backend-controlled group id (e.g. "P1"/"PIN4") in practice, but this
 *  column renders it raw either way, so escape defensively. */
function _escHtml(/** @type {string} */ s) {
  return String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

// ─── Pure helpers ────────────────────────────────────────────────────

// ── Magnitude-tiered flash helpers ──────────────────────────────────
// Three tiers: sm (absPct < 0.5), default (0.5–2), lg (≥ 2).
// Pairs with the CSS keyframes added to app.css in the same change set.

/**
 * Map an absolute percentage change to a tier suffix.
 * Returns 'sm', 'lg', or '' (default tier).
 * @param {number} absPct
 * @returns {'sm'|'lg'|''}
 */
function _flashTier(absPct) {
  return absPct >= 2 ? 'lg' : absPct < 0.5 ? 'sm' : '';
}

/**
 * Return the text-color flash CSS class for direction + magnitude.
 * e.g. 'ltp-tc-flash-up', 'ltp-tc-flash-up-sm', 'ltp-tc-flash-up-lg'.
 * @param {'up'|'down'} dir
 * @param {number} absPct
 * @returns {string}
 */
export function _tcFlashClass(dir, absPct) {
  const t = _flashTier(absPct);
  return `ltp-tc-flash-${dir}${t ? '-' + t : ''}`;
}

/**
 * Return the background-cascade flash CSS class for direction + magnitude.
 * e.g. 'tf-up', 'tf-up-sm', 'tf-up-lg'.
 * @param {'up'|'down'} dir
 * @param {number} absPct
 * @returns {string}
 */
function _bgFlashClass(dir, absPct) {
  const t = _flashTier(absPct);
  return `tf-${dir}${t ? '-' + t : ''}`;
}

/**
 * Map a numeric P&L value to a CSS direction class.
 * Pure function — safe to call anywhere without reactive context.
 * @param {number|null|undefined} v
 * @returns {string}
 */
export function dirCls(v) {
  if (v == null) return 'cell-flat';
  if (v > 0) return 'cell-pos';
  if (v < 0) return 'cell-neg';
  return 'cell-flat';
}

// ─── Shared column factories ─────────────────────────────────────────

/**
 * Build the `cellClass` function used for P&L and Day-P&L columns.
 * Merges directional text colouring, mp-pnl-cell bg tint, and
 * LTP-cascade / poll-diff tick flash.
 *
 * @param {{
 *   RA: string | ((p: any) => string | string[]),
 *   getMpFlash: () => ReturnType<typeof import('$lib/data/tickFlash.svelte.js').createTickFlash>,
 *   getLtpFlashUp: () => Set<string>,
 *   getLtpFlashDown: () => Set<string>,
 *   getLtpFlashPct?: () => Map<string, number>,
 * }} opts
 * @returns {(p: any, field: string) => string}
 */
export function mkPnlCellClass({ RA, getMpFlash, getLtpFlashUp, getLtpFlashDown, getLtpFlashPct }) {
  return (p, field) => {
    return `${RA} ${dirCls(p.value)}`;
  };
}

/**
 * Build the resolver used by LTP valueGetter + _ltpCol.cellClass.
 * Returns null when no positive price is available so cells render "—".
 *
 * @param {{ getLiveLtpSnap: () => Record<string, number> }} opts
 * @returns {(p: any) => number|null}
 */
export function mkResolveCellLtp({ getLiveLtpSnap }) {
  return (p) => {
    if (!p?.data) return null;
    const snap = getLiveLtpSnap();
    // For MCX mover rows, tradingsymbol is the bare commodity root
    // (CRUDEOIL) while SSE ticks are keyed on the resolved front-month
    // contract (CRUDEOIL26JUNFUT). Try quote_symbol first so the LTP
    // cell reads the sub-second SSE value rather than falling through
    // to the 30 s polled last_price.
    const quoteSym = p.data.quote_symbol ? String(p.data.quote_symbol).toUpperCase() : null;
    if (quoteSym) {
      const liveBySym = snap[quoteSym];
      if (typeof liveBySym === 'number' && liveBySym > 0) return liveBySym;
    }
    const sym  = String(p.data.tradingsymbol || '').toUpperCase();
    const live = snap[sym];
    if (typeof live === 'number' && live > 0) return live;
    // p.data.ltp is the broker-seed value (ltp_ts=0); valid fallback before first SSE tick
    const polled = Number(p.data.ltp);
    if (Number.isFinite(polled) && polled > 0) return polled;
    return null;
  };
}

// ─── Symbol columns ──────────────────────────────────────────────────

/**
 * Left-grid symbol column (Pinned / Watchlist / Movers).
 * @param {{ symRenderer: (p: any) => any }} opts
 */
export function mkSymColLeft({ symRenderer }) {
  return {
    field: 'tradingsymbol', headerName: 'Symbol', width: 168, pinned: 'left',
    cellRenderer: symRenderer, sortable: true,
    cellClass: 'ag-col-sym ag-col-sym-left ag-col-fill',
    cellClassRules: {
      'chg-up':   p => !p.data?._isUnderlyingAnchor && (p.data?.change_pct ?? 0) > 0,
      'chg-down': p => !p.data?._isUnderlyingAnchor && (p.data?.change_pct ?? 0) < 0,
      // Underlying-anchor row (2026-10-18, operator: "add gray kind of
      // vertical bar on the right of the symbol... refer to other rows
      // as reference") — same right-edge ::after bar every other symbol
      // cell gets via chg-up/chg-down, neutral/gray instead of green/red
      // since the anchor isn't a directional position.
      'sym-anchor-bar': p => !!p.data?._isUnderlyingAnchor,
    },
  };
}

/**
 * Right-grid symbol column (Positions / Holdings) with account-tinted bg.
 * @param {{ symRenderer: (p: any) => any }} opts
 */
export function mkSymColRight({ symRenderer }) {
  return {
    field: 'tradingsymbol', headerName: 'Symbol', width: 168, pinned: 'left',
    cellRenderer: symRenderer, sortable: true,
    cellClass: 'ag-col-sym ag-col-fill mp-sym-acct',
    cellClassRules: {
      'chg-up':   p => !p.data?._isUnderlyingAnchor && (p.data?.change_pct ?? 0) > 0,
      'chg-down': p => !p.data?._isUnderlyingAnchor && (p.data?.change_pct ?? 0) < 0,
      // See mkSymColLeft's matching comment — same gray-bar treatment.
      'sym-anchor-bar': p => !!p.data?._isUnderlyingAnchor,
    },
    cellStyle: (p) => {
      if (p.data?._isTotal) return {};
      const color = p.data?._acctColor ?? null;
      if (!color) return {};
      return { '--mp-sym-acct-color': color };
    },
  };
}

// ─── Sparkline column ────────────────────────────────────────────────

/**
 * 5-day sparkline column (both grids).
 * @param {{ sparkRenderer: (p: any) => any }} opts
 */
export function mkSparkCol({ sparkRenderer }) {
  return {
    field: 'tradingsymbol', headerName: '5d', width: 44, minWidth: 44,
    maxWidth: 48, colId: 'sparkline',
    cellRenderer: (p) => (p.data?._isTotal) ? '' : sparkRenderer(p),
    sortable: false, resizable: false,
    cellClass: 'spark-cell',
    headerClass: 'ag-header-cell-spark',
  };
}

// ─── LTP column ──────────────────────────────────────────────────────

// Legacy `ltp_source` value → normalised `price_source` value. The
// backend renamed the field in Jul 2026 (unified animation model);
// the old value only appears on cached responses served during the
// deploy window. `snapshot` maps to `snapshot_settled` (safe default).
function _normalisePriceSource(row) {
  if (!row) return 'live';
  const ps = row.price_source ?? row.ltp_source ?? 'live';
  if (ps === 'snapshot') return 'snapshot_settled';
  return ps;
}

// Under the unified model, `is_animating` is the SINGLE decision point
// for cell animation. Rows on a currently-open exchange animate; rows
// carrying a close-snapshot LTP freeze. Defaults to true (animating) so
// rows without the field (movers, watchlist) keep live-flash behaviour
// rather than being incorrectly frozen. The legacy price_source fallback
// is removed — it produced false-negatives during market hours when the
// field was absent (e.g. movers rows), which suppressed tick-flash and
// added the ltp-snap class even on live-price rows.
function _isAnimating(row) {
  if (!row) return true;
  if (typeof row.is_animating === 'boolean') return row.is_animating;
  return true;
}

// Resolve the avg price for a row — positions take precedence over holdings.
function _ltpAvgFor(row) {
  if (row.qty_pos && row.avg_pos) return row.avg_pos;
  if (row.qty_hold && row.avg_hold) return row.avg_hold;
  return null;
}

// Return the background tick-flash class for a symbol, or null when not flashing.
// Uses getter functions (not frozen Set values) so the closure stays live.
// Background flash (tf-up / tf-down) is used on LTP cells — background pulse
// communicates tick direction without fighting the persistent ltpDayClass text color.
function _ltpFlashClass(sym, getLtpFlashUp, getLtpFlashDown) {
  if (getLtpFlashUp?.().has(sym)) return 'tf-up';
  if (getLtpFlashDown?.().has(sym)) return 'tf-down';
  return null;
}

// Return the heat class comparing `ltp` to a reference price (`ref`).
// Returns null when either value is not a positive number.
// Exported — PerformancePage.svelte's avgVsLtpCls shares this instead of
// re-deriving the same up/down/flat comparison independently (2026-10-18
// SSOT fix).
export function ltpHeatVs(ltp, ref, upCls, downCls, flatCls) {
  if (typeof ltp !== 'number' || typeof ref !== 'number' || !(ref > 0)) return null;
  return ltp > ref ? upCls : ltp < ref ? downCls : flatCls;
}

// Build the vs-avg and vs-prev heat classes for a given ltp / row.
// Exported — see ltpHeatVs comment above.
export function ltpHeatClasses(ltp, avg, prev) {
  const out = [];
  const avgCls  = ltpHeatVs(ltp, avg,  'ltp-vs-avg-up',  'ltp-vs-avg-down',  'ltp-vs-avg-flat');
  const prevCls = ltpHeatVs(ltp, prev, 'ltp-vs-prev-up', 'ltp-vs-prev-down', 'ltp-vs-prev-flat');
  if (avgCls)  out.push(avgCls);
  if (prevCls) out.push(prevCls);
  return out;
}

// Consolidate all cellClass branches for the LTP column into one named function.
// `resolveCellLtp` is the pre-bound resolver from mkResolveCellLtp so it sees
// the current live-snap map at render time (not a frozen snapshot).
function _ltpCellClass(p, RA, resolveCellLtp, getLtpFlashUp, getLtpFlashDown) {
  if (!p.data || p.data._isTotal) return RA;
  // Prefer quote_symbol over tradingsymbol so MCX mover rows (where
  // tradingsymbol is the bare commodity root e.g. "CRUDEOIL") look up
  // the flash Set using the full contract key "CRUDEOIL25AUGFUT" that
  // tickBus emits. Mirrors the same fallback in mkResolveCellLtp.
  const sym  = String(p.data.quote_symbol || p.data.tradingsymbol || '').toUpperCase();
  const ltp  = resolveCellLtp(p);
  const cls  = [RA];
  // Compute day% and dirBg upfront — needed in both animation branches.
  const pct = p.data.change_pct ?? p.data.day_pnl_pct ?? null;
  const dayPct = pct ?? null;
  const dirBg = dayPct == null ? 'cell-flat'
    : dayPct > 0.001 ? 'cell-pos'
    : dayPct < -0.001 ? 'cell-neg'
    : 'cell-flat';
  // Animation gate — tick-flash only when the row's exchange is currently open.
  if (_isAnimating(p.data)) {
    const fc = _ltpFlashClass(sym, getLtpFlashUp, getLtpFlashDown);
    if (fc) {
      cls.push(fc);
      } else {
      cls.push(dirBg);
    }
  } else {
    cls.push('ltp-snap');
    // Slight visual differentiation for the pre-settle window —
    // frontend can style .ltp-snap-unsettled with a dashed border
    // to convey "close_price not yet published".
    if (_normalisePriceSource(p.data) === 'snapshot_unsettled') cls.push('ltp-snap-unsettled');
    cls.push(dirBg);
  }
  const heatCls = ltpHeatClasses(ltp, _ltpAvgFor(p.data), p.data.close ?? null);
  for (const c of heatCls) cls.push(c);
  // Persistent text color for the LTP value — tiered by day % magnitude.
  // Prefer precomputed change_pct / day_pnl_pct (same SSOT as Day % column).
  // Falls back to computing day% from ltp vs close_price when neither field
  // is present (e.g. underlying snapshot rows where change_pct may be absent).
  cls.push(ltpDayClass(dayPct));
  return cls.join(' ');
}

/**
 * LTP column with real-time SSE tick, directional flash, and vs-avg/vs-prev
 * heat encoding. Snapshot rows (is_animating=false) render a static LTP
 * number without any visible chip — tick-flash is still gated on is_animating.
 *
 * @param {{
 *   getLiveLtpSnap: () => Record<string, number>,
 *   getLtpFlashUp: () => Set<string>,
 *   getLtpFlashDown: () => Set<string>,
 *   numFmt: (p: { value: any }) => string,
 *   RA: string | ((p: any) => string | string[]),
 *   numericHdr: string,
 * }} opts
 */
export function mkLtpCol({ getLiveLtpSnap, getLtpFlashUp, getLtpFlashDown, numFmt, RA, numericHdr }) {
  const resolveCellLtp = mkResolveCellLtp({ getLiveLtpSnap });
  return {
    colId: 'ltp', headerName: 'LTP', width: 77, minWidth: 77, maxWidth: 96,
    type: 'numericColumn', headerClass: numericHdr,
    cellClass: (p) => _ltpCellClass(p, RA, resolveCellLtp, getLtpFlashUp, getLtpFlashDown),
    valueGetter: resolveCellLtp,
    valueFormatter: (p) => (p.data?._isTotal) ? '' : numFmt({ value: p.value }),
    tooltipValueGetter: (p) => p.value == null ? 'No live price' : null,
  };
}

// ─── Prev/Open columns ───────────────────────────────────────────────

/**
 * Previous-close column.
 * @param {{ RA: string | ((p: any) => string | string[]), numericHdr: string, numFmt: (p: { value: any }) => string }} opts
 */
export function mkPrevCol({ RA, numericHdr, numFmt }) {
  return {
    field: 'close', headerName: 'P.Close', width: 68, minWidth: 68, maxWidth: 84,
    type: 'numericColumn', headerClass: numericHdr,
    cellClass: `${RA} cell-muted`,
    valueFormatter: (p) => (p.data?._isTotal) ? '' : numFmt({ value: p.value }),
  };
}

/**
 * Open price column.
 * @param {{ RA: string | ((p: any) => string | string[]), numericHdr: string, numFmt: (p: { value: any }) => string }} opts
 */
export function mkOpenCol({ RA, numericHdr, numFmt }) {
  return {
    field: 'open', headerName: 'Open', width: 68, minWidth: 68, maxWidth: 90,
    type: 'numericColumn', headerClass: numericHdr,
    cellClass: `${RA} cell-muted`,
    valueFormatter: (p) => (p.data?._isTotal) ? '' : numFmt({ value: p.value }),
  };
}

// ─── Volume / OI columns ─────────────────────────────────────────────

/**
 * Volume column.
 * @param {{ RA: string | ((p: any) => string | string[]), numericHdr: string, aggCompact: (v: number) => string }} opts
 */
export function mkVolCol({ RA, numericHdr, aggCompact }) {
  return {
    field: 'volume', headerName: 'Vol', width: 58, minWidth: 58, maxWidth: 80,
    type: 'numericColumn', headerClass: numericHdr,
    cellClass: `${RA} cell-muted`,
    valueFormatter: (p) => {
      if (p.data?._isTotal) return '';
      return (p.value == null || p.value === 0) ? '—' : aggCompact(p.value);
    },
  };
}

/**
 * Open-interest column.
 * @param {{ RA: string | ((p: any) => string | string[]), numericHdr: string, aggCompact: (v: number) => string }} opts
 */
export function mkOiCol({ RA, numericHdr, aggCompact }) {
  return {
    field: 'oi', headerName: 'OI', width: 58, minWidth: 58, maxWidth: 80,
    type: 'numericColumn', headerClass: numericHdr,
    cellClass: `${RA} cell-muted`,
    valueFormatter: (p) => {
      if (p.data?._isTotal) return '';
      return (p.value == null || p.value === 0) ? '—' : aggCompact(p.value);
    },
  };
}

// ─── Account (trailing) column ───────────────────────────────────────

/**
 * Trailing Account column for the right (Positions/Holdings) grid.
 * Renders a "STALE @ HH:MM" badge when the row came from the broker_apis
 * LKG frame cache (circuit breaker OPEN at fetch time).
 *
 * No `ag-col-acct` stripe/tint here (2026-09 fix) — the shared identity
 * decoration (left-border stripe + 14% bg tint via `--acct-color`, see
 * app.css's `.ag-theme-algo .ag-col-acct` rule) is reserved for grids
 * where Account is the FIRST column (NavBreakdown, BrokerHealthBadge,
 * dashboard Nav/Equity/Capital). This grid's Account column is TRAILING
 * (last, after St/Symbol/LTP/.../OI) — operator ruling: decoration only
 * applies to first-column account cells; a trailing account renders as
 * a plain cell (still monospace via `mp-acct-cell` for +N badge
 * alignment, just no colour identity stripe/tint).
 *
 * @param {{ RA: string | ((p: any) => string | string[]) }} opts
 */
export function mkAcctColTrailing({ RA }) {
  return {
    field: '_acct_display', headerName: 'Account', colId: 'account',
    // Width normalized to the canonical algo-page "Account" column (90/70/110,
    // 2026-11-29 cross-grid width consistency pass) — matches NavBreakdown,
    // BrokerHealthBadge, mkPosSummaryCols/mkHoldSummaryCols/mkFundsCols below,
    // and the history page's Tradebook/Ledger Account columns. Width-only; the
    // decoration difference (no ag-col-acct stripe/tint here — see the comment
    // block above) is untouched by this pass.
    width: 90, minWidth: 70, maxWidth: 110,
    cellClass: 'mp-acct-cell',
    valueGetter: (p) => {
      if (p.data?._isTotal) return '';
      const accts = p.data?.accounts;
      if (!accts) return '';
      const list = accts instanceof Set ? Array.from(accts) : Array.isArray(accts) ? accts : [];
      if (list.length === 0) return '';
      if (list.length === 1) return list[0];
      return `${list[0]} +${list.length - 1}`;
    },
    cellRenderer: (p) => {
      const val = p.valueFormatted ?? p.value ?? '';
      const stale = p.data?.account_stale === true;
      const since = p.data?.account_stale_since;
      if (!stale || !since) return val || '';
      const el = document.createElement('span');
      el.style.cssText = 'display:flex;align-items:center;gap:4px;white-space:nowrap;overflow:hidden;';
      const name = document.createElement('span');
      name.textContent = val;
      name.style.cssText = 'overflow:hidden;text-overflow:ellipsis;';
      const badge = document.createElement('span');
      badge.textContent = `STALE@${since.replace(' IST', '')}`;
      // P0 audit fix (2026-10) — this badge renders inside a
      // `.row-account-stale` row, which applies `opacity: 0.62` to the
      // whole row (app.css ~line 1069). CSS opacity compounds with the
      // badge's own alpha multiplicatively against the row's backdrop,
      // so the OLD rgba(148,163,184,0.75) landed at an effective alpha
      // of 0.75*0.62≈0.47 — measured ~2.3:1 against the grid's
      // #1d2a44 background (ag-theme-algo), far under WCAG AA.
      // var(--text-med) (#b8c5d9) was the first candidate tried, but it
      // only clears 0.62*1.0=0.62 effective alpha post-compounding,
      // which still measures ~4.10:1 (verified numerically) — short of
      // 4.5:1. var(--text-hi) (white, same neutral/slate family, not a
      // new hue) clears ~6.43:1 post-compounding, comfortably past the
      // bar while staying in the existing slate/gray treatment.
      badge.style.cssText = 'font-size:var(--fs-xs);color:var(--text-hi);flex-shrink:0;';
      badge.title = `Last live data: ${since}`;
      el.appendChild(name);
      el.appendChild(badge);
      return el;
    },
  };
}

// ─── Left column-def array ───────────────────────────────────────────

/**
 * Build the left-grid column-def array (Pinned / Watchlist / Movers).
 * Inlines the Day % column (no factory needed — it's one-off).
 *
 * @param {{
 *   symColLeft: any,
 *   sparkCol: any,
 *   ltpCol: any,
 *   prevCol: any,
 *   openCol: any,
 *   volCol: any,
 *   oiCol: any,
 *   numericHdr: string,
 *   dirCellClass: (p: any) => string,
 *   pctFmtGrid: (p: { value: any }) => string,
 *   getMpFlash?: () => ReturnType<typeof import('$lib/data/tickFlash.svelte.js').createTickFlash>,
 * }} opts
 * @returns {any[]}
 */
export function mkLeftColDefs({ symColLeft, sparkCol, ltpCol, prevCol, openCol, volCol, oiCol, numericHdr, dirCellClass, pctFmtGrid, getMpFlash }) {
  const changePctCellClass = (p) => dirCellClass(p);
  return /** @type {any[]} */ ([
    symColLeft,
    sparkCol,
    ltpCol,
    { field: 'change_pct', headerName: 'Chg %', colId: 'left_change_pct',
      width: 64, type: 'numericColumn', headerClass: numericHdr,
      cellClass: (p) => {
        const base = changePctCellClass(p);
        return base ? `${base} chg-right-sep` : 'chg-right-sep';
      },
      valueFormatter: pctFmtGrid,
      headerTooltip: 'Raw symbol day-change % (no qty).' },
    prevCol,
    openCol,
    volCol,
    oiCol,
  ]);
}

// ─── mkRightColDefs private helpers ─────────────────────────────────

// Day P&L % — one-day return on yesterday's market value (close × qty).
// 2026-09-27 audit fix: previously read positionsDerivedStore.get(sym)/
// holdingsDayPnlStore.get(sym), both per-SYMBOL cross-account aggregates
// — a symbol held in 2+ accounts showed the SAME chg_pct on every row for
// that symbol regardless of which account that specific row belongs to.
// Computed directly from THIS row's own day_pnl/_prev_market_value
// instead (both already correctly per-row — same fields _accumTotalsRow
// reads for the TOTAL row, so the TOTAL row's chg_pct is also fixed by
// this change, automatically, via the same valueGetter).
function _dayPnlPctValueGetter(p) {
  const dayPnl = p.data?.day_pnl;
  const prevMv = Math.abs(Number(p.data?._prev_market_value)) || 0;
  return dayChangePct(dayPnl, prevMv);
}

// P&L as % of cost basis.
function _pnlPctValueGetter(p) {
  const pnl  = Number(p.data?.pnl);
  const cost = Number(p.data?._cost_basis);
  if (!Number.isFinite(pnl) || !(cost > 0)) return null;
  return (pnl / cost) * 100;
}

// Net qty (positions + holdings combined). Returns null when zero so the
// cell renders as "—" rather than "0".
//
// A closed (qty=0) F&O position falls back to the entry-size restoration
// `pulseDisplayQty` provides (via the backend-restored `row.lots` —
// mergePositionRows threads it through) — matching the derivatives Legs
// grid's own `legDisplayQty`-driven Qty/Lots parity (2026-12-03 fix; see
// `pulseDisplayQty`'s own doc for the full root-cause writeup). A real
// open position's qty_pos/qty_hold is used as-is, unaffected.
function _qtyNetValueGetter(p) {
  if (p.data?._isTotal) return null;
  const sym  = String(p.data?.tradingsymbol || '').toUpperCase();
  const inst = sym ? getInstrument(sym) : null;
  // pulseDisplayQty's base case is the exact original qty_pos+qty_hold
  // sum, unchanged; it only overrides when that sum is 0 AND the
  // backend-restored row.lots marker is present (closed F&O leg) — see
  // that function's own doc for why it never branches on instrument
  // type first.
  const q = pulseDisplayQty(p.data, inst);
  return q === 0 ? null : q;
}

// Overnight qty carried into today's session (positions only — holdings have
// no overnight_quantity concept). Summed across accounts by mergePositionRows
// (pulseUnified.js) onto row.overnight_qty. Returns null when zero/absent so
// the cell renders as "—" rather than "0".
function _overnightQtyValueGetter(p) {
  if (p.data?._isTotal) return null;
  const oq = Number(p.data?.overnight_qty) || 0;
  return oq === 0 ? null : oq;
}

// ─── Right column-def array ──────────────────────────────────────────

/**
 * Build the right-grid column-def array (Positions / Holdings).
 *
 * @param {{
 *   symColRight: any,
 *   sparkCol: any,
 *   ltpCol: any,
 *   prevCol: any,
 *   openCol: any,
 *   volCol: any,
 *   oiCol: any,
 *   acctColTrailing: any,
 *   RA: string | ((p: any) => string | string[]),
 *   numericHdr: string,
 *   pnlCellClass: (p: any, field: string) => string,
 *   dirCellClass: (p: any) => string,
 *   pctFmtGrid: (p: { value: any }) => string,
 *   aggFmtGrid: (p: { value: any }) => string,
 *   numFmt: (p: { value: any }) => string,
 *   qtyFmt: (v: number) => string,
 *   lotsForRow: (row: any) => number|null,
 *   fmtLots: (v: number|null|undefined) => string,
 *   getExpPnlForRow?: (row: any) => {exp_pnl: number|null, extrinsic: number|null}|null,
 *   getMpFlash?: () => ReturnType<typeof import('$lib/data/tickFlash.svelte.js').createTickFlash>,
 *   getLtpFlashUp?: () => Set<string>,
 *   getLtpFlashDown?: () => Set<string>,
 *   getLiveLtpSnap?: () => Record<string, number>,
 * }} opts
 * @returns {any[]}
 */
export function mkRightColDefs({
  symColRight, sparkCol, ltpCol, prevCol, openCol, volCol, oiCol, acctColTrailing,
  RA, numericHdr,
  pnlCellClass, dirCellClass, pctFmtGrid, aggFmtGrid, numFmt, qtyFmt,
  lotsForRow, fmtLots,
  getExpPnlForRow,
  getMpFlash,
  getLtpFlashUp,
  getLtpFlashDown,
  getLiveLtpSnap,
}) {
  return /** @type {any[]} */ ([
    { headerName: 'St', field: 'pair_group_key', colId: 'pos_state',
      hide: false,
      width: 28, minWidth: 28, maxWidth: 28,
      pinned: 'left', resizable: false, sortable: false, suppressMovable: true,
      // Body badge is flex-centered (.ag-cell-pair-state in app.css); the
      // header label had no matching override and sat left-aligned in
      // the 28px track (operator: "st header also should be centered
      // horizontally"). Mirrors the existing .ag-header-cell-spark
      // center-override pattern in app.css.
      headerClass: 'ag-header-cell-state',
      headerTooltip: 'Position state: Auto-paired (cyan) · Orphan (◇ amber). Click for info.',
      // Shared priority logic (auto-paired > orphan — GTT branch removed
      // 2026-11, Track 3 T3.4 Bracket/Template/GTT removal) lives in
      // positionStateBadge.js — PerformancePage.svelte's own St column
      // now calls the same shared function too (converted 2026-10-18).
      cellStyle: (p) => {
        const badge = positionStateBadge(p.data);
        if (badge.state == null) return {};
        /** @type {Record<string, string>} */
        const style = { background: badge.bg, color: badge.color };
        if (badge.border) style.border = badge.border;
        return style;
      },
      // Real <button> (not a styled span) so mouse AND touch activate it,
      // and it's keyboard-focusable — returned as an HTML string (ag-Grid
      // sets this via innerHTML) rather than built with
      // document.createElement so the renderer stays unit-testable under
      // this suite's node Vitest environment (no DOM available). Click
      // routing lives in MarketPulse.svelte's `_tryHandleRowButton`
      // (`.pos-state-badge-btn` closest-check), matching the existing
      // `.sym-actions`/`.sym-move` convention in the same file. The
      // button's own `title=` IS the tooltip (hover, and the click
      // handler reads the same attribute to show it in the InfoHint
      // popup it opens) — no separate "(i)" icon (2026-10-17, operator:
      // "we don't need i for tool tip... clicking on this cell should
      // not interfear with... other elements of the row").
      cellRenderer: (p) => {
        const badge = positionStateBadge(p.data);
        if (badge.state == null) return '';
        return `<button type="button" class="pos-state-badge-btn" data-pos-state="${badge.state}" title="${_escHtml(badge.tooltip)}">${_escHtml(badge.glyph)}</button>`;
      },
      cellClass: 'ag-cell-pair-state',
    },
    symColRight,
    sparkCol,
    ltpCol,
    { field: 'day_pnl_pct', headerName: 'Chg %', colId: 'day_pnl_pct',
      width: 64, type: 'numericColumn', headerClass: numericHdr,
      // PULSE_SPEC.md §16 (reversed 2026-10-19 — operator: "ltp and chg%
      // should flash everywhere") — Chg% now flashes tf-up/tf-down when its
      // OWN displayed value genuinely changes between polls. Chg% has no
      // live-tick source (day_pnl_pct is poll-only, computed by this
      // column's own valueGetter — the raw row never carries a
      // `day_pnl_pct` field), so it reuses the same poll-diff `_mpFlash`
      // instance (threshold 0) that already drives day_pnl/pnl flash
      // elsewhere in this codebase (MarketPulse.svelte), rather than the
      // tick-bus getLtpFlashUp/Down sets the LTP column uses. Keyed by the
      // row's own unique identity (`p.data.key`, e.g. "SYM::ACCT__pos" —
      // same value `pulseRowId()` uses for ag-Grid row identity) and NOT
      // by bare symbol: the Positions grid is one row per account
      // (2026-10-17), so a shared per-symbol flash key would let two
      // accounts holding the same symbol collide their writes onto one
      // baseline. Gated on `_isAnimating` to match the LTP column's own
      // live/frozen-snapshot convention — a closed-hours frozen snapshot
      // row should not flash even if a stray poll re-delivers it.
      cellClass: (p) => {
        if (!p.data || p.data._isTotal) return RA;
        const base = `${RA} ${dirCls(p.value)} chg-right-sep`;
        if (!_isAnimating(p.data)) return base;
        const fc = getMpFlash?.()?.classOf(`${p.data.key}:day_pnl_pct`);
        return fc ? `${base} ${fc}` : base;
      },
      valueGetter: _dayPnlPctValueGetter,
      valueFormatter: pctFmtGrid,
      headerTooltip: `Day P&L as % of yesterday's market value (close × qty).` },
    { field: 'lots', headerName: 'Lots', width: 52, colId: 'lots',
      type: 'numericColumn', headerClass: numericHdr,
      cellClass: `${RA} cell-muted`,
      valueGetter: (p) => lotsForRow(p.data),
      valueFormatter: ({ value }) => fmtLots(value),
      headerTooltip: 'Qty in F&O lot units. Holdings on F&O underlyings use the underlying lot; option / futures positions use the contract lot. Cash equity + non-F&O rows read 0.' },
    // Model Price (2026-12-03) — raw per-leg model-derived fair value from
    // the frozen-vol Black-Scholes/Black-76 reprice (same repricing that
    // produces `model_day_pnl`; this is the raw price, not the delta).
    // `PositionRow.model_price` (backend/api/schemas.py) is null for a
    // pure-equity/holdings row (no F&O leg to reprice) and for an F&O leg
    // the backend's reprice couldn't resolve this cycle — never zero-filled.
    // `_isTotal` guard matches avg_combined/prevCol: summing a model price
    // across accounts/legs isn't meaningful.
    { field: 'model_price', headerName: 'Model', colId: 'model_price',
      width: 68, minWidth: 60, maxWidth: 90,
      type: 'numericColumn', headerClass: numericHdr,
      cellClass: `${RA} cell-muted`,
      valueFormatter: (p) => (p.data?._isTotal) ? '' : numFmt({ value: p.value }),
      headerTooltip: 'Model-derived fair value (frozen-vol Black-Scholes/Black-76 reprice) — options and futures only.' },
    { field: 'qty_net', headerName: 'Qty', width: 56, colId: 'qty_net',
      type: 'numericColumn', headerClass: numericHdr,
      cellClass: RA,
      valueGetter: _qtyNetValueGetter,
      valueFormatter: ({ value }) => value == null ? '' : qtyFmt(value) },
    { field: 'overnight_qty', headerName: 'O/N Qty', colId: 'overnight_qty',
      width: 62, minWidth: 56, maxWidth: 78,
      type: 'numericColumn', headerClass: numericHdr,
      cellClass: `${RA} cell-muted`,
      valueGetter: _overnightQtyValueGetter,
      valueFormatter: ({ value }) => value == null ? '' : qtyFmt(value),
      headerTooltip: 'Quantity carried overnight from yesterday\'s session close (positions only).' },
    { field: 'avg_combined', headerName: 'Avg', colId: 'avg_combined',
      width: 68, minWidth: 60, maxWidth: 90,
      type: 'numericColumn', headerClass: numericHdr,
      // Directional tint mirrors LTP/P&L cells: long (net qty > 0) = green,
      // short (net qty < 0) = red, flat/total = plain RA.
      cellClass: (p) => {
        if (!p.data || p.data._isTotal) return RA;
        const qty = (Number(p.data.qty_pos) || 0) + (Number(p.data.qty_hold) || 0);
        return `${RA} ${dirCls(qty)}`;
      },
      // Subtotal rows don't carry a combined avg_combined (summing averages
      // across accounts isn't meaningful the way summing qty/day_pnl is) —
      // blank it the same as TOTAL rather than showing an undefined-derived
      // value.
      valueFormatter: (p) => (p.data?._isTotal) ? '' : numFmt({ value: p.value }),
      headerTooltip: 'Weighted average entry across positions + holdings.' },
    prevCol,
    { field: 'day_pnl', headerName: 'Day P&L', width: 58, minWidth: 45, maxWidth: 72,
      type: 'numericColumn', headerClass: numericHdr,
      cellClass: (p) => pnlCellClass(p, 'day_pnl'),
      // baseline_stale (2026-11 Day P&L audit; 6D follow-up fixed a loss-
      // guard blind spot in the underlying value) — a daily_book snapshot
      // writer gap, not a confirmed base_pnl=0. day_pnl's own numeric value
      // is a conservative substitute (the row's own lifetime pnl, never a
      // hard 0 — see nav.js:baselineGapDayPnlSubstitute), not a genuine
      // Day P&L for this row — render "—" rather than that substitute,
      // which would misleadingly read as today's real move.
      valueFormatter: (p) => p.data?.baseline_stale === true ? '—' : aggFmtGrid(p),
      headerTooltip: 'Day P&L shows "—" when daily_book has a snapshot gap for this position (broker confirms it carried over, but no baseline was found) — never a stale lifetime total.' },
    { field: 'pnl', headerName: 'P&L', width: 58, minWidth: 45, maxWidth: 72,
      type: 'numericColumn', headerClass: numericHdr,
      cellClass: (p) => pnlCellClass(p, 'pnl'),
      valueFormatter: aggFmtGrid },
    { field: 'pnl_pct', headerName: 'P&L %', colId: 'pnl_pct',
      width: 64, type: 'numericColumn', headerClass: numericHdr,
      cellClass: (p) => `${RA} ${dirCls(p.value)}`,
      valueGetter: _pnlPctValueGetter,
      valueFormatter: pctFmtGrid,
      headerTooltip: 'P&L as % of cost basis.' },
    { field: 'pnl_per_share', headerName: 'P&L/sh', colId: 'pnl_per_share',
      width: 78, minWidth: 60, maxWidth: 96,
      type: 'numericColumn', headerClass: numericHdr,
      cellClass: (p) => pnlCellClass(p, 'pnl_per_share'),
      valueFormatter: aggFmtGrid,
      headerTooltip: 'P&L per share — live LTP minus average cost (holdings only).' },
    // Exp P&L / Extrinsic / Capt % cluster — grouped together (2026-12-03
    // reorder) rather than interleaved with P&L %/P&L per-sh, and in THIS
    // order (Extrinsic before Capt %) to match the derivatives Legs grid's
    // own column order exactly (that grid previously had Capt % before
    // Extrinsic — the two surfaces disagreed; both now match).
    ...(getExpPnlForRow ? [
      mkExpPnlCol(getExpPnlForRow, { RA: /** @type {string} */ (RA), numericHdr }),
      mkExtrinsicCol(getExpPnlForRow, { RA: /** @type {string} */ (RA), numericHdr }),
      mkCaptPctCol(getExpPnlForRow, { RA: /** @type {string} */ (RA), numericHdr }),
    ] : []),
    { field: 'inv_val', headerName: 'Invested', colId: 'inv_val',
      width: 78, type: 'numericColumn', headerClass: numericHdr,
      cellClass: `${RA} cell-muted`,
      valueFormatter: aggFmtGrid,
      headerTooltip: 'Avg cost × held qty — your invested rupees on this holding.' },
    { field: 'cur_val', headerName: 'Value', colId: 'cur_val',
      width: 78, type: 'numericColumn', headerClass: numericHdr,
      cellClass: `${RA} cell-muted`,
      valueFormatter: aggFmtGrid,
      valueGetter: (p) => {
        if (!p.data || p.data._isTotal) return p.data?.cur_val ?? null;
        const heldAbs = Math.abs(Number(p.data.qty_hold) || 0);
        if (heldAbs === 0) return null;
        if (!getLiveLtpSnap) return p.data.cur_val;
        const quoteSym = String(p.data.quote_symbol || '').toUpperCase();
        const sym = String(p.data.tradingsymbol || '').toUpperCase();
        const ltp = getLiveLtpSnap()[quoteSym || sym];
        return (ltp > 0) ? ltp * heldAbs : null;
      },
      headerTooltip: 'Live LTP × held qty — current market value of this holding.' },
    openCol,
    volCol,
    oiCol,
    acctColTrailing,
  ]);
}

// ─── Summary / Funds column arrays ───────────────────────────────────

/**
 * Positions-summary grid columns (Account | Day P&L | Day % | P&L).
 * Note: the pnlCellClass here is called without a `field` arg because
 * the summary rows have no tick-flash key — they use it only for
 * directional tinting.
 *
 * @param {{
 *   numericHdr: string,
 *   pnlCellClass: (p: any, field?: string) => string,
 *   dirCellClass: (p: any) => string,
 *   aggFmtGrid: (p: { value: any }) => string,
 *   pctFmtGrid: (p: { value: any }) => string,
 * }} opts
 * @returns {any[]}
 */
export function mkPosSummaryCols({ numericHdr, pnlCellClass, dirCellClass, aggFmtGrid, pctFmtGrid }) {
  return [
    // Width normalized to the canonical algo-page "Account" column (90/70/110,
    // 2026-11-29 cross-grid width consistency pass) — see mkAcctColTrailing's comment above.
    { field: 'account',               headerName: 'Account', width: 90, minWidth: 70, maxWidth: 110,
      cellClass: 'ag-col-fill' },
    { field: 'day_pnl',               headerName: 'Day P&L', width: 78,
      type: 'numericColumn', headerClass: numericHdr,
      cellClass: pnlCellClass, valueFormatter: aggFmtGrid },
    { field: 'day_change_percentage', headerName: 'Chg %',   width: 60,
      type: 'numericColumn', headerClass: numericHdr,
      cellClass: dirCellClass, valueFormatter: pctFmtGrid },
    { field: 'pnl',                   headerName: 'P&L',     width: 78,
      type: 'numericColumn', headerClass: numericHdr,
      cellClass: pnlCellClass, valueFormatter: aggFmtGrid },
  ];
}

/**
 * Holdings-summary grid columns (Account | Day P&L | Day % | P&L | P&L % | Value | Invested).
 *
 * @param {{
 *   RA: string | ((p: any) => string | string[]),
 *   numericHdr: string,
 *   pnlCellClass: (p: any, field?: string) => string,
 *   dirCellClass: (p: any) => string,
 *   aggFmtGrid: (p: { value: any }) => string,
 *   pctFmtGrid: (p: { value: any }) => string,
 * }} opts
 * @returns {any[]}
 */
export function mkHoldSummaryCols({ RA, numericHdr, pnlCellClass, dirCellClass, aggFmtGrid, pctFmtGrid }) {
  return [
    // Width normalized to the canonical algo-page "Account" column (90/70/110,
    // 2026-11-29 cross-grid width consistency pass) — see mkAcctColTrailing's comment above.
    { field: 'account',               headerName: 'Account', width: 90, minWidth: 70, maxWidth: 110,
      cellClass: 'ag-col-fill' },
    { field: 'day_pnl',               headerName: 'Day P&L', width: 78,
      type: 'numericColumn', headerClass: numericHdr,
      cellClass: pnlCellClass, valueFormatter: aggFmtGrid },
    { field: 'day_change_percentage', headerName: 'Chg %',   width: 60,
      type: 'numericColumn', headerClass: numericHdr,
      cellClass: dirCellClass, valueFormatter: pctFmtGrid },
    { field: 'pnl',                   headerName: 'P&L',     width: 78,
      type: 'numericColumn', headerClass: numericHdr,
      cellClass: pnlCellClass, valueFormatter: aggFmtGrid },
    { field: 'pnl_percentage',        headerName: 'P&L %',   width: 60,
      type: 'numericColumn', headerClass: numericHdr,
      cellClass: dirCellClass, valueFormatter: pctFmtGrid },
    { field: 'cur_val',               headerName: 'Value', width: 78,
      type: 'numericColumn', headerClass: numericHdr,
      cellClass: `${RA} cell-muted`, valueFormatter: aggFmtGrid },
    { field: 'inv_val',               headerName: 'Invested', width: 78,
      type: 'numericColumn', headerClass: numericHdr,
      cellClass: `${RA} cell-muted`, valueFormatter: aggFmtGrid },
  ];
}

// ─── Exp P&L + Extrinsic columns ──────────────────────────────────

/**
 * Exp P&L column — reads `getExpPnlForRow(row).exp_pnl`.
 * Blank for non-derivative rows (exp_pnl === null).
 *
 * 2026-09-27 audit fix: previously imported positionsDerivedStore
 * directly and read `.get(sym)` — a firm-wide, filter-unaware,
 * cross-account aggregate (every row for a symbol held in 2+ accounts
 * showed the SAME combined value, regardless of the operator's account
 * filter).
 *
 * 2026-10 Part A follow-up: positions rows are now one-per-account, so a
 * bare-symbol lookup (the original fix above) would show the FULL
 * cross-account total on EVERY account's own row again — just a
 * differently-shaped repeat of the same bug. `getExpPnlForRow` is now a
 * row-aware accessor (see MarketPulse.svelte's `_expPnlForRow`) that
 * resolves the row's own single account and looks up the matching
 * per-(account,symbol) entry; the TOTAL and symbol-subtotal rows instead
 * carry their own pre-summed `exp_pnl` field directly (see below) and
 * never call into this accessor.
 * @param {(row: any) => {exp_pnl: number|null, extrinsic: number|null}|null} getExpPnlForRow
 */
export function mkExpPnlCol(getExpPnlForRow, { RA = /** @type {string} */ ('ag-right-aligned-cell'), numericHdr = '' } = {}) {
  const raStr = /** @type {string} */ (RA);
  return {
    headerName: 'Exp P&L',
    colId: 'exp_pnl',
    width: 68,
    type: 'numericColumn',
    headerClass: numericHdr,
    valueGetter: p => {
      // TOTAL rows carry their own pre-summed exp_pnl (totalsRowFor,
      // pulseUnified.js) — read it directly rather than resolving a
      // per-account key that doesn't apply to this row type.
      if (p.data?._isTotal) return p.data.exp_pnl ?? null;
      // Non-derivative rows (holdings, equity positions) have no expiry
      // exposure — hide rather than show "—".
      if (!p.data?.qty_pos) return null;
      return getExpPnlForRow(p.data)?.exp_pnl ?? null;
    },
    cellClass: p => `${raStr} ${dirCls(p.value)} mp-pnl-cell`,
    valueFormatter: p => p.value != null ? aggCompact(p.value) : '',
    headerTooltip: 'Projected P&L at expiry — intrinsic value at spot minus cost basis, plus realised (options: option payoff at spot; futures: spot itself, both valued against underlying spot, not own LTP). Blank for equity rows.',
  };
}

/**
 * Extrinsic column — reads `getExpPnlForRow(row).extrinsic`.
 * Blank for non-derivative rows (extrinsic === null). See mkExpPnlCol's
 * docstring for the 2026-09-27 / 2026-10 account-filter fixes this shares.
 * @param {(row: any) => {exp_pnl: number|null, extrinsic: number|null}|null} getExpPnlForRow
 */
export function mkExtrinsicCol(getExpPnlForRow, { RA = /** @type {string} */ ('ag-right-aligned-cell'), numericHdr = '' } = {}) {
  const raStr = /** @type {string} */ (RA);
  return {
    headerName: 'Extrinsic',
    colId: 'extrinsic',
    width: 68,
    type: 'numericColumn',
    headerClass: numericHdr,
    valueGetter: p => {
      // TOTAL / symbol-subtotal rows: extrinsic is not summed (doesn't
      // apply to either aggregate).
      if (p.data?._isTotal) return null;
      // Only meaningful for derivative positions.
      if (!p.data?.qty_pos) return null;
      return getExpPnlForRow(p.data)?.extrinsic ?? null;
    },
    cellClass: `${raStr} cell-muted`,
    valueFormatter: p => p.value != null ? aggCompact(p.value) : '',
    headerTooltip: 'Extrinsic value in P&L terms — Exp P&L minus mark-to-market P&L (ltp−avg)×qty. Positive when time value remains in the premium.',
  };
}

// ─── Capt % column (P&L as a % of theoretical Exp P&L) ──────────────

// Below this magnitude (rupees), Exp P&L is treated as "no meaningful
// theoretical payoff yet" (e.g. a position just opened ATM with near-zero
// intrinsic value) — same null-guard convention as _pnlPctValueGetter's
// own `!(cost > 0)` cost-basis guard, just epsilon-based since exp_pnl can
// be negative.
const _CAPT_PCT_EPSILON = 1;

/**
 * Capt % column — lifetime P&L as a % of theoretical Exp P&L (how much of
 * the eventual expiry payoff has already been captured). Reads
 * `getExpPnlForRow(row).exp_pnl`, same accessor shape as mkExpPnlCol.
 * Blank for non-derivative rows (no exp_pnl) and when exp_pnl is
 * null/near-zero. TOTAL rows read their own pre-summed pnl/exp_pnl fields
 * directly, mirroring mkExpPnlCol's `_isTotal` branch.
 * @param {(row: any) => {exp_pnl: number|null, extrinsic: number|null}|null} getExpPnlForRow
 */
export function mkCaptPctCol(getExpPnlForRow, { RA = /** @type {string} */ ('ag-right-aligned-cell'), numericHdr = '' } = {}) {
  const raStr = /** @type {string} */ (RA);
  return {
    headerName: 'Capt %',
    colId: 'capt_pct',
    width: 64,
    type: 'numericColumn',
    headerClass: numericHdr,
    valueGetter: p => {
      const pnl = Number(p.data?.pnl);
      if (!Number.isFinite(pnl)) return null;
      let expPnl;
      if (p.data?._isTotal) {
        expPnl = Number(p.data?.exp_pnl);
      } else if (!p.data?.qty_pos) {
        return null;
      } else {
        expPnl = Number(getExpPnlForRow(p.data)?.exp_pnl);
      }
      if (!Number.isFinite(expPnl) || Math.abs(expPnl) < _CAPT_PCT_EPSILON) return null;
      return (pnl / expPnl) * 100;
    },
    cellClass: p => `${raStr} ${dirCls(p.value)}`,
    valueFormatter: p => _pctFmtGrid(p),
    headerTooltip: 'Lifetime P&L as a % of theoretical Exp P&L — how much of the eventual payoff has been captured so far.',
  };
}

// ─── Holdings Weight % column ────────────────────────────────────────

/**
 * Holdings "Weight %" column — each row's cur_val as a share of the
 * visible portfolio total.
 *
 * `getTotalCurVal` MUST be passed as a closure returning the current
 * total so the valueGetter always sees the latest reactive value even
 * though column definitions are created once at mount.
 *
 * @param {{
 *   RA: string | ((p: any) => string | string[]),
 *   numericHdr: string,
 *   pctFmtGrid: (p: { value: any }) => string,
 *   getTotalCurVal: () => number,
 * }} opts
 */
export function mkWeightPctCol({ RA, numericHdr, pctFmtGrid, getTotalCurVal }) {
  return {
    field: 'weight_pct', headerName: 'Weight %', width: 70,
    type: 'numericColumn', headerClass: numericHdr,
    cellClass: RA,
    valueGetter: (p) => {
      const cv = Number(p.data?.cur_val) || 0;
      const t = getTotalCurVal();
      return t > 0 ? (cv / t) * 100 : null;
    },
    valueFormatter: pctFmtGrid,
  };
}

// ─── Options Greeks columns ──────────────────────────────────────────

/**
 * Position delta column (Δ pos — delta_pos from backend per-row Greeks).
 * Non-option rows carry 0; formatter renders 0 as em-dash.
 *
 * @param {{
 *   RA: string | ((p: any) => string | string[]),
 *   numericHdr: string,
 * }} opts
 */
export function mkDeltaCol({ RA, numericHdr }) {
  return {
    field: 'delta_pos', headerName: 'Δ pos', width: 62,
    type: 'numericColumn', headerClass: numericHdr,
    cellClass: RA,
    valueFormatter: (p) =>
      p.data?._isTotal ? '' : (p.value == null || p.value === 0 ? '—' : p.value.toFixed(2)),
  };
}

/**
 * Position theta column (Θ/day — daily theta in ₹, theta_pos from backend).
 * Non-option rows carry 0; formatter renders 0 as em-dash.
 *
 * @param {{
 *   RA: string | ((p: any) => string | string[]),
 *   numericHdr: string,
 *   aggFmtGrid: (p: { value: any }) => string,
 * }} opts
 */
export function mkThetaCol({ RA, numericHdr, aggFmtGrid }) {
  return {
    field: 'theta_pos', headerName: 'Θ/day', width: 62,
    type: 'numericColumn', headerClass: numericHdr,
    cellClass: RA,
    valueFormatter: (p) =>
      p.data?._isTotal ? '' : (p.value == null || p.value === 0 ? '—' : aggFmtGrid({ value: p.value })),
  };
}

// ─── NAV breakdown columns ───────────────────────────────────────────

/**
 * NAV breakdown column array — [nav_positions, holdings_mtm, nav].
 * The account and "Cash" (nav_cash) columns are caller-managed so this
 * factory only covers the three numeric breakdown fields. ONLY
 * consumer today: PerformancePage.svelte's NAV grid (navCols).
 *
 * Per-account NAV formula — SUPERSEDED by the 2026-12-03 Kite real-cash
 * NAV fix (see backend/api/algo/nav.py's module docstring's "Kite
 * real-cash NAV fix" section). Each account still uses ONE of two
 * different formulas, keyed on broker identity and surfaced per row via
 * the grid's own "Formula" column (not built by this factory), but BOTH
 * formulas now reduce to the SAME shape:
 *   "v5"          (Kite):           NAV = nav_cash + nav_positions + holdings_mtm
 *   "v4_fallback" (Dhan/Groww):     NAV = nav_cash + nav_positions + holdings_mtm
 * `nav_cash`/`nav_positions` are the EXACT two terms that row's own
 * `nav` was built from — for a Kite row these are `kite_cash` (opening
 * balance − option premium) and `kite_positions_mtm` (per-leg
 * classified: option market value, or P&L for everything else); for a
 * non-Kite row they equal the pre-fix `cash`/`positions_mtm_v4`
 * (`unrealised[qty!=0] + realised`, ungated). `nav_cash + nav_positions
 * + holdings_mtm === nav` holds UNIVERSALLY, unlike the OLD informational
 * `cash`/`pos_m2m` pair (kept elsewhere on this grid for display only —
 * see PerformancePage.svelte's "Cash" column — which deliberately no
 * longer sum to `nav` for a Kite row: `pos_m2m` is unrealised-only,
 * never the option market-value term `nav_positions` actually uses).
 *
 * headerName fix (2026-11-30): was "Holdings MTM" — renamed to
 * "Holdings Value" because this field is `Σ holdings.cur_val` (full
 * mark-to-market VALUE at current price), not a day-change figure.
 * NavBreakdown.svelte's own H slot already uses "MTM" for the
 * DIFFERENT quantity "today's day P&L on holdings" (`todayMtm`) and
 * calls this SAME cur_val quantity "Value" — this rename removes the
 * cross-surface conflict where "MTM" meant two different things on two
 * grids that both describe the same NAV v1/v4/v5 lineage. The field
 * name `holdings_mtm` is UNCHANGED (shared backend/frontend key used
 * far beyond this one column) — only the display label moved.
 *
 * headerName/field fix (2026-12-04, Kite real-cash NAV fix follow-up):
 * the column that used to read `pos_m2m` ("Pos M2M") now reads
 * `nav_positions` and is labelled "Positions" — "M2M" implied a pure
 * mark-to-market P&L figure, which is no longer accurate (a Kite row's
 * `nav_positions` is option MARKET VALUE, qty × LTP, for option legs).
 *
 * @param {{
 *   RA: string | ((p: any) => string | string[]),
 *   numericHdr: string,
 *   aggFmtGrid: (p: { value: any }) => string,
 * }} opts
 * @returns {any[]}
 */
export function mkNavBreakdownCols({ RA, numericHdr, aggFmtGrid }) {
  return [
    { field: 'nav_positions', headerName: 'Positions',    flex: 1,
      type: 'numericColumn', headerClass: numericHdr,
      cellClass: RA, valueFormatter: aggFmtGrid,
      headerTooltip: 'This account\'s own NAV-driving positions term — always sums with NAV Cash + Holdings Value to NAV. For a Kite row: option legs contribute market value (qty × LTP), everything else contributes P&L. For a non-Kite row: unrealised (qty != 0) + realised, ungated.' },
    { field: 'holdings_mtm', headerName: 'Holdings Value', flex: 1,
      type: 'numericColumn', headerClass: numericHdr,
      cellClass: RA, valueFormatter: aggFmtGrid,
      headerTooltip: 'Holdings market value at current LTP (qty × LTP) — not a day-change figure.' },
    { field: 'nav',          headerName: 'NAV',          flex: 1,
      type: 'numericColumn', headerClass: numericHdr,
      cellClass: RA, valueFormatter: aggFmtGrid },
  ];
}

// ─── Funds grid columns ──────────────────────────────────────────────

/**
 * Funds grid columns (Account | Cash | Live Cash | Opt Cash | Avail Margin |
 * Used Margin | Collateral).
 *
 * @param {{
 *   RA: string | ((p: any) => string | string[]),
 *   numericHdr: string,
 *   dirCellClass: (p: any) => string,
 *   aggFmtGrid: (p: { value: any }) => string,
 * }} opts
 * @returns {any[]}
 */
export function mkFundsCols({ RA, numericHdr, dirCellClass, aggFmtGrid }) {
  return [
    // Width normalized to the canonical algo-page "Account" column (90/70/110,
    // 2026-11-29 cross-grid width consistency pass) — see mkAcctColTrailing's comment above.
    { field: 'account',        headerName: 'Account',   width: 90, minWidth: 70, maxWidth: 110,
      cellClass: 'ag-col-fill' },
    { field: 'cash_total',     headerName: 'Cash',      width: 78,
      type: 'numericColumn', headerClass: numericHdr,
      cellClass: dirCellClass, valueFormatter: aggFmtGrid,
      headerTooltip: 'Live cash + cash debited on currently-held long options (= cash you would have if every long option were closed at its entry premium)',
      valueGetter: (/** @type {any} */ p) => {
        const d = p?.data || {};
        const lc  = Number(d.live_cash ?? 0);
        const loc = Number(d._long_opt_cash ?? 0);
        return (lc !== 0 ? lc : Number(d.cash ?? 0)) + loc;
      } },
    { field: 'live_cash',      headerName: 'Live Cash', width: 78,
      type: 'numericColumn', headerClass: numericHdr,
      cellClass: dirCellClass, valueFormatter: aggFmtGrid,
      headerTooltip: 'Current cash — decreases when option premium is debited' },
    { field: '_long_opt_cash', headerName: 'Opt Cash',  width: 78,
      type: 'numericColumn', headerClass: numericHdr,
      cellClass: RA, valueFormatter: aggFmtGrid,
      headerTooltip: 'Cash debited on currently-held long options (sum of avg_price × |qty| across each long CE/PE)' },
    { field: 'avail_margin',   headerName: 'Avail Margin', width: 92,
      type: 'numericColumn', headerClass: numericHdr,
      cellClass: RA, valueFormatter: aggFmtGrid,
      headerTooltip: 'Available margin — net trading buffer' },
    { field: 'used_margin',    headerName: 'Used Margin', width: 90,
      type: 'numericColumn', headerClass: numericHdr,
      cellClass: RA, valueFormatter: aggFmtGrid,
      headerTooltip: 'Margin currently locked against open positions' },
    { field: 'collateral',     headerName: 'Collateral', flex: 1, minWidth: 80,
      type: 'numericColumn', headerClass: numericHdr,
      cellClass: RA, valueFormatter: aggFmtGrid,
      headerTooltip: 'Collateral value from pledged holdings' },
  ];
}
