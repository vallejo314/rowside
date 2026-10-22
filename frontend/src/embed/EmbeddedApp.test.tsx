// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, expect, it, vi } from "vitest";
import { EmbeddedApp } from "./EmbeddedApp";

vi.mock("../App", () => ({ App: () => <div>File viewer</div> }));
vi.mock("../api/hostedApi", () => ({ createHostedApi: () => ({}) }));
vi.mock("./DatabaseReaderPreview", () => ({
  DatabaseReaderPreview: ({ token }: { token: string }) => <div>Database viewer: {token}</div>,
}));

afterEach(() => {
  vi.unstubAllGlobals();
  document.body.replaceChildren();
});

it.each([
  ["file-ticket", "file-token", { team_id: "T123", user_id: "U123", file_id: "F123" }, "File viewer"],
  ["db-ticket", "db-token", { kind: "database", team_id: "T123", user_id: "U123" }, "Database viewer: db-token"],
])("routes %s to its source-specific viewer", async (ticket, token, scope, expected) => {
  const fetcher = vi.fn(async (_url: string, init?: RequestInit) => {
    const body = init?.method === "POST" ? { token, expires_at: 9999999999 } : scope;
    return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
  });
  vi.stubGlobal("fetch", fetcher);
  const node = document.createElement("div");
  document.body.append(node);
  const root = createRoot(node);

  await act(async () => {
    root.render(<EmbeddedApp ticket={ticket} />);
  });

  expect(node.textContent).toContain(expected);
  expect(fetcher).toHaveBeenCalledWith("/api/viewer/session", {
    headers: { Authorization: `Bearer ${token}` },
  });
  await act(async () => root.unmount());
});
