// @vitest-environment jsdom
import { MantineProvider } from "@mantine/core";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { act, type ComponentProps } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { StringFilterModel, ValueOptionsResult } from "../api/types";
import { StringFilter } from "./StringFilter";

beforeEach(() => {
  HTMLElement.prototype.scrollIntoView = vi.fn();
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: false,
    media: query,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("string value choices", () => {
  it.each([
    { values: ["missing"], choices: ["A", "B"], toggle: "A", expected: ["A"] },
    { values: ["A", "A"], choices: ["A", "B", "C"], toggle: "B", expected: ["A", "B"] },
  ])(
    "keeps a checkbox change bounded to available choices from $values",
    async ({ values, choices, toggle, expected }) => {
      const onModelChange = vi.fn();
      render(
        _view({
          model: { kind: "values", values },
          onModelChange,
          loadValues: async () => ({
            kind: "values",
            values: choices,
          }),
        }),
      );
      fireEvent.click(screen.getByRole("button", { name: "Choose Values" }));
      const group = await screen.findByRole("group", { name: "status values" });
      fireEvent.click(within(group).getByRole("checkbox", { name: JSON.stringify(toggle) }));
      expect(onModelChange).toHaveBeenLastCalledWith({
        kind: "values",
        values: expected,
      });
    },
  );

  it("tracks an externally restored text condition and keeps it when editing", () => {
    const onModelChange = vi.fn();
    const ui = render(_view({ model: { kind: "text", operator: "contains", value: "A" }, onModelChange }));
    ui.rerender(_view({ model: { kind: "text", operator: "equals", value: "B" }, onModelChange }));
    expect((screen.getByRole("combobox", { name: "status text condition" }) as HTMLInputElement).value).toBe("Equals");
    fireEvent.change(screen.getByRole("textbox", { name: "Filter Status" }), { target: { value: "C" } });
    expect(onModelChange).toHaveBeenLastCalledWith({ kind: "text", operator: "equals", value: "C" });
    fireEvent.click(screen.getByRole("combobox", { name: "status text condition" }));
    fireEvent.click(screen.getByRole("option", { name: "Contains" }));
    expect(onModelChange).toHaveBeenLastCalledWith({ kind: "text", operator: "contains", value: "B" });
  });

  it.each(["result", "column"])("retires a slow choice request when its %s changes", async (change) => {
    const old = _deferred<ValueOptionsResult>();
    const loadValues = vi
      .fn<(signal?: AbortSignal) => Promise<ValueOptionsResult>>()
      .mockReturnValueOnce(old.promise)
      .mockResolvedValueOnce({ kind: "values", values: ["current"] });
    const ui = render(_view({ loadValues }));
    fireEvent.click(screen.getByRole("button", { name: "Choose Values" }));
    const signal = loadValues.mock.calls[0][0];
    const changed = change === "result" ? { resultId: "result-b" } : { columnLabel: "category" };
    ui.rerender(_view({ ...changed, loadValues }));
    expect(signal?.aborted).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Choose Values" }));
    await screen.findByRole("checkbox", { name: '"current"' });
    await act(async () => old.resolve({ kind: "values", values: ["retired"] }));
    expect(screen.queryByRole("checkbox", { name: '"retired"' })).toBeNull();
  });

  it("aborts an unmounted picker and clears its delayed-loading timer", async () => {
    vi.useFakeTimers();
    const pending = _deferred<ValueOptionsResult>();
    const loadValues = vi.fn<(signal?: AbortSignal) => Promise<ValueOptionsResult>>(() => pending.promise);
    const ui = render(_view({ loadValues }));
    fireEvent.click(screen.getByRole("button", { name: "Choose Values" }));
    const signal = loadValues.mock.calls[0][0];
    ui.unmount();
    expect(signal?.aborted).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
    await act(async () => pending.resolve({ kind: "values", values: ["retired"] }));
  });

  it.each([
    null,
    { kind: "unknown" },
    { kind: "values" },
    { kind: "values", values: [42] },
    { kind: "values", values: Array.from({ length: 26 }, (_, index) => String(index)) },
  ])("rejects malformed choices and permits another load: %j", async (invalid) => {
    const loadValues = vi
      .fn()
      .mockResolvedValueOnce(invalid)
      .mockResolvedValueOnce({ kind: "values", values: ["current"] });
    render(_view({ loadValues }));
    fireEvent.click(screen.getByRole("button", { name: "Choose Values" }));
    expect((await screen.findByRole("status")).textContent).toContain("Could not load value choices");
    expect(screen.queryByRole("checkbox")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Choose Values" }));
    fireEvent.click(screen.getByRole("button", { name: "Choose Values" }));
    await screen.findByRole("checkbox", { name: '"current"' });
  });

  it("deduplicates choices before mapping checked values", async () => {
    const onModelChange = vi.fn();
    render(_view({ onModelChange, loadValues: async () => ({ kind: "values", values: ["A", "A", "B", null, null] }) }));
    fireEvent.click(screen.getByRole("button", { name: "Choose Values" }));
    const group = await screen.findByRole("group", { name: "status values" });
    expect(within(group).getAllByRole("checkbox")).toHaveLength(3);
    fireEvent.click(within(group).getByRole("checkbox", { name: '"B"' }));
    expect(onModelChange).toHaveBeenLastCalledWith({ kind: "values", values: ["A", null] });
  });

  it("distinguishes null, empty string, and literal Blank labels while retaining their values", async () => {
    const onModelChange = vi.fn();
    render(
      <MantineProvider>
        <StringFilter
          resultId="result-a"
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

  it("retains the restored text operator when switching through value mode", async () => {
    const onModelChange = vi.fn();
    const ui = render(_view({ model: { kind: "text", operator: "contains", value: "A" }, onModelChange }));
    ui.rerender(_view({ model: { kind: "text", operator: "equals", value: "B" }, onModelChange }));
    fireEvent.click(screen.getByRole("button", { name: "Choose Values" }));
    fireEvent.click(await screen.findByRole("button", { name: 'Show only "A" in status' }));
    ui.rerender(_view({ model: { kind: "values", values: ["A"] }, onModelChange }));
    expect((screen.getByRole("combobox", { name: "status text condition" }) as HTMLInputElement).value).toBe("Equals");
    fireEvent.change(screen.getByRole("textbox", { name: "Filter Status" }), { target: { value: "C" } });
    expect(onModelChange).toHaveBeenLastCalledWith({ kind: "text", operator: "equals", value: "C" });
  });

  it("does not change the active filter when a malformed response fails", async () => {
    const onModelChange = vi.fn();
    render(
      _view({
        model: { kind: "text", operator: "equals", value: "A" },
        onModelChange,
        loadValues: vi.fn().mockRejectedValue(new SyntaxError("private-sentinel")),
      }),
    );
    fireEvent.click(screen.getByRole("button", { name: "Choose Values" }));
    const message = await screen.findByRole("status");
    expect(message.textContent).toContain("Could not load value choices");
    expect(message.textContent).not.toContain("private-sentinel");
    expect(onModelChange).not.toHaveBeenCalled();
    expect((screen.getByRole("textbox", { name: "Filter Status" }) as HTMLInputElement).value).toBe("A");
  });

  it.each(["too_many", "too_long"] as const)("retains the %s text-filter fallback without reloading", async (kind) => {
    const loadValues = vi.fn(async () => ({ kind }));
    render(_view({ loadValues }));
    fireEvent.click(screen.getByRole("button", { name: "Choose Values" }));
    expect((await screen.findByRole("status")).textContent).toContain("Use the text filter");
    fireEvent.click(screen.getByRole("button", { name: "Choose Values" }));
    fireEvent.click(screen.getByRole("button", { name: "Choose Values" }));
    expect(loadValues).toHaveBeenCalledOnce();
  });
});

function _view(props: Partial<ComponentProps<typeof StringFilter>> = {}) {
  return (
    <MantineProvider>
      <StringFilter
        resultId="result-a"
        columnLabel="status"
        model={null}
        onModelChange={vi.fn<(model: StringFilterModel | null) => void>()}
        loadValues={async () => ({ kind: "values", values: ["A", "B"] })}
        {...props}
      />
    </MantineProvider>
  );
}

function _deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((finish) => {
    resolve = finish;
  });
  return { promise, resolve };
}
