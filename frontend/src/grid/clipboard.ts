/**
 * Clipboard writing and spreadsheet formula-injection protection for grid cell copies.
 */

/**
 * Prefix formula-like strings with a tab so spreadsheets treat copied cells as text.
 *
 * Matches ASCII and fullwidth `=`, `+`, `-`, `@` after leading whitespace,
 * BOM, or NUL, matching the backend CSV export guard while leaving non-string
 * values unchanged.
 */
function spreadsheetSafeClipboardValue(value: unknown): unknown {
  // eslint-disable-next-line no-control-regex -- CSV formula detection also skips leading NUL characters.
  if (typeof value === "string" && /^[ \t\r\n\v\f\u00a0\ufeff\x00]*[=+\-@＝＋－＠]/u.test(value)) {
    return `\t${value}`;
  }
  return value;
}

/**
 * Write `text` to the clipboard while `isCurrent()` stays true, returning whether it succeeded.
 *
 * Tries `navigator.clipboard.writeText` first. Falls back to a temporary
 * hidden textarea and `document.execCommand("copy")` only if `isCurrent()`
 * still holds, the document has focus, and focus has not moved since the copy
 * started, restoring focus in `finally`.
 */
async function copyGridText(text: string, isCurrent: () => boolean = () => true): Promise<boolean> {
  if (!isCurrent()) return false;
  const previousFocus = document.activeElement;
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // The legacy path can still work when the async clipboard is blocked.
  }
  // Async denial must not overwrite a newer copy or disturb moved focus.
  if (!isCurrent() || !document.hasFocus() || document.activeElement !== previousFocus) return false;
  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.setAttribute("aria-hidden", "true");
  textarea.className = "viewer__clipboard-input";
  document.body.appendChild(textarea);
  try {
    textarea.select();
    return document.execCommand?.("copy") === true;
  } catch {
    return false;
  } finally {
    textarea.remove();
    if (previousFocus instanceof HTMLElement) previousFocus.focus();
  }
}

export { spreadsheetSafeClipboardValue, copyGridText };
