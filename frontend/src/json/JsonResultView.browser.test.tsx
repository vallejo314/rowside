import { MantineProvider } from "@mantine/core";
import { expect, it, vi } from "vitest";
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-react";
import type { FetchJsonPage, ResultViewState } from "../api/types";
import { JsonResultView } from "./JsonResultView";
import type { JsonPosition } from "../viewer/types";
import "@mantine/core/styles.css";
import "../styles.css";

const GRID: ResultViewState = { sorts: [{ column: "id", direction: "asc" }], filters: {} };

it("keeps focus on a control chosen while the restart loads", async () => {
  await page.viewport(800, 650);
  const records = _records(100);
  let restart!: () => void;
  const pending = new Promise<void>((resolve) => {
    restart = resolve;
  });
  const fetchJson: FetchJsonPage = async ({ start_row, end_row }) => {
    if (start_row === 0) await pending;
    return { start_row, records: records.slice(start_row, end_row), end_of_result: end_row >= records.length };
  };
  await render(
    <MantineProvider>
      <main className="viewer viewer--dark">
        <button>Other Control</button>
        <JsonResultView
          resultId="restart"
          gridState={GRID}
          visible
          fetchJson={fetchJson}
          initialPosition={{ row: 54, offset: 0.4 }}
        />
      </main>
    </MantineProvider>,
  );
  await page.getByRole("button", { name: "Start From Beginning" }).click();
  await expect.element(page.getByRole("region", { name: "SQL result as JSON" })).toHaveFocus();
  const other = page.getByRole("button", { name: "Other Control" });
  await other.click();
  await expect.element(other).toHaveFocus();
  restart();
  await expect.element(page.getByLabelText("JSON result", { exact: true })).toBeVisible();
  await _afterPaint();
  expect(document.activeElement).toBe(other.element());
});

it("keeps and records scrollIntoView movements without a preceding gesture", async () => {
  await page.viewport(600, 470);
  const records = _records(100);
  const fetchJson: FetchJsonPage = async ({ start_row, end_row }) => ({
    start_row,
    records: records.slice(start_row, end_row),
    end_of_result: end_row >= records.length,
  });
  const observed: JsonPosition[] = [];
  let ready = false;
  await render(
    <MantineProvider>
      <main className="viewer viewer--dark">
        <JsonResultView
          resultId="scroll-into-view"
          gridState={GRID}
          visible
          fetchJson={fetchJson}
          onPositionChange={(position) => observed.push(position)}
          onViewportReady={() => {
            ready = true;
          }}
        />
      </main>
    </MantineProvider>,
  );
  const reader = page.getByLabelText("JSON result", { exact: true });
  await expect.poll(() => ready).toBe(true);
  const scroller = reader.element() as HTMLElement;
  const nextRecord = () =>
    [...scroller.querySelectorAll<HTMLElement>("[data-json-row]")].find(
      (row) => row.getBoundingClientRect().top > scroller.getBoundingClientRect().bottom,
    );
  await expect.poll(nextRecord).toBeDefined();
  const record = nextRecord()!;
  record.scrollIntoView({ block: "nearest" });
  const top = scroller.scrollTop;
  expect(top).toBeGreaterThan(0);
  await _afterPaint();
  expect(scroller.scrollTop).toBe(top);
  await expect.poll(() => observed.at(-1)?.row).toBeGreaterThan(0);
});

it("resumes a wrapped object directly, keeps later reading through toggles and resize, and can start over", async () => {
  await page.viewport(1280, 800);
  const records = _records(180);
  const observed: JsonPosition[] = [];
  const fetchJson = vi.fn<FetchJsonPage>(async (request) => ({
    start_row: request.start_row,
    records: records.slice(request.start_row, request.end_row),
    end_of_result: request.end_row >= records.length,
  }));
  const observe = (position: JsonPosition) => observed.push(position);
  const contents = (visible = true) => (
    <MantineProvider>
      <main className="viewer viewer--dark">
        <div className="viewer__result-pane" hidden={!visible}>
          <JsonResultView
            resultId="resumed"
            gridState={GRID}
            visible={visible}
            fetchJson={fetchJson}
            initialPosition={{ row: 87, offset: 0.45 }}
            onPositionChange={observe}
          />
        </div>
      </main>
    </MantineProvider>
  );
  const ui = await render(contents());
  await expect.poll(() => observed.at(-1)?.row).toBe(87);
  expect(fetchJson.mock.calls[0][0].start_row).toBe(75);
  expect(fetchJson.mock.calls.every(([request]) => request.start_row >= 75)).toBe(true);
  const scroller = document.querySelector<HTMLElement>(".viewer__json-scroll")!;
  await expect.poll(() => Math.abs(_anchorDelta(scroller, { row: 87, offset: 0.45 }))).toBeLessThan(2);
  expect(scroller.querySelector('[data-json-row="87"] .viewer__json-line-number')?.textContent).toBe("50");
  await userEvent.click(page.elementLocator(scroller));
  for (let pageDown = 0; pageDown < 4 && (observed.at(-1)?.row ?? 0) <= 87; pageDown++) {
    const top = scroller.scrollTop;
    await userEvent.keyboard("{PageDown}");
    await expect.poll(() => scroller.scrollTop).toBeGreaterThan(top);
  }
  await expect.poll(() => observed.at(-1)?.row).toBeGreaterThan(87);
  const moved = observed.at(-1)!;
  await ui.rerender(contents(false));
  await ui.rerender(contents());
  expect(document.querySelector(".viewer__json-scroll")).toBe(scroller);
  await expect.poll(() => Math.abs(_anchorDelta(scroller, moved))).toBeLessThan(2);
  await page.viewport(360, 800);
  await expect.poll(() => Math.abs(_anchorDelta(scroller, moved))).toBeLessThan(2);
  expect(fetchJson.mock.calls.every(([request]) => request.start_row >= 75)).toBe(true);
  await userEvent.click(page.elementLocator(scroller));
  await userEvent.keyboard("{End}");
  await expect.poll(() => observed.at(-1)?.row).toBeGreaterThan(moved.row + 5);
  await page.getByRole("button", { name: "Start From Beginning", exact: true }).click();
  await expect.poll(() => fetchJson.mock.calls.some(([request]) => request.start_row === 0)).toBe(true);
  await expect
    .poll(() => document.querySelector('[data-json-row="0"] .viewer__json-line-number')?.textContent)
    .toBe("2");
  await expect.poll(() => observed.at(-1)).toEqual({ row: 0, offset: 0 });
  await expect.element(page.elementLocator(document.querySelector(".viewer__json-scroll")!)).toHaveFocus();
  expect(page.getByRole("button", { name: "Start From Beginning" }).query()).toBeNull();
});

