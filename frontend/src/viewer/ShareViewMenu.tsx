import { useEffect, useRef, useState } from "react";
import { Button, Group, Modal, Text, TextInput } from "@mantine/core";
import classes from "./ShareViewMenu.module.css";

type ShareViewMenuProps = {
  name: string;
  onNameChange: (name: string) => void;
  disabled: boolean;
  canShare: boolean;
  sharing: boolean;
  error?: string | null;
  onShare: (name: string) => Promise<boolean>;
};

/** Show the controlled share name while Mantine handles dialog focus and dismissal. */
function ShareViewMenu({ name, onNameChange, disabled, canShare, sharing, error, onShare }: ShareViewMenuProps) {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const nameInput = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!open) return;
    nameInput.current?.focus();
    nameInput.current?.select();
  }, [open]);

  function close() {
    const focusInside = nameInput.current?.closest('[role="dialog"]')?.contains(document.activeElement);
    setOpen(false);
    if (focusInside) trigger.current?.focus();
  }

  async function share() {
    if (disabled || !canShare || sharing || !name.trim()) return;
    if (await onShare(name.trim())) {
      close();
    }
  }

  return (
    <>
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
      <Modal
        opened={open}
        onClose={close}
        title="Share View"
        centered
        size="sm"
        returnFocus={false}
        transitionProps={{ duration: 0 }}
      >
        <form
          className={classes.form}
          onSubmit={(event) => {
            event.preventDefault();
            void share();
          }}
        >
          <TextInput
            ref={nameInput}
            data-autofocus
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
            <Button type="button" variant="subtle" disabled={sharing} onClick={close}>
              Cancel
            </Button>
            <Button type="submit" loading={sharing} disabled={!name.trim() || disabled || !canShare}>
              {sharing ? "Sharing…" : "Share"}
            </Button>
          </Group>
        </form>
      </Modal>
    </>
  );
}

export { ShareViewMenu };
