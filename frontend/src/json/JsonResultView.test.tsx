// @vitest-environment jsdom
import { act, type ComponentProps, type ComponentType, type ReactNode } from "react";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { FetchJsonPage, JsonResultPage, ResultViewState } from "../api/contracts";
import { EXPIRED_RESULT_MESSAGE, ExpiredResultError } from "../api/responses";
import { JsonResultView } from "./JsonResultView";
import type { JsonDisplayContext } from "./JsonRecordText";
import { JSON_ROWS_CHANGED_MESSAGE } from "./jsonResultFeed";
import { INVALID_JSON_RECORD_MESSAGE } from "./jsonValidation";

type ListProps = {
  totalCount: number;
  itemContent: (index: number) => ReactNode;
  context: JsonDisplayContext;
  components: {
    Header: ComponentType<{ context: JsonDisplayContext }>;
    Footer: ComponentType<{ context: JsonDisplayContext }>;
  };
};
const GRID: ResultViewState = { sorts: [], filters: {} };
const PAGE: JsonResultPage = {
  start_row: 0,
  records: ['{"id":9007199254740993,"value":"current"}'],
  end_of_result: true,
};

vi.mock("react-virtuoso", () => ({
  Virtuoso: ({ totalCount, itemContent, context, components }: ListProps) => (
    <div>
      <components.Header context={context} />
      {totalCount > 0 && itemContent(0)}
      <components.Footer context={context} />
    </div>
  ),
}));

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: false,
    media: query,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it.each([
  null,
  { ...PAGE, records: null },
  { ...PAGE, records: "{}" },
  { ...PAGE, records: [42] },
  { ...PAGE, records: [null] },
  { ...PAGE, end_of_result: "false" },
  { ...PAGE, end_of_result: undefined },
  { ...PAGE, start_row: "0" },
])("reports a malformed JSON page without displaying it and permits retry: %j", async (invalid) => {
  const fetchJson = vi
    .fn<FetchJsonPage>()
    .mockResolvedValueOnce(invalid as unknown as JsonResultPage)
    .mockResolvedValueOnce(PAGE);
  render(_view(fetchJson));
  expect((await screen.findByRole("alert")).textContent).toContain("invalid JSON page");
  expect(screen.queryByText("9007199254740993")).toBeNull();
  await act(async () => screen.getByRole("button", { name: "Retry" }).click());
  await screen.findByText("9007199254740993");
  expect(fetchJson).toHaveBeenCalledTimes(2);
  expect(fetchJson.mock.calls.every(([request]) => request.start_row === 0)).toBe(true);
});

it("sanitizes an invalid outer JSON response and retries the same page", async () => {
  const fetchJson = vi
    .fn<FetchJsonPage>()
    .mockRejectedValueOnce(new SyntaxError("private-sentinel"))
    .mockResolvedValueOnce(PAGE);
  render(_view(fetchJson));
  const error = await screen.findByRole("alert");
  expect(error.textContent).toContain("invalid JSON page");
  expect(error.textContent).not.toContain("private-sentinel");
  await act(async () => screen.getByRole("button", { name: "Retry" }).click());
  await screen.findByText("9007199254740993");
});

it.each([
  ["changed offset", { ...PAGE, start_row: 25 }, JSON_ROWS_CHANGED_MESSAGE],
  ["oversized page", { ...PAGE, records: Array(26).fill("{}") }, JSON_ROWS_CHANGED_MESSAGE],
  ["nonfinite record", { ...PAGE, records: ['{"reading":NaN}'] }, INVALID_JSON_RECORD_MESSAGE],
] as const)("requires another query after %s", async (_case, page, message) => {
  const fetchJson = vi.fn<FetchJsonPage>().mockResolvedValue(page as JsonResultPage);
  render(_view(fetchJson));
  expect((await screen.findByRole("alert")).textContent).toContain(message);
  expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  expect(fetchJson).toHaveBeenCalledOnce();
});

