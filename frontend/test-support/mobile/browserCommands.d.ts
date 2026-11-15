type BaselineMetrics = {
  viewport: { width: number; height: number; devicePixelRatio: number; maxTouchPoints: number };
  media: { compact: boolean; coarse: boolean };
  [key: string]: unknown;
};

declare module "vitest/browser" {
  interface BrowserCommands {
    baselineTap: (selector: string) => Promise<void>;
    captureBaseline: (label: string, metrics: BaselineMetrics) => Promise<void>;
  }
}

export { type BaselineMetrics };
