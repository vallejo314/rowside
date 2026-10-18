import { useState, type ReactNode } from "react";
import type { ViewerController } from "./ViewerController";
import type { useStoredViewer } from "./useStoredViewer";
import type { SavedView } from "./contracts";

type SavedViewsProps = {
  viewer: ViewerController;
  stored: ReturnType<typeof useStoredViewer>;
  disabled: boolean;
  canSave: boolean;
  children: (controls: ReactNode, feedback: ReactNode, viewName: string | null) => ReactNode;
};

/** Save the last successful query and its display state, or reopen a private view for this file. */
export function SavedViews({ viewer, stored, disabled, canSave, children }: SavedViewsProps) {
  const [selectedId, setSelectedId] = useState("");
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);
  const selected = stored.data?.views.find((view) => view.id === selectedId);
  const saving = stored.saveView.isPending;
  const deleting = stored.deleteView.isPending;
  const busy = saving || deleting;

  async function save() {
    const definition = viewer.getDefinition();
    if (!definition) return;
    setError(null);
    try {
      const result = await stored.saveView.mutateAsync({
        name: name.trim(),
        definition,
        ...(selected ? { view_id: selected.id, expected_revision: selected.revision } : {}),
      });
      setSelectedId(result.id);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not save the view.");
    }
  }

  async function open(view: SavedView) {
    setError(null);
    const result = await viewer.applyView(view.definition, viewer.getViewState().revision);
    if (result.status === "success") {
      setSelectedId(view.id);
      setName(view.name);
    } else if (result.status === "error") setError(result.message);
    else if (result.status === "conflict") setError("The view changed. Open the saved view again.");
  }

  async function deleteView() {
    if (!selected) return;
    setError(null);
    try {
      await stored.deleteView.mutateAsync({ view_id: selected.id, expected_revision: selected.revision });
      setSelectedId("");
      setName("");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not delete the view.");
    }
  }

  const controls = (
    <div className="saved-views__controls" role="group" aria-label="Saved Views">
      <div className="saved-views__group">
        <label>
          Saved Views
          <select
            aria-label="Saved Views"
            value={selectedId}
            disabled={!stored.data || disabled || busy}
            onChange={(event) => {
              const id = event.target.value;
              const view = stored.data?.views.find((view) => view.id === id);
              if (view) {
                void open(view);
                return;
              }
              setSelectedId("");
              setName("");
              setError(null);
            }}
          >
            <option value="">New View</option>
            {stored.data?.views.map((view) => (
              <option key={view.id} value={view.id}>
                {view.name}
              </option>
            ))}
          </select>
        </label>
      </div>
      <div className="saved-views__group">
        <label>
          View Name
          <input
            aria-label="View Name"
            value={name}
            maxLength={100}
            disabled={!stored.data || disabled || busy}
            onChange={(event) => setName(event.target.value)}
          />
        </label>
        <button
          disabled={!name.trim() || !canSave || !viewer.getDefinition() || disabled || busy}
          title="Save the last successful SQL with the current filters, sorts, and column layout."
          onClick={() => void save()}
        >
          {saving ? "Saving…" : selected ? "Update View" : "Save View"}
        </button>
        {selected && (
          <button className="saved-views__delete" disabled={disabled || busy} onClick={() => void deleteView()}>
            {deleting ? "Deleting…" : "Delete View"}
          </button>
        )}
      </div>
    </div>
  );
  const feedback = (error || stored.error) && (
    <p role="alert" className="viewer__error">
      {error ?? stored.error?.message}
      {stored.error && (
        <>
          {" "}
          <button onClick={() => void stored.retry()}>Retry Saved Views</button>
        </>
      )}
    </p>
  );
  return children(controls, feedback, selected?.name ?? null);
}
