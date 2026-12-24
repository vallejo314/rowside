/** Status banner displaying a prepared one-time export download link and copy button. */

import { type RefObject } from "react";
import { Button, TextInput } from "@mantine/core";
import { PreparedExport } from "./usePreparedExport";
import { EXPORT_FORMATS } from "../api/types";

type ExportStatusProps = {
  prepared: PreparedExport;
  copied: boolean;
  copying: boolean;
  linkInputRef: RefObject<HTMLInputElement | null>;
  onCopy: () => void;
};

/** Render a ready/copied status banner, selectable read-only download URL input, and `Copy Link` button. */
function ExportStatus({ prepared, copied, copying, linkInputRef, onCopy }: ExportStatusProps) {
  const format = EXPORT_FORMATS.find(({ value }) => value === prepared.format)?.label ?? prepared.format;
  return (
    <div className="viewer__export-ready" role="status">
      {copied
        ? "Link copied. Paste it into a browser tab before it expires."
        : `${format} ready. Copy the link and paste it into a browser tab before it expires.`}
      <TextInput
        ref={linkInputRef}
        classNames={{ root: "viewer__export-link", input: "viewer__export-url" }}
        type="text"
        readOnly
        value={prepared.url}
        aria-label={`${format} download link`}
        onFocus={(event) => event.currentTarget.select()}
      />
      <Button type="button" variant="light" size="xs" loading={copying} onClick={onCopy}>
        Copy Link
      </Button>
    </div>
  );
}

export { ExportStatus };
