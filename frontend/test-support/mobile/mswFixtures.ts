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
      return new HttpResponse(JSON.stringify(route.body), { headers: { "Content-Type": "application/json" } });
    }),
  );
}

export { mswFixtureHandlers };
