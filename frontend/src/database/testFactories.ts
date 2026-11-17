import { Factory } from "fishery";
import type { DatabaseSavedView } from "./types";

// Legacy definitions intentionally omit the engine from their source metadata.
const legacyDatabaseSavedViewFactory = Factory.define<DatabaseSavedView>(({ sequence }) => ({
  kind: "private",
  id: sequence.toString(16).padStart(32, "0"),
  name: "Orders",
  revision: 1,
  definition: {
    version: 2,
    source: { kind: "database", resource_id: "demo-analytics" },
    sql: "SELECT status FROM demo.orders",
    grid: { sorts: [], filters: {} },
    columns: [],
    result_view: "table",
  },
}));
const databaseSavedViewFactory = legacyDatabaseSavedViewFactory.params({
  definition: { version: 3, source: { engine: "postgres" } },
});

export { databaseSavedViewFactory, legacyDatabaseSavedViewFactory };
