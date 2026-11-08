import { MantineProvider } from "@mantine/core";
import { expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-react";
import type { FetchJsonPage, ResultViewState } from "../api/contracts";
import { JsonResultView } from "./JsonResultView";
import "@mantine/core/styles.css";
import "../styles.css";

const GRID: ResultViewState = { sorts: [{ column: "id", direction: "asc" }], filters: {} };

it.each([1280, 360])(
  "restores evicted JSON pages with exact digits and stable line numbers at %s pixels",
  async (width) => {
    await page.viewport(width, 800);
    const records = Array.from(
      { length: 250 },
      (_, index) => `{\n    "id": ${9007199254740993n + BigInt(index)},\n    "row": ${index + 1}\n}`,
    );
    const fetchJson = vi.fn<FetchJsonPage>(async (request) => ({
      start_row: request.start_row,
      records: records.slice(request.start_row, request.end_row),
      end_of_result: request.end_row >= records.length,
    }));
    await render(
      <MantineProvider>
        <main className="viewer viewer--dark">
          <JsonResultView resultId="json-result" gridState={GRID} visible fetchJson={fetchJson} />
        </main>
      </MantineProvider>,
    );
    await expect.poll(() => document.querySelector(".viewer__json-header")?.textContent).toContain("25 objects loaded");
    const scroller = document.querySelector<HTMLElement>(".viewer__json-scroll")!;
    expect(scroller).not.toBeNull();
    await expect.poll(() => scroller.scrollHeight).toBeGreaterThan(scroller.clientHeight);
    for (let next = 25; next < records.length; next += 25) {
      const height = scroller.scrollHeight;
      scroller.scrollTop = height;
      await expect.poll(() => fetchJson.mock.calls.some(([request]) => request.start_row === next)).toBe(true);
      await expect.poll(() => scroller.scrollHeight).toBeGreaterThan(height);
    }
    await expect.poll(() => document.querySelector(".viewer__json-header")?.textContent).toBe("250 objects");
    scroller.scrollTop = scroller.scrollHeight;
    await expect
      .poll(() =>
        [...document.querySelectorAll(".viewer__json-line-number")].some((line) => line.textContent === "1002"),
      )
      .toBe(true);
    scroller.scrollTop = 0;
    await expect
      .poll(() => fetchJson.mock.calls.filter(([request]) => request.start_row === 0).length)
      .toBeGreaterThan(1);
    await expect
      .poll(() =>
        [...document.querySelectorAll(".viewer__json-line-text")].some((line) =>
          line.textContent?.includes("9007199254740993"),
        ),
      )
      .toBe(true);
    expect(document.querySelector(".viewer__json-record .viewer__json-line-number")?.textContent).toBe("2");
    expect(
      fetchJson.mock.calls.every(([request]) => JSON.stringify(request.sorts) === JSON.stringify(GRID.sorts)),
    ).toBe(true);
    expect(document.querySelector('[role="alert"]')).toBeNull();
  },
);
