import { appendFileSync, copyFileSync, rmSync } from "node:fs";
import type { Page } from "@playwright/test";
import {
  connect,
  expect,
  expectFilled,
  expectNoSidewaysScrolling,
  heading,
  makeExample,
  send,
  setPassword,
  takeAway,
  test,
  untilIdle,
  want,
} from "./submon";

test.setTimeout(240_000);

const region = (page: Page, name: string) => page.getByRole("region", { name, exact: true });
const looks = (page: Page) => page.getByRole("complementary", { name: "Needs a look" });
const events = (page: Page) => page.getByRole("main").locator("li.event");

async function scanFilms(page: Page) {
  const { items } = await (await page.request.get("/api/v1/roots")).json();
  await send(page, "POST", "/scans", {
    root_id: items.find(({ kind }: { kind: string }) => kind === "movie").id,
  });
  await untilIdle(page);
}

test.describe("with the example library", () => {
  test.use({ options: { hasExample: true } });

  /** Every number of the bars, and the list behind its link. */
  async function expectListsAsLongAsTheirNumbers(page: Page) {
    const links = await region(page, "Coverage by language")
      .getByRole("link")
      .evaluateAll((all) =>
        all.map((link) => [link.ariaLabel ?? "", link.getAttribute("href") ?? ""] as const),
      );
    expect(links.length).toBeGreaterThan(8);
    for (const [name, address] of links) {
      const number = Number(name.split(": ")[1]?.split(" ")[0]?.replaceAll(",", ""));
      await page.goto(address);
      const total = page.locator(".total");
      const videos = name.includes(", movies: ")
        ? new RegExp(`^${number} titles?(?!\\d)`)
        : new RegExp(`with ${number} episodes?(?!\\d)`);
      await expect(total, name).toHaveText(videos);
    }
    return links.length;
  }

  test("each segment opens a list with as many videos as it says", async ({ page, submon }) => {
    await makeExample(page, submon);
    const [family] = (await (await page.request.get("/api/v1/profiles")).json()).items;
    const other = await send(page, "POST", "/profiles", {
      ...family,
      name: "Two",
      rules: family.rules.slice(0, 2),
    });
    const [title] = (await (await page.request.get("/api/v1/titles?kind=movie&q=glass")).json()).items;
    await send(page, "PATCH", `/titles/${title.id}`, { profile_id: other.id });
    await untilIdle(page);
    await page.goto("/");
    await expect(heading(page, "Overview")).toBeVisible();
    await expect(region(page, "Coverage by language").getByRole("link").first()).toBeVisible();
    await expectListsAsLongAsTheirNumbers(page);
    await page.goto(`/overview?kind=movie`);
    await page.getByLabel("Profile").selectOption(family.name);
    await expect(page).toHaveURL(/kind=movie&profile=1$/);
    await expect(page.getByText("Series", { exact: true })).toHaveCount(1);
    await expect(page.locator(".stack a").first()).toHaveAttribute("href", /profile=1/);
    await expectListsAsLongAsTheirNumbers(page);
  });

  test("eight languages in several scripts can be read, also on a phone", async ({ page, submon }) => {
    await makeExample(page, submon, ["en", "es", "sv", "da", "ar", "pt", "zh", "he"]);
    await untilIdle(page);
    await submon.writeThirtyDays();
    for (const width of [1440, 360]) {
      await page.setViewportSize({ width, height: 800 });
      await page.goto("/overview");
      const names = region(page, "Coverage by language").getByRole("heading", { level: 3 });
      await expect(names).toHaveCount(8);
      await expect(names.nth(4)).toContainText("Arabic");
      const slider = page.getByRole("slider", { name: "Coverage on a day" });
      await expect(slider).toHaveAttribute("aria-valuetext", /English \d+%, Spanish \d+%.*Hebrew \d+%$/);
      // No name lies on another one.
      const boxes = await page
        .locator(".in-row > bdi")
        .evaluateAll((all) =>
          all.map((each) => each.getBoundingClientRect()).map(({ top, bottom }) => [top, bottom]),
        );
      expect(boxes).toHaveLength(8);
      for (const [at, [top = 0]] of boxes.entries())
        expect(top).toBeGreaterThanOrEqual(boxes[at - 1]?.[1] ?? Number.NEGATIVE_INFINITY);
      await expectNoSidewaysScrolling(page);
    }
  });

  test("the chart by mouse and by keyboard", async ({ page, submon }) => {
    await makeExample(page, submon, ["en", "es", "sv"]);
    await page.goto("/overview");
    await expect(page.getByText("Starts tomorrow.")).toBeVisible({ timeout: 20_000 });
    await expect(page.getByRole("slider")).toHaveCount(0);
    await submon.writeThirtyDays();
    await page.reload();
    const slider = page.getByRole("slider", { name: "Coverage on a day" });
    const box = await slider.boundingBox();
    if (!box) throw new Error("no chart");
    await page.mouse.move(box.x + box.width * 0.4, box.y + 60);
    await expect(page.locator(".told")).toContainText(/\d+% English\s*\d+% Spanish\s*\d+% Swedish/);
    await page.mouse.move(box.x, box.y - 200);
    await expect(page.locator(".told")).toHaveCount(0);
    await slider.focus();
    const today = await slider.getAttribute("aria-valuetext");
    await page.keyboard.press("ArrowLeft");
    await expect(slider).not.toHaveAttribute("aria-valuetext", today ?? "");
    for (let step = 0; step < 10; step += 1) await page.keyboard.press("ArrowLeft");
    await expect(slider).toHaveAttribute("aria-valuetext", /English not recorded/);
    await page.getByText("As a table").click();
    await expect(region(page, "Coverage by day").getByRole("row")).toHaveCount(31);
    await page.getByLabel("Period").selectOption("7 days");
    await expect(region(page, "Coverage by day").getByRole("row")).toHaveCount(8);
    await expect(page).toHaveURL(/days=7$/);
  });

  test("a folder that is away is named, and its titles stay", async ({ page, submon }) => {
    await makeExample(page, submon);
    await takeAway(page, submon);
    await page.goto("/overview");
    await expect(page.getByText(/^Not counted: \d+ videos in a folder that is not available/)).toBeVisible();
    await expect(page.getByText("Nothing is recorded while a folder is not available.")).toBeVisible();
    await looks(page).getByRole("link", { name: "Films is not available" }).click();
    await expect(page.getByRole("region", { name: "Films" })).toContainText("stays as it was");
    await page.goto("/library");
    await expect(page.locator(".total").getByText("46 titles")).toBeVisible();
  });

  test("what happened to a file is in the history, with its reason", async ({ page, submon }) => {
    await makeExample(page, submon);
    const films = `${submon.files}/films`;
    appendFileSync(`${films}/Die Hard (1988)/Die Hard (1988).mkv`, "more");
    copyFileSync(
      `${films}/Die Hard (1988)/Die Hard (1988).sv.srt`,
      `${films}/Amélie (2001)/Amélie (2001).sv.srt`,
    );
    rmSync(`${films}/Bashir (2008)/Bashir (2008).sv.srt`);
    await scanFilms(page);
    await want(page, ["en", "sv"]);
    await untilIdle(page);

    await page.goto("/overview");
    await expect(region(page, "Recent")).toContainText("Profile changed");
    await looks(page).getByRole("link", { name: "1 replaced video in the last 7 days" }).click();
    await expect(events(page)).toHaveCount(1);
    await events(page).getByRole("button").click();
    await expect(events(page)).toContainText(/Die Hard \(1988\)[\d:]+The video was replaced/);
    await expect(events(page)).toContainText(
      "The file has the same name as before, but another size or time.",
    );
    await expect(events(page)).toContainText("SubMon, in a scan that you started");
    await page.reload();
    await expect(events(page)).toHaveCount(1);
    await expect(page.getByLabel("What")).toHaveValue("replaced");
    await expect(page.getByLabel("About")).toHaveValue("video");
    await expect(page.getByLabel("From")).toHaveValue(/^\d{4}-\d\d-\d\d$/);

    await page.goto("/activity?tab=history&type=subtitle");
    const gone = events(page).filter({ hasText: "The subtitle is gone" });
    await gone.getByRole("button").click();
    await expect(gone).toContainText("A scan of the folder no longer found it.");
    const added = events(page).filter({ hasText: "New subtitle" });
    await added.getByRole("button").click();
    await expect(added).toContainText("Amélie (2001)/Amélie (2001).sv.srt");
    await expect(added).toContainText("A scan found it for the first time.");
    await page.getByLabel("About").selectOption("Profiles");
    const changed = events(page).filter({ hasText: "Profile changed" }).first();
    await changed.getByRole("button").click();
    await expect(changed).toContainText(/Removed\W*Spanish\W+Danish/);
    await expect(changed).toContainText("WhoYou");

    await page.goto("/library?q=amelie");
    await page.getByRole("link", { name: "Amélie" }).first().click();
    const history = region(page, "History");
    await expect(history.locator("li.event").first()).toContainText("New subtitle");
    await expect(history).not.toContainText("replaced");
    const [{ id }] = (await (await page.request.get("/api/v1/titles?kind=movie&q=amelie")).json()).items;
    await page.goto(`/activity?tab=history&title=${id}`);
    await expect(page.getByText("Only of Amélie.")).toBeVisible();
    await expect(events(page).filter({ hasNotText: "Amélie" })).toHaveCount(0);
    await page.getByRole("link", { name: "Show all titles" }).click();
    await expect(events(page).filter({ hasText: "Die Hard" }).first()).toBeVisible();
  });

  test("100,000 events stay fast", { tag: ["@release", "@speed"] }, async ({ page, submon }) => {
    await makeExample(page, submon);
    await submon.writeManyEvents();
    const took: [number, string][] = [];
    page.on("requestfinished", (request) => {
      if (request.url().includes("/api/v1/activity"))
        took.push([Math.round(request.timing().responseEnd), new URL(request.url()).search]);
    });
    await page.goto("/activity?tab=history");
    const total = page.locator(".total");
    await expect(total).toContainText(/10\d,\d{3} entries/);
    for (const query of ["kind=gone", "type=subtitle", "from=2026-01-01&to=2027-12-31", "title=1"]) {
      await page.goto(`/activity?tab=history&${query}`);
      await expect(events(page).first()).toBeVisible();
    }
    await page.goto("/activity?tab=history");
    await expect(events(page).first()).toBeVisible();
    for (const part of [0.5, 0.9, 1]) {
      await page.evaluate((to) => scrollTo(0, to * document.documentElement.scrollHeight), part);
      await expectFilled(page);
    }
    await expect(events(page).last()).toHaveAttribute("aria-posinset", /^10\d{4}$/);
    await page.getByRole("searchbox", { name: "Find" }).fill("die hard");
    await expect(total).toContainText(/^\d,\d{3} entries/);
    await page.goto("/library/1");
    await expect(region(page, "History").locator("li.event")).toHaveCount(5);
    const slowest = took.sort(([a], [b]) => b - a)[0];
    console.log(`The slowest of ${took.length} requests for events: ${slowest?.[0]} ms, ${slowest?.[1]}`);
    expect(slowest?.[0]).toBeLessThan(1_000);
  });

  test("reading is paused and goes on", async ({ page, submon }) => {
    await makeExample(page, submon);
    await send(page, "PATCH", "/settings", { paused: true });
    const films = `${submon.files}/films`;
    appendFileSync(`${films}/Die Hard (1988)/Die Hard (1988).mkv`, "more");
    await page.goto("/overview");
    const working = region(page, "Working now");
    await expect(working).toContainText("SubMon is paused.");
    await page.getByRole("button", { name: "Scan now" }).click();
    await expect(working).toContainText("1 video to read", { timeout: 20_000 });
    await working.getByRole("button", { name: "Resume reading" }).click();
    await expect(working).toContainText("Nothing to do right now.", { timeout: 20_000 });
    await page.getByRole("link", { name: "Activity" }).click();
    const first = page.locator(".scans > li").filter({ hasText: "Films" }).first();
    await expect(first).toContainText("Started by you");
    await expect(first).toContainText("1 file replaced");
  });
});

test.describe("with many folders", () => {
  test.use({ options: { films: 6_000 } });

  test("during the first scan the numbers are not complete, and it can be stopped", async ({
    page,
    submon,
  }) => {
    await setPassword(page);
    await connect(page, submon);
    await want(page, ["en"]);
    await page.getByRole("button", { name: "Add 2 folders" }).click();
    await expect(page.getByRole("button", { name: "Continue" })).toBeVisible({ timeout: 30_000 });
    await page.goto("/overview");
    await expect(page.getByText("These numbers are not complete yet.")).toBeVisible();
    const working = region(page, "Working now");
    await expect(working).toContainText(/Scanning Films[\d,]+ files so far/, { timeout: 20_000 });
    await working
      .getByRole("listitem")
      .filter({ hasText: "Films" })
      .getByRole("button", { name: "Stop" })
      .click();
    await expect(working).toContainText("The scan of Films was stopped. What it found until then stays.");
    await page.goto("/activity");
    await expect(page.locator(".scans > li").filter({ hasText: "Films" })).toContainText("Stopped");
  });
});
