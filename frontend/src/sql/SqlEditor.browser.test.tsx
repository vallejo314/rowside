import { StrictMode, useState } from "react";
import { MantineProvider } from "@mantine/core";
import { EditorView } from "@uiw/react-codemirror";
import { expect, it, vi } from "vitest";
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-react";
import { SqlEditor } from "./SqlEditor";
import "@mantine/core/styles.css";
import "../styles.css";

it("blocks editing commands while disabled and restores newline and Run afterwards", async () => {
  const onRun = vi.fn(async () => {});
  const changes = vi.fn();
  const fetchSchema = vi.fn(async () => ({ columns: [] }));
  function Harness() {
    const [disabled, setDisabled] = useState(false);
    const [draft, setDraft] = useState("SELECT 1");
    return (
      <MantineProvider>
        <button onMouseDown={(event) => event.preventDefault()} onClick={() => setDisabled((current) => !current)}>
          Toggle Editing
        </button>
        <SqlEditor
          mode="light"
          sqlDraft={draft}
          defaultSql="SELECT 1"
          onSqlDraftChange={(sql) => {
            changes(sql);
            setDraft(sql);
          }}
          onRun={onRun}
          fetchSchema={fetchSchema}
          disabled={disabled}
        />
      </MantineProvider>
    );
  }
  await render(
    <StrictMode>
      <Harness />
    </StrictMode>,
  );
  const editor = page.getByRole("textbox", { name: "SQL query" });
  await editor.click();
  await userEvent.keyboard("{End}");
  const view = EditorView.findFromDOM(editor.element() as HTMLElement)!;
  await page.getByRole("button", { name: "Toggle Editing" }).click();
  await expect.poll(() => view.contentDOM.contentEditable).toBe("false");
  view.focus();
  await userEvent.keyboard("{Enter}{Shift>}{Enter}{/Shift}{Control>}{Enter}{/Control}");
  expect(view.state.doc.toString()).toBe("SELECT 1");
  expect(changes).not.toHaveBeenCalled();
  expect(onRun).not.toHaveBeenCalled();
  await page.getByRole("button", { name: "Toggle Editing" }).click();
  await expect.poll(() => view.contentDOM.contentEditable).toBe("true");
  view.focus();
  await userEvent.keyboard("{Enter}");
  await expect.poll(() => view.state.doc.toString()).toBe("SELECT 1\n");
  await userEvent.keyboard("{Control>}{Enter}{/Control}");
  await expect.poll(() => onRun.mock.calls).toEqual([["SELECT 1\n"]]);
  await page.getByRole("button", { name: "Run", exact: true }).click();
  await expect.poll(() => onRun.mock.calls).toEqual([["SELECT 1\n"], ["SELECT 1\n"]]);
});

it("inserts an escaped identifier from the real completion menu", async () => {
  const name = 'odd"column';
  const fetchSchema = vi.fn(async () => ({ columns: [{ name, data_type: "VARCHAR" }] }));
  const onRun = vi.fn(async () => {});
  function Harness() {
    const [draft, setDraft] = useState("SELECT ");
    return (
      <MantineProvider>
        <SqlEditor
          mode="light"
          sqlDraft={draft}
          defaultSql="SELECT "
          onSqlDraftChange={setDraft}
          onRun={onRun}
          fetchSchema={fetchSchema}
        />
      </MantineProvider>
    );
  }
  await render(
    <StrictMode>
      <Harness />
    </StrictMode>,
  );
  const editor = page.getByRole("textbox", { name: "SQL query" });
  await editor.click();
  await userEvent.keyboard("{End}");
  const view = EditorView.findFromDOM(editor.element() as HTMLElement)!;
  await expect.poll(() => fetchSchema.mock.calls.length).toBe(1);
  await userEvent.keyboard("{Control>}{Space}{/Control}");
  const option = page.getByRole("option", { name: /odd.*column/ });
  await expect.element(option).toBeVisible();
  await option.click();
  await expect.poll(() => view.state.doc.toString()).toBe('SELECT "odd""column"');
  view.focus();
  await userEvent.keyboard("{Control>}{Enter}{/Control}");
  await expect.poll(() => onRun.mock.calls).toEqual([['SELECT "odd""column"']]);
});
