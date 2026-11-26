import { defineBrowserCommand } from "@vitest/browser-playwright";

type GridResizeGeometry = {
  before: { left: number; width: number };
  expanded: { left: number; width: number };
  restored: { left: number; width: number };
};
type GridScrollbarPosition = { before: number; top: number };

const resizeGridAfterWheel = defineBrowserCommand(async ({ page, iframe }, selector: string) => {
  const viewport = iframe.locator(selector);
  const box = await viewport.boundingBox();
  if (!box) throw new Error("Missing grid viewport");
  await viewport.evaluate((element) => {
    element.addEventListener(
      "scrollend",
      () => {
        const grid = element.closest<HTMLElement>(".viewer__grid")!;
        const originalWidth = grid.style.width;
        const before = { left: element.scrollLeft, width: element.clientWidth };
        // Force both layouts before ResizeObserver can report the intermediate size.
        grid.style.width = "1000px";
        const expanded = { left: element.scrollLeft, width: element.clientWidth };
        grid.style.width = originalWidth;
        const restored = { left: element.scrollLeft, width: element.clientWidth };
        element.setAttribute("data-resize-geometry", JSON.stringify({ before, expanded, restored }));
      },
      { once: true },
    );
  });
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.wheel(760, 0);
  const recorded = iframe.locator("[data-resize-geometry]");
  await recorded.waitFor({ state: "attached", timeout: 5000 });
  return JSON.parse((await recorded.getAttribute("data-resize-geometry"))!) as GridResizeGeometry;
});

const clickGridScrollbar = defineBrowserCommand(async ({ page, iframe }, selector: string) => {
  const scrollbar = iframe.locator(selector);
  const box = await scrollbar.boundingBox();
  if (!box) throw new Error("Missing grid scrollbar");
  await scrollbar.evaluate((element) => {
    const before = element.scrollTop;
    const onEnd = () => {
      if (element.scrollTop <= before + 50) return;
      element.removeEventListener("scrollend", onEnd);
      element.setAttribute("data-scrollbar-position", JSON.stringify({ before, top: element.scrollTop }));
    };
    element.addEventListener("scrollend", onEnd);
  });
  await page.mouse.click(box.x + box.width - 5, box.y + box.height * 0.8);
  const recorded = iframe.locator("[data-scrollbar-position]");
  await recorded.waitFor({ state: "attached", timeout: 5000 });
  return JSON.parse((await recorded.getAttribute("data-scrollbar-position"))!) as GridScrollbarPosition;
});

export { resizeGridAfterWheel, clickGridScrollbar, type GridResizeGeometry, type GridScrollbarPosition };
