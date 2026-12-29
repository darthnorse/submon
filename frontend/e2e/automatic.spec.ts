import { readdirSync, readFileSync } from "node:fs";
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

test.use({ options: { hasExample: true, is_quick: true } });
test.setTimeout(300_000);

const SLOWLY = { timeout: 90_000 };
const BY_ITSELF = "Get subtitles for new videos by itself";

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

const folder = (submon: SubMon) => `${submon.files}/tv/Łódź/Season 1`;
const spanish = (submon: SubMon, episode: number) =>
  readdirSync(folder(submon)).filter((name) => name === `Łódź S01E0${episode}.es.srt`);
const isKnown = async (page: Page, episode: number) => {
  const found = await page.request.get(`/api/v1/activity?kind=added&q=S01E0${episode}`);
  return (await found.json()).total > 0;
};
const downloads = (page: Page) => page.goto("/activity?tab=downloads");
const list = (page: Page) => page.locator(".batches > li").first();

/** Each episode there is has English inside, and Spanish is wanted too. */
async function begin(page: Page, submon: SubMon) {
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

test("a new episode has its subtitle without a click, and what was there is left alone", async ({
  page,
  submon,
}) => {
  await begin(page, submon);
  await look(page, "90-automatic-libraries");
  await submon.let("add episode 5");
  await downloads(page);
  await expect(list(page)).toContainText("1 saved", SLOWLY);
  await expect(list(page)).toContainText("New videos in סדרות");
  expect(spanish(submon, 5)).toHaveLength(1);
  expect(spanish(submon, 1)).toHaveLength(0);
  await look(page, "91-automatic-list");
  await list(page)
    .getByRole("link", { name: /New videos in/ })
    .click();
  const item = page.getByRole("list", { name: "Subtitles" }).getByRole("listitem");
  await expect(item).toHaveCount(1);
  await expect(item).toContainText("season 1, episode 5");
  await look(page, "92-automatic-items");
  await page.goto("/activity?tab=history");
  const event = page.getByRole("listitem").filter({ hasText: "Subtitle downloaded and saved" });
  await event.getByRole("button").click();
  await expect(event).toContainText("SubMon");
  await expect(event).not.toContainText("You");
});

test("it goes on after a restart in the middle", async ({ page, submon }) => {
  await begin(page, submon);
  await submon.let("add episode 5");
  await expect.poll(() => isKnown(page, 5), { ...SLOWLY, intervals: [100] }).toBe(true);
  await submon.let("restart SubMon");
  expect(spanish(submon, 5)).toHaveLength(0);
  await expect.poll(() => spanish(submon, 5).length, SLOWLY).toBe(1);
  await downloads(page);
  await expect(list(page)).toContainText("1 saved");
});

test("the downloads that are kept for the owner are left, until the next day", async ({ page, submon }) => {
  await begin(page, submon);
  await submon.leaveTwoDownloads();
  await submon.let("add episode 5");
  await downloads(page);
  await expect(list(page)).toContainText("What is left for today is kept for you", SLOWLY);
  await look(page, "93-automatic-reserve");
  expect(spanish(submon, 5)).toHaveLength(0);
  await page.goto("/settings/providers");
  await expect(
    page.getByLabel("Keep for downloads by hand, on each site that says what is left"),
  ).toHaveValue("20");
  await look(page, "94-automatic-provider");
  await submon.let("begin a new day");
  await downloads(page);
  await expect(list(page)).toContainText("1 saved", SLOWLY);
});

test("a server and a disk that are away only make it wait", async ({ page, submon }) => {
  await begin(page, submon);
  await submon.let("switch Jellyfin off");
  await submon.let("add episode 5");
  await page.waitForTimeout(12_000);
  expect(await isKnown(page, 5)).toBe(false);
  await submon.let("switch Jellyfin on");
  await expect.poll(() => spanish(submon, 5).length, SLOWLY).toBe(1);

  await submon.let("add episode 6");
  await expect.poll(() => isKnown(page, 6), { ...SLOWLY, intervals: [100] }).toBe(true);
  await submon.let("take the shows away");
  await page.waitForTimeout(12_000);
  await submon.let("bring the shows back");
  expect(spanish(submon, 6)).toHaveLength(0);
  await expect.poll(() => spanish(submon, 6).length, SLOWLY).toBe(1);
  await downloads(page);
  await expect(list(page)).toContainText("2 saved");
  await expect(list(page)).not.toContainText("not saved");
});

test("when there is none yet it says when it tries again, and gets a later one", async ({ page, submon }) => {
  await submon.let("have no subtitles");
  await begin(page, submon);
  await submon.let("add episode 5");
  await downloads(page);
  await expect(list(page)).toContainText("1 not found yet", SLOWLY);
  await list(page)
    .getByRole("link", { name: /New videos in/ })
    .click();
  await page.getByRole("link", { name: /^Not found yet 1/ }).click();
  const item = page.getByRole("list", { name: "Subtitles" }).getByRole("listitem");
  await expect(item).toContainText("The subtitle sites have none for this video yet.");
  await expect(item).toContainText(/Tries again (today at \d\d:\d\d|soon)\./);
  await look(page, "95-automatic-later");
  await submon.let("have subtitles");
  await downloads(page);
  await expect(list(page)).toContainText("1 saved", SLOWLY);
  expect(spanish(submon, 5)).toHaveLength(1);
});

test("a subtitle with a wrong timing beside a new video is put right, and can be put back", async ({
  page,
  submon,
}) => {
  await begin(page, submon);
  await submon.let("add an early one");
  const path = `${folder(submon)}/Łódź S01E07.es.srt`;
  const early = readFileSync(path, "utf8");
  await expect.poll(() => readFileSync(path, "utf8") === early, SLOWLY).toBe(false);
  const corrected = readFileSync(path, "utf8");
  await page.goto("/activity?tab=history");
  const event = page.getByRole("listitem").filter({ hasText: "Timing of a subtitle corrected" });
  await event.getByRole("button").click();
  await expect(event).toContainText("SubMon");
  await look(page, "96-automatic-corrected");
  await event.getByRole("link").first().click();
  await page.getByRole("button", { name: /^Undo the correction/ }).click();
  await expect.poll(() => readFileSync(path, "utf8") === early).toBe(true);
  // It must not be done again.
  await page.waitForTimeout(12_000);
  expect(readFileSync(path, "utf8")).toBe(early);
  expect(corrected).not.toBe(early);
});

test("very many new videos wait for a yes", async ({ page, submon }) => {
  await submon.let("ask about each new video");
  await begin(page, submon);
  await submon.let("add episode 5");
  await expect(async () => {
    await page.goto("/overview");
    await expect(page.getByText(/^1 new video in סדרות\. Get their/)).toBeVisible({ timeout: 2_000 });
  }).toPass(SLOWLY);
  await look(page, "97-automatic-question");
  await downloads(page);
  await expect(page.getByRole("link", { name: /^Downloads 1/ })).toBeVisible();
  await look(page, "98-automatic-question-activity");
  await page.waitForTimeout(10_000);
  expect(spanish(submon, 5)).toHaveLength(0);
  await page.getByRole("button", { name: /^Get subtitles in/ }).click();
  await expect(page.getByText(/^SubMon gets the subtitles for the new videos in/)).toBeFocused();
  await expect.poll(() => spanish(submon, 5).length, SLOWLY).toBe(1);
});
