import type { Locator, Page } from "@playwright/test";
import {
  allowDownloads,
  askAbout,
  connect,
  expect,
  expectAccessible,
  expectFilled,
  expectNoSidewaysScrolling,
  expectSamePlace,
  heading,
  makeExample,
  makeHousehold,
  makeLongSeason,
  moreFor,
  openWinterLight,
  PASSWORD,
  PICTURES,
  photograph,
  rowsInWindow,
  send,
  setPassword,
  takeAway,
  test,
  untilIdle,
} from "./submon";

test.setTimeout(240_000);

/** Everything to tap has 44 px that it shares with nothing else, and iOS does not zoom in on any field. */
async function expectTouchable(page: Page) {
  const wrong = () =>
    page.evaluate(() => {
      const dialog = document.querySelector("dialog:modal");
      const isShown = (element: Element) =>
        element.checkVisibility({ visibilityProperty: true }) && (!dialog || dialog.contains(element));
      // A box to tick is as large as its label or its cell, and a link in a table as the row that does the same.
      const place = (element: Element) =>
        element.closest("tbody .tick-box") ||
        (element.matches("input[type=checkbox], input[type=radio]") && element.closest("label")) ||
        // This one does something else than its row.
        (element.matches(".more") && element) ||
        element.closest("table tbody tr") ||
        element;
      const small = [
        ...document.querySelectorAll("a:not(.skip), button, input, select, textarea, summary, [role=button]"),
      ]
        .filter(isShown)
        .filter((element) => {
          const { width, height } = place(element).getBoundingClientRect();
          return height < 43.5 || width < (element.closest(".tick-box") ? 43.5 : 24);
        });
      const zooming = [...document.querySelectorAll("input, select, textarea")].filter(
        (field) => isShown(field) && Number.parseFloat(getComputedStyle(field).fontSize) < 16,
      );
      const targets = [...document.querySelectorAll("a:not(.skip), button, input, select, textarea, summary")]
        .filter(isShown)
        .filter((element) => !element.closest(".working, .is-unsaved, .picks"))
        .map((element) => ({ element, on: place(element), box: place(element).getBoundingClientRect() }));
      const crowded = targets.flatMap(({ on, box }, at) =>
        targets.slice(at + 1).flatMap((other) => {
          if (on.contains(other.on) || other.on.contains(on)) return [];
          const across = Math.min(box.right, other.box.right) - Math.max(box.left, other.box.left);
          const down = Math.min(box.bottom, other.box.bottom) - Math.max(box.top, other.box.top);
          return across > 1 && down > 1
            ? [`${down} px of ${on.outerHTML.slice(0, 90)} on ${other.on.outerHTML.slice(0, 90)}`]
            : [];
        }),
      );
      const said = [...small, ...zooming].map((element) => {
        const { width, height } = place(element).getBoundingClientRect();
        return `${width} x ${height} ${element.outerHTML.slice(0, 160)}`;
      });
      return [...said, ...crowded];
    });
  // What depends on the width of the screen follows a moment later.
  await expect.poll(wrong).toEqual([]);
}

/** Playwright has no keyboard on the screen. As that of a phone does, this one leaves the page as large as it is. */
async function giveKeyboard(page: Page) {
  await page.addInitScript(() => {
    let covered = 0;
    const view = Object.defineProperties(new EventTarget(), {
      scale: { value: 1 },
      offsetTop: { value: 0 },
      height: { get: () => innerHeight - covered },
    });
    Object.defineProperty(window, "visualViewport", { value: view });
    addEventListener("keyboard", (event) => {
      covered = (event as CustomEvent<number>).detail;
      view.dispatchEvent(new Event("resize"));
    });
  });
}
const openKeyboard = (page: Page, height: number) =>
  page.evaluate((detail) => dispatchEvent(new CustomEvent("keyboard", { detail })), height);

/** Each field that gets the focus is seen, between the top and the buttons to save. */
async function expectFieldsUncovered(page: Page, keyboard: number) {
  const fields = page.locator(".profiles > section").locator("input:enabled, select:enabled");
  for (const field of await fields.all()) {
    await field.focus();
    await expect
      .poll(async () => {
        const [its, bar] = await Promise.all([field.boundingBox(), page.locator(".saving").boundingBox()]);
        const window = page.viewportSize();
        if (!its || !bar || !window) return "gone";
        if (its.y < 0 || its.y + its.height > bar.y + 1) return `covered: ${its.y} ${its.height} ${bar.y}`;
        return bar.y + bar.height > window.height - keyboard + 1 ? "behind the keyboard" : "seen";
      })
      .toBe("seen");
  }
}

/** The screen upright, on a narrower phone, and on its side. */
async function look(page: Page, name: string) {
  await expect(page.locator("main h1")).toBeVisible();
  await expectAccessible(page);
  for (const [width, height] of [
    [360, 740],
    [844, 390],
    [390, 844],
  ] as const) {
    await page.setViewportSize({ width, height });
    await expectTouchable(page);
    await expectNoSidewaysScrolling(page);
    if (PICTURES) await photograph(page, `${PICTURES}/phone-${name}-${width}.png`);
  }
}

const tap = (place: Locator) => place.tap();

