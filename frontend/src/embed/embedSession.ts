/** Launch-URL ticket extraction keeping one-time Slack tickets out of browser history. */

/**
 * Extract the `ticket` query parameter from `currentUrl` and remove it via `replaceUrl`.
 *
 * Ignores errors thrown by `replaceUrl` when an opaque-origin Slack iframe
 * sandbox blocks `history.replaceState`. Returns `null` if no `ticket`
 * parameter is present.
 */
function takeLaunchTicket(currentUrl: string, replaceUrl: (path: string) => void): string | null {
  const url = new URL(currentUrl);
  const ticket = url.searchParams.get("ticket");
  url.searchParams.delete("ticket");
  try {
    replaceUrl(`${url.pathname}${url.search}${url.hash}`);
  } catch {
    // Slack's opaque-origin sandbox can reject history URL changes.
  }
  return ticket;
}

export { takeLaunchTicket };
