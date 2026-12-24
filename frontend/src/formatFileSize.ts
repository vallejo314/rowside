/** Decimal byte-size formatting for file source headers. */

const UNITS = ["bytes", "KB", "MB", "GB", "TB"] as const;

/**
 * Format `bytes` in base-1000 units capped at `TB`, with at most one decimal place.
 *
 * Formats the number with `Intl.NumberFormat(locale)` and uses the singular
 * `"byte"` label when `bytes === 1`.
 */
function formatFileSize(bytes: number, locale?: string): string {
  let amount = bytes;
  let unitIndex = 0;
  while (amount >= 1000 && unitIndex < UNITS.length - 1) {
    amount /= 1000;
    unitIndex += 1;
  }

  const value = new Intl.NumberFormat(locale, { maximumFractionDigits: 1 }).format(amount);
  return unitIndex === 0 ? `${value} ${bytes === 1 ? "byte" : "bytes"}` : `${value} ${UNITS[unitIndex]}`;
}

export { formatFileSize };
