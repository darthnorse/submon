import { existsSync, readdirSync, readFileSync } from "node:fs";
import type { Page } from "@playwright/test";
import {
  allowDownloads,
  askAbout,
  expect,
  expectAccessible,
  expectNoSidewaysScrolling,
  makeExample,
  openWinterLight,
  PICTURES,
  photograph,
  scanFilms,
  test,
} from "./submon";

test.use({ options: { hasExample: true, has_speech: true } });
test.setTimeout(300_000);

const FILM = "Winter Light (1980)";
const watch = (page: Page) => page.getByRole("dialog");
const button = (page: Page, name: string | RegExp) => watch(page).getByRole("button", { name, exact: true });
const folder = (files: string) => `${files}/films/${FILM}`;
const spanish = (files: string) => `${folder(files)}/${FILM}.es.srt`;
const texts = (files: string) => readdirSync(folder(files)).filter((name) => name.endsWith(".srt"));

/** Of each line of a subtitle, its beginning in seconds. */
const startsIn = (content: string) =>
  [...content.matchAll(/^(\d+):(\d+):(\d+),(\d+) -->/gm)].map(
    ([, hours, minutes, seconds, thousandths]) =>
      Number(hours) * 3600 + Number(minutes) * 60 + Number(seconds) + Number(thousandths) / 1000,
  );

const at = (page: Page) => page.locator("video").evaluate((video: HTMLVideoElement) => video.currentTime);
async function expectPlaying(page: Page) {
  await expect(button(page, "Pause")).toBeVisible({ timeout: 60_000 });
  const before = await at(page);
  await expect.poll(() => at(page)).toBeGreaterThan(before + 2);
}

async function look(page: Page, name: string) {
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: width > 1000 ? 900 : 844 });
    for (const colorScheme of ["light", "dark"] as const) {
      await page.emulateMedia({ colorScheme });
      await expectAccessible(page);
      if (PICTURES) await photograph(page, `${PICTURES}/${name}-${width}-${colorScheme}.png`, false);
    }
    await expectNoSidewaysScrolling(page);
  }
  await page.setViewportSize({ width: 1440, height: 900 });
}

test("from the question to a moved text, and back", async ({ page, submon }) => {
  await makeExample(page, submon);
  await allowDownloads(page, "movie");
  await openWinterLight(page);
  await askAbout(page, "OTHER-DIALOGUE");
  await page.locator(".download").getByRole("button", { name: "Watch" }).click();
  await expectPlaying(page);
  await expect(watch(page).getByText(/^\d:\d\d in the video$/)).toBeVisible();
  await expect(watch(page).locator(".shown p").first()).toBeVisible({ timeout: 20_000 });
  await look(page, "50-watch");
  for (const place of ["Middle", "End"]) {
    await watch(page).getByText(place, { exact: true }).click();
    await expectPlaying(page);
  }
  const first = await watch(page).locator("video").getAttribute("src");
  await button(page, "Another moment").click();
  await expect(watch(page).locator("video")).not.toHaveAttribute("src", first ?? "", { timeout: 60_000 });

  const id = await askedFor(page);
  const { found } = await (await page.request.get(`/api/v1/downloads/${id}/text`)).json();
  await button(page, "1 s later").click();
  for (let step = 0; step < 3; step += 1) await button(page, "Later").click();
  await expect(watch(page).getByText("Text 1.3 s later", { exact: true })).toBeVisible();
  expect(texts(submon.files)).toEqual([]);
  await button(page, "Save with the text 1.3 s later").click();
  await expect(watch(page)).toHaveCount(0);
  await expect(page.locator(".download")).toContainText("You moved the text 1.3 seconds later.", {
    timeout: 60_000,
  });
  const starts = startsIn(readFileSync(spanish(submon.files), "utf8"));
  expect(starts).toHaveLength(found.length);
  for (const [place, start] of starts.entries()) expect(start).toBeCloseTo(found[place].start + 1.3, 2);

  await page.goto("/activity?tab=history");
  await page
    .getByRole("button", { name: /Subtitle downloaded and saved/ })
    .first()
    .click();
  await expect(page.getByText("You moved the text 1.3 seconds later.")).toBeVisible();
  await openWinterLight(page);
  await page.getByRole("button", { name: "Undo" }).click();
  await expect(page.getByText(/^Undone\./)).toBeVisible();
  expect(texts(submon.files)).toEqual([]);
});

