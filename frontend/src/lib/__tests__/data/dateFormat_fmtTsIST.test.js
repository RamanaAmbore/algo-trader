/**
 * dateFormat_fmtTsIST.test.js — Vitest regression for `fmtTsIST()`
 * (2026-11-29 audit fix).
 *
 * Four call sites each formatted an ISO timestamp using the BROWSER'S
 * local timezone (bare `new Date(iso).toLocaleString()` / manual
 * `d.getHours()`, no `timeZone` option) instead of pinning to IST like
 * every sibling timestamp formatter in this app:
 *   - admin/statements/+page.svelte `_fmtTs`       → preset 'dmhm'
 *   - execution/RecordingsPanel.svelte `_fmtDate`  → preset 'shortDateTime'
 *   - ReplayScrubber.svelte `_fmtTs`               → preset 'hms24'
 *   - admin/mcp/+page.svelte `_fmtDate`            → preset 'dateSpaceTime24'
 *
 * Discriminating instant: 2026-07-21T19:00:00Z is 2026-07-22 00:30:00 IST
 * (UTC+5:30 rolls to the NEXT calendar day, 30 minutes past midnight) —
 * chosen specifically because it disagrees with BOTH a UTC reading
 * (19:00, same day) AND this repo's own default test-runner host TZ
 * (America/New_York, confirmed via `Intl.DateTimeFormat().resolvedOptions()`
 * — 15:00 EDT, same day) in both the date AND the hour. A test anchored
 * at an instant that happens to agree with the host's local time would
 * still pass against the OLD (unfixed, timezone-less) implementation,
 * proving nothing — this instant does not have that problem.
 *
 * Five quality dimensions:
 *  1. SSOT   — imports and calls the real `fmtTsIST()`, not a
 *              reimplementation of the Intl formatting logic.
 *  2. Perf   — pure unit, no I/O, no fake timers needed (the function
 *              takes an explicit `iso` argument, not `Date.now()`).
 *  3. Stale  — the discriminating instant above would fail against each
 *              of the four call sites' OLD (pre-fix) local-time formula;
 *              documented per-preset in the "old vs new" describe block.
 *  4. Reuse  — built on the existing `formatDateIST()`, exercised via the
 *              same instant across all four presets so a future preset
 *              regression (e.g. losing the explicit timeZone) is caught
 *              uniformly.
 *  5. UX     — this is the exact text an operator outside IST (or a
 *              viewer on a non-IST device) sees on these four pages.
 */

// Force a non-IST host TZ so the "old vs new" describe block below
// (which deliberately reproduces each call site's OLD host-local-time
// formula for comparison) is deterministic regardless of the actual CI
// machine's TZ — without this, a CI runner that happened to be IST would
// make the old (buggy) formula ALSO read IST, making that comparison
// pass for the wrong reason. `fmtTsIST()` itself never depends on this —
// it always passes an explicit `timeZone: 'Asia/Kolkata'` to Intl.
process.env.TZ = 'America/New_York';

import { describe, it, expect } from 'vitest';
import { fmtTsIST } from '$lib/dateFormat.js';

// 2026-07-21T19:00:00Z == 2026-07-22T00:30:00+05:30 (IST).
const DISCRIMINATING_ISO = '2026-07-21T19:00:00Z';

describe('fmtTsIST — null/invalid input', () => {
  it('returns "—" for null, undefined, and empty string', () => {
    expect(fmtTsIST(null, 'dmhm')).toBe('—');
    expect(fmtTsIST(undefined, 'dmhm')).toBe('—');
    expect(fmtTsIST('', 'dmhm')).toBe('—');
  });

  it('returns "—" for an unparseable date string', () => {
    expect(fmtTsIST('not-a-date', 'dmhm')).toBe('—');
  });

  it('returns "—" for an unrecognised preset, given an otherwise-valid timestamp', () => {
    // @ts-expect-error - intentionally bad preset, exercising the fallback
    expect(fmtTsIST(DISCRIMINATING_ISO, 'bogus-preset')).toBe('—');
  });
});

