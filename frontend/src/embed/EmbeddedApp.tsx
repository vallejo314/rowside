import { useEffect, useMemo, useState } from "react";
import { Button, MantineProvider } from "@mantine/core";
import { App } from "../App";
import { createHostedApi } from "../api/hostedApi";
import { DatabaseReader } from "./DatabaseReader";
import { LaunchExchange, LaunchError, type ViewerLaunch } from "./LaunchExchange";

let launchExchange: { ticket: string; exchange: LaunchExchange } | null = null;

/** Retire the current viewer immediately when its launch ticket changes or disappears. */
function EmbeddedApp({ ticket }: { ticket: string | null }) {
  return <EmbeddedLaunch key={ticket} ticket={ticket} />;
}

/** Exchange the Work Object ticket once, then keep the viewer token in memory. */
function EmbeddedLaunch({ ticket }: { ticket: string | null }) {
  const [launch, setLaunch] = useState<ViewerLaunch | null>(null);
  const [error, setError] = useState<LaunchError | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [retryNow, setRetryNow] = useState(0);
  const exchange = useMemo(() => (ticket ? _exchangeFor(ticket) : null), [ticket]);
  const api = useMemo(() => (launch?.source === "file" ? createHostedApi(launch.token) : null), [launch]);

  useEffect(() => {
    if (!exchange) {
      return;
    }
    let active = true;
    void (attempt === 0 ? exchange.open() : exchange.retry())
      .then((session) => {
        if (active) setLaunch(session);
      })
      .catch((cause: unknown) => {
        if (active) {
          setRetryNow(Date.now());
          setError(
            cause instanceof LaunchError
              ? cause
              : new LaunchError("The viewer could not be opened. Reopen the Rowside card in Slack."),
          );
        }
      });
    return () => {
      active = false;
    };
  }, [exchange, attempt]);

  useEffect(() => {
    if (error?.retryAt == null || error.retryAt <= retryNow) return;
    const timer = setTimeout(() => setRetryNow(Date.now()), Math.max(0, error.retryAt - Date.now()));
    return () => clearTimeout(timer);
  }, [error, retryNow]);

  if (api) return <App api={api} embedded />;
  if (launch?.source === "database") return <DatabaseReader token={launch.token} />;
  const launchError = ticket ? error?.message : "The Slack viewer link is missing. Reopen the Rowside card in Slack.";
  return (
    <MantineProvider forceColorScheme="dark">
      <main className="viewer viewer--dark">
        {launchError ? (
          <p role="alert">
            {launchError}{" "}
            {error?.retryAt != null && (
              <Button
                variant="subtle"
                disabled={error.retryAt > retryNow}
                onClick={() => {
                  setError(null);
                  setAttempt((value) => value + 1);
                }}
              >
                Retry Opening
              </Button>
            )}
          </p>
        ) : (
          <p role="status">Opening Rowside…</p>
        )}
      </main>
    </MantineProvider>
  );
}

/** Keep the latest ticket's exchange across Strict Mode effect replay. */
function _exchangeFor(ticket: string): LaunchExchange {
  if (launchExchange?.ticket === ticket) return launchExchange.exchange;
  const exchange = new LaunchExchange(ticket);
  launchExchange = { ticket, exchange };
  return exchange;
}

export { EmbeddedApp };
