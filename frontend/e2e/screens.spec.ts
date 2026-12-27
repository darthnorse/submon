import { mkdirSync, renameSync } from "node:fs";
import type { Page } from "@playwright/test";
import {
  connect,
  expect,
  expectAccessible,
  expectNoSidewaysScrolling,
  heading,
  makeLibrary,
  PASSWORD,
  setPassword,
  test,
} from "./submon";

/** Where to put a picture of every screen. Without it, they are only checked. */
const pictures = process.env.SUBMON_PICTURES;

/** One screen in every size and theme: no serious finding, and nothing beyond the edge. */
async function look(page: Page, name: string) {
  await expect(page.locator("main h1")).toBeVisible();
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: width === 390 ? 844 : 900 });
    for (const colorScheme of ["light", "dark"] as const) {
      await page.emulateMedia({ colorScheme });
      await expectAccessible(page);
      if (pictures) {
        await page.screenshot({ path: `${pictures}/${name}-${width}-${colorScheme}.png`, fullPage: true });
      }
    }
    await expectNoSidewaysScrolling(page);
    await page.evaluate(() => document.documentElement.style.setProperty("font-size", "200%"));
    if (pictures) await page.screenshot({ path: `${pictures}/${name}-${width}-large.png`, fullPage: true });
    await expectNoSidewaysScrolling(page);
    await page.evaluate(() => document.documentElement.style.removeProperty("font-size"));
  }
  await page.setViewportSize({ width: 1440, height: 900 });
}

test.setTimeout(240_000);

