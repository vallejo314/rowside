import { schemaCompletionSource, sql, StandardSQL, type SQLConfig } from "@codemirror/lang-sql";
import type { Completion, CompletionSource } from "@codemirror/autocomplete";
import { type ResultSchema } from "../api/contracts";
import type { DatabaseCatalog } from "../api/databaseApi";
import type { DatabaseEngine } from "../database/engines";

const RAW_IDENTIFIER = Symbol("sqlIdentifier");
type IdentifierCompletion = Completion & { [RAW_IDENTIFIER]: string };
type TableNamespace = { self: IdentifierCompletion; children: IdentifierCompletion[] };
type SchemaNamespace = { self: IdentifierCompletion; children: Record<string, TableNamespace> };

/** Expose the selected dataset's columns under the editor's data table. */
function sqlConfigForSchema(schema: ResultSchema): SQLConfig {
  if (
    !schema ||
    !Array.isArray(schema.columns) ||
    schema.columns.some((column) => !column || typeof column.name !== "string" || typeof column.data_type !== "string")
  ) {
    throw new Error("Invalid SQL schema.");
  }
  return {
    schema: {
      data: {
        self: _identifier("data", "type", '"'),
        children: schema.columns.map(({ name, data_type }) => _identifier(name, "property", '"', data_type)),
      },
    },
    defaultTable: "data",
  };
}

/** Group literal schema and table names using the selected engine's identifier quotes. */
function sqlConfigForDatabaseCatalog(catalog: DatabaseCatalog, engine: DatabaseEngine): SQLConfig {
  const schemas: Record<string, SchemaNamespace> = Object.create(null);
  const quote = engine.editorDialect?.spec.identifierQuotes?.[0] ?? '"';
  for (const column of catalog.columns) {
    const namespace = (schemas[_namespaceKey(column.schema_name)] ??= {
      self: _identifier(column.schema_name, "namespace", quote),
      children: Object.create(null),
    });
    const table = (namespace.children[_namespaceKey(column.table_name)] ??= {
      self: _identifier(column.table_name, "type", quote),
      children: [],
    });
    table.children.push(_identifier(column.column_name, "property", quote, column.data_type));
  }
  return {
    dialect: engine.editorDialect,
    schema: schemas,
    defaultSchema: engine.defaultSchema(catalog),
  };
}

/** Keep CodeMirror's SQL parsing while inserting metadata names as quoted identifiers. */
function sqlWithSchemaCompletion(config: SQLConfig) {
  if (!config.schema) return [sql(config)];
  const dialect = config.dialect ?? StandardSQL;
  const quote = dialect.spec.identifierQuotes?.[0] ?? '"';
  const complete = schemaCompletionSource(config);
  const source: CompletionSource = async (context) => {
    const result = await complete(context);
    if (!result) return null;
    const quoted = context.state.sliceDoc(result.from, result.from + 1) === quote;
    return {
      ...result,
      options: result.options.map((option) => {
        if (!(RAW_IDENTIFIER in option)) return option;
        const identifier = (option as IdentifierCompletion)[RAW_IDENTIFIER];
        const apply = _quoteIdentifier(identifier, quote);
        // CodeMirror replaces apply for quoted input; restore escaping from the original name.
        return { ...option, label: quoted ? apply : identifier, apply };
      }),
    };
  };
  return [sql({ ...config, schema: undefined }), dialect.language.data.of({ autocomplete: source })];
}

function _identifier(label: string, type: string, quote: string, detail?: string): IdentifierCompletion {
  return { label, type, detail, apply: _quoteIdentifier(label, quote), [RAW_IDENTIFIER]: label };
}

function _quoteIdentifier(identifier: string, quote: string): string {
  return quote + identifier.replaceAll(quote, quote + quote) + quote;
}

function _namespaceKey(identifier: string): string {
  return identifier.replaceAll(".", "\\.");
}

export { sqlConfigForSchema, sqlConfigForDatabaseCatalog, sqlWithSchemaCompletion };
