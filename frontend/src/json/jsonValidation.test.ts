import { describe, expect, it } from "vitest";
import { validateJsonRecords } from "./jsonValidation";

describe("JSON result pages", () => {
  it("validates records without rounding their displayed digits", () => {
    expect(() => validateJsonRecords(['{"id":9007199254740993}'])).not.toThrow();
    expect(() => validateJsonRecords(['{"reading":NaN}'])).toThrow("values JSON cannot represent");
  });

});