test("setting up and signing in with a finger", async ({ page, submon }) => {
  await page.goto("/");
  await expect(heading(page, "Choose a password")).toBeVisible();
  await look(page, "01-password");
  await setPassword(page);
  await look(page, "02-server");
  await tap(page.getByText("Jellyfin", { exact: true }));
  await look(page, "03-jellyfin");
  await connect(page, submon);
  await expect(page.getByRole("button", { name: "Add 2 folders" })).toBeVisible();
  await look(page, "04-libraries");
  await tap(page.getByRole("button", { name: "Add 2 folders" }));
  await tap(page.getByRole("button", { name: "Continue" }));
  await expect(heading(page, "Wanted languages")).toBeVisible();
  await page.getByLabel("Find a language").fill("swe");
  await tap(page.getByRole("checkbox", { name: "Swedish" }));
  await tap(page.getByRole("button", { name: "Move Swedish up" }));
  await look(page, "05-languages");
  await tap(page.getByRole("button", { name: "Save languages" }));
  await expect(heading(page, "Your library")).toBeVisible();
  await look(page, "06-done");
  await tap(page.getByRole("link", { name: "Open SubMon" }));
  await expect(heading(page, "Overview")).toBeVisible();

  await tap(page.getByRole("link", { name: "Settings" }));
  await expect(page.getByRole("link", { name: "Change address" })).toBeVisible();
  await look(page, "10-media-server");
  await tap(page.getByRole("link", { name: "Libraries" }));
  await expect(page.getByRole("button", { name: "Remove" }).first()).toBeVisible();
  const mayWrite = page.getByRole("checkbox", { name: "SubMon may save subtitles here" }).first();
  await tap(mayWrite);
  await expect(mayWrite).toBeChecked();
  await look(page, "11-libraries");
  await tap(page.getByRole("button", { name: "Remove" }).first());
  await expect(page.getByRole("dialog")).toBeInViewport({ ratio: 1 });
  await look(page, "12-remove");
  await tap(page.getByRole("button", { name: "Cancel" }));
  await tap(page.getByRole("link", { name: "Change" }).first());
  await expect(page.getByLabel("Left out")).toBeVisible();
  await look(page, "13-change");
  await tap(page.getByRole("link", { name: "Reading" }));
  await page.getByLabel("Look for changes").selectOption("Every 6 hours");
  await look(page, "14-reading");
  await tap(page.getByRole("button", { name: "Save" }));
  await expect(page.getByText("Saved")).toBeVisible();
  await tap(page.getByRole("link", { name: "Appearance" }));
  await tap(page.getByText("Dark", { exact: true }));
  await look(page, "15-appearance");
  await tap(page.getByRole("link", { name: "Account" }));
  await tap(page.getByRole("button", { name: "Sign out" }));
  await expect(heading(page, "Sign in")).toBeVisible();
  await look(page, "16-sign-in");
  await page.getByLabel("Password").fill(PASSWORD);
  await tap(page.getByRole("button", { name: "Sign in" }));
  await expect(heading(page, "Overview")).toBeVisible();
});

