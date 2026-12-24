/**
 * AG Grid module registration and Quartz theme bound to Rowside CSS variables.
 *
 * Importing this module registers the required AG Grid and LibreGrid modules
 * globally via `ModuleRegistry.registerModules`.
 */

import { CellSelectionModule } from "@libregrid/cell-selection";
import { ClipboardModule } from "@libregrid/clipboard";
import {
  ColumnApiModule,
  ClientSideRowModelModule,
  CustomFilterModule,
  InfiniteRowModelModule,
  GridStateModule,
  ModuleRegistry,
  RowApiModule,
  ScrollApiModule,
  themeQuartz,
} from "ag-grid-community";

ModuleRegistry.registerModules([
  ClientSideRowModelModule,
  InfiniteRowModelModule,
  GridStateModule,
  CustomFilterModule,
  ColumnApiModule,
  RowApiModule,
  ScrollApiModule,
  CellSelectionModule,
  ClipboardModule,
]);

const viewerTheme = themeQuartz.withParams({
  backgroundColor: "var(--viewer-surface)",
  foregroundColor: "var(--viewer-text)",
  borderColor: "var(--viewer-border)",
  browserColorScheme: "var(--viewer-color-scheme)",
  fontFamily: "var(--viewer-font-family)",
  fontSize: "var(--viewer-font-size)",
  spacing: "var(--viewer-space)",
});

export { viewerTheme };
