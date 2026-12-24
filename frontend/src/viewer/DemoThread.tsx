/** Local demo shared-view thread preview page mounted at `/demo-thread`. */

import { useEffect, useState } from "react";
import { fetchDemoThreadReplies } from "../api/demoThreadApi";
import type { DemoThreadReply } from "../api/types";

/**
 * Poll `/api/example/shared-replies` every 2 seconds and render links to open each shared view.
 *
 * Keeps at most the latest 100 replies and aborts polling and pending timers on unmount.
 */
function DemoThread() {
  const [replies, setReplies] = useState<DemoThreadReply[]>([]);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function refresh() {
      try {
        const data = await fetchDemoThreadReplies(controller.signal);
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

export { DemoThread };