test.describe("with the example library", () => {
  test.use({ options: { hasExample: true } });

  test("finding a movie and opening it with a finger", async ({ page, submon }) => {
    await makeExample(page, submon);
    await page.goto("/library");
    await expect(page.getByRole("table", { name: "Movies" })).toBeVisible();
    await look(page, "20-library");
    await tap(page.getByRole("button", { name: "Filters and order" }));
    await page.getByRole("combobox", { name: "Subtitles" }).selectOption("Missing");
    await expect(page.getByRole("button", { name: "Filters and order, 1 set" })).toBeVisible();
    await look(page, "26-library-filters");
    await page.getByRole("combobox", { name: "Subtitles" }).selectOption("All");
    await tap(page.getByRole("button", { name: "Filters and order" }));
    await expect(page.getByRole("combobox")).toHaveCount(0);
    const field = page.getByRole("combobox", { name: "Find a title" });
    const find = async (text: string) => {
      await tap(page.getByRole("button", { name: "Find a title" }));
      await expect(field).toBeFocused();
      await field.fill(text);
      await tap(page.getByRole("option", { name: "in the Library" }));
      await expect(field).toHaveCount(0);
    };
    await find("die h");
    const row = page.getByRole("row", { name: /Die Hard/ });
    await expect(page.getByRole("row")).toHaveCount(2);
    await tap(row.getByRole("img", { name: "Danish: missing" }));
    const danish = page.getByRole("listitem").filter({ hasText: "Danish" });
    await expect(danish).toContainText("Missing");
    await expect(danish).toContainText("There is none.");
    await expect(page.getByRole("img", { name: /^Swedish: 40 lines/ })).toBeVisible();
    await look(page, "21-movie");
    await page.goBack();
    await expect(page.getByRole("button", { name: "Search: die h" })).toBeVisible();
    await find("versions");
    await tap(page.getByRole("link", { name: "Versions" }));
    await expect(page.locator(".video")).toHaveCount(2);
    await look(page, "22-versions");

    await page.goto("/library?kind=series");
    await tap(page.getByRole("link", { name: "Łódź" }));
    const second = page.getByRole("button", { name: "Season 2", exact: true });
    await tap(second);
    await expect(second).toHaveAttribute("aria-expanded", "true");
    const fourth = page
      .getByRole("row")
      .filter({ has: page.getByRole("button", { name: "Episode 4", exact: true }) })
      .first();
    await tap(fourth.getByRole("img", { name: "Danish: unknown" }));
    const file = page.getByRole("region", { name: "Łódź S03E04.mkv" });
    await expect(file.getByRole("listitem").filter({ hasText: "Danish" })).toContainText(
      "There is a subtitle whose language is not known.",
    );
    await look(page, "23-show");
    await tap(page.getByRole("link", { name: "Overview" }));
    await tap(page.getByRole("link", { name: "Everything to review" }));
    await expect(heading(page, "To review")).toBeVisible();
    await look(page, "24-review");
    await tap(page.getByRole("link", { name: "No matching video" }));
    await expect(page.getByText("its name is another").first()).toBeVisible();
    await page.route("**/api/v1/review?*", async (route) => {
      const answer = await (await route.fetch()).json();
      const [item] = answer.items;
      const places = [1, 2, 3].map((id) => ({ ...item.places[0], title_id: id }));
      await route.fulfill({ json: { ...answer, items: [{ ...item, places }] } });
    });
    await page.reload();
    await expect(page.getByText("It may belong to one of these videos")).toBeVisible();
    await look(page, "27-review-places");
    await page.unrouteAll();
    await tap(page.getByRole("link", { name: "Videos not fully read" }));
    await expect(page.getByRole("button", { name: "Read again" })).toHaveCount(2);
    await look(page, "25-review-videos");
  });

  test("a second site is turned on and off with a finger", async ({ page, submon }) => {
    await makeExample(page, submon);
    await allowDownloads(page, "series");
    await page.goto("/settings/providers");
    await tap(page.getByRole("button", { name: "Turn on SubVault" }));
    await expect(page.getByText("SubVault is on.")).toBeVisible();
    await tap(page.getByRole("button", { name: "Turn on SubDL" }));
    await page.getByLabel("Key").fill("wrong");
    await tap(page.getByRole("button", { name: "Save" }));
    await expect(page.getByRole("alert")).toContainText("SubDL refused");
    await look(page, "29-key-refused");
    await page.getByLabel("Key").fill("r1ght");
    await tap(page.getByRole("button", { name: "Save" }));
    await expect(page.getByText("The key works, and is stored.")).toBeVisible();
    await look(page, "29-three-sites");
    await submon.let("switch SubVault off");
    const { items } = await (await page.request.get("/api/v1/titles?kind=series")).json();
    await page.goto(`/library/${items[0].id}?open=1`);
    await tap(page.getByRole("button", { name: "Episode 1", exact: true }));
    await tap(page.getByRole("button", { name: "Search for Spanish" }));
    await expect(page.getByText("SubVault did not answer. These are from the others.")).toBeVisible();
    await look(page, "29-found-at-others");
    await page.goto("/settings/providers");
    await tap(page.getByRole("button", { name: "Turn off SubVault" }));
    await expect(page.getByText("SubVault is off.")).toBeVisible();
  });

  test("getting a subtitle with a finger", async ({ page, submon }) => {
    await makeExample(page, submon);
    await openWinterLight(page);
    await look(page, "28-no-account");
    await tap(page.getByRole("link", { name: "Turn one on" }));
    await look(page, "28-sites");
    await tap(page.getByRole("button", { name: "Turn on OpenSubtitles.com" }));
    await page.getByLabel("User name").fill("pat-example");
    await page.getByLabel("Password").fill("r1ght");
    await look(page, "28-account");
    await tap(page.getByRole("button", { name: "Save" }));
    await expect(page.getByText("The account works, and is stored.")).toBeVisible();
    await look(page, "28-account-stored");
    await allowDownloads(page, "movie");
    await openWinterLight(page);
    await tap(page.getByRole("button", { name: "Search for Spanish" }));
    await expect(page.getByText("17 subtitles found.")).toBeVisible();
    await look(page, "28-found");
    const get = (group: string) =>
      tap(page.locator(".results li").filter({ hasText: group }).getByRole("button", { name: "Get" }));
    await get("OTHER-DIALOGUE");
    await expect(page.getByRole("button", { name: "Save it anyway" })).toBeVisible({ timeout: 60_000 });
    await look(page, "28-question");
    await tap(page.getByRole("button", { name: "Discard" }));
    await expect(page.getByText("You discarded it.")).toBeVisible();
    await get("3-SECONDS-EARLY");
    await expect(page.getByText("moved 3.0 seconds later")).toBeVisible({ timeout: 60_000 });
    await look(page, "28-saved");
    const timing = page.locator(".timing").first();
    const check = timing.getByRole("button", { name: "Check timing" });
    expect((await check.boundingBox())?.height).toBeGreaterThanOrEqual(44);
    await tap(check);
    await expect(timing).toContainText("Timing checked: it matches the subtitles built into the video.", {
      timeout: 60_000,
    });
    await look(page, "28-checked");
    await tap(page.getByRole("button", { name: "Undo" }));
    await expect(page.getByText(/^Undone\./)).toBeVisible();
  });

  test("a long release name stays on the page while the folder is away", async ({ page, submon }) => {
    await makeExample(page, submon);
    await takeAway(page, submon);
    await page.route("**/api/v1/downloads?*", async (route) => {
      const file = Number(new URL(route.request().url()).searchParams.get("file"));
      const [language, asked_at] = ["es", "2026-12-27T12:00:00Z"];
      const nothing = {
        question: null,
        detected: null,
        timing: null,
        path: null,
        retry_at: null,
        ended_at: null,
      };
      const can = { is_active: true, can_discard: true, can_undo: false };
      const about = { id: 1, file_id: file, language, language_name: "Spanish", form: "full", asked_at };
      const now = { state: "checking", error: "folder_away", machine_translated: false };
      const items = [{ ...nothing, ...can, ...about, ...now, release: "A.Very.Long.Name".repeat(12) }];
      await route.fulfill({ json: { items, total: 1, skip: 0 } });
    });
    await openWinterLight(page);
    await expect(page.getByText("goes on by itself once the disk or share is back")).toBeVisible();
    await look(page, "29-folder-away");
  });

  test("finding a title from any page with a finger", async ({ page, submon }) => {
    await giveKeyboard(page);
    await makeExample(page, submon);
    await page.goto("/profiles");
    const button = page.getByRole("button", { name: "Find a title" });
    const field = page.getByRole("combobox", { name: "Find a title" });
    const sheet = page.getByRole("dialog", { name: "Find a title" });
    const options = page.getByRole("listbox", { name: "Titles" }).getByRole("option");
    await tap(button);
    await expect(field).toBeFocused();
    const [its, screen] = [await sheet.boundingBox(), page.viewportSize()];
    expect([its?.x, its?.y, its?.width, its?.height]).toEqual([0, 0, screen?.width, screen?.height]);
    await field.fill("a");
    await expect(options).toHaveCount(9);
    await expect(options.last()).toHaveText(/^Show all \d+ in the Library$/);
    await expectAccessible(page);
    for (const each of await options.all())
      expect((await each.boundingBox())?.height).toBeGreaterThanOrEqual(44);
    // What the keyboard leaves of the screen has all of them, by scrolling in it.
    await openKeyboard(page, 336);
    await expect.poll(async () => (await sheet.boundingBox())?.height).toBe((screen?.height ?? 0) - 336);
    await options.last().scrollIntoViewIfNeeded();
    const last = await options.last().boundingBox();
    expect((last?.y ?? 0) + (last?.height ?? 0)).toBeLessThanOrEqual((screen?.height ?? 0) - 336 + 1);
    await expect(field).toBeInViewport({ ratio: 1 });
    await openKeyboard(page, 0);
    for (const [width, height] of [
      [320, 568],
      [844, 390],
      [390, 844],
    ] as const) {
      await page.setViewportSize({ width, height });
      await openKeyboard(page, 0);
      await expectTouchable(page);
      await expectNoSidewaysScrolling(page);
      for (const colorScheme of ["light", "dark"] as const) {
        await page.emulateMedia({ colorScheme });
        if (PICTURES)
          await photograph(page, `${PICTURES}/phone-48-search-${width}-${colorScheme}.png`, false);
      }
    }
    await page.setViewportSize({ width: 1180, height: 820 });
    await page.goto("/library");
    await field.fill("a");
    await expect(options).toHaveCount(9);
    // The one of an iPad on its side.
    await openKeyboard(page, 420);
    const list = page.locator(".found");
    await expect
      .poll(async () => {
        const box = await list.boundingBox();
        return (box?.y ?? 0) + (box?.height ?? 999);
      })
      .toBeLessThanOrEqual(400);
    await options.last().scrollIntoViewIfNeeded();
    await expect(options.last()).toBeInViewport({ ratio: 1 });
    if (PICTURES) await photograph(page, `${PICTURES}/phone-49-search-beside-keyboard.png`, false);
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto("/profiles");
    await tap(button);
    await tap(page.getByRole("button", { name: "Close" }));
    await expect(sheet).toBeHidden();
    await expect(button).toBeFocused();

    await tap(button);
    await field.fill("łódź");
    await expect(options).toHaveCount(2);
    await tap(options.last());
    await expect(heading(page, "Library")).toBeFocused();
    await expect(page).toHaveURL(/kind=series&q=/);
    await tap(page.getByRole("button", { name: "Search: łódź" }));
    await expect(field).toBeFocused();
    await expect(field).toHaveValue("łódź");
    await field.fill("die hard");
    await expect(options.first()).toContainText("Die Hard");
    await tap(options.first());
    await expect(page.getByRole("heading", { level: 1 })).toContainText("Die Hard");
  });

  test("a profile for many movies with a finger", async ({ page, submon }) => {
    await makeExample(page, submon);
    const [family] = (await (await page.request.get("/api/v1/profiles")).json()).items;
    const rules = [{ language: "da", choices: ["da"], required: true, unless_audio: false }];
    const danish = await send(page, "POST", "/profiles", { ...family, name: "Danish only", rules });
    await page.goto("/library");
    const bar = page.getByRole("region", { name: "Selected titles" });
    const number = bar.locator("p");
    const rows = page.locator("tr[data-row]");
    await expect(rows.first()).toBeVisible();
    await expect(bar).toHaveCount(0);
    await look(page, "43-boxes");
    if (PICTURES) {
      for (const width of [320, 390])
        for (const colorScheme of ["dark", "light"] as const) {
          await page.setViewportSize({ width, height: 740 });
          await page.emulateMedia({ colorScheme });
          await photograph(page, `${PICTURES}/phone-43-boxes-${width}-${colorScheme}.png`, false);
        }
      await page.setViewportSize({ width: 390, height: 844 });
    }
    await rows
      .nth(1)
      .locator(".tick-box")
      .tap({ position: { x: 2, y: 2 } });
    await tap(rows.nth(2).getByRole("checkbox"));
    await expect(number).toHaveText("2 selected");
    expect(page.url()).toMatch(/library$/);

    // At the end of the page the bar stands below all of it, on its side and on the narrowest phone too.
    for (const [width, height] of [
      [320, 568],
      [844, 390],
      [390, 844],
    ] as const) {
      await page.setViewportSize({ width, height });
      await expect
        .poll(async () => {
          await page.evaluate(() => scrollTo(0, document.documentElement.scrollHeight));
          const [end, begin] = [await rows.last().boundingBox(), await bar.boundingBox()];
          return end && begin && end.y + end.height <= begin.y;
        })
        .toBe(true);
      await expect(bar).toBeInViewport({ ratio: 1 });
      await expectNoSidewaysScrolling(page);
    }
    await tap(rows.last().getByRole("checkbox"));
    await expect(number).toHaveText("3 selected");
    await expect(rows.last()).toBeInViewport({ ratio: 1 });
    await page.evaluate(() => scrollTo(0, 0));
    await expect(rows.getByRole("checkbox", { checked: true })).toHaveCount(3);

    await tap(page.getByText("Select all", { exact: true }));
    await expect(number).toHaveText("46 selected");
    await tap(rows.first().getByRole("checkbox"));
    await expect(number).toHaveText("45 selected");
    const left = (await rows.first().getByRole("checkbox").getAttribute("aria-label")) ?? "";
    await page.getByLabel("Profile to set").selectOption("Danish only");
    await look(page, "44-selected");
    await tap(page.getByRole("button", { name: "Set profile" }));
    const dialog = page.getByRole("dialog", { name: /Danish only.* for 45 titles/ });
    await expect(dialog.getByText("45 titles get another profile.")).toBeVisible();
    await expect(dialog.locator("dt")).toHaveText(["Danish", "English", "Spanish", "Swedish"]);
    await expect(dialog).toBeInViewport({ ratio: 1 });
    await look(page, "45-set");
    await tap(dialog.getByRole("button", { name: "Set profile" }));
    await expect(dialog).toHaveCount(0);
    await expect(page.getByText("is set for 45 titles.")).toBeInViewport();
    await expect(bar).toHaveCount(0);
    await expect(page.getByRole("checkbox", { checked: true })).toHaveCount(0);
    // Without a reload, once it is worked out.
    await expect(rows.nth(1).getByRole("img", { name: /^Danish/ })).toBeVisible({ timeout: 30_000 });
    await expect(rows.nth(1).getByRole("img")).toHaveCount(1, { timeout: 30_000 });
    await expect(rows.first().getByRole("img")).toHaveCount(4);
    await look(page, "46-set");
    const found = await (await page.request.get(`/api/v1/titles?kind=movie&profile=${danish.id}`)).json();
    expect(found.total).toBe(45);
    await tap(page.getByRole("link", { name: left, exact: true }));
    await expect(page.getByLabel("Profile")).toHaveValue("");
    await page.goto(`/profiles/${danish.id}?tab=use`);
    await expect(page.getByRole("link", { name: "Choose it for single titles" })).toBeVisible();
    await look(page, "47-profile-use");
  });

  test("a long list with a finger: through it, into a title and back", async ({ page, submon }) => {
    test.setTimeout(300_000);
    await makeExample(page, submon);
    const [family] = (await (await page.request.get("/api/v1/profiles")).json()).items;
    await send(page, "POST", "/profiles", { ...family, name: "Another" });
    await submon.writeManyTitles();
    await untilIdle(page);
    await page.goto("/library?kind=movie");
    await expect(page.locator(".total")).toHaveText("5,046 titles");
    const rows = page.locator("[data-row]");
    await expect(rows.first()).toBeVisible();
    const seen = new Set<number>();
    for (let step = 0; step < 60; step += 1) {
      await page.evaluate(() => scrollBy(0, 500));
      await expectFilled(page);
      for (const { number } of await rowsInWindow(page)) seen.add(number);
    }
    expect(seen.size).toBeGreaterThan(200);
    expect(Math.max(...seen) - Math.min(...seen) + 1).toBe(seen.size);
    await expectNoSidewaysScrolling(page);
    if (PICTURES)
      for (const width of [320, 390])
        for (const colorScheme of ["dark", "light"] as const) {
          await page.setViewportSize({ width, height: 740 });
          await page.emulateMedia({ colorScheme });
          await expectFilled(page);
          await photograph(page, `${PICTURES}/phone-52-list-${width}-${colorScheme}.png`, false);
        }
    await expect(page.locator(".total")).toBeInViewport();

    const before = await rowsInWindow(page);
    await tap(page.locator(`[data-row="${before[3]?.id}"] a`));
    await expect(page.getByRole("heading", { level: 1 })).toBeFocused();
    expect(await page.evaluate(() => scrollY)).toBeLessThan(50);
    await page.goBack();
    await expectSamePlace(page, before);
    await page.reload();
    await expectSamePlace(page, before);

    // The bar comes over the last row in the window, which is the one that is tapped.
    const last = (await rowsInWindow(page)).at(-2);
    await tap(page.locator(`[data-row="${last?.id}"]`).getByRole("checkbox"));
    const bar = page.getByRole("region", { name: "Selected titles" });
    // It can end a part of a pixel below the edge.
    await expect(bar).toBeInViewport({ ratio: 0.99 });
    const [row, over] = [
      await page.locator(`[data-row="${last?.id}"]`).boundingBox(),
      await bar.boundingBox(),
    ];
    expect(row && over && row.y + row.height <= over.y + 1).toBe(true);
  });

  test("the overview and the activity with a finger", async ({ page, submon }) => {
    await makeExample(page, submon, ["en", "es", "sv", "da", "ar", "pt", "zh", "he"]);
    await submon.writeThirtyDays();
    await page.goto("/");
    const chart = page.getByRole("slider", { name: "Coverage on a day" });
    await expect(chart).toBeVisible();
    const middle = (place: Locator) =>
      place.evaluate((element) => {
        const { top, bottom } = element.getBoundingClientRect();
        return (top + bottom) / 2;
      });
    const scan = await middle(page.getByRole("button", { name: "Scan now" }));
    expect(Math.abs(scan - (await middle(heading(page, "Overview"))))).toBeLessThan(12);
    // The keyboard goes from the top to the bottom.
    const inHead = page.locator(".overview").locator("button, select");
    expect(await inHead.evaluateAll((all) => all.map((each) => each.tagName))).toEqual(["BUTTON", "SELECT"]);
    await look(page, "28-overview");
    const today = await chart.getAttribute("aria-valuetext");
    await chart.tap({ position: { x: 180, y: 120 } });
    await expect(chart).not.toHaveAttribute("aria-valuetext", today ?? "");
    await expect(page.locator(".on-day")).not.toHaveText("Last recorded");
    if (PICTURES) await photograph(page, `${PICTURES}/phone-32-overview-on-a-day-390.png`);
    await tap(page.getByRole("link", { name: /^English, movies: \d+ missing$/ }));
    await expect(heading(page, "Library")).toBeVisible();

    await tap(page.getByRole("link", { name: "Activity" }));
    await expect(page.locator(".scans > li").first()).toBeVisible();
    await look(page, "29-scans");
    await tap(page.getByRole("link", { name: "History" }));
    const first = page.locator("li.event").first();
    await tap(first.getByRole("button"));
    await expect(first.getByRole("button")).toHaveAttribute("aria-expanded", "true");
    await look(page, "30-history");
    await tap(page.getByRole("button", { name: "Filters" }));
    await page.getByLabel("What").selectOption("Replaced");
    await expect(page.getByRole("button", { name: "Filters, 1 set" })).toBeVisible();
    await look(page, "31-history-filters");
  });

  test("the map and the profiles with a finger", async ({ page, submon }) => {
    await giveKeyboard(page);
    await makeExample(page, submon, ["en", "es", "sv", "da", "ar", "pt", "zh", "he"]);
    await page.goto("/overview");
    await tap(page.getByRole("link", { name: "Coverage" }));
    const season = page.getByRole("button", { name: /Łódź.*, season 3, \d+ of 5 missing/ });
    await expect(season).toBeVisible();
    await look(page, "33-coverage");
    await tap(page.getByRole("button", { name: "Filters" }));
    await expect(page.getByLabel("Show")).toBeVisible();
    await look(page, "34-coverage-filters");
    await tap(season);
    const sheet = page.getByRole("dialog", { name: /Łódź.*, season 3/ });
    await expect(sheet.getByRole("listitem")).toHaveCount(5);
    await tap(sheet.getByRole("button", { name: /^2 Two in one/ }));
    await expect(sheet.locator("dt")).toHaveCount(8);
    await look(page, "35-coverage-season");
    await tap(sheet.getByRole("button", { name: "Close" }));
    await expect(sheet).toHaveCount(0);
    await expect(season).toBeFocused();
    await tap(season);
    await page.touchscreen.tap(180, 40);
    await expect(sheet).toHaveCount(0);
    await tap(season);
    await tap(sheet.getByRole("button", { name: /^2 Two in one/ }));
    await tap(sheet.getByRole("link", { name: "Open the episode" }));
    await expect(page.getByRole("button", { name: "Episode 2", exact: true })).toBeVisible();
    await page.goBack();
    await tap(page.getByRole("link", { name: "Movies" }));
    await expect(page.getByRole("button", { name: /^.?2000s/ })).toBeVisible();
    await look(page, "36-coverage-movies");

    await tap(page.getByRole("link", { name: "Profiles" }));
    await expect(page.locator(".rule")).toHaveCount(8);
    await look(page, "37-profile");
    await tap(page.getByRole("button", { name: "Move Spanish up" }));
    await page.getByLabel("Arabic: when").selectOption("Not when spoken");
    await tap(page.getByRole("button", { name: /^Spanish: All 3/ }));
    await tap(page.getByRole("checkbox", { name: "European Spanish" }));
    await expect(page.getByRole("button", { name: "Save changes" })).toBeInViewport();
    await expect(page.getByRole("heading", { name: "Missing if you save" })).toBeVisible();
    await expect(page.locator(".numbers-of")).toHaveAttribute("aria-busy", "false");
    await look(page, "38-profile-changed");
    await tap(page.getByRole("link", { name: "Overview" }));
    await expect(page.getByRole("dialog", { name: "Leave without saving?" })).toBeInViewport({ ratio: 1 });
    await look(page, "39-profile-leaving");
    await tap(page.getByRole("button", { name: "Cancel" }));
    await tap(page.getByRole("button", { name: "Save changes" }));
    await expect(page.getByText("Saved.")).toBeVisible();
    await tap(page.getByRole("link", { name: "Preferences" }));
    await look(page, "40-profile-preferences");
    await tap(page.getByRole("link", { name: "Name and use" }));
    await page.getByLabel("Library folder").selectOption("Films");
    await page.getByLabel("Folder in it").fill("Classics");
    await tap(page.getByRole("button", { name: "Add folder" }));
    await expect(page.getByText("Not saved yet")).toBeVisible();
    await look(page, "41-profile-use");
    for (const [width, height, keyboard] of [
      [390, 844, 336],
      [844, 390, 200],
    ] as const) {
      await page.setViewportSize({ width, height });
      for (const tab of ["Languages", "Preferences", "Name and use"]) {
        await tap(page.getByRole("link", { name: tab }));
        for (const covered of [0, keyboard]) {
          await openKeyboard(page, covered);
          await expectFieldsUncovered(page, covered);
          if (PICTURES)
            await photograph(page, `${PICTURES}/phone-41-${tab.slice(0, 4)}-${width}-${covered}.png`, false);
        }
        await openKeyboard(page, 0);
      }
    }
    await page.setViewportSize({ width: 390, height: 844 });
    await tap(page.getByRole("button", { name: "Discard" }));
    await tap(page.getByRole("link", { name: "New profile" }));
    await page.getByLabel("Name").fill("Kids");
    await look(page, "42-profile-new");
  });

  test("a link goes to its episode in a season of 800, and a reload stays there", async ({
    page,
    submon,
  }) => {
    await makeExample(page, submon);
    await makeLongSeason(page, 800);
    const button = page.getByRole("button", { name: "Episode 700", exact: true });
    const top = () => button.evaluate((each) => Math.round(each.getBoundingClientRect().top));
    const table = page.getByRole("table", { name: "Episodes" });
    await page.goto("/library/1?open=1&episodes=700#700");
    await expect(button).toBeFocused();
    await expect(table).toHaveAttribute("aria-busy", "false");
    await expect(button).toBeInViewport();
    await button.evaluate(() => scrollBy(0, -150));
    const before = await top();
    await page.reload();
    await expect(table).toHaveAttribute("aria-busy", "false");
    // The browser scrolls by whole pixels, and rows end between them.
    await expect.poll(async () => Math.abs((await top()) - before)).toBeLessThanOrEqual(1);
  });
});

