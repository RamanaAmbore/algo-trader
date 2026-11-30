/**
 * Standard CSV field escaper — doubles embedded quotes (`"` → `""`, the
 * RFC 4180 convention every spreadsheet app expects) and quote-wraps any
 * field containing a comma, quote, or newline. Exported so a caller that
 * builds its own rows/columns shape (e.g. LogPanel's multi-tab CSV, which
 * doesn't fit the `{header,key,format}` column shape below) can still
 * share the one correct escaping rule instead of hand-rolling its own.
 * @param {any} v
 * @returns {string}
 */
export function csvEscape(v) {
  const s = v == null ? '' : String(v);
  return s.includes(',') || s.includes('"') || s.includes('\n')
    ? `"${s.replace(/"/g, '""')}"`
    : s;
}

/**
 * Trigger a browser download of pre-built CSV text — the shared blob/
 * anchor-click/revoke primitive every CSV export in this app should use,
 * so a caller never has to remember the revoke step itself (a forgotten
 * `URL.revokeObjectURL` leaks one blob URL per export — harmless for a
 * single click, but it accumulates over a long operator session).
 *
 * `content` is the FINAL CSV text (header + rows already joined by the
 * caller's own line separator — `exportRowsToCsv` below uses `\n`,
 * LogPanel uses `\r\n` for its own multi-tab export; this primitive is
 * separator-agnostic, it just writes the bytes it's given).
 *
 * The revoke is deferred one tick (`setTimeout(..., 0)`) rather than
 * called synchronously right after `a.click()` — Safari/WebKit has a
 * known flake where revoking a blob URL in the SAME tick as the
 * triggering click can race the download, dropping it silently.
 *
 * @param {string} content
 * @param {string} filename
 * @param {{ mimeType?: string }} [opts]
 */
export function downloadCsv(content, filename, { mimeType = 'text/csv;charset=utf-8;' } = {}) {
  const blob = new Blob([content], { type: mimeType });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 0);
}

/**
 * Export an array of objects to a browser-downloaded CSV file.
 * @param {Array<Record<string, any>>} rows
 * @param {Array<{header: string, key: string, format?: (v: any) => string}>} columns
 * @param {string} filename
 */
export function exportRowsToCsv(rows, columns, filename) {
  const header = columns.map(c => csvEscape(c.header)).join(',');
  const body = rows.map(row =>
    columns.map(c => csvEscape(c.format ? c.format(row[c.key]) : row[c.key])).join(',')
  ).join('\n');
  downloadCsv(`${header}\n${body}`, filename);
}
