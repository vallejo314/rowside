import { createHash } from "node:crypto";
import { afterEach, expect, it, vi } from "vitest";
import { LaunchError, LaunchExchange } from "./LaunchExchange";

const REFERENCE = createHash("sha256").update("used-ticket").digest("hex");
const RESUMED = { token: "resumed-token", expires_at: 9999999999, launch_reference: REFERENCE };
const RECOVERED_VIEWER = {
  token: RESUMED.token,
  recovery: { reference: REFERENCE, expires_at: RESUMED.expires_at },
};
const DATABASE_SCOPE = { team_id: "T1", user_id: "U1" };

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it("opens a cookie-backed launch without posting another ticket", async () => {
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(Response.json(RESUMED))
    .mockResolvedValueOnce(Response.json({ team_id: "T1", user_id: "U1", file_id: "F1" }));
  vi.stubGlobal("fetch", fetchMock);
  const exchange = new LaunchExchange(null, REFERENCE);
  await expect(exchange.open()).resolves.toEqual({ ...RECOVERED_VIEWER, source: "file" });
  expect(fetchMock.mock.calls[0][0]).toBe(`/api/viewer/session/${REFERENCE}/resume`);
  expect(fetchMock.mock.calls).toHaveLength(2);
});

it("recovers a consumed ticket only through its matching launch reference", async () => {
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(new Response(null, { status: 401 }))
    .mockResolvedValueOnce(Response.json(RESUMED))
    .mockResolvedValueOnce(Response.json({ kind: "database", team_id: "T1", user_id: "U1" }));
  vi.stubGlobal("fetch", fetchMock);
  const exchange = new LaunchExchange("used-ticket", REFERENCE);
  await expect(exchange.open()).resolves.toEqual({ ...RECOVERED_VIEWER, source: "database", scope: DATABASE_SCOPE });
  expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([
    "/api/viewer/session",
    `/api/viewer/session/${REFERENCE}/resume`,
    "/api/viewer/session",
  ]);
});

it("rejects a mismatched ticket/reference without selecting another card's cookie", async () => {
  const fetchMock = vi.fn().mockResolvedValue(new Response(null, { status: 401 }));
  vi.stubGlobal("fetch", fetchMock);
  const exchange = new LaunchExchange("another-ticket", REFERENCE);
  await expect(exchange.open()).rejects.toMatchObject({ retryAt: null });
  expect(fetchMock).toHaveBeenCalledOnce();
});

it("rejects exchanged credentials for another launch reference", async () => {
  const fetchMock = vi.fn().mockResolvedValue(Response.json({ ...RESUMED, launch_reference: "b".repeat(64) }));
  vi.stubGlobal("fetch", fetchMock);
  await expect(new LaunchExchange("used-ticket", REFERENCE).open()).rejects.toMatchObject({ retryAt: null });
  expect(fetchMock).toHaveBeenCalledOnce();
});

it("retries cookie recovery without reposting a rejected ticket", async () => {
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(new Response(null, { status: 401 }))
    .mockResolvedValueOnce(new Response(null, { status: 503 }))
    .mockResolvedValueOnce(Response.json(RESUMED))
    .mockResolvedValueOnce(Response.json({ team_id: "T1", user_id: "U1", file_id: "F1" }));
  vi.stubGlobal("fetch", fetchMock);
  const exchange = new LaunchExchange("used-ticket", REFERENCE);
  await expect(exchange.open()).rejects.toBeInstanceOf(LaunchError);
  await expect(exchange.retry()).resolves.toEqual({ ...RECOVERED_VIEWER, source: "file" });
  expect(
    fetchMock.mock.calls.filter(([url, init]) => url === "/api/viewer/session" && init.method === "POST"),
  ).toHaveLength(1);
});

it("shares a capacity retry across callers and honors Retry-After", async () => {
  vi.useFakeTimers();
  vi.setSystemTime(1000);
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(Response.json({ code: "viewer_capacity" }, { status: 503, headers: { "Retry-After": "2" } }))
    .mockResolvedValueOnce(Response.json({ token: "session-token", expires_at: 9999999999 }))
    .mockResolvedValueOnce(Response.json({ kind: "database", team_id: "T1", user_id: "U1" }));
  vi.stubGlobal("fetch", fetchMock);
  const exchange = new LaunchExchange("ticket");
  await expect(exchange.open()).rejects.toMatchObject({ retryAt: 3000 });
  await expect(exchange.retry()).rejects.toBeInstanceOf(LaunchError);
  expect(fetchMock).toHaveBeenCalledOnce();
  vi.setSystemTime(3000);
  const results = await Promise.all([exchange.retry(), exchange.retry(), exchange.open()]);
  expect(results).toEqual(Array(3).fill({ token: "session-token", source: "database", scope: DATABASE_SCOPE }));
  expect(fetchMock.mock.calls.map(([, init]) => (init as RequestInit).method ?? "GET")).toEqual([
    "POST",
    "POST",
    "GET",
  ]);
});

