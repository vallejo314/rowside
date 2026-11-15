import { defineBrowserCommand } from "@vitest/browser-playwright";

const mobileTap = defineBrowserCommand(async ({ iframe }, selector: string) => {
  await iframe.locator(selector).tap();
});

export { mobileTap };
