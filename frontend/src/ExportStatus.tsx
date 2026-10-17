import type { RefObject } from "react";
import type { PreparedExport } from "./usePreparedExport";
import { EXPORT_FORMATS } from "./viewerApi";

type ExportStatusProps = {
  prepared: PreparedExport;
  copied: boolean;
  linkInputRef: RefObject<HTMLInputElement | null>;
  onCopy: () => void;
};

/** Show the download link for a prepared CSV or Parquet export. */
export function ExportStatus({ prepared, copied, linkInputRef, onCopy }: ExportStatusProps) {
  const format = EXPORT_FORMATS.find(({ value }) => value === prepared.format)?.label ?? prepared.format;
  return (
    <p className="viewer__export-ready" role="status">
      {copied ? "Link copied. Paste it into a browser tab within two minutes." : `${format} ready for two minutes. Copy the link and paste it into a browser tab.`}
      <input
        ref={linkInputRef}
        className="viewer__export-url"
        type="text"
        readOnly
        value={prepared.url}
        aria-label={`${format} download link`}
        onFocus={(event) => event.currentTarget.select()}
      />
      <button type="button" onClick={onCopy}>Copy link</button>
    </p>
  );
}
