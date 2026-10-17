// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { copyGridText, spreadsheetSafeClipboardValue } from "./clipboard";

beforeEach(() => {
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: undefined });
  Object.defineProperty(document, "execCommand", { configurable: true, value: vi.fn(() => false) });
});

afterEach(() => {
  vi.restoreAllMocks();
  document.body.replaceChildren();
});

describe("spreadsheet-safe clipboard values", () => {
  it.each(["=", "+", "-", "@", "＝", "＋", "－", "＠"])("protects the %s formula prefix", (prefix) => {
    expect(spreadsheetSafeClipboardValue(`${prefix}1+1`)).toBe(`\t${prefix}1+1`);
  });

  it.each([" ", "\t", "\r", "\n", "\v", "\f", "\u00a0", "\ufeff", "\x00", " \t\x00"])(
    "handles ignored leading characters %j",
    (leading) => {
      expect(spreadsheetSafeClipboardValue(`${leading}=1+1`)).toBe(`\t${leading}=1+1`);
    },
  );

  it.each(["ordinary", "", "a=1", "  text", null, -42, 0, true])("preserves %j", (value) => {
    expect(spreadsheetSafeClipboardValue(value)).toBe(value);
  });
});

describe("grid clipboard writing", () => {
  it("uses the async clipboard when it succeeds", async () => {
    const writeText = vi.fn(async () => {});
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
    expect(await copyGridText("a\tb")).toBe(true);
    expect(writeText).toHaveBeenCalledWith("a\tb");
    expect(document.execCommand).not.toHaveBeenCalled();
  });

  it("checks fallback success after async clipboard denial and restores focus", async () => {
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText: vi.fn().mockRejectedValue(new Error("blocked")) },
    });
    const button = document.createElement("button");
    document.body.appendChild(button);
    button.focus();
    vi.mocked(document.execCommand).mockImplementation(() => {
      expect(document.querySelector("textarea")?.value).toBe("copied cells");
      return true;
    });
    expect(await copyGridText("copied cells")).toBe(true);
    expect(document.querySelector("textarea")).toBeNull();
    expect(document.activeElement).toBe(button);
  });

  it("reports a false fallback result instead of silent success", async () => {
    expect(await copyGridText("cells")).toBe(false);
    expect(document.querySelector("textarea")).toBeNull();
  });

  it("cleans up when the fallback throws", async () => {
    vi.mocked(document.execCommand).mockImplementation(() => {
      throw new Error("blocked");
    });
    expect(await copyGridText("cells")).toBe(false);
    expect(document.querySelector("textarea")).toBeNull();
  });
});
