import { readdirSync } from "node:fs";
import type { Page } from "@playwright/test";
import { allowDownloads, expect, makeExample, type SubMon } from "./submon";

export const SLOWLY = { timeout: 90_000 };
export const BY_ITSELF = "Get subtitles for new videos by itself";

export const folder = (submon: SubMon) => `${submon.files}/tv/Łódź/Season 1`;
export const spanish = (submon: SubMon, episode: number) =>
  readdirSync(folder(submon)).filter((name) => name === `Łódź S01E0${episode}.es.srt`);
export const downloads = (page: Page) => page.goto("/activity?tab=downloads");
export const list = (page: Page) => page.locator(".batches > li").first();

/** Each episode there is has English inside, and Spanish is wanted too. */
export async function begin(page: Page, submon: SubMon) {
  await makeExample(page, submon, ["en", "es"]);
  await allowDownloads(page, "series");
  await page.goto("/settings/libraries");
  const [films, shows] = [page.locator(".root").nth(0), page.locator(".root").nth(1)];
  await expect(films.getByLabel(BY_ITSELF)).toBeDisabled();
  await expect(shows.getByLabel(BY_ITSELF)).not.toBeChecked();
  await shows.getByLabel(BY_ITSELF).check();
  await expect(page.getByText("One moment…")).toHaveCount(0);
  await expect(shows.getByLabel(BY_ITSELF)).toBeChecked();
}
