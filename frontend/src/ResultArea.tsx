import { type ReactNode } from "react";

type ResultAreaProps = {
  feedback: ReactNode;
  children: ReactNode;
};

/** Keep query feedback and result actions in separate slots. */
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
