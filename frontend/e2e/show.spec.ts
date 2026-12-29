import type { Locator, Page } from "@playwright/test";
import {
  expect,
  expectAccessible,
  expectNoSidewaysScrolling,
  heading,
  makeExample,
  makeLongSeason,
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
  await expect(page.getByText("2015, 3 seasons and specials, 15 episodes and 1 other video")).toBeVisible();
  await expect(page.getByRole("heading", { level: 2 })).toHaveText([
    "Season 3",
    "Season 2",
    "Season 1",
    "Specials",
    "Other videos",
    "History",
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
  await expect(file.getByRole("img", { name: /^Swedish: 120 lines/ })).toBeVisible();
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
  await expect(page.getByRole("button", { name: "Get missing subtitles of Season 3" })).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(page.getByRole("button", { name: "Episode 1", exact: true })).toBeFocused();
  await page.keyboard.press("ArrowRight");
  const tag = episode(page, 1).getByRole("img", { name: "English: missing" });
  await expect(tag).toBeFocused();
  const told = (place: Locator) => place.evaluate((each) => getComputedStyle(each, "::after").display);
  expect(await told(tag)).toBe("block");
  const other = episode(page, 1).getByRole("img", { name: "Danish: missing" });
  expect(await told(other)).toBe("none");
  await other.hover();
  expect(await told(other)).toBe("block");
  expect(await other.evaluate((each) => getComputedStyle(each, "::after").content)).toBe(
    '"Danish: missing. There is none."',
  );
  await page.keyboard.press("ArrowDown");
  await expect(episode(page, 2).getByRole("img", { name: "English: embedded" })).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(season(page, "Season 2")).toBeFocused();
  await page.keyboard.press("Shift+Tab");
  await expect(episode(page, 2).getByRole("img", { name: "English: embedded" })).toBeFocused();
  await page.keyboard.press("Home");
  await expect(tag).toBeFocused();
  await page.keyboard.press("ArrowLeft");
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
  await page.goto("/overview");
  await page.getByRole("link", { name: "Everything to review" }).click();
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
  await expect(page.getByRole("status").filter({ hasText: "Broken (1999).mkv: SubMon" })).toBeVisible();
  await expect(item("Broken (1999).mkv")).toContainText("This video could not be read.");
  await expectAccessible(page);
});

/** The first episode in the window, and how far from its top. */
const atTop = (page: Page) =>
  page.evaluate(() => {
    for (const row of document.querySelectorAll("tr.episode")) {
      const { top, bottom } = row.getBoundingClientRect();
      if (bottom > 0) return [row.querySelector("button")?.ariaLabel, Math.round(top)];
    }
  });
const isDrawn = (page: Page) =>
  expect(page.getByRole("table", { name: "Episodes" })).toHaveAttribute("aria-busy", "false");

test("a season of 800 episodes opens at once, and keeps its place", async ({ page, submon }) => {
  await makeExample(page, submon);
  await makeLongSeason(page, 800);
  await page.goto("/library/1?open=none");
  await expect(season(page, "Season 1")).toBeVisible();
  const took = await season(page, "Season 1").evaluate((button: HTMLElement) => {
    const start = performance.now();
    button.click();
    return new Promise<number>((resolve) => {
      const look = () => {
        const isThere = document.querySelector("tr.episode");
        requestAnimationFrame(isThere ? () => setTimeout(() => resolve(performance.now() - start)) : look);
      };
      look();
    });
  });
  expect(took).toBeLessThan(1_000);
  await isDrawn(page);
  await expect(page.locator("tr.episode")).toHaveCount(800);

  await season(page, "Season 1").focus();
  await page.keyboard.press("Tab");
  await page.keyboard.press("End");
  await expect(season(page, "Episode 800")).toBeFocused();
  await expect(season(page, "Episode 800")).toBeInViewport();
  await expect(page.locator("tr.episode :is(button, .tag)[tabindex='0']")).toHaveCount(1);

  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 844 });
    await season(page, "Episode 500").evaluate((button) => button.scrollIntoView());
    const before = await atTop(page);
    await page.reload();
    await isDrawn(page);
    await expect.poll(() => atTop(page)).toEqual(before);
  }
});

