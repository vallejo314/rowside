/** Two-slot result region separating query feedback banners from result controls and views. */

import { type ReactNode } from "react";

type ResultAreaProps = {
  feedback: ReactNode;
  children: ReactNode;
};

/** Render query `feedback` and result `children` in distinct slots, or `null` when both are empty. */
function ResultArea({ feedback, children }: ResultAreaProps) {
  if (!feedback && !children) return null;

  return (
    <section className="viewer__result-area" aria-label="Query result status and actions">
      {feedback && <div className="viewer__result-feedback">{feedback}</div>}
      {children && <div className="viewer__result-content">{children}</div>}
    </section>
  );
}

export { ResultArea };
