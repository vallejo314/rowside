import { insertNewlineKeepIndent } from "@codemirror/commands";
import { sql } from "@codemirror/lang-sql";
import CodeMirror, { EditorView, keymap, Prec } from "@uiw/react-codemirror";
import { useEffect, useMemo, useState } from "react";
import { fetchExampleSchema, type ResultSchema } from "./apiMetadata";
import { sqlConfigForSchema } from "./sqlCompletion";

const EDITOR_EXTENSIONS = [
  Prec.high(keymap.of([{ key: "Enter", run: insertNewlineKeepIndent, shift: insertNewlineKeepIndent }])),
  EditorView.lineWrapping,
  EditorView.contentAttributes.of({ "aria-label": "SQL query" }),
];

type SqlEditorProps = {
  mode: "light" | "dark";
};

/** Let users draft SQL with schema suggestions without changing the displayed rows. */
export function SqlEditor({ mode }: SqlEditorProps) {
  const [query, setQuery] = useState("SELECT * FROM data");
  const [schema, setSchema] = useState<ResultSchema | null>(null);
  const [schemaError, setSchemaError] = useState(false);
  const extensions = useMemo(() => [sql(schema ? sqlConfigForSchema(schema) : {}), ...EDITOR_EXTENSIONS], [schema]);

  useEffect(() => {
    const controller = new AbortController();
    void fetchExampleSchema(controller.signal)
      .then(setSchema)
      .catch(() => {
        if (!controller.signal.aborted) setSchemaError(true);
      });
    return () => controller.abort();
  }, []);

  return (
    <section className="viewer__query" aria-labelledby="query-heading">
      <div className="viewer__query-header">
        <h2 id="query-heading">Query</h2>
        <button type="button" disabled>Run</button>
      </div>
      <CodeMirror
        value={query}
        onChange={setQuery}
        extensions={extensions}
        theme={mode}
      />
      <p>
        This draft does not change the rows below yet.
        {schemaError && <span role="status"> Column suggestions are unavailable.</span>}
      </p>
    </section>
  );
}