/** The download that SubMon asks about. */
async function askedFor(page: Page): Promise<number> {
  const { items } = await (await page.request.get("/api/v1/titles?kind=movie&q=winter+light")).json();
  const title = items.find(({ name }: { name: string }) => name === "Winter Light");
  const { files } = await (await page.request.get(`/api/v1/titles/${title.id}`)).json();
  const downloads = await (await page.request.get(`/api/v1/downloads?file=${files[0].id}`)).json();
  return downloads.items.find(({ state }: { state: string }) => state === "asking").id;
}

const beside = (page: Page) => page.locator(".timing").first();

test("a text beside the video is moved and put back, but not one that was changed", async ({
  page,
  submon,
}) => {
  await submon.let("put an early text beside Winter Light");
  await makeExample(page, submon);
  await allowDownloads(page, "movie");
  await openWinterLight(page);
  const original = readFileSync(spanish(submon.files));
  await beside(page)
    .getByRole("button", { name: /^Watch/ })
    .click();
  await expectPlaying(page);
  await expect(button(page, "Correct the timing")).toHaveCount(0);
  await button(page, "1 s later").click();
  await button(page, "1 s later").click();
  await look(page, "51-watch-beside");
  await button(page, "Correct the timing").click();
  await expect(beside(page)).toContainText("You moved the text 2.0 seconds later.", { timeout: 60_000 });
  const [before, after] = [String(original), readFileSync(spanish(submon.files), "utf8")].map(startsIn);
  expect(after?.[0]).toBeCloseTo((before?.[0] ?? 0) + 2, 2);
  await beside(page).getByRole("button", { name: /^Undo/ }).click();
  await expect(beside(page)).toContainText("The original subtitle is back.", { timeout: 60_000 });
  expect(readFileSync(spanish(submon.files)).equals(original)).toBe(true);

  await beside(page)
    .getByRole("button", { name: /^Watch/ })
    .click();
  await button(page, "Later").click();
  await submon.let("put another text beside Winter Light");
  const changed = readFileSync(spanish(submon.files));
  await button(page, "Correct the timing").click();
  await expect(watch(page).getByText(/^This file was changed since you opened it/)).toBeVisible();
  expect(readFileSync(spanish(submon.files)).equals(changed)).toBe(true);
});

test("what happens elsewhere while the window is open", async ({ page, submon }) => {
  await makeExample(page, submon);
  await allowDownloads(page, "movie");
  await openWinterLight(page);
  await askAbout(page, "OTHER-DIALOGUE");
  await page.locator(".download").getByRole("button", { name: "Watch" }).click();
  await expectPlaying(page);

  await submon.let("restart SubMon");
  await button(page, "Another moment").click();
  await expectPlaying(page);
  await expect(button(page, "Save it anyway")).toBeVisible();

  const other = await page.context().newPage();
  await openWinterLight(other);
  await other.locator(".download").getByRole("button", { name: "Discard" }).click();
  await expect(other.getByText("You discarded it.")).toBeVisible();
  await other.close();
  await expect(watch(page).getByText(/^This was answered already/)).toBeVisible({ timeout: 20_000 });
  await expect(button(page, "Save it anyway")).toHaveCount(0);
  await submon.let("replace Winter Light");
  await watch(page).getByText("Middle", { exact: true }).click();
  await expect(watch(page).getByRole("alert")).toContainText("The video was changed or removed", {
    timeout: 60_000,
  });
  await scanFilms(page);
  await button(page, "Try again").click();
  await expectPlaying(page);
  await button(page, "Close").click();
  await expect(watch(page)).toHaveCount(0);
  expect(existsSync(spanish(submon.files))).toBe(false);
});