test("a reload comes back to the same episode below another long season", async ({ page, submon }) => {
  await makeExample(page, submon);
  await makeLongSeason(page, 500, 2);
  const row = page.locator('tr.episode[data-key="300"]');
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 844 });
    await page.goto("/library/1?open=2,1");
    await isDrawn(page);
    await row.evaluate((element) => element.scrollIntoView());
    const top = () => row.evaluate((element) => Math.round(element.getBoundingClientRect().top));
    const before = await top();
    await page.reload();
    await isDrawn(page);
    // The browser scrolls by whole pixels, and rows end between them.
    await expect.poll(async () => Math.abs((await top()) - before)).toBeLessThanOrEqual(1);

    await page.goto("/library/1?open=2,1&episodes=300#300");
    await isDrawn(page);
    await expect(row.getByRole("button", { name: "Episode 300", exact: true })).toBeFocused();
    await expect(row).toBeInViewport();
  }
  // Who scrolls on from there while the rows above are still to come is left alone. They wait for that here.
  await page.addInitScript(() => {
    const frame = requestAnimationFrame.bind(window);
    const held: FrameRequestCallback[] = [];
    window.requestAnimationFrame = (draw) => {
      held.push(draw);
      return -1;
    };
    const scrollOn = () => {
      const top = document.querySelector('tr.episode[data-key="300"]')?.getBoundingClientRect().top ?? -1;
      if (top < 0 || top > innerHeight) return frame(scrollOn);
      dispatchEvent(new WheelEvent("wheel"));
      scrollTo(0, 0);
      window.requestAnimationFrame = frame;
      return held.map(frame);
    };
    frame(scrollOn);
  });
  await page.reload();
  await isDrawn(page);
  expect(await page.evaluate(() => scrollY)).toBe(0);
});

test("a reload at the top stays there, also after a link to an episode", async ({ page, submon }) => {
  await makeExample(page, submon);
  await makeLongSeason(page, 300);
  await page.goto("/library/1?open=1&episodes=200#200");
  await expect(season(page, "Episode 200")).toBeInViewport();
  await isDrawn(page);
  await page.evaluate(() => scrollTo(0, 0));
  await page.reload();
  await isDrawn(page);
  await expect(page.getByRole("heading", { level: 1 })).toBeInViewport();
  expect(await page.evaluate(() => scrollY)).toBe(0);
});

test("the review leads to the episode itself, also in a season of 800", async ({ page, submon }) => {
  await makeExample(page, submon);
  await makeLongSeason(page, 800);
  await page.route("**/api/v1/review?*", (route) => {
    const place = { title_id: 1, kind: "series", name: "Long", year: 2001, season: 1, episode: 700 };
    const item = {
      ...{ id: 1, type: "subtitle", root_id: 1, root_path: "/media/tv", path: "Long/Long S01E700.srt" },
      ...{ places: [{ ...place, episode_name: null, episode_id: 700 }], form: "full", reason: "mixed" },
    };
    const counts = { language: 1, disagree: 0, unmatched: 0, names: 0, unknown_videos: 0 };
    const json = { items: [item], total: 1, skip: 0, counts: { ...counts, unreadable_videos: 0 } };
    return route.fulfill({ json });
  });
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 844 });
    await page.goto("/review");
    await page.getByRole("link", { name: "Long (2001)" }).click();
    await expect(season(page, "Episode 700")).toBeFocused();
    await expect(page.getByRole("region", { name: "Long S01E700.mkv" })).toBeInViewport();
    await isDrawn(page);
    await expect(season(page, "Episode 700")).toBeFocused();
    const [name, top] = (await atTop(page)) ?? [];
    expect([name === "Episode 700" || name === "Episode 699", Number(top) < 100]).toEqual([true, true]);
  }
});
