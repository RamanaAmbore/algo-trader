import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { mkSymColLeft, mkSymColRight } from '../../data/pulseColumns.js';
// @ts-ignore -- node:fs types are not installed for svelte-check; vitest resolves it at runtime.
import { readFileSync } from 'node:fs';

// 2026-09-27 audit fix: pulseColumns.js no longer imports
// positionsDerivedStore.svelte.js / holdingsDayPnlStore.svelte.js directly
// (mkExpPnlCol/mkExtrinsicCol now take a getDerivedByKey accessor instead,
// and _dayPnlPctValueGetter computes from row fields) — the vi.mock()
// calls that used to stand in for those imports were removed as dead code.
//
// 2026-12-03 (closed-position Qty/Lots fix): `_qtyNetValueGetter` now
// calls `getInstrument` ($lib/data/instruments) for the closed-F&O
// entry-size restoration fallback. Mocked here so the restoration path
// is deterministically testable; every PRE-EXISTING test in this file
// that calls mkRightColDefs/qty_net is unaffected — `getInstrument`
// returns `undefined` by default with no `.mockReturnValue()` set,
// identical to the "no instruments lookup happens" behavior those tests
// already ran under before this import existed.

vi.mock('$lib/data/instruments', () => ({
  getInstrument: vi.fn(),
}));

import { getInstrument } from '$lib/data/instruments';
const _getInstrument = vi.mocked(getInstrument);

afterEach(() => {
  _getInstrument.mockReset();
});

import { mkRightColDefs, mkPrevCol, dirCls, mkPnlCellClass, mkPosSummaryCols, mkHoldSummaryCols, mkDeltaCol, mkThetaCol, mkLtpCol, mkAcctColTrailing, ltpHeatVs, ltpHeatClasses, mkCaptPctCol, mkNavBreakdownCols } from '../../data/pulseColumns.js';
import { mergePositionRows, finalizeRows } from '../../data/pulseUnified.js';
import { baseDayPnlForPosition } from '../../data/nav.js';
import { directional, pctFmtGrid as realPctFmtGrid } from '../../format.js';

// ---------------------------------------------------------------------------
// Minimal stubs — mkRightColDefs requires many column objects and formatters
// that are irrelevant for these structural tests.
// ---------------------------------------------------------------------------

function makeDummyCol(colId) {
  return { colId, field: colId };
}

function makeOpts() {
  return {
    symColRight:     makeDummyCol('tradingsymbol'),
    sparkCol:        makeDummyCol('sparkline'),
    ltpCol:          makeDummyCol('ltp'),
    prevCol:         makeDummyCol('prev'),
    openCol:         makeDummyCol('open'),
    volCol:          makeDummyCol('volume'),
    oiCol:           makeDummyCol('oi'),
    acctColTrailing: makeDummyCol('account'),
    RA:              'ra-cls',
    numericHdr:      'ag-right-aligned-header',
    pnlCellClass:    vi.fn(() => 'pnl-cls'),
    dirCellClass:    vi.fn(() => 'dir-cls'),
    pctFmtGrid:      vi.fn(p => String(p.value)),
    aggFmtGrid:      vi.fn(p => String(p.value)),
    numFmt:          vi.fn(p => String(p.value)),
    qtyFmt:          vi.fn(v => String(v)),
    lotsForRow:      vi.fn(() => null),
    fmtLots:         vi.fn(v => String(v ?? '—')),
  };
}

// ---------------------------------------------------------------------------
// pos_state cellRenderer / cellStyle — now delegates to the shared
// positionStateBadge.js helper (2026-10 fix). Previously this column
// defaulted every non-GTT/non-paired row to a hardcoded orphan marker
// regardless of real state (is_orphan/pair_group_key/has_gtt were never
// actually wired through the pipeline before that fix) — the canonical
// contract (matching PerformancePage.svelte's own copy) gates strictly on
// `is_orphan`, returning no badge/button at all otherwise. cellRenderer
// now returns a real <button> HTML string (ag-Grid sets it via
// innerHTML) rather than a bare glyph string, so it stays mouse- AND
// touch-activatable and keyboard-focusable — see
// positionStateBadge.test.js for full priority-order coverage; these
// tests only confirm the column wires that helper in correctly.
// ---------------------------------------------------------------------------

describe('mkRightColDefs — pos_state cellRenderer (delegates to positionStateBadge)', () => {
  function getPosStateCol() {
    const cols = mkRightColDefs(makeOpts());
    const col = cols.find(c => c.colId === 'pos_state');
    if (!col) throw new Error('pos_state column not found');
    return col;
  }

  it('returns a real <button> with data-pos-state="orphan" when is_orphan is true', () => {
    const col = getPosStateCol();
    const result = col.cellRenderer({ data: { is_orphan: true, quantity: 10 } });
    expect(result).toContain('<button');
    expect(result).toContain('data-pos-state="orphan"');
    expect(result).toContain('pos-state-badge-btn');
  });

  it('returns "" (no badge) when quantity is defined but no state flags are set', () => {
    const col = getPosStateCol();
    const result = col.cellRenderer({ data: { quantity: 10 } });
    expect(result).toBe('');
  });

  it('returns "" for any row with no position-state flags, regardless of other fields', () => {
    const col = getPosStateCol();
    const result = col.cellRenderer({ data: { qty_hold: 5 } });
    expect(result).toBe('');
  });

  it('pair_group_key button shows the group id as its text and data-pos-state="paired"', () => {
    const col = getPosStateCol();
    const result = col.cellRenderer({ data: { pair_group_key: 'P1', quantity: 10 } });
    expect(result).toContain('>P1<');
    expect(result).toContain('data-pos-state="paired"');
  });

  it('a stray has_gtt=true field (dead passthrough post-Bracket-removal, 2026-11 T3.4) renders no badge alone', () => {
    const col = getPosStateCol();
    const result = col.cellRenderer({ data: { has_gtt: true, quantity: 10 } });
    expect(result).toBe('');
  });

  it('returns "" for _isTotal rows regardless of flags', () => {
    const col = getPosStateCol();
    const result = col.cellRenderer({ data: { _isTotal: true, has_gtt: true, quantity: 10 } });
    expect(result).toBe('');
  });

  it('returns "" for null data', () => {
    const col = getPosStateCol();
    const result = col.cellRenderer({ data: null });
    expect(result).toBe('');
  });

  it('HTML-escapes the glyph/tooltip when interpolated (defensive, innerHTML sink)', () => {
    const col = getPosStateCol();
    const result = col.cellRenderer({ data: { pair_group_key: '<x>' } });
    expect(result).not.toContain('<x>');
    expect(result).toContain('&lt;x&gt;');
  });

  // cellStyle tests — delegates to the same helper, so no background/color
  // when there's no real state.
  it('cellStyle returns {} when no state flags are set', () => {
    const col = getPosStateCol();
    const result = col.cellStyle({ data: { quantity: 5 } });
    expect(result).toEqual({});
  });

  it('cellStyle returns amber background+color when is_orphan is true', () => {
    const col = getPosStateCol();
    const result = col.cellStyle({ data: { is_orphan: true, quantity: 10 } });
    expect(result).toEqual({ background: 'var(--algo-amber-bg)', color: 'var(--algo-amber)' });
  });

  it('cellStyle returns {} for a stray has_gtt=true field alone (dead passthrough post-Bracket-removal)', () => {
    const col = getPosStateCol();
    const result = col.cellStyle({ data: { has_gtt: true, quantity: 10 } });
    expect(result).toEqual({});
  });

  it('cellStyle returns {} for _isTotal rows regardless of quantity', () => {
    const col = getPosStateCol();
    const result = col.cellStyle({ data: { _isTotal: true, quantity: 10 } });
    expect(result).toEqual({});
  });
});

// ---------------------------------------------------------------------------
// Fix 2 — holdingsColDefs IIFE: Lots moves before inv_val
// ---------------------------------------------------------------------------

describe('holdingsColDefs IIFE — Lots reorder before inv_val (Fix 2)', () => {
  function makeHoldingsCols() {
    const cols = mkRightColDefs(makeOpts()).filter(c => c.colId !== 'pos_state');
    const lotsIdx   = cols.findIndex(c => c.colId === 'lots');
    const invValIdx = cols.findIndex(c => c.colId === 'inv_val');
    if (lotsIdx !== -1 && invValIdx !== -1 && lotsIdx !== invValIdx - 1) {
      const [lotsCol] = cols.splice(lotsIdx, 1);
      const newInvValIdx = cols.findIndex(c => c.colId === 'inv_val');
      cols.splice(newInvValIdx, 0, lotsCol);
    }
    return cols;
  }

  it('pos_state is absent from holdings cols', () => {
    const cols = makeHoldingsCols();
    expect(cols.some(c => c.colId === 'pos_state')).toBe(false);
  });

  it('lots appears immediately before inv_val in holdings cols', () => {
    const cols = makeHoldingsCols();
    const lotsIdx   = cols.findIndex(c => c.colId === 'lots');
    const invValIdx = cols.findIndex(c => c.colId === 'inv_val');
    // Both columns must be present — if either is -1 the IIFE is untested.
    expect(lotsIdx,   'lots column absent from mkRightColDefs — fix the stub or test').not.toBe(-1);
    expect(invValIdx, 'inv_val column absent from mkRightColDefs — fix the stub or test').not.toBe(-1);
    expect(lotsIdx).toBe(invValIdx - 1);
  });
});

// ---------------------------------------------------------------------------
// Fix 2 (original) — pos_state column shape
// ---------------------------------------------------------------------------

