import { mkdirSync, renameSync, writeFileSync } from "node:fs";
import type { Page } from "@playwright/test";
import {
  connect,
  expect,
  expectAccessible,
  expectNoSidewaysScrolling,
  heading,
  makeExample,
  makeHousehold,
  makeLibrary,
  PASSWORD,
  PICTURES,
  send,
  setPassword,
  takeAway,
  test,
  untilIdle,
  want,
} from "./submon";

const ANOTHER =
  "Another media server answers at this address. Enter its token, or change the address if yours has moved.";

/** One screen in every size and theme: no serious finding, and nothing beyond the edge. */
async function look(page: Page, name: string, widths = [1440, 390]) {
  await expect(page.locator("main h1")).toBeVisible();
  for (const width of widths) {
    await page.setViewportSize({ width, height: width === 390 ? 844 : 900 });
    for (const colorScheme of ["light", "dark"] as const) {
      await page.emulateMedia({ colorScheme });
      await expectAccessible(page);
      if (PICTURES) {
        await page.screenshot({ path: `${PICTURES}/${name}-${width}-${colorScheme}.png`, fullPage: true });
      }
    }
    await expectNoSidewaysScrolling(page);
    await page.evaluate(() => document.documentElement.style.setProperty("font-size", "200%"));
    if (PICTURES) await page.screenshot({ path: `${PICTURES}/${name}-${width}-large.png`, fullPage: true });
    await expectNoSidewaysScrolling(page);
    await page.evaluate(() => document.documentElement.style.removeProperty("font-size"));
  }
  await page.setViewportSize({ width: 1440, height: 900 });
}

test.setTimeout(240_000);

