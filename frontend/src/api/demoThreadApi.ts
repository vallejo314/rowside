import type { DemoThreadReply } from "./types";

/** Read local thread replies with checked viewer paths. */
async function fetchDemoThreadReplies(signal?: AbortSignal): Promise<DemoThreadReply[]> {
  const response = await fetch("/api/example/shared-replies", { signal });
  if (!response.ok) throw new Error("Could not read the example thread.");
  const data: unknown = await response.json();
  if (!Array.isArray(data) || !data.every(_isReply)) throw new Error("The example thread returned invalid replies.");
  return data;
}

function _isReply(value: unknown): value is DemoThreadReply {
  if (!value || typeof value !== "object") return false;
  const reply = value as Partial<DemoThreadReply>;
  return (
    typeof reply.ts === "string" &&
    typeof reply.text === "string" &&
    typeof reply.viewer_path === "string" &&
    /^\/\?shared_view=[a-f0-9]{32}$/.test(reply.viewer_path)
  );
}

export { fetchDemoThreadReplies };
