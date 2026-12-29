import { readdirSync, readFileSync, rmSync, utimesSync } from "node:fs";
import type { Page } from "@playwright/test";
import {
  allowDownloads,
  expect,
  expectAccessible,
  expectNoSidewaysScrolling,
  heading,
  makeExample,
  PICTURES,
  photograph,
  send,
  test,
  untilIdle,
} from "./submon";

test.use({ options: { hasExample: true } });
test.setTimeout(300_000);

const FILM = "Winter Light (1980)";

async function look(page: Page, name: string, widths = [1440, 390, 320]) {
  for (const width of widths) {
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

/** Where the list has room for the inspector. */
const BESIDE = [1440, 1100];
const spanish = (page: Page) => page.getByRole("button", { name: "Search for Spanish" });
const result = (page: Page, group: string) => page.locator(".results li").filter({ hasText: group });
async function get(page: Page, group: string) {
  await expect(page.locator(".results").first()).toBeVisible();
  if ((await result(page, group).count()) === 0)
    await page.getByRole("button", { name: /^Show all/ }).click();
  await result(page, group).getByRole("button", { name: "Get" }).click();
}
const files = (folder: string, name: string) => readdirSync(`${folder}/films/${name}`);

async function open(page: Page, name = "Winter Light") {
  const found = await page.request.get(`/api/v1/titles?kind=movie&q=${encodeURIComponent(name)}`);
  const { items } = await found.json();
  await page.goto(`/library/${items.find((each: { name: string }) => each.name === name).id}`);
}

test("a subtitle that only the media server has is checked and counts", async ({ page, submon }) => {
  await makeExample(page, submon);
  await open(page);
  const lanes = page.getByRole("list", { name: "Subtitles along the running time" });
  await expect(lanes.getByText("There is none.").first()).toBeVisible();
  await submon.keepSubtitleInJellyfin();
  const { items: roots } = await (await page.request.get("/api/v1/roots")).json();
  await send(page, "POST", "/scans", { root_id: roots[0].id });
  await expect(async () => {
    await page.reload();
    await expect(lanes.getByText("In Jellyfin only")).toBeVisible({ timeout: 2_000 });
  }).toPass({ timeout: 120_000 });
  await expect(page.getByText("Its language and timing are right.")).toBeVisible();
  await look(page, "20-only-on-the-server");
  expect(files(submon.files, FILM).filter((name) => name.endsWith(".srt"))).toEqual([]);
});

/** Of the languages in which nothing is said of a region, as most of what is there. */
test("a Spanish subtitle without a region is found, saved without a question, and undone", async ({
  page,
  submon,
}) => {
  await makeExample(page, submon);
  await open(page);
  await expect(page.getByText("SubMon can search subtitle sites")).toBeVisible();
  await expect(spanish(page)).toHaveCount(0);
  await look(page, "01-no-account");
  await page.getByRole("link", { name: "Turn one on" }).click();
  await expect(heading(page, "Subtitle providers")).toBeFocused();
  await look(page, "02-provider");
  await page.getByRole("button", { name: "Turn on OpenSubtitles.com" }).click();
  await expect(page.getByLabel("User name")).toBeFocused();
  await page.getByLabel("User name").fill("pat-example");
  await page.getByLabel("Password").fill("wrong");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("alert")).toContainText("refused the user name");
  await page.getByLabel("Password").fill("r1ght");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByText("The account works, and is stored.")).toBeFocused();
  await look(page, "03-provider-stored");

  await open(page);
  await expect(page.getByText("SubMon may not save subtitles in this library folder yet.")).toBeVisible();
  await page.getByRole("link", { name: "Allow it" }).click();
  await page.locator(".root").first().getByRole("checkbox", { name: "SubMon may save" }).check();
  await expect(page.getByText("One moment…")).toHaveCount(0);

  await open(page);
  await expect(spanish(page)).toBeVisible();
  await look(page, "04-search");
  await spanish(page).click();
  await expect(page.getByText("17 subtitles found.")).toBeVisible();
  await look(page, "05-found");
  const listed = page.locator(".results li");
  await expect(listed.first()).toContainText("MADE-FOR-THIS-FILE");
  await expect(listed.first()).toContainText("made for this file");
  await expect(listed.first()).toContainText("OpenSubtitles.com, trusted uploader, downloaded 14,200 times");
  await expect(listed.nth(1)).toContainText("same file name as yours");
  await expect(result(page, FILM)).not.toContainText("region");
  await get(page, FILM);
  const saved = page.getByText(/^Saved today at \d\d:\d\d as/);
  await expect(saved).toBeVisible({ timeout: 60_000 });
  await expect(saved).toContainText(`${FILM}.es.srt`);
  await expect(
    page.getByText("Timing checked: it matches the subtitles built into the video."),
  ).toBeVisible();
  expect(files(submon.files, FILM)).toContain(`${FILM}.es.srt`);
  const row = page.getByRole("listitem").filter({ hasText: "Spanish" }).first();
  await expect(row).toContainText("External");
  await expect(spanish(page)).toHaveCount(0);
  await look(page, "06-saved");

  await page.reload();
  await expect(saved).toBeVisible();
  await page.getByRole("button", { name: "Undo" }).click();
  await expect(page.getByText(/^Undone\./)).toBeFocused();
  expect(files(submon.files, FILM)).not.toContain(`${FILM}.es.srt`);
  await expect(spanish(page)).toBeVisible();
  await look(page, "07-undone");
});

