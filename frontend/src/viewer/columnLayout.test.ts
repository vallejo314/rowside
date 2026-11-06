import { describe, expect, it } from "vitest";
import type { ColumnLayout } from "./contracts";
import { reconcileColumnLayout } from "./columnLayout";

const saved: ColumnLayout[] = [
  { column: "name", data_type: "VARCHAR", width: 240, flex: null, hidden: false, pinned: "left" },
  { column: "id", data_type: "INTEGER", width: 180, flex: 2, hidden: true, pinned: null },
];

describe("saved column layout", () => {
  it("preserves compatible settings and saved order when the result order changes", () => {
    const restored = reconcileColumnLayout(saved, {
      columns: [
        { name: "id", data_type: "INTEGER" },
        { name: "name", data_type: "VARCHAR" },
      ],
    });

    expect(restored).toEqual(saved);
    restored[0].width = 320;
    restored[1].hidden = false;
    expect(saved[0].width).toBe(240);
    expect(saved[1].hidden).toBe(true);
  });

  it("drops missing columns and resets changed types while appending result columns in order", () => {
    expect(
      reconcileColumnLayout([...saved, { ...saved[0], column: "removed" }], {
        columns: [
          { name: "amount", data_type: "DECIMAL(12,2)" },
          { name: "id", data_type: "BIGINT" },
          { name: "name", data_type: "VARCHAR" },
        ],
      }),
    ).toEqual([
      saved[0],
      { column: "amount", data_type: "DECIMAL(12,2)", width: 120, flex: 1, hidden: false, pinned: null },
      { column: "id", data_type: "BIGINT", width: 120, flex: 1, hidden: false, pinned: null },
    ]);
  });

  it("returns an empty layout when the result has no columns", () => {
    expect(reconcileColumnLayout(saved, { columns: [] })).toEqual([]);
  });
});
