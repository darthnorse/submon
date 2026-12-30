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
} from "./submon";

export const SLOWLY = { timeout: 90_000 };
export const BY_ITSELF = "Get subtitles for new videos by itself";

export async function look(page: Page, name: string) {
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
