/**
 * Modal confirmation dialog and trigger wrapper for sharing a private saved view into Slack.
 */

import { useEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import { Button, Group, Modal, Text, TextInput } from "@mantine/core";
import classes from "./ShareViewMenu.module.css";

type ShareViewMenuProps = {
  name: string;
  onNameChange: (name: string) => void;
  disabled: boolean;
  canShare: boolean;
  sharing: boolean;
  error?: string | null;
  /** Report visibility, including unmount, so the caller can place one error notice. */
  onOpenChange?: (open: boolean) => void;
  /** Resolve true after sharing succeeds. Returning false keeps the dialog open for retry. */
  onShare: (name: string) => Promise<boolean>;
  /** Focus destination for renderTrigger. Use the visible trigger because its menu item disappears. */
  actionMenuTrigger?: RefObject<HTMLButtonElement | null>;
  /** Render a trigger tree with the open callback. The caller applies disabled and canShare restrictions. */
  renderTrigger?: (open: () => void) => ReactNode;
};

// Apply to every focusable dialog control so Escape cannot also dismiss the Controls drawer.
const escapeTargetProps = { "data-mantine-stop-propagation": "true" };

/**
 * Confirm sharing with the caller-owned name draft and mutation. Keep the dialog
 * beside the trigger tree so closing a custom action menu does not hide it.
 */
function ShareViewMenu({
  name,
  onNameChange,
  disabled,
  canShare,
  sharing,
  error,
  onOpenChange,
  onShare,
  actionMenuTrigger,
  renderTrigger,
}: ShareViewMenuProps) {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const nameInput = useRef<HTMLInputElement>(null);
  const submit = useRef<HTMLButtonElement>(null);
  const failedFocusTarget = useRef<HTMLElement | null>(null);
  const [focusRequest, setFocusRequest] = useState(0);
  const completedFocusRequest = useRef(0);

  useEffect(() => {
    onOpenChange?.(open);
    return () => onOpenChange?.(false);
  }, [open, onOpenChange]);

  useEffect(() => {
    if (!open) return;
    nameInput.current?.focus();
    nameInput.current?.select();
  }, [open]);

  useEffect(() => {
    if (focusRequest === completedFocusRequest.current || sharing || disabled) return;
    completedFocusRequest.current = focusRequest;
    const target = failedFocusTarget.current;
    failedFocusTarget.current = null;
    // Restore focus lost to disabling the initiating control, without taking it back from another task.
    if (open && document.activeElement === document.body && target?.isConnected && !target.matches(":disabled"))
      target.focus();
  }, [focusRequest, open, sharing, disabled]);

  function close() {
    const focusInside = nameInput.current?.closest('[role="dialog"]')?.contains(document.activeElement);
    setOpen(false);
    if (focusInside) (actionMenuTrigger?.current ?? trigger.current)?.focus();
  }

  async function share() {
    if (disabled || !canShare || sharing || !name.trim()) return;
    const focusTarget = document.activeElement === nameInput.current ? nameInput.current : submit.current;
    if (await onShare(name.trim())) {
      close();
    } else if (focusTarget) {
      failedFocusTarget.current = focusTarget;
      setFocusRequest((request) => request + 1);
    }
  }

  return (
    <>
      {renderTrigger ? (
        renderTrigger(() => setOpen(true))
      ) : (
        <Button
          ref={trigger}
          variant="light"
          disabled={disabled || !canShare}
          aria-haspopup="dialog"
          aria-expanded={open}
          title={
            canShare
              ? "Share the saved private definition into this viewer's Slack thread."
              : "Open the viewer from a Slack message to share into its thread."
          }
          onClick={() => setOpen(true)}
        >
          Share View
        </Button>
      )}
      <Modal
        opened={open}
        onClose={close}
        title="Share View"
        centered
        size="sm"
        returnFocus={false}
        transitionProps={{ duration: 0 }}
        // Mantine checks the focused target before React can keep Escape inside Share.
        attributes={{ content: escapeTargetProps }}
        closeButtonProps={{ ...escapeTargetProps, "aria-label": "Close Share View", className: "viewer__touch-close" }}
        onKeyDown={(event) => {
          if (event.key === "Escape" && !event.nativeEvent.isComposing) {
            event.stopPropagation();
            close();
          }
        }}
      >
        <form
          className={`${classes.form} viewer__touch-controls`}
          onSubmit={(event) => {
            event.preventDefault();
            void share();
          }}
        >
          <TextInput
            ref={nameInput}
            data-autofocus
            {...escapeTargetProps}
            label="Shared View Name"
            aria-label="Shared View Name"
            maxLength={100}
            value={name}
            disabled={disabled || sharing}
            onChange={(event) => onNameChange(event.currentTarget.value)}
          />
          {error && (
            <Text c="red" size="sm" role="alert">
              {error}
            </Text>
          )}
          <Text size="sm">Reply in the thread where you opened this viewer.</Text>
          <Group className={classes.actions} justify="flex-end">
            <Button {...escapeTargetProps} type="button" variant="subtle" disabled={sharing} onClick={close}>
              Cancel
            </Button>
            <Button
              ref={submit}
              {...escapeTargetProps}
              type="submit"
              loading={sharing}
              disabled={!name.trim() || disabled || !canShare}
            >
              {sharing ? "Sharing…" : "Share"}
            </Button>
          </Group>
        </form>
      </Modal>
    </>
  );
}

export { ShareViewMenu };
