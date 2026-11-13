import { MySQL, schemaCompletionSource, sql } from "@codemirror/lang-sql";
import { CompletionContext, type CompletionSource } from "@codemirror/autocomplete";
import { EditorState } from "@uiw/react-codemirror";
import { describe, expect, it } from "vitest";
import { databaseEngine } from "../database/engines";
import { sqlConfigForDatabaseCatalog, sqlConfigForSchema, sqlWithSchemaCompletion } from "./sqlCompletion";
import type { SQLConfig } from "@codemirror/lang-sql";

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
    expect(result?.options).toContainEqual(
      expect.objectContaining({ label: "status", type: "property", detail: "VARCHAR" }),
    );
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
  const schemas = config.schema as Record<string, { children: Record<string, { children: Array<{ label: string }> }> }>;
  expect(Object.hasOwn(schemas, "__proto__")).toBe(true);
  expect(Object.hasOwn(schemas["__proto__"].children, "constructor")).toBe(true);
  expect(schemas["__proto__"].children["constructor"].children[0].label).toBe("toString");
  expect(Object.prototype).not.toHaveProperty("constructor", expect.any(Array));
});

it.each(["postgres", "starrocks"] as const)("inserts literal names in %s completion contexts", async (kind) => {
  const quote = kind === "postgres" ? '"' : "`";
  const names = [
    "ordinary",
    "order",
    "has space",
    "CaseName",
    `has${quote}quote`,
    `${quote}leading`,
    "dot.name",
    "__proto__",
  ];
  const config = sqlConfigForDatabaseCatalog(
    {
      database_name: "example",
      columns: names.map((column_name) => ({
        schema_name: "demo",
        table_name: "records",
        column_name,
        data_type: "text",
        relation_kind: "table" as const,
      })),
    },
    databaseEngine(kind),
  );
  const qualified = `${quote}demo${quote}.${quote}records${quote}.`;
  for (const prefix of [`SELECT ${qualified}`, `SELECT ${qualified}${quote}`, `SELECT ${qualified}${quote}${quote}`]) {
    const pos = prefix.endsWith(quote + quote) ? prefix.length - 1 : prefix.length;
    const results = await _complete(config, prefix, pos);
    for (const name of names) {
      const encoded = quote + name.replaceAll(quote, quote + quote) + quote;
      const result = results.find((result) =>
        result?.options.some(
          (option) => option.type === "property" && (option.label === name || option.label === encoded),
        ),
      );
      const option = result?.options.find(
        (option) => option.type === "property" && (option.label === name || option.label === encoded),
      );
      expect(option, `${kind}: ${prefix} → ${name}`).toBeDefined();
      const insertion = option?.apply ?? option?.label;
      expect(typeof insertion).toBe("string");
      const inserted = prefix.slice(0, result!.from) + insertion + prefix.slice(result!.to ?? pos);
      expect(inserted).toBe(`SELECT ${qualified}${encoded}`);
    }
  }
});

it.each(["postgres", "starrocks"] as const)("keeps dotted namespace names literal for %s", async (kind) => {
  const quote = kind === "postgres" ? '"' : "`";
  const config = sqlConfigForDatabaseCatalog(
    {
      database_name: "schema.name",
      columns: [
        {
          schema_name: "schema.name",
          table_name: "table.name",
          column_name: "field",
          data_type: "text",
          relation_kind: "table",
        },
      ],
    },
    databaseEngine(kind),
  );
  const schemaResults = await _complete(config, `SELECT ${quote}schema.name${quote}.`);
  expect(schemaResults.flatMap((result) => result?.options ?? [])).toContainEqual(
    expect.objectContaining({ label: "table.name", apply: `${quote}table.name${quote}` }),
  );
  const columnResults = await _complete(config, `SELECT ${quote}schema.name${quote}.${quote}table.name${quote}.`);
  expect(columnResults.flatMap((result) => result?.options ?? [])).toContainEqual(
    expect.objectContaining({ label: "field", apply: `${quote}field${quote}` }),
  );
});

it("quotes file columns and retains SQL keywords and table aliases", async () => {
  const config = sqlConfigForSchema({ columns: [{ name: "order", data_type: "BIGINT" }] });
  const results = await _complete(config, "SELECT ");
  expect(results.flatMap((result) => result?.options ?? [])).toContainEqual(
    expect.objectContaining({ label: "order", apply: '"order"' }),
  );
  expect(results.flatMap((result) => result?.options ?? [])).toContainEqual(
    expect.objectContaining({ label: "from", type: "keyword" }),
  );
  const doc = 'SELECT d. FROM "data" AS d';
  const aliasResults = await _complete(config, doc, "SELECT d.".length);
  expect(aliasResults.flatMap((result) => result?.options ?? [])).toContainEqual(
    expect.objectContaining({ label: "order", apply: '"order"' }),
  );
});

async function _complete(config: SQLConfig, doc: string, pos = doc.length) {
  const state = EditorState.create({ doc, extensions: sqlWithSchemaCompletion(config) });
  const context = new CompletionContext(state, pos, true);
  return Promise.all(state.languageDataAt<CompletionSource>("autocomplete", pos).map((source) => source(context)));
}

it("uses the MySQL editor dialect for a StarRocks catalog", () => {
  const config = sqlConfigForDatabaseCatalog(
    { database_name: "rowside_demo", columns: [] },
    databaseEngine("starrocks"),
  );
  expect(config.dialect).toBe(MySQL);
  expect(config.defaultSchema).toBe("rowside_demo");
});
