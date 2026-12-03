/**
 * legs_grid_closed_fo_qty_lots.spec.js
 *
 * 2026-11-06 live operator report: "lots and qty for close positions in
 * derivatives legs grid is zero. can you keep the correct value."
 *
 * Root cause: Kite zeroes a position's `quantity` once net qty goes flat
 * (documented broker behaviour — correct, `isClosed` still derives from
 * it). The Legs grid's Lots cell already read a backend-supplied
 * `c.lots` field (expiryPnl.js), but `PositionRow` (backend/api/
 * schemas.py) never exposed one for the live-fetch path, so it was
 * always `null` and `lotsForRow()` fell back to `qty / lot_size` = 0.
 * The Qty cell had an equivalent carve-out for sold-today EQ rows
 * (`_eqDisplayQty`, reads `c.opening_qty`) but no F&O equivalent, so a
 * closed CE/PE/FUT row's Qty cell always showed the bare (zeroed)
 * `c.qty`.
 *
 * Fix: backend now derives the real entry lot count for a flat F&O row
 * from its own whole-life buy_quantity/sell_quantity fields (same
 * `pnl_math.closed_position_entry_lots` already used by the daily_book
 * snapshot path) and exposes it as `PositionRow.lots`. The restoration
 * math (multiply lots back out by the instrument's own lot size) was
 * later (2026-11) extracted out of CandidateLegRow.svelte's own inline
 * `_foDisplayQty`/`_eqDisplayQty` derived into the shared, Vitest-tested
 * `derivativesMath.js:legDisplayQty()` — the assertions below were
 * updated in lockstep (2026-12-03) to match that extraction; they were
 * stale (asserting the pre-extraction inline-derived shape) before this.
 *
 * 2026-12-03 follow-up (same operator report, re-raised: "closed
 * position qty and lots is not correct in positions grids of
 * derivatives... fix the issue in all position surfaces, where the
 * closed positions also show up"): the Qty CELL itself still special-
 * cased `isClosed` to render a hardcoded literal `0`, ignoring
 * `legDisplayQty`'s own already-correct restored value — inconsistent
 * with the Lots/Avg/P&L cells on the SAME row, which already read it.
 * Fixed: the Qty cell now reads `displayQty` unconditionally, like every
 * sibling cell. MarketPulse's own Qty/Lots columns had the SAME
 * underlying defect for a different reason (`mergePositionRows` never
 * threaded the backend's `lots` field onto the unified row at all) —
 * fixed via `pulseDisplayQty` (lotsForRow.js), covered by
 * lotsForRow.test.js/pulseColumns.test.js, not duplicated here.
 *
 * Source-grep regression guard, same precedent as
 * chase_poll_kick_wiring.spec.js — reproducing a genuinely CLOSED F&O
 * position with known whole-life buy/sell fields against a live broker
 * sandbox is impractical to automate deterministically in CI.
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import path from 'path';

const DIR = import.meta.dirname ?? new URL('.', import.meta.url).pathname;
const ROW_PATH = path.resolve(DIR, '../src/routes/(algo)/admin/derivatives/CandidateLegRow.svelte');
const MATH_PATH = path.resolve(DIR, '../src/lib/data/derivativesMath.js');
const EXPIRY_PNL_PATH = path.resolve(DIR, '../src/lib/data/expiryPnl.js');
const SCHEMAS_PATH = path.resolve(DIR, '../../backend/api/schemas.py');
const POSITIONS_PATH = path.resolve(DIR, '../../backend/api/routes/positions.py');

test.describe('closed F&O row shows real entry Qty/Lots, not zero', () => {
  test('backend PositionRow exposes a `lots` field for the live-fetch path', () => {
    const src = readFileSync(SCHEMAS_PATH, 'utf8');
    expect(src).toMatch(/lots:\s*Optional\[int\]\s*=\s*None/);
  });

  test('positions.py restores lots for a flat (quantity==0) row from whole-life buy/sell fields', () => {
    const src = readFileSync(POSITIONS_PATH, 'utf8');
    expect(src).toMatch(/def _restore_closed_position_lots\(/);
    expect(src).toMatch(/closed_position_entry_lots/);
    // Must be called in the live-fetch path, alongside its avg_cost sibling.
    expect(src).toMatch(/_restore_closed_position_avg_cost\(raw\)\s*\n\s*_restore_closed_position_lots\(raw\)/);
  });

  test('expiryPnl.js already threads the backend lots field through (no change needed)', () => {
    const src = readFileSync(EXPIRY_PNL_PATH, 'utf8');
    expect(src).toMatch(/lots:\s*p\?\.lots\s*!=\s*null\s*\?\s*Number\(p\.lots\)\s*:\s*null/);
  });

  test('derivativesMath.js:legDisplayQty derives a non-eq closed-position display qty from lots × instrument lot size', () => {
    const src = readFileSync(MATH_PATH, 'utf8');
    const block = src.match(/export function legDisplayQty\(c\) \{[\s\S]*?\n\}/)?.[0] ?? '';
    expect(block, 'expected a legDisplayQty function body').not.toBe('');
    // Must exclude eq kind (that case is handled by the eqDisplayQty branch).
    expect(block).toMatch(/c\.kind !== 'eq'/);
    // Must gate on the row actually being flat (isClosed, derived from qty === 0) and lots present.
    expect(block).toMatch(/isClosed/);
    expect(block).toMatch(/c\.lots != null/);
    // Must multiply lots back out by the instrument's lot size, not divide.
    expect(block).toMatch(/Number\(c\.lots\)\s*\*/);
    expect(block).toMatch(/getInstrument/);
    // Must prefer the two carve-outs over the bare (zeroed) qty.
    expect(block).toMatch(/eqDisplayQty\s*\?\?\s*foDisplayQty\s*\?\?\s*Number\(c\.qty \|\| 0\)/);

    // CandidateLegRow.svelte calls the shared helper — never a second,
    // independently re-derived copy of this restoration logic.
    const rowSrc = readFileSync(ROW_PATH, 'utf8');
    expect(rowSrc).toMatch(/const displayQty = \$derived\(legDisplayQty\(c\)\);/);
  });

  test('the Close action stays gated on isClosed (c.qty), never on the display-only qty', () => {
    const mathSrc = readFileSync(MATH_PATH, 'utf8');
    // legIsClosed must read the real c.qty, not displayQty — otherwise a
    // closed row whose display qty was just restored to a nonzero value
    // would wrongly re-enable the Close action on an already-flat position.
    expect(mathSrc).toMatch(/export function legIsClosed\(c\) \{\s*\n\s*return Number\(c\.qty \|\| 0\) === 0;/);

    const rowSrc = readFileSync(ROW_PATH, 'utf8');
    expect(rowSrc).toMatch(/const isClosed\s*=\s*\$derived\(legIsClosed\(c\)\);/);
    expect(rowSrc).toMatch(/const isClosable\s*=\s*\$derived\(!isClosed/);
  });

  // ── 2026-12-03 follow-up: the Qty CELL itself (not just the shared
  //    displayQty it reads) must show the restored value ────────────────
  test('the Qty cell reads displayQty unconditionally — no hardcoded literal 0 for a closed leg', () => {
    const rowSrc = readFileSync(ROW_PATH, 'utf8');
    // The old special case removed from the Qty-cell branch.
    expect(rowSrc).not.toMatch(/\{#if isClosed\}\s*\n\s*<span class="num cell-flat">0<\/span>/);
    // The open-branch span (the one the closed case now falls through to
    // as well) must render {displayQty}, keyed off its own sign — never
    // a bare literal.
    expect(rowSrc).toMatch(/<span class="num \{displayQty < 0 \? 'kv-neg' : displayQty > 0 \? 'kv-pos' : 'cell-flat'\}">\{displayQty\}<\/span>/);
  });
});
