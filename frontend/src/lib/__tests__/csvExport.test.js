/**
 * csvExport.test.js — Vitest coverage for `$lib/utils/csvExport.js`
 * (2026-11-29 audit fix).
 *
 * Two real defects in OrderBook.svelte's own hand-rolled CSV export were
 * the motivation for this module gaining a shared `downloadCsv()`
 * primitive (and LogPanel.svelte's own hand-rolled escaper being
 * replaced by this module's `csvEscape()`):
 *   1. `JSON.stringify(field)` escaping gives `\"` for an embedded quote,
 *      not the RFC 4180 `""` convention every spreadsheet app expects.
 *   2. The blob URL created for the download was never revoked
 *      (`URL.revokeObjectURL`), leaking one blob URL per export.
 *
 * `vitest.config.js` runs in a plain `node` environment with no DOM —
 * `URL.createObjectURL`/`revokeObjectURL`, `document.createElement`, and
 * `Blob` are stubbed per-test so this file exercises the REAL module
 * logic (order of calls, exact escaped text) without needing jsdom.
 *
 * Five quality dimensions:
 *  1. SSOT   — imports and calls the real `exportRowsToCsv`/`downloadCsv`/
 *              `csvEscape`, not reimplementations.
 *  2. Perf   — pure unit, stubbed DOM, no browser.
 *  3. Stale  — reproduces the exact defect shapes (`\"` vs `""`, missing
 *              revoke) so a regression back to either is caught.
 *  4. Reuse  — proves `exportRowsToCsv` is built ON `downloadCsv` (one
 *              blob/anchor/revoke code path for every CSV export caller).
 *  5. UX     — a downloaded CSV with a field like `O'Brien's "AAPL" buy`
 *              must open correctly in Excel/Sheets, not show `\"`.
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { csvEscape, downloadCsv, exportRowsToCsv } from '$lib/utils/csvExport.js';

/** @type {{ createdUrls: string[], revokedUrls: string[] }} */
let _calls;
/** @type {{ href: string, download: string, clicked: boolean }[]} */
let _anchors;

beforeEach(() => {
  vi.useFakeTimers();
  _calls = { createdUrls: [], revokedUrls: [] };
  _anchors = [];

  let _urlCounter = 0;
  globalThis.Blob = /** @type {any} */ (class {
    constructor(parts, opts) { this.parts = parts; this.opts = opts; }
  });
  globalThis.URL = /** @type {any} */ ({
    createObjectURL: (blob) => {
      const url = `blob:mock-${_urlCounter++}`;
      _calls.createdUrls.push(url);
      /** @type {any} */ (globalThis.URL)._lastBlob = blob;
      return url;
    },
    revokeObjectURL: (url) => { _calls.revokedUrls.push(url); },
  });
  globalThis.document = /** @type {any} */ ({
    createElement: (tag) => {
      if (tag !== 'a') throw new Error(`unexpected createElement(${tag})`);
      const a = { href: '', download: '', clicked: false, click() { this.clicked = true; } };
      _anchors.push(a);
      return a;
    },
  });
});

afterEach(() => {
  vi.useRealTimers();
  // Test-only globals, intentional cleanup.
  delete globalThis.Blob;
  delete globalThis.URL;
  delete globalThis.document;
});

describe('csvEscape', () => {
  it('passes through a plain field unchanged', () => {
    expect(csvEscape('AAPL')).toBe('AAPL');
    expect(csvEscape(123)).toBe('123');
  });

  it('renders null/undefined as empty string', () => {
    expect(csvEscape(null)).toBe('');
    expect(csvEscape(undefined)).toBe('');
  });

  it('quote-wraps a field containing a comma', () => {
    expect(csvEscape('a,b')).toBe('"a,b"');
  });

  it('doubles an embedded quote (RFC 4180), NOT backslash-escaping it', () => {
    // The exact defect this fix closes: OrderBook's old JSON.stringify
    // escaping produced `\"a\"b\"` here instead.
    expect(csvEscape('a"b')).toBe('"a""b"');
    expect(csvEscape('O\'Brien\'s "AAPL" buy')).toBe('"O\'Brien\'s ""AAPL"" buy"');
  });

  it('quote-wraps a field containing a newline', () => {
    expect(csvEscape('a\nb')).toBe('"a\nb"');
  });
});

describe('downloadCsv', () => {
  it('creates exactly one blob URL, clicks exactly one anchor with the given filename, and revokes the URL', () => {
    downloadCsv('a,b\n1,2', 'test.csv');
    expect(_calls.createdUrls.length).toBe(1);
    expect(_anchors.length).toBe(1);
    expect(_anchors[0].download).toBe('test.csv');
    expect(_anchors[0].href).toBe(_calls.createdUrls[0]);
    expect(_anchors[0].clicked).toBe(true);

    // Revoke is deferred one tick (Safari/WebKit flake guard) — not yet
    // called synchronously after click.
    expect(_calls.revokedUrls.length).toBe(0);
    vi.runAllTimers();
    expect(_calls.revokedUrls).toEqual(_calls.createdUrls);
  });

  it('defaults to a text/csv mime type', () => {
    downloadCsv('a,b', 'x.csv');
    const blob = /** @type {any} */ (globalThis.URL)._lastBlob;
    expect(blob.opts.type).toBe('text/csv;charset=utf-8;');
  });

  it('honours an explicit mimeType override', () => {
    downloadCsv('a,b', 'x.txt', { mimeType: 'text/plain' });
    const blob = /** @type {any} */ (globalThis.URL)._lastBlob;
    expect(blob.opts.type).toBe('text/plain');
  });
});

describe('exportRowsToCsv', () => {
  it('builds header + body joined by \\n, using csvEscape for every field, and calls downloadCsv exactly once (one shared blob/revoke path)', () => {
    exportRowsToCsv(
      [{ sym: 'AAPL', note: 'O\'Brien\'s "buy"' }, { sym: 'MSFT', note: 'plain' }],
      [{ header: 'Symbol', key: 'sym' }, { header: 'Note', key: 'note' }],
      'rows.csv',
    );
    expect(_calls.createdUrls.length).toBe(1);
    expect(_anchors[0].download).toBe('rows.csv');

    const blob = /** @type {any} */ (globalThis.URL)._lastBlob;
    const content = blob.parts[0];
    expect(content).toBe(
      'Symbol,Note\nAAPL,"O\'Brien\'s ""buy"""\nMSFT,plain',
    );
  });

  it('applies a per-column `format` function before escaping', () => {
    exportRowsToCsv(
      [{ qty: 5 }],
      [{ header: 'Qty', key: 'qty', format: (v) => `${v} shares` }],
      'f.csv',
    );
    const blob = /** @type {any} */ (globalThis.URL)._lastBlob;
    expect(blob.parts[0]).toBe('Qty\n5 shares');
  });

  it('revokes the created URL (via downloadCsv) exactly once per call', () => {
    exportRowsToCsv([{ a: 1 }], [{ header: 'A', key: 'a' }], 'g.csv');
    vi.runAllTimers();
    expect(_calls.revokedUrls.length).toBe(1);
  });
});