const said = (page: Page) => page.locator(".download");
const discard = (page: Page) => said(page).getByRole("button", { name: "Discard" }).click();

test("each question is asked in words, and nothing is saved without an answer", async ({ page, submon }) => {
  await makeExample(page, submon);
  await allowDownloads(page, "movie");
  await open(page);
  await spanish(page).click();

  await get(page, "OTHER-DIALOGUE");
  await expect(said(page)).toContainText(
    "could not confirm that the timing matches the speech in the video",
    {
      timeout: 60_000,
    },
  );
  await look(page, "10-question-timing");
  await discard(page);
  await expect(said(page)).toContainText("You discarded it.");
  expect(files(submon.files, FILM).filter((name) => name.endsWith(".srt"))).toEqual([]);

  await get(page, "LIKELY-CORRECTION");
  await expect(said(page)).toContainText("likely, but not certain: it moves the text 3.0 seconds later", {
    timeout: 60_000,
  });
  await look(page, "16-question-suggestion");
  await said(page).getByRole("button", { name: "Save with this correction" }).click();
  await expect(said(page)).toContainText("Timing corrected as you chose: moved 3.0 seconds later.", {
    timeout: 60_000,
  });
  await said(page).getByRole("button", { name: "Undo" }).click();
  await expect(said(page)).toContainText("Undone.");
  await expect(spanish(page)).toBeVisible({ timeout: 20_000 });
  await spanish(page).click();

  await get(page, "TWO-LANGUAGES");
  await expect(said(page)).toContainText("The text is in more than one language", { timeout: 60_000 });
  await look(page, "11-question-mixed");
  await discard(page);
  await expect(said(page)).toContainText("You discarded it.");

  await get(page, "OTHER-LANGUAGE");
  await expect(said(page)).toContainText(/The text looks like .English., not .Spanish./, { timeout: 60_000 });
  await look(page, "14-question-language");
  await said(page).getByRole("button", { name: "Save it anyway" }).click();
  await expect(said(page)).toContainText(`${FILM}.es.srt`, { timeout: 60_000 });
  // The library does not count it, so that all that is lacked can still be searched for.
  await expect(said(page)).toContainText(/The text looks like .English., not .Spanish./);
  for (const language of ["Spanish", "Swedish", "Danish"])
    await expect(page.getByRole("button", { name: `Search for ${language}` })).toBeVisible({
      timeout: 20_000,
    });
  await look(page, "15-saved-anyway");
});

test("each way to fail says what to do", async ({ page, submon }) => {
  await makeExample(page, submon);
  await allowDownloads(page, "movie");
  await open(page);
  await spanish(page).click();
  for (const [group, words] of [
    ["WEB-PAGE", "sent a web page"],
    ["EMPTY", "This file is empty."],
    ["DOES-NOT-ANSWER", "OpenSubtitles.com did not answer properly."],
  ] as const) {
    await get(page, group);
    await expect(said(page)).toContainText(words, { timeout: 60_000 });
  }
  await look(page, "12-failed");

  await get(page, "USES-UP-THE-ALLOWANCE");
  await expect(said(page)).toContainText("Try again today at", { timeout: 60_000 });
  await get(page, FILM);
  await expect(said(page)).toContainText("goes on by itself today at", { timeout: 60_000 });
  await look(page, "13-waits");
  await discard(page);
  await expect(said(page)).toContainText("You discarded it.");
});

test("a subtitle that comes too early is moved, and the history tells it", async ({ page, submon }) => {
  await makeExample(page, submon);
  await allowDownloads(page, "movie");
  await open(page);
  await spanish(page).click();
  await get(page, "3-SECONDS-EARLY");
  await expect(said(page)).toContainText(
    "Timing corrected: moved 3.0 seconds later to match the subtitles built into the video.",
    { timeout: 60_000 },
  );
  await expect(page.getByRole("listitem").filter({ hasText: "Spanish" }).first()).toContainText("External", {
    timeout: 20_000,
  });
  await page.goto("/activity?tab=history");
  await page
    .getByRole("button", { name: /Subtitle downloaded and saved/ })
    .first()
    .click();
  await expect(page.getByText("Timing corrected: moved 3.0 seconds later")).toBeVisible();
  await look(page, "20-history");
});

