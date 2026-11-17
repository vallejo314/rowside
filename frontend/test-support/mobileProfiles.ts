import { devices, type BrowserContextOptions } from "playwright";
import mobileProfiles from "./mobileProfiles.json" with { type: "json" };

type MobileProfileId = keyof typeof mobileProfiles;
const MOBILE_SMOKE_PROFILE_IDS = ["android-reference", "narrow-stress"] as const;
const MOBILE_MATRIX_PROFILE_IDS = [
  ...MOBILE_SMOKE_PROFILE_IDS,
  "phone-landscape",
  "short-height-stress",
  "touch-tablet",
] as const;
const BASELINE_PROFILE_IDS = [...MOBILE_MATRIX_PROFILE_IDS, "desktop-control"] as const;

/** Build Playwright context options from a shared device profile. */
function mobileContextOptions(id: MobileProfileId): BrowserContextOptions {
  const { device, viewport, deviceScaleFactor, isMobile, hasTouch } = mobileProfiles[id];
  const options = { viewport, deviceScaleFactor, isMobile, hasTouch };
  if (!device) return options;
  const descriptor = devices[device];
  if (!descriptor) throw new Error(`Playwright has no device descriptor named ${device}`);
  const { defaultBrowserType, ...context } = descriptor;
  if (defaultBrowserType !== "chromium") throw new Error(`Mobile profiles require Chromium: ${device}`);
  return { ...context, ...options };
}

export {
  mobileProfiles,
  mobileContextOptions,
  BASELINE_PROFILE_IDS,
  MOBILE_SMOKE_PROFILE_IDS,
  MOBILE_MATRIX_PROFILE_IDS,
  type MobileProfileId,
};
