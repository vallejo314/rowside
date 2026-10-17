import { useEffect, useMemo, useState } from "react";
import { App } from "../App";
import { createHostedApi } from "../api/hostedApi";

type ViewerCredentials = { token: string; expires_at: number };
let launchExchange: Promise<string> | null = null;

/** Exchange the Work Object ticket once, then keep the viewer token in memory. */
export function EmbeddedApp({ ticket }: { ticket: string | null }) {
  const [token, setToken] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const api = useMemo(() => (token ? createHostedApi(token) : null), [token]);

  useEffect(() => {
    if (!ticket) {
      return;
    }
    let active = true;
    void _exchangeTicket(ticket)
      .then((sessionToken) => {
        if (active) setToken(sessionToken);
      })
      .catch(() => {
        if (active) setError("The Slack viewer link expired. Reopen the file card in Slack.");
      });
    return () => {
      active = false;
    };
  }, [ticket]);

  if (api) return <App api={api} />;
  const launchError = ticket ? error : "The Slack viewer link is missing. Reopen the file card in Slack.";
  return (
    <main className="viewer viewer--dark">
      {launchError ? <p role="alert">{launchError}</p> : <p role="status">Opening Slack file…</p>}
    </main>
  );
}

/** Share one promise across React's development effect replay. */
function _exchangeTicket(ticket: string): Promise<string> {
  if (launchExchange === null) {
    launchExchange = fetch("/api/viewer/session", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ticket }),
    }).then(async (response) => {
      if (!response.ok) throw new Error("Viewer launch failed");
      const credentials: ViewerCredentials = await response.json();
      if (typeof credentials.token !== "string" || !credentials.token) throw new Error("Invalid viewer session");
      return credentials.token;
    });
  }
  return launchExchange;
}
