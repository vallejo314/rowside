// @vitest-environment jsdom
import { MantineProvider } from "@mantine/core";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { StringFilter } from "./StringFilter";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("string value choices", () => {
  it("distinguishes null, empty string, and literal Blank labels while retaining their values", async () => {
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: false,
      media: query,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }));
    const onModelChange = vi.fn();
    render(
      <MantineProvider>
        <StringFilter
          columnLabel="status"
          model={null}
          onModelChange={onModelChange}
          loadValues={async () => ({ kind: "values", values: [null, "", "(Blank)"] })}
        />
      </MantineProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Choose Values" }));
    const choices = await screen.findByRole("group", { name: "status values" });
    const labels = ["Null (no value)", "Empty string", '"(Blank)"'];
    expect(within(choices).getAllByRole("checkbox")).toEqual(
      labels.map((label) => within(choices).getByRole("checkbox", { name: label })),
    );
    for (const [label, value] of [
      ["Null (no value)", null],
      ["Empty string", ""],
      ['"(Blank)"', "(Blank)"],
    ] as const) {
      fireEvent.click(within(choices).getByRole("button", { name: `Show only ${label} in status` }));
      expect(onModelChange).toHaveBeenLastCalledWith({ kind: "values", values: [value] });
    }
    fireEvent.click(within(choices).getByRole("checkbox", { name: "Empty string" }));
    expect(onModelChange).toHaveBeenLastCalledWith({ kind: "values", values: [null, "(Blank)"] });
  });
});
