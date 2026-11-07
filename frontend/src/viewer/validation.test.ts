import { describe, expect, it } from "vitest";
import type { SavedViewDefinition } from "./contracts";
import { validateDefinition } from "./validation";

const definition: SavedViewDefinition = {
  version: 1,
  source: { file_id: "F1", workbook: null },
  sql: "SELECT * FROM data",
  grid: { sorts: [], filters: {} },
  columns: [],
  result_view: "table",
};

describe("runtime view validation", () => {
  it("accepts the tagged file source returned by the saved-view API", () => {
    expect(() => validateDefinition({ ...definition, source: { ...definition.source, kind: "file" } })).not.toThrow();
  });

  it.each(["database", "other", null])("rejects a non-file source tag: %s", (kind) => {
    expect(() =>
      validateDefinition({ ...definition, source: { ...definition.source, kind } } as unknown as SavedViewDefinition),
    ).toThrow();
  });

  it("accepts bounded workbook state with a null filter choice", () => {
    expect(() =>
      validateDefinition({
        ...definition,
        source: {
          file_id: "F1",
          workbook: {
            sheet_id: "1",
            rectangle: { top: 1, left: 1, bottom: 1_048_576, right: 16_384 },
            has_headers: true,
          },
        },
        grid: {
          sorts: [{ column: "name", direction: "asc" }],
          filters: { name: { kind: "values", values: [null, "a"] } },
        },
        columns: [{ column: "name", data_type: "VARCHAR", width: 40, flex: 0, hidden: true, pinned: "right" }],
      }),
    ).not.toThrow();
  });

  it.each([
    { grid: { sorts: [{ column: "name", direction: "up" }], filters: {} } },
    {
      grid: {
        sorts: Array.from({ length: 11 }, (_, index) => ({ column: `${index}`, direction: "asc" })),
        filters: {},
      },
    },
    {
      grid: {
        sorts: [],
        filters: Object.fromEntries(Array.from({ length: 201 }, (_, index) => [index, { kind: "values", values: [] }])),
      },
    },
    { grid: { sorts: [], filters: { name: { kind: "text", operator: "contains", value: "" } } } },
    { grid: { sorts: [], filters: { name: { kind: "values", values: [5] } } } },
    { grid: { sorts: [], filters: { name: { kind: "values", values: [], unexpected: true } } } },
    {
      columns: Array(201).fill({
        column: "name",
        data_type: "VARCHAR",
        width: 120,
        flex: 1,
        hidden: false,
        pinned: null,
      }),
    },
    { source: { file_id: "F1", workbook: { sheet_id: 1, table_name: "Orders", has_headers: true } } },
    {
      source: {
        file_id: "F1",
        workbook: {
          sheet_id: "1",
          table_name: "Orders",
          rectangle: { top: 1, left: 1, bottom: 2, right: 1 },
          has_headers: true,
        },
      },
    },
    {
      source: {
        file_id: "F1",
        workbook: { sheet_id: "1", rectangle: { top: 3, left: 1, bottom: 2, right: 1 }, has_headers: true },
      },
    },
    { result_view: "other" },
    { unexpected: true },
  ])("rejects malformed external state: %j", (invalid) => {
    expect(() => validateDefinition({ ...definition, ...invalid } as unknown as SavedViewDefinition)).toThrow();
  });
});