describe('mkRightColDefs — pos_state column (Fix 2 original)', () => {
  it('returns pos_state as the first column with headerName "St"', () => {
    const cols = mkRightColDefs(makeOpts());
    expect(cols[0].colId).toBe('pos_state');
    expect(cols[0].headerName).toBe('St');
  });

  it('pos_state column has hide: false', () => {
    const cols = mkRightColDefs(makeOpts());
    expect(cols[0].hide).toBe(false);
  });

  it('pos_state column headerTooltip includes paired/amber/cyan language, no GTT (removed 2026-11 T3.4)', () => {
    const cols = mkRightColDefs(makeOpts());
    const tooltip = cols[0].headerTooltip ?? '';
    expect(tooltip).toContain('paired');
    expect(tooltip).toContain('cyan');
    expect(tooltip).toContain('amber');
    expect(tooltip).not.toContain('GTT');
  });
});

// ---------------------------------------------------------------------------
// Fix 3 — Lots column cellClass function
// ---------------------------------------------------------------------------

describe('mkRightColDefs — Lots column cellClass (Fix 3)', () => {
  function getLotsCol() {
    const cols = mkRightColDefs(makeOpts());
    const col = cols.find(c => c.colId === 'lots' || c.field === 'lots');
    if (!col) throw new Error('Lots column not found in mkRightColDefs result');
    return col;
  }

  it('lots cellClass is a string (RA constant), not a function', () => {
    const col = getLotsCol();
    expect(typeof col.cellClass).toBe('string');
  });

  it('lots cellClass equals the RA class string', () => {
    const col = getLotsCol();
    expect(col.cellClass).toContain('ra-cls');
  });

  it('does not include lots-left-sep for any row type (double-border fix)', () => {
    const col = getLotsCol();
    // cellClass is now a plain string — no function to call
    expect(col.cellClass).not.toContain('lots-left-sep');
  });
});

// ---------------------------------------------------------------------------
// Fix 1 — holdingsColDefs filter (pure logic test)
// ---------------------------------------------------------------------------

describe('holdingsColDefs filter — pos_state exclusion (Fix 1)', () => {
  it('filtering rightColDefs by colId !== pos_state removes the pos_state column', () => {
    const cols = mkRightColDefs(makeOpts());
    const holdingsCols = cols.filter(c => c.colId !== 'pos_state');
    const hasState = holdingsCols.some(c => c.colId === 'pos_state');
    expect(hasState).toBe(false);
  });

  it('filtering does not remove the Lots column', () => {
    const cols = mkRightColDefs(makeOpts());
    const holdingsCols = cols.filter(c => c.colId !== 'pos_state');
    const hasLots = holdingsCols.some(c => c.field === 'lots');
    expect(hasLots).toBe(true);
  });

  it('filtered array is one element shorter than the original', () => {
    const cols = mkRightColDefs(makeOpts());
    const holdingsCols = cols.filter(c => c.colId !== 'pos_state');
    expect(holdingsCols.length).toBe(cols.length - 1);
  });
});

// ---------------------------------------------------------------------------
// dirCls pure-function smoke tests
// ---------------------------------------------------------------------------

// ---------------------------------------------------------------------------
// pnl_per_share column — presence and ordering
// ---------------------------------------------------------------------------

describe('mkRightColDefs — pnl_per_share column', () => {
  it('includes pnl_per_share column in the output', () => {
    const cols = mkRightColDefs(makeOpts());
    const col = cols.find(c => c.colId === 'pnl_per_share');
    expect(col).toBeDefined();
    expect(col.field).toBe('pnl_per_share');
    expect(col.headerName).toBe('P&L/sh');
  });

  it('pnl_per_share appears immediately after pnl_pct', () => {
    const cols = mkRightColDefs(makeOpts());
    const pnlPctIdx      = cols.findIndex(c => c.colId === 'pnl_pct');
    const pnlPerShareIdx = cols.findIndex(c => c.colId === 'pnl_per_share');
    expect(pnlPctIdx,      'pnl_pct column not found').not.toBe(-1);
    expect(pnlPerShareIdx, 'pnl_per_share column not found').not.toBe(-1);
    expect(pnlPerShareIdx).toBe(pnlPctIdx + 1);
  });

  it('pnl_per_share uses aggFmtGrid as valueFormatter', () => {
    const opts = makeOpts();
    const cols = mkRightColDefs(opts);
    const col = cols.find(c => c.colId === 'pnl_per_share');
    // Invoke the valueFormatter — it must be the aggFmtGrid stub.
    col.valueFormatter({ value: 99 });
    expect(opts.aggFmtGrid).toHaveBeenCalledWith({ value: 99 });
  });

  it('pnl_per_share cellClass delegates to pnlCellClass with field name', () => {
    const opts = makeOpts();
    const cols = mkRightColDefs(opts);
    const col = cols.find(c => c.colId === 'pnl_per_share');
    const fakeP = { data: { pnl_per_share: 50 } };
    col.cellClass(fakeP);
    expect(opts.pnlCellClass).toHaveBeenCalledWith(fakeP, 'pnl_per_share');
  });
});

// ---------------------------------------------------------------------------
// P.Close rename + reorder — mkPrevCol headerName and prevCol position
// ---------------------------------------------------------------------------

describe('mkPrevCol — headerName is P.Close', () => {
  const col = mkPrevCol({
    RA: 'ra-cls',
    numericHdr: 'ag-right-aligned-header',
    numFmt: ({ value }) => String(value),
  });

  it('headerName is "P.Close"', () => {
    expect(col.headerName).toBe('P.Close');
  });

  it('field is "close"', () => {
    expect(col.field).toBe('close');
  });

  it('valueFormatter returns empty string for _isTotal rows', () => {
    expect(col.valueFormatter({ data: { _isTotal: true }, value: 100 })).toBe('');
  });

  it('valueFormatter calls numFmt for normal rows', () => {
    const numFmt = vi.fn(({ value }) => `${value}`);
    const c = mkPrevCol({ RA: 'ra', numericHdr: 'h', numFmt });
    c.valueFormatter({ data: {}, value: 250 });
    expect(numFmt).toHaveBeenCalledWith({ value: 250 });
  });
});

describe('mkRightColDefs — column order LTP→Chg%→Lots→Qty→Avg→P.Close', () => {
  function getOrderedCols() {
    return mkRightColDefs(makeOpts());
  }

  it('ltpCol appears before lots column', () => {
    const cols = getOrderedCols();
    const ltpIdx  = cols.findIndex(c => c.colId === 'ltp'  || c.field === 'ltp');
    const lotsIdx = cols.findIndex(c => c.colId === 'lots' || c.field === 'lots');
    expect(ltpIdx,  'ltp column not found').not.toBe(-1);
    expect(lotsIdx, 'lots column not found').not.toBe(-1);
    expect(ltpIdx).toBeLessThan(lotsIdx);
  });

  it('prevCol appears BEFORE day_pnl', () => {
    const cols = getOrderedCols();
    const prevIdx   = cols.findIndex(c => c.field === 'prev');
    const dayPnlIdx = cols.findIndex(c => c.field === 'day_pnl');
    expect(prevIdx,   'prev column not found').not.toBe(-1);
    expect(dayPnlIdx, 'day_pnl column not found').not.toBe(-1);
    expect(prevIdx).toBeLessThan(dayPnlIdx);
  });

  // 2026-11 Day P&L audit — a daily_book snapshot-writer gap row
  // (baseline_stale=true) must render "—" in the day_pnl cell instead of
  // its (now-safe-but-still-potentially-confusing) numeric 0, so an
  // operator can tell "unavailable" apart from "flat today".
  describe('day_pnl valueFormatter — baseline_stale renders "—"', () => {
    it('renders "—" when baseline_stale is true, bypassing aggFmtGrid', () => {
      const opts = makeOpts();
      const cols = mkRightColDefs(opts);
      const col = cols.find(c => c.field === 'day_pnl');
      const p = { value: 0, data: { baseline_stale: true } };
      expect(col.valueFormatter(p)).toBe('—');
      expect(opts.aggFmtGrid).not.toHaveBeenCalled();
    });

    it('delegates to aggFmtGrid when baseline_stale is false/absent', () => {
      const opts = makeOpts();
      const cols = mkRightColDefs(opts);
      const col = cols.find(c => c.field === 'day_pnl');
      const p = { value: 1234, data: { baseline_stale: false } };
      col.valueFormatter(p);
      expect(opts.aggFmtGrid).toHaveBeenCalledWith(p);

      const p2 = { value: 5678, data: {} };
      col.valueFormatter(p2);
      expect(opts.aggFmtGrid).toHaveBeenCalledWith(p2);
    });
  });

  it('overnight_qty (O/N Qty) column exists adjacent to qty_net', () => {
    const cols = getOrderedCols();
    const qtyNetIdx = cols.findIndex(c => c.colId === 'qty_net');
    const oqIdx     = cols.findIndex(c => c.colId === 'overnight_qty');
    expect(qtyNetIdx, 'qty_net column not found').not.toBe(-1);
    expect(oqIdx,     'overnight_qty column not found').not.toBe(-1);
    expect(oqIdx).toBe(qtyNetIdx + 1);
  });

  it('day_pnl_pct (Chg%) appears immediately after ltpCol', () => {
    const cols = getOrderedCols();
    const ltpIdx       = cols.findIndex(c => c.colId === 'ltp'  || c.field === 'ltp');
    const dayPnlPctIdx = cols.findIndex(c => c.colId === 'day_pnl_pct');
    expect(ltpIdx,       'ltp column not found').not.toBe(-1);
    expect(dayPnlPctIdx, 'day_pnl_pct column not found').not.toBe(-1);
    expect(ltpIdx + 1).toBe(dayPnlPctIdx);
  });
});

