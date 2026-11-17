import { mkdir, writeFile } from "node:fs/promises";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { parseArgs } from "node:util";
import { chromium, type Browser, type Page, type Response as BrowserResponse } from "playwright";
import { mobileContextOptions, mobileProfiles, type MobileProfileId } from "../test-support/mobileProfiles.ts";
import { installPreviewFixtures } from "../test-support/mobile/playwrightFixtures.ts";
import { PREVIEW_SCENARIOS, previewRoutes, type PreviewScenarioId } from "../test-support/mobile/previewScenarios.ts";

type PreviewTarget =
  { mode: "fixture"; scenario: PreviewScenarioId } | { mode: "connected"; scenario: "file" | "thread" };
type PreviewOptions = PreviewTarget & {
  action: "run" | "help" | "list";
  profile: MobileProfileId;
  origin: string;
  smoke: boolean;
  timeout: number;
};
type DemoSource = { kind: "generated" | "slack_file"; filename: string };
// Headed Chromium on Windows can round an emulated DPR of 3 to 3.0000001192092896.
const DPR_TOLERANCE = 1e-6;
const EVIDENCE_DIRECTORY = resolve(import.meta.dirname, "../../.tools/mobile/preview");
const STARTUP =
  "Start Vite in your terminal: pixi run -e dev python -m scripts.web_demo frontend\nFor connected mode: ROWSIDE_STATE_DIRECTORY=data/mobile-demo-state pixi run -e dev demo\nSelect the demo file with ROWSIDE_DEMO_FILE at API startup. Use --url for a different Vite origin.";
const HELP = `Usage: pixi run -e dev mobile-preview [options]
  --list                 List profiles and scenarios without opening a browser
  --mode fixture|connected  Fixture is the default; connected uses the real demo API
  --profile NAME         Default: android-reference
  --scenario NAME        Default: file; connected also supports thread
  --url ORIGIN           Default: http://127.0.0.1:5173 (loopback only)
  --smoke                Run headless, check readiness, then close the browser
  --timeout MS           Startup/smoke deadline, 1000–60000; default 15000
  --help                 Show usage

Close the preview window or press Ctrl+C to close its browser. Services stay running.
Fixture responses are synthetic and do not evaluate SQL. Connected mode uses no interception.
${STARTUP}`;

/** Parse preview options before checking services or opening Chromium. */
function parsePreviewOptions(args: string[]): PreviewOptions {
  const { values } = parseArgs({
    args,
    options: {
      help: { type: "boolean" },
      list: { type: "boolean" },
      smoke: { type: "boolean" },
      mode: { type: "string", default: "fixture" },
      profile: { type: "string", default: "android-reference" },
      scenario: { type: "string", default: "file" },
      url: { type: "string", default: "http://127.0.0.1:5173" },
      timeout: { type: "string", default: "15000" },
    },
  });
  if (values.mode !== "fixture" && values.mode !== "connected") throw new Error("Mode must be fixture or connected");
  if (!Object.hasOwn(mobileProfiles, values.profile)) throw new Error(`Unknown profile: ${values.profile}`);
  let target: PreviewTarget;
  if (values.mode === "fixture") {
    if (!Object.hasOwn(PREVIEW_SCENARIOS, values.scenario))
      throw new Error(`Unknown fixture scenario: ${values.scenario}`);
    target = { mode: "fixture", scenario: values.scenario as PreviewScenarioId };
  } else {
    if (values.scenario !== "file" && values.scenario !== "thread")
      throw new Error(`Unknown connected scenario: ${values.scenario}`);
    target = { mode: "connected", scenario: values.scenario };
  }
  const url = new URL(values.url);
  if (
    !["http:", "https:"].includes(url.protocol) ||
    !["127.0.0.1", "localhost", "[::1]"].includes(url.hostname) ||
    url.username ||
    url.password ||
    url.pathname !== "/" ||
    url.search ||
    url.hash
  ) {
    throw new Error("--url must be a loopback HTTP(S) origin without credentials, a path, or a query");
  }
  const timeout = Number(values.timeout);
  if (!Number.isInteger(timeout) || timeout < 1000 || timeout > 60_000)
    throw new Error("--timeout must be 1000–60000 milliseconds");
  return {
    action: values.help ? "help" : values.list ? "list" : "run",
    profile: values.profile as MobileProfileId,
    origin: url.origin,
    smoke: values.smoke ?? false,
    timeout,
    ...target,
  };
}

