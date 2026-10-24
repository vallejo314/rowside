import { insertNewlineKeepIndent } from "@codemirror/commands";
import { sql, type SQLConfig } from "@codemirror/lang-sql";
import CodeMirror, { EditorView, keymap, Prec } from "@uiw/react-codemirror";
import { Button } from "@mantine/core";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { fetchDemoSchema } from "../api/demoApi";
import { type ResultSchema } from "../api/contracts";
import { sqlConfigForSchema } from "./sqlCompletion";

const EDITOR_EXTENSIONS = [
  Prec.high(keymap.of([{ key: "Enter", run: insertNewlineKeepIndent, shift: insertNewlineKeepIndent }])),
  EditorView.lineWrapping,
  EditorView.contentAttributes.of({ "aria-label": "SQL query" }),
];

type SqlEditorProps = {
  mode: "light" | "dark";
  sqlDraft: string;
  defaultSql: string;
  onSqlDraftChange: (sql: string) => void;
  onRun: (query: string) => Promise<void>;
  fetchSchema?: (signal?: AbortSignal) => Promise<ResultSchema>;
  focusOnMount?: boolean;
  disabled?: boolean;
  viewName?: string | null;
  sqlConfig?: SQLConfig;
};

/** Edit and run a SQL SELECT with completion from the current source schema. */
function SqlEditor({
  mode,
  sqlDraft,
  defaultSql,
  onSqlDraftChange,
  onRun,
  fetchSchema = fetchDemoSchema,
  focusOnMount = false,
  disabled = false,
  viewName = null,
  sqlConfig,
}: SqlEditorProps) {
  const [running, setRunning] = useState(false);
  const [runError, setRunError] = useState<string | null>(null);
  const [schema, setSchema] = useState<ResultSchema | null>(null);
  const [schemaError, setSchemaError] = useState(false);
  const [schemaAttempt, setSchemaAttempt] = useState(0);
  const runningRef = useRef(false);
  const heading = useRef<HTMLHeadingElement>(null);
  const changeSqlDraft = useCallback((value: string) => onSqlDraftChange(value), [onSqlDraftChange]);

  useEffect(() => {
    if (focusOnMount) heading.current?.focus();
  }, [focusOnMount]);

  /** Share the button's loading and error handling with the editor shortcut. */
  const runQuery = useCallback(
    async (sqlText: string) => {
      if (disabled || runningRef.current || !sqlText.trim()) return;
      runningRef.current = true;
      setRunning(true);
      setRunError(null);
      try {
        await onRun(sqlText);
      } catch (error) {
        setRunError(error instanceof Error ? error.message : "Could not run SQL.");
      } finally {
        runningRef.current = false;
        setRunning(false);
      }
    },
    [onRun, disabled],
  );

  const extensions = useMemo(
    () => [
      sql(sqlConfig ?? (schema ? sqlConfigForSchema(schema) : {})),
      Prec.high(
        // eslint-disable-next-line react-hooks/refs -- CodeMirror invokes run on Ctrl+Enter, after render.
        keymap.of([
          {
            key: "Ctrl-Enter",
            run: (view) => {
              void runQuery(view.state.doc.toString());
              return true;
            },
          },
        ]),
      ),
      ...EDITOR_EXTENSIONS,
    ],
    [schema, sqlConfig, runQuery],
  );

  useEffect(() => {
    const controller = new AbortController();
    if (sqlConfig) return () => controller.abort();
    void fetchSchema(controller.signal)
      .then((nextSchema) => {
        if (controller.signal.aborted) return;
        setSchema(nextSchema);
        setSchemaError(false);
      })
      .catch(() => {
        if (!controller.signal.aborted) setSchemaError(true);
      });
    return () => controller.abort();
  }, [fetchSchema, schemaAttempt, sqlConfig]);

  return (
    <section className="viewer__query" aria-labelledby="query-heading">
      <div className="viewer__query-header">
        <h2 id="query-heading" ref={heading} tabIndex={-1}>
          {viewName ? `Query · ${viewName}` : "Query"}
        </h2>
        <div className="viewer__query-actions">
          <Button
            type="button"
            size="xs"
            variant="light"
            disabled={running || disabled}
            onClick={() => {
              onSqlDraftChange(defaultSql);
              setRunError(null);
            }}
          >
            Reset
          </Button>
          <Button
            type="button"
            size="xs"
            disabled={running || disabled || !sqlDraft.trim()}
            title="Run SQL (Ctrl+Enter)"
            aria-keyshortcuts="Control+Enter"
            onClick={() => void runQuery(sqlDraft)}
          >
            {running ? "Running…" : "Run"}
          </Button>
        </div>
      </div>
      <CodeMirror
        value={sqlDraft}
        onChange={changeSqlDraft}
        extensions={extensions}
        theme={mode}
        editable={!disabled}
      />
      <p role={runError ? "alert" : undefined}>
        {runError ?? "Run a SELECT with Ctrl+Enter. Click column headers to sort the result."}
        {schemaError && (
          <span role="status">
            {" "}
            Column suggestions are unavailable.{" "}
            <Button
              type="button"
              size="xs"
              variant="subtle"
              onClick={() => {
                setSchemaError(false);
                setSchemaAttempt((attempt) => attempt + 1);
              }}
            >
              Retry Suggestions
            </Button>
          </span>
        )}
      </p>
    </section>
  );
}

export { SqlEditor };
