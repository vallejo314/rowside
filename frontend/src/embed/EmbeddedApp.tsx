import { useEffect, useMemo, useState } from "react";
import { App } from "../App";
import { createHostedApi } from "../api/hostedApi";
import { DatabaseReader } from "./DatabaseReader";

type ViewerCredentials = { token: string; expires_at: number };
type ViewerLaunch = { token: string; source: "file" | "database" };
let launchExchange: { ticket: string; promise: Promise<ViewerLaunch> } | null = null;

/** Retire the current viewer immediately when its launch ticket changes or disappears. */
function EmbeddedApp({ ticket }: { ticket: string | null }) {
  return <EmbeddedLaunch key={ticket} ticket={ticket} />;
}

/** Exchange the Work Object ticket once, then keep the viewer token in memory. */
function EmbeddedLaunch({ ticket }: { ticket: string | null }) {
  const [launch, setLaunch] = useState<ViewerLaunch | null>(null);
  const [error, setError] = useState<string | null>(null);
  const api = useMemo(() => (launch?.source === "file" ? createHostedApi(launch.token) : null), [launch]);

  useEffect(() => {
    if (!ticket) {
      return;
    }
    let active = true;
    void _exchangeTicket(ticket)
      .then((session) => {
        if (active) setLaunch(session);
      })
      .catch(() => {
        if (active) setError("The Slack viewer link expired. Reopen the Rowside card in Slack.");
      });
    return () => {
      active = false;
    };
  }, [ticket]);

  if (api) return <App api={api} />;
  if (launch?.source === "database") return <DatabaseReader token={launch.token} />;
  const launchError = ticket ? error : "The Slack viewer link is missing. Reopen the Rowside card in Slack.";
  return (
    <main className="viewer viewer--dark">
      {launchError ? <p role="alert">{launchError}</p> : <p role="status">Opening Rowside…</p>}
    </main>
  );
}

/** Share one promise across React's development effect replay. */
function _exchangeTicket(ticket: string): Promise<ViewerLaunch> {
  if (launchExchange?.ticket === ticket) return launchExchange.promise;
  const promise: Promise<ViewerLaunch> = fetch("/api/viewer/session", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ticket }),
  }).then(async (response) => {
    if (!response.ok) throw new Error("Viewer launch failed");
    const credentials: ViewerCredentials = await response.json();
    if (typeof credentials.token !== "string" || !credentials.token) throw new Error("Invalid viewer session");
    const scopeResponse = await fetch("/api/viewer/session", {
      headers: { Authorization: `Bearer ${credentials.token}` },
    });
    if (!scopeResponse.ok) throw new Error("Viewer session expired");
    const scope: { kind?: string; file_id?: string } = await scopeResponse.json();
    if (scope.kind === "database") return { token: credentials.token, source: "database" };
    if (typeof scope.file_id === "string") return { token: credentials.token, source: "file" };
    throw new Error("Unknown viewer source");
  });
  launchExchange = { ticket, promise };
  return promise;
}

export { EmbeddedApp };
