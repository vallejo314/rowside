import { useEffect, useMemo, useState } from "react";
import {
  ActionIcon,
  Button,
  Menu,
  ScrollArea,
  TextInput,
  Tree,
  getTreeExpandedState,
  useTree,
  type RenderTreeNodePayload,
  type TreeNodeData,
} from "@mantine/core";
import type { DatabaseCatalog, DatabaseColumn } from "../api/databaseApi";
import type { DatabaseEngine } from "../database/engines";
import classes from "./DatabaseCatalogPane.module.css";

type NodeKind = "source" | "database" | "schemas" | "schema" | "tables" | "views" | "table" | "view" | "column";
type NodeMeta = { kind: NodeKind; count?: number; detail?: string };
type QueryTarget = { schema: string; relation: string };
type Relation = {
  name: string;
  kind: DatabaseColumn["relation_kind"];
  columns: Array<Pick<DatabaseColumn, "column_name" | "data_type">>;
};
type SchemaGroup = { name: string; relations: Relation[] };
type ExplorerData = {
  nodes: TreeNodeData[];
  meta: Map<string, NodeMeta>;
  queryTargets: Map<string, QueryTarget>;
  defaultExpanded: string[];
  visibleRelations: number;
};
type DatabaseExplorerState = { search: string; expanded: Record<string, boolean>; selected: string[] };

type Props = {
  sourceLabel: string;
  engine: DatabaseEngine;
  catalog: DatabaseCatalog | null;
  error: string | null;
  collapsed?: boolean;
  onToggle?: () => void;
  onRefresh: () => void;
  onUseQuery: (schema: string, relation: string) => void;
  queryDisabled?: boolean;
  initialState?: DatabaseExplorerState | null;
  onStateChange?: (state: DatabaseExplorerState) => void;
};
type TreeContentProps = Pick<
  Props,
  "sourceLabel" | "engine" | "onRefresh" | "onUseQuery" | "queryDisabled" | "initialState" | "onStateChange"
> & {
  catalog: DatabaseCatalog;
  menuOpened: boolean;
  onMenuChange: (opened: boolean) => void;
};

function DatabaseCatalogPane({
  sourceLabel,
  engine,
  catalog,
  error,
  collapsed = false,
  onToggle,
  onRefresh,
  onUseQuery,
  queryDisabled = false,
  initialState,
  onStateChange,
}: Props) {
  const [menuOpened, setMenuOpened] = useState(false);

  return (
    <section className={classes.pane} aria-label="Database Explorer" data-collapsed={collapsed || undefined}>
      <div className={classes.heading}>
        {!collapsed && <h2>Database</h2>}
        {onToggle && (
          <ActionIcon
            variant="subtle"
            size="sm"
            aria-label={collapsed ? "Expand Database Pane" : "Collapse Database Pane"}
            title={collapsed ? "Expand Database Pane" : "Collapse Database Pane"}
            aria-controls="database-tree-content"
            aria-expanded={!collapsed}
            onClick={() => {
              setMenuOpened(false);
              onToggle();
            }}
          >
            <_PaneChevron collapsed={collapsed} />
          </ActionIcon>
        )}
      </div>
      <div id="database-tree-content" className={classes.content} hidden={collapsed}>
        {catalog ? (
          <DatabaseTreeContent
            sourceLabel={sourceLabel}
            engine={engine}
            catalog={catalog}
            menuOpened={menuOpened}
            onMenuChange={setMenuOpened}
            onRefresh={onRefresh}
            onUseQuery={onUseQuery}
            queryDisabled={queryDisabled}
            initialState={initialState}
            onStateChange={onStateChange}
          />
        ) : (
          <div className={classes.status}>
            {error ? (
              <>
                <p role="alert">{error}</p>
                <Button size="xs" variant="light" onClick={onRefresh}>
                  Retry Schema
                </Button>
              </>
            ) : (
              <p role="status">Loading schema…</p>
            )}
          </div>
        )}
      </div>
    </section>
  );
}

