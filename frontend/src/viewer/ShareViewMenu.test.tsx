// @vitest-environment jsdom
import { act, useState } from "react";
import { createRoot } from "react-dom/client";
import { MantineProvider } from "@mantine/core";
import { expect, it, vi } from "vitest";
import { ShareViewMenu } from "./ShareViewMenu";

it("focuses the share form and returns focus after Escape or Cancel", async () => {
  _setupDom();
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const share = vi.fn(async () => true);
  try {
    await act(async () =>
      root.render(
        <MantineProvider>
          <ShareHarness onShare={share} />
        </MantineProvider>,
      ),
    );
    const trigger = container.querySelector<HTMLButtonElement>('[aria-haspopup="dialog"]')!;
    expect(trigger.getAttribute("aria-expanded")).toBe("false");
    await act(async () => trigger.click());
    expect(trigger.getAttribute("aria-expanded")).toBe("true");
    const panel = document.querySelector<HTMLElement>('[role="dialog"]')!;
    expect(panel.textContent).toContain("Share View");
    const name = panel.querySelector<HTMLInputElement>('input[aria-label="Shared View Name"]')!;
    expect(name.value).toBe("Orders");
    expect(document.activeElement).toBe(name);
    await act(async () => name.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })));
    expect(document.querySelector('[role="dialog"]')).toBeNull();
    expect(document.activeElement).toBe(trigger);
    await act(async () => trigger.click());
    const cancel = [...document.querySelectorAll("button")].find((button) => button.textContent === "Cancel")!;
    await act(async () => cancel.click());
    expect(document.querySelector('[role="dialog"]')).toBeNull();
    expect(document.activeElement).toBe(trigger);
    expect(share).not.toHaveBeenCalled();
  } finally {
    act(() => root.unmount());
    container.remove();
    vi.unstubAllGlobals();
  }
});

it("keeps the entered name for a retry and closes only after sharing succeeds", async () => {
  _setupDom();
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const share = vi.fn().mockResolvedValueOnce(false).mockResolvedValueOnce(true);
  try {
    await act(async () =>
      root.render(
        <MantineProvider>
          <ShareHarness onShare={share} />
        </MantineProvider>,
      ),
    );
    const trigger = container.querySelector<HTMLButtonElement>('[aria-haspopup="dialog"]')!;
    await act(async () => trigger.click());
    const input = document.querySelector<HTMLInputElement>('input[aria-label="Shared View Name"]')!;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, " Team Orders ");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await act(async () =>
      document
        .querySelector("[role=dialog] form")!
        .dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })),
    );
    expect(share).toHaveBeenCalledExactlyOnceWith("Team Orders");
    expect(document.querySelector('[role="dialog"]')).not.toBeNull();
    await act(async () =>
      root.render(
        <MantineProvider>
          <ShareHarness onShare={share} error="Could not share this view." />
        </MantineProvider>,
      ),
    );
    expect(document.querySelector('[role="dialog"] [role="alert"]')?.textContent).toBe("Could not share this view.");
    await act(async () => input.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })));
    await act(async () => trigger.click());
    expect(document.querySelector<HTMLInputElement>('input[aria-label="Shared View Name"]')!.value).toBe(
      " Team Orders ",
    );
    await act(async () =>
      document
        .querySelector("[role=dialog] form")!
        .dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })),
    );
    expect(share).toHaveBeenCalledTimes(2);
    expect(trigger.getAttribute("aria-expanded")).toBe("false");
    expect(document.querySelector('[role="dialog"]')).toBeNull();
  } finally {
    act(() => root.unmount());
    container.remove();
    vi.unstubAllGlobals();
  }
});

function ShareHarness({ onShare, error }: { onShare: (name: string) => Promise<boolean>; error?: string }) {
  const [name, setName] = useState("Orders");
  return (
    <ShareViewMenu
      name={name}
      onNameChange={setName}
      disabled={false}
      canShare
      sharing={false}
      error={error}
      onShare={onShare}
    />
  );
}

function _setupDom() {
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
}
