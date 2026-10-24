import { Factory } from "fishery";
import type { WorkbookDataset } from "./contracts";

const workbookDatasetFactory = Factory.define<WorkbookDataset>(({ sequence }) => ({
  dataset_id: sequence.toString(16).padStart(32, "0"),
  sheet_name: "Orders",
  rectangle: { top: 4, left: 2, bottom: 6, right: 4 },
  columns: [{ name: "id", data_type: "VARCHAR" }],
  row_count: 2,
  warnings: [],
}));

export { workbookDatasetFactory };
