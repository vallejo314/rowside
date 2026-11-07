import { Button, MantineProvider } from "@mantine/core";
import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-react";
import type { ViewerApi } from "../api/contracts";
import { ExportStatus } from "./ExportStatus";
import { usePreparedExport } from "./usePreparedExport";
import "@mantine/core/styles.css";
import "../styles.css";

afterEach(() => vi.restoreAllMocks());

it("keeps copy busy and preserves focus when clipboard permission fails", async () => {
  const pending = _deferred<void>();
  vi.spyOn(document, "execCommand").mockReturnValue(false);
  const writeText = vi
    .spyOn(navigator.clipboard, "writeText")
    .mockReturnValueOnce(pending.promise)
    .mockResolvedValue(undefined);
  const api = {
    fetchExport: vi.fn<ViewerApi["fetchExport"]>(async () => ({
      download_path: "/api/example/query/download/csv/ticket",
      expires_in_seconds: 120,
    })),
  };
  await render(<Harness api={api} />);
  await page.getByRole("button", { name: "Prepare Export" }).click();
  const copy = page.getByRole("button", { name: "Copy Link" });
  await copy.click();
  await expect.element(copy).toBeDisabled();
  expect(writeText).toHaveBeenCalledOnce();
  const editor = page.getByRole("button", { name: "Keep Editing" });
  await editor.click();
  pending.reject(new Error("clipboard blocked"));
  await expect.element(page.getByRole("alert")).toMatchTextContent(/Select and copy the link/);
  await expect.element(editor).toHaveFocus();
  await expect.element(copy).toBeEnabled();
  await copy.click();
  await expect
    .element(page.getByRole("status"))
    .toMatchTextContent(/Link copied\. Paste it into a browser tab before it expires\./);
  expect(writeText).toHaveBeenCalledTimes(2);
});

function Harness({ api }: { api: Pick<ViewerApi, "fetchExport"> }) {
  const flow = usePreparedExport(api, "result-a", { sorts: [], filters: {} });
  return (
    <MantineProvider forceColorScheme="dark">
      <Button onClick={() => void flow.prepare("csv")}>Prepare Export</Button>
      {flow.prepared && (
        <ExportStatus
          prepared={flow.prepared}
          copied={flow.copied}
          copying={flow.copying}
          linkInputRef={flow.linkInputRef}
          onCopy={() => void flow.copyLink()}
        />
      )}
      <Button>Keep Editing</Button>
      {flow.error && <p role="alert">{flow.error}</p>}
    </MantineProvider>
  );
}

function _deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((complete, fail) => {
    resolve = complete;
    reject = fail;
  });
  return { promise, resolve, reject };
}
