/** Engine-specific dialect, catalog grouping, quoting, and saved-view compatibility contract. */

import type { SQLConfig } from "@codemirror/lang-sql";
import type { DatabaseCatalog, DatabaseResource, DatabaseSavedViewDefinition } from "../types";

type DatabaseEngine = {
  kind: DatabaseResource["kind"];
  readerTitle: string;
  editorDialect: SQLConfig["dialect"];
  catalogGrouping: "database" | "schema";
  defaultSchema: (catalog: DatabaseCatalog) => string | undefined;
  tableQuery: (namespace: string, relation: string) => string;
  acceptsSavedView: (definition: DatabaseSavedViewDefinition) => boolean;
};

export { type DatabaseEngine };
