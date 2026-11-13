import { expect, it } from "vitest";
import type { DatabaseResource } from "../../api/databaseApi";
import type { DatabaseSavedViewDefinition } from "../../api/databaseStateApi";
import { databaseEngine } from ".";

it("keeps each engine's table quoting and saved-view compatibility in its handler", () => {
  const postgres = databaseEngine("postgres");
  const starrocks = databaseEngine("starrocks");
  const legacy: DatabaseSavedViewDefinition = {
    version: 2,
    source: { kind: "database", resource_id: "warehouse" },
    sql: "SELECT 1",
    grid: { sorts: [], filters: {} },
    columns: [],
    result_view: "table",
  };
  const starrocksView: DatabaseSavedViewDefinition = {
    ...legacy,
    version: 3,
    source: { kind: "database", resource_id: "warehouse", engine: "starrocks" },
  };

  expect(postgres.tableQuery('odd"schema', 'order"s')).toBe('SELECT * FROM "odd""schema"."order""s" LIMIT 1000');
  expect(starrocks.tableQuery("odd`database", "order`s")).toBe("SELECT * FROM `odd``database`.`order``s` LIMIT 1000");
  expect(postgres.acceptsSavedView(legacy)).toBe(true);
  expect(starrocks.acceptsSavedView(legacy)).toBe(false);
  expect(postgres.acceptsSavedView(starrocksView)).toBe(false);
  expect(starrocks.acceptsSavedView(starrocksView)).toBe(true);
});

it.each(["mysql", "__proto__", "constructor", "toString"])("rejects the unregistered engine %s", (kind) => {
  expect(() => databaseEngine(kind as DatabaseResource["kind"])).toThrow("Unsupported database engine");
});
