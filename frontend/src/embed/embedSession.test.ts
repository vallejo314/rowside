import { describe, expect, it } from "vitest";
import { takeLaunchTicket } from "./embedSession";

describe("takeLaunchTicket", () => {
  it("removes the ticket while retaining other URL state", () => {
    const replaced: string[] = [];
    const ticket = takeLaunchTicket(
      "https://viewer.example.com/embed/viewer?ticket=private&launch=public&theme=dark#query",
      (path) => replaced.push(path),
    );
    expect(ticket).toBe("private");
    expect(replaced).toEqual(["/embed/viewer?launch=public&theme=dark#query"]);
  });

  it("still exchanges the ticket if the sandbox rejects history changes", () => {
    const ticket = takeLaunchTicket("https://viewer.example.com/embed/viewer?ticket=private", () => {
      throw new Error("SecurityError");
    });
    expect(ticket).toBe("private");
  });
});
