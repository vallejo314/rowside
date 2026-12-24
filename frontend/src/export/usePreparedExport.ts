/**
 * Export link preparation, expiry tracking, invalidation, and clipboard copying.
 */

import dayjs from "dayjs";
import { useCallback, useEffect, useRef, useState } from "react";
import type { ExportFormat, ResultApi, ResultViewState } from "../api/types";

type PreparedExport = {
  url: string;
  resultId: string;
  stateKey: string;
  format: ExportFormat;
  expiresAt: number;
};

const EXPIRED_EXPORT_MESSAGE = "This export link expired. Prepare the export again.";
// Browser timeout delays must fit a signed 32-bit millisecond value.
const MAX_TTL_SECONDS = Math.floor((2 ** 31 - 1) / 1000);

/**
 * Manage preparing, expiring, invalidating, and copying one-time export links for `(resultId, gridState)`.
 *
 * Validates that `download_path` stays same-origin under `/api/` (no
 * backslashes, spaces, or ASCII control characters) and that
 * `expires_in_seconds` is a positive integer fitting a 32-bit timer. Aborts
 * in-flight requests on `invalidate()` or unmount, hides links once `resultId`
 * or `gridState` changes, and tries `document.execCommand("copy")` before
 * falling back to `navigator.clipboard.writeText`.
 */
function usePreparedExport(
  api: Pick<ResultApi, "fetchExport">,
  resultId: string | undefined,
  gridState: ResultViewState,
) {
  const [exporting, setExporting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [prepared, setPrepared] = useState<PreparedExport | null>(null);
  const [copied, setCopied] = useState(false);
  const [copying, setCopying] = useState(false);
  const request = useRef<AbortController | null>(null);
  const preparedRef = useRef<PreparedExport | null>(null);
  // A clipboard write must settle before another starts, even if the export changes.
  const copyRequest = useRef<PreparedExport | null>(null);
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
      copyRequest.current = null;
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
        const link = await api.fetchExport({ format, resultId, state: gridState }, controller.signal);
        const receivedAt = Date.now();
        if (controller.signal.aborted) return;
        const ready = {
          url: _downloadUrl(link?.download_path),
          resultId,
          stateKey,
          format,
          expiresAt: _expiresAt(link?.expires_in_seconds, receivedAt),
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
    if (!current || !linkInputRef.current || copyRequest.current) return;
    if (Date.now() >= current.expiresAt) {
      expire(current);
      return;
    }
    const copiedLink = current;
    const input = linkInputRef.current;
    copyRequest.current = copiedLink;
    setCopying(true);
    setCopied(false);
    setError(null);
    try {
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
      // Clipboard writes cannot be cancelled; ignore feedback after the link changes.
      if (preparedRef.current !== copiedLink) return;
      if (Date.now() >= copiedLink.expiresAt) {
        expire(copiedLink);
        return;
      }
      if (succeeded) {
        setCopied(true);
      } else if (
        input.isConnected &&
        linkInputRef.current === input &&
        (document.activeElement === input || document.activeElement === document.body)
      ) {
        input.focus();
        input.select();
        setError("Automatic copy was blocked. Copy the selected link, then paste it into a browser tab.");
      } else {
        setError("Automatic copy was blocked. Select and copy the link, then paste it into a browser tab.");
      }
    } finally {
      if (copyRequest.current === copiedLink) {
        copyRequest.current = null;
        setCopying(false);
      }
    }
  }, [current, expire]);

  return { exporting, error, prepared: current, copied, copying, linkInputRef, prepare, invalidate, copyLink };
}

function _downloadUrl(path: unknown): string {
  if (
    typeof path !== "string" ||
    !path.startsWith("/api/") ||
    path.includes("\\") ||
    [...path].some((character) => character.charCodeAt(0) <= 32)
  )
    throw new Error("Invalid download link.");
  const base = new URL(window.location.href);
  const url = new URL(path, base);
  if (url.origin !== base.origin || !url.pathname.startsWith("/api/")) throw new Error("Invalid download link.");
  return url.href;
}

function _expiresAt(ttlSeconds: unknown, receivedAtMs: number): number {
  if (
    typeof ttlSeconds !== "number" ||
    !Number.isSafeInteger(ttlSeconds) ||
    ttlSeconds < 1 ||
    ttlSeconds > MAX_TTL_SECONDS
  )
    throw new Error("Invalid download link expiry.");
  return dayjs(receivedAtMs).add(ttlSeconds, "second").valueOf();
}

export { type PreparedExport, EXPIRED_EXPORT_MESSAGE, usePreparedExport };