test.describe("subtitles for new videos", () => {
  test.use({ options: { hasExample: true, is_quick: true } });

  test("switched on, answered and followed with a finger", async ({ page, submon }) => {
    await submon.let("ask about each new video");
    await submon.let("have no subtitles");
    await makeExample(page, submon, ["en", "es"]);
    await allowDownloads(page, "series");
    await page.goto("/settings/libraries");
    const itself = page.getByLabel("Get subtitles for new videos by itself").last();
    await tap(itself);
    await expect(itself).toBeChecked();
    await look(page, "40-libraries");
    await page.goto("/settings/providers");
    await page
      .getByLabel("Keep for downloads by hand, on each site that says what is left")
      .selectOption("None");
    await expect(page.getByText("Saved")).toBeVisible();
    await look(page, "41-provider");
    await submon.let("add episode 5");
    await expect(async () => {
      await page.goto("/overview");
      await expect(page.getByText(/^1 new video in/)).toBeVisible({ timeout: 2_000 });
    }).toPass({ timeout: 90_000 });
    await look(page, "42-question");
    await page.goto("/activity?tab=downloads");
    await look(page, "43-question-activity");
    await tap(page.getByRole("button", { name: /^Get subtitles in/ }));
    const list = page.locator(".batches > li").first();
    await expect(list).toContainText("1 not found yet", { timeout: 90_000 });
    await look(page, "44-list");
    await tap(list.getByRole("link", { name: /New videos in/ }));
    await expect(page.getByText(/^Tries again/)).toBeVisible();
    await look(page, "45-items");
  });
});