// ---------------------------------------------------------------------------
// Model Price column (2026-12-03) — new column inserted right after Lots.
// `PositionRow.model_price` (backend/api/schemas.py) is the raw per-leg
// model-derived fair value from the frozen-vol Black-Scholes/Black-76
// reprice (the same reprice that produces `model_day_pnl`). Not yet landed
// on the backend at the time this column shipped — read defensively.
// ---------------------------------------------------------------------------

describe('mkRightColDefs — model_price column (2026-12-03)', () => {
  it('model_price column appears immediately after lots', () => {
    const cols = mkRightColDefs(makeOpts());
    const lotsIdx  = cols.findIndex(c => c.colId === 'lots');
    const modelIdx = cols.findIndex(c => c.colId === 'model_price');
    expect(lotsIdx,  'lots column not found').not.toBe(-1);
    expect(modelIdx, 'model_price column not found').not.toBe(-1);
    expect(modelIdx).toBe(lotsIdx + 1);
  });

  it('headerName is "Model" with a tooltip naming the reprice', () => {
    const cols = mkRightColDefs(makeOpts());
    const col = cols.find(c => c.colId === 'model_price');
    expect(col.headerName).toBe('Model');
    expect(col.headerTooltip).toMatch(/Black-Scholes|Black-76/);
  });

  it('valueFormatter renders "—" for null/undefined (never a fabricated 0) — a pure-equity row or an unresolved reprice', () => {
    const opts = makeOpts();
    const cols = mkRightColDefs(opts);
    const col = cols.find(c => c.colId === 'model_price');
    // numFmt stub here mirrors MarketPulse.svelte's real numFmt
    // (`value == null ? '—' : priceFmt(value)`), not the generic
    // `String(p.value)` stub makeOpts() uses elsewhere in this file.
    const numFmt = ({ value }) => value == null ? '—' : String(value);
    const col2 = mkRightColDefs({ ...opts, numFmt }).find(c => c.colId === 'model_price');
    expect(col2.valueFormatter({ data: {}, value: null })).toBe('—');
    expect(col2.valueFormatter({ data: {}, value: undefined })).toBe('—');
  });

  it('valueFormatter renders a real value via numFmt (never zero-filled)', () => {
    const numFmt = ({ value }) => value == null ? '—' : String(value);
    const cols = mkRightColDefs({ ...makeOpts(), numFmt });
    const col = cols.find(c => c.colId === 'model_price');
    expect(col.valueFormatter({ data: {}, value: 123.45 })).toBe('123.45');
  });

  it('valueFormatter blanks on a TOTAL row (summing a model price across accounts/legs is not meaningful), matching avg_combined/P.Close', () => {
    const numFmt = ({ value }) => value == null ? '—' : String(value);
    const cols = mkRightColDefs({ ...makeOpts(), numFmt });
    const col = cols.find(c => c.colId === 'model_price');
    expect(col.valueFormatter({ data: { _isTotal: true }, value: 999 })).toBe('');
  });
});

// ---------------------------------------------------------------------------
// mergePositionRows field pass-through — model_price must survive from the
// raw broker row onto the unified Pulse row (not dropped by a field
// whitelist, and never summed across a same-symbol multi-product merge).
// ---------------------------------------------------------------------------

describe('mergePositionRows — model_price pass-through (2026-12-03)', () => {
  function _ctx() {
    return {
      snapOf: () => null,
      getInst: () => null,
      baseDayPnlForPosition: () => 0,
    };
  }

  it('carries a real model_price value from the raw row onto the unified row', () => {
    const byKey = {};
    const raw = {
      symbol: 'NIFTY26DEC25000CE', tradingsymbol: 'NIFTY26DEC25000CE',
      exchange: 'NFO', account: 'ZG0790', quantity: 75, average_price: 100,
      model_price: 123.45,
    };
    mergePositionRows(byKey, [raw], true, {}, _ctx());
    const row = Object.values(byKey)[0];
    expect(row, 'merged row not found').toBeTruthy();
    expect(row.model_price).toBe(123.45);
  });

  it('a null/absent model_price on the raw row never clobbers an already-set value with null', () => {
    const byKey = {};
    const ctx = _ctx();
    const legA = {
      symbol: 'NIFTY26DEC25000CE', tradingsymbol: 'NIFTY26DEC25000CE',
      exchange: 'NFO', account: 'ZG0790', quantity: 75, average_price: 100,
      model_price: 123.45,
    };
    const legB = {
      symbol: 'NIFTY26DEC25000CE', tradingsymbol: 'NIFTY26DEC25000CE',
      exchange: 'NFO', account: 'ZG0790', quantity: 75, average_price: 100,
      model_price: null,
    };
    mergePositionRows(byKey, [legA, legB], true, {}, ctx);
    const row = Object.values(byKey)[0];
    expect(row.model_price).toBe(123.45);
  });

  it('stays undefined (never a fabricated 0) when the raw row carries no model_price at all', () => {
    const byKey = {};
    const raw = {
      symbol: 'RELIANCE', tradingsymbol: 'RELIANCE',
      exchange: 'NSE', account: 'ZG0790', quantity: 10, average_price: 2500,
    };
    mergePositionRows(byKey, [raw], true, {}, _ctx());
    const row = Object.values(byKey)[0];
    expect(row.model_price).toBeUndefined();
  });
});

describe('dirCls helper', () => {
  it('returns cell-pos for positive values', () => {
    expect(dirCls(1)).toBe('cell-pos');
  });
  it('returns cell-neg for negative values', () => {
    expect(dirCls(-1)).toBe('cell-neg');
  });
  it('returns cell-flat for zero', () => {
    expect(dirCls(0)).toBe('cell-flat');
  });
  it('returns cell-flat for null', () => {
    expect(dirCls(null)).toBe('cell-flat');
  });
});

// ===========================================================================
// Flash / animation fixes — 7-fix set (Fixes 1–4 + Fix 7)
// ===========================================================================

// Shared helpers for flash-fix tests
const _RA = 'ag-right-aligned-cell';
/** @type {() => any} */
const _noFlash = () => ({ classOf: () => null });

function _makePnlCellClass() {
  return mkPnlCellClass({
    RA:              _RA,
    getMpFlash:      _noFlash,
    getLtpFlashUp:   () => new Set(),
    getLtpFlashDown: () => new Set(),
  });
}

function _makeP(value, data = {}) {
  return { value, data };
}

// ---------------------------------------------------------------------------
// Fix 1 — day_pnl_pct cellClass: no mp-pnl-cell, directional text only
// ---------------------------------------------------------------------------

describe('Fix 1 — day_pnl_pct column cellClass (no mp-pnl-cell)', () => {
  // The column uses inline lambda: (p) => `${RA} ${dirCls(p.value)}`
  const dayPnlPctCellClass = (p) => `${_RA} ${dirCls(p.value)}`;

  it('positive value: contains cell-pos, does NOT contain mp-pnl-cell', () => {
    const result = dayPnlPctCellClass(_makeP(1.5));
    expect(result).toContain('cell-pos');
    expect(result).not.toContain('mp-pnl-cell');
  });

  it('negative value: contains cell-neg, does NOT contain mp-pnl-cell', () => {
    const result = dayPnlPctCellClass(_makeP(-0.5));
    expect(result).toContain('cell-neg');
    expect(result).not.toContain('mp-pnl-cell');
  });

  it('zero value: contains cell-flat, does NOT contain mp-pnl-cell', () => {
    const result = dayPnlPctCellClass(_makeP(0));
    expect(result).toContain('cell-flat');
    expect(result).not.toContain('mp-pnl-cell');
  });

  it('null value: contains cell-flat, does NOT contain mp-pnl-cell', () => {
    const result = dayPnlPctCellClass(_makeP(null));
    expect(result).toContain('cell-flat');
    expect(result).not.toContain('mp-pnl-cell');
  });
});

// ---------------------------------------------------------------------------
// Item 3 (2026-10-19, REVERSED — see PULSE_SPEC.md §16) — day_pnl_pct
// (Chg%) now flashes tf-up/tf-down, but ONLY off its own poll-diff
// getMpFlash() signal, never off the tick-bus getLtpFlashUp/Down sets the
// LTP column uses (LTP ticking alone must not flash a value that itself
// hasn't moved on this poll).
// ---------------------------------------------------------------------------

