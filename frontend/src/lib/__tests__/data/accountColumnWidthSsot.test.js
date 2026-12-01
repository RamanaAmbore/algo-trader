/**
 * accountColumnWidthSsot.test.js
 *
 * 2026-11-29 cross-grid width consistency pass: every algo-page "Account"
 * column is 90 / minWidth 70 / maxWidth 110 (was a mix of 76, 86, 60/48/74,
 * 92/64). Covers the pure-logic column builders in pulseColumns.js and a
 * static guard over the three Svelte files whose Account defs were
 * normalized in the same commit (NavBreakdown, BrokerHealthBadge,
 * admin/history). Not a substitute for a rendered check; it pins the
 * shared width literal so a future drift fails loudly.
 */
import { describe, it, expect } from 'vitest';
// @ts-ignore -- node: built-in types are not installed for svelte-check; vitest resolves them at runtime.
import * as fs from 'node:fs';
// @ts-ignore -- as above
import * as path from 'node:path';
// @ts-ignore -- as above
import { fileURLToPath } from 'node:url';
import {
  mkAcctColTrailing,
  mkPosSummaryCols,
  mkHoldSummaryCols,
  mkFundsCols,
} from '../../data/pulseColumns.js';

const here = path.dirname(fileURLToPath(import.meta.url));
const FRONTEND_SRC = path.resolve(here, '../../..');

/** @type {(v: any) => string} */
const RA = (v) => String(v ?? '');
/** @type {(...args: any[]) => string} */
const noop = () => '';

function accountDef(cols) {
  const c = cols.find((d) => d.field === 'account');
  expect(c, 'account column present').toBeTruthy();
  return c;
}

describe('pulseColumns.js — canonical Account column width (90/70/110)', () => {
  it('mkAcctColTrailing uses width 90, minWidth 70, maxWidth 110', () => {
    const def = mkAcctColTrailing({ RA });
    expect(def.width).toBe(90);
    expect(def.minWidth).toBe(70);
    expect(def.maxWidth).toBe(110);
  });

  it('mkPosSummaryCols account column is 90/70/110', () => {
    const def = accountDef(mkPosSummaryCols({
      numericHdr: '', pnlCellClass: noop, dirCellClass: noop, aggFmtGrid: noop, pctFmtGrid: noop,
    }));
    expect([def.width, def.minWidth, def.maxWidth]).toEqual([90, 70, 110]);
  });

  it('mkHoldSummaryCols account column is 90/70/110', () => {
    const def = accountDef(mkHoldSummaryCols({
      RA, numericHdr: '', pnlCellClass: noop, dirCellClass: noop, aggFmtGrid: noop, pctFmtGrid: noop,
    }));
    expect([def.width, def.minWidth, def.maxWidth]).toEqual([90, 70, 110]);
  });

  it('mkFundsCols account column is 90/70/110', () => {
    const def = accountDef(mkFundsCols({ RA, numericHdr: '', dirCellClass: noop, aggFmtGrid: noop }));
    expect([def.width, def.minWidth, def.maxWidth]).toEqual([90, 70, 110]);
  });
});

describe('algo-page Account column definitions — static SSOT guard (2026-11-29)', () => {
  const pattern = /field:\s*'account'[^}]*?width:\s*90,\s*minWidth:\s*70,\s*maxWidth:\s*110/g;
  const cases = [
    ['lib/NavBreakdown.svelte', 4],
    ['lib/BrokerHealthBadge.svelte', 1],
    ['routes/(algo)/admin/history/+page.svelte', 2],
  ];

  for (const [rel, expected] of cases) {
    it(`${rel} carries ${expected} canonical 90/70/110 Account def(s) and no legacy width`, () => {
      const src = fs.readFileSync(path.join(FRONTEND_SRC, rel), 'utf8');
      const hits = [...src.matchAll(pattern)];
      expect(hits.length).toBe(expected);
      expect(src).not.toMatch(/field:\s*'account'[^}]*?width:\s*(60|76|86|92)\b/);
    });
  }
});
