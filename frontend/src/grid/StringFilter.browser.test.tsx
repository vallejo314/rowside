import { MantineProvider } from "@mantine/core";
import { expect, it, vi } from "vitest";
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-react";
import type { FetchQueryRows, FetchValueOptions, QueryRowBlock, ResultViewState } from "../api/types";
import { QueryGrid } from "./QueryGrid";
import { viewerTheme } from "./gridSetup";
import "@mantine/core/styles.css";
import "../styles.css";

it("replaces unavailable saved choices without clearing the grid filter", async () => {
  await page.viewport(1280, 800);
  const initial: ResultViewState = { sorts: [], filters: { status: { kind: "values", values: ["missing"] } } };
  const block: QueryRowBlock = {
    columns: [{ name: "status", data_type: "VARCHAR" }],
    rows: [],
    start_row: 0,
    end_of_result: true,
  };
  const values = vi.fn<FetchValueOptions>(async () => ({ kind: "values", values: ["A", "B"] }));
  const rows = vi.fn<FetchQueryRows>(async (request) => {
    const filter = request.filters.status;
    const available = ["A", "B"].filter(
      (value) => !filter || (filter.kind === "values" && filter.values.includes(value)),
    );
    return { ...block, rows: available.map((value) => [value]), start_row: request.start_row };
  });
  const observed = vi.fn<(state: ResultViewState) => void>();
  await render(
    <MantineProvider>
      <main className="viewer viewer--dark">
        <QueryGrid
          resultId="result-a"
          firstBlock={block}
          theme={viewerTheme}
          initialGridState={initial}
          firstBlockState={initial}
          fetchRows={rows}
          fetchValues={values}
          onResultViewStateChange={observed}
        />
      </main>
    </MantineProvider>,
  );
  await page.getByRole("columnheader", { name: /status/ }).click();
  await userEvent.keyboard("{Control>}{Enter}{/Control}");
  await page.getByRole("button", { name: "Choose Values" }).click();
  const choice = page.getByRole("checkbox", { name: '"A"', exact: true });
  await expect.element(choice).not.toBeChecked();
  await choice.click();
  await expect.poll(() => observed.mock.lastCall?.[0].filters.status).toEqual({ kind: "values", values: ["A"] });
  await expect.poll(() => rows.mock.lastCall?.[0].filters.status).toEqual({ kind: "values", values: ["A"] });
  expect(values).toHaveBeenCalledExactlyOnceWith({ resultId: "result-a", column: "status" }, expect.any(AbortSignal));

  await page.getByRole("textbox", { name: "Filter Status" }).fill("A");
  await expect
    .poll(() => observed.mock.lastCall?.[0].filters.status)
    .toEqual({
      kind: "text",
      operator: "contains",
      value: "A",
    });
  const condition = page.getByRole("combobox", { name: "status text condition" });
  await condition.click();
  const equals = page.getByRole("option", { name: "Equals", exact: true });
  await expect.element(equals).toBeVisible();
  await userEvent.keyboard("{Escape}");
  await expect.element(condition).toHaveAttribute("aria-expanded", "false");
  await expect.element(equals).not.toBeInTheDocument();
  await expect.element(page.getByRole("textbox", { name: "Filter Status" })).toBeVisible();

  await condition.click();
  await expect.element(equals).toBeVisible();
  await equals.click();
  await expect.element(page.getByRole("textbox", { name: "Filter Status" })).toBeVisible();
  await expect
    .poll(() => observed.mock.lastCall?.[0].filters.status)
    .toEqual({
      kind: "text",
      operator: "equals",
      value: "A",
    });
  await userEvent.keyboard("{Escape}");
  await expect.element(page.getByRole("textbox", { name: "Filter Status" })).not.toBeInTheDocument();
});
