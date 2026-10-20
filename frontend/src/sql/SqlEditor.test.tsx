// @vitest-environment jsdom
import { act } from "react";
import { MantineProvider } from "@mantine/core";
import { createRoot } from "react-dom/client";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { SqlEditor } from "./SqlEditor";

vi.mock("@uiw/react-codemirror", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@uiw/react-codemirror")>()),
  default: ({ value }: { value: string }) => <div aria-label="SQL query">{value}</div>,
}));

beforeEach(() => {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: false,
    media: query,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
});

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
        root.render(
          <MantineProvider>
            <SqlEditor
              mode="dark"
              sqlDraft="SELECT * FROM data"
              defaultSql="SELECT * FROM data"
              onSqlDraftChange={vi.fn()}
              onRun={onRun}
              fetchSchema={fetchSchema}
            />
          </MantineProvider>,
        ),
      );
      expect(container.textContent).toContain("Column suggestions are unavailable.");
      const retry = Array.from(container.querySelectorAll("button")).find(
        (button) => button.textContent === "Retry Suggestions",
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

describe("controlled SQL draft", () => {
  it("shows and runs a draft supplied by its parent without remounting", async () => {
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
    const container = document.createElement("div");
    const root = createRoot(container);
    const onRun = vi.fn(async () => {});
    const onSqlDraftChange = vi.fn();
    const fetchSchema = vi.fn(async () => ({ columns: [] }));
    const renderEditor = (sqlDraft: string) => (
      <MantineProvider>
        <SqlEditor
          mode="dark"
          sqlDraft={sqlDraft}
          defaultSql="SELECT * FROM data"
          onSqlDraftChange={onSqlDraftChange}
          onRun={onRun}
          fetchSchema={fetchSchema}
        />
      </MantineProvider>
    );
    try {
      await act(async () => root.render(renderEditor("SELECT * FROM data")));
      const section = container.querySelector("section");
      const restoredSql = "SELECT id FROM data LIMIT 10";
      await act(async () => root.render(renderEditor(restoredSql)));
      expect(container.querySelector("section")).toBe(section);
      expect(container.querySelector('[aria-label="SQL query"]')?.textContent).toBe(restoredSql);
      expect(fetchSchema).toHaveBeenCalledOnce();

      const buttons = [...container.querySelectorAll("button")];
      await act(async () => buttons.find((button) => button.textContent === "Run")!.click());
      expect(onRun).toHaveBeenCalledExactlyOnceWith(restoredSql);
      await act(async () => buttons.find((button) => button.textContent === "Reset")!.click());
      expect(onSqlDraftChange).toHaveBeenCalledExactlyOnceWith("SELECT * FROM data");
      expect(onRun).toHaveBeenCalledOnce();
    } finally {
      act(() => root.unmount());
      vi.unstubAllGlobals();
    }
  });
});
