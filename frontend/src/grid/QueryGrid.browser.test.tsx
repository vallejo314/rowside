import { useState } from "react";
import { MantineProvider } from "@mantine/core";
import { expect, it } from "vitest";
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-react";
import type { QueryRowBlock } from "../api/contracts";
import type { ColumnLayout } from "../viewer/contracts";
import { viewerTheme } from "./gridSetup";
import { QueryGrid } from "./QueryGrid";
import "@mantine/core/styles.css";
import "../styles.css";

const block: QueryRowBlock = {
  columns: Array.from({ length: 12 }, (_, index) => ({ name: `column_${index}`, data_type: "BIGINT" })),
  rows: [Array.from({ length: 12 }, (_, index) => index)],
  start_row: 0,
  end_of_result: true,
};
const fetchRows = async () => block;
const observedWidths: number[] = [];
const observedFlex: Array<number | null> = [];

function ResizeHarness() {
  const [layout, setLayout] = useState<ColumnLayout[]>([]);
  return (
    <MantineProvider>
      <main className="viewer viewer--dark">
        <QueryGrid
          resultId="wide-result"
          firstBlock={block}
          theme={viewerTheme}
          fetchRows={fetchRows}
          columnLayout={layout}
          onColumnLayoutChange={(next) => {
            observedWidths.push(next[0].width);
            observedFlex.push(next[0].flex);
            setLayout((current) => (JSON.stringify(current) === JSON.stringify(next) ? current : next));
          }}
        />
      </main>
    </MantineProvider>
  );
}

it("keeps a header width after a user drag updates the saved layout", async () => {
  observedWidths.length = 0;
  observedFlex.length = 0;
  await page.viewport(1280, 800);
  await render(<ResizeHarness />);
  await expect.element(page.getByRole("columnheader", { name: "column_0" })).toBeVisible();
  const headers = document.querySelectorAll<HTMLElement>(".ag-header-cell");
  const handle = headers[0].querySelector<HTMLElement>(".ag-header-cell-resize");
  if (!handle || !headers[1]) throw new Error("Missing column resize handle");
  const initialWidth = headers[0].getBoundingClientRect().width;

  await userEvent.dragAndDrop(handle, headers[1]);

  expect(Math.max(...observedWidths)).toBeGreaterThan(initialWidth + 20);
  await expect
    .poll(() => document.querySelector<HTMLElement>(".ag-header-cell")!.getBoundingClientRect().width)
    .toBeGreaterThan(initialWidth + 20);
  expect(observedFlex.at(-1)).toBeNull();
});
