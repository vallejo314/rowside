import { MySQL, schemaCompletionSource, sql } from "@codemirror/lang-sql";
import { EditorState } from "@uiw/react-codemirror";
import { describe, expect, it } from "vitest";
import { databaseEngine } from "../database/engines";
import { sqlConfigForDatabaseCatalog, sqlConfigForSchema } from "./sqlCompletion";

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

it("keeps PostgreSQL metadata names as literal completion keys", () => {
  const config = sqlConfigForDatabaseCatalog(
    {
      database_name: "example",
      columns: [
        {
          schema_name: "__proto__",
          table_name: "constructor",
          column_name: "toString",
          data_type: "text",
          relation_kind: "table",
        },
      ],
    },
    databaseEngine("postgres"),
  );
  const schemas = config.schema as Record<string, Record<string, Array<{ label: string }>>>;
  expect(Object.hasOwn(schemas, "__proto__")).toBe(true);
  expect(Object.hasOwn(schemas["__proto__"], "constructor")).toBe(true);
  expect(schemas["__proto__"]["constructor"][0].label).toBe("toString");
  expect(Object.prototype).not.toHaveProperty("constructor", expect.any(Array));
});

it("uses the MySQL editor dialect for a StarRocks catalog", () => {
  const config = sqlConfigForDatabaseCatalog(
    { database_name: "rowside_demo", columns: [] },
    databaseEngine("starrocks"),
  );
  expect(config.dialect).toBe(MySQL);
  expect(config.defaultSchema).toBe("rowside_demo");
});
