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
  it("coalesces repeated clipboard requests while one copy is pending", async () => {
    const copy = _deferred<void>();
    const writeText = vi.fn(() => copy.promise);
    vi.mocked(document.execCommand).mockReturnValue(false);
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
    _render({ ...demoApi, fetchExport: vi.fn(async () => link) });
    await act(async () => flow.prepare("csv"));
    let first!: Promise<void>, second!: Promise<void>;
    act(() => {
      first = flow.copyLink();
      second = flow.copyLink();
    });
    try {
      expect(writeText).toHaveBeenCalledOnce();
    } finally {
      await act(async () => {
        copy.resolve();
        await Promise.all([first, second]);
      });
    }
    expect(flow.copied).toBe(true);
  });

  it("does not retain an old copied notice when a later copy fails", async () => {
    _render({ ...demoApi, fetchExport: vi.fn(async () => link) });
    await act(async () => flow.prepare("csv"));
    await act(async () => flow.copyLink());
    expect(flow.copied).toBe(true);
    vi.mocked(document.execCommand).mockReturnValue(false);
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText: vi.fn().mockRejectedValue(new Error("blocked")) },
    });
    await act(async () => flow.copyLink());
    expect(flow.copied).toBe(false);
    expect(flow.error).toContain("Automatic copy was blocked");
  });

  it("preserves focus moved elsewhere while an asynchronous copy is pending", async () => {
    const copy = _deferred<void>();
    vi.mocked(document.execCommand).mockReturnValue(false);
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText: vi.fn(() => copy.promise) },
    });
    _render({ ...demoApi, fetchExport: vi.fn(async () => link) });
    await act(async () => flow.prepare("csv"));
    let copying!: Promise<void>;
    act(() => {
      copying = flow.copyLink();
    });
    const editor = document.createElement("input");
    document.body.append(editor);
    editor.focus();
    try {
      await act(async () => {
        copy.reject(new Error("blocked"));
        await copying;
      });
      expect(document.activeElement).toBe(editor);
      expect(flow.error).toContain("Select and copy the link");
    } finally {
      editor.remove();
    }
  });

  it.each([
    null,
    { ...link, download_path: 123 },
    { ...link, download_path: "/api/../private-sentinel" },
    { ...link, download_path: "/api/%2e%2e/private-sentinel" },
    { ...link, download_path: "/api/..\\private-sentinel" },
    { ...link, download_path: "/api/\n../private-sentinel" },
    { ...link, expires_in_seconds: 1.5 },
    { ...link, expires_in_seconds: 2147484 },
    { ...link, expires_in_seconds: Number.MAX_SAFE_INTEGER },
  ])("rejects unusable export metadata before showing a link: %j", async (invalid) => {
    _render({ ...demoApi, fetchExport: vi.fn(async () => invalid as unknown as ExportLink) });
    await act(async () => flow.prepare("csv"));
    expect(flow.prepared).toBeNull();
    expect(flow.error).toContain("Invalid download link");
    expect(flow.error).not.toContain("private-sentinel");
  });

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
    expect(flow.error).toContain("Copy the selected link");
    expect(document.activeElement).toBe(container.querySelector("input"));
  });

  it.each(["resolve", "reject"] as const)(
    "waits for an old clipboard write to %s before admitting a new link",
    async (outcome) => {
      const oldCopy = _deferred<void>();
      const writeText = vi.fn().mockReturnValueOnce(oldCopy.promise).mockResolvedValue(undefined);
      vi.mocked(document.execCommand).mockReturnValue(false);
      Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
      const nextLink = { ...link, download_path: "/api/example/query/download/csv/new-ticket" };
      const api = { ...demoApi, fetchExport: vi.fn().mockResolvedValueOnce(link).mockResolvedValueOnce(nextLink) };
      _render(api);
      await act(async () => flow.prepare("csv"));
      let copying!: Promise<void>;
      act(() => {
        copying = flow.copyLink();
      });
      expect(flow.copying).toBe(true);
      act(() => flow.invalidate());
      _render(api, "result-b");
      await act(async () => flow.prepare("csv"));
      await act(async () => flow.copyLink());
      expect(writeText).toHaveBeenCalledOnce();
      expect(flow.copying).toBe(true);
      await act(async () => {
        if (outcome === "resolve") oldCopy.resolve();
        else oldCopy.reject(new Error("blocked"));
        await copying;
      });
      expect(flow.copying).toBe(false);
      expect(flow.copied).toBe(false);
      expect(flow.error).toBeNull();
      await act(async () => flow.copyLink());
      expect(writeText).toHaveBeenLastCalledWith(new URL(nextLink.download_path, window.location.href).href);
      expect(flow.copied).toBe(true);
      expect(flow.copying).toBe(false);
    },
  );
});

function Harness({ api, resultId }: { api: ViewerApi; resultId: string }) {
  const nextFlow = usePreparedExport(api, resultId, state);
  const { prepared, linkInputRef } = nextFlow;
  useLayoutEffect(() => {
    flow = nextFlow;
  });
  return prepared ? <input ref={linkInputRef} readOnly value={prepared.url} /> : null;
}

function _render(api: ViewerApi, resultId = "result-a") {
  const harness = <Harness api={api} resultId={resultId} />;
  if (rendered) rendered.rerender(harness);
  else rendered = render(harness);
  container = rendered.container;
}

function _deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((complete, fail) => {
    resolve = complete;
    reject = fail;
  });
  return { promise, resolve, reject };
}
