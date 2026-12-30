import { defineConfig, devices } from "@playwright/test";

/** Generated libraries, databases and reports. On disk: /tmp may be in memory. */
const folder = process.env.SUBMON_E2E ?? "/var/tmp/submon-e2e";

/** For a machine that has another version of a browser than Playwright would download, or has it elsewhere. */
const own = (browser: string | undefined) => (browser ? { executablePath: browser } : {});

export default defineConfig({
  testDir: "e2e",
  outputDir: `${folder}/results`,
  // Every test has libraries of its own, gigabytes together.
  preserveOutput: "failures-only",
  fullyParallel: true,
  // Each has a SubMon and a browser beside it.
  workers: process.env.CI ? 2 : 4,
  timeout: 60_000,
  forbidOnly: Boolean(process.env.CI),
  reporter: "list",
  projects: [
    {
      name: "desktop",
      testIgnore: "phone.spec.ts",
      use: {
        browserName: "chromium",
        viewport: { width: 1440, height: 900 },
        launchOptions: own(process.env.SUBMON_CHROMIUM),
      },
    },
    {
      // The engine of Safari, with touch.
      name: "phone",
      testMatch: "phone.spec.ts",
      use: { ...devices["iPhone 15"], launchOptions: own(process.env.SUBMON_WEBKIT) },
    },
  ],
});