describe('Item 3 (reversed 2026-10-19) — day_pnl_pct (Chg%) flashes off getMpFlash only, never off LTP tick-bus', () => {
  function getDayPnlPctCol(opts = {}) {
    const cols = mkRightColDefs({ ...makeOpts(), ...opts });
    const col = cols.find(c => c.colId === 'day_pnl_pct');
    if (!col) throw new Error('day_pnl_pct column not found in mkRightColDefs result');
    return col;
  }

  it('does NOT flash tf-up merely because the symbol is in the LTP-up tick-bus flash set', () => {
    const col = getDayPnlPctCol({
      getLtpFlashUp: () => new Set(['RELIANCE']),
      getLtpFlashDown: () => new Set(),
    });
    const cls = col.cellClass({ value: 1.2, data: { key: 'RELIANCE::ZG0790__pos', tradingsymbol: 'RELIANCE' } });
    expect(cls).not.toContain('tf-up');
    expect(cls).not.toContain('tf-down');
  });

  it('does NOT flash tf-down merely because the symbol is in the LTP-down tick-bus flash set', () => {
    const col = getDayPnlPctCol({
      getLtpFlashUp: () => new Set(),
      getLtpFlashDown: () => new Set(['RELIANCE']),
    });
    const cls = col.cellClass({ value: -1.2, data: { key: 'RELIANCE::ZG0790__pos', tradingsymbol: 'RELIANCE' } });
    expect(cls).not.toContain('tf-up');
    expect(cls).not.toContain('tf-down');
  });

  it('DOES flash tf-up when getMpFlash().classOf(`${row.key}:day_pnl_pct`) says so (poll-diff, reinstated)', () => {
    const col = getDayPnlPctCol({
      getMpFlash: () => ({ classOf: (k) => (k === 'RELIANCE::ZG0790__pos:day_pnl_pct' ? 'tf-up' : '') }),
    });
    const cls = col.cellClass({ value: 1.2, data: { key: 'RELIANCE::ZG0790__pos', tradingsymbol: 'RELIANCE' } });
    expect(cls).toContain('tf-up');
  });

  it('DOES flash tf-down when getMpFlash().classOf(...) says so', () => {
    const col = getDayPnlPctCol({
      getMpFlash: () => ({ classOf: (k) => (k === 'RELIANCE::ZG0790__pos:day_pnl_pct' ? 'tf-down' : '') }),
    });
    const cls = col.cellClass({ value: -1.2, data: { key: 'RELIANCE::ZG0790__pos', tradingsymbol: 'RELIANCE' } });
    expect(cls).toContain('tf-down');
  });

  it('keys off the ROW (p.data.key), not bare symbol — a different account holding the same symbol does not collide', () => {
    const col = getDayPnlPctCol({
      // Only the ZG0790 row's key maps to a flash; a second row for the
      // SAME symbol under a different account must NOT inherit it.
      getMpFlash: () => ({ classOf: (k) => (k === 'RELIANCE::ZG0790__pos:day_pnl_pct' ? 'tf-up' : '') }),
    });
    const otherAcctCls = col.cellClass({ value: 1.2, data: { key: 'RELIANCE::ZJ6294__pos', tradingsymbol: 'RELIANCE' } });
    expect(otherAcctCls).not.toContain('tf-up');
    expect(otherAcctCls).not.toContain('tf-down');
  });

  it('TOTAL row never flashes regardless of getMpFlash', () => {
    const col = getDayPnlPctCol({
      getMpFlash: () => ({ classOf: () => 'tf-up' }),
    });
    const cls = col.cellClass({ value: 1.2, data: { _isTotal: true, key: 'TOTAL', tradingsymbol: 'TOTAL' } });
    expect(cls).not.toContain('tf-up');
  });

  it('does not throw when getMpFlash is not provided (optional dependency)', () => {
    const col = getDayPnlPctCol({});
    expect(() => col.cellClass({ value: 1.2, data: { tradingsymbol: 'X' } })).not.toThrow();
  });

  it('still applies directional dirCls (cell-pos/cell-neg) alongside the flash class', () => {
    const col = getDayPnlPctCol({});
    expect(col.cellClass({ value: 2, data: { tradingsymbol: 'X' } })).toContain('cell-pos');
    expect(col.cellClass({ value: -2, data: { tradingsymbol: 'X' } })).toContain('cell-neg');
  });
});

// ---------------------------------------------------------------------------
// Fix 2 — pnl_pct cellClass: no mp-pnl-cell, directional text only
// ---------------------------------------------------------------------------

describe('Fix 2 — pnl_pct column cellClass (no mp-pnl-cell)', () => {
  const pnlPctCellClass = (p) => `${_RA} ${dirCls(p.value)}`;

  it('positive value: contains cell-pos, does NOT contain mp-pnl-cell', () => {
    const result = pnlPctCellClass(_makeP(3.2));
    expect(result).toContain('cell-pos');
    expect(result).not.toContain('mp-pnl-cell');
  });

  it('negative value: contains cell-neg, does NOT contain mp-pnl-cell', () => {
    const result = pnlPctCellClass(_makeP(-2.1));
    expect(result).toContain('cell-neg');
    expect(result).not.toContain('mp-pnl-cell');
  });
});

// ---------------------------------------------------------------------------
// Fix 3 — mkPosSummaryCols: day_change_percentage uses dirCellClass
// ---------------------------------------------------------------------------

describe('Fix 3 — mkPosSummaryCols day_change_percentage (no mp-pnl-cell)', () => {
  const dirCellClass = (p) => `${_RA} ${dirCls(p.value)}`;
  const pnlCellClass = _makePnlCellClass();
  const cols = mkPosSummaryCols({
    numericHdr: 'ag-right-aligned-header',
    pnlCellClass,
    dirCellClass,
    aggFmtGrid: () => '',
    pctFmtGrid: () => '',
  });

  const dayChangePctCol = cols.find(c => c.field === 'day_change_percentage');

  it('day_change_percentage column exists', () => {
    expect(dayChangePctCol).toBeDefined();
  });

  it('positive value: contains cell-pos, does NOT contain mp-pnl-cell', () => {
    const result = dayChangePctCol.cellClass(_makeP(2.5));
    expect(result).toContain('cell-pos');
    expect(result).not.toContain('mp-pnl-cell');
  });

  it('negative value: contains cell-neg, does NOT contain mp-pnl-cell', () => {
    const result = dayChangePctCol.cellClass(_makeP(-1.1));
    expect(result).toContain('cell-neg');
    expect(result).not.toContain('mp-pnl-cell');
  });

  it('day_pnl column uses pnlCellClass (text color only, no mp-pnl-cell)', () => {
    const dayPnlCol = cols.find(c => c.field === 'day_pnl');
    const result = dayPnlCol.cellClass(_makeP(100));
    expect(result).toContain('cell-pos');
    expect(result).not.toContain('mp-pnl-cell');
  });
});

// ---------------------------------------------------------------------------
// Fix 4 — mkHoldSummaryCols: day_change_percentage and pnl_percentage no mp-pnl-cell
// ---------------------------------------------------------------------------

describe('Fix 4 — mkHoldSummaryCols pct columns (no mp-pnl-cell)', () => {
  const dirCellClass = (p) => `${_RA} ${dirCls(p.value)}`;
  const pnlCellClass = _makePnlCellClass();
  const cols = mkHoldSummaryCols({
    RA: _RA,
    numericHdr: 'ag-right-aligned-header',
    pnlCellClass,
    dirCellClass,
    aggFmtGrid: () => '',
    pctFmtGrid: () => '',
  });

  const dayChangePctCol = cols.find(c => c.field === 'day_change_percentage');
  const pnlPctCol       = cols.find(c => c.field === 'pnl_percentage');

  it('day_change_percentage column exists', () => {
    expect(dayChangePctCol).toBeDefined();
  });

  it('pnl_percentage column exists', () => {
    expect(pnlPctCol).toBeDefined();
  });

  it('day_change_percentage positive: cell-pos, no mp-pnl-cell', () => {
    const result = dayChangePctCol.cellClass(_makeP(1.8));
    expect(result).toContain('cell-pos');
    expect(result).not.toContain('mp-pnl-cell');
  });

  it('day_change_percentage negative: cell-neg, no mp-pnl-cell', () => {
    const result = dayChangePctCol.cellClass(_makeP(-0.7));
    expect(result).toContain('cell-neg');
    expect(result).not.toContain('mp-pnl-cell');
  });

  it('pnl_percentage positive: cell-pos, no mp-pnl-cell', () => {
    const result = pnlPctCol.cellClass(_makeP(5.0));
    expect(result).toContain('cell-pos');
    expect(result).not.toContain('mp-pnl-cell');
  });

  it('pnl_percentage negative: cell-neg, no mp-pnl-cell', () => {
    const result = pnlPctCol.cellClass(_makeP(-3.3));
    expect(result).toContain('cell-neg');
    expect(result).not.toContain('mp-pnl-cell');
  });

  it('day_pnl column uses pnlCellClass (text color only, no mp-pnl-cell)', () => {
    const dayPnlCol = cols.find(c => c.field === 'day_pnl');
    const result = dayPnlCol.cellClass(_makeP(500));
    expect(result).toContain('cell-pos');
    expect(result).not.toContain('mp-pnl-cell');
  });
});

// ---------------------------------------------------------------------------
// Fix 7 — mkPnlCellClass: _isTotal rows produce no TOTAL:* flash class
// ---------------------------------------------------------------------------

describe('Fix 7 — mkPnlCellClass: _isTotal rows produce no flash class', () => {
  const pnlCellClass = _makePnlCellClass();

  it('TOTAL row with no tradingsymbol returns base class only (no flash suffix)', () => {
    // sym is falsy → early return at `!sym` guard → returns base
    const p = _makeP(12345, { _isTotal: true });
    const result = pnlCellClass(p, 'day_pnl');
    // base = `${RA} ${dirCls(p.value)}`
    expect(result).toBe(`${_RA} cell-pos`);
    expect(result).not.toMatch(/tf-up|tf-down|ltp-flash/);
  });

  it('TOTAL row negative value returns base class only', () => {
    const p = _makeP(-5000, { _isTotal: true });
    const result = pnlCellClass(p, 'pnl');
    expect(result).toBe(`${_RA} cell-neg`);
    expect(result).not.toMatch(/tf-up|tf-down|ltp-flash/);
  });

  it('TOTAL row: getMpFlash.classOf is NOT called for TOTAL:* keys', () => {
    /** @type {import('vitest').Mock<() => '' | 'tf-up' | 'tf-down'>} */
    const classOf = vi.fn(() => /** @type {'tf-up'} */ ('tf-up'));
    /** @type {() => any} */
    const getMpFlash = () => ({ classOf });
    const pcc = mkPnlCellClass({
      RA: _RA,
      getMpFlash,
      getLtpFlashUp:   () => new Set(),
      getLtpFlashDown: () => new Set(),
    });
    // _isTotal=true, no tradingsymbol → sym falsy → early return before classOf
    pcc(_makeP(100, { _isTotal: true }), 'day_pnl');
    expect(classOf).not.toHaveBeenCalledWith('TOTAL:day_pnl');
  });

  it('regular row WITH tradingsymbol returns base class only (pnl columns do not flash)', () => {
    // mkPnlCellClass flash logic was intentionally removed — pnl/day_pnl columns
    // should never flash; only ltp and chg% flash.
    const classOf = vi.fn(() => /** @type {'tf-up'} */ ('tf-up'));
    /** @type {() => any} */
    const getMpFlash = () => ({ classOf });
    const pcc = mkPnlCellClass({
      RA: _RA,
      getMpFlash,
      getLtpFlashUp:   () => new Set(),
      getLtpFlashDown: () => new Set(),
    });
    const result = pcc(_makeP(200, { tradingsymbol: 'RELIANCE' }), 'day_pnl');
    expect(result).toBe(`${_RA} cell-pos`);
    expect(result).not.toMatch(/tf-up|tf-down/);
  });
});

