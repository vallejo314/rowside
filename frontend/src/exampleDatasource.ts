import type { IDatasource, SortModelItem } from "ag-grid-community";
import orderBy from "lodash/orderBy";
import type { StringFilterModel, ValueOptionsResult } from "./filterTypes";

export type OrderRow = {
  id: number;
  status: string | null;
  amount: string;
  createdAt: string;
  note: string;
};

const stringColumns = ["status", "note"] as const;
const valueLimit = 25;

/** Serve requested blocks after filtering and sorting the full example result. */
export function createExampleDatasource(rows: OrderRow[]): IDatasource {
  return {
    getRows(params) {
      const filteredRows = _filteredRows(rows, params.filterModel);
      const sortedRows = _sortedRows(filteredRows, params.sortModel);
      params.successCallback(sortedRows.slice(params.startRow, params.endRow), sortedRows.length);
    },
  };
}

/** Return all distinct choices within the cap, or signal that the list is too large. */
export async function loadExampleValues(
  rows: readonly OrderRow[],
  column: (typeof stringColumns)[number],
): Promise<ValueOptionsResult> {
  const distinctValues = new Set<string | null>();
  for (const row of rows) {
    distinctValues.add(row[column]);
    if (distinctValues.size > valueLimit) {
      return { kind: "too_many" };
    }
  }
  return {
    kind: "values",
    values: [...distinctValues].sort((left, right) =>
      left === null ? 1 : right === null ? -1 : left.localeCompare(right),
    ),
  };
}

/** Apply each active string filter before sorting or slicing the example rows. */
function _filteredRows(rows: OrderRow[], filterModel: Record<string, unknown>): OrderRow[] {
  return rows.filter((row) =>
    stringColumns.every((column) => {
      const model = filterModel[column] as StringFilterModel | undefined;
      if (!model) {
        return true;
      }
      const value = row[column];
      if (model.kind === "values") {
        return model.values.includes(value);
      }
      if (value === null) {
        return false;
      }
      const text = value.toLocaleLowerCase();
      const query = model.value.toLocaleLowerCase();
      return model.operator === "equals" ? text === query : text.includes(query);
    }),
  );
}

/** Sort the complete filtered result with nulls last and ID as a tie breaker. */
function _sortedRows(rows: OrderRow[], sortModel: SortModelItem[]): OrderRow[] {
  if (sortModel.length === 0) {
    return rows;
  }

  const iteratees: Array<(row: OrderRow) => string | number> = [];
  const directions: Array<"asc" | "desc"> = [];

  for (const { colId, sort } of sortModel) {
    iteratees.push((row) => (_sortValue(row, colId) === null ? 1 : 0));
    directions.push("asc");
    iteratees.push((row) => _sortValue(row, colId) ?? "");
    directions.push(sort);
  }

  iteratees.push((row) => row.id);
  directions.push("asc");
  return orderBy(rows, iteratees, directions);
}

/** Compare typed values while keeping the fixture's display strings intact. */
function _sortValue(row: OrderRow, colId: string): string | number | null {
  switch (colId) {
    case "id":
      return row.id;
    case "amount":
      return Number(row.amount);
    case "status":
      return row.status;
    case "createdAt":
      return row.createdAt;
    case "note":
      return row.note;
    default:
      return null;
  }
}
