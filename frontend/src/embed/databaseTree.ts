/**
 * Catalog tree transformation for `DatabaseCatalogPane`.
 *
 * Groups flat `DatabaseColumn` metadata into Mantine `TreeNodeData` nodes,
 * node metadata, query targets, and default expanded paths.
 */

import type { TreeNodeData } from "@mantine/core";
import type { DatabaseCatalog, DatabaseColumn, DatabaseQueryTarget } from "../database/types";
import type { DatabaseEngine } from "../database/engines";

type NodeKind = "source" | "database" | "schemas" | "schema" | "tables" | "views" | "table" | "view" | "column";
type NodeMeta = { kind: NodeKind; count?: number; detail?: string };
type Relation = {
  name: string;
  kind: DatabaseColumn["relation_kind"];
  columns: Array<Pick<DatabaseColumn, "column_name" | "data_type">>;
};
type SchemaGroup = { name: string; relations: Relation[] };
type ExplorerData = {
  nodes: TreeNodeData[];
  meta: Map<string, NodeMeta>;
  queryTargets: Map<string, DatabaseQueryTarget>;
  defaultExpanded: string[];
  visibleRelations: number;
};

type DatabaseTreeOptions = {
  catalog: DatabaseCatalog;
  sourceLabel: string;
  search: string;
  grouping: DatabaseEngine["catalogGrouping"];
};

/**
 * Build filtered Mantine tree nodes, metadata, query targets, and default expanded keys from `catalog`.
 *
 * Preserves server column ordering and filters relations case-insensitively by
 * schema, relation, or column name. Maps both relation and column nodes to
 * `queryTargets`, grouping under `Schemas` (`"schema"`) or directly under the
 * database (`"database"`).
 */
function buildDatabaseTree({ catalog, sourceLabel, search, grouping }: DatabaseTreeOptions): ExplorerData {
  const meta = new Map<string, NodeMeta>();
  const queryTargets = new Map<string, DatabaseQueryTarget>();
  const defaultExpanded: string[] = [];
  const term = search.trim().toLocaleLowerCase();
  const grouped = _groupCatalog(catalog);
  let visibleRelations = 0;

  const add = (
    parts: string[],
    label: string,
    kind: NodeKind,
    children: TreeNodeData[] = [],
    extras: Omit<NodeMeta, "kind"> = {},
  ) => {
    const value = JSON.stringify(parts);
    meta.set(value, { kind, ...extras });
    if (kind === "source" || kind === "database" || kind === "schemas" || kind === "schema")
      defaultExpanded.push(value);
    return { value, label, children };
  };

  const schemas = grouped.flatMap((group) => {
    const relations = group.relations.filter(
      (relation) =>
        !term ||
        group.name.toLocaleLowerCase().includes(term) ||
        relation.name.toLocaleLowerCase().includes(term) ||
        relation.columns.some((column) => column.column_name.toLocaleLowerCase().includes(term)),
    );
    if (relations.length === 0) return [];
    visibleRelations += relations.length;
    const folders = (["table", "view"] as const).map((kind) => {
      const items = relations
        .filter((relation) => relation.kind === kind)
        .map((relation) => {
          const target = { schema: group.name, relation: relation.name };
          const columns = relation.columns.map((column) => {
            const item = add(
              ["column", group.name, relation.name, column.column_name],
              column.column_name,
              "column",
              [],
              { detail: column.data_type },
            );
            queryTargets.set(item.value, target);
            return item;
          });
          const item = add(["relation", group.name, relation.name], relation.name, kind, columns, {
            count: columns.length,
          });
          queryTargets.set(item.value, target);
          return item;
        });
      return add(
        ["category", group.name, kind],
        kind === "table" ? "Tables" : "Views",
        kind === "table" ? "tables" : "views",
        items,
        {
          count: items.length,
        },
      );
    });
    return grouping === "database"
      ? folders
      : [add(["schema", group.name], group.name, "schema", folders, { count: relations.length })];
  });

  const databaseChildren =
    grouping === "database" ? schemas : [add(["schemas"], "Schemas", "schemas", schemas, { count: schemas.length })];
  const databaseName = catalog.database_name || "Connected Database";
  const database = add(["database", databaseName], databaseName, "database", databaseChildren);
  const source = add(["source"], sourceLabel, "source", [database]);
  return { nodes: [source], meta, queryTargets, defaultExpanded, visibleRelations };
}

function _groupCatalog(catalog: DatabaseCatalog): SchemaGroup[] {
  const groups = new Map<string, Map<string, Relation>>();
  for (const column of catalog.columns) {
    const relations = groups.get(column.schema_name) ?? new Map<string, Relation>();
    const relation = relations.get(column.table_name) ?? {
      name: column.table_name,
      kind: column.relation_kind,
      columns: [],
    };
    relation.columns.push({ column_name: column.column_name, data_type: column.data_type });
    relations.set(column.table_name, relation);
    groups.set(column.schema_name, relations);
  }
  return [...groups].map(([name, relations]) => ({ name, relations: [...relations.values()] }));
}

export { buildDatabaseTree, type NodeKind, type NodeMeta };