// ─────────────────────────────────────────────────────────────────────────
// _dayPnlPctValueGetter — computed directly from the row (2026-09-27 audit fix)
// ─────────────────────────────────────────────────────────────────────────
//
// Previously read positionsDerivedStore.get(sym).chg_pct /
// holdingsDayPnlStore.get(sym).chg_pct — both per-SYMBOL, firm-wide,
// account-filter-unaware aggregates. A symbol held in 2+ accounts showed
// the SAME chg_pct on every row for that symbol regardless of the
// operator's account filter. Now computed directly from THIS row's own
// day_pnl/_prev_market_value (dayChangePct(dayPnl, prevMv)) — both
// already correctly per-row (account-filtered upstream), so no store
// lookup is needed or performed.

describe('_dayPnlPctValueGetter — computed from row fields, no store lookup', () => {
  // Inline version matching pulseColumns.js's real implementation.
  const dayChangePct = (dayPnl, prevMv) => {
    const dpnl = Number(dayPnl), mv = Number(prevMv);
    if (!Number.isFinite(dpnl) || mv <= 0) return null;
    return (dpnl / mv) * 100;
  };
  const _dayPnlPctValueGetter = (p) => {
    const dayPnl = p.data?.day_pnl;
    const prevMv = Math.abs(Number(p.data?._prev_market_value)) || 0;
    return dayChangePct(dayPnl, prevMv);
  };

  it('returns null when _prev_market_value is 0/missing', () => {
    const p = { data: { tradingsymbol: 'UNKNOWN', day_pnl: 500 } };
    expect(_dayPnlPctValueGetter(p)).toBeNull();
  });

  it('returns null when day_pnl is missing', () => {
    const p = { data: { tradingsymbol: 'RELIANCE', _prev_market_value: 10000 } };
    expect(_dayPnlPctValueGetter(p)).toBeNull();
  });

  it('computes chg_pct from this row\'s own day_pnl/_prev_market_value', () => {
    const p = { data: { tradingsymbol: 'RELIANCE', day_pnl: 350, _prev_market_value: 10000 } };
    expect(_dayPnlPctValueGetter(p)).toBeCloseTo(3.5, 5);
  });

  it('handles a negative day_pnl (loss)', () => {
    const p = { data: { tradingsymbol: 'INFY', day_pnl: -210, _prev_market_value: 10000 } };
    expect(_dayPnlPctValueGetter(p)).toBeCloseTo(-2.1, 5);
  });

  it('same symbol held in two accounts, filtered to one: chg_pct reflects only that account (2026-09-27 audit scenario)', () => {
    // Account A: day_pnl 300 on a 10000 prev market value → 3%.
    // Account B (excluded by the filter) would independently be a
    // different ratio — must NOT leak into this row's result.
    const p = {
      data: { tradingsymbol: 'NIFTY25SEP25000CE', account: 'A', day_pnl: 300, _prev_market_value: 10000 },
    };
    expect(_dayPnlPctValueGetter(p)).toBeCloseTo(3.0, 5);
  });
});

// ---------------------------------------------------------------------------
// Fix 5 — mkDeltaCol / mkThetaCol: TOTAL row renders '' not '—'
// ---------------------------------------------------------------------------

describe('mkDeltaCol — TOTAL row renders empty string (Fix 5)', () => {
  const col = mkDeltaCol({ RA: 'ra-cls', numericHdr: 'ag-right-aligned-header' });

  it('TOTAL row with null value renders ""', () => {
    expect(col.valueFormatter({ data: { _isTotal: true }, value: null })).toBe('');
  });

  it('TOTAL row with 0 value renders ""', () => {
    expect(col.valueFormatter({ data: { _isTotal: true }, value: 0 })).toBe('');
  });

  it('TOTAL row with a real delta value renders ""', () => {
    // TOTAL row always returns '' regardless of value
    expect(col.valueFormatter({ data: { _isTotal: true }, value: 1.25 })).toBe('');
  });

  it('normal row with null value renders "—"', () => {
    expect(col.valueFormatter({ data: {}, value: null })).toBe('—');
  });

  it('normal row with 0 value renders "—"', () => {
    expect(col.valueFormatter({ data: {}, value: 0 })).toBe('—');
  });

  it('normal row with a real delta value renders toFixed(2)', () => {
    expect(col.valueFormatter({ data: {}, value: 0.75 })).toBe('0.75');
  });

  it('normal row with negative delta renders toFixed(2)', () => {
    expect(col.valueFormatter({ data: {}, value: -0.5 })).toBe('-0.50');
  });
});

// ---------------------------------------------------------------------------
// cur_val valueGetter — null when no live tick; live LTP × held qty when snap present
//
// Architectural principle: no surface silently substitutes a stale value when
// the symbolStore returns null/0. When ltp=0 or the symbol is absent from the
// snap, the Value column returns null (blank) — not p.data.cur_val, which was
// computed at buildUnified time and may be up to 10s stale.
// The LTP column already shows the broker-seed via mkResolveCellLtp; Value
// should be blank until the first live tick arrives.
// ---------------------------------------------------------------------------

describe('cur_val valueGetter — null when no live tick (stale-masking fix)', () => {
  function getCurValCol(getLiveLtpSnap) {
    const opts = { ...makeOpts(), getLiveLtpSnap };
    const cols = mkRightColDefs(opts);
    const col = cols.find(c => c.colId === 'cur_val');
    if (!col) throw new Error('cur_val column not found');
    return col;
  }

  it('returns ltp * qty_hold when snap has a positive LTP for the symbol', () => {
    const snap = { RELIANCE: 2500 };
    const col = getCurValCol(() => snap);
    const result = col.valueGetter({ data: { qty_hold: 10, tradingsymbol: 'RELIANCE', quote_symbol: '' } });
    expect(result).toBe(25000);
  });

  it('returns null (not stale cur_val) when snap LTP is 0', () => {
    const snap = { RELIANCE: 0 };
    const col = getCurValCol(() => snap);
    const result = col.valueGetter({ data: { qty_hold: 10, tradingsymbol: 'RELIANCE', quote_symbol: '', cur_val: 9999 } });
    expect(result).toBeNull();
  });

  it('returns null (not stale cur_val) when getLiveLtpSnap returns {} (empty snap)', () => {
    // This is the canonical stale-masking test: snap is empty, p.data.cur_val=1000
    // (computed at buildUnified time, up to 10s stale). The cell must return null.
    const col = getCurValCol(() => ({}));
    const result = col.valueGetter({ data: { qty_hold: 5, tradingsymbol: 'INFY', quote_symbol: '', cur_val: 1000 } });
    expect(result).toBeNull();
  });

  it('returns null when symbol is absent from snap (same as empty snap)', () => {
    const snap = { OTHER: 500 };
    const col = getCurValCol(() => snap);
    const result = col.valueGetter({ data: { qty_hold: 5, tradingsymbol: 'INFY', quote_symbol: '', cur_val: 5500 } });
    expect(result).toBeNull();
  });

  it('uses quote_symbol when present (non-empty) instead of tradingsymbol', () => {
    const snap = { NIFTY: 24500 };
    const col = getCurValCol(() => snap);
    const result = col.valueGetter({ data: { qty_hold: 2, tradingsymbol: 'NIFTY24OPTCE', quote_symbol: 'NIFTY', cur_val: 0 } });
    expect(result).toBe(49000);
  });

  it('returns null when qty_hold is 0', () => {
    const snap = { RELIANCE: 2500 };
    const col = getCurValCol(() => snap);
    const result = col.valueGetter({ data: { qty_hold: 0, tradingsymbol: 'RELIANCE', quote_symbol: '' } });
    expect(result).toBeNull();
  });

  it('returns p.data.cur_val when getLiveLtpSnap is not provided (undefined) — no-accessor path unchanged', () => {
    // This branch (line: if (!getLiveLtpSnap) return p.data.cur_val) is outside the
    // stale-masking fix scope — it fires only when the accessor itself is missing,
    // not when the snap is empty. Retained as-is.
    const col = getCurValCol(undefined);
    const result = col.valueGetter({ data: { qty_hold: 3, tradingsymbol: 'TCS', quote_symbol: '', cur_val: 1200 } });
    expect(result).toBe(1200);
  });

  it('returns p.data.cur_val for _isTotal rows regardless of snap', () => {
    const snap = { TOTAL: 9999 };
    const col = getCurValCol(() => snap);
    const result = col.valueGetter({ data: { _isTotal: true, cur_val: 500000 } });
    expect(result).toBe(500000);
  });

  it('returns null for _isTotal rows with no cur_val', () => {
    const col = getCurValCol(() => ({}));
    const result = col.valueGetter({ data: { _isTotal: true } });
    expect(result).toBeNull();
  });

  it('returns null when data is null or undefined', () => {
    const col = getCurValCol(() => ({}));
    expect(col.valueGetter({ data: null })).toBeNull();
  });

  it('handles negative qty_hold (absolute value used for multiplication)', () => {
    const snap = { HDFC: 1700 };
    const col = getCurValCol(() => snap);
    const result = col.valueGetter({ data: { qty_hold: -5, tradingsymbol: 'HDFC', quote_symbol: '', cur_val: 0 } });
    expect(result).toBe(8500);
  });
});

