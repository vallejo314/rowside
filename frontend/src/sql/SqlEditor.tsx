import { insertNewlineKeepIndent } from "@codemirror/commands";
import { sql } from "@codemirror/lang-sql";
import CodeMirror, { EditorView, keymap, Prec } from "@uiw/react-codemirror";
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
  initialSql: string;
  onRun: (query: string) => Promise<void>;
  fetchSchema?: (signal?: AbortSignal) => Promise<ResultSchema>;
  focusOnMount?: boolean;
};

/** Edit and run a SQL SELECT with completion from the current source schema. */
export function SqlEditor({
  mode,
  initialSql,
  onRun,
  fetchSchema = fetchDemoSchema,
  focusOnMount = false,
}: SqlEditorProps) {
  const [query, setQuery] = useState(initialSql);
  const [running, setRunning] = useState(false);
  const [runError, setRunError] = useState<string | null>(null);
  const [schema, setSchema] = useState<ResultSchema | null>(null);
  const [schemaError, setSchemaError] = useState(false);
  const [schemaAttempt, setSchemaAttempt] = useState(0);
  const runningRef = useRef(false);
  const heading = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    if (focusOnMount) heading.current?.focus();
  }, [focusOnMount]);

  /** Share the button's loading and error handling with the editor shortcut. */
  const runQuery = useCallback(
    async (sqlText: string) => {
      if (runningRef.current || !sqlText.trim()) return;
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
    [onRun],
  );

  const extensions = useMemo(
    () => [
      sql(schema ? sqlConfigForSchema(schema) : {}),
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
    [schema, runQuery],
  );

  useEffect(() => {
    const controller = new AbortController();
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
  }, [fetchSchema, schemaAttempt]);

  return (
    <section className="viewer__query" aria-labelledby="query-heading">
      <div className="viewer__query-header">
        <h2 id="query-heading" ref={heading} tabIndex={-1}>
          Query
        </h2>
        <div className="viewer__query-actions">
          <button
            type="button"
            disabled={running}
            onClick={() => {
              setQuery(initialSql);
              setRunError(null);
            }}
          >
            Reset
          </button>
          <button
            type="button"
            disabled={running || !query.trim()}
            title="Run SQL (Ctrl+Enter)"
            aria-keyshortcuts="Control+Enter"
            onClick={() => void runQuery(query)}
          >
            {running ? "Running…" : "Run"}
          </button>
        </div>
      </div>
      <CodeMirror value={query} onChange={setQuery} extensions={extensions} theme={mode} />
      <p role={runError ? "alert" : undefined}>
        {runError ?? "Run a SELECT with Ctrl+Enter. Click column headers to sort the result."}
        {schemaError && (
          <span role="status">
            {" "}
            Column suggestions are unavailable.{" "}
            <button
              type="button"
              onClick={() => {
                setSchemaError(false);
                setSchemaAttempt((attempt) => attempt + 1);
              }}
            >
              Retry Suggestions
            </button>
          </span>
        )}
      </p>
    </section>
  );
}
