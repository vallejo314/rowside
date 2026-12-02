import { baselineRoutes, type BaselineKind, type BaselineTheme, type FixtureRoute } from "./baselineFixtures.ts";

type PreviewScenario = { label: string; kind: BaselineKind; ready: string; fileShared?: boolean };

type PreviewScenarioId = keyof typeof PREVIEW_SCENARIOS;

const PREVIEW_SCENARIOS = {
  file: { label: "File", kind: "file", fileShared: false, ready: '.ag-header-cell[col-id="status"]' },
  "shared-file": { label: "Shared File", kind: "file", ready: '.ag-header-cell[col-id="status"]' },
  database: { label: "Shared Database", kind: "database", ready: '.ag-header-cell[col-id="status"]' },
  workbook: { label: "Workbook Chooser", kind: "workbook", ready: ".workbook-picker .ag-cell" },
  loading: { label: "Opening Session", kind: "file", ready: "text=Opening Rowside…" },
  "query-error": { label: "Query Error", kind: "file", fileShared: false, ready: "text=Fixture query failed." },
  "session-expired": {
    label: "Expired Session",
    kind: "file",
    ready: "text=The Slack viewer link expired. Reopen the Rowside card in Slack.",
  },
} as const satisfies Record<string, PreviewScenario>;

/** Build fresh synthetic responses for the normal embedded launch path. */
function previewRoutes(id: PreviewScenarioId, theme: BaselineTheme, token: string): FixtureRoute[] {
  const scenario: PreviewScenario = PREVIEW_SCENARIOS[id];
  const routes = baselineRoutes(scenario.kind, theme, { fileShared: scenario.fileShared ?? true });
  if (id === "query-error") {
    const run = routes.find((route) => route.path.endsWith("/query/run"))!;
    run.status = 422;
    run.body = { detail: "Fixture query failed." };
  }
  return [
    {
      method: "post",
      path: "/api/viewer/session",
      body: { token, expires_at: 4_000_000_000 },
      ...(id === "loading" ? { pending: true } : {}),
      ...(id === "session-expired" ? { status: 401 } : {}),
    },
    {
      method: "get",
      path: "/api/viewer/session",
      body: {
        team_id: "T-MOBILE",
        user_id: "U-MOBILE",
        ...(scenario.kind === "database" ? { kind: "database" } : { file_id: "F-MOBILE" }),
      },
    },
    ...routes,
  ];
}

export { PREVIEW_SCENARIOS, previewRoutes, type PreviewScenarioId };