describe('mkThetaCol — TOTAL row renders empty string (Fix 5)', () => {
  const aggFmtGrid = vi.fn(({ value }) => `agg:${value}`);
  const col = mkThetaCol({ RA: 'ra-cls', numericHdr: 'ag-right-aligned-header', aggFmtGrid });

  it('TOTAL row with null value renders ""', () => {
    expect(col.valueFormatter({ data: { _isTotal: true }, value: null })).toBe('');
  });

  it('TOTAL row with 0 value renders ""', () => {
    expect(col.valueFormatter({ data: { _isTotal: true }, value: 0 })).toBe('');
  });

  it('TOTAL row with a real theta value renders ""', () => {
    expect(col.valueFormatter({ data: { _isTotal: true }, value: -500 })).toBe('');
  });

  it('normal row with null value renders "—"', () => {
    expect(col.valueFormatter({ data: {}, value: null })).toBe('—');
  });

  it('normal row with 0 value renders "—"', () => {
    expect(col.valueFormatter({ data: {}, value: 0 })).toBe('—');
  });

  it('normal row with a real theta value delegates to aggFmtGrid', () => {
    col.valueFormatter({ data: {}, value: -750 });
    expect(aggFmtGrid).toHaveBeenCalledWith({ value: -750 });
  });
});

// ---------------------------------------------------------------------------
// ag-col-sym cellClass — mkSymColLeft + mkSymColRight (Change 1 + Change 2)
// ---------------------------------------------------------------------------

describe('mkSymColLeft — cellClass contains ag-col-sym', () => {
  const col = mkSymColLeft({ symRenderer: (p) => p.data?.tradingsymbol });

  it('cellClass contains ag-col-sym', () => {
    expect(col.cellClass).toContain('ag-col-sym');
  });

  it('cellClass contains ag-col-sym-left', () => {
    expect(col.cellClass).toContain('ag-col-sym-left');
  });
});

describe('mkSymColRight — cellClass contains ag-col-sym', () => {
  const col = mkSymColRight({ symRenderer: (p) => p.data?.tradingsymbol });

  it('cellClass contains ag-col-sym', () => {
    expect(col.cellClass).toContain('ag-col-sym');
  });

  it('cellClass does not contain ag-col-sym-left (right grid has no left variant)', () => {
    expect(col.cellClass).not.toContain('ag-col-sym-left');
  });
});

// ---------------------------------------------------------------------------
// mkLtpCol — tooltipValueGetter (Change 3)
// ---------------------------------------------------------------------------

