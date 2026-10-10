import type { GridApi, IGetRowsParams, SortModelItem } from "ag-grid-community";
import { describe, expect, it } from "vitest";
import { createExampleDatasource, loadExampleValues, type OrderRow } from "./exampleDatasource";

type RowBlock = { rows: OrderRow[]; lastRow: number | undefined };
type RowRequest = Pick<IGetRowsParams<OrderRow>, "startRow" | "endRow" | "sortModel" | "filterModel">;

describe("example datasource", () => {
  it("sorts the full result before returning the first block", () => {
    const rows = Array.from({ length: 75 }, (_, index) => _row(index + 1, "active"));
    const result = _requestRows(rows, {
      startRow: 0,
      endRow: 50,
      sortModel: [{ colId: "amount", sort: "desc" }],
      filterModel: {},
    });

    expect(result.rows).toHaveLength(50);
    expect(result.rows[0]?.id).toBe(75);
    expect(result.rows[49]?.id).toBe(26);
    expect(result.lastRow).toBe(75);
  });

  it("keeps ties stable and nulls last across adjacent blocks", () => {
    const rows = [
      _row(1, null),
      _row(2, "A"),
      _row(3, "B"),
      _row(4, "A"),
      _row(5, "B"),
      _row(6, null),
    ];
    const sortModel: SortModelItem[] = [{ colId: "status", sort: "asc" }];
    const ids = [0, 2, 4].flatMap((startRow) =>
      _requestRows(rows, { startRow, endRow: startRow + 2, sortModel, filterModel: {} }).rows.map((row) => row.id),
    );

    expect(ids).toEqual([2, 4, 3, 5, 1, 6]);
  });

  it("filters the full result before slicing a block", () => {
    const rows = Array.from({ length: 75 }, (_, index) =>
      _row(index + 1, index === 74 ? "rare" : "other"),
    );
    const result = _requestRows(rows, {
      startRow: 0,
      endRow: 50,
      sortModel: [],
      filterModel: { status: { kind: "values", values: ["rare"] } },
    });

    expect(result.rows.map((row) => row.id)).toEqual([75]);
    expect(result.lastRow).toBe(1);
  });

  it("combines value and case-insensitive text filters", () => {
    const rows = [
      _row(1, "active", "1", "Invoice one"),
      _row(2, "active", "2", "Shipping"),
      _row(3, "pending", "3", "invoice two"),
    ];
    const result = _requestRows(rows, {
      startRow: 0,
      endRow: 50,
      sortModel: [],
      filterModel: {
        status: { kind: "values", values: ["active"] },
        note: { kind: "text", operator: "contains", value: "INVOICE" },
      },
    });

    expect(result.rows.map((row) => row.id)).toEqual([1]);
    expect(result.lastRow).toBe(1);
  });

  it("lists all low-cardinality values even when there are many rows", async () => {
    const rows = Array.from({ length: 75 }, (_, index) =>
      _row(index + 1, index === 0 ? null : index % 2 === 0 ? "active" : "pending", String(index), `Note ${index}`),
    );

    expect(await loadExampleValues(rows, "status")).toEqual({
      kind: "values",
      values: ["active", "pending", null],
    });
    expect(await loadExampleValues(rows, "note")).toEqual({ kind: "too_many" });
  });
});

/** Request a block through the AG Grid datasource callback contract. */
function _requestRows(rows: OrderRow[], request: RowRequest): RowBlock {
  let result: RowBlock | undefined;
  const params: IGetRowsParams<OrderRow> = {
    ...request,
    api: {} as GridApi<OrderRow>,
    context: {},
    successCallback(block: OrderRow[], lastRow?: number) {
      result = { rows: block, lastRow };
    },
    failCallback() {
      throw new Error("Example datasource rejected the row request");
    },
  };
  createExampleDatasource(rows).getRows(params);
  if (!result) {
    throw new Error("Example datasource did not answer the row request");
  }
  return result;
}

function _row(id: number, status: string | null, amount = String(id), note = `Order ${id}`): OrderRow {
  return { id, status, amount, createdAt: "2026-09-29 12:30", note };
}
