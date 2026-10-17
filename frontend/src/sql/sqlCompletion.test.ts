import { schemaCompletionSource, sql } from "@codemirror/lang-sql";
import { EditorState } from "@uiw/react-codemirror";
import { describe, expect, it } from "vitest";
import { sqlConfigForSchema } from "./sqlCompletion";

describe("SQL schema completion", () => {
  it("offers fixture columns without requiring a data prefix", async () => {
    const config = sqlConfigForSchema({
      columns: [
        { name: "id", data_type: "BIGINT" },
        { name: "status", data_type: "VARCHAR" },
      ],
    });
    const state = EditorState.create({ doc: "SELECT sta", extensions: [sql(config)] });
    const context = { state, pos: state.doc.length, explicit: false } as Parameters<
      ReturnType<typeof schemaCompletionSource>
    >[0];

    const result = await schemaCompletionSource(config)(context);
    expect(result?.options).toContainEqual({ label: "status", type: "property", detail: "VARCHAR" });
  });
});
