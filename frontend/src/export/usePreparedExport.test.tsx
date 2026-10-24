// @vitest-environment jsdom
import { act, useLayoutEffect } from "react";
import { cleanup, render, type RenderResult } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { demoApi } from "../api/demoApi";
import type { ExportLink, ResultViewState, ViewerApi } from "../api/contracts";
import { EXPIRED_EXPORT_MESSAGE, usePreparedExport } from "./usePreparedExport";

let container: HTMLElement;
let rendered: RenderResult | null;
let flow: ReturnType<typeof usePreparedExport>;
const state: ResultViewState = { sorts: [], filters: {} };
const link: ExportLink = { download_path: "/api/example/query/download/csv/ticket", expires_in_seconds: 120 };

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-10-17T12:00:00Z"));
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  Object.defineProperty(document, "execCommand", { configurable: true, value: vi.fn(() => true) });
  rendered = null;
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("prepared export lifecycle", () => {
  it("starts TTL on the response and removes the link when it expires", async () => {
    let resolve!: (value: ExportLink) => void;
    const api = {
      ...demoApi,
      fetchExport: vi.fn(
        () =>
          new Promise<ExportLink>((finish) => {
            resolve = finish;
          }),
      ),
    };
    _render(api);
    let preparing!: Promise<void>;
    act(() => {
      preparing = flow.prepare("csv");
    });
    expect(flow.exporting).toBe(true);
    await act(async () => {
      vi.advanceTimersByTime(30_000);
      resolve(link);
      await preparing;
    });
    expect(flow.prepared?.resultId).toBe("result-a");
    expect(flow.prepared?.expiresAt).toBe(Date.now() + 120_000);
    act(() => vi.advanceTimersByTime(119_999));
    expect(flow.prepared).not.toBeNull();
    act(() => vi.advanceTimersByTime(1));
    expect(flow.prepared).toBeNull();
    expect(flow.error).toBe(EXPIRED_EXPORT_MESSAGE);
  });

  it("checks the deadline before copying when a background timer has not fired", async () => {
    _render({ ...demoApi, fetchExport: vi.fn(async () => link) });
    await act(async () => flow.prepare("csv"));
    vi.setSystemTime(Date.now() + 120_000);
    await act(async () => flow.copyLink());
    expect(document.execCommand).not.toHaveBeenCalled();
    expect(flow.prepared).toBeNull();
    expect(flow.copied).toBe(false);
    expect(flow.error).toBe(EXPIRED_EXPORT_MESSAGE);
  });

  it("does not announce a late clipboard completion as a usable copied link", async () => {
    vi.mocked(document.execCommand).mockReturnValue(false);
    let resolve!: () => void;
    const writeText = vi.fn(
      () =>
        new Promise<void>((finish) => {
          resolve = finish;
        }),
    );
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
    _render({ ...demoApi, fetchExport: vi.fn(async () => link) });
    await act(async () => flow.prepare("csv"));
    let copying!: Promise<void>;
    act(() => {
      copying = flow.copyLink();
    });
    vi.setSystemTime(Date.now() + 120_000);
    await act(async () => {
      resolve();
      await copying;
    });
    expect(flow.copied).toBe(false);
    expect(flow.error).toBe(EXPIRED_EXPORT_MESSAGE);
  });

  it("aborts an invalidated request and ignores its late response", async () => {
    let resolve!: (value: ExportLink) => void;
    const fetchExport = vi.fn<ViewerApi["fetchExport"]>(
      () =>
        new Promise<ExportLink>((finish) => {
          resolve = finish;
        }),
    );
    const api = { ...demoApi, fetchExport };
    _render(api);
    let preparing!: Promise<void>;
    act(() => {
      preparing = flow.prepare("csv");
    });
    act(() => flow.invalidate());
    _render(api, "result-b");
    expect(fetchExport.mock.calls[0][3]?.aborted).toBe(true);
    await act(async () => {
      resolve(link);
      await preparing;
    });
    expect(flow.prepared).toBeNull();
    expect(flow.error).toBeNull();
  });

  it("keeps manual copy feedback when both clipboard methods fail", async () => {
    vi.mocked(document.execCommand).mockReturnValue(false);
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText: vi.fn().mockRejectedValue(new Error("blocked")) },
    });
    _render({ ...demoApi, fetchExport: vi.fn(async () => link) });
    await act(async () => flow.prepare("csv"));
    await act(async () => flow.copyLink());
    expect(flow.copied).toBe(false);
    expect(flow.error).toContain("The link is selected; press Ctrl+C");
    expect(document.activeElement).toBe(container.querySelector("input"));
  });
});

function _render(api: ViewerApi, resultId = "result-a") {
  const harness = <Harness api={api} resultId={resultId} />;
  if (rendered) rendered.rerender(harness);
  else rendered = render(harness);
  container = rendered.container;
}

function Harness({ api, resultId }: { api: ViewerApi; resultId: string }) {
  const nextFlow = usePreparedExport(api, resultId, state);
  const { prepared, linkInputRef } = nextFlow;
  useLayoutEffect(() => {
    flow = nextFlow;
  });
  return prepared ? <input ref={linkInputRef} readOnly value={prepared.url} /> : null;
}
