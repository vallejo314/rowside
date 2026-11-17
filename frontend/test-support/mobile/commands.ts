import { defineBrowserCommand } from "@vitest/browser-playwright";
import { setTimeout as delay } from "node:timers/promises";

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

const mobilePan = defineBrowserCommand(
  async ({ context, page, iframe }, selector: string, delta: { x: number; y: number }) => {
    if (
      ![delta.x, delta.y].every((value) => Number.isFinite(value) && Math.abs(value) <= 2000) ||
      (!delta.x && !delta.y)
    )
      throw new Error("A touch pan needs a nonzero distance of at most 2000 CSS pixels per axis");
    if (delta.x !== 0 && delta.y !== 0) throw new Error("Pan one axis at a time");
    const target = iframe.locator(selector);
    await target.scrollIntoViewIfNeeded();
    const box = await target.boundingBox();
    const size = page.viewportSize();
    if (!box || !size) throw new Error("Touch pan target has no viewport bounds");
    const left = Math.max(0, box.x);
    const right = Math.min(size.width, box.x + box.width);
    const top = Math.max(0, box.y);
    const bottom = Math.min(size.height, box.y + box.height);
    if (right <= left || bottom <= top) throw new Error("Touch pan target is outside the viewport");
    const before = await target.evaluate((element) => ({ left: element.scrollLeft, top: element.scrollTop }));
    const session = await context.newCDPSession(page);
    let touching = false;
    try {
      const horizontal = delta.x !== 0;
      const distance = horizontal ? delta.x : delta.y;
      const direction = Math.sign(distance);
      const maxSwipe = (horizontal ? right - left : bottom - top) / 2;
      const swipeCount = Math.ceil(Math.abs(distance) / maxSwipe);
      // Split evenly so a tiny final remainder is not interpreted as a tap.
      const swipe = Math.abs(distance) / swipeCount;
      // Bounds are in the main frame. Keep each finger path inside the visible target.
      for (let index = 0; index < swipeCount; index++) {
        const x = left + (right - left) * (horizontal && direction < 0 ? 0.25 : 0.75);
        const y = top + (bottom - top) * (!horizontal && direction < 0 ? 0.25 : 0.75);
        touching = true;
        await session.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [{ x, y }] });
        for (let step = 1; step <= 8; step++) {
          await session.send("Input.dispatchTouchEvent", {
            type: "touchMove",
            touchPoints: [
              {
                x: x - (horizontal ? (direction * swipe * step) / 8 : 0),
                y: y - (!horizontal ? (direction * swipe * step) / 8 : 0),
              },
            ],
          });
          await delay(12);
        }
        // Pause before release so the measurement does not depend on an inertial fling.
        await delay(100);
        await session.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
        touching = false;
      }
      await target.evaluate(
        () => new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))),
      );
    } finally {
      if (touching)
        await session.send("Input.dispatchTouchEvent", { type: "touchCancel", touchPoints: [] }).catch(() => undefined);
      await session.detach();
    }
    return {
      before,
      after: await target.evaluate((element) => ({ left: element.scrollLeft, top: element.scrollTop })),
    };
  },
);

export { mobileTap, resetMobilePageScale, mobilePan };
