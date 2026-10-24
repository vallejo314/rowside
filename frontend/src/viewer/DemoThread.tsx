import { useEffect, useState } from "react";

type Reply = { ts: string; text: string; viewer_path: string };

/** Preview local shared-view replies with links that open the normal viewer. */
function DemoThread() {
  const [replies, setReplies] = useState<Reply[]>([]);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function refresh() {
      try {
        const response = await fetch("/api/example/shared-replies", { signal: controller.signal });
        if (!response.ok) throw new Error("Could not read the example thread.");
        const data: unknown = await response.json();
        if (!Array.isArray(data) || !data.every(_isReply))
          throw new Error("The example thread returned invalid replies.");
        if (!controller.signal.aborted) {
          setReplies(data.slice(-100));
          setError(null);
        }
      } catch (cause) {
        if (!controller.signal.aborted)
          setError(cause instanceof Error ? cause.message : "Could not read the example thread.");
      } finally {
        if (!controller.signal.aborted) timer = setTimeout(() => void refresh(), 2000);
      }
    }
    void refresh();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, []);
  return (
    <main className="viewer viewer--dark">
      <header className="viewer__heading">
        <p className="viewer__eyebrow">EXAMPLE THREAD</p>
        <h1>Shared Views</h1>
        <p className="viewer__description">
          Local reply previews. Open the viewer in another tab, share a private view, and its reply will appear here.
        </p>
        <a href="/" target="_blank" rel="noopener noreferrer">
          Open File Viewer
        </a>
      </header>
      {error && (
        <p className="viewer__error" role="alert">
          {error}
        </p>
      )}
      <section className="demo-thread" aria-label="Thread Replies">
        {!replies.length && <p>No replies yet. Choose Share View in the file viewer.</p>}
        {replies.map((reply) => (
          <article className="demo-thread__reply" key={reply.ts}>
            <strong>{reply.text}</strong>
            <a href={reply.viewer_path} target="_blank" rel="noopener noreferrer">
              Open View
            </a>
          </article>
        ))}
      </section>
    </main>
  );
}

function _isReply(value: unknown): value is Reply {
  if (!value || typeof value !== "object") return false;
  const reply = value as Partial<Reply>;
  return (
    typeof reply.ts === "string" &&
    typeof reply.text === "string" &&
    typeof reply.viewer_path === "string" &&
    /^\/\?shared_view=[a-f0-9]{32}$/.test(reply.viewer_path)
  );
}

export { DemoThread };
