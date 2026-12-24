/** Column-layout reconciliation preserving user widths, visibility, and pinning across schema changes. */

import type { ResultSchema } from "../api/types";
import type { ColumnLayout } from "./types";

/**
 * Keep saved order and settings for columns whose names and types still match.
 * Append new or type-changed columns in result order with flexible widths.
 * Clone retained entries so edits do not change the saved layout.
 */
function reconcileColumnLayout(layout: readonly ColumnLayout[], schema: ResultSchema): ColumnLayout[] {
  const types = new Map(schema.columns.map((column) => [column.name, column.data_type]));
  const retained = layout.filter((column) => types.get(column.column) === column.data_type);
  const known = new Set(retained.map((column) => column.column));
  return [
    ...structuredClone(retained),
    ...schema.columns
      .filter((column) => !known.has(column.name))
      .map((column) => ({
        column: column.name,
        data_type: column.data_type,
        width: 120,
        flex: 1,
        hidden: false,
        pinned: null,
      })),
  ];
}

export { reconcileColumnLayout };