test.describe("as at home", () => {
  test.skip(!PICTURES, "Only for its pictures.");
  test.use({ options: { hasHousehold: true } });

  test("the screens of a home", async ({ page, submon }) => {
    test.setTimeout(900_000);
    await makeHousehold(page, submon);
    const see = async (name: string, address: string, ready: string) => {
      await page.goto(address);
      await expect(page.locator(ready).first()).toBeVisible();
      await page.waitForLoadState("networkidle");
      await look(page, `home-${name}`);
    };
    await see("01-overview", "/overview", ".stack");
    await see("02-library-movies", "/library?kind=movie", "tbody tr");
    await see("03-library-series", "/library?kind=series", "tbody tr");
    await see("04-coverage-series", "/coverage?kind=series&lang=es", ".band");
    await tap(page.locator("button.run").first());
    await tap(page.getByRole("dialog").locator("li button").nth(2));
    await expect(page.getByRole("dialog").locator("dt")).toHaveCount(3);
    await look(page, "home-05-coverage-season");
    await see("06-coverage-movies", "/coverage?kind=movie&lang=es", ".band");
    await see("07-profile", "/profiles", ".rule");
    await see("08-profile-of-the-children", "/profiles/2?tab=use", ".place");
    await see("09-history", "/activity?tab=history", "li.event");
    await see("10-review", "/review", ".review > li");
    await see("11-libraries", "/settings/libraries", ".root");
  });
});

