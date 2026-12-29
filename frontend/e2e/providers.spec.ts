import { readdirSync } from "node:fs";
import type { Page } from "@playwright/test";
import {
  allowDownloads,
  expect,
  expectAccessible,
  expectNoSidewaysScrolling,
  makeExample,
  PICTURES,
  photograph,
  type SubMon,
  send,
  test,
} from "./submon";

test.use({ options: { hasExample: true, is_quick: true } });
test.setTimeout(300_000);

const SLOWLY = { timeout: 90_000 };

async function look(page: Page, name: string) {
  for (const width of [1440, 390, 320]) {
    await page.setViewportSize({ width, height: width > 1000 ? 900 : 844 });
    for (const colorScheme of ["light", "dark"] as const) {
      await page.emulateMedia({ colorScheme });
      await expectAccessible(page);
      if (PICTURES) await photograph(page, `${PICTURES}/${name}-${width}-${colorScheme}.png`);
    }
    await expectNoSidewaysScrolling(page);
  }
  await page.setViewportSize({ width: 1440, height: 900 });
}

const site = (page: Page, name: string) => page.getByRole("region", { name });
const spanish = (submon: SubMon, folder: string) =>
  readdirSync(`${submon.files}/${folder}`).filter((name) => name.endsWith(".es.srt"));
const SEASON = "tv/Łódź/Season 1";
const turnOnSubVault = (page: Page) => send(page, "PUT", "/providers/subvault", {});

async function openFilm(page: Page) {
  const found = await page.request.get("/api/v1/titles?kind=movie&q=winter+light");
  const { items } = await found.json();
  await page.goto(`/library/${items.find((each: { name: string }) => each.name === "Winter Light").id}`);
}
async function openShow(page: Page) {
  const { items } = await (await page.request.get("/api/v1/titles?kind=series")).json();
  await page.goto(`/library/${items[0].id}`);
}

test("a wrong key, then a right one, and a subtitle from the second site that outlives it", async ({
  page,
  submon,
}) => {
  await makeExample(page, submon);
  await allowDownloads(page, "movie");
  await page.goto("/settings/providers");
  await look(page, "100-sites");
  const subdl = site(page, "SubDL");
  await subdl.getByRole("button", { name: "Turn on SubDL" }).click();
  await expect(subdl.getByLabel("Key")).toBeFocused();
  await subdl.getByLabel("Key").fill("wrong");
  await subdl.getByRole("button", { name: "Save" }).click();
  await expect(subdl.getByRole("alert")).toContainText("SubDL refused");
  await look(page, "101-sites-refused");
  await subdl.getByLabel("Key").fill(" r1ght ");
  await subdl.getByRole("button", { name: "Save" }).click();
  await expect(subdl.getByText("The key works, and is stored.")).toBeFocused();
  await expect(subdl).toContainText("SubDL does not say how many downloads are left");
  expect(await page.content()).not.toContain("r1ght");
  await look(page, "102-sites-on");

  await openFilm(page);
  await page.getByRole("button", { name: "Search for Spanish" }).click();
  await expect(page.getByText("20 subtitles found.")).toBeVisible();
  await page.getByRole("button", { name: /^Show all/ }).click();
  await look(page, "103-found-at-two");
  const fitting = page.locator(".results li").filter({ hasText: "SubDL" }).filter({ hasText: "file name" });
  await fitting.getByRole("button", { name: "Get" }).click();
  await expect(page.getByText(/^Saved today at/)).toBeVisible({ timeout: 60_000 });
  await expect(page.getByText(/^From SubDL: /)).toBeVisible();
  const folder = "films/Winter Light (1980)";
  expect(spanish(submon, folder)).toHaveLength(1);

  await page.goto("/settings/providers");
  await subdl.getByRole("button", { name: "Turn off SubDL" }).click();
  await expect(subdl.getByText("Its key is stored.")).toBeVisible();
  await look(page, "103-site-off");
  await page.reload();
  await subdl.getByRole("button", { name: "Turn on SubDL" }).click();
  await expect(subdl.getByText("SubDL is on.")).toBeVisible();
  await subdl.getByRole("button", { name: "Remove key SubDL" }).click();
  await expect(subdl.getByText("The key was removed.")).toBeFocused();
  await openFilm(page);
  await page.getByRole("button", { name: "Undo" }).click();
  await expect(page.getByText(/^Undone\./)).toBeVisible();
  expect(spanish(submon, folder)).toHaveLength(0);
});

test("a season is filled from the second site when the first allows no more", async ({ page, submon }) => {
  await makeExample(page, submon, ["en", "es"]);
  await allowDownloads(page, "series");
  await turnOnSubVault(page);
  await submon.let("use up OpenSubtitles.com");
  await openShow(page);
  await page.getByRole("button", { name: "Get missing subtitles of Season 1" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("OpenSubtitles.com says that you have 0 of 20 downloads left.");
  await expect(dialog).toContainText("goes on with the other sites");
  await look(page, "104-season-question");
  await dialog.getByRole("button", { name: "Get subtitles" }).click();
  await page.getByRole("link", { name: "See how far it is" }).click();
  await expect(page.locator(".batch")).toContainText("4 saved", { timeout: 120_000 });
  await expect(page.locator(".batch")).not.toContainText("allow no more");
  await expect(page.getByText(/^From SubVault: /)).toHaveCount(4);
  await look(page, "105-season-done");
  expect(spanish(submon, SEASON)).toHaveLength(4);
});

test("a site that is down keeps no new episode waiting, and is named in a search", async ({
  page,
  submon,
}) => {
  await makeExample(page, submon, ["en", "es"]);
  await allowDownloads(page, "series");
  await turnOnSubVault(page);
  await submon.let("switch SubVault off");
  await page.goto("/settings/libraries");
  const itself = page.getByLabel("Get subtitles for new videos by itself").last();
  await itself.check();
  await expect(page.getByText("One moment…")).toHaveCount(0);
  await submon.let("add episode 5");
  await page.goto("/activity?tab=downloads");
  const list = page.locator(".batches > li").first();
  await expect(list).toContainText("1 saved", SLOWLY);
  expect(spanish(submon, SEASON)).toEqual(["Łódź S01E05.es.srt"]);

  await openShow(page);
  await page.goto(`${page.url()}?open=1`);
  await page.getByRole("button", { name: "Episode 1", exact: true }).click();
  await page.getByRole("button", { name: "Search for Spanish" }).click();
  await expect(page.getByText("SubVault did not answer. These are from the others.")).toBeVisible();
  await expect(page.getByText(/subtitles found\./)).toBeVisible();
  await look(page, "106-one-down");
});