it("retains expired-result guidance without offering another page request", async () => {
  const fetchJson = vi.fn<FetchJsonPage>().mockRejectedValue(new ExpiredResultError(EXPIRED_RESULT_MESSAGE));
  render(_view(fetchJson));
  expect((await screen.findByRole("alert")).textContent).toBe(EXPIRED_RESULT_MESSAGE);
  expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
});

it("handles a synchronous adapter failure without abandoning loading state", async () => {
  const fetchJson = vi
    .fn<FetchJsonPage>()
    .mockImplementationOnce(() => {
      throw new Error("Temporary failure");
    })
    .mockResolvedValueOnce(PAGE);
  render(_view(fetchJson));
  expect((await screen.findByRole("alert")).textContent).toContain("Temporary failure");
  expect(screen.queryByRole("status")).toBeNull();
  await act(async () => screen.getByRole("button", { name: "Retry" }).click());
  await screen.findByText("9007199254740993");
});

it.each(["result", "filters"])("starts a new document when %s change without a caller key", async (change) => {
  const fetchJson = vi
    .fn<FetchJsonPage>()
    .mockResolvedValueOnce(PAGE)
    .mockResolvedValueOnce({ ...PAGE, records: ['{"value":"replacement"}'] });
  const ui = render(_view(fetchJson));
  await screen.findByText("9007199254740993");
  ui.rerender(
    _view(
      fetchJson,
      change === "result"
        ? { resultId: "result-b" }
        : {
            gridState: { sorts: [], filters: { value: { kind: "values", values: ["replacement"] } } },
          },
    ),
  );
  await screen.findByText('"replacement"');
  expect(screen.queryByText("9007199254740993")).toBeNull();
  expect(fetchJson.mock.calls.map(([request]) => request.start_row)).toEqual([0, 0]);
});

it("cancels a hidden page load and ignores its late response after showing the reader again", async () => {
  const old = _deferred<JsonResultPage>();
  const fetchJson = vi.fn<FetchJsonPage>().mockReturnValueOnce(old.promise).mockResolvedValueOnce(PAGE);
  const ui = render(_view(fetchJson));
  await waitFor(() => expect(fetchJson).toHaveBeenCalledOnce());
  const signal = fetchJson.mock.calls[0][1];
  ui.rerender(_view(fetchJson, { visible: false }));
  expect(signal?.aborted).toBe(true);
  ui.rerender(_view(fetchJson));
  await screen.findByText("9007199254740993");
  await act(async () => old.resolve({ ...PAGE, records: ['{"value":"retired"}'] }));
  expect(screen.queryByText('"retired"')).toBeNull();
  expect(fetchJson).toHaveBeenCalledTimes(2);
});

it("keeps loaded rows when hidden and aborts an unmounted request", async () => {
  const pending = _deferred<JsonResultPage>();
  const fetchJson = vi.fn<FetchJsonPage>().mockResolvedValueOnce(PAGE).mockReturnValueOnce(pending.promise);
  const ui = render(_view(fetchJson));
  await screen.findByText("9007199254740993");
  ui.rerender(_view(fetchJson, { visible: false }));
  ui.rerender(_view(fetchJson));
  expect(fetchJson).toHaveBeenCalledOnce();
  ui.rerender(_view(fetchJson, { resultId: "result-b" }));
  await waitFor(() => expect(fetchJson).toHaveBeenCalledTimes(2));
  const signal = fetchJson.mock.calls[1][1];
  ui.unmount();
  expect(signal?.aborted).toBe(true);
  await act(async () => pending.resolve(PAGE));
  expect(fetchJson).toHaveBeenCalledTimes(2);
});

function _view(fetchJson: FetchJsonPage, props: Partial<ComponentProps<typeof JsonResultView>> = {}) {
  return (
    <MantineProvider>
      <JsonResultView resultId="result-a" gridState={GRID} visible fetchJson={fetchJson} {...props} />
    </MantineProvider>
  );
}

function _deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((finish) => {
    resolve = finish;
  });
  return { promise, resolve };
}