test.describe("the menu of a row", () => {
  test.use({ options: { hasExample: true, has_speech: true } });

  test("from the bottom of the screen, and to a clip in two taps", async ({ page, submon }) => {
    await submon.let("put an early text beside Winter Light");
    await makeExample(page, submon);
    const menu = page.getByRole("dialog");
    await page.goto("/library?kind=movie");
    await expect(moreFor(page, "Winter Light")).toBeVisible();
    const sizes = [320, 375, 390].map((width) => ({ width, height: 700 }));
    for (const size of sizes) {
      await page.setViewportSize(size);
      await expectTouchable(page);
      await expectNoSidewaysScrolling(page);
      await tap(moreFor(page, "Winter Light"));
      await expect(page.getByRole("menuitem")).toHaveCount(4);
      await expectTouchable(page);
      await expectNoSidewaysScrolling(page);
      const box = await menu.boundingBox();
      expect(box?.width).toBe(size.width);
      expect((box?.y ?? 0) + (box?.height ?? 0)).toBeCloseTo(size.height, 0);
      if (PICTURES) await photograph(page, `${PICTURES}/phone-60-menu-${size.width}.png`, false);
      // Beside it, where a row of the list is.
      await page.touchscreen.tap(size.width / 2, 250);
      await expect(menu).toHaveCount(0);
      expect(new URL(page.url()).pathname).toBe("/library");
      await expect(page.locator(".titles input:checked")).toHaveCount(0);
    }
    await tap(moreFor(page, "Winter Light"));
    await expectAccessible(page);
    const frame = () =>
      page.locator("[role=menuitem]:focus").evaluate((it) => getComputedStyle(it).outlineStyle);
    expect(await frame()).toBe("none");
    await page.keyboard.press("ArrowDown");
    expect(await frame()).toBe("solid");
    await page.keyboard.press("Escape");
    await expect(moreFor(page, "Winter Light")).toBeFocused();
    await page.keyboard.press("Enter");
    await expect.poll(frame).toBe("solid");
    await tap(page.getByRole("menuitem", { name: "Watch" }));
    const button = (name: string) => menu.getByRole("button", { name, exact: true });
    await expect(button("Pause").or(button("Play"))).toBeVisible({ timeout: 60_000 });
    await expectTouchable(page);
    if (PICTURES) await photograph(page, `${PICTURES}/phone-61-menu-watch.png`, false);
    const choice = menu.getByRole("combobox", { name: "Subtitle" });
    for (const [label, words] of [
      ["Spanish", "Text as it was timed"],
      ["English", "This subtitle is inside the video, which SubMon does not change."],
    ] as const) {
      await choice.selectOption({ label });
      await expect(menu.getByText(words)).toBeVisible();
      for (const size of sizes) {
        await page.setViewportSize(size);
        await expectTouchable(page);
        await expectNoSidewaysScrolling(page);
        if (PICTURES) await photograph(page, `${PICTURES}/phone-64-watch-${label}-${size.width}.png`, false);
      }
    }
    await page.setViewportSize({ width: 320, height: 700 });
    await choice.evaluate((select: HTMLSelectElement) => {
      for (const option of select.options) option.text = "A name of a video that is long. ".repeat(4);
    });
    expect(await menu.evaluate((it) => it.scrollWidth - it.clientWidth)).toBe(0);
    await tap(button("Close"));

    await page.goto("/library?kind=series");
    await tap(page.getByRole("link", { name: "Łódź" }).first());
    const episode = page.getByRole("button", { name: /^More for \W*Episode/ }).first();
    for (const size of sizes) {
      await page.setViewportSize(size);
      await expect(episode).toBeVisible();
      await expectTouchable(page);
      await expectNoSidewaysScrolling(page);
      if (PICTURES) await photograph(page, `${PICTURES}/phone-62-menu-episodes-${size.width}.png`, false);
    }
    await tap(episode);
    await expect(menu).toBeVisible();
    await expect(page.locator("tr.details")).toHaveCount(0);
  });
});

