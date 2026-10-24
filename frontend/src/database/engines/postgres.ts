import { PostgreSQL } from "@codemirror/lang-sql";
import type { DatabaseEngine } from "./types";

const postgresEngine: DatabaseEngine = {
  kind: "postgres",
  readerTitle: "PostgreSQL Reader",
  editorDialect: PostgreSQL,
  catalogGrouping: "schema",
  defaultSchema: (catalog) => (catalog.columns.some((column) => column.schema_name === "demo") ? "demo" : undefined),
  tableQuery: (schema, relation) =>
    `SELECT * FROM ${_quoteIdentifier(schema)}.${_quoteIdentifier(relation)} LIMIT 1000`,
  acceptsSavedView: (definition) =>
    definition.source.kind === "database" &&
    (definition.version === 2 || (definition.version === 3 && definition.source.engine === "postgres")),
};

function _quoteIdentifier(identifier: string): string {
  return `"${identifier.replaceAll('"', '""')}"`;
}

export { postgresEngine };
