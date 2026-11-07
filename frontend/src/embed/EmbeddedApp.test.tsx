// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { act, StrictMode } from "react";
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

it.each([null, "replacement-ticket"])("retires the old viewer when the ticket becomes %s", async (next) => {
  const original = `original-${next ?? "missing"}`;
  let finish!: (response: Response) => void;
  const pending = new Promise<Response>((resolve) => {
    finish = resolve;
  });
  server.use(
    http.post("*/api/viewer/session", async ({ request }) => {
      const { ticket } = (await request.json()) as { ticket: string };
      return ticket === original ? HttpResponse.json({ token: "old-token", expires_at: 9999999999 }) : pending;
    }),
    http.get("*/api/viewer/session", () => HttpResponse.json({ kind: "database", team_id: "T1", user_id: "U1" })),
  );
  const ui = render(<EmbeddedApp ticket={original} />);
  await screen.findByText("Database viewer: old-token");
  try {
    ui.rerender(<EmbeddedApp ticket={next} />);
    expect(screen.queryByText("Database viewer: old-token")).toBeNull();
    if (next === null) expect(screen.getByRole("alert").textContent).toContain("missing");
    else {
      expect(screen.getByRole("status").textContent).toContain("Opening");
      await act(async () => finish(new Response(null, { status: 401 })));
      expect((await screen.findByRole("alert")).textContent).toContain("expired");
    }
  } finally {
    finish(new Response(null, { status: 401 }));
  }
});

it("clears an old ticket error while its replacement is loading", async () => {
  let finish!: (response: Response) => void;
  const pending = new Promise<Response>((resolve) => {
    finish = resolve;
  });
  server.use(
    http.post("*/api/viewer/session", async ({ request }) => {
      const { ticket } = (await request.json()) as { ticket: string };
      return ticket === "failed-ticket" ? new Response(null, { status: 401 }) : pending;
    }),
    http.get("*/api/viewer/session", () => HttpResponse.json({ kind: "database", team_id: "T1", user_id: "U1" })),
  );
  const ui = render(<EmbeddedApp ticket="failed-ticket" />);
  await screen.findByRole("alert");
  try {
    ui.rerender(<EmbeddedApp ticket="recovery-ticket" />);
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByRole("status").textContent).toContain("Opening");
    await act(async () => finish(HttpResponse.json({ token: "new-token", expires_at: 9999999999 })));
    await screen.findByText("Database viewer: new-token");
  } finally {
    finish(new Response(null, { status: 401 }));
  }
});

it("exchanges a ticket only once across Strict Mode effect replay", async () => {
  const exchange = vi.fn(() => HttpResponse.json({ token: "strict-token", expires_at: 9999999999 }));
  const scope = vi.fn(() => HttpResponse.json({ kind: "database", team_id: "T1", user_id: "U1" }));
  server.use(http.post("*/api/viewer/session", exchange), http.get("*/api/viewer/session", scope));
  render(
    <StrictMode>
      <EmbeddedApp ticket="strict-ticket" />
    </StrictMode>,
  );
  await screen.findByText("Database viewer: strict-token");
  expect(exchange).toHaveBeenCalledOnce();
  expect(scope).toHaveBeenCalledOnce();
});

it.each([200, 401])("ignores an old ticket completion after its replacement opens (%s)", async (status) => {
  let finish!: (response: Response) => void;
  const pending = new Promise<Response>((resolve) => {
    finish = resolve;
  });
  const oldTicket = `late-old-${status}`;
  const fetchMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === "POST") {
      const { ticket } = JSON.parse(init.body as string) as { ticket: string };
      return ticket === oldTicket ? pending : HttpResponse.json({ token: "current-token", expires_at: 9999999999 });
    }
    return HttpResponse.json({ kind: "database", team_id: "T1", user_id: "U1" });
  });
  vi.stubGlobal("fetch", fetchMock);
  const ui = render(<EmbeddedApp ticket={oldTicket} />);
  expect(fetchMock).toHaveBeenCalledOnce();
  ui.rerender(<EmbeddedApp ticket={`late-new-${status}`} />);
  await screen.findByText("Database viewer: current-token");
  await act(async () =>
    finish(
      status === 200
        ? HttpResponse.json({ token: "retired-token", expires_at: 9999999999 })
        : new Response(null, { status }),
    ),
  );
  expect(screen.getByText("Database viewer: current-token")).toBeDefined();
  expect(screen.queryByText("Database viewer: retired-token")).toBeNull();
  expect(screen.queryByRole("alert")).toBeNull();
});
