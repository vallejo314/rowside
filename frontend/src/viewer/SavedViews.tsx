import { useCallback, useEffect, useRef, useState, useSyncExternalStore, type ReactNode } from "react";
import { Button, Menu, TextInput } from "@mantine/core";
import type { ViewerController } from "./ViewerController";
import type { useStoredViewer } from "./useStoredViewer";
import type { SavedView, ViewOperationOutcome } from "./types";
import { ShareViewMenu } from "./ShareViewMenu";
import { createShareOperationId } from "./shareOperation";
import { ControlSelect } from "./ControlSelect";
import classes from "./SavedViews.module.css";

type SavedViewRenderContext = {
  controls: ReactNode;
  feedback: ReactNode;
  viewName: string | null;
};

type SavedViewsProps = {
  viewer: ViewerController;
  stored: ReturnType<typeof useStoredViewer>;
  disabled: boolean;
  canSave: boolean;
  children: (context: SavedViewRenderContext) => ReactNode;
};

/**
 * Manage saved-view drafts and actions. The caller places controls and feedback.
 * Name and share drafts belong to the selected record revision. ViewerController
 * owns active identity and successful query state. SavedViews reuses a share
 * attempt ID for identical signatures. A changed selected ID, revision, or
 * trimmed share name starts a new attempt. Success clears the attempt.
 */