it.each([
  [503, {}],
  [503, { code: "unknown", detail: "private-sentinel" }],
  [500, { code: "viewer_capacity" }],
  [200, { code: "viewer_capacity" }],
])("does not repeat an unconfirmed exchange (%s, %j)", async (status, body) => {
  const fetchMock = vi.fn(async () => Response.json(body, { status }));
  vi.stubGlobal("fetch", fetchMock);
  const exchange = new LaunchExchange("private-ticket");
  await expect(exchange.open()).rejects.toMatchObject({ retryAt: null });
  await expect(exchange.retry()).rejects.toMatchObject({ retryAt: null });
  expect(fetchMock).toHaveBeenCalledOnce();
});

it.each([
  { token: "private\nsentinel", expires_at: 9999999999 },
  { token: "private\u0000sentinel", expires_at: 9999999999 },
  { token: "private\u0100sentinel", expires_at: 9999999999 },
  { token: "private-sentinel", expires_at: null },
  { token: "private-sentinel", expires_at: -1 },
])("rejects unusable credentials without echoing them or repeating POST: %j", async (body) => {
  const fetchMock = vi.fn(async () => Response.json(body));
  vi.stubGlobal("fetch", fetchMock);
  const exchange = new LaunchExchange("private-ticket");
  const error: unknown = await exchange.open().catch((cause: unknown) => cause);
  expect(error).toBeInstanceOf(LaunchError);
  expect((error as Error).message).not.toContain("private");
  await expect(exchange.retry()).rejects.toMatchObject({ retryAt: null });
  expect(fetchMock).toHaveBeenCalledOnce();
});

it.each([
  { kind: "unknown", team_id: "T1", user_id: "U1", file_id: "F1" },
  { kind: "database", team_id: "T1" },
  { team_id: "T1", user_id: "U1", file_id: "" },
])("retries a malformed scope with the retained token: %j", async (scope) => {
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(Response.json({ token: "session-token", expires_at: 9999999999 }))
    .mockResolvedValueOnce(Response.json(scope))
    .mockResolvedValueOnce(Response.json({ team_id: "T1", user_id: "U1", file_id: "F1" }));
  vi.stubGlobal("fetch", fetchMock);
  const exchange = new LaunchExchange("ticket");
  await expect(exchange.open()).rejects.toBeInstanceOf(LaunchError);
  await expect(exchange.retry()).resolves.toEqual({ token: "session-token", source: "file" });
  expect(fetchMock.mock.calls.map(([, init]) => (init as RequestInit).method ?? "GET")).toEqual(["POST", "GET", "GET"]);
  expect(
    fetchMock.mock.calls
      .slice(1)
      .every(([, init]) => new Headers((init as RequestInit).headers).get("Authorization") === "Bearer session-token"),
  ).toBe(true);
});

it.each([401, 403])("does not retry an expired or denied bearer (%s)", async (status) => {
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(Response.json({ token: "session-token", expires_at: 9999999999 }))
    .mockResolvedValueOnce(new Response(null, { status }));
  vi.stubGlobal("fetch", fetchMock);
  const exchange = new LaunchExchange("ticket");
  await expect(exchange.open()).rejects.toMatchObject({ retryAt: null });
  await expect(exchange.retry()).rejects.toMatchObject({ retryAt: null });
  expect(fetchMock).toHaveBeenCalledTimes(2);
});

it("does not duplicate a scope lookup while its retry is pending", async () => {
  let finish!: (response: Response) => void;
  const pending = new Promise<Response>((resolve) => {
    finish = resolve;
  });
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(Response.json({ token: "session-token", expires_at: 9999999999 }))
    .mockRejectedValueOnce(new Error("network"))
    .mockReturnValueOnce(pending);
  vi.stubGlobal("fetch", fetchMock);
  const exchange = new LaunchExchange("ticket");
  await expect(exchange.open()).rejects.toBeInstanceOf(LaunchError);
  const first = exchange.retry(),
    second = exchange.retry();
  expect(fetchMock).toHaveBeenCalledTimes(3);
  finish(Response.json({ kind: "database", team_id: "T1", user_id: "U1" }));
  expect(await first).toEqual(await second);
});
