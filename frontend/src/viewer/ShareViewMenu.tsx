import { useEffect, useId, useRef, useState } from "react";

type ShareViewMenuProps = {
  name: string;
  disabled: boolean;
  canShare: boolean;
  sharing: boolean;
  onShare: (name: string) => Promise<boolean>;
};

/** Open the share form beneath its trigger without changing the header layout. */
export function ShareViewMenu({ name, disabled, canShare, sharing, onShare }: ShareViewMenuProps) {
  const [open, setOpen] = useState(false);
  const [sharedName, setSharedName] = useState(name);
  const menu = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const nameInput = useRef<HTMLInputElement>(null);
  const panelId = useId();

  useEffect(() => {
    if (!open) return;
    nameInput.current?.focus();
    nameInput.current?.select();
    function dismissOutside(event: PointerEvent) {
      if (event.target instanceof Node && !menu.current?.contains(event.target)) setOpen(false);
    }
    function dismissOnEscape(event: KeyboardEvent) {
      if (event.key !== "Escape") return;
      event.preventDefault();
      setOpen(false);
      trigger.current?.focus();
    }
    document.addEventListener("pointerdown", dismissOutside);
    document.addEventListener("keydown", dismissOnEscape);
    return () => {
      document.removeEventListener("pointerdown", dismissOutside);
      document.removeEventListener("keydown", dismissOnEscape);
    };
  }, [open]);

  async function share() {
    if (disabled || !canShare || sharing || !sharedName.trim()) return;
    if (await onShare(sharedName.trim())) {
      setOpen(false);
      if (menu.current?.contains(document.activeElement)) trigger.current?.focus();
    }
  }

  return (
    <div className="saved-views__share-menu" ref={menu}>
      <button
        className="saved-views__share-trigger"
        type="button"
        ref={trigger}
        disabled={disabled || !canShare}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        title={
          canShare
            ? "Share the saved private definition into this viewer's Slack thread."
            : "Open the viewer from a Slack message to share into its thread."
        }
        onClick={() => setOpen(!open)}
      >
        Share View
      </button>
      {open && (
        <form
          className="saved-views__share"
          id={panelId}
          role="dialog"
          aria-label="Share View"
          onSubmit={(event) => {
            event.preventDefault();
            void share();
          }}
        >
          <label>
            Shared View Name
            <input
              ref={nameInput}
              aria-label="Shared View Name"
              maxLength={100}
              value={sharedName}
              disabled={disabled || sharing}
              onChange={(event) => setSharedName(event.target.value)}
            />
          </label>
          <p>Reply in the thread where you opened this viewer.</p>
          <div className="saved-views__share-actions">
            <button
              type="button"
              disabled={sharing}
              onClick={() => {
                setOpen(false);
                trigger.current?.focus();
              }}
            >
              Cancel
            </button>
            <button type="submit" disabled={!sharedName.trim() || disabled || !canShare || sharing}>
              {sharing ? "Sharing…" : "Share"}
            </button>
          </div>
        </form>
      )}
    </div>
  );
}
