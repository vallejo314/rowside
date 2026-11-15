// @vitest-environment jsdom
import { MantineProvider } from "@mantine/core";
import { act, StrictMode } from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { EditorState, type ReactCodeMirrorProps } from "@uiw/react-codemirror";
import { CompletionContext } from "@codemirror/autocomplete";
import { type SQLConfig, type schemaCompletionSource } from "@codemirror/lang-sql";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SqlEditor } from "./SqlEditor";
import type { ResultSchema } from "../api/types";

let editorProps: ReactCodeMirrorProps;

vi.mock("@uiw/react-codemirror", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@uiw/react-codemirror")>()),
  default: (props: ReactCodeMirrorProps) => {
    editorProps = props;
    return <div aria-label="SQL query">{props.value}</div>;
  },
}));

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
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
  it("handles a synchronous schema failure through the retry control", async () => {
    const fetchSchema = vi
      .fn<() => Promise<ResultSchema>>()
      .mockImplementationOnce(() => {
        throw new Error("schema unavailable");
      })
      .mockResolvedValue({ columns: [{ name: "restored", data_type: "VARCHAR" }] });
    render(_editor(fetchSchema));
    await screen.findByText("Column suggestions are unavailable.");
    fireEvent.click(screen.getByRole("button", { name: "Retry Suggestions" }));
    await waitFor(async () => expect(await _suggestions()).toContain("restored"));
  });

  it("clears old columns immediately while a replacement source loads or fails", async () => {
    const old = vi.fn(async () => ({ columns: [{ name: "old_column", data_type: "VARCHAR" }] }));
    const reply = _deferred<ResultSchema>();
    const next = vi.fn(() => reply.promise);
    const ui = render(_editor(old));
    await waitFor(async () => expect(await _suggestions()).toContain("old_column"));
    ui.rerender(_editor(next));
    expect(await _suggestions()).not.toContain("old_column");
    await act(async () => reply.reject(new Error("replacement unavailable")));
    expect(await _suggestions()).not.toContain("old_column");
    expect(screen.getByText("Column suggestions are unavailable.")).toBeDefined();
  });

  it("does not reuse a previous source response after switching away and back", async () => {
    const second = _deferred<ResultSchema>();
    const first = vi
      .fn()
      .mockResolvedValueOnce({ columns: [{ name: "old_column", data_type: "VARCHAR" }] })
      .mockReturnValueOnce(second.promise);
    const middle = vi.fn(() => new Promise<ResultSchema>(() => {}));
    const ui = render(_editor(first));
    await waitFor(async () => expect(await _suggestions()).toContain("old_column"));
    ui.rerender(_editor(middle));
    ui.rerender(_editor(first));
    expect(await _suggestions()).not.toContain("old_column");
    await act(async () => second.resolve({ columns: [{ name: "new_column", data_type: "VARCHAR" }] }));
    expect(await _suggestions()).toContain("new_column");
  });

  it("ignores late results and errors after the schema source changes", async () => {
    const first = _deferred<ResultSchema>();
    const middle = _deferred<ResultSchema>();
    const old = vi.fn(() => first.promise);
    const interim = vi.fn(() => middle.promise);
    const current = vi.fn(async () => ({ columns: [{ name: "current", data_type: "VARCHAR" }] }));
    const ui = render(_editor(old));
    await waitFor(() => expect(old).toHaveBeenCalledOnce());
    ui.rerender(_editor(interim));
    await waitFor(() => expect(interim).toHaveBeenCalledOnce());
    ui.rerender(_editor(current));
    await waitFor(async () => expect(await _suggestions()).toContain("current"));
    await act(async () => {
      first.resolve({ columns: [{ name: "stale", data_type: "VARCHAR" }] });
      middle.reject(new Error("stale error"));
    });
    expect(await _suggestions()).toEqual(["current"]);
    expect(screen.queryByText("Column suggestions are unavailable.")).toBeNull();
  });

  it("uses a supplied SQL config without stale fetch errors and reloads when it is removed", async () => {
    const fetchSchema = vi
      .fn()
      .mockRejectedValueOnce(new Error("schema unavailable"))
      .mockResolvedValue({ columns: [{ name: "fetched", data_type: "VARCHAR" }] });
    const ui = render(_editor(fetchSchema));
    await screen.findByText("Column suggestions are unavailable.");
    const config: SQLConfig = { schema: { other: [{ label: "supplied", type: "property" }] }, defaultTable: "other" };
    ui.rerender(_editor(fetchSchema, config));
    expect(screen.queryByText("Column suggestions are unavailable.")).toBeNull();
    expect(await _suggestions()).toEqual(["supplied"]);
    expect(fetchSchema).toHaveBeenCalledOnce();
    ui.rerender(_editor(fetchSchema));
    await waitFor(async () => expect(await _suggestions()).toEqual(["fetched"]));
    expect(fetchSchema).toHaveBeenCalledTimes(2);
  });

  it.each([
    { columns: null },
    { columns: [null] },
    { columns: [{ name: {}, data_type: "VARCHAR" }] },
    { columns: [{ name: "id", data_type: false }] },
  ])("makes an invalid fetched schema retryable: %j", async (malformed) => {
    const fetchSchema = vi
      .fn()
      .mockResolvedValueOnce(malformed)
      .mockResolvedValue({ columns: [{ name: "valid", data_type: "VARCHAR" }] });
    render(_editor(fetchSchema));
    await screen.findByText("Column suggestions are unavailable.");
    fireEvent.click(screen.getByRole("button", { name: "Retry Suggestions" }));
    await waitFor(async () => expect(await _suggestions()).toEqual(["valid"]));
  });

  it("skips queued schema reads retired by StrictMode", async () => {
    const fetchSchema = vi.fn(async () => ({ columns: [] }));
    render(<StrictMode>{_editor(fetchSchema)}</StrictMode>);
    await waitFor(() => expect(fetchSchema).toHaveBeenCalledOnce());
  });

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
    expect(section?.querySelector(":scope > p")).toBeNull();
    const restoredSql = "SELECT id FROM data LIMIT 10";
    rerender(renderEditor(restoredSql));
    expect(container.querySelector("section")).toBe(section);
    expect(screen.getByLabelText("SQL query").textContent).toBe(restoredSql);
    await waitFor(() => expect(fetchSchema).toHaveBeenCalledOnce());

    fireEvent.click(screen.getByRole("button", { name: "Run" }));
    await waitFor(() => expect(onRun).toHaveBeenCalledExactlyOnceWith(restoredSql));
    fireEvent.click(screen.getByRole("button", { name: "Reset" }));
    expect(onSqlDraftChange).toHaveBeenCalledExactlyOnceWith("SELECT * FROM data");
    expect(onRun).toHaveBeenCalledOnce();
  });
});

function _editor(fetchSchema: (signal?: AbortSignal) => Promise<ResultSchema>, sqlConfig?: SQLConfig) {
  return (
    <MantineProvider>
      <SqlEditor
        mode="dark"
        sqlDraft="SELECT "
        defaultSql="SELECT * FROM data"
        onSqlDraftChange={vi.fn()}
        onRun={vi.fn(async () => {})}
        fetchSchema={fetchSchema}
        sqlConfig={sqlConfig}
      />
    </MantineProvider>
  );
}

async function _suggestions() {
  const state = EditorState.create({ doc: "SELECT ", extensions: editorProps.extensions });
  type Source = ReturnType<typeof schemaCompletionSource>;
  const context = new CompletionContext(state, state.doc.length, true);
  const results = await Promise.all(
    state.languageDataAt<Source>("autocomplete", state.doc.length).map((source) => source(context)),
  );
  return results
    .flatMap((result) => result?.options ?? [])
    .filter((option) => option.type === "property")
    .map((option) => option.label);
}

function _deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((complete, fail) => {
    resolve = complete;
    reject = fail;
  });
  return { promise, resolve, reject };
}
