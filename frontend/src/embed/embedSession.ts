/** Remove a launch ticket when the iframe's sandbox permits URL changes. */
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
