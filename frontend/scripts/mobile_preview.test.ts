import { execFile } from "node:child_process";
import { resolve } from "node:path";
import { promisify } from "node:util";
import { setTimeout as delay } from "node:timers/promises";
import { chromium } from "playwright";
import { createServer, type ViteDevServer } from "vite";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { baselineRoutes } from "../test-support/mobile/baselineFixtures";
import { installPreviewFixtures } from "../test-support/mobile/playwrightFixtures";
import { PREVIEW_SCENARIOS, previewRoutes, type PreviewScenarioId } from "../test-support/mobile/previewScenarios";
import { main, parsePreviewOptions } from "./mobile_preview";

const execFileAsync = promisify(execFile);

afterEach(() => vi.restoreAllMocks());

it.each([
  ["--mode", "unknown"],
  ["--profile", "unknown"],
  ["--scenario", "unknown"],
  ["--mode", "connected", "--scenario", "database"],
  ["--url", "https://example.com"],
  ["--url", "http://user:secret@localhost:5173"],
  ["--url", "http://localhost:5173/embed/viewer"],
  ["--timeout", "0"],
  ["--timeout", "60001"],
  ["--unknown"],
])("rejects invalid preview options %j", (...args) => {
  expect(() => parsePreviewOptions(args)).toThrow();
});

it("lists profiles and scenarios without contacting a server", async () => {
  const log = vi.spyOn(console, "log").mockImplementation(() => {});
  const fetcher = vi.spyOn(globalThis, "fetch");
  expect(await main(["--list", "--url", "http://127.0.0.1:1"])).toBe(0);
  expect(log.mock.calls.flat().join("\n")).toContain("narrow-stress");
  expect(log.mock.calls.flat().join("\n")).toContain("session-expired");
  expect(fetcher).not.toHaveBeenCalled();
});

it("reports missing services and the user startup commands", async () => {
  const error = vi.spyOn(console, "error").mockImplementation(() => {});
  expect(await main(["--smoke", "--url", "http://127.0.0.1:1", "--timeout", "1000"])).toBe(1);
  expect(error.mock.calls.flat().join("\n")).toContain("not ready");
  expect(error.mock.calls.flat().join("\n")).toContain("scripts.web_demo frontend");
});

it("does not launch a browser after interruption during readiness", async () => {
  const launch = vi.spyOn(chromium, "launch");
  vi.spyOn(globalThis, "fetch").mockImplementationOnce(async () => {
    process.emit("SIGINT");
    return new Response('<div id="root"></div>');
  });
  expect(await main(["--smoke"])).toBe(0);
  expect(launch).not.toHaveBeenCalled();
});

it("cancels sequential readiness requests at the shared deadline", async () => {
  let completed = 0;
  vi.spyOn(console, "error").mockImplementation(() => {});
  const launch = vi.spyOn(chromium, "launch");
  const fetcher = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    await delay(850, undefined, { signal: init?.signal ?? undefined });
    completed++;
    return String(input).endsWith("/source")
      ? Response.json({ kind: "generated", filename: "fixture.parquet" })
      : new Response('<div id="root"></div>');
  });
  expect(await main(["--smoke", "--mode", "connected", "--timeout", "1000"])).toBe(1);
  expect(fetcher).toHaveBeenCalledTimes(2);
  expect(completed).toBe(1);
  expect(launch).not.toHaveBeenCalled();
});

it("gives browser launch only the remaining startup budget", async () => {
  vi.spyOn(console, "log").mockImplementation(() => {});
  vi.spyOn(console, "error").mockImplementation(() => {});
  vi.spyOn(globalThis, "fetch").mockImplementationOnce(async () => {
    await delay(700);
    return new Response('<div id="root"></div>');
  });
  const launch = vi.spyOn(chromium, "launch").mockRejectedValueOnce(new Error("Test launch refusal"));
  expect(await main(["--smoke", "--timeout", "1000"])).toBe(1);
  expect(launch.mock.calls[0][0]?.timeout).toBeGreaterThan(0);
  expect(launch.mock.calls[0][0]?.timeout).toBeLessThan(500);
});

