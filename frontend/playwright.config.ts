import { defineConfig } from "@playwright/test";

/** Generated libraries, databases and reports. On disk: /tmp may be in memory. */
const folder = process.env.SUBMON_E2E ?? "/var/tmp/submon-e2e";

export default defineConfig({
  testDir: "e2e",
  outputDir: `${folder}/results`,
  workers: 1,
  timeout: 60_000,
  forbidOnly: Boolean(process.env.CI),
  reporter: "list",
  use: {
    browserName: "chromium",
    viewport: { width: 1440, height: 900 },
    launchOptions: {
      // For a machine that has another version of the browser than Playwright would download.
      ...(process.env.SUBMON_CHROMIUM && { executablePath: process.env.SUBMON_CHROMIUM }),
    },
  },
});
