const UNITS = ["bytes", "KB", "MB", "GB", "TB"] as const;

/** Format a byte count with decimal units, capping the unit at TB. */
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
