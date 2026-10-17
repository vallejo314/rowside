import { describe, expect, it } from "vitest";
import { ExpiredResultError, EXPIRED_RESULT_MESSAGE, readMetadataResponse, readQueryResponse } from "./responses";

describe("API response errors", () => {
  it("keeps metadata's 410 detail and query's expired-result identity distinct", async () => {
    const response = () => new Response(JSON.stringify({ detail: "Metadata lease expired" }), { status: 410 });
    await expect(readMetadataResponse(response())).rejects.toThrow("Metadata lease expired");
    await expect(readMetadataResponse(response())).rejects.not.toBeInstanceOf(ExpiredResultError);
    await expect(readQueryResponse(response())).rejects.toBeInstanceOf(ExpiredResultError);
    await expect(readQueryResponse(response())).rejects.toThrow(EXPIRED_RESULT_MESSAGE);
  });

  it("retains each decoder's fallback message", async () => {
    await expect(readMetadataResponse(new Response("unavailable", { status: 503 }))).rejects.toThrow(
      "Metadata request failed (503).",
    );
    await expect(readQueryResponse(new Response("unavailable", { status: 503 }))).rejects.toThrow(
      "SQL request failed (503).",
    );
    await expect(readQueryResponse(new Response("missing", { status: 404 }))).rejects.toThrow(
      "The SQL API is unavailable.",
    );
  });
});
