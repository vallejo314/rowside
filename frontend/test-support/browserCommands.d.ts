import type { GridResizeGeometry, GridScrollbarPosition } from "./gridCommands";

declare module "vitest/browser" {
  interface BrowserCommands {
    resizeGridAfterWheel: (selector: string) => Promise<GridResizeGeometry>;
    clickGridScrollbar: (selector: string) => Promise<GridScrollbarPosition>;
  }
}
