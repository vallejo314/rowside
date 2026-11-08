import { describe, expect, it } from "vitest";
import { validateJsonRecords } from "./jsonValidation";

describe("JSON result pages", () => {
  it.each([{ records: null }, { records: "{}" }, { records: [42] }, { records: [null] }])(
    "rejects non-text record containers without coercion: %j",
    ({ records }) => {
      expect(() => validateJsonRecords(records)).toThrow("invalid JSON page");
    },
  );

  it("validates records without rounding their displayed digits", () => {
    expect(() => validateJsonRecords(['{"id":9007199254740993}'])).not.toThrow();
    expect(() => validateJsonRecords(['{"reading":NaN}'])).toThrow("values JSON cannot represent");
  });
});
