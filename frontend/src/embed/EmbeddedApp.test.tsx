// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, expect, it, vi } from "vitest";
import { EmbeddedApp } from "./EmbeddedApp";

vi.mock("../App", () => ({ App: () => <div>File viewer</div> }));
vi.mock("../api/hostedApi", () => ({ createHostedApi: () => ({}) }));
vi.mock("./DatabaseReader", () => ({
  DatabaseReader: ({ token }: { token: string }) => <div>Database viewer: {token}</div>,
}));

const server = setupServer();

beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => {
  cleanup();
  server.resetHandlers();
  vi.unstubAllGlobals();
});
afterAll(() => server.close());

it.each([
  ["file-ticket", "file-token", { team_id: "T123", user_id: "U123", file_id: "F123" }, "File viewer"],
  ["db-ticket", "db-token", { kind: "database", team_id: "T123", user_id: "U123" }, "Database viewer: db-token"],
])("routes %s to its source-specific viewer", async (ticket, token, scope, expected) => {
  const requests: Array<{ method: string; authorization: string | null }> = [];
  server.use(
    http.post("*/api/viewer/session", async ({ request }) => {
      expect(await request.json()).toEqual({ ticket });
      requests.push({ method: request.method, authorization: request.headers.get("Authorization") });
      return HttpResponse.json({ token, expires_at: 9999999999 });
    }),
    http.get("*/api/viewer/session", ({ request }) => {
      requests.push({ method: request.method, authorization: request.headers.get("Authorization") });
      return HttpResponse.json(scope);
    }),
  );
  render(<EmbeddedApp ticket={ticket} />);
  expect((await screen.findByText(expected)).textContent).toContain(expected);
  expect(requests).toEqual([
    { method: "POST", authorization: null },
    { method: "GET", authorization: `Bearer ${token}` },
  ]);
});
