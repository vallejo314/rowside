import { commands, page } from "vitest/browser";

/** Resize the test frame and clear Chromium's retained mobile page scale. */
async function mobileViewport(width: number, height: number): Promise<void> {
  await page.viewport(width, height);
  await commands.resetMobilePageScale();
}

export { mobileViewport };
