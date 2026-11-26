import react from "@vitejs/plugin-react";
import { playwright } from "@vitest/browser-playwright";
import { coverageConfigDefaults, defineConfig } from "vitest/config";
import {
  MOBILE_SMOKE_PROFILE_IDS,
  MOBILE_MATRIX_PROFILE_IDS,
  mobileContextOptions,
  mobileProfiles,
} from "./test-support/mobileProfiles.ts";
import { mobileTap, resetMobilePageScale, mobilePan } from "./test-support/mobile/commands.ts";
import { resizeGridAfterWheel, clickGridScrollbar } from "./test-support/gridCommands.ts";

const mobileProfileIds =
  process.env.ROWSIDE_MOBILE_MATRIX === "1" ? MOBILE_MATRIX_PROFILE_IDS : MOBILE_SMOKE_PROFILE_IDS;

export default defineConfig({
  plugins: [react()],
  // The browser task generates the MSW worker here. Keep it out of application assets.
  publicDir: ".browser-public",
  // Prebundle reader dependencies to prevent reloads during cold browser collection.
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
    coverage: {
      provider: "v8",
      include: ["src/**/*.{ts,tsx}"],
      exclude: [...coverageConfigDefaults.exclude, "src/**/*.test.{ts,tsx}", "src/**/testFactories.ts"],
      reportsDirectory: "../.tools/quality/frontend",
      reporter: ["text", "html", "json-summary"],
    },
    projects: [
      {
        extends: true,
        test: {
          name: "unit",
          include: ["src/**/*.test.{ts,tsx}", "scripts/**/*.test.ts"],
          exclude: ["src/**/*.browser.test.{ts,tsx}"],
        },
      },
      {
        extends: true,
        test: {
          name: "browser",
          include: ["src/**/*.browser.test.{ts,tsx}"],
          exclude: ["src/**/*.mobile.browser.test.{ts,tsx}"],
          testTimeout: 15_000,
          browser: {
            enabled: true,
            provider: playwright({ launchOptions: { ignoreDefaultArgs: ["--hide-scrollbars"] } }),
            instances: [{ browser: "chromium" }],
            headless: true,
            commands: { resizeGridAfterWheel, clickGridScrollbar },
          },
        },
      },
      ...mobileProfileIds.map((id) => ({
        extends: true as const,
        test: {
          name: `mobile-${id}`,
          include: ["src/**/*.mobile.browser.test.{ts,tsx}"],
          testTimeout: 20_000,
          provide: { mobileProfile: mobileProfiles[id] },
          browser: {
            enabled: true,
            provider: playwright({ contextOptions: mobileContextOptions(id) }),
            viewport: mobileProfiles[id].viewport,
            instances: [{ browser: "chromium" as const }],
            headless: true,
            commands: { mobileTap, resetMobilePageScale, mobilePan },
          },
        },
      })),
    ],
  },
});
