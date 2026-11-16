import { http, HttpResponse, type HttpHandler } from "msw";
import type { FixtureRoute } from "./baselineFixtures";

/** Bind synthetic responses to MSW without evaluating query bodies. */
function mswFixtureHandlers(
  routes: FixtureRoute[],
  observe?: (request: Request) => void | Promise<void>,
): HttpHandler[] {
  return routes.map((route) =>
    http[route.method](route.path, async ({ request }) => {
      await observe?.(request);
      if (route.pending) {
        return new Promise<Response>((resolve) => {
          if (request.signal.aborted) resolve(HttpResponse.error());
          else request.signal.addEventListener("abort", () => resolve(HttpResponse.error()), { once: true });
        });
      }
      return new HttpResponse(JSON.stringify(route.body), {
        status: route.status ?? 200,
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
}

export { mswFixtureHandlers };