test.describe("watching", () => {
  test.use({ options: { hasExample: true, has_speech: true } });

  test("a subtitle on its video, moved with a finger", async ({ page, submon }) => {
    await makeExample(page, submon);
    await allowDownloads(page, "movie");
    await openWinterLight(page);
    await askAbout(page, "LIKELY-CORRECTION");
    const open = page.locator(".download").getByRole("button", { name: "Watch" });
    await open.scrollIntoViewIfNeeded();
    const before = await page.evaluate(() => scrollY);
    await tap(open);
    const window = page.getByRole("dialog");
    await expect(window).toBeVisible();
    await tap(page.getByRole("button", { name: "Close", exact: true }));
    await expect(window).toHaveCount(0);
    expect(await page.evaluate(() => scrollY)).toBe(before);
    await expect(open).toBeFocused();
    await tap(open);
    const button = (name: string) => window.getByRole("button", { name, exact: true });
    await expect(button("Pause").or(button("Play"))).toBeVisible({ timeout: 60_000 });
    if (await button("Play").isVisible()) await tap(button("Play"));
    const at = () => page.locator("video").evaluate((video: HTMLVideoElement) => video.currentTime);
    const began = await at();
    await expect.poll(at).toBeGreaterThan(began + 2);
    await expect(window.locator(".shown p").first()).toBeVisible({ timeout: 20_000 });
    await tap(button("1 s later"));
    await tap(button("Later"));
    await expect(window.getByRole("status").filter({ hasText: "later" })).toBeVisible();
    for (const [width, height] of [
      [390, 844],
      [375, 667],
    ] as const) {
      await page.setViewportSize({ width, height });
      await expectTouchable(page);
      await expectNoSidewaysScrolling(page);
      expect(await window.evaluate((it) => it.scrollHeight - it.clientHeight)).toBeLessThanOrEqual(0);
      const box = await window.boundingBox();
      expect(box?.x).toBeGreaterThanOrEqual(12);
      expect(box?.y).toBeGreaterThanOrEqual(12);
      expect((box?.y ?? 0) + (box?.height ?? 0)).toBeLessThanOrEqual(height - 12);
      for (const colorScheme of ["light", "dark"] as const) {
        await page.emulateMedia({ colorScheme });
        await expectAccessible(page);
        if (PICTURES) await photograph(page, `${PICTURES}/phone-50-watch-${width}-${colorScheme}.png`, false);
      }
    }
    await page.setViewportSize({ width: 844, height: 390 });
    await button("Close").scrollIntoViewIfNeeded();
    await expectTouchable(page);
    await expectNoSidewaysScrolling(page);
    await tap(button("Close"));
    await expect(open).toBeVisible();
  });
});
