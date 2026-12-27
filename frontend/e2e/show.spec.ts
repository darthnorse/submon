import type { Locator, Page } from "@playwright/test";
import {
  expect,
  expectAccessible,
  expectNoSidewaysScrolling,
  heading,
  makeExample,
  takeAway,
  test,
  untilIdle,
} from "./submon";

test.use({ options: { hasExample: true } });
test.setTimeout(120_000);

const season = (page: Page, name: string) => page.getByRole("button", { name, exact: true });
/** The row of an episode: of the season that is open, or of the first one. */
const episode = (page: Page, number: number) =>
  page
    .getByRole("row")
    .filter({ has: page.getByRole("button", { name: `Episode ${number}`, exact: true }) })
    .first();
const tags = (row: Locator) => row.getByRole("img").evaluateAll((all) => all.map((tag) => tag.ariaLabel));

async function openShow(page: Page) {
  await page.goto("/library?kind=series");
  await page.getByRole("link", { name: "Łódź" }).first().click();
  await expect(page.getByRole("table", { name: "Episodes" })).toBeVisible();
}

test("a show by season: order, what is missing, and what is open after a reload", async ({
  page,
  submon,
}) => {
  await makeExample(page, submon);
  await openShow(page);
  await expect(page.getByText("2015, 3 seasons and specials, 16 episodes")).toBeVisible();
  await expect(page.getByRole("heading", { level: 2 })).toHaveText([
    "Season 3",
    "Season 2",
    "Season 1",
    "Specials",
    "Other videos",
  ]);
  await expect(season(page, "Season 3")).toHaveAttribute("aria-expanded", "true");
  await expect(season(page, "Season 2")).toHaveAttribute("aria-expanded", "false");
  await expect(page.getByRole("row", { name: "Season 2" })).toContainText(
    "4 episodesMissing 4 Spanish, 4 Danish",
  );

  expect(await tags(episode(page, 1))).toEqual([
    "English: missing",
    "Spanish: missing",
    "Swedish: missing",
    "Danish: missing",
  ]);
  expect(await tags(episode(page, 2))).toEqual([
    "English: embedded",
    "Spanish: missing",
    "Swedish: external",
    "Danish: missing",
  ]);
  await expect(episode(page, 2)).toContainText("Two in one");
  // Jellyfin names a file with two episodes only once.
  await expect(episode(page, 3).getByRole("cell").first()).toHaveText("");
  expect(await tags(episode(page, 3))).toEqual(await tags(episode(page, 2)));
  expect(await tags(episode(page, 4))).toContain("Swedish: unknown");
  await expect(episode(page, 4).getByRole("cell").first()).toHaveText("");

  await season(page, "Season 3").click();
  await season(page, "Specials").click();
  await expect(season(page, "Specials")).toHaveAttribute("aria-expanded", "true");
  await episode(page, 2).click();
  const file = page.getByRole("region", { name: "Łódź S00E02.mkv" });
  await expect(file.getByRole("img", { name: /^Swedish: 40 lines/ })).toBeVisible();
  await page.reload();
  await expect(file).toBeVisible();
  await expect(season(page, "Season 3")).toHaveAttribute("aria-expanded", "false");
  await expect(page.getByRole("button", { name: /^Episode/ })).toHaveCount(2);
  await page.goBack();
  await expect(heading(page, "Library")).toBeVisible();
  await page.goForward();
  await expect(file).toBeVisible();

  await page.getByRole("button", { name: "Open all" }).click();
  await expect(page.getByRole("button", { name: /^Episode/ })).toHaveCount(15);
  await expect(page.getByRole("row").filter({ hasText: "Behind the scenes.mkv" })).toBeVisible();
  await page.getByRole("button", { name: "Close all" }).click();
  await expect(page.getByRole("button", { name: /^Episode/ })).toHaveCount(0);
});

test("a show by keyboard: seasons, tags and episodes", async ({ page, submon }) => {
  await makeExample(page, submon);
  await openShow(page);
  await season(page, "Season 3").focus();
  await page.keyboard.press("Tab");
  await expect(page.getByRole("button", { name: "Episode 1", exact: true })).toBeFocused();
  await page.keyboard.press("Tab");
  const tag = episode(page, 1).getByRole("img", { name: "English: missing" });
  await expect(tag).toBeFocused();
  const told = (place: Locator) => place.evaluate((each) => getComputedStyle(each, "::after").display);
  expect(await told(tag)).toBe("block");
  const other = episode(page, 1).getByRole("img", { name: "Danish: missing" });
  expect(await told(other)).toBe("none");
  await other.hover();
  expect(await told(other)).toBe("block");
  expect(await other.evaluate((each) => getComputedStyle(each, "::after").content)).toBe(
    '"Danish: missing. None was found."',
  );
  await page.getByRole("button", { name: "Episode 1", exact: true }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("region", { name: "Łódź S03E01.mkv" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Episode 1", exact: true })).toBeFocused();
  await expectAccessible(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await expectNoSidewaysScrolling(page);
});

test("a show whose folder is away says so on every row", async ({ page, submon }) => {
  await makeExample(page, submon);
  await takeAway(page, submon, "series");
  await openShow(page);
  await expect(page.getByRole("row", { name: "Season 2" })).toContainText("Folder not available");
  await expect(episode(page, 1)).toContainText("Folder not available");
  await expect(page.getByText("Not checked yet")).toHaveCount(0);
  await expect(page.getByText("Complete", { exact: true })).toHaveCount(0);
  await episode(page, 1).click();
  await expect(page.getByText("The folder of this video is not available now.")).toBeVisible();
});

test("each tab of the review has its example, and nothing is changed from there", async ({
  page,
  submon,
}) => {
  await makeExample(page, submon);
  await page.goto("/library");
  await page.getByRole("link", { name: /^To review \d/ }).click();
  await expect(heading(page, "To review")).toBeFocused();
  const list = page.getByRole("main").getByRole("listitem");
  const item = (name: string) => list.filter({ has: page.getByRole("heading", { name, exact: true }) });
  await expect(item("Black (1970).srt")).toContainText("more than one language");
  await expect(item("Black (1970).srt").getByRole("link")).toHaveText("Black (1970)");
  const tab = (name: string) => page.getByRole("link", { name }).click();

  await tab("Name and text disagree");
  await expect(item("Review (2020).sv.srt")).toContainText("The name says Swedish, but the text is English.");
  await tab("No matching video");
  await expect(item("Something else.sv.srt")).toContainText("its name is another");
  await tab("Suggested names");
  await expect(item("Review (2020).srt")).toContainText(
    "Name nowReview (2020).srtSuggestedReview (2020).es.srt",
  );
  await expect(page.getByRole("main").getByRole("button")).toHaveCount(0);
  await tab("Unknown videos");
  await expect(item("Not on the server.mkv")).toContainText("Living room does not know this video.");
  await page.reload();
  await expect(item("Not on the server.mkv")).toBeVisible();
  await tab("Videos not fully read");
  await expect(item("Partial (1998).mkv")).toContainText("Only a part of this video could be read.");
  await item("Broken (1999).mkv").getByRole("button", { name: "Read again" }).click();
  await untilIdle(page);
  await expect(item("Broken (1999).mkv")).toContainText("This video could not be read.");
  await expectAccessible(page);
});