it("closes a browser returned after interruption without opening a context", async () => {
  vi.spyOn(console, "log").mockImplementation(() => {});
  vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(new Response('<div id="root"></div>'));
  const browser = { close: vi.fn(async () => {}), newContext: vi.fn() };
  vi.spyOn(chromium, "launch").mockImplementationOnce(async () => {
    process.emit("SIGINT");
    return browser as unknown as Awaited<ReturnType<typeof chromium.launch>>;
  });
  expect(await main(["--smoke"])).toBe(0);
  expect(browser.close).toHaveBeenCalledOnce();
  expect(browser.newContext).not.toHaveBeenCalled();
});

describe("preview against an isolated test-owned Vite server", () => {
  let server: ViteDevServer;
  let origin: string;
  const apiRequests: string[] = [];
  let threadMode: "ok" | "failed" | "pending" = "ok";

  beforeAll(async () => {
    const routes = baselineRoutes("file", "light", { fileShared: false });
    server = await createServer({
      configFile: resolve(import.meta.dirname, "../vite.config.ts"),
      root: resolve(import.meta.dirname, ".."),
      cacheDir: resolve(import.meta.dirname, "../../.tools/mobile/preview-test-vite"),
      logLevel: "error",
      server: { host: "127.0.0.1", port: 0, strictPort: false },
      plugins: [
        {
          name: "preview-test-http-fixtures",
          configureServer(vite) {
            vite.middlewares.use((request, response, next) => {
              const path = new URL(request.url ?? "/", "http://fixture.local").pathname;
              if (path === "/preview-blank") {
                response.setHeader("Content-Type", "text/html");
                response.end("<!doctype html><html><head><title>Fixture guard test</title></head><body></body></html>");
                return;
              }
              if (path === "/preview-redirect") {
                response.writeHead(302, { Location: "/api/example/source" });
                response.end();
                return;
              }
              if (!path.startsWith("/api/")) return next();
              apiRequests.push(`${request.method} ${path}`);
              if (path === "/api/example/shared-replies" && threadMode !== "ok") {
                request.resume();
                if (threadMode === "failed") {
                  response.writeHead(500, { "Content-Type": "application/json" });
                  response.end(JSON.stringify({ detail: "Synthetic thread failure" }));
                }
                return;
              }
              const route = routes.find(
                (item) =>
                  item.method.toUpperCase() === request.method &&
                  item.path === path.replace("/api/example", "/api/viewer"),
              );
              const body =
                path === "/api/example/source"
                  ? { kind: "generated", filename: "preview-fixture.parquet" }
                  : path === "/api/example/shared-replies"
                    ? []
                    : route?.body;
              request.resume();
              response.setHeader("Content-Type", "application/json");
              response.statusCode = body === undefined ? 404 : 200;
              response.end(JSON.stringify(body ?? { detail: "Test route is not modeled" }));
            });
          },
        },
      ],
    });
    await server.listen();
    const address = server.httpServer?.address();
    if (!address || typeof address === "string") throw new Error("Test server has no TCP address");
    origin = `http://127.0.0.1:${address.port}`;
  }, 30_000);
  beforeEach(() => {
    apiRequests.length = 0;
    threadMode = "ok";
    vi.spyOn(console, "log").mockImplementation(() => {});
  });
  afterAll(async () => {
    await server?.close();
  });

  it.each(Object.keys(PREVIEW_SCENARIOS) as PreviewScenarioId[])(
    "opens fixture %s through the normal embedded entry",
    async (scenario) => {
      expect(await main(["--smoke", "--url", origin, "--scenario", scenario, "--timeout", "25000"])).toBe(0);
      expect(apiRequests).toEqual([]);
      expect((await fetch(origin)).ok).toBe(true);
    },
    30_000,
  );

  it.each(["file", "thread"])(
    "uses real HTTP requests without interception in connected %s",
    async (scenario) => {
      const log = vi.mocked(console.log);
      expect(
        await main(["--smoke", "--mode", "connected", "--scenario", scenario, "--url", origin, "--timeout", "25000"]),
      ).toBe(0);
      expect(apiRequests).toContain("GET /api/example/source");
      expect(apiRequests).toContain(
        scenario === "file" ? "POST /api/example/query/run" : "GET /api/example/shared-replies",
      );
      expect(log.mock.calls.flat().join("\n")).toContain("preview-fixture.parquet");
      expect((await fetch(origin)).ok).toBe(true);
    },
    30_000,
  );

  it("runs directly under Node with a selected profile and closes its browser", async () => {
    const output = await execFileAsync(
      process.execPath,
      [
        resolve(import.meta.dirname, "mobile_preview.ts"),
        "--smoke",
        "--scenario",
        "database",
        "--profile",
        "narrow-stress",
        "--url",
        origin,
        "--timeout",
        "25000",
      ],
      { timeout: 30_000 },
    );
    expect(output.stdout).toContain("Preview ready: fixture / narrow-stress / database");
    expect(apiRequests).toEqual([]);
    expect((await fetch(origin)).ok).toBe(true);
  }, 35_000);

  it("waits for the next thread poll if a reload makes the first response body unreadable", async () => {
    const launch = chromium.launch.bind(chromium);
    let unreadable = false;
    vi.spyOn(chromium, "launch").mockImplementationOnce(async (options) => {
      const browser = await launch(options);
      const newContext = browser.newContext.bind(browser);
      vi.spyOn(browser, "newContext").mockImplementationOnce(async (contextOptions) => {
        const context = await newContext(contextOptions);
        context.on("page", (page) =>
          page.on("response", (response) => {
            if (!unreadable && response.url().endsWith("/api/example/shared-replies")) {
              unreadable = true;
              vi.spyOn(response, "json").mockRejectedValueOnce(new Error("Response body was lost during navigation"));
            }
          }),
        );
        return context;
      });
      return browser;
    });
    expect(
      await main(["--smoke", "--mode", "connected", "--scenario", "thread", "--url", origin, "--timeout", "25000"]),
    ).toBe(0);
    expect(unreadable).toBe(true);
    expect(
      apiRequests.filter((request) => request === "GET /api/example/shared-replies").length,
    ).toBeGreaterThanOrEqual(2);
  }, 30_000);

  it.each([
    { dpr: 3.0000001192092896, expected: 0 },
    { dpr: 3.25, expected: 1 },
  ])(
    "checks reported DPR $dpr without rejecting browser rounding",
    async ({ dpr, expected }) => {
      const error = vi.spyOn(console, "error").mockImplementation(() => {});
      const launch = chromium.launch.bind(chromium);
      vi.spyOn(chromium, "launch").mockImplementationOnce(async (options) => {
        const browser = await launch(options);
        const newContext = browser.newContext.bind(browser);
        vi.spyOn(browser, "newContext").mockImplementationOnce(async (contextOptions) => {
          const context = await newContext(contextOptions);
          await context.addInitScript((reportedDpr) => {
            Object.defineProperty(window, "devicePixelRatio", { get: () => reportedDpr });
          }, dpr);
          return context;
        });
        return browser;
      });
      expect(await main(["--smoke", "--url", origin, "--timeout", "25000"])).toBe(expected);
      if (expected !== 0) {
        expect(error.mock.calls.flat().join("\n")).toContain('"dpr":3.25');
        expect(error.mock.calls.flat().join("\n")).toContain('"dpr":3,');
      }
    },
    30_000,
  );

  it.each(["failed", "pending"] as const)(
    "fails connected thread smoke when replies are %s",
    async (mode) => {
      threadMode = mode;
      vi.spyOn(console, "error").mockImplementation(() => {});
      expect(
        await main(["--smoke", "--mode", "connected", "--scenario", "thread", "--url", origin, "--timeout", "3000"]),
      ).toBe(1);
      expect(apiRequests).toContain("GET /api/example/shared-replies");
      expect((await fetch(origin)).ok).toBe(true);
    },
    10_000,
  );

  it("blocks unhandled APIs, remote origins and redirects without reaching the API", async () => {
    const browser = await chromium.launch({ headless: true });
    try {
      const context = await browser.newContext({ serviceWorkers: "block" });
      const blocked = await installPreviewFixtures(
        context,
        origin,
        previewRoutes("file", "light", "synthetic-token"),
        "synthetic-ticket",
        "synthetic-token",
      );
      const page = await context.newPage();
      await page.goto(`${origin}/preview-blank`);
      for (const url of [`${origin}/api/unhandled`, "http://127.0.0.1:1/remote", `${origin}/preview-redirect`]) {
        expect(
          await page.evaluate(async (target) => {
            try {
              await fetch(target);
              return "allowed";
            } catch {
              return "blocked";
            }
          }, url),
        ).toBe("blocked");
      }
      expect(blocked).toHaveLength(3);
      expect(apiRequests).toEqual([]);
    } finally {
      await browser.close();
    }
  }, 30_000);
});
