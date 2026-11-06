import react from "@vitejs/plugin-react";
import { playwright } from "@vitest/browser-playwright";
import { coverageConfigDefaults, defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react()],
  // The browser task generates the MSW worker here. Keep it out of application assets.
  publicDir: ".browser-public",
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
          include: ["src/**/*.test.{ts,tsx}"],
          exclude: ["src/**/*.browser.test.{ts,tsx}"],
        },
      },
      {
        extends: true,
        // Prebundle App dependencies to prevent optimizer reloads during cold test collection.
        optimizeDeps: {
          include: [
            "@codemirror/commands",
            "@codemirror/lang-json",
            "@codemirror/lang-sql",
            "@lezer/highlight",
            "@mantine/hooks",
            "@tanstack/react-query",
            "@uiw/react-codemirror",
            "react-virtuoso",
          ],
        },
        test: {
          name: "browser",
          include: ["src/**/*.browser.test.{ts,tsx}"],
          testTimeout: 15_000,
          browser: {
            enabled: true,
            provider: playwright(),
            instances: [{ browser: "chromium" }],
            headless: true,
          },
        },
      },
    ],
  },
});
