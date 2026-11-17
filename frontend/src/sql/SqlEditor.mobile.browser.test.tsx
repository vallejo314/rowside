import { StrictMode, useState } from "react";
import { MantineProvider } from "@mantine/core";
import { EditorView, ExternalChange } from "@uiw/react-codemirror";
import { beforeEach, expect, inject, it, vi } from "vitest";
import { commands, page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-react";
import { mobileViewport } from "../../test-support/mobile/viewport";
import { SqlEditor } from "./SqlEditor";
import "@mantine/core/styles.css";
import "../styles.css";

const SQL_CONFIG = {};

beforeEach(async () => {
  const { viewport } = inject("mobileProfile");
  await mobileViewport(viewport.width, viewport.height);
});

it("keeps the latest acknowledged draft after typing becomes idle and runs the visible SQL", async () => {
  const onRun = vi.fn<(sql: string) => Promise<void>>(async () => {});
  const onChange = vi.fn();
  const editor = (sqlDraft: string) => (
    <StrictMode>
      <MantineProvider>
        <SqlEditor
          mode="light"
          sqlDraft={sqlDraft}
          defaultSql="SELECT 1"
          onSqlDraftChange={onChange}
          onRun={onRun}
          sqlConfig={SQL_CONFIG}
        />
      </MantineProvider>
    </StrictMode>
  );
  const ui = await render(editor("SELECT 1"));
  const input = page.getByRole("textbox", { name: "SQL query", exact: true });
  const view = EditorView.findFromDOM(input.element() as HTMLElement)!;
  const earlier = "SELECT status FROM d";
  const latest = "SELECT status FROM demo.orders LIMIT 7";
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
  try {
    view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: earlier } });
    view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: latest } });
    await ui.rerender(editor(earlier));
    await ui.rerender(editor(latest));
    // Advance the installed wrapper's 200 scheduler ticks without a wall-clock sleep.
    await vi.advanceTimersByTimeAsync(250);
    expect(view.state.doc.toString()).toBe(latest);
    expect(onChange.mock.calls.map(([sql]) => sql)).toEqual([latest]);
  } finally {
    vi.clearAllTimers();
    vi.useRealTimers();
  }
  await commands.mobileTap(page.getByRole("button", { name: "Run", exact: true }).selector);
  await expect.poll(() => onRun.mock.calls).toEqual([[latest]]);

  const local = "SELECT 99";
  view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: local } });
  view.dispatch({
    changes: { from: 0, to: view.state.doc.length, insert: "SELECT 2" },
    annotations: ExternalChange.of(true),
  });
  await ui.rerender(editor("SELECT 2"));
  await expect.element(input).toHaveTextContent("SELECT 2");
  expect(onChange.mock.calls.map(([sql]) => sql)).toEqual([latest]);
  await commands.mobileTap(page.getByRole("button", { name: "Reset", exact: true }).selector);
  expect(onChange).toHaveBeenLastCalledWith("SELECT 1");
  await ui.rerender(editor("SELECT 1"));
  await expect.element(input).toHaveTextContent("SELECT 1");
});

it("publishes each native input before a later keystroke can reconcile an older draft", async () => {
  const changes: string[] = [];
  const onRun = vi.fn<(sql: string) => Promise<void>>(async () => {});
  function Harness() {
    const [draft, setDraft] = useState("SELECT 1");
    return (
      <MantineProvider>
        <SqlEditor
          mode="light"
          sqlDraft={draft}
          defaultSql="SELECT 1"
          onSqlDraftChange={(sql) => {
            changes.push(sql);
            setDraft(sql);
          }}
          onRun={onRun}
          sqlConfig={SQL_CONFIG}
        />
      </MantineProvider>
    );
  }
  await render(
    <StrictMode>
      <Harness />
    </StrictMode>,
  );
  const input = page.getByRole("textbox", { name: "SQL query", exact: true });
  const sql = "SELECT id, status FROM demo.orders WHERE status = 'Ready' ORDER BY id DESC LIMIT 25";
  await commands.mobileTap(input.selector);
  await userEvent.keyboard(`{Control>}a{/Control}${sql}`);
  await expect.element(input).toHaveTextContent(sql);
  expect(changes.at(-1)).toBe(sql);
  await commands.mobileTap(page.getByRole("button", { name: "Run", exact: true }).selector);
  await expect.poll(() => onRun.mock.calls).toEqual([[sql]]);
});
