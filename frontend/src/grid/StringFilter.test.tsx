// @vitest-environment jsdom
import { act } from "react";
import { MantineProvider } from "@mantine/core";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";
import { StringFilter } from "./StringFilter";

describe("string value choices", () => {
  it("distinguishes null, empty string, and literal Blank labels while retaining their values", async () => {
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: false,
      media: query,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }));
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    const onModelChange = vi.fn();
    try {
      act(() =>
        root.render(
          <MantineProvider>
            <StringFilter
              columnLabel="status"
              model={null}
              onModelChange={onModelChange}
              loadValues={async () => ({ kind: "values", values: [null, "", "(Blank)"] })}
            />
          </MantineProvider>,
        ),
      );
      await act(async () => {
        container.querySelector<HTMLButtonElement>(".string-filter__load")!.click();
      });
      const labels = Array.from(
        container.querySelectorAll(".string-filter__option label"),
        (label) => label.textContent,
      );
      expect(labels).toEqual(["Null (no value)", "Empty string", '"(Blank)"']);
      const onlyButtons = container.querySelectorAll<HTMLButtonElement>(".string-filter__option button");
      expect(Array.from(onlyButtons, (button) => button.getAttribute("aria-label"))).toEqual([
        "Show only Null (no value) in status",
        "Show only Empty string in status",
        'Show only "(Blank)" in status',
      ]);
      for (const [index, value] of [null, "", "(Blank)"].entries()) {
        act(() => onlyButtons[index].click());
        expect(onModelChange).toHaveBeenLastCalledWith({ kind: "values", values: [value] });
      }
      act(() => container.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')[1].click());
      expect(onModelChange).toHaveBeenLastCalledWith({ kind: "values", values: [null, "(Blank)"] });
    } finally {
      act(() => root.unmount());
      container.remove();
      vi.unstubAllGlobals();
    }
  });
});
