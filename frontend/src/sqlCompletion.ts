import type { SQLConfig } from "@codemirror/lang-sql";
import type { ResultSchema } from "./apiMetadata";

/** Expose the example file's columns under the editor's data table. */
export function sqlConfigForSchema(schema: ResultSchema): SQLConfig {
  return {
    schema: {
      data: schema.columns.map(({ name, data_type }) => ({ label: name, type: "property", detail: data_type })),
    },
    defaultTable: "data",
  };
}
