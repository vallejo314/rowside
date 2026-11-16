import { defineBrowserCommand } from "@vitest/browser-playwright";

const mobileTap = defineBrowserCommand(async ({ iframe }, selector: string) => {
  await iframe.locator(selector).tap();
});

const resetMobilePageScale = defineBrowserCommand(async ({ context, page }) => {
  const session = await context.newCDPSession(page);
  try {
    await session.send("Emulation.setPageScaleFactor", { pageScaleFactor: 1 });
  } finally {
    await session.detach();
  }
});

export { mobileTap, resetMobilePageScale };