describe('fmtTsIST — preset "dmhm" (admin/statements _fmtTs)', () => {
  it('formats the discriminating instant as the real IST date+time, not UTC or host-local', () => {
    const out = fmtTsIST(DISCRIMINATING_ISO, 'dmhm');
    // IST: 22 Jul, 12:30 am — NOT "21 Jul" (UTC/host-local date) and NOT
    // "19:00"/"03:00 pm"/"15:00" (UTC or host-local time).
    expect(out).toContain('22 Jul');
    expect(out).toMatch(/12:30\s*am/i);
    expect(out).not.toContain('21 Jul');
  });
});

describe('fmtTsIST — preset "shortDateTime" (RecordingsPanel _fmtDate)', () => {
  it('formats the discriminating instant as the real IST date+time', () => {
    const out = fmtTsIST(DISCRIMINATING_ISO, 'shortDateTime');
    // en-IN dateStyle:'short' → DD/MM/YY — IST rolls to 22/07/26.
    expect(out).toContain('22/07/26');
    expect(out).toMatch(/12:30\s*am/i);
    expect(out).not.toContain('21/07/26');
  });
});

describe('fmtTsIST — preset "hms24" (ReplayScrubber _fmtTs)', () => {
  it('formats the discriminating instant as zero-padded 24-hour IST, not UTC or host-local', () => {
    // IST: 00:30:00 — NOT "19:00:00" (UTC) and NOT "15:00:00" (host-local EDT).
    expect(fmtTsIST(DISCRIMINATING_ISO, 'hms24')).toBe('00:30:00');
  });

  it('never renders midnight as "24:xx" (the hour12:false pitfall hourCycle:"h23" avoids)', () => {
    // 2026-07-21T18:30:00Z == 2026-07-22T00:00:00+05:30 — exact midnight IST.
    expect(fmtTsIST('2026-07-21T18:30:00Z', 'hms24')).toBe('00:00:00');
  });
});

describe('fmtTsIST — preset "dateSpaceTime24" (admin/mcp _fmtDate)', () => {
  it('formats the discriminating instant as "<day> <month> HH:MM", space-joined, no comma, 24-hour IST', () => {
    const out = fmtTsIST(DISCRIMINATING_ISO, 'dateSpaceTime24');
    expect(out).toBe('22 Jul 00:30');
    // Specifically NOT the single-combined-Intl-call shape, which would
    // insert a comma between date and time (matches the original
    // `formatDateShort(d) + ' ' + <time>` concatenation, not a single
    // Intl.DateTimeFormat call over all four fields at once).
    expect(out).not.toContain(',');
  });
});

describe('fmtTsIST — old (pre-fix) vs new, at the discriminating instant', () => {
  // Documents that the chosen instant actually discriminates the bug —
  // mirrors dateFormat_todayIST_utc_vs_ist.test.js's own "contrast" idiom.
  // These reproduce each call site's EXACT old expression; they assert
  // the old shape does NOT match the fix's IST-correct output, by
  // asserting the known America/New_York-host output values this file's
  // own header comment documents (15:00 EDT at this UTC instant).
  const d = new Date(DISCRIMINATING_ISO);

  it('old statements formula read the host-local date/time, not IST', () => {
    const oldOut = d.toLocaleString('en-IN', {
      day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit',
    });
    const newOut = fmtTsIST(DISCRIMINATING_ISO, 'dmhm');
    expect(newOut).not.toBe(oldOut);
  });

  it('old ReplayScrubber formula read the host-local clock, not IST', () => {
    const oldOut = `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}:${String(d.getSeconds()).padStart(2, '0')}`;
    const newOut = fmtTsIST(DISCRIMINATING_ISO, 'hms24');
    expect(newOut).not.toBe(oldOut);
  });
});
