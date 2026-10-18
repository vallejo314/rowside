// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import { ShareViewMenu } from "./ShareViewMenu";

it("opens a focused panel and dismisses it with Escape, outside click, or Cancel", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const share = vi.fn(async () => true);
  try {
    await act(async () =>
      root.render(
        <>
          <button data-outside>Other Control</button>
          <ShareViewMenu name="Orders" disabled={false} canShare sharing={false} onShare={share} />
        </>,
      ),
    );
    const trigger = container.querySelector<HTMLButtonElement>('[aria-haspopup="dialog"]')!;
    expect(trigger.getAttribute("aria-expanded")).toBe("false");
    expect(container.querySelector('[role="dialog"]')).toBeNull();
    await act(async () => trigger.click());
    expect(trigger.getAttribute("aria-expanded")).toBe("true");
    const panel = container.querySelector('[role="dialog"]')!;
    expect(panel.id).toBe(trigger.getAttribute("aria-controls"));
    const name = panel.querySelector<HTMLInputElement>("input")!;
    expect(name.value).toBe("Orders");
    expect(document.activeElement).toBe(name);
    await act(async () => document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })));
    expect(container.querySelector('[role="dialog"]')).toBeNull();
    expect(document.activeElement).toBe(trigger);
    await act(async () => trigger.click());
    await act(async () =>
      container.querySelector("[data-outside]")!.dispatchEvent(new Event("pointerdown", { bubbles: true })),
    );
    expect(container.querySelector('[role="dialog"]')).toBeNull();
    await act(async () => trigger.click());
    const cancel = [...container.querySelectorAll("button")].find((button) => button.textContent === "Cancel")!;
    await act(async () => cancel.click());
    expect(container.querySelector('[role="dialog"]')).toBeNull();
    expect(document.activeElement).toBe(trigger);
    expect(share).not.toHaveBeenCalled();
  } finally {
    act(() => root.unmount());
    container.remove();
    vi.unstubAllGlobals();
  }
});

it("submits the entered name and retains it for retry until sharing succeeds", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const share = vi.fn().mockResolvedValueOnce(false).mockResolvedValueOnce(true);
  try {
    await act(async () =>
      root.render(<ShareViewMenu name="Orders" disabled={false} canShare sharing={false} onShare={share} />),
    );
    const trigger = container.querySelector<HTMLButtonElement>('[aria-haspopup="dialog"]')!;
    await act(async () => trigger.click());
    const input = container.querySelector<HTMLInputElement>("input")!;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, " Team Orders ");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await act(async () =>
      container.querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })),
    );
    expect(share).toHaveBeenCalledExactlyOnceWith("Team Orders");
    expect(container.querySelector('[role="dialog"]')).not.toBeNull();
    await act(async () => document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })));
    await act(async () => trigger.click());
    expect(container.querySelector<HTMLInputElement>("input")!.value).toBe(" Team Orders ");
    await act(async () =>
      container.querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })),
    );
    expect(share).toHaveBeenCalledTimes(2);
    expect(trigger.getAttribute("aria-expanded")).toBe("false");
    expect(container.querySelector('[role="dialog"]')).toBeNull();
    expect(document.activeElement).toBe(trigger);
  } finally {
    act(() => root.unmount());
    container.remove();
    vi.unstubAllGlobals();
  }
});
