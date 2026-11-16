type BaselineMetrics = {
  viewport: { width: number; height: number; devicePixelRatio: number; maxTouchPoints: number };
  media: { compact: boolean; coarse: boolean };
  [key: string]: unknown;
};

declare module "vitest/browser" {
  interface BrowserCommands {
    mobileTap: (selector: string) => Promise<void>;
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
import type mobileProfiles from "../mobileProfiles.json";