/** Run one preview and close only the browser created by this invocation. */
async function runPreview(options: PreviewOptions): Promise<void> {
  let browser: Browser | undefined;
  let interrupted = false;
  let timedOut = false;
  const startup = new AbortController();
  const expiresAt = performance.now() + options.timeout;
  const remaining = () => Math.max(1, Math.ceil(expiresAt - performance.now()));
  const stop = () => {
    interrupted = true;
    startup.abort();
    void browser?.close();
  };
  const deadline = setTimeout(() => {
    timedOut = true;
    startup.abort();
    void browser?.close();
  }, options.timeout);
  process.once("SIGINT", stop);
  process.once("SIGTERM", stop);
  try {
    const ticket = crypto.randomUUID();
    let source: DemoSource | null = null;
    let path: string;
    let ready: string;
    if (options.mode === "fixture") {
      await _checkServer(options, startup.signal);
      path = `/embed/viewer?ticket=${ticket}`;
      ready = PREVIEW_SCENARIOS[options.scenario].ready;
    } else {
      source = await _checkServer(options, startup.signal);
      if (options.scenario === "thread") {
        path = "/demo-thread";
        ready = "text=Shared Views";
      } else {
        path = "/";
        ready = source.filename.toLowerCase().endsWith(".xlsx") ? ".workbook-picker .ag-cell" : ".ag-header-cell";
      }
    }
    if (interrupted || timedOut) throw new Error("Preview startup interrupted or timed out");
    console.log(JSON.stringify({ mode: options.mode, profile: options.profile, scenario: options.scenario, source }));
    browser = await chromium.launch({ headless: options.smoke, timeout: remaining() });
    if (interrupted || timedOut) throw new Error("Preview startup interrupted or timed out");
    const context = await browser.newContext({ ...mobileContextOptions(options.profile), serviceWorkers: "block" });
    const token = `preview-${crypto.randomUUID()}`;
    const blocked =
      options.mode === "fixture"
        ? await installPreviewFixtures(
            context,
            options.origin,
            previewRoutes(options.scenario, "light", token),
            ticket,
            token,
          )
        : [];
    const page = await context.newPage();
    const finished = new Promise<void>((resolve) => {
      browser!.once("disconnected", () => resolve());
      page.once("close", () => resolve());
    });
    page.setDefaultTimeout(remaining());
    const replies =
      options.mode === "connected" && options.scenario === "thread"
        ? _waitForThreadReplies(page, options.origin)
        : null;
    await page.goto(options.origin + path, { waitUntil: "domcontentloaded", timeout: remaining() });
    await page.locator(ready).first().waitFor({ state: "attached" });
    if (replies && !(await replies)) throw new Error("Demo thread replies are unavailable");
    if (blocked.length) throw new Error(blocked.join("; "));
    const metrics = await page.evaluate(() => ({
      width: innerWidth,
      height: innerHeight,
      dpr: devicePixelRatio,
      touchPoints: navigator.maxTouchPoints,
    }));
    const profile = mobileProfiles[options.profile];
    if (
      metrics.width !== profile.viewport.width ||
      metrics.height !== profile.viewport.height ||
      Math.abs(metrics.dpr - profile.deviceScaleFactor) > DPR_TOLERANCE ||
      metrics.touchPoints > 0 !== profile.hasTouch
    )
      throw new Error(
        `Preview context does not match profile ${options.profile}: expected ${JSON.stringify({
          width: profile.viewport.width,
          height: profile.viewport.height,
          dpr: profile.deviceScaleFactor,
          hasTouch: profile.hasTouch,
        })}, received ${JSON.stringify(metrics)}`,
      );
    if (options.smoke && options.mode === "fixture") {
      const name = `${options.profile}-${options.scenario}-${crypto.randomUUID()}`;
      await mkdir(EVIDENCE_DIRECTORY, { recursive: true });
      await page.screenshot({ path: resolve(EVIDENCE_DIRECTORY, `${name}.png`) });
      await writeFile(
        resolve(EVIDENCE_DIRECTORY, `${name}.json`),
        JSON.stringify(
          {
            mode: options.mode,
            profile: options.profile,
            scenario: options.scenario,
            browserVersion: browser.version(),
            metrics,
          },
          null,
          2,
        ) + "\n",
      );
    }
    if (interrupted || timedOut) throw new Error("Preview startup interrupted or timed out");
    clearTimeout(deadline);
    console.log(`Preview ready: ${options.mode} / ${options.profile} / ${options.scenario}`);
    if (!options.smoke) {
      console.log("Close the preview window or press Ctrl+C when finished.");
      await finished;
    }
  } catch (error) {
    if (!interrupted) throw timedOut ? new Error(`Preview exceeded its ${options.timeout}ms deadline`) : error;
  } finally {
    clearTimeout(deadline);
    process.removeListener("SIGINT", stop);
    process.removeListener("SIGTERM", stop);
    await browser?.close();
  }
}