test("the screens of the setup", async ({ page, submon }) => {
  await page.goto("/");
  await expect(heading(page, "Choose a password")).toBeVisible();
  await look(page, "01-password");
  await setPassword(page);
  await look(page, "02-server");
  await page.getByText("Jellyfin", { exact: true }).click();
  await page.getByLabel("Address").fill(submon.jellyfin);
  await page.getByRole("textbox", { name: "User name" }).fill(submon.user);
  await page.getByRole("textbox", { name: "Password" }).fill("wrong");
  await page.getByRole("button", { name: "Connect" }).click();
  await expect(page.getByRole("alert")).toBeVisible();
  await look(page, "03-server-refused");
  await connect(page, submon);
  await expect(page.getByRole("button", { name: "Add 2 folders" })).toBeVisible();
  const anime = page.getByRole("group", { name: "/data/anime" });
  await anime.getByLabel("In SubMon").fill(`${submon.media}/films`);
  await anime.getByRole("button", { name: "Check" }).click();
  await expect(anime.getByRole("checkbox", { name: "Add it anyway" })).toBeVisible();
  await look(page, "04-libraries");
  await page.getByRole("button", { name: "Add 2 folders" }).click();
  await expect(page.getByRole("button", { name: "Continue" })).toBeVisible();
  await look(page, "05-libraries-added");
  await page.getByRole("button", { name: "Continue" }).click();
  await page.getByLabel("Find a language").fill("spanish");
  await page.getByRole("checkbox", { name: "Spanish" }).check();
  await page.getByLabel("Find a language").fill("");
  await look(page, "06-languages");
  await page.getByRole("button", { name: "Save languages" }).click();
  await expect(heading(page, "Your library")).toBeVisible();
  await look(page, "07-done");
  await page.goto("/setup/server");
  await look(page, "08-server-connected");
  await page.getByRole("button", { name: "Connect again or change it" }).click();
  await page.getByText("Emby", { exact: true }).click();
  await page.getByText("API key", { exact: true }).click();
  await page.getByLabel("Address").fill(submon.emby);
  await page.getByRole("textbox", { name: "API key" }).fill(submon.token);
  await page.getByRole("button", { name: "Connect" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await look(page, "09-another-server");
});

test("the screens of Plex", async ({ page, submon }) => {
  await setPassword(page);
  await page.getByText("Plex", { exact: true }).click();
  await look(page, "10-plex");
  const opening = page.waitForEvent("popup");
  await page.getByRole("button", { name: "Sign in with Plex" }).click();
  await opening;
  await expect(page.getByText("Waiting for you")).toBeVisible();
  await look(page, "11-plex-window");
  await page.getByText("Code for plex.tv/link").click();
  await page.getByRole("button", { name: "Get a code" }).click();
  await expect(page.getByLabel("Code", { exact: true })).toBeVisible();
  await look(page, "12-plex-code");
  await submon.allowAtPlex();
  await expect(page.getByRole("radio", { name: "Living room" })).toBeVisible();
  await look(page, "13-plex-servers");
  await page.getByText("Address and token").click();
  await look(page, "14-plex-token");
});

test.describe("without mounted folders", () => {
  test.use({ options: { mounted: false } });

  test("the screens of an empty SubMon", async ({ page, submon }) => {
    await setPassword(page);
    await connect(page, submon);
    await expect(page.getByText("None of these folders were found.")).toBeVisible();
    await look(page, "15-libraries-not-found");
    await page.goto("/setup/done");
    await look(page, "16-no-library");
    await page.goto("/settings");
    await look(page, "17-settings");
    await page.goto("/nothing-here");
    await look(page, "18-not-found");
    await page.goto("/settings/account");
    await page.getByRole("button", { name: "Sign out" }).click();
    await page.getByLabel("Password").fill(`${PASSWORD}?`);
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page.getByRole("alert")).toBeVisible();
    await look(page, "19-sign-in");
    const answer = { code: "starting", message: "", retryable: true, correlation_id: "c" };
    await page.route("**/api/v1/session", (route) => route.fulfill({ status: 503, json: { error: answer } }));
    await page.goto("/");
    await expect(heading(page, "SubMon is starting")).toBeVisible();
    await look(page, "20-starting");
    answer.code = "migration_failed";
    answer.message = "The database could not be upgraded. SubMon restored the copy it made before.";
    await expect(heading(page, "SubMon cannot start")).toBeVisible();
    await look(page, "21-cannot-start");
  });
});

test("the screens of the settings", async ({ page, submon }) => {
  await makeLibrary(page, submon);
  const films = page.getByRole("region", { name: "Films" });
  await look(page, "30-libraries");
  await films.getByRole("button", { name: "Remove" }).click();
  await look(page, "31-remove-folder");
  await page.getByRole("button", { name: "Cancel" }).click();
  await films.getByRole("link", { name: "Change" }).click();
  await page.getByLabel("Left out").fill("Extras\nKids/Old");
  await page.getByLabel("Path").fill(submon.media);
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("alert")).toBeVisible();
  await look(page, "32-change-folder-refused");
  mkdirSync(`${submon.media}/away`);
  for (let n = 0; n < 20; n += 1)
    renameSync(`${submon.media}/films/Film ${n} (2001)`, `${submon.media}/away/${n}`);
  let goOn = () => {};
  const held = new Promise<void>((resolve) => {
    goOn = resolve;
  });
  await page.route("**/api/v1/roots/*", async (route) => {
    await held;
    await route.continue();
  });
  await page.getByRole("button", { name: "Save" }).click();
  await page.getByRole("link", { name: "Cancel" }).click();
  goOn();
  await expect(page.getByRole("alert")).toContainText("were not saved");
  await look(page, "49-changes-not-saved");
  await page.getByRole("button", { name: "Close" }).click();
  await films.getByRole("button", { name: "Scan now" }).click();
  await expect(films).toContainText("20 of 62", { timeout: 20_000 });
  renameSync(`${submon.media}/tv`, `${submon.media}/tv-away`);
  await page.getByRole("region", { name: "סדרות" }).getByRole("button", { name: "Scan now" }).click();
  await expect(page.getByText("Is its disk or share mounted?")).toBeVisible({ timeout: 20_000 });
  await look(page, "33-libraries-with-problems");
  await films.getByRole("button", { name: "Accept the missing files" }).click();
  await look(page, "34-accept");
  await page.getByRole("button", { name: "Cancel" }).click();
  await page.getByRole("link", { name: "Add folders" }).click();
  await expect(page.getByRole("link", { name: "Done" })).toBeVisible();
  await look(page, "35-add-folders");
  await page.getByRole("link", { name: "Media server" }).click();
  await page.getByRole("button", { name: "Test" }).click();
  await expect(page.getByText("answered.")).toBeVisible();
  await look(page, "36-media-server");
  await page.route("**/api/v1/servers/test", (route) =>
    route.fulfill({ json: { address: submon.jellyfin, name: "Other", same_as: null } }),
  );
  await page.getByRole("button", { name: "Test" }).click();
  await expect(page.getByRole("alert")).toContainText("Another media server");
  await look(page, "48-another-server-answers");
  await page.getByRole("link", { name: "Sign in again" }).click();
  await expect(page.getByLabel("Address")).toBeVisible();
  await look(page, "37-sign-in-again");
  await page.getByRole("link", { name: "Cancel" }).click();
  await page.getByRole("link", { name: "Change address" }).click();
  await page.getByLabel("Address").fill("192.168.1.10:8096");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("alert")).toBeVisible();
  await look(page, "38-change-address");
  await page.getByRole("link", { name: "Cancel" }).click();
  await page.getByRole("link", { name: "Switch to another server" }).click();
  await page.getByText("Emby", { exact: true }).click();
  await page.getByText("API key", { exact: true }).click();
  await page.getByLabel("Address").fill(submon.emby);
  await page.getByRole("textbox", { name: "API key" }).fill(submon.token);
  await page.getByRole("button", { name: "Connect" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await look(page, "39-switch-server");
  await page.getByRole("button", { name: "Use this server instead" }).click();
  await expect(page.getByRole("button", { name: "Look again" })).toBeVisible();
  await look(page, "40-link-folders");
  await page.getByRole("link", { name: "Media server" }).click();
  await expect(page.getByText("need their library")).toBeVisible();
  await look(page, "41-media-server-to-link");
  await page.getByRole("link", { name: "Libraries", exact: true }).click();
  await expect(page.getByRole("link", { name: "Choose its library" }).first()).toBeVisible();
  await look(page, "42-libraries-to-link");
});

test("the other screens of the settings", async ({ page }) => {
  await setPassword(page);
  await page.goto("/settings/libraries");
  await expect(page.getByText("No folder was added yet.")).toBeVisible();
  await look(page, "43-no-folder");
  await page.goto("/settings/reading");
  await page.getByLabel("Videos read at once").selectOption("6");
  await look(page, "44-reading");
  await page.getByRole("button", { name: "Pause reading" }).click();
  await expect(page.getByText("SubMon is paused.")).toBeVisible();
  await look(page, "45-reading-paused");
  await page.goto("/settings/appearance");
  await look(page, "46-appearance");
  await page.goto("/settings/account");
  await look(page, "47-account");
});
