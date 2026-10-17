import { describe, expect, it } from "vitest";
import { highlightJsonLines } from "./jsonSyntax";

describe("JSON syntax display", () => {
  it("preserves exact digits and whitespace across highlighted lines", () => {
    const record = '{\n  "id": 9007199254740993,\n  "status": null\n}';
    const lines = highlightJsonLines(record);
    expect(lines.map((line) => line.map((token) => token.text).join("")).join("\n")).toBe(record);
    expect(lines).toHaveLength(4);
    expect(lines.flat().some((token) => token.className.includes("tok-number"))).toBe(true);
    expect(
      lines.flat().some((token) => token.text.includes('"id"') && token.className.includes("tok-propertyName")),
    ).toBe(true);
  });
});
