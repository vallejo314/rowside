// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { act, StrictMode } from "react";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest";
import { EmbeddedApp } from "./EmbeddedApp";

vi.mock("../App", () => ({ App: () => <div>File viewer</div> }));
vi.mock("../api/hostedApi", () => ({ createHostedApi: () => ({}) }));
vi.mock("./DatabaseReader", () => ({
  DatabaseReader: ({ token }: { token: string }) => <div>Database viewer: {token}</div>,
}));

const server = setupServer();

beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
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
  server.resetHandlers();
  vi.unstubAllGlobals();
});
afterAll(() => server.close());

it("retires a resumed viewer when its public launch reference changes", async () => {
  const first = "a".repeat(64);
  const second = "b".repeat(64);
  let finish!: (response: Response) => void;
  const pending = new Promise<Response>((resolve) => {
    finish = resolve;
  });
  server.use(
    http.post("*/api/viewer/session/:reference/resume", ({ params }) =>
      params.reference === first
        ? HttpResponse.json({ token: "first-resume", expires_at: 9999999999, launch_reference: first })
        : pending,
    ),
    http.get("*/api/viewer/session", () => HttpResponse.json({ kind: "database", team_id: "T1", user_id: "U1" })),
  );
  const ui = render(<EmbeddedApp ticket={null} reference={first} />);
  try {
    await screen.findByText("Database viewer: first-resume");
    ui.rerender(<EmbeddedApp ticket={null} reference={second} />);
    expect(screen.queryByText("Database viewer: first-resume")).toBeNull();
    await act(async () =>
      finish(HttpResponse.json({ token: "second-resume", expires_at: 9999999999, launch_reference: second })),
    );
    await screen.findByText("Database viewer: second-resume");
  } finally {
    finish(new Response(null, { status: 401 }));
  }
});

it("enables capacity retry only after the server's delay", async () => {
  vi.useFakeTimers();
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(
      HttpResponse.json(
        { code: "viewer_capacity", detail: "Viewer capacity reached; retry" },
        {
          status: 503,
          headers: { "Retry-After": "1" },
        },
      ),
    )
    .mockResolvedValueOnce(HttpResponse.json({ token: "delayed-token", expires_at: 9999999999 }))
    .mockResolvedValueOnce(HttpResponse.json({ kind: "database", team_id: "T1", user_id: "U1" }));
  vi.stubGlobal("fetch", fetchMock);
  const ui = render(<EmbeddedApp ticket="delayed-capacity-ticket" />);
  try {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    const button = screen.getByRole("button", { name: "Retry Opening" }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(999);
    });
    expect(button.disabled).toBe(true);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(button.disabled).toBe(false);
    await act(async () => button.click());
    expect(screen.getByText("Database viewer: delayed-token")).toBeDefined();
    expect(fetchMock).toHaveBeenCalledTimes(3);
  } finally {
    ui.unmount();
    vi.useRealTimers();
  }
});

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

it("allows an explicit retry after the server declines an unused ticket for capacity", async () => {
  const exchange = vi
    .fn()
    .mockResolvedValueOnce(
      HttpResponse.json(
        { detail: "Viewer capacity reached; retry", code: "viewer_capacity" },
        {
          status: 503,
          headers: { "Retry-After": "0" },
        },
      ),
    )
    .mockResolvedValueOnce(HttpResponse.json({ token: "capacity-token", expires_at: 9999999999 }));
  const scope = vi.fn(() => HttpResponse.json({ kind: "database", team_id: "T1", user_id: "U1" }));
  server.use(http.post("*/api/viewer/session", exchange), http.get("*/api/viewer/session", scope));
  render(<EmbeddedApp ticket="capacity-ticket" />);
  expect((await screen.findByRole("alert")).textContent).toContain("capacity");
  await act(async () => screen.getByRole("button", { name: "Retry Opening" }).click());
  await screen.findByText("Database viewer: capacity-token");
  expect(exchange).toHaveBeenCalledTimes(2);
  expect(scope).toHaveBeenCalledOnce();
});

it.each(["network", "server", "invalid-json"])(
  "retries a %s scope lookup with the received bearer",
  async (failure) => {
    let posts = 0,
      gets = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
        if (init?.method === "POST") {
          posts++;
          return HttpResponse.json({ token: "retained-token", expires_at: 9999999999 });
        }
        gets++;
        expect(new Headers(init?.headers).get("Authorization")).toBe("Bearer retained-token");
        if (gets === 1) {
          if (failure === "network") throw new Error("private-network-sentinel");
          return failure === "server" ? new Response(null, { status: 503 }) : new Response("not-json");
        }
        return HttpResponse.json({ kind: "database", team_id: "T1", user_id: "U1" });
      }),
    );
    render(<EmbeddedApp ticket={`scope-retry-${failure}`} />);
    expect((await screen.findByRole("alert")).textContent).toContain("could not be confirmed");
    expect(screen.getByRole("alert").textContent).not.toContain("private-network-sentinel");
    await act(async () => screen.getByRole("button", { name: "Retry Opening" }).click());
    await screen.findByText("Database viewer: retained-token");
    expect(posts).toBe(1);
    expect(gets).toBe(2);
  },
);

it.each(["network", "server", "invalid-json", "invalid-credentials"])(
  "does not offer to repeat an uncertain %s ticket exchange",
  async (failure) => {
    const fetchMock = vi.fn(async () => {
      if (failure === "network") throw new Error("private-network-sentinel");
      if (failure === "server") return new Response("private-server-sentinel", { status: 503 });
      if (failure === "invalid-json") return new Response("private-json-sentinel");
      return HttpResponse.json({ token: "", expires_at: 9999999999 });
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<EmbeddedApp ticket={`uncertain-${failure}`} />);
    const error = await screen.findByRole("alert");
    expect(error.textContent).toContain("could not be opened");
    expect(error.textContent).not.toContain("sentinel");
    expect(screen.queryByRole("button", { name: "Retry Opening" })).toBeNull();
    expect(fetchMock).toHaveBeenCalledOnce();
  },
);