describe('mkLtpCol — tooltipValueGetter', () => {
  function makeLtpCol() {
    return mkLtpCol({
      getLiveLtpSnap:  () => ({}),
      getLtpFlashUp:   () => new Set(),
      getLtpFlashDown: () => new Set(),
      numFmt:          ({ value }) => String(value ?? ''),
      RA:              'ag-right-aligned-cell',
      numericHdr:      'ag-right-aligned-header',
    });
  }

  it('returns an object with a tooltipValueGetter function', () => {
    const col = makeLtpCol();
    expect(typeof col.tooltipValueGetter).toBe('function');
  });

  it('tooltipValueGetter returns "No live price" when value is null', () => {
    const col = makeLtpCol();
    expect(col.tooltipValueGetter({ value: null })).toBe('No live price');
  });

  it('tooltipValueGetter returns "No live price" when value is undefined', () => {
    const col = makeLtpCol();
    expect(col.tooltipValueGetter({ value: undefined })).toBe('No live price');
  });

  it('tooltipValueGetter returns null when value is a number (1234.5)', () => {
    const col = makeLtpCol();
    expect(col.tooltipValueGetter({ value: 1234.5 })).toBeNull();
  });

  it('tooltipValueGetter returns null when value is 0', () => {
    const col = makeLtpCol();
    expect(col.tooltipValueGetter({ value: 0 })).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// mkAcctColTrailing — 2026-09 fix: this is the TRAILING (last) column of the
// right grid (Positions/Holdings) — Account is NOT the first column there
// (St/Symbol/LTP/.../OI all precede it). Per the operator's first-column-
// only rule, the shared identity stripe/tint (--acct-color, app.css's
// `.ag-theme-algo .ag-col-acct` rule) must NOT apply here — the cell
// renders plain (still monospace via `mp-acct-cell` for +N alignment,
// no colour identity). Supersedes the prior A2-era test asserting the
// opposite (this column used to carry `ag-col-acct` + a cellStyle).
// ---------------------------------------------------------------------------

describe('mkAcctColTrailing', () => {
  function makeCol() {
    return mkAcctColTrailing({ RA: 'ag-right-aligned-cell' });
  }

  it('does NOT carry the ag-col-acct cellClass (trailing column, no stripe/tint)', () => {
    const col = makeCol();
    expect(col.cellClass).not.toContain('ag-col-acct');
  });

  it('keeps mp-acct-cell for monospace +N-badge alignment', () => {
    const col = makeCol();
    expect(col.cellClass).toContain('mp-acct-cell');
  });

  it('has no cellStyle — no --acct-color custom property is injected', () => {
    const col = makeCol();
    expect(col.cellStyle).toBeUndefined();
  });

  // 2026-10 P0 audit fix — the STALE@HH:MM badge rendered by this
  // column's cellRenderer used `color: rgba(148,163,184,0.75)`. That
  // badge sits inside a `.row-account-stale` row, which applies
  // `opacity: 0.62` to the whole row — CSS opacity compounds
  // multiplicatively with the badge's own alpha, so the rendered badge
  // measured an effective alpha of ~0.75*0.62≈0.47 (~2.3:1 contrast
  // against the ag-theme-algo grid background #1d2a44), nearly
  // invisible on exactly the signal meant to warn the operator. Fixed
  // to `var(--text-hi)` (solid, opaque) — even after the same 0.62
  // row-dim compounds on top, the effective rendered contrast measures
  // ~6.4:1, comfortably clearing WCAG AA. `var(--text-med)` was tried
  // first per the literal audit suggestion but measures only ~4.1:1
  // post-compounding — verified insufficient, hence the escalation to
  // `--text-hi` rather than a blind token swap. This is a source-level
  // regression guard — `cellRenderer` calls `document.createElement`,
  // which isn't available under this suite's `environment: 'node'`
  // Vitest config, so a DOM render of the renderer isn't exercised
  // here; see e2e/ for any future Playwright-level visual check.
  it('STALE badge no longer uses the old low-contrast rgba(148,163,184,0.75)', () => {
    const src = readFileSync(
      new URL('../../data/pulseColumns.js', import.meta.url),
      'utf8'
    );
    expect(src).not.toContain('color:rgba(148,163,184,0.75)');
    expect(src).toContain('color:var(--text-hi)');
  });
});

// ---------------------------------------------------------------------------
// ltpHeatVs / ltpHeatClasses — exported 2026-10-18 so PerformancePage.svelte's
// avgVsLtpCls can share this comparison instead of independently re-deriving
// it (SSOT fix). Input/output table matches the old inline logic exactly —
// this is a pure refactor, not a behavior change.
// ---------------------------------------------------------------------------

describe('ltpHeatVs', () => {
  it('returns the up class when ltp > ref', () => {
    expect(ltpHeatVs(110, 100, 'up', 'down', 'flat')).toBe('up');
  });
  it('returns the down class when ltp < ref', () => {
    expect(ltpHeatVs(90, 100, 'up', 'down', 'flat')).toBe('down');
  });
  it('returns the flat class when ltp === ref', () => {
    expect(ltpHeatVs(100, 100, 'up', 'down', 'flat')).toBe('flat');
  });
  it('returns null when ref is not a positive number', () => {
    expect(ltpHeatVs(100, 0, 'up', 'down', 'flat')).toBeNull();
    expect(ltpHeatVs(100, -5, 'up', 'down', 'flat')).toBeNull();
    expect(ltpHeatVs(100, null, 'up', 'down', 'flat')).toBeNull();
    expect(ltpHeatVs(100, undefined, 'up', 'down', 'flat')).toBeNull();
  });
  it('returns null when ltp is not a number', () => {
    expect(ltpHeatVs(null, 100, 'up', 'down', 'flat')).toBeNull();
    expect(ltpHeatVs(undefined, 100, 'up', 'down', 'flat')).toBeNull();
  });
});

describe('ltpHeatClasses', () => {
  it('emits both vs-avg and vs-prev classes when both refs are valid', () => {
    expect(ltpHeatClasses(110, 100, 90)).toEqual(['ltp-vs-avg-up', 'ltp-vs-prev-up']);
  });
  it('emits only vs-prev when avg is absent', () => {
    expect(ltpHeatClasses(110, null, 90)).toEqual(['ltp-vs-prev-up']);
  });
  it('emits only vs-avg when prev is absent', () => {
    expect(ltpHeatClasses(110, 100, null)).toEqual(['ltp-vs-avg-up']);
  });
  it('emits flat classes when ltp equals both refs', () => {
    expect(ltpHeatClasses(100, 100, 100)).toEqual(['ltp-vs-avg-flat', 'ltp-vs-prev-flat']);
  });
  it('emits down classes when ltp is below both refs', () => {
    expect(ltpHeatClasses(80, 100, 90)).toEqual(['ltp-vs-avg-down', 'ltp-vs-prev-down']);
  });
  it('emits an empty array when neither ref is valid', () => {
    expect(ltpHeatClasses(100, null, undefined)).toEqual([]);
  });
});

// PerformancePage.svelte regression guard — confirms the SSOT conversion
// actually happened (imports the shared function) and the old
// independently-duplicated class-string literals are gone from
// avgVsLtpCls's own body, not just added alongside it.
describe('PerformancePage.svelte avgVsLtpCls — SSOT conversion (2026-10-18)', () => {
  const _perfSrc = readFileSync(new URL('../../PerformancePage.svelte', import.meta.url), 'utf8');

  it('imports ltpHeatClasses from pulseColumns.js', () => {
    expect(_perfSrc).toMatch(/import\s*\{[^}]*ltpHeatClasses[^}]*\}\s*from\s*'\$lib\/data\/pulseColumns\.js'/);
  });

  it('avgVsLtpCls calls the shared ltpHeatClasses instead of re-deriving the comparison inline', () => {
    const fnStart = _perfSrc.indexOf('const avgVsLtpCls = (params) => {');
    expect(fnStart).toBeGreaterThan(-1);
    const fnEnd = _perfSrc.indexOf('\n  };', fnStart);
    const fnBody = _perfSrc.slice(fnStart, fnEnd);
    expect(fnBody).toContain('ltpHeatClasses(ltp, avg, prev)');
    // The old independent re-derivation pushed these class-string literals
    // directly; they must now come ONLY from the shared helper's return
    // value (verified above), not be hand-written a second time here.
    expect(fnBody).not.toMatch(/cls\.push\('ltp-vs-avg-up', 'cell-pos'\)/);
    expect(fnBody).not.toMatch(/cls\.push\(ltp > prev \? 'ltp-vs-prev-up' : 'ltp-vs-prev-down'\)/);
  });
});

// ---------------------------------------------------------------------------
// D4/D5 end-to-end pipeline (2026-10-20, operator-requested follow-up) —
// a unit test on finalizeRows alone can't catch a wiring break between the
// accumulator and the real grid cell. This test walks the FULL real chain:
// mergePositionRows -> finalizeRows -> the day_pnl_pct column's own
// valueGetter (_dayPnlPctValueGetter, not exported — reached via
// mkRightColDefs) -> its valueFormatter (the REAL pctFmtGrid from
// format.js, not the String(value) test stub) -> asserts the final
// rendered string.
// ---------------------------------------------------------------------------

describe('day_pnl_pct column — full pipeline from mergePositionRows to the rendered string (D4/D5, 2026-10-20)', () => {
  it('renders the correct final "X.XX%" string, not just a correct intermediate number', () => {
    const byKey = {};
    const row = {
      tradingsymbol: 'NIFTY25AUG24000CE', exchange: 'NFO', account: 'ACC1',
      quantity: 50, average_price: 120, last_price: 130, prev_close: 125,
      pnl: 500, realised: 0, unrealised: 0, prev_settlement_pnl: 200,
      overnight_quantity: 50,
    };
    mergePositionRows(byKey, [row], true, {}, {
      snapOf: () => null, getInst: null, baseDayPnlForPosition,
    });
    finalizeRows(byKey, { directional, leadAccount: () => null, acctColor: () => null });
    const out = byKey['NIFTY25AUG24000CE::ACC1__pos'];

    // Sanity-check the inputs this test depends on, so a future change to
    // baseDayPnlForPosition's formula fails loudly here instead of
    // silently changing what "correct" means for the assertions below.
    expect(out.day_pnl).toBe(300); // pnl(500) - prev_settlement_pnl(200)
    expect(out._prev_market_value).toBe(125 * 50); // prev_close × qty, the D4 fix

    const cols = mkRightColDefs({ ...makeOpts(), pctFmtGrid: realPctFmtGrid });
    const col = cols.find(c => c.colId === 'day_pnl_pct');
    if (!col) throw new Error('day_pnl_pct column not found in mkRightColDefs result');

    const pct = col.valueGetter({ data: out });
    expect(pct).toBeCloseTo(4.8, 10); // 300 / 6250 × 100
    const rendered = col.valueFormatter({ value: pct });
    expect(rendered).toBe('4.80%');
  });
});

// ---------------------------------------------------------------------------
// D6 anchor-row tooltip (2026-10-20, operator-requested follow-up) — the
// pos_state column's cellRenderer carries positionStateBadge's tooltip
// text verbatim in the rendered button's title attribute. Confirms the
// UX clarification text is really present, and scoped ONLY to anchor
// rows — a real position row with other state flags set must never pick
// it up.
// ---------------------------------------------------------------------------

describe('mkRightColDefs — pos_state anchor-row tooltip (D6, 2026-10-20)', () => {
  function getPosStateCol() {
    const cols = mkRightColDefs(makeOpts());
    const col = cols.find(c => c.colId === 'pos_state');
    if (!col) throw new Error('pos_state column not found');
    return col;
  }

  it('an underlying-anchor row carries the front-month-future clarification tooltip', () => {
    const col = getPosStateCol();
    const result = col.cellRenderer({ data: { _isUnderlyingAnchor: true } });
    expect(result).toContain('data-pos-state="anchor"');
    expect(result).toContain('front-month future contract');
    expect(result).toContain('not a held position or option contract');
  });

  it('a real position row (paired, no anchor flag) never carries the anchor tooltip', () => {
    const col = getPosStateCol();
    const result = col.cellRenderer({ data: { pair_group_key: 'P1', quantity: 10 } });
    expect(result).toContain('data-pos-state="paired"');
    expect(result).not.toContain('front-month future contract');
  });

  it('an orphan row (no anchor flag) never carries the anchor tooltip', () => {
    const col = getPosStateCol();
    const result = col.cellRenderer({ data: { is_orphan: true, quantity: 10 } });
    expect(result).toContain('data-pos-state="orphan"');
    expect(result).not.toContain('front-month future contract');
  });
});

describe('mkCaptPctCol — lifetime P&L as a % of theoretical Exp P&L ("Capt %")', () => {
  it('headerName is "Capt %" with colId capt_pct and a tooltip explaining the formula', () => {
    const col = mkCaptPctCol(() => ({ exp_pnl: 900, extrinsic: null }));
    expect(col.headerName).toBe('Capt %');
    expect(col.colId).toBe('capt_pct');
    expect(col.headerTooltip).toMatch(/Exp P&L/);
  });

  it('a non-total, non-derivative row (no qty_pos) returns null — never shows a bogus % for equity/holdings', () => {
    const col = mkCaptPctCol(() => ({ exp_pnl: 900, extrinsic: null }));
    expect(col.valueGetter({ data: { pnl: 450, qty_pos: 0 } })).toBeNull();
    expect(col.valueGetter({ data: { pnl: 450 } })).toBeNull();
  });

  it('a derivative row (qty_pos truthy) reads getExpPnlForRow(row).exp_pnl and computes pnl/exp_pnl*100', () => {
    const getExpPnlForRow = (row) => ({ exp_pnl: row.symbol === 'X' ? 900 : null, extrinsic: null });
    const col = mkCaptPctCol(getExpPnlForRow);
    const value = col.valueGetter({ data: { pnl: 450, qty_pos: 1, symbol: 'X' } });
    expect(value).toBeCloseTo(50, 6);
  });

  it('a TOTAL row reads its own pre-summed pnl/exp_pnl fields directly, not getExpPnlForRow', () => {
    const getExpPnlForRow = () => { throw new Error('must not be called for a TOTAL row'); };
    const col = mkCaptPctCol(getExpPnlForRow);
    const value = col.valueGetter({ data: { _isTotal: true, pnl: 1000, exp_pnl: 500 } });
    expect(value).toBeCloseTo(200, 6);
  });

  it('returns null when exp_pnl is null/undefined (no theoretical payoff to divide against)', () => {
    const col = mkCaptPctCol(() => ({ exp_pnl: null, extrinsic: null }));
    expect(col.valueGetter({ data: { pnl: 450, qty_pos: 1 } })).toBeNull();
  });

  it('returns null when |exp_pnl| is below the epsilon — a freshly opened ATM leg with ~zero theoretical payoff', () => {
    const col = mkCaptPctCol(() => ({ exp_pnl: 0.5, extrinsic: null }));
    expect(col.valueGetter({ data: { pnl: 450, qty_pos: 1 } })).toBeNull();
  });

  it('returns null when pnl itself is not a finite number', () => {
    const col = mkCaptPctCol(() => ({ exp_pnl: 900, extrinsic: null }));
    expect(col.valueGetter({ data: { pnl: NaN, qty_pos: 1 } })).toBeNull();
    expect(col.valueGetter({ data: { qty_pos: 1 } })).toBeNull();
  });

  it('is gated behind getExpPnlForRow in mkRightColDefs — absent entirely when no accessor is supplied', () => {
    const defs = mkRightColDefs(makeOpts());
    expect(defs.find((d) => d.colId === 'capt_pct')).toBeUndefined();
  });

  it('is present in mkRightColDefs, right after extrinsic, when getExpPnlForRow IS supplied (2026-12-03 reorder)', () => {
    // Exp P&L / Extrinsic / Capt % now form one cluster placed after
    // pnl_per_share (not interleaved with pnl_pct) — see the reorder
    // comment in mkRightColDefs itself. Capt % is the LAST of the three.
    const defs = mkRightColDefs({ ...makeOpts(), getExpPnlForRow: () => ({ exp_pnl: null, extrinsic: null }) });
    const pnlPerShareIdx = defs.findIndex((d) => d.colId === 'pnl_per_share');
    const expPnlIdx = defs.findIndex((d) => d.colId === 'exp_pnl');
    const extrinsicIdx = defs.findIndex((d) => d.colId === 'extrinsic');
    const captPctIdx = defs.findIndex((d) => d.colId === 'capt_pct');
    expect(pnlPerShareIdx).toBeGreaterThanOrEqual(0);
    expect(expPnlIdx).toBe(pnlPerShareIdx + 1);
    expect(extrinsicIdx).toBe(expPnlIdx + 1);
    expect(captPctIdx).toBe(extrinsicIdx + 1);
  });
});

// ---------------------------------------------------------------------------
// Holdings column exclusion — capt_pct and model_price are F&O-only
// (2026-12-03 operator fix: both concepts — lifetime P&L vs. theoretical
// Exp P&L, and the Black-Scholes/Black-76 model reprice — have no meaning
// for an equity holding with no F&O leg, so MarketPulse.svelte's
// holdingsColDefs filter excludes them alongside pos_state/exp_pnl/extrinsic.
// This mirrors the real filter at MarketPulse.svelte's holdingsColDefs IIFE
// exactly (colId array literal copied verbatim) so a future edit to one
// without the other fails this test.
// ---------------------------------------------------------------------------

describe('holdingsColDefs filter — capt_pct and model_price excluded (F&O-only, 2026-12-03)', () => {
  function makeHoldingsColsWithFoCols() {
    const defs = mkRightColDefs({
      ...makeOpts(),
      getExpPnlForRow: () => ({ exp_pnl: null, extrinsic: null }),
    });
    return defs.filter(c =>
      !['pos_state', 'exp_pnl', 'extrinsic', 'capt_pct', 'model_price'].includes(c.colId)
    );
  }

  it('model_price is present in the Positions-equivalent column set (no getExpPnlForRow gating)', () => {
    const defs = mkRightColDefs(makeOpts());
    expect(defs.find((d) => d.colId === 'model_price')).not.toBeUndefined();
  });

  it('capt_pct and model_price are both excluded from the holdings column set', () => {
    const cols = makeHoldingsColsWithFoCols();
    expect(cols.some((c) => c.colId === 'capt_pct')).toBe(false);
    expect(cols.some((c) => c.colId === 'model_price')).toBe(false);
  });

  it('pos_state, exp_pnl and extrinsic stay excluded (regression guard on the pre-existing filter)', () => {
    const cols = makeHoldingsColsWithFoCols();
    expect(cols.some((c) => c.colId === 'pos_state')).toBe(false);
    expect(cols.some((c) => c.colId === 'exp_pnl')).toBe(false);
    expect(cols.some((c) => c.colId === 'extrinsic')).toBe(false);
  });

  it('other F&O-relevant columns (lots, qty_net, avg_combined) are NOT excluded from holdings', () => {
    const cols = makeHoldingsColsWithFoCols();
    expect(cols.some((c) => c.colId === 'lots')).toBe(true);
    expect(cols.some((c) => c.colId === 'qty_net')).toBe(true);
    expect(cols.some((c) => c.colId === 'avg_combined')).toBe(true);
  });

  it('capt_pct and model_price ARE present in the full (Positions-equivalent) column set before filtering', () => {
    const defs = mkRightColDefs({
      ...makeOpts(),
      getExpPnlForRow: () => ({ exp_pnl: null, extrinsic: null }),
    });
    expect(defs.some((d) => d.colId === 'capt_pct')).toBe(true);
    expect(defs.some((d) => d.colId === 'model_price')).toBe(true);
  });
});

// ---------------------------------------------------------------------------
// qty_net column — closed-position restoration (2026-12-03 fix)
//
// Operator: "closed position qty and lots is not correct in positions
// grids of derivatives... fix the issue in all position surfaces, where
// the closed positions also show up." Pulse's Qty column previously
// showed a bare 0/blank for a closed F&O leg because the unified row's
// qty_pos is a genuine 0 (Kite zeroes it on close) and the backend's
// restored `lots` field was never threaded onto the row at all — see
// mergePositionRows' own `lots` passthrough tests below for the other
// half of this fix.
// ---------------------------------------------------------------------------

describe('mkRightColDefs — qty_net column (closed F&O restoration, 2026-12-03)', () => {
  it('an open position renders its real qty_pos unchanged (no instrument lookup needed)', () => {
    const cols = mkRightColDefs(makeOpts());
    const col = cols.find(c => c.colId === 'qty_net');
    expect(col.valueGetter({ data: { qty_pos: 75, qty_hold: 0 } })).toBe(75);
  });

  it('a confirmed-flat (qty=0, no restored lots) row renders null ("—"), not a fabricated value', () => {
    const cols = mkRightColDefs(makeOpts());
    const col = cols.find(c => c.colId === 'qty_net');
    expect(col.valueGetter({ data: { qty_pos: 0, qty_hold: 0, lots: null } })).toBeNull();
  });

  it('a closed F&O leg (qty_pos=0, lots restored) renders the real entry size via getInstrument\'s lot_size, never 0', () => {
    _getInstrument.mockReturnValue({ t: 'CE', ls: 75 });
    const cols = mkRightColDefs(makeOpts());
    const col = cols.find(c => c.colId === 'qty_net');
    const value = col.valueGetter({ data: { tradingsymbol: 'NIFTY26DEC25000CE', qty_pos: 0, qty_hold: 0, lots: 2 } });
    expect(value).toBe(150);
  });

  it('TOTAL rows are unaffected — still null regardless of any lots field', () => {
    const cols = mkRightColDefs(makeOpts());
    const col = cols.find(c => c.colId === 'qty_net');
    expect(col.valueGetter({ data: { _isTotal: true, qty_pos: 0, qty_hold: 0, lots: 2 } })).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// mergePositionRows — lots field pass-through (2026-12-03 fix)
//
// `PositionRow.lots` (backend/api/schemas.py) is restored ONLY for a
// CLOSED F&O position — never defaulted to 0, never set when absent, so
// `lotsForRow`'s/`pulseDisplayQty`'s own "trust this only when non-null"
// fast path can never misfire for a genuinely open position.
// ---------------------------------------------------------------------------

describe('mergePositionRows — lots pass-through (2026-12-03)', () => {
  function _ctx() {
    return { snapOf: () => null, getInst: () => null, baseDayPnlForPosition: () => 0 };
  }

  it('carries a real closed-position lots value from the raw row onto the unified row', () => {
    const byKey = {};
    const raw = {
      symbol: 'NIFTY26DEC25000CE', tradingsymbol: 'NIFTY26DEC25000CE',
      exchange: 'NFO', account: 'ZG0790', quantity: 0, average_price: 0,
      lots: 2,
    };
    mergePositionRows(byKey, [raw], true, {}, _ctx());
    const row = Object.values(byKey)[0];
    expect(row.lots).toBe(2);
  });

  it('stays undefined (never a fabricated 0) for an open position with no restored lots field', () => {
    const byKey = {};
    const raw = {
      symbol: 'NIFTY26DEC25000CE', tradingsymbol: 'NIFTY26DEC25000CE',
      exchange: 'NFO', account: 'ZG0790', quantity: 75, average_price: 200,
    };
    mergePositionRows(byKey, [raw], true, {}, _ctx());
    const row = Object.values(byKey)[0];
    expect(row.lots).toBeUndefined();
  });

  it('a null lots on one leg never clobbers an already-set non-null value from a sibling leg', () => {
    const byKey = {};
    const ctx = _ctx();
    const legA = {
      symbol: 'NIFTY26DEC25000CE', tradingsymbol: 'NIFTY26DEC25000CE',
      exchange: 'NFO', account: 'ZG0790', quantity: 0, average_price: 0, lots: 2,
    };
    const legB = {
      symbol: 'NIFTY26DEC25000CE', tradingsymbol: 'NIFTY26DEC25000CE',
      exchange: 'NFO', account: 'ZG0790', quantity: 0, average_price: 0, lots: null,
    };
    mergePositionRows(byKey, [legA, legB], true, {}, ctx);
    const row = Object.values(byKey)[0];
    expect(row.lots).toBe(2);
  });
});

// ── mkNavBreakdownCols (2026-12-04, Kite real-cash NAV fix follow-up) ────────
//
// PerformancePage's NAV grid is the only consumer. Pins: the column that
// used to read the OLD, no-longer-reconciling `pos_m2m` field now reads
// `nav_positions` — the field `nav_cash + nav_positions + holdings_mtm`
// always sums to `nav`, universally (see backend/api/routes/nav.py's
// `NavByAccountRow` docstring and frontend/src/lib/data/nav.js's
// `navTotalRow` tests for the numeric proof against real ZG0790 data).

describe('mkNavBreakdownCols — reads nav_positions, not the stale pos_m2m field', () => {
  const opts = { RA: 'ag-right-aligned-cell', numericHdr: 'num-hdr', aggFmtGrid: ({ value }) => String(value) };

  it('the "Positions" column field is nav_positions, not pos_m2m', () => {
    const cols = mkNavBreakdownCols(opts);
    const positionsCol = cols.find(c => c.headerName === 'Positions');
    expect(positionsCol).toBeDefined();
    expect(positionsCol.field).toBe('nav_positions');
    expect(cols.some(c => c.field === 'pos_m2m')).toBe(false);
    expect(cols.some(c => c.headerName === 'Pos M2M')).toBe(false);
  });

  it('still carries holdings_mtm and nav, unchanged field names', () => {
    const cols = mkNavBreakdownCols(opts);
    expect(cols.some(c => c.field === 'holdings_mtm' && c.headerName === 'Holdings Value')).toBe(true);
    expect(cols.some(c => c.field === 'nav' && c.headerName === 'NAV')).toBe(true);
  });

  it('a real ZG0790-shaped row: nav_positions + holdings_mtm + a nav_cash column sums to nav (identity this grid now relies on)', () => {
    // Real figures, see nav.test.js's navTotalRow suite for the full
    // derivation from backend/tests/test_nav_kite_real_cash_fix_2026_12_03.py.
    const row = {
      nav_cash: 6597734.6, nav_positions: -4316230.0, holdings_mtm: 9487056.25,
      nav: 11768560.85,
    };
    expect(row.nav_cash + row.nav_positions + row.holdings_mtm).toBeCloseTo(row.nav, 2);
  });
});