test("without a check of the timing, that is said and nothing is asked", async ({ page, submon }) => {
  await makeExample(page, submon);
  await allowDownloads(page, "movie");
  await send(page, "PATCH", "/settings", { timing_check: "never" });
  await open(page);
  await spanish(page).click();
  await get(page, "OTHER-DIALOGUE");
  await expect(said(page)).toContainText(`${FILM}.es.srt`, { timeout: 60_000 });
  await expect(said(page)).toContainText("Timing not checked when it was saved.");
  await expect(said(page)).not.toContainText("fits");
  await look(page, "21-not-checked");
  await page.goto("/settings/reading");
  await expect(page.getByLabel("Check the timing of downloads")).toHaveValue("never");
  await look(page, "22-setting");
});

const timing = (page: Page) => page.locator(".timing").first();

test("the timing of a subtitle that is there is checked, corrected and put back", async ({
  page,
  submon,
}) => {
  await makeExample(page, submon);
  await allowDownloads(page, "movie");
  await send(page, "PATCH", "/settings", { timing_check: "never" });
  await open(page);
  await spanish(page).click();
  await get(page, "3-SECONDS-EARLY");
  await expect(said(page)).toContainText("Timing not checked when it was saved.", { timeout: 60_000 });
  const path = `${submon.files}/films/${FILM}/${FILM}.es.srt`;
  const original = readFileSync(path);
  await expect(timing(page)).toBeVisible({ timeout: 20_000 });
  await look(page, "70-can-be-checked");
  await timing(page).getByRole("button", { name: "Check timing" }).click();
  await expect(timing(page)).toContainText("The text comes 3.0 seconds too early", { timeout: 60_000 });
  await expect(timing(page).getByRole("status")).toBeFocused();
  await look(page, "71-off");
  await page.reload();
  await timing(page).getByRole("button", { name: "Correct it" }).click();
  await expect(timing(page)).toContainText("the text was moved 3.0 seconds later. The original is kept.");
  expect(readFileSync(path).equals(original)).toBe(false);
  await expect(page.getByText(/bak/)).toHaveCount(0);
  await look(page, "72-corrected");
  await timing(page).getByRole("button", { name: "Check timing" }).click();
  await expect(timing(page)).toContainText("Timing checked: it matches the subtitles built into the video.", {
    timeout: 60_000,
  });
  await look(page, "73-fits-after-a-correction");
  await timing(page).getByRole("button", { name: "Undo" }).click();
  await expect(timing(page)).toContainText("The original subtitle is back.", { timeout: 20_000 });
  expect(readFileSync(path).equals(original)).toBe(true);
  await look(page, "74-put-back");
  await page.goto("/activity?tab=history");
  await page.getByRole("button", { name: /Timing of a subtitle corrected/ }).click();
  await expect(page.getByText("Timing corrected: moved 3.0 seconds later")).toBeVisible();
  await expect(page.getByText("Original subtitle put back")).toBeVisible();
  await look(page, "75-history");
});

test("a scan of one title sees that its video was replaced, and that a subtitle is gone", async ({
  page,
  submon,
}) => {
  await makeExample(page, submon);
  await allowDownloads(page, "movie");
  await send(page, "PATCH", "/settings", { timing_check: "never" });
  await open(page);
  await spanish(page).click();
  await get(page, "3-SECONDS-EARLY");
  await expect(said(page)).toContainText("Saved today", { timeout: 60_000 });
  const folder = `${submon.files}/films/${FILM}`;
  utimesSync(`${folder}/${FILM}.mkv`, new Date(), new Date());
  const scan = page.getByRole("button", { name: /^Scan now/ });
  await scan.click();
  await expect(page.getByText("Scanned. 1 file replaced.")).toBeVisible({ timeout: 60_000 });
  const older = page.getByText("The video was replaced after this subtitle came");
  await expect(older).toBeVisible({ timeout: 20_000 });
  await look(page, "76-older-than-the-video");
  await timing(page).getByRole("button", { name: "Check timing" }).click();
  await expect(timing(page)).toContainText("The text comes 3.0 seconds too early", { timeout: 60_000 });
  await expect(older).toHaveCount(0);
  // The check from before says nothing about a video that is replaced once more.
  utimesSync(`${folder}/${FILM}.mkv`, new Date(), new Date());
  await scan.click();
  await expect(older).toBeVisible({ timeout: 60_000 });
  rmSync(`${folder}/${FILM}.es.srt`);
  await scan.click();
  await expect(page.getByText("Scanned. 1 file gone.")).toBeVisible({ timeout: 60_000 });
  await expect(said(page)).toHaveCount(0);
  await expect(spanish(page)).toBeVisible({ timeout: 20_000 });
  await page.goto("/activity?tab=scans");
  await expect(page.getByRole("list", { name: "Scans" })).toContainText(FILM);
  await look(page, "77-scans-of-one-title");
});

