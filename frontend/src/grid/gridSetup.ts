import { CellSelectionModule } from "@libregrid/cell-selection";
import { ClipboardModule } from "@libregrid/clipboard";
import {
  ColumnApiModule,
  ClientSideRowModelModule,
  CustomFilterModule,
  InfiniteRowModelModule,
  ModuleRegistry,
  RowApiModule,
  themeQuartz,
} from "ag-grid-community";

ModuleRegistry.registerModules([
  ClientSideRowModelModule,
  InfiniteRowModelModule,
  CustomFilterModule,
  ColumnApiModule,
  RowApiModule,
  CellSelectionModule,
  ClipboardModule,
]);

export const viewerTheme = themeQuartz.withParams({
  backgroundColor: "var(--viewer-surface)",
  foregroundColor: "var(--viewer-text)",
  borderColor: "var(--viewer-border)",
  browserColorScheme: "var(--viewer-color-scheme)",
  fontFamily: "var(--viewer-font-family)",
  fontSize: "var(--viewer-font-size)",
  spacing: "var(--viewer-space)",
});
