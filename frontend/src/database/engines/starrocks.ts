import { MySQL } from "@codemirror/lang-sql";
import type { DatabaseEngine } from "./types";

const starrocksEngine: DatabaseEngine = {
  kind: "starrocks",
  readerTitle: "StarRocks Reader",
  editorDialect: MySQL,
  catalogGrouping: "database",
  defaultSchema: (catalog) => catalog.database_name,
  tableQuery: (database, relation) =>
    `SELECT * FROM ${_quoteIdentifier(database)}.${_quoteIdentifier(relation)} LIMIT 1000`,
  acceptsSavedView: (definition) =>
    definition.source.kind === "database" && definition.version === 3 && definition.source.engine === "starrocks",
};

function _quoteIdentifier(identifier: string): string {
  return `\`${identifier.replaceAll("`", "``")}\``;
}

export { starrocksEngine };
