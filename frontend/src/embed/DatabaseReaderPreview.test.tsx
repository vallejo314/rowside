// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { DatabaseReaderPreview } from "./DatabaseReaderPreview";

beforeEach(() => {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: false,
    media: query,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
});

afterEach(() => {
  vi.unstubAllGlobals();
  document.body.replaceChildren();
});

it("shows only the authorized source returned for the bearer", async () => {
  const fetcher = vi.fn(
    async () =>
      new Response(JSON.stringify([{ id: "demo-analytics", label: "Demo Analytics", kind: "postgres" }]), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
  );
  vi.stubGlobal("fetch", fetcher);
  const node = document.createElement("div");
  document.body.append(node);
  const root = createRoot(node);

  await act(async () => {
    root.render(<DatabaseReaderPreview token="private-token" />);
  });

  expect(node.textContent).toContain("Demo Analytics");
  expect(fetcher).toHaveBeenCalledWith("/api/viewer/database/resources", {
    headers: { Authorization: "Bearer private-token" },
    signal: expect.any(AbortSignal),
  });
  await act(async () => root.unmount());
});
