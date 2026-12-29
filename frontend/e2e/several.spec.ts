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
  test,
} from "./submon";

test.use({ options: { hasExample: true } });
test.setTimeout(300_000);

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

async function open(page: Page, name: string, kind: "movie" | "series" = "movie") {
  const found = await page.request.get(`/api/v1/titles?kind=${kind}&q=${encodeURIComponent(name)}`);
  const { items } = await found.json();
  await page.goto(`/library/${items.find((each: { name: string }) => each.name === name).id}`);
}

const ask = async (page: Page, of: string) => {
  await page.getByRole("button", { name: `Get missing subtitles of ${of}` }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
};
const start = (page: Page) => page.getByRole("dialog").getByRole("button", { name: "Get subtitles" });
const finished = (page: Page) =>
  expect(page.locator(".batch, .batches > li").first()).not.toContainText("to go", { timeout: 120_000 });
const FILM = "\u2068Winter Light\u2069";
const saved = (submon: SubMon, season: number) =>
  readdirSync(`${submon.files}/tv/Łódź/Season ${season}`).filter((name) => name.endsWith(".es.srt"));

test("what is not sure is not fetched, and is listed for the owner", async ({ page, submon }) => {
  await makeExample(page, submon);
  await open(page, "Winter Light");
  await ask(page, FILM);
  await expect(page.getByRole("dialog").getByRole("link", { name: "Add your account" })).toBeVisible();
  await expect(start(page)).toHaveCount(0);
  await allowDownloads(page, "movie");

  await open(page, "Winter Light");
  await ask(page, FILM);
  await expect(page.getByRole("dialog")).toContainText("you have 20 of 20 downloads left");
  await look(page, "80-several-question");
  await start(page).click();
  await expect(page.getByText(/^SubMon is looking for 3 missing subtitles/)).toBeVisible();
  await look(page, "81-several-begun");
  await page.getByRole("link", { name: "See how far it is" }).click();
  await finished(page);
  await page.getByRole("link", { name: /^For you 2/ }).click();
  const items = page.getByRole("list", { name: "Subtitles" }).getByRole("listitem");
  await expect(items).toHaveCount(2);
  await expect(items.first()).toContainText("What was found has only the title in common");
  await look(page, "82-several-for-you");
  await page.getByRole("link", { name: /^Not saved 1/ }).click();
  await expect(items).toHaveCount(1);
  await expect(items).toContainText("The subtitle sites have none for this video");
  await items.getByRole("link").click();
  await expect(page.getByRole("button", { name: "Search for Spanish" })).toBeVisible();
});

test("a season gets what it lacks with one press, and each can be undone", async ({ page, submon }) => {
  await makeExample(page, submon);
  await allowDownloads(page, "series");
  await open(page, "Łódź", "series");
  await look(page, "83-several-seasons");
  await ask(page, "Season 1");
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Get missing subtitles of Season 1" })).toBeFocused();
  await ask(page, "Season 1");
  await expect(page.getByRole("dialog")).toContainText("Danish, 4 missing");
  await start(page).click();
  await expect(page.locator("tr.season", { hasText: "Season 1" })).not.toContainText("Spanish", {
    timeout: 120_000,
  });
  await look(page, "84-several-season-done");
  expect(saved(submon, 1)).toHaveLength(4);

  await page.getByRole("link", { name: "See how far it is" }).click();
  await finished(page);
  await expect(page.locator(".batch")).toContainText("4 saved, 4 not saved");
  await look(page, "85-several-items");
  await page.getByRole("button", { name: "Undo" }).first().click();
  await expect(page.getByText(/^Undone\./)).toBeVisible();
  await expect(page.locator(".batch")).toContainText("3 saved, 5 not saved");
  expect(saved(submon, 1)).toHaveLength(3);
  await page.getByRole("link", { name: "All downloads" }).click();
  await expect(page.locator(".batches > li")).toHaveCount(1);
});

test("when the allowance ends it waits, and what is left can be cancelled", async ({ page, submon }) => {
  await makeExample(page, submon);
  await allowDownloads(page, "series");
  await submon.leaveTwoDownloads();
  await page.goto("/library?kind=series");
  await page.getByRole("checkbox", { name: "Łódź" }).check();
  await look(page, "86-several-ticked");
  await page.getByRole("button", { name: "Get missing subtitles" }).click();
  await expect(page.getByRole("dialog")).toContainText("When they are used up SubMon waits");
  await look(page, "87-several-too-few");
  await start(page).click();
  await page.getByRole("link", { name: "See how far it is" }).click();
  await expect(page.locator(".batch")).toContainText("SubMon goes on by itself today at", {
    timeout: 120_000,
  });
  await expect(page.locator(".batch")).toContainText("2 saved");
  await page.getByRole("link", { name: "All downloads" }).click();
  await look(page, "88-several-held");
  await page.getByRole("button", { name: "Cancel what is left" }).click();
  await expect(page.getByRole("button", { name: "Cancel what is left" })).toHaveCount(0);
  await finished(page);
  await look(page, "89-several-cancelled");
});
