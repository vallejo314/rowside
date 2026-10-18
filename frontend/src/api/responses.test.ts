import { describe, expect, it } from "vitest";
import {
  ExpiredResultError,
  EXPIRED_RESULT_MESSAGE,
  readExportLink,
  readMetadataResponse,
  readQueryResponse,
} from "./responses";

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

  it("explains an older backend rejecting the Excel export format", async () => {
    const response = new Response(
      JSON.stringify({
        detail: [
          {
            type: "literal_error",
            loc: ["path", "format"],
            msg: "Input should be 'csv' or 'parquet'",
            input: "xlsx",
            ctx: { expected: "'csv' or 'parquet'" },
          },
        ],
      }),
      { status: 422 },
    );

    await expect(readExportLink(response)).rejects.toThrow(
      "Restart hosted-demo to enable this export format, then reopen the file card.",
    );
  });

  it("preserves Excel content-limit errors", async () => {
    const message = "An Excel cell supports at most 32,767 characters. Shorten the values or use CSV or Parquet.";
    const response = new Response(JSON.stringify({ detail: message }), { status: 422 });

    await expect(readExportLink(response)).rejects.toThrow(message);
  });

  it("does not mistake a rejected request body for an unsupported export format", async () => {
    const response = new Response(JSON.stringify({ detail: [{ type: "literal_error", loc: ["body", "format"] }] }), {
      status: 422,
    });

    await expect(readExportLink(response)).rejects.toThrow("SQL request failed (422).");
  });
});