function SavedViews({ viewer, stored, disabled, canSave, children }: SavedViewsProps) {
  const { activeView: selected } = useSyncExternalStore(viewer.subscribe, viewer.getSnapshot);
  const key = selected ? `${selected.kind}:${selected.id}:${selected.revision}` : "new";
  const [nameDraft, setNameDraft] = useState<{ key: string; value: string } | null>(null);
  const name = nameDraft?.key === key ? nameDraft.value : (selected?.name ?? "");
  const [shareNameDraft, setShareNameDraft] = useState<{ key: string; value: string } | null>(null);
  const shareName = shareNameDraft?.key === key ? shareNameDraft.value : (selected?.name ?? "");
  const [error, setError] = useState<{ message: string; shareKey?: string } | null>(null);
  const [shareDialogKey, setShareDialogKey] = useState<string | null>(null);
  const reportShareDialog = useCallback((open: boolean) => setShareDialogKey(open ? key : null), [key]);
  const [opening, setOpening] = useState(false);
  const [shareAttempt, setShareAttempt] = useState<{ signature: string; id: string } | null>(null);
  const selector = useRef<HTMLInputElement>(null);
  const actionMenuTrigger = useRef<HTMLButtonElement>(null);
  const actionMenuDropdown = useRef<HTMLDivElement>(null);
  const [focusRequest, setFocusRequest] = useState(0);
  const completedFocusRequest = useRef(0);
  const busy =
    opening ||
    stored.saveView.isPending ||
    stored.deleteView.isPending ||
    stored.shareView.isPending ||
    stored.copyToPrivate.isPending ||
    stored.updateShared.isPending;

  useEffect(() => {
    if (focusRequest === completedFocusRequest.current || disabled || busy) return;
    completedFocusRequest.current = focusRequest;
    // Preserve focus moved elsewhere while the mutation was pending.
    if (
      document.activeElement === document.body ||
      document.activeElement === actionMenuTrigger.current ||
      actionMenuDropdown.current?.contains(document.activeElement)
    )
      selector.current?.focus();
  }, [focusRequest, disabled, busy]);

  function showOutcome(result: ViewOperationOutcome, shareKey?: string) {
    if (result.status === "error") setError({ message: result.message, shareKey });
    else if (result.status === "conflict")
      setError({ message: "The view changed. Open it again before continuing.", shareKey });
  }

  async function save() {
    setError(null);
    showOutcome(
      await viewer.saveView(
        (active, title, definition) =>
          active?.kind === "shared"
            ? stored.updateShared.mutateAsync({
                name: title,
                definition,
                view_id: active.id,
                expected_revision: active.revision,
              })
            : stored.saveView.mutateAsync({
                name: title,
                definition,
                ...(active ? { view_id: active.id, expected_revision: active.revision } : {}),
              }),
        name.trim(),
      ),
    );
  }

  async function open(view: SavedView) {
    setError(null);
    setOpening(true);
    const revision = viewer.getSnapshot().revision;
    try {
      const target = view.kind === "shared" && stored.getShared ? await stored.getShared(view.id) : null;
      const result =
        target?.view === null
          ? await viewer.openDeletedView(target.source, revision)
          : await viewer.applySavedView(target?.view ?? view, revision);
      showOutcome(result);
    } catch (cause) {
      setError({ message: _message(cause) });
    } finally {
      setOpening(false);
    }
  }

  async function share(shareName: string): Promise<boolean> {
    if (!selected) return false;
    setError(null);
    const signature = JSON.stringify([selected.id, selected.revision, shareName.trim()]);
    const attempt = shareAttempt?.signature === signature ? shareAttempt : { signature, id: createShareOperationId() };
    setShareAttempt(attempt);
    const outcome = await viewer.shareView(stored.shareView.mutateAsync, shareName.trim(), attempt.id);
    showOutcome(outcome, key);
    if (outcome.status === "success") {
      setShareAttempt(null);
      setFocusRequest((request) => request + 1);
    }
    return outcome.status === "success";
  }

  async function copy() {
    setError(null);
    const outcome = await viewer.copyToPrivate(stored.copyToPrivate.mutateAsync);
    showOutcome(outcome);
    if (outcome.status === "success") setFocusRequest((request) => request + 1);
  }

  async function deleteView() {
    setError(null);
    const outcome = await viewer.deleteView((active) =>
      stored.deleteView.mutateAsync({
        kind: active.kind,
        view_id: active.id,
        expected_revision: active.revision,
      }),
    );
    showOutcome(outcome);
    if (outcome.status === "success") {
      setNameDraft(null);
      setFocusRequest((request) => request + 1);
    }
  }

  function actionMenu(openShare?: () => void) {
    if (!selected) return null;
    return (
      <Menu withinPortal={false} returnFocus={false} transitionProps={{ duration: 0 }}>
        <Menu.Target>
          <Button ref={actionMenuTrigger} variant="default" disabled={disabled || busy}>
            View Actions
          </Button>
        </Menu.Target>
        <Menu.Dropdown ref={actionMenuDropdown}>
          {openShare && (
            <Menu.Item
              disabled={disabled || busy || !stored.canShare}
              aria-haspopup="dialog"
              onClick={openShare}
              title={
                stored.canShare
                  ? "Share the saved private definition into this viewer's Slack thread."
                  : "Open the viewer from a Slack message to share into its thread."
              }
            >
              Share View
            </Menu.Item>
          )}
          {selected.kind === "shared" && stored.canCopy && (
            <Menu.Item
              disabled={disabled || busy}
              title="Copy the saved shared definition, replacing your private view with the same name. Current editor changes stay available."
              onClick={() => void copy()}
            >
              Copy to Private
            </Menu.Item>
          )}
          <Menu.Item
            color={selected.kind === "private" ? "gray" : "red"}
            disabled={selected.kind === "private" || disabled || busy}
            onClick={() => void deleteView()}
          >
            {stored.deleteView.isPending
              ? "Deleting…"
              : `Delete ${selected.kind === "shared" ? "Shared" : "Private"} View`}
          </Menu.Item>
        </Menu.Dropdown>
      </Menu>
    );
  }

  const controls = (
    <div className="saved-views__controls" role="group" aria-label="Saved Views">
      <div className="saved-views__group">
        <div className={`saved-views__field ${classes.field}`}>
          <span className={classes.label}>Saved Views</span>
          <ControlSelect
            className={classes.control}
            ref={selector}
            aria-label="Saved Views"
            value={selected ? `${selected.kind}:${selected.id}` : ""}
            disabled={!stored.data || disabled || busy}
            onChange={(value) => {
              if (value === null) return;
              const view = stored.data?.views.find((item) => `${item.kind}:${item.id}` === value);
              if (view) {
                void open(view);
                return;
              }
              viewer.clearSavedView();
              setNameDraft(null);
              setError(null);
            }}
            data={[
              { value: "", label: "New View" },
              ...(selected && !stored.data?.views.some((item) => item.id === selected.id && item.kind === selected.kind)
                ? [{ value: `${selected.kind}:${selected.id}`, label: selected.name }]
                : []),
              ...(["private", "shared"] as const).map((kind) => ({
                group: kind === "private" ? "Private Views" : "Shared Views",
                items: (stored.data?.views ?? [])
                  .filter((view) => view.kind === kind)
                  .map((view) => ({
                    value: `${kind}:${view.id}`,
                    label: selected?.kind === kind && selected.id === view.id ? selected.name : view.name,
                  })),
              })),
            ]}
          />
        </div>
      </div>
      <div className="saved-views__group">
        <label className={`saved-views__field ${classes.field}`}>
          <span className={classes.label}>View Name</span>
          <TextInput
            className={classes.control}
            aria-label="View Name"
            value={name}
            maxLength={100}
            disabled={!stored.data || disabled || busy}
            onChange={(event) => setNameDraft({ key, value: event.target.value })}
          />
        </label>
        <Button
          variant="light"
          disabled={!name.trim() || !canSave || !viewer.getDefinition() || disabled || busy}
          title="Save the last successful SQL with the current filters, sorts, and column layout."
          onClick={() => void save()}
        >
          {stored.saveView.isPending || stored.updateShared.isPending
            ? "Saving…"
            : selected
              ? `Update ${selected.kind === "shared" ? "Shared" : "Private"} View`
              : "Save View"}
        </Button>
        {selected?.kind === "private" && stored.supportsSharing ? (
          <ShareViewMenu
            key={key}
            name={shareName}
            onNameChange={(value) => setShareNameDraft({ key, value })}
            disabled={disabled || busy}
            canShare={stored.canShare}
            sharing={stored.shareView.isPending}
            error={error?.shareKey === key ? error.message : null}
            onOpenChange={reportShareDialog}
            onShare={share}
            actionMenuTrigger={actionMenuTrigger}
            renderTrigger={actionMenu}
          />
        ) : (
          actionMenu()
        )}
      </div>
    </div>
  );
  const dialogError = shareDialogKey === key && error?.shareKey === key ? error.message : null;
  const actionError = dialogError === null ? error?.message : null;
  const loadError = stored.error?.message === dialogError ? null : stored.error;
  const feedback = (actionError || loadError) && (
    <p role="alert" className="viewer__error">
      {actionError ?? loadError?.message}
      {loadError && (
        <>
          {" "}
          <Button variant="subtle" size="xs" onClick={() => void stored.retry()}>
            Retry Saved Views
          </Button>
        </>
      )}
    </p>
  );
  return children({
    controls,
    feedback,
    viewName: selected ? `${selected.name} · ${selected.kind === "shared" ? "Shared" : "Private"}` : null,
  });
}

function _message(error: unknown): string {
  return error instanceof Error ? error.message : "Could not open the view.";
}

export { SavedViews, type SavedViewRenderContext };
