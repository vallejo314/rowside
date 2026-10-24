// @vitest-environment jsdom
import { MantineProvider } from "@mantine/core";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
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

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("SQL completion recovery", () => {
  it("lets the user retry a transient schema failure without rerunning SQL", async () => {
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
    const onRun = vi.fn(async () => {});
    const fetchSchema = vi
      .fn()
      .mockRejectedValueOnce(new Error("temporary failure"))
      .mockResolvedValue({ columns: [{ name: "status", data_type: "VARCHAR" }] });
    render(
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
    );
    await screen.findByText("Column suggestions are unavailable.");
    fireEvent.click(screen.getByRole("button", { name: "Retry Suggestions" }));
    await waitFor(() => expect(screen.queryByText("Column suggestions are unavailable.")).toBeNull());
    expect(fetchSchema).toHaveBeenCalledTimes(2);
    expect(onRun).not.toHaveBeenCalled();
  });
});

describe("controlled SQL draft", () => {
  it("shows and runs a draft supplied by its parent without remounting", async () => {
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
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
    const { container, rerender } = render(renderEditor("SELECT * FROM data"));
    const section = container.querySelector("section");
    const restoredSql = "SELECT id FROM data LIMIT 10";
    rerender(renderEditor(restoredSql));
    expect(container.querySelector("section")).toBe(section);
    expect(screen.getByLabelText("SQL query").textContent).toBe(restoredSql);
    expect(fetchSchema).toHaveBeenCalledOnce();

    fireEvent.click(screen.getByRole("button", { name: "Run" }));
    await waitFor(() => expect(onRun).toHaveBeenCalledExactlyOnceWith(restoredSql));
    fireEvent.click(screen.getByRole("button", { name: "Reset" }));
    expect(onSqlDraftChange).toHaveBeenCalledExactlyOnceWith("SELECT * FROM data");
    expect(onRun).toHaveBeenCalledOnce();
  });
});
