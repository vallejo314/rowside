// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";
import { SqlEditor } from "./SqlEditor";

vi.mock("@uiw/react-codemirror", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@uiw/react-codemirror")>()),
  default: () => <div aria-label="SQL query" />,
}));

describe("SQL completion recovery", () => {
  it("lets the user retry a transient schema failure without rerunning SQL", async () => {
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
    const container = document.createElement("div");
    const root = createRoot(container);
    const onRun = vi.fn(async () => {});
    const fetchSchema = vi
      .fn()
      .mockRejectedValueOnce(new Error("temporary failure"))
      .mockResolvedValue({ columns: [{ name: "status", data_type: "VARCHAR" }] });
    try {
      await act(async () =>
        root.render(<SqlEditor mode="dark" initialSql="SELECT * FROM data" onRun={onRun} fetchSchema={fetchSchema} />),
      );
      expect(container.textContent).toContain("Column suggestions are unavailable.");
      const retry = Array.from(container.querySelectorAll("button")).find(
        (button) => button.textContent === "Retry suggestions",
      )!;
      await act(async () => retry.click());
      expect(fetchSchema).toHaveBeenCalledTimes(2);
      expect(onRun).not.toHaveBeenCalled();
      expect(container.textContent).not.toContain("Column suggestions are unavailable.");
    } finally {
      act(() => root.unmount());
      vi.unstubAllGlobals();
    }
  });
});
