// @vitest-environment jsdom
import { act } from "react";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { DemoThread } from "./DemoThread";

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it("shows the latest replies, refreshes them and stops polling after unmount", async () => {
  const replies = Array.from({ length: 102 }, (_, index) => ({
    ts: String(index),
    text: `Reply ${index}`,
    viewer_path: `/?shared_view=${index.toString(16).padStart(32, "0")}`,
  }));
  const updated = { ...replies[101], text: "Updated Reply" };
  const fetchMock = vi
    .fn<typeof fetch>()
    .mockResolvedValueOnce(new Response(JSON.stringify(replies)))
    .mockResolvedValueOnce(new Response(JSON.stringify([updated])));
  vi.stubGlobal("fetch", fetchMock);
  const ui = render(<DemoThread />);

  await act(async () => vi.advanceTimersByTimeAsync(0));
  expect(fetchMock).toHaveBeenCalledExactlyOnceWith("/api/example/shared-replies", {
    signal: expect.any(AbortSignal),
  });
  expect(screen.getAllByRole("link", { name: "Open View" })).toHaveLength(100);
  expect(screen.queryByText("Reply 0")).toBeNull();
  expect(screen.queryByText("Reply 1")).toBeNull();
  expect(screen.getByText("Reply 2")).toBeDefined();

  await act(async () => vi.advanceTimersByTimeAsync(2000));
  expect(screen.getByText("Updated Reply")).toBeDefined();
  expect(screen.getByRole("link", { name: "Open View" }).getAttribute("href")).toBe(updated.viewer_path);
  expect(fetchMock).toHaveBeenCalledTimes(2);
  const signal = fetchMock.mock.lastCall![1]!.signal!;
  ui.unmount();
  expect(signal.aborted).toBe(true);
  await act(async () => vi.advanceTimersByTimeAsync(2000));
  expect(fetchMock).toHaveBeenCalledTimes(2);
});

it.each([
  { label: "non-array response", payload: null },
  { label: "external viewer link", payload: [{ ts: "1", text: "Unsafe Reply", viewer_path: "https://example.com" }] },
])("rejects a $label before rendering a reply link", async ({ payload }) => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify(payload))));
  render(<DemoThread />);
  await act(async () => vi.advanceTimersByTimeAsync(0));
  expect(screen.getByRole("alert").textContent).toBe("The example thread returned invalid replies.");
  expect(screen.queryByRole("link", { name: "Open View" })).toBeNull();
});

it("reports a failed thread request", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("unavailable", { status: 503 })));
  render(<DemoThread />);
  await act(async () => vi.advanceTimersByTimeAsync(0));
  expect(screen.getByRole("alert").textContent).toBe("Could not read the example thread.");
});
