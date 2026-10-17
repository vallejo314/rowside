import { describe, expect, it } from "vitest";
import { formatFileSize } from "./formatFileSize";

describe("formatFileSize", () => {
  it("changes decimal units at each threshold and stops at TB", () => {
    expect(formatFileSize(1, "en-US")).toBe("1 byte");
    expect(formatFileSize(999, "en-US")).toBe("999 bytes");
    expect(formatFileSize(1000, "en-US")).toBe("1 KB");
    expect(formatFileSize(10247, "en-US")).toBe("10.2 KB");
    expect(formatFileSize(1_000_000, "en-US")).toBe("1 MB");
    expect(formatFileSize(1_000_000_000, "en-US")).toBe("1 GB");
    expect(formatFileSize(1_000_000_000_000, "en-US")).toBe("1 TB");
    expect(formatFileSize(1_000_000_000_000_000, "en-US")).toBe("1,000 TB");
  });
});