test("the screens of the setup", { tag: "@release" }, async ({ page, submon }) => {
  await page.goto("/");
  await expect(heading(page, "Choose a password")).toBeVisible();
  await look(page, "01-password");
  await setPassword(page);
  await look(page, "02-server");
  await page.getByText("Jellyfin", { exact: true }).click();
  await page.getByLabel("Address").fill(submon.jellyfin);
  await page.getByRole("textbox", { name: "User name" }).fill(submon.user);
  await page.getByRole("textbox", { name: "Password" }).fill("wrong");
  await page.getByRole("button", { name: "Connect" }).click();
  await expect(page.getByRole("alert")).toBeVisible();
  await look(page, "03-server-refused");
  await connect(page, submon);
  await expect(page.getByRole("button", { name: "Add 2 folders" })).toBeVisible();
  const anime = page.getByRole("group", { name: "/data/anime" });
  await anime.getByLabel("In SubMon").fill(`${submon.media}/films`);
  await anime.getByRole("button", { name: "Check" }).click();
  await expect(anime.getByRole("checkbox", { name: "Add it anyway" })).toBeVisible();
  await look(page, "04-libraries");
  await page.getByRole("button", { name: "Add 2 folders" }).click();
  await expect(page.getByRole("button", { name: "Continue" })).toBeVisible();
  await look(page, "05-libraries-added");
  await page.getByRole("button", { name: "Continue" }).click();
  await page.getByLabel("Find a language").fill("spanish");
  await page.getByRole("checkbox", { name: "Spanish" }).check();
  await page.getByLabel("Find a language").fill("");
  await look(page, "06-languages");
  await page.getByRole("button", { name: "Save languages" }).click();
  await expect(heading(page, "Your library")).toBeVisible();
  await look(page, "07-done");
  await page.goto("/setup/server");
  await look(page, "08-server-connected");
  await page.getByRole("button", { name: "Connect again or change it" }).click();
  await page.getByText("Emby", { exact: true }).click();
  await page.getByText("API key", { exact: true }).click();
  await page.getByLabel("Address").fill(submon.emby);
  await page.getByRole("textbox", { name: "API key" }).fill(submon.token);
  await page.getByRole("button", { name: "Connect" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await look(page, "09-another-server");
});

test("the screens of Plex", { tag: "@release" }, async ({ page, submon }) => {
  await setPassword(page);
  await page.getByText("Plex", { exact: true }).click();
  await look(page, "10-plex");
  const opening = page.waitForEvent("popup");
  await page.getByRole("button", { name: "Sign in with Plex" }).click();
  await opening;
  await expect(page.getByText("Waiting for you")).toBeVisible();
  await look(page, "11-plex-window");
  await page.getByText("Code for plex.tv/link").click();
  await page.getByRole("button", { name: "Get a code" }).click();
  await expect(page.getByLabel("Code", { exact: true })).toBeVisible();
  await look(page, "12-plex-code");
  await submon.allowAtPlex();
  await expect(page.getByRole("radio", { name: "Living room" })).toBeVisible();
  await look(page, "13-plex-servers");
  await page.getByText("Address and token").click();
  await look(page, "14-plex-token");
});

test.describe("without mounted folders", { tag: "@release" }, () => {
  test.use({ options: { mounted: false } });

  test("the screens of an empty SubMon", async ({ page, submon }) => {
    await setPassword(page);
    await connect(page, submon);
    await expect(page.getByText("None of these folders were found.")).toBeVisible();
    await look(page, "15-libraries-not-found");
    await page.goto("/setup/done");
    await look(page, "16-no-library");
    await page.goto("/overview");
    await expect(page.getByText("No library was added yet.")).toBeVisible();
    await look(page, "93-overview-empty");
    await page.goto("/activity");
    await look(page, "105-no-scan");
    await page.goto("/settings");
    await look(page, "17-settings");
    await page.goto("/nothing-here");
    await look(page, "18-not-found");
    await page.goto("/settings/account");
    await page.getByRole("button", { name: "Sign out" }).click();
    await page.getByLabel("Password").fill(`${PASSWORD}?`);
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page.getByRole("alert")).toBeVisible();
    await look(page, "19-sign-in");
    const answer = { code: "starting", message: "", retryable: true, correlation_id: "c" };
    await page.route("**/api/v1/session", (route) => route.fulfill({ status: 503, json: { error: answer } }));
    await page.goto("/");
    await expect(heading(page, "SubMon is starting")).toBeVisible();
    await look(page, "20-starting");
    answer.code = "migration_failed";
    answer.message = "The database could not be upgraded. SubMon restored the copy it made before.";
    await expect(heading(page, "SubMon cannot start")).toBeVisible();
    await look(page, "21-cannot-start");
  });
});

test("the screens of the settings", { tag: "@release" }, async ({ page, submon }) => {
  await makeLibrary(page, submon);
  const films = page.getByRole("region", { name: "Films" });
  await look(page, "30-libraries");
  await films.getByRole("button", { name: "Remove" }).click();
  await look(page, "31-remove-folder");
  await page.getByRole("button", { name: "Cancel" }).click();
  await films.getByRole("link", { name: "Change" }).click();
  await page.getByLabel("Left out").fill("Extras\nKids/Old");
  await page.getByLabel("Path").fill(submon.media);
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("alert")).toBeVisible();
  await look(page, "32-change-folder-refused");
  mkdirSync(`${submon.files}/away`);
  for (let n = 0; n < 20; n += 1)
    renameSync(`${submon.files}/films/Film ${n} (2001)`, `${submon.files}/away/${n}`);
  let goOn = () => {};
  const held = new Promise<void>((resolve) => {
    goOn = resolve;
  });
  await page.route("**/api/v1/roots/*", async (route) => {
    await held;
    await route.continue();
  });
  await page.getByRole("button", { name: "Save" }).click();
  await page.getByRole("link", { name: "Cancel" }).click();
  goOn();
  await expect(page.getByRole("alert")).toContainText("were not saved");
  await look(page, "49-changes-not-saved");
  await page.getByRole("button", { name: "Close" }).click();
  await films.getByRole("button", { name: "Scan now" }).click();
  await expect(films).toContainText("20 of 62", { timeout: 20_000 });
  renameSync(`${submon.files}/tv`, `${submon.files}/tv-away`);
  await page.getByRole("region", { name: "סדרות" }).getByRole("button", { name: "Scan now" }).click();
  await expect(page.getByText("Is its disk or share mounted?")).toBeVisible({ timeout: 20_000 });
  await look(page, "33-libraries-with-problems");
  await films.getByRole("button", { name: "Accept the missing files" }).click();
  await look(page, "34-accept");
  await page.getByRole("button", { name: "Cancel" }).click();
  await page.getByRole("link", { name: "Add folders" }).click();
  await expect(page.getByRole("link", { name: "Done" })).toBeVisible();
  await look(page, "35-add-folders");
  await page.getByRole("link", { name: "Media server" }).click();
  await page.getByRole("button", { name: "Test" }).click();
  await expect(page.getByText("answered.")).toBeVisible();
  await look(page, "36-media-server");
  await page.route("**/api/v1/servers/test", (route) =>
    route.fulfill({
      status: 422,
      json: { error: { code: "token_needed", message: ANOTHER, retryable: false, correlation_id: "c" } },
    }),
  );
  await page.getByRole("button", { name: "Test" }).click();
  await expect(page.getByRole("alert")).toContainText("Another media server");
  await look(page, "48-another-server-answers");
  await page.getByRole("link", { name: "Sign in again" }).click();
  await expect(page.getByLabel("Address")).toBeVisible();
  await look(page, "37-sign-in-again");
  await page.getByRole("link", { name: "Cancel" }).click();
  await page.getByRole("link", { name: "Change address" }).click();
  await page.getByLabel("Address").fill("192.168.1.10:8096");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("alert")).toBeVisible();
  await look(page, "38-change-address");
  await page.getByRole("link", { name: "Cancel" }).click();
  await page.getByRole("link", { name: "Switch to another server" }).click();
  await page.getByText("Emby", { exact: true }).click();
  await page.getByText("API key", { exact: true }).click();
  await page.getByLabel("Address").fill(submon.emby);
  await page.getByRole("textbox", { name: "API key" }).fill(submon.token);
  await page.getByRole("button", { name: "Connect" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await look(page, "39-switch-server");
  await page.getByRole("button", { name: "Use this server instead" }).click();
  await expect(page.getByRole("button", { name: "Look again" })).toBeVisible();
  await look(page, "40-link-folders");
  await page.getByRole("link", { name: "Media server" }).click();
  await expect(page.getByText("need their library")).toBeVisible();
  await look(page, "41-media-server-to-link");
  await page.getByRole("link", { name: "Libraries", exact: true }).click();
  await expect(page.getByRole("link", { name: "Choose its library" }).first()).toBeVisible();
  await look(page, "42-libraries-to-link");
});

test("the other screens of the settings", { tag: "@release" }, async ({ page }) => {
  await setPassword(page);
  await page.goto("/settings/libraries");
  await expect(page.getByText("No folder was added yet.")).toBeVisible();
  await look(page, "43-no-folder");
  await page.goto("/settings/reading");
  await page.getByLabel("Videos read at once").selectOption("6");
  await look(page, "44-reading");
  await page.getByRole("button", { name: "Pause reading" }).click();
  await expect(page.getByText("SubMon is paused.")).toBeVisible();
  await look(page, "45-reading-paused");
  await page.goto("/settings/appearance");
  await look(page, "46-appearance");
  await page.goto("/settings/account");
  await look(page, "47-account");
});

test.describe("with the example library", { tag: "@release" }, () => {
  test.use({ options: { hasExample: true } });
  const ALL = [1440, 1024, 390];

  async function open(page: Page, address: string, query: string) {
    await page.goto(address);
    await page.getByRole("link", { name: query, exact: true }).first().click();
    await expect(page.locator(".video, .seasons").first()).toBeVisible();
    await page.waitForLoadState("networkidle");
  }

  test("the screens of the library", async ({ page, submon }) => {
    test.setTimeout(400_000);
    await makeExample(page, submon, ["en", "es", "sv"]);
    await page.goto("/library");
    await expect(page.getByRole("grid")).toBeVisible();
    await look(page, "60-library", ALL);
    await page.goto("/library?kind=series");
    await expect(page.getByRole("grid")).toBeVisible();
    await look(page, "61-library-series", ALL);
    await page.goto("/library?q=zzz");
    await expect(page.getByText("Nothing here matches.")).toBeVisible();
    await look(page, "62-nothing-matches", ALL);
    await want(page, ["sv"]);
    await untilIdle(page);
    await page.goto("/library");
    await expect(page.getByRole("grid")).toBeVisible();
    await look(page, "63-library-one-language", ALL);
    await want(page, ["sv", "en", "es", "da", "fi", "nb", "he", "ar"]);
    await untilIdle(page);
    await page.goto("/library");
    await expect(page.getByRole("grid")).toBeVisible();
    await look(page, "64-library-eight-languages", ALL);
    await page.goto("/library?kind=series");
    await expect(page.getByRole("grid")).toBeVisible();
    await look(page, "65-library-series-eight-languages", ALL);
    await page.route("**/api/v1/titles?*", async (route) => {
      const answer = await route.fetch();
      await route.fulfill({ json: { ...(await answer.json()), items: [], total: 0 } });
    });
    await page.route("**/api/v1/progress", async (route) => {
      const answer = await route.fetch();
      await route.fulfill({ json: { ...(await answer.json()), scans: 1 } });
    });
    await page.goto("/library");
    await expect(page.getByText("SubMon has not found any movies yet.")).toBeVisible();
    await look(page, "66-library-not-read-yet", ALL);
  });

  test("the screens of the titles", async ({ page, submon }) => {
    test.setTimeout(400_000);
    await makeExample(page, submon);
    const [profile] = (await (await page.request.get("/api/v1/profiles")).json()).items;
    const [rule] = profile.rules;
    await send(page, "POST", "/profiles", { ...profile, name: "English only", rules: [rule] });
    await open(page, "/library?q=die+hard", "Die Hard");
    await look(page, "70-movie", ALL);
    await open(page, "/library?q=white", "White");
    await look(page, "71-movie-white-picture", ALL);
    await open(page, "/library?q=black", "Black");
    await look(page, "72-movie-black-picture", ALL);
    await open(page, "/library?q=versions", "Versions");
    await look(page, "73-movie-two-versions", ALL);
    await open(page, "/library?q=broken", "Broken");
    await look(page, "74-movie-not-readable", ALL);
    await open(page, "/library?q=partial", "Partial");
    await look(page, "75-movie-partly-read", ALL);
    await open(page, "/library?q=ואלס", "ואלס עם באשיר");
    await look(page, "76-movie-right-to-left", ALL);
    await open(page, "/library?kind=series", "Łódź");
    await look(page, "77-show", ALL);
    await page.getByRole("button", { name: "Open all" }).click();
    await page.getByRole("button", { name: "Episode 4" }).first().click();
    await expect(page.getByRole("region", { name: "Łódź S03E04.mkv" })).toBeVisible();
    await look(page, "84-show-all-open", ALL);
    await page.goto("/library/999");
    await look(page, "78-title-not-there", ALL);
    await open(page, "/library?q=amelie", "Amélie");
    await look(page, "80-movie-with-picture", ALL);
    await submon.switchJellyfinOff();
    mkdirSync(`${submon.files}/films/New (2026)`);
    writeFileSync(`${submon.files}/films/New (2026)/New (2026).mkv`, "new");
    const [root] = (await (await page.request.get("/api/v1/roots")).json()).items;
    await send(page, "POST", "/scans", { root_id: root.id });
    await page.goto("/library");
    await expect(page.getByText("1 new video waits for")).toBeVisible({ timeout: 40_000 });
    await look(page, "79-library-server-away", ALL);
  });

  test("the screens of the review", async ({ page, submon }) => {
    test.setTimeout(400_000);
    await makeExample(page, submon);
    for (const [n, tab] of [
      [85, "language"],
      [86, "disagree"],
      [87, "unmatched"],
      [88, "names"],
      [89, "unknown_videos"],
      [90, "unreadable_videos"],
    ] as const) {
      await page.goto(`/review?tab=${tab}`);
      await expect(page.locator(".review > li").first()).toBeVisible();
      await look(page, `${n}-review-${tab}`, ALL);
    }
    await page.route("**/api/v1/review?*", async (route) => {
      const answer = await route.fetch();
      await route.fulfill({ json: { ...(await answer.json()), items: [], total: 0 } });
    });
    await page.goto("/review?tab=names");
    await expect(page.getByText("Nothing to review here.")).toBeVisible();
    await look(page, "91-review-nothing", ALL);
    await page.unrouteAll();
    await takeAway(page, submon, "series");
    await open(page, "/library?kind=series", "Łódź");
    await page.getByRole("button", { name: "Episode 1", exact: true }).click();
    await expect(page.locator(".video")).toBeVisible();
    await look(page, "92-show-folder-away", ALL);
  });

  test("the screens of the overview", async ({ page, submon }) => {
    test.setTimeout(500_000);
    const see = async (name: string) => {
      await page.goto("/overview");
      await expect(page.locator(".stack").first()).toBeVisible();
      await page.waitForLoadState("networkidle");
      await look(page, name, ALL);
    };
    await makeExample(page, submon, ["sv"]);
    await submon.writeThirtyDays();
    await see("94-overview-one-language");
    await want(page, ["en", "es", "sv"]);
    await untilIdle(page);
    await see("95-overview-new-languages");
    await submon.writeThirtyDays();
    await see("96-overview-three-languages");
    await page.getByRole("slider").focus();
    for (let step = 0; step < 7; step += 1) await page.keyboard.press("ArrowLeft");
    await expect(page.locator(".told")).toBeVisible();
    if (PICTURES) await page.screenshot({ path: `${PICTURES}/97-overview-on-a-day.png`, fullPage: true });
    await page.getByText("As a table").click();
    await look(page, "98-overview-table", ALL);
    await want(page, ["en", "es", "sv", "da", "ar", "pt", "zh", "he"]);
    await untilIdle(page);
    await submon.writeThirtyDays();
    await see("99-overview-eight-languages");
    await takeAway(page, submon);
    await see("100-overview-folder-away");
  });

  test("the screens of the activity", async ({ page, submon }) => {
    test.setTimeout(400_000);
    await makeExample(page, submon);
    await page.goto("/activity?tab=history&q=zzz");
    await expect(page.getByText("Nothing here matches.")).toBeVisible();
    await look(page, "101-history-nothing", ALL);
    await submon.writeThirtyDays();
    await want(page, ["en", "sv"]);
    await untilIdle(page);
    await page.goto("/activity");
    await expect(page.locator(".scans > li").first()).toBeVisible();
    await look(page, "102-scans", ALL);
    await page.goto("/activity?tab=history");
    await page.locator("li.event").getByRole("button").first().click();
    await page.locator("li.event").getByRole("button").nth(4).click();
    await look(page, "103-history", ALL);
    await open(page, "/library?q=die+hard", "Die Hard");
    await look(page, "104-movie-with-history", ALL);
  });

  test("the screens of the coverage map and the profiles", async ({ page, submon }) => {
    test.setTimeout(500_000);
    await makeExample(page, submon, []);
    await page.goto("/coverage");
    await expect(page.getByText("No languages are wanted yet.")).toBeVisible();
    await look(page, "106-coverage-no-languages", ALL);
    await page.getByRole("link", { name: "Choose languages" }).click();
    await expect(page.getByText("No languages yet.")).toBeVisible();
    await look(page, "107-profile-without-languages", ALL);
    await want(page, ["en", "es", "sv", "da", "ar", "pt", "zh", "he"]);
    await untilIdle(page);
    await page.goto("/coverage?kind=series");
    await look(page, "108-coverage-series", ALL);
    await page.locator(".square.shape-missing").first().click();
    await expect(page.getByRole("dialog").locator("dt")).toHaveCount(8);
    await look(page, "109-coverage-episode", ALL);
    await page.goto("/coverage?kind=movie&lang=es");
    await look(page, "110-coverage-movies", ALL);
    await page.goto("/profiles");
    await expect(page.locator(".numbers-of")).toHaveAttribute("aria-busy", "false");
    await look(page, "111-profile-eight-languages", ALL);
    await page.getByLabel("Arabic: when").selectOption("Not when spoken");
    await page.getByRole("button", { name: /^Spanish: All 3/ }).click();
    await page.getByRole("checkbox", { name: "Latin American Spanish" }).uncheck();
    await page.getByLabel("Add a language").fill("nor");
    await page.getByRole("searchbox", { name: "Find" }).fill("die");
    await page.getByRole("button", { name: /^Die Hard/ }).click();
    await expect(page.locator("aside .facts").nth(1)).toBeVisible();
    await expect(page.locator(".numbers-of")).toHaveAttribute("aria-busy", "false");
    await look(page, "112-profile-changed", ALL);
    const [profile] = (await (await page.request.get("/api/v1/profiles")).json()).items;
    await send(page, "PUT", "/profiles/1", { ...profile, rules: profile.rules.slice(1) });
    await page.getByRole("button", { name: "Save changes" }).click();
    await expect(page.getByText("This profile was changed somewhere else meanwhile.")).toBeVisible();
    await look(page, "113-profile-changed-elsewhere", ALL);
    await page.getByRole("link", { name: "Library" }).click();
    await expect(page.getByRole("dialog")).toBeVisible();
    await look(page, "114-profile-leaving", ALL);
    await page.getByRole("button", { name: "Leave without saving" }).click();
    await page.goto("/profiles/1?tab=preferences");
    await expect(page.getByText("What counts")).toBeVisible();
    await look(page, "115-profile-preferences", ALL);
    await page.getByRole("link", { name: "Name and use" }).click();
    await page.getByLabel("Library folder").selectOption("Films");
    await page.getByLabel("Folder in it").fill("Classics");
    await page.getByRole("button", { name: "Save changes" }).click();
    await expect(page.getByText("No videos there")).toBeVisible();
    await look(page, "116-profile-use", ALL);
    await page.goto("/profiles/new");
    await expect(page.getByLabel("Name")).toBeVisible();
    await look(page, "117-profile-new", ALL);
  });

  test("the screens of a folder that is away", async ({ page, submon }) => {
    test.setTimeout(400_000);
    await makeExample(page, submon);
    await takeAway(page, submon);
    await page.goto("/library");
    await expect(page.getByRole("grid")).toBeVisible();
    await look(page, "81-library-folder-away", ALL);
    await page.goto("/library?show=missing");
    await expect(page.getByText("Nothing matches in the folders")).toBeVisible();
    await look(page, "82-nothing-matches-folder-away", ALL);
    await open(page, "/library?q=die+hard", "Die Hard");
    await look(page, "83-movie-folder-away", ALL);
  });
});

test.describe("as at home", { tag: "@release" }, () => {
  test.skip(!PICTURES, "Only for its pictures.");
  test.use({ options: { hasHousehold: true } });

  test("the screens of a home", async ({ page, submon }) => {
    test.setTimeout(1_200_000);
    const ALL = [1440, 1024, 390];
    await makeHousehold(page, submon);
    const see = async (name: string, address: string, ready: string) => {
      await page.goto(address);
      await expect(page.locator(ready).first()).toBeVisible();
      await page.waitForLoadState("networkidle");
      await look(page, `home-${name}`, ALL);
    };
    const idOf = async (name: string, kind: string) =>
      (await (await page.request.get(`/api/v1/titles?kind=${kind}&q=${name}`)).json()).items[0].id;
    await see("01-overview", "/overview", ".stack");
    await see("02-library-movies", "/library?kind=movie", "tbody tr");
    await see("03-library-series", "/library?kind=series", "tbody tr");
    const [movie] = (await (await page.request.get("/api/v1/titles?kind=movie&show=missing")).json()).items;
    await see("04-movie", `/library/${movie.id}`, ".video");
    await see("05-show", `/library/${await idOf("The Ninth Ferry", "series")}`, ".seasons");
    await see("06-coverage-series", "/coverage?kind=series&lang=es", ".band");
    await page.locator(".square.shape-missing").nth(3).click();
    await expect(page.getByRole("dialog").locator("dt")).toHaveCount(3);
    await look(page, "home-07-coverage-episode", ALL);
    await see("08-coverage-movies", "/coverage?kind=movie&lang=es", ".band");
    await see("09-profile", "/profiles", ".rule");
    await page.getByLabel("English: when").selectOption("Not when spoken");
    await expect(page.locator(".numbers-of")).toContainText("becomes");
    await look(page, "home-10-profile-changed", ALL);
    await page.getByRole("button", { name: "Discard" }).click();
    await see("11-profile-preferences", "/profiles/1?tab=preferences", ".options");
    await see("12-profile-of-the-children", "/profiles/2?tab=use", ".place");
    await see("13-scans", "/activity", ".scans > li");
    await see("14-history", "/activity?tab=history", "li.event");
    await see("15-review", "/review", ".review > li");
    await see("16-media-server", "/settings/server", ".facts");
    await see("17-libraries", "/settings/libraries", ".root");
    await see("18-reading", "/settings/reading", "select");
  });
});
