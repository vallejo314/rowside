import { mkdir, writeFile } from "node:fs/promises";
import { resolve } from "node:path";
import react from "@vitejs/plugin-react";
import { defineBrowserCommand, playwright } from "@vitest/browser-playwright";
import { defineConfig } from "vitest/config";
import {
  BASELINE_PROFILE_IDS,
  mobileContextOptions,
  mobileProfiles,
  type MobileProfileId,
} from "./test-support/mobileProfiles.ts";
import type { BaselineMetrics } from "./test-support/mobile/browserCommands";
import { mobileTap } from "./test-support/mobile/commands.ts";

const captureName = process.env.ROWSIDE_MOBILE_CAPTURE_NAME ?? "baseline";
if (!/^[a-z0-9-]+$/.test(captureName)) throw new Error("Invalid mobile capture name");
const evidenceDirectory = resolve(import.meta.dirname, `../.tools/mobile/${captureName}`);

export default defineConfig({
  plugins: [react()],
  publicDir: ".browser-public",
  optimizeDeps: {
    include: [
      "@codemirror/commands",
      "@codemirror/lang-json",
      "@codemirror/lang-sql",
      "@lezer/highlight",
      "@mantine/hooks",
      "@tanstack/react-query",
      "@uiw/react-codemirror",
      "fishery",
      "react-virtuoso",
    ],
  },
  test: {
    include: ["test-support/mobile/Baseline.browser.test.tsx"],
    testTimeout: 30_000,
    browser: {
      enabled: true,
      headless: true,
      instances: BASELINE_PROFILE_IDS.map((id) => ({
        name: id,
        browser: "chromium",
        viewport: mobileProfiles[id].viewport,
        provider: playwright({ contextOptions: mobileContextOptions(id) }),
      })),
      commands: {
        mobileTap,
        captureBaseline: defineBrowserCommand(
          async ({ iframe, project, context }, label: string, metrics: BaselineMetrics) => {
            const name = `${project.name}-${label}`;
            if (!/^[a-z0-9-]+$/.test(name)) throw new Error("Invalid baseline evidence name");
            const profile = mobileProfiles[project.name as MobileProfileId];
            if (
              metrics.viewport.width !== profile.viewport.width ||
              metrics.viewport.height !== profile.viewport.height
            )
              throw new Error(`Test frame does not match ${project.name}`);
            if (metrics.viewport.maxTouchPoints > 0 !== profile.hasTouch || metrics.media.coarse !== profile.hasTouch)
              throw new Error(`Test input capabilities do not match ${project.name}`);
            if (metrics.viewport.devicePixelRatio !== profile.deviceScaleFactor)
              throw new Error(`Test pixel ratio does not match ${project.name}`);
            await mkdir(evidenceDirectory, { recursive: true });
            await iframe.locator("body").screenshot({ path: resolve(evidenceDirectory, `${name}.png`) });
            await writeFile(
              resolve(evidenceDirectory, `${name}.json`),
              JSON.stringify(
                {
                  mode: "fixture",
                  profile: project.name,
                  browserVersion: context.browser()?.version(),
                  label,
                  ...metrics,
                },
                null,
                2,
              ) + "\n",
            );
          },
        ),
      },
    },
  },
});
