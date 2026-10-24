// @vitest-environment jsdom
import { useState } from "react";
import { MantineProvider } from "@mantine/core";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ShareViewMenu } from "./ShareViewMenu";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("focuses the share form and returns focus after Escape or Cancel", async () => {
  _setupDom();
  const share = vi.fn(async () => true);
  render(
    <MantineProvider>
      <ShareHarness onShare={share} />
    </MantineProvider>,
  );
  const trigger = screen.getByRole("button", { name: "Share View" });
  expect(trigger.getAttribute("aria-expanded")).toBe("false");
  fireEvent.click(trigger);
  expect(trigger.getAttribute("aria-expanded")).toBe("true");
  const panel = await screen.findByRole("dialog");
  expect(panel.textContent).toContain("Share View");
  const name = within(panel).getByRole("textbox", { name: "Shared View Name" }) as HTMLInputElement;
  expect(name.value).toBe("Orders");
  expect(document.activeElement).toBe(name);
  fireEvent.keyDown(name, { key: "Escape" });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.activeElement).toBe(trigger);
  fireEvent.click(trigger);
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.activeElement).toBe(trigger);
  expect(share).not.toHaveBeenCalled();
});

it("keeps the entered name for a retry and closes only after sharing succeeds", async () => {
  _setupDom();
  const share = vi.fn().mockResolvedValueOnce(false).mockResolvedValueOnce(true);
  const { rerender } = render(
    <MantineProvider>
      <ShareHarness onShare={share} />
    </MantineProvider>,
  );
  const trigger = screen.getByRole("button", { name: "Share View" });
  fireEvent.click(trigger);
  const input = screen.getByRole("textbox", { name: "Shared View Name" }) as HTMLInputElement;
  fireEvent.change(input, { target: { value: " Team Orders " } });
  fireEvent.submit(screen.getByRole("dialog").querySelector("form")!);
  await waitFor(() => expect(share).toHaveBeenCalledExactlyOnceWith("Team Orders"));
  expect(screen.queryByRole("dialog")).not.toBeNull();
  rerender(
    <MantineProvider>
      <ShareHarness onShare={share} error="Could not share this view." />
    </MantineProvider>,
  );
  expect(within(screen.getByRole("dialog")).getByRole("alert").textContent).toBe("Could not share this view.");
  fireEvent.keyDown(input, { key: "Escape" });
  fireEvent.click(trigger);
  expect((screen.getByRole("textbox", { name: "Shared View Name" }) as HTMLInputElement).value).toBe(" Team Orders ");
  fireEvent.submit(screen.getByRole("dialog").querySelector("form")!);
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(share).toHaveBeenCalledTimes(2);
  expect(trigger.getAttribute("aria-expanded")).toBe("false");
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
