/** Match the CSV export's protection while preserving numeric cell values. */
function spreadsheetSafeClipboardValue(value: unknown): unknown {
  // eslint-disable-next-line no-control-regex -- CSV formula detection also skips leading NUL characters.
  if (typeof value === "string" && /^[ \t\r\n\v\f\u00a0\ufeff\x00]*[=+\-@＝＋－＠]/u.test(value)) {
    return `\t${value}`;
  }
  return value;
}

/** Try clipboard APIs without starting a fallback if this request is no longer current. */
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