test("the inspector checks the timing too, and a likely correction is said to be one", async ({
  page,
  submon,
}) => {
  await makeExample(page, submon);
  await allowDownloads(page, "movie");
  await send(page, "PATCH", "/settings", { timing_check: "never" });
  await open(page);
  await spanish(page).click();
  await get(page, "LIKELY-CORRECTION");
  await expect(said(page)).toContainText("Timing not checked when it was saved.", { timeout: 60_000 });
  await untilIdle(page);
  await page.goto("/library?q=winter");
  await page.getByRole("row", { name: /Winter Light 1980/ }).click();
  await timing(page).getByRole("button", { name: "Check timing" }).click();
  await expect(timing(page)).toContainText("likely, but not certain: it moves the text 3.0 seconds later", {
    timeout: 60_000,
  });
  await look(page, "76-inspector-likely", BESIDE);
  await timing(page).getByRole("button", { name: "Use this correction" }).click();
  await expect(timing(page)).toContainText("The original is kept.");
  await look(page, "77-inspector-corrected", BESIDE);
});

test("a profile that wants a region sets those without one apart", async ({ page, submon }) => {
  await makeExample(page, submon);
  await allowDownloads(page, "movie");
  const [profile] = (await (await page.request.get("/api/v1/profiles")).json()).items;
  const rules = [{ language: "es", choices: ["es-419"], required: true, unless_audio: false }];
  await send(page, "PUT", `/profiles/${profile.id}`, { ...profile, rules });
  await untilIdle(page);
  await open(page);
  await page.getByRole("button", { name: /^Search for/ }).click();
  await expect(page.getByRole("heading", { name: "Region not stated" })).toBeVisible();
  await expect(page.locator(".results").first()).toContainText("FROM-LATIN-AMERICA");
  await look(page, "30-regions");
  await get(page, FILM);
  await expect(said(page)).toContainText(`${FILM}.es.srt`, { timeout: 60_000 });
  await expect(page.locator(".lane-row").first()).toContainText("Missing");
  await look(page, "31-region-saved");
});

test("a movie is searched for from the list", async ({ page, submon }) => {
  await makeExample(page, submon);
  await allowDownloads(page, "movie");
  await page.goto("/library?q=winter");
  await page.getByRole("row", { name: /Winter Light 1980/ }).click();
  const inspector = page.getByRole("complementary", { name: "Selected title" });
  await inspector.getByRole("button", { name: "Search for Danish" }).click();
  await expect(inspector).toContainText(/has no .Danish. subtitle for this video/);
  await inspector.getByRole("button", { name: "Search for Swedish" }).click();
  await expect(inspector).toContainText("15 subtitles found.");
  await look(page, "40-inspector-found", BESIDE);
  await get(page, FILM);
  await expect(inspector).toContainText(`${FILM}.sv.srt`, { timeout: 60_000 });
  await expect(inspector.locator("dd").filter({ hasText: "External" })).toHaveCount(1, { timeout: 20_000 });
  await look(page, "41-inspector-saved", BESIDE);
});

test("an episode is searched for in its show", async ({ page, submon }) => {
  await makeExample(page, submon);
  await allowDownloads(page, "series");
  const { items } = await (await page.request.get("/api/v1/titles?kind=series")).json();
  await page.goto(`/library/${items[0].id}`);
  await page.getByRole("button", { name: "Episode 5", exact: true }).click();
  await spanish(page).click();
  await expect(page.getByText("17 subtitles found.")).toBeVisible();
  await look(page, "50-episode-found");
  await get(page, "Łódź S03E05");
  await expect(said(page)).toContainText("Łódź S03E05.es.srt", { timeout: 60_000 });
});

test.describe("without a key", () => {
  test.use({ options: { hasExample: true, has_app_key: false } });

  test("the settings say what is missing", async ({ page, submon }) => {
    await makeExample(page, submon);
    await open(page);
    await page.getByRole("link", { name: "Turn one on" }).click();
    await expect(page.getByText("SUBMON_OPENSUBTITLES_KEY")).toBeVisible();
    await look(page, "60-no-key");
  });
});