function DatabaseTreeContent({
  sourceLabel,
  engine,
  catalog,
  menuOpened,
  onMenuChange,
  onRefresh,
  onUseQuery,
  queryDisabled,
  initialState,
  onStateChange,
}: TreeContentProps) {
  const [search, setSearch] = useState(initialState?.search ?? "");
  const [contextTarget, setContextTarget] = useState<QueryTarget | null>(null);
  const data = useMemo(() => _buildTree(catalog, sourceLabel, search, engine), [catalog, sourceLabel, search, engine]);
  const tree = useTree({
    initialExpandedState: initialState?.expanded ?? getTreeExpandedState(data.nodes, data.defaultExpanded),
    initialSelectedState: initialState?.selected,
  });
  useEffect(() => {
    onStateChange?.({ search, expanded: tree.expandedState, selected: tree.selectedState });
  }, [search, tree.expandedState, tree.selectedState, onStateChange]);
  const selectedTarget = data.queryTargets.get(tree.selectedState[0] ?? "");
  const selectContextTarget = (eventTarget: EventTarget | null) => {
    const row = eventTarget instanceof Element ? eventTarget.closest<HTMLElement>('[data-kind="table"]') : null;
    const value = row?.dataset.value;
    const target = value ? data.queryTargets.get(value) : undefined;
    if (!value || !target) {
      setContextTarget(null);
      onMenuChange(false);
      return false;
    }
    tree.select(value);
    setContextTarget(target);
    return true;
  };

  return (
    <>
      <div className={classes.toolbar}>
        <ActionIcon
          variant="subtle"
          size="sm"
          aria-label="Refresh Schema"
          title="Refresh Schema"
          onClick={() => {
            onMenuChange(false);
            onRefresh();
          }}
        >
          <_ToolbarIcon kind="refresh" />
        </ActionIcon>
        <ActionIcon
          variant="subtle"
          size="sm"
          aria-label="Collapse All"
          title="Collapse All"
          onClick={() => tree.collapseAllNodes()}
        >
          <_ToolbarIcon kind="collapse" />
        </ActionIcon>
        <ActionIcon
          variant="subtle"
          size="sm"
          aria-label="Expand All"
          title="Expand All"
          onClick={() => tree.expandAllNodes()}
        >
          <_ToolbarIcon kind="expand" />
        </ActionIcon>
        <Button
          size="compact-xs"
          variant="light"
          disabled={!selectedTarget || queryDisabled}
          onClick={() => !queryDisabled && selectedTarget && onUseQuery(selectedTarget.schema, selectedTarget.relation)}
        >
          Use Query
        </Button>
      </div>
      <div className={classes.search}>
        <TextInput
          aria-label="Search Database"
          placeholder="Search tables or columns"
          value={search}
          onChange={(event) => {
            const next = event.currentTarget.value;
            const nextData = _buildTree(catalog, sourceLabel, next, engine);
            setContextTarget(null);
            onMenuChange(false);
            tree.clearSelected();
            tree.setExpandedState(getTreeExpandedState(nextData.nodes, next.trim() ? "*" : nextData.defaultExpanded));
            setSearch(next);
          }}
        />
      </div>
      {catalog.columns.length === 0 && <p className={classes.empty}>No readable tables or views were found.</p>}
      {catalog.columns.length > 0 && data.visibleRelations === 0 && (
        <p className={classes.empty}>No matching tables or views.</p>
      )}
      <ScrollArea.Autosize className={classes.scroll} type="auto" offsetScrollbars>
        <Menu shadow="md" width="10rem" withinPortal opened={menuOpened} onChange={onMenuChange}>
          <Menu.ContextMenu>
            <div
              onContextMenuCapture={(event) => {
                if (!selectContextTarget(event.target)) event.stopPropagation();
              }}
              onTouchStartCapture={(event) => {
                if (!selectContextTarget(event.target)) event.stopPropagation();
              }}
            >
              <Tree
                data={data.nodes}
                tree={tree}
                levelOffset="sm"
                selectOnClick
                allowRangeSelection={false}
                withLines
                onKeyDown={(event) => {
                  if (event.key !== "Enter") return;
                  const item =
                    event.target instanceof HTMLElement ? event.target.closest<HTMLElement>('[role="treeitem"]') : null;
                  const value = item?.dataset.value;
                  if (value && data.queryTargets.has(value)) {
                    event.preventDefault();
                    tree.select(value);
                  }
                }}
                renderNode={(payload) => _renderNode(payload, data.meta)}
              />
            </div>
          </Menu.ContextMenu>
          <Menu.Dropdown>
            <Menu.Item
              disabled={queryDisabled}
              onClick={() =>
                !queryDisabled && contextTarget && onUseQuery(contextTarget.schema, contextTarget.relation)
              }
            >
              Query...
            </Menu.Item>
          </Menu.Dropdown>
        </Menu>
      </ScrollArea.Autosize>
    </>
  );
}

