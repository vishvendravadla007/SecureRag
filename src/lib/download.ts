/**
 * Browser download helpers used by document downloads and CSV exports.
 * Everything is generated from data the caller already received from the
 * authenticated API — nothing is fabricated.
 */

export function saveBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  anchor.rel = "noopener";
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  // Give the browser a moment to start the download before releasing the URL.
  window.setTimeout(() => URL.revokeObjectURL(url), 1_000);
}

export function saveText(filename: string, text: string, mimeType = "text/plain"): void {
  saveBlob(new Blob([text], { type: `${mimeType};charset=utf-8` }), filename);
}

function csvCell(value: unknown): string {
  if (value === null || value === undefined) return "";
  let text = String(value).replace(/\r?\n/g, " ");
  // Prevent spreadsheet formula execution for attacker-controlled values.
  if (/^[=+\-@]/.test(text)) text = `'${text}`;
  if (/[",;]/.test(text)) text = `"${text.replace(/"/g, '""')}"`;
  return text;
}

export function toCsv(rows: unknown[][]): string {
  return `\uFEFF${rows.map((row) => row.map(csvCell).join(",")).join("\r\n")}\r\n`;
}

export function saveCsv(filename: string, rows: unknown[][]): void {
  saveText(filename, toCsv(rows), "text/csv");
}
