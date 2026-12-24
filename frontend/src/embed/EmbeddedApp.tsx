/**
 * Slack iframe entry component handling launch exchange and file-vs-database routing.
 */

import { useEffect, useMemo, useState } from "react";
import { Button, MantineProvider } from "@mantine/core";
import { App } from "../App";
import { createHostedApi } from "../api/hostedApi";
import { DatabaseReader } from "./DatabaseReader";
import { LaunchExchange, LaunchError, type ViewerLaunch } from "./LaunchExchange";

type EmbeddedAppProps = { ticket: string | null; reference?: string | null };

let launchExchange: { ticket: string | null; reference: string | null; exchange: LaunchExchange } | null = null;

/**
 * Mount an embedded Slack viewer session for `ticket` and/or `reference`, remounting if either changes.
 *
 * Shares one `LaunchExchange` across React Strict Mode effect replays and keeps
 * the bearer token in memory. Renders a `Retry Opening` button disabled until
 * `LaunchError.retryAt` when a failure is retryable.
 */
function EmbeddedApp({ ticket, reference = null }: EmbeddedAppProps) {
  return <EmbeddedLaunch key={JSON.stringify([ticket, reference])} ticket={ticket} reference={reference} />;
}

/** Open or resume a scoped session and keep its bearer in memory. */
function EmbeddedLaunch({ ticket, reference = null }: EmbeddedAppProps) {
  const [launch, setLaunch] = useState<ViewerLaunch | null>(null);
  const [error, setError] = useState<LaunchError | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [retryNow, setRetryNow] = useState(0);
  const exchange = useMemo(() => (ticket || reference ? _exchangeFor(ticket, reference) : null), [ticket, reference]);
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

  if (api) return <App api={api} embedded recovery={launch?.recovery} />;
  if (launch?.source === "database")
    return <DatabaseReader token={launch.token} scope={launch.scope} recovery={launch.recovery} />;
  const launchError =
    ticket || reference ? error?.message : "The Slack viewer link is missing. Reopen the Rowside card in Slack.";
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

/** Share the current launch attempt across Strict Mode effect replay. */
function _exchangeFor(ticket: string | null, reference: string | null): LaunchExchange {
  if (launchExchange?.ticket === ticket && launchExchange.reference === reference) return launchExchange.exchange;
  const exchange = new LaunchExchange(ticket, reference);
  launchExchange = { ticket, reference, exchange };
  return exchange;
}

export { EmbeddedApp };