it.each([0, 60, 80])("bounds a saved position when the new JSON result has %s objects", async (count) => {
  await page.viewport(600, 700);
  const records = _records(count);
  const observed: JsonPosition[] = [];
  const fetchJson = vi.fn<FetchJsonPage>(async (request) => ({
    start_row: request.start_row,
    records: records.slice(request.start_row, request.end_row),
    end_of_result: request.end_row >= count,
  }));
  await render(
    <MantineProvider>
      <main className="viewer viewer--dark">
        <JsonResultView
          resultId="shortened"
          gridState={GRID}
          visible
          fetchJson={fetchJson}
          initialPosition={{ row: 87, offset: 0.7 }}
          onPositionChange={(position) => observed.push(position)}
        />
      </main>
    </MantineProvider>,
  );
  await expect.poll(() => observed.at(-1)?.row).toBe(count < 75 ? 0 : count - 1);
  expect(observed.at(-1)?.offset).toBe(0);
  expect(fetchJson.mock.calls[0][0].start_row).toBe(75);
  if (count < 75) {
    expect(fetchJson.mock.calls.some(([request]) => request.start_row === 0)).toBe(true);
    await expect
      .element(page.getByText("This result ends before your saved position. Showing the beginning."))
      .toBeVisible();
  } else {
    expect(fetchJson.mock.calls.some(([request]) => request.start_row < 75)).toBe(false);
    await expect.element(page.elementLocator(document.querySelector('[data-json-row="79"]')!)).toBeVisible();
  }
  expect(page.getByRole("alert").query()).toBeNull();
});

it("discards a late resume response after a different result opens", async () => {
  await page.viewport(600, 700);
  let finish!: (value: Awaited<ReturnType<FetchJsonPage>>) => void;
  const pending = new Promise<Awaited<ReturnType<FetchJsonPage>>>((resolve) => {
    finish = resolve;
  });
  const fetchJson = vi.fn<FetchJsonPage>(async (request) =>
    request.result_id === "old"
      ? pending
      : { start_row: request.start_row, records: ['{"new":true}'], end_of_result: true },
  );
  const ui = await render(
    <MantineProvider>
      <main className="viewer viewer--dark">
        <JsonResultView
          resultId="old"
          gridState={GRID}
          visible
          fetchJson={fetchJson}
          initialPosition={{ row: 87, offset: 0.4 }}
        />
      </main>
    </MantineProvider>,
  );
  await expect.poll(() => fetchJson.mock.calls.length).toBe(1);
  const signal = fetchJson.mock.calls[0][1]!;
  await ui.rerender(
    <MantineProvider>
      <main className="viewer viewer--dark">
        <JsonResultView resultId="new" gridState={GRID} visible fetchJson={fetchJson} />
      </main>
    </MantineProvider>,
  );
  await expect.poll(() => document.querySelector(".viewer__json-record")?.textContent).toContain('"new"');
  expect(signal.aborted).toBe(true);
  finish({ start_row: 75, records: Array(25).fill('{"old":"private"}'), end_of_result: false });
  await expect.poll(() => document.querySelector(".viewer__json-record")?.textContent).toContain('"new"');
  expect(document.querySelector("main")?.textContent).not.toContain("private");
});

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

function _records(count: number): string[] {
  return Array.from(
    { length: count },
    (_, row) =>
      `{\n  "id": ${9007199254740993n + BigInt(row)},\n  "notes": ${JSON.stringify(`Delivery instructions for object ${row}. `.repeat(14))}\n}`,
  );
}

function _anchorDelta(scroller: HTMLElement, position: JsonPosition): number {
  const record = scroller.querySelector<HTMLElement>(`[data-json-row="${position.row}"]`);
  if (!record) return Infinity;
  const bounds = record.getBoundingClientRect();
  return bounds.top + bounds.height * position.offset - scroller.getBoundingClientRect().top;
}

function _afterPaint(): Promise<void> {
  return new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve())));
}
