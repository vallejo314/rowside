import { type SQLConfig, type SQLNamespace } from "@codemirror/lang-sql";
import { type ResultSchema } from "../api/contracts";
import type { DatabaseCatalog } from "../api/databaseApi";
import type { DatabaseEngine } from "../database/engines";

/** Expose the selected dataset's columns under the editor's data table. */
function sqlConfigForSchema(schema: ResultSchema): SQLConfig {
  return {
    schema: {
      data: schema.columns.map(({ name, data_type }) => ({ label: name, type: "property", detail: data_type })),
    },
    defaultTable: "data",
  };
}

function sqlConfigForDatabaseCatalog(catalog: DatabaseCatalog, engine: DatabaseEngine): SQLConfig {
  const schemas: Record<string, Record<string, SQLNamespace>> = Object.create(null);
  for (const column of catalog.columns) {
    const relations = (schemas[column.schema_name] ??= Object.create(null));
    const fields = (relations[column.table_name] ??= []) as Array<{ label: string; type: string; detail: string }>;
    fields.push({ label: column.column_name, type: "property", detail: column.data_type });
  }
  return {
    dialect: engine.editorDialect,
    schema: schemas,
    defaultSchema: engine.defaultSchema(catalog),
  };
}

export { sqlConfigForSchema, sqlConfigForDatabaseCatalog };
