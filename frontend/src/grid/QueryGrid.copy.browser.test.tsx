import { MantineProvider } from "@mantine/core";
import { afterEach, expect, it, vi } from "vitest";
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-react";
import { QueryGrid } from "./QueryGrid";
import { viewerTheme } from "./gridSetup";
import "@mantine/core/styles.css";
import "../styles.css";

afterEach(() => vi.restoreAllMocks());

it("does not run an old clipboard fallback after the selected cell changes", async () => {
  await page.viewport(1280, 800);
  let reject!: (error: Error) => void;
  const oldWrite = new Promise<void>((_resolve, fail) => {
    reject = fail;
  });
  const writeText = vi
    .spyOn(navigator.clipboard, "writeText")
    .mockReturnValueOnce(oldWrite)
    .mockResolvedValue(undefined);
  const fallback = vi.spyOn(document, "execCommand").mockReturnValue(true);
  const preventNativeCopy = (event: ClipboardEvent) => event.preventDefault();
  document.addEventListener("copy", preventNativeCopy);
  try {
    await render(
      <MantineProvider>
        <main className="viewer viewer--dark">
          <QueryGrid
            resultId="copy-result"
            firstBlock={{
              columns: [{ name: "status", data_type: "VARCHAR" }],
              rows: [["old"], ["new"]],
              start_row: 0,
              end_of_result: true,
            }}
            theme={viewerTheme}
          />
        </main>
      </MantineProvider>,
    );
    await page.getByRole("gridcell", { name: "old", exact: true }).click();
    await userEvent.keyboard("{Control>}c{/Control}");
    await expect.poll(() => writeText.mock.calls.length).toBe(1);
    await page.getByRole("gridcell", { name: "new", exact: true }).click();
    await userEvent.keyboard("{Control>}c{/Control}");
    await expect.poll(() => writeText.mock.calls.map(([text]) => text)).toEqual(["old", "new"]);
    reject(new Error("old clipboard blocked"));
    await oldWrite.catch(() => {});
    expect(fallback).not.toHaveBeenCalled();
    expect(document.querySelector("textarea.viewer__clipboard-input")).toBeNull();
    expect(document.querySelector('[role="alert"]')).toBeNull();
  } finally {
    document.removeEventListener("copy", preventNativeCopy);
  }
});
