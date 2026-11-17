import type mobileProfiles from "../mobileProfiles.json";

type PanOffsets = { left: number; top: number };
type BaselineMetrics = {
  viewport: { width: number; height: number; devicePixelRatio: number; maxTouchPoints: number };
  media: { compact: boolean; coarse: boolean };
  [key: string]: unknown;
};

declare module "vitest/browser" {
  interface BrowserCommands {
    mobileTap: (selector: string) => Promise<void>;
    /**
     * Pan one axis using Chromium/CDP touch events.
     * Delta requests scroll distance in CSS pixels: positive x/y scrolls right/down.
     * Use one nonzero axis with a magnitude of at most 2000.
     * Returns measured before/after offsets; movement need not equal the requested delta.
     */
    mobilePan: (
      selector: string,
      delta: { x: number; y: number },
    ) => Promise<{ before: PanOffsets; after: PanOffsets }>;
    resetMobilePageScale: () => Promise<void>;
    captureBaseline: (label: string, metrics: BaselineMetrics) => Promise<void>;
  }
}

declare module "vitest" {
  interface ProvidedContext {
    mobileProfile: (typeof mobileProfiles)[keyof typeof mobileProfiles];
  }
}

export { type BaselineMetrics };