/** Execute the CLI without starting or changing the user's demo services. */
async function main(args = process.argv.slice(2)): Promise<number> {
  try {
    const options = parsePreviewOptions(args);
    if (options.action === "help") console.log(HELP);
    else if (options.action === "list") {
      console.log("Profiles:");
      for (const [id, profile] of Object.entries(mobileProfiles))
        console.log(`  ${id}: ${profile.label} (${profile.viewport.width}×${profile.viewport.height})`);
      console.log("Fixture Scenarios:");
      for (const [id, scenario] of Object.entries(PREVIEW_SCENARIOS)) console.log(`  ${id}: ${scenario.label}`);
      console.log("Connected Scenarios: file, thread");
    } else await runPreview(options);
    return 0;
  } catch (error) {
    console.error(error instanceof Error ? error.message : String(error));
    return 1;
  }
}

function _waitForThreadReplies(page: Page, origin: string): Promise<boolean> {
  return new Promise((resolve) => {
    let settled = false;
    const finish = (ready: boolean) => {
      if (settled) return;
      settled = true;
      page.removeListener("response", observe);
      page.removeListener("close", closed);
      resolve(ready);
    };
    const closed = () => finish(false);
    const observe = async (response: BrowserResponse) => {
      if (response.url() !== `${origin}/api/example/shared-replies` || response.request().method() !== "GET") return;
      if (!response.ok()) {
        finish(false);
        return;
      }
      try {
        finish(Array.isArray(await response.json()));
      } catch {
        // A Vite reload can discard the body; the component already polls for another response.
      }
    };
    page.on("response", observe);
    page.once("close", closed);
  });
}

function _checkServer(options: PreviewOptions & { mode: "fixture" }, signal: AbortSignal): Promise<null>;
function _checkServer(options: PreviewOptions & { mode: "connected" }, signal: AbortSignal): Promise<DemoSource>;
async function _checkServer(options: PreviewOptions, signal: AbortSignal): Promise<DemoSource | null> {
  try {
    const response = await fetch(options.origin, {
      redirect: "error",
      signal: AbortSignal.any([signal, AbortSignal.timeout(5000)]),
    });
    if (!response.ok || !/id=["']root["']/.test(await response.text())) throw new Error("Not a Rowside frontend");
    if (options.mode === "fixture") return null;
    const sourceResponse = await fetch(`${options.origin}/api/example/source`, {
      redirect: "error",
      signal: AbortSignal.any([signal, AbortSignal.timeout(5000)]),
    });
    const source: unknown = await sourceResponse.json();
    if (
      !sourceResponse.ok ||
      typeof source !== "object" ||
      source === null ||
      !("filename" in source) ||
      typeof source.filename !== "string" ||
      !("kind" in source) ||
      !["generated", "slack_file"].includes(String(source.kind))
    )
      throw new Error("Demo source unavailable");
    return source as DemoSource;
  } catch {
    throw new Error(`Rowside ${options.mode} preview is not ready at ${options.origin}.\n${STARTUP}`);
  }
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) process.exitCode = await main();

export { main, parsePreviewOptions, runPreview, type PreviewOptions };
