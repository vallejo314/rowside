/** Random idempotency-key generator for Slack view-sharing requests. */

/** Generate a 32-character lowercase hex operation ID using `crypto.getRandomValues`. */
function createShareOperationId(): string {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export { createShareOperationId };
