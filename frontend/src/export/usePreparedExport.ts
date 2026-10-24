import { useCallback, useEffect, useRef, useState } from "react";
import { type ResultViewState } from "../api/contracts";
import { type ExportFormat, type ViewerApi } from "../api/contracts";

type PreparedExport = {
  url: string;
  resultId: string;
  stateKey: string;
  format: ExportFormat;
  expiresAt: number;
};

const EXPIRED_EXPORT_MESSAGE = "This export link expired. Prepare the export again.";

/** Track a prepared download across query changes and clipboard requests. */
function usePreparedExport(
  api: Pick<ViewerApi, "fetchExport">,
  resultId: string | undefined,
  gridState: ResultViewState,
) {
  const [exporting, setExporting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [prepared, setPrepared] = useState<PreparedExport | null>(null);
  const [copied, setCopied] = useState(false);
  const request = useRef<AbortController | null>(null);
  const preparedRef = useRef<PreparedExport | null>(null);
  const linkInputRef = useRef<HTMLInputElement>(null);
  const stateKey = JSON.stringify([resultId, gridState]);

  const expire = useCallback((link: PreparedExport) => {
    if (preparedRef.current !== link) return;
    preparedRef.current = null;
    setPrepared(null);
    setCopied(false);
    setError(EXPIRED_EXPORT_MESSAGE);
  }, []);

  useEffect(() => {
    if (!prepared) return;
    const timer = setTimeout(() => expire(prepared), Math.max(0, prepared.expiresAt - Date.now()));
    return () => clearTimeout(timer);
  }, [prepared, expire]);

  useEffect(
    () => () => {
      request.current?.abort();
      preparedRef.current = null;
    },
    [],
  );

  const clearPrepared = useCallback(() => {
    preparedRef.current = null;
    setPrepared(null);
    setCopied(false);
  }, []);

  const invalidate = useCallback(() => {
    request.current?.abort();
    request.current = null;
    setExporting(false);
    setError(null);
    clearPrepared();
  }, [clearPrepared]);

  const prepare = useCallback(
    async (format: ExportFormat) => {
      if (!resultId || request.current) return;
      const controller = new AbortController();
      request.current = controller;
      setExporting(true);
      setError(null);
      clearPrepared();
      try {
        const { download_path: path, expires_in_seconds: ttl } = await api.fetchExport(
          format,
          resultId,
          gridState,
          controller.signal,
        );
        const receivedAt = Date.now();
        if (controller.signal.aborted) return;
        if (!path.startsWith("/api/") || path.startsWith("//")) throw new Error("Invalid download link.");
        if (!Number.isFinite(ttl) || ttl <= 0) throw new Error("Invalid download link expiry.");
        const ready = {
          url: new URL(path, window.location.href).href,
          resultId,
          stateKey,
          format,
          expiresAt: receivedAt + ttl * 1000,
        };
        preparedRef.current = ready;
        setPrepared(ready);
      } catch (cause) {
        if (!controller.signal.aborted) {
          setError(cause instanceof Error ? cause.message : `Could not export ${format.toUpperCase()}.`);
        }
      } finally {
        if (request.current === controller) {
          request.current = null;
          setExporting(false);
        }
      }
    },
    [api, clearPrepared, gridState, resultId, stateKey],
  );

  const current = prepared && prepared.resultId === resultId && prepared.stateKey === stateKey ? prepared : null;

  const copyLink = useCallback(async () => {
    if (!current || !linkInputRef.current) return;
    if (Date.now() >= current.expiresAt) {
      expire(current);
      return;
    }
    const copiedLink = current;
    const input = linkInputRef.current;
    input.focus();
    input.select();
    let succeeded: boolean;
    try {
      succeeded = document.execCommand("copy");
    } catch {
      succeeded = false;
    }
    if (!succeeded && navigator.clipboard?.writeText) {
      try {
        await navigator.clipboard.writeText(copiedLink.url);
        succeeded = true;
      } catch {
        succeeded = false;
      }
    }
    // Ignore the copy result if a newer query or export replaced this link.
    if (preparedRef.current !== copiedLink) return;
    if (Date.now() >= copiedLink.expiresAt) {
      expire(copiedLink);
      return;
    }
    if (succeeded) {
      setCopied(true);
      setError(null);
    } else {
      input.focus();
      input.select();
      setError("Automatic copy was blocked. The link is selected; press Ctrl+C, then paste it into a browser tab.");
    }
  }, [current, expire]);

  return { exporting, error, prepared: current, copied, linkInputRef, prepare, invalidate, copyLink };
}

export { type PreparedExport, EXPIRED_EXPORT_MESSAGE, usePreparedExport };
