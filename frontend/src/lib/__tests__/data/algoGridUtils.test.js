import { describe, it, expect } from 'vitest';
import { agDirCellText, mkDirCellText, pinColumnsThrough } from '../../data/algoGridUtils.js';

// CellClassParams is a large ag-Grid type (column, colDef, data, node, …).
// Tests only exercise the `.value` field the two helpers actually read, so
// cast the minimal stub to `any` rather than fabricating the full shape.
/** @param {any} value */
const p = (value) => /** @type {any} */ ({ value });

describe('agDirCellText', () => {
  it('positive value → dir-gain', () => {
    expect(agDirCellText(p(5))).toBe('ag-right-aligned-cell dir-gain');
  });

  it('negative value → dir-loss (amber, the historical default)', () => {
    expect(agDirCellText(p(-5))).toBe('ag-right-aligned-cell dir-loss');
  });

  it('zero / null / undefined → dir-flat', () => {
    expect(agDirCellText(p(0))).toBe('ag-right-aligned-cell dir-flat');
    expect(agDirCellText(p(null))).toBe('ag-right-aligned-cell dir-flat');
    expect(agDirCellText(p(undefined))).toBe('ag-right-aligned-cell dir-flat');
  });
});

describe('mkDirCellText', () => {
  it('default (no options) is byte-identical to agDirCellText — every existing caller unaffected', () => {
    const fn = mkDirCellText();
    for (const value of [5, -5, 0, null, undefined]) {
      expect(fn(p(value))).toBe(agDirCellText(p(value)));
    }
  });

  it('{ lossRed: true } → negative resolves to dir-loss-red (A6, matches PositionStrip .ps-neg)', () => {
    const fn = mkDirCellText({ lossRed: true });
    expect(fn(p(-1234))).toBe('ag-right-aligned-cell dir-loss-red');
  });

  it('{ lossRed: true } → positive/zero unaffected (still dir-gain / dir-flat)', () => {
    const fn = mkDirCellText({ lossRed: true });
    expect(fn(p(1234))).toBe('ag-right-aligned-cell dir-gain');
    expect(fn(p(0))).toBe('ag-right-aligned-cell dir-flat');
  });

  it('returns a fresh stable function reference per call (caller should memoise once, not per-render)', () => {
    const a = mkDirCellText({ lossRed: true });
    const b = mkDirCellText({ lossRed: true });
    expect(typeof a).toBe('function');
    expect(typeof b).toBe('function');
    // Not the same reference — this is why NavBreakdown.svelte assigns
    // the result to a module-level const instead of calling
    // mkDirCellText() inline inside the column-def array.
    expect(a).not.toBe(b);
  });
});

describe('pinColumnsThrough', () => {
  // 2026-11-29 — built for PerformancePage.svelte's grids (NAV, Funds,
  // Summary x2, Historical Performance), which all lead with an Account
  // column that previously shared the Breakdown grids' pinned-column
  // background class (acctFill/.ag-col-fill) without actually being
  // pinned. Intended for reuse by any algo-site grid too — any column-
  // def array, any field/colId to pin through.
  const cols = [
    { field: 'account', headerName: 'Account' },
    { field: 'month', headerName: 'Month' },
    { field: 'total', headerName: 'Total' },
  ];

  it('pins every column up to and including the matched field', () => {
    const out = pinColumnsThrough(cols, 'account');
    expect(out[0].pinned).toBe('left');
    expect(out[1].pinned).toBeUndefined();
    expect(out[2].pinned).toBeUndefined();
  });

  it('pins multiple leading columns when the match is not first', () => {
    const out = pinColumnsThrough(cols, 'month');
    expect(out[0].pinned).toBe('left');
    expect(out[1].pinned).toBe('left');
    expect(out[2].pinned).toBeUndefined();
  });

  it('matches on colId when the column has no field', () => {
    const colIdCols = [{ colId: 'checkbox' }, { field: 'symbol' }];
    const out = pinColumnsThrough(colIdCols, 'checkbox');
    expect(out[0].pinned).toBe('left');
    expect(out[1].pinned).toBeUndefined();
  });

  it('never mutates the input array or its column-def objects', () => {
    const original = [{ field: 'account' }, { field: 'month' }];
    const snapshot = JSON.parse(JSON.stringify(original));
    pinColumnsThrough(original, 'account');
    expect(original).toEqual(snapshot);
  });

  it('a column already pinned after the match point keeps its own pinned value untouched', () => {
    const withTrailingPin = [
      { field: 'account' },
      { field: 'month' },
      { field: 'extra', pinned: 'right' },
    ];
    const out = pinColumnsThrough(withTrailingPin, 'account');
    expect(out[0].pinned).toBe('left');
    expect(out[1].pinned).toBeUndefined();
    expect(out[2].pinned).toBe('right');
  });

  it('non-field properties on the matched/earlier columns survive unchanged', () => {
    const out = pinColumnsThrough(cols, 'account');
    expect(out[0].headerName).toBe('Account');
  });

  it('no match found: fails toward pinning everything, not silently inert', () => {
    const out = pinColumnsThrough(cols, 'does_not_exist');
    expect(out.every((c) => c.pinned === 'left')).toBe(true);
  });

  it('empty array returns empty array', () => {
    expect(pinColumnsThrough([], 'account')).toEqual([]);
  });
});