function _PaneChevron({ collapsed }: { collapsed: boolean }) {
  return (
    <svg viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path
        d={collapsed ? "M3 3l5 5-5 5M8 3l5 5-5 5" : "M13 3L8 8l5 5M8 3L3 8l5 5"}
        stroke="currentColor"
        strokeWidth="1.5"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

function _buildTree(
  catalog: DatabaseCatalog,
  sourceLabel: string,
  search: string,
  engine: DatabaseEngine,
): ExplorerData {
  const meta = new Map<string, NodeMeta>();
  const queryTargets = new Map<string, QueryTarget>();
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
    return engine.catalogGrouping === "database"
      ? folders
      : [add(["schema", group.name], group.name, "schema", folders, { count: relations.length })];
  });

  const databaseChildren =
    engine.catalogGrouping === "database"
      ? schemas
      : [add(["schemas"], "Schemas", "schemas", schemas, { count: schemas.length })];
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

function _renderNode(
  { node, expanded, hasChildren, elementProps }: RenderTreeNodePayload,
  meta: Map<string, NodeMeta>,
) {
  const info = meta.get(node.value);
  if (!info) return null;
  return (
    <div
      {...elementProps}
      className={`${elementProps.className} ${classes.node}`}
      data-kind={info.kind}
      title={typeof node.label === "string" ? `${node.label}${info.detail ? ` · ${info.detail}` : ""}` : undefined}
    >
      <span className={classes.chevron} aria-hidden="true">
        {hasChildren ? (expanded ? "▾" : "▸") : ""}
      </span>
      <_NodeIcon kind={info.kind} />
      <span className={classes.label}>{node.label}</span>
      {info.count !== undefined && <span className={classes.count}>{info.count}</span>}
      {info.detail && <span className={classes.detail}>{info.detail}</span>}
    </div>
  );
}

function _NodeIcon({ kind }: { kind: NodeKind }) {
  if (kind === "source" || kind === "database")
    return (
      <svg className={classes.icon} viewBox="0 0 16 16" fill="none" aria-hidden="true">
        <ellipse cx="8" cy="3.5" rx="5.5" ry="2" stroke="currentColor" />
        <path
          d="M2.5 3.5v8c0 1.1 2.5 2 5.5 2s5.5-.9 5.5-2v-8M2.5 7.5c0 1.1 2.5 2 5.5 2s5.5-.9 5.5-2"
          stroke="currentColor"
        />
      </svg>
    );
  if (kind === "schemas" || kind === "schema" || kind === "tables" || kind === "views")
    return (
      <svg className={classes.icon} viewBox="0 0 16 16" fill="none" aria-hidden="true">
        <path d="M1.5 3.5h5l1.5 2h6.5v8h-13z" fill="currentColor" />
      </svg>
    );
  if (kind === "view")
    return (
      <svg className={classes.icon} viewBox="0 0 16 16" fill="none" aria-hidden="true">
        <path d="M1 8s2.5-4 7-4 7 4 7 4-2.5 4-7 4-7-4-7-4Z" stroke="currentColor" />
        <circle cx="8" cy="8" r="2" stroke="currentColor" />
      </svg>
    );
  if (kind === "table")
    return (
      <svg className={classes.icon} viewBox="0 0 16 16" fill="none" aria-hidden="true">
        <rect x="1.5" y="2" width="13" height="12" rx="1" stroke="currentColor" />
        <path d="M1.5 6h13M6 6v8" stroke="currentColor" />
      </svg>
    );
  return (
    <svg className={classes.icon} viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path d="M4 2.5h8v11H4zM6.5 2.5v11" stroke="currentColor" />
    </svg>
  );
}

function _ToolbarIcon({ kind }: { kind: "refresh" | "collapse" | "expand" }) {
  if (kind === "refresh")
    return (
      <svg viewBox="0 0 16 16" fill="none" aria-hidden="true">
        <path d="M13 5.5A5.5 5.5 0 1 0 13.5 9M13 2.5v3.5H9.5" stroke="currentColor" strokeWidth="1.5" />
      </svg>
    );
  return (
    <svg viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path d="M2 4h12M2 12h12M5 8h6" stroke="currentColor" strokeWidth="1.5" />
      <path d={kind === "expand" ? "m6 6 2 2 2-2" : "m6 10 2-2 2 2"} stroke="currentColor" strokeWidth="1.5" />
    </svg>
  );
}

export { type DatabaseExplorerState, DatabaseCatalogPane };
