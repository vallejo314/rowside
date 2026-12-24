/**
 * Collapsible database catalog explorer pane.
 *
 * Displays searchable schemas, tables, views, and columns with toolbar
 * controls, a table `Query...` context menu, and `Use Query` starter SQL
 * insertion.
 */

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
} from "@mantine/core";
import type { DatabaseCatalog, DatabaseExplorerState, DatabaseQueryTarget } from "../database/types";
import type { DatabaseEngine } from "../database/engines";
import { buildDatabaseTree, type NodeKind, type NodeMeta } from "./databaseTree";
import classes from "./DatabaseCatalogPane.module.css";

type Props = {
  sourceLabel: string;
  engine: DatabaseEngine;
  catalog: DatabaseCatalog | null;
  error: string | null;
  collapsed?: boolean;
  onToggle?: () => void;
  onRefresh: () => void;
  onUseQuery: (target: DatabaseQueryTarget) => void;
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

/**
 * Render the database schema explorer pane with loading/error states, search, and query triggers.
 *
 * Restores tree search, expanded, and selected state from `initialState` and
 * reports updates via `onStateChange`.
 */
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
    <section
      className={`${classes.pane} viewer__touch-controls`}
      aria-label="Database Explorer"
      data-collapsed={collapsed || undefined}
    >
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

/** Coordinate search, selection and query actions for the catalog tree. */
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
  const [contextTarget, setContextTarget] = useState<DatabaseQueryTarget | null>(null);
  const data = useMemo(
    () => buildDatabaseTree({ catalog, sourceLabel, search, grouping: engine.catalogGrouping }),
    [catalog, sourceLabel, search, engine],
  );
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
          onClick={() => !queryDisabled && selectedTarget && onUseQuery(selectedTarget)}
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
            const nextData = buildDatabaseTree({
              catalog,
              sourceLabel,
              search: next,
              grouping: engine.catalogGrouping,
            });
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
              className={classes.queryAction}
              disabled={queryDisabled}
              onClick={() => !queryDisabled && contextTarget && onUseQuery(contextTarget)}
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

export { DatabaseCatalogPane };
