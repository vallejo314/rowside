/** Match the CSV export's protection while preserving numeric cell values. */
function spreadsheetSafeClipboardValue(value: unknown): unknown {
  // eslint-disable-next-line no-control-regex -- CSV formula detection also skips leading NUL characters.
  if (typeof value === "string" && /^[ \t\r\n\v\f\u00a0\ufeff\x00]*[=+\-@＝＋－＠]/u.test(value)) {
    return `\t${value}`;
  }
  return value;
}

/** Report clipboard denial after trying both supported browser paths. */
async function copyGridText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // The legacy path can still work when the async clipboard is blocked.
  }
  const previousFocus = document.activeElement;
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
