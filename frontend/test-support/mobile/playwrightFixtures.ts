import type { BrowserContext } from "playwright";
import type { FixtureRoute } from "./baselineFixtures.ts";

/** Intercept one fixture context before navigation; unmatched API requests stay blocked. */
async function installPreviewFixtures(
  context: BrowserContext,
  origin: string,
  routes: FixtureRoute[],
  ticket: string,
  token: string,
): Promise<string[]> {
  const blocked: string[] = [];
  let closed = false;
  const closing = new Promise<void>((resolve) =>
    context.once("close", () => {
      closed = true;
      resolve();
    }),
  );
  await context.routeWebSocket("**/*", async (socket) => {
    const url = new URL(socket.url());
    url.protocol = url.protocol === "wss:" ? "https:" : "http:";
    if (url.origin === origin) socket.connectToServer();
    else await socket.close();
  });
  await context.route("**/*", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const reject = async (reason: string) => {
      blocked.push(reason);
      await route.abort("blockedbyclient");
    };
    try {
      if (url.origin !== origin) return await reject(`Remote request blocked: ${url.origin}${url.pathname}`);
      if (url.pathname === "/api" || url.pathname.startsWith("/api/")) {
        const response = routes.find(
          (item) => item.path === url.pathname && item.method === request.method().toLowerCase(),
        );
        if (!response) return await reject(`Unhandled fixture API: ${request.method()} ${url.pathname}`);
        if (url.pathname === "/api/viewer/session" && request.method() === "POST") {
          if (request.postDataJSON()?.ticket !== ticket) return await reject("Unexpected fixture launch ticket");
        } else if (request.headers().authorization !== `Bearer ${token}`) {
          return await reject("Unexpected fixture bearer token");
        }
        if (response.pending) {
          await closing;
          return;
        }
        return await route.fulfill({ status: response.status ?? 200, json: response.body });
      }
      if (!["GET", "HEAD"].includes(request.method())) return await reject("Unexpected fixture asset method");
      // Inspect redirects before the browser can follow them outside fixture routing.
      const response = await route.fetch({ maxRedirects: 0, timeout: 10_000 });
      if (response.status() >= 300 && response.status() < 400)
        return await reject(`Asset redirect blocked: ${url.pathname}`);
      await route.fulfill({ response });
    } catch {
      if (!closed) {
        blocked.push(`Fixture request failed: ${url.pathname}`);
        await route.abort().catch(() => undefined);
      }
    }
  });
  return blocked;
}

export { installPreviewFixtures };
