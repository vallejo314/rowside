import { Factory } from "fishery";
import type { SavedView } from "./contracts";

const savedViewFactory = Factory.define<SavedView>(({ sequence }) => ({
  kind: "private",
  id: sequence.toString(16).padStart(32, "0"),
  revision: 1,
  name: "Orders",
  definition: {
    version: 1,
    source: { kind: "file", file_id: "F1", workbook: null },
    sql: "SELECT id FROM data",
    grid: { sorts: [], filters: {} },
    columns: [],
    result_view: "table",
  },
}));

export { savedViewFactory };
