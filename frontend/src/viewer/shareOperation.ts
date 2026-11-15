/** Create a 32-character operation ID for a share attempt. */
function createShareOperationId(): string {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export { createShareOperationId };
