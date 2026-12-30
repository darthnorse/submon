import { mkdirSync, writeFileSync } from "node:fs";
import type { Locator, Page } from "@playwright/test";
import {
  expect,
  expectAccessible,
  expectFilled,
  expectNoSidewaysScrolling,
  expectSamePlace,
  heading,
  makeExample,
  PICTURES,
  photograph,
  rowsInWindow,
  search,
  send,
  takeAway,
  test,
  untilIdle,
  want,
} from "./submon";

test.use({ options: { hasExample: true } });
test.setTimeout(120_000);

const searched = (page: Page) => page.getByRole("button", { name: /^Search:/ });
const chosen = (page: Page) => page.locator("tr[aria-selected=true]");
const inspector = (page: Page) => page.getByRole("complementary", { name: "Selected title" });
/** The heading has the name of the title apart from its surroundings, for right-to-left ones. */
const titled = (page: Page, name: string) => page.getByRole("heading", { level: 1 }).getByText(name);
const lane = (page: Page, name: string) =>
  page
    .getByRole("list", { name: "Subtitles along the running time" })
    .getByRole("listitem")
    .filter({
      has: page.getByText(name, { exact: true }),
    });

const middleOf = (box?: { y: number; height: number } | null) => (box ? box.y + box.height / 2 : Number.NaN);

async function openTitle(page: Page, query: string, name = query) {
  await page.goto(`/library?q=${encodeURIComponent(query)}`);
  await page.getByRole("link", { name, exact: true }).first().click();
  await expect(titled(page, name)).toBeVisible();
}

test("a movie is found, and shows what it has and what is missing", async ({ page, submon }) => {
  await makeExample(page, submon);
  await page.goto("/");
  await expect(heading(page, "Overview")).toBeVisible();
  await page.getByRole("link", { name: "Library" }).click();
  await expect(heading(page, "Library")).toBeFocused();
  await expect(page.getByRole("link", { name: "Library" })).toHaveAttribute("aria-current", "page");
  await search(page, "die h");
  await expect(page.getByRole("row")).toHaveCount(2);
  await expect(inspector(page)).toContainText("DanishMissing");
  await search(page, "amelie");
  await expect(inspector(page)).toContainText("Amélie");
  await search(page, "die h");
  await page.getByRole("link", { name: "Die Hard" }).first().click();
  await expect(titled(page, "Die Hard")).toBeVisible();
  await expect(page).toHaveTitle("Die Hard (1988), SubMon");

  await expect(lane(page, "English")).toContainText("Inside the video");
  await expect(lane(page, "Latin American Spanish")).toContainText("Inside the video, as pictures");
  await expect(lane(page, "Swedish").getByRole("img")).toHaveAccessibleName(/^Swedish: 40 lines from 0:05/);
  await expect(lane(page, "Danish")).toContainText("Missing");
  const rows = page.getByRole("table").getByRole("row");
  // Below a text is one for what can be done with it.
  await expect(rows).toHaveCount(6);
  await expect(rows.nth(1)).toContainText("English");
  await expect(rows.nth(2).getByRole("button")).toHaveText(/^Watch \W*English\W* inside the video$/);
  await expect(rows.nth(3)).toContainText("Latin American SpanishSpanish (Latin America)");
  await expect(rows.nth(3)).toContainText("PGS, pictures");
  await expect(rows.nth(4)).toContainText("Die Hard (1988).sv.srt");
  await expect(rows.nth(4)).toContainText("Text and file name agree");
  await expect(rows.nth(4).getByRole("cell").last()).toHaveText("Swedish");
  await expect(rows.nth(5)).toContainText("Check timing");
  const imdb = page.getByRole("link", { name: "IMDb" });
  await expect(imdb).toHaveAttribute("rel", "noopener noreferrer");
});

test("a title is found from every page, with the keyboard", async ({ page, submon }) => {
  await makeExample(page, submon);
  await page.goto("/overview");
  const field = page.getByRole("combobox", { name: "Find a title" });
  const options = page.getByRole("listbox", { name: "Titles" }).getByRole("option");
  await expect(field).toBeVisible();
  const start = page.getByRole("button", { name: "Scan now" });
  await start.focus();
  await page.keyboard.press("/");
  await expect(field).toBeFocused();
  await page.keyboard.type("a");
  await expect(options).toHaveCount(9);
  await page.keyboard.press("ArrowDown");
  await expect(options.first()).toHaveAttribute("aria-selected", "true");
  await expectAccessible(page);
  if (PICTURES)
    for (const colorScheme of ["dark", "light"] as const) {
      await page.emulateMedia({ colorScheme });
      await photograph(page, `${PICTURES}/50-search-1440-${colorScheme}.png`, false);
    }
  await page.keyboard.press("Escape");
  await expect(start).toBeFocused();
  await expect(options).toHaveCount(0);

  await page.keyboard.press("Control+k");
  await page.keyboard.type("a");
  await expect(options).toHaveCount(9);
  await page.mouse.click(200, 700);
  await expect(options).toHaveCount(0);
  await expect(start).toBeFocused();

  await page.keyboard.press("Meta+k");
  await page.keyboard.type("zzz");
  await expect(page.getByText("Nothing is called")).toBeVisible();
  await field.fill("die h");
  await expect(options.first()).toContainText("Die Hard");
  await expect(options.first().getByRole("img", { name: "Danish: missing" })).toBeVisible();
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("Enter");
  await expect(titled(page, "Die Hard")).toBeVisible();
  await expect(page.getByRole("heading", { level: 1 })).toBeFocused();
  for (const width of [1440, 1030, 1020, 900, 840, 710, 700, 640, 320]) {
    await page.setViewportSize({ width, height: 800 });
    const apart = async () => {
      const [brand, settings] = await Promise.all(
        [page.locator(".brand"), page.locator('.bar nav[aria-label="Settings"]')].map((each) =>
          each.boundingBox(),
        ),
      );
      return Math.abs(middleOf(brand) - middleOf(settings));
    };
    // The field to search becomes a button a moment after the window is narrower.
    await expect.poll(apart, `at ${width}`).toBeLessThan(2);
    await expectNoSidewaysScrolling(page);
    if (PICTURES) await photograph(page, `${PICTURES}/51-bar-${width}.png`, false);
  }
});

test("filters, row and place survive a reload and the way back", async ({ page, submon }) => {
  await makeExample(page, submon);
  await page.goto("/library");
  await page.getByLabel("Language").selectOption("Danish");
  await page.getByRole("combobox", { name: "Subtitles" }).selectOption("Missing");
  await expect(page).toHaveURL(/show=missing/);
  await expect(page.locator(".old")).toHaveCount(0);
  await chosen(page).focus();
  for (let step = 0; step < 30; step += 1) await page.keyboard.press("ArrowDown");
  await expect(chosen(page)).toBeFocused();
  await expect(chosen(page)).toHaveAttribute("aria-rowindex", "32");
  const name = (await chosen(page).getByRole("link").textContent()) ?? "";
  await expect(inspector(page)).toContainText(name);
  await expect(page).toHaveURL(new RegExp(`selected=${await chosen(page).getAttribute("data-row")}$`));
  const before = await rowsInWindow(page);
  expect(before[0]?.number).toBeGreaterThan(1);

  const same = async () => {
    await expect(chosen(page)).toContainText(name);
    await expect(page.getByLabel("Language")).toHaveValue("da");
    await expect(page.getByRole("combobox", { name: "Subtitles" })).toHaveValue("missing");
    await expectSamePlace(page, before);
  };
  await page.reload();
  await same();
  await chosen(page).focus();
  await page.keyboard.press("Enter");
  await expect(titled(page, name)).toBeVisible();
  await page.goBack();
  await same();

  await search(page, "nothing has this name");
  await expect(page.getByText("Nothing here matches.")).toBeVisible();
  await page.getByRole("link", { name: "Show everything" }).click();
  await expect(searched(page)).toHaveCount(0);
  await expect(page.locator(".total").getByText("46 titles")).toBeVisible();
  await page.getByRole("link", { name: "Series 1" }).click();
  await expect(page.getByText("1 title with 16 episodes")).toBeVisible();
});

test("by keyboard: from the filters to a title and back", async ({ page, submon }) => {
  await makeExample(page, submon);
  await page.goto("/library?q=die+hard");
  await expect(chosen(page)).toBeVisible();
  await searched(page).focus();
  // The end of the search, three selects, the scan, two tabs, the box for all, and then the one row that is chosen.
  for (let step = 0; step < 8; step += 1) await page.keyboard.press("Tab");
  await expect(page.getByRole("columnheader").getByRole("checkbox")).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(chosen(page)).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { level: 1 })).toBeFocused();
});

test("on a phone a row opens its page, and nothing scrolls sideways", async ({ page, submon }) => {
  await makeExample(page, submon);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/library?q=die+hard");
  const row = page.getByRole("row", { name: /Die Hard/ });
  await expect(row.getByRole("img", { name: "Danish: missing" })).toBeVisible();
  await expect(inspector(page)).toBeHidden();
  await expectNoSidewaysScrolling(page);
  await row.click({ position: { x: 340, y: 10 } });
  await expect(titled(page, "Die Hard")).toBeVisible();
  await expect(lane(page, "Swedish").getByRole("img")).toBeVisible();
  await expectNoSidewaysScrolling(page);

  await page.goto("/library");
  const low = page.getByRole("link", { name: "Paper Boats Returns" });
  await low.scrollIntoViewIfNeeded();
  const scrolled = () => page.evaluate(() => window.scrollY);
  const before = await scrolled();
  expect(before).toBeGreaterThan(300);
  await low.click();
  await expect(titled(page, "Paper Boats Returns")).toBeVisible();
  expect(await scrolled()).toBe(0);
  await page.goBack();
  await expect(low).toBeInViewport();
  expect(Math.abs((await scrolled()) - before)).toBeLessThan(5);
});

test("the table can be read with one language, with eight, and with two profiles", async ({
  page,
  submon,
}) => {
  await makeExample(page, submon, ["sv"]);
  await page.goto("/library");
  const headers = page.getByRole("columnheader");
  await expect(headers).toHaveText(["", "Title", "Swedish"]);
  await want(page, ["sv", "en", "es", "da", "fi", "nb", "he", "ar"]);
  await untilIdle(page);
  await page.reload();
  await expect(headers).toHaveText(["", "Title", "Subtitles"]);
  await expect(page.getByRole("list", { name: "Legend" })).toContainText("Missing");
  await want(page, ["sv", "en"]);
  const [profile] = (await (await page.request.get("/api/v1/profiles")).json()).items;
  const rules = [{ language: "da", choices: ["da"], required: true, unless_audio: false }];
  const other = await send(page, "POST", "/profiles", { ...profile, name: "Danish only", rules });
  await openTitle(page, "Die Hard");
  await page.getByLabel("Profile").selectOption("Danish only");
  await expect(page.getByText("Danish only, chosen for this title, with Danish")).toBeVisible();
  await expect(lane(page, "Danish")).toBeVisible();
  await expect(lane(page, "English")).toBeHidden();
  await page.goto("/library");
  await expect(headers).toHaveText(["", "Title", "Subtitles", "Profile"]);
  await page.getByLabel("Profile").selectOption("Danish only");
  await expect(headers).toHaveText(["", "Title", "Danish", "Profile"]);
  await expect(page.getByText("1 title", { exact: true }).last()).toBeVisible();
  expect(page.url()).toContain(`profile=${other.id}`);
  await openTitle(page, "Die Hard");
  await page.getByLabel("Profile").selectOption("As set for its folder");
  await expect(page.getByText("used where none is set, with Swedish, English")).toBeVisible();
});

test("a profile for several movies, with the keyboard and the mouse", async ({ page, submon }) => {
  await makeExample(page, submon);
  const [family] = (await (await page.request.get("/api/v1/profiles")).json()).items;
  const rules = [{ language: "da", choices: ["da"], required: true, unless_audio: false }];
  await send(page, "POST", "/profiles", { ...family, name: "Danish only", rules });
  await page.goto("/library");
  const number = page.getByRole("region", { name: "Selected titles" }).locator("p").first();
  const rows = page.locator("tbody tr");
  const bar = page.locator(".picks");
  await expect(rows.first()).toBeVisible();
  await expect(bar).toHaveCount(0);
  for (const colorScheme of ["dark", "light"] as const) {
    await page.emulateMedia({ colorScheme });
    if (PICTURES) await photograph(page, `${PICTURES}/49-boxes-1440-${colorScheme}.png`, false);
  }
  // Beside the box, at the edge of its cell.
  await rows
    .nth(1)
    .locator("td")
    .first()
    .click({ position: { x: 2, y: 2 } });
  await rows
    .nth(3)
    .getByRole("checkbox")
    .click({ modifiers: ["Shift"] });
  await expect(number).toHaveText("3 selected");
  expect(await page.evaluate(() => getSelection()?.toString())).toBe("");
  await expect(rows.nth(3)).toBeFocused();
  await page.keyboard.press("Shift+ArrowDown");
  await page.keyboard.press("Shift+ArrowDown");
  await expect(number).toHaveText("5 selected");
  await page.keyboard.press("Space");
  await expect(number).toHaveText("4 selected");
  // The row with the focus is never below the bar.
  await page.keyboard.press("End");
  const [low, begin] = [await rows.last().boundingBox(), await bar.boundingBox()];
  expect(low && begin && low.y + low.height <= begin.y).toBe(true);
  await expectAccessible(page);
  await page.emulateMedia({ colorScheme: "dark" });
  await expectAccessible(page);
  await expectNoSidewaysScrolling(page);
  if (PICTURES) await photograph(page, `${PICTURES}/47-selected-1440-dark.png`, false);
  await page.emulateMedia({ colorScheme: "light" });
  if (PICTURES) await photograph(page, `${PICTURES}/47-selected-1440-light.png`, false);
  await page.getByLabel("Profile to set").selectOption("Danish only");
  await page.getByRole("button", { name: "Set profile" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText("4 titles get another profile.")).toBeVisible();
  if (PICTURES) await photograph(page, `${PICTURES}/48-set-1440-light.png`, false);
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await expect(number).toHaveText("4 selected");

  // Escape after a refusal, while the numbers are asked for again, only closes the dialog.
  const api = "**/api/v1/titles/profile";
  let show = () => {};
  const held = new Promise<void>((resolve) => {
    show = resolve;
  });
  await page.getByRole("button", { name: "Set profile" }).click();
  await expect(dialog.getByText("4 titles get another profile.")).toBeVisible();
  await page.route(`${api}/preview`, async (route) => {
    await held;
    await route.continue();
  });
  await page.route(api, async (route) => {
    const body = { ...route.request().postDataJSON(), seen: "something else" };
    await route.continue({ postData: JSON.stringify(body) });
  });
  const again = page.waitForRequest(`${api}/preview`);
  await dialog.getByRole("button", { name: "Set profile" }).focus();
  await page.keyboard.press("Enter");
  await again;
  await expect(dialog.getByRole("button", { name: "Setting…" })).toBeFocused();
  show();
  await expect(dialog.getByRole("alert")).toContainText("These are other titles by now.");
  await expect(dialog.getByRole("button", { name: "Set profile" })).toBeFocused();
  await page.evaluate(() => (document.activeElement as HTMLElement).blur());
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await expect(number).toHaveText("4 selected");
  await page.unrouteAll();

  await page.getByRole("button", { name: "Set profile" }).click();
  await dialog.getByRole("button", { name: "Set profile" }).click();
  await expect(page.getByText("is set for 4 titles.")).toBeInViewport();
  await expect(bar).toHaveCount(0);
  await expect(page.getByRole("grid")).toBeFocused();
  await expect(rows.nth(1)).toContainText("Danish only", { timeout: 30_000 });
  // The bar comes when the lowest row in sight is ticked, and does not cover it.
  await rows.last().focus();
  await page.keyboard.press("Space");
  await expect(number).toHaveText("1 selected");
  const [last, top] = [await rows.last().boundingBox(), await bar.boundingBox()];
  expect(last && top && last.y + last.height <= top.y).toBe(true);
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/library\/\d+$/);
  await page.goto("/activity?tab=history&kind=profile_picked");
  await expect(page.locator("li.event")).toHaveCount(4);

  await page.goto("/profiles");
  await page.getByRole("link", { name: "Name and use" }).click();
  await page.getByRole("link", { name: "Choose it for single titles" }).click();
  await expect(heading(page, "Library")).toBeVisible();
});

/** The least contrast of any text here with any point of what is behind it. */
async function leastContrast(page: Page, area: Locator) {
  const colors = await area.evaluate((element) =>
    [element, ...element.querySelectorAll("*")]
      .filter((each) => [...each.childNodes].some((node) => node.nodeType === 3 && node.textContent?.trim()))
      .filter((each) => !each.closest("select, .hidden"))
      .map((each) => getComputedStyle(each).color),
  );
  const clip = await area.boundingBox();
  if (!clip || colors.length === 0) throw new Error("Nothing is written there.");
  await area.evaluate((element: HTMLElement) => element.style.setProperty("visibility", "hidden"));
  const picture = (await page.screenshot({ clip, fullPage: true })).toString("base64");
  await area.evaluate((element: HTMLElement) => element.style.removeProperty("visibility"));
  // The security policy of SubMon allows no picture from elsewhere, so another page looks at it.
  const other = await page.context().newPage();
  const least = await other.evaluate(
    async ([data, texts]) => {
      const bytes = Uint8Array.from(atob(data), (letter) => letter.charCodeAt(0));
      const bitmap = await createImageBitmap(new Blob([bytes], { type: "image/png" }));
      const canvas = new OffscreenCanvas(bitmap.width, bitmap.height).getContext("2d");
      if (!canvas) throw new Error("no canvas");
      const luminances = (width: number, height: number) => {
        const { data: pixels } = canvas.getImageData(0, 0, width, height);
        const linear = (at: number) => {
          const value = (pixels[at] ?? 0) / 255;
          return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
        };
        const each = Array.from({ length: width * height }, (_, n) => n * 4);
        return each.map((at) => 0.2126 * linear(at) + 0.7152 * linear(at + 1) + 0.0722 * linear(at + 2));
      };
      canvas.drawImage(bitmap, 0, 0);
      const behind = luminances(bitmap.width, bitmap.height).sort((a, b) => a - b);
      const grounds = [behind[0] ?? 0, behind.at(-1) ?? 0];
      const written = texts.map((color) => {
        canvas.fillStyle = color;
        canvas.fillRect(0, 0, 1, 1);
        return luminances(1, 1)[0] ?? 0;
      });
      const contrast = (a: number, b: number) => (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
      return Math.min(...written.flatMap((text) => grounds.map((ground) => contrast(text, ground))));
    },
    [picture, colors] as const,
  );
  await other.close();
  return least;
}

test("a header can be read on any picture, and nothing moves when one comes", async ({ page, submon }) => {
  await makeExample(page, submon);
  for (const [query, kind] of [
    ["White", "movie"],
    ["Black", "movie"],
    ["Łódź", "series"],
  ] as const) {
    let show = () => {};
    const held = new Promise<void>((resolve) => {
      show = resolve;
    });
    const pictures = /\/api\/v1\/titles\/\d+\/(poster|background)/;
    await page.route(pictures, async (route) => {
      await held;
      await route.continue();
    });
    await page.goto(`/library?kind=${kind}&q=${encodeURIComponent(query)}`);
    await page.getByRole("link", { name: query, exact: true }).first().click();
    const about = page.locator(".about");
    await expect(titled(page, query)).toBeVisible();
    await expect(about.getByLabel("Profile").or(about.getByText("used where none is set"))).toBeVisible();
    const places = () =>
      page.evaluate(() =>
        [
          ...document.querySelectorAll(
            "header.title-head, .poster, .named > *, .about > *, .video, .title-head + *",
          ),
        ].map((each) => JSON.stringify(each.getBoundingClientRect())),
      );
    const before = await places();
    show();
    await page.waitForFunction(() =>
      [...document.querySelectorAll<HTMLImageElement>(".title-head img")].every(
        (image) => image.naturalWidth > 0,
      ),
    );
    expect(await places()).toEqual(before);
    await page.unroute(pictures);
    for (const width of [1440, 390]) {
      await page.setViewportSize({ width, height: 900 });
      // The bar follows a moment later, and is not as high with one as with the other.
      await expect(
        page.getByRole(width === 390 ? "button" : "combobox", { name: "Find a title" }),
      ).toBeVisible();
      const box = async (part: string) => {
        const found = await page.locator(`.title-head ${part}`).boundingBox();
        if (!found) throw new Error(`${part} is not shown.`);
        return { ...found, end: found.y + found.height };
      };
      const [picture, poster, below] = [await box(".background"), await box(".poster"), await box(".about")];
      expect(picture.width).toBe(width);
      expect(picture.end).toBeGreaterThan(poster.end);
      if (width === 390) expect(picture.end).toBeLessThan(below.y);
      else expect(picture.end).toBeGreaterThan(below.end);
      for (const colorScheme of ["light", "dark"] as const) {
        await page.emulateMedia({ colorScheme });
        for (const part of [page.locator(".named"), about]) {
          expect(await leastContrast(page, part), `${query} ${width} ${colorScheme}`).toBeGreaterThanOrEqual(
            4.5,
          );
        }
      }
    }
    await page.setViewportSize({ width: 1440, height: 900 });
  }
  await openTitle(page, "Die Hard");
  await expect(page.locator(".title-head img")).toHaveCount(0);
});

test("a title is only text, whatever is in it, and names keep their direction", async ({ page, submon }) => {
  await makeExample(page, submon);
  await openTitle(page, "<img", '<img src=x onerror="document.title=1">');
  await expect(page.locator("main img")).toHaveCount(0);
  await page.goto("/library?q=ואלס");
  const row = page.getByRole("row", { name: /ואלס/ });
  const name = await row.getByRole("link").boundingBox();
  const year = await row.getByText("2008").boundingBox();
  expect(name && year && name.x + name.width <= year.x).toBe(true);
});

test("a folder that is away is named, and nothing is said about what is in it", async ({ page, submon }) => {
  await makeExample(page, submon);
  await takeAway(page, submon);
  await page.goto("/library");
  const away = page.getByRole("main").getByText("Films is not available", { exact: false }).first();
  await expect(away).toBeVisible();
  await expect(page.getByRole("grid")).toContainText("Folder not available");
  await expect(page.getByRole("grid").getByText("Missing")).toHaveCount(0);
  await page.goto("/library?show=missing");
  await expect(page.getByText("Nothing matches in the folders that are available.")).toBeVisible();
  await expect(page.getByText("Nothing here matches.")).toHaveCount(0);
  await page.getByRole("link", { name: "Its settings" }).click();
  await expect(page.getByLabel("Left out")).toBeVisible();

  await openTitle(page, "Partial");
  await expect(page.getByText("went away after the last scan")).toHaveCount(0);
  await expect(page.getByRole("list", { name: "Subtitles along the running time" })).toHaveCount(0);
  await page.getByRole("button", { name: "Read again" }).click();
  await expect(page.getByText("SubMon reads this video once its folder is available.")).toBeVisible();
});

test("without the media server the library opens, and says what waits for it", async ({ page, submon }) => {
  await makeExample(page, submon);
  await submon.switchJellyfinOff();
  mkdirSync(`${submon.files}/films/New (2026)`);
  writeFileSync(`${submon.files}/films/New (2026)/New (2026).mkv`, "new");
  const [root] = (await (await page.request.get("/api/v1/roots")).json()).items;
  await send(page, "POST", "/scans", { root_id: root.id });
  await page.goto("/library");
  await expect(page.getByText("1 new video waits for")).toBeVisible({ timeout: 40_000 });
  await expect(page.getByRole("grid")).toContainText("Amélie");
  await page.getByRole("link", { name: "Media server" }).click();
  await expect(heading(page, "Media server")).toBeVisible();
});

test("a video that could not be read is read again", async ({ page, submon }) => {
  await makeExample(page, submon);
  await openTitle(page, "Partial");
  await expect(page.getByText("Only a part of this video could be read.")).toBeVisible();
  await openTitle(page, "Broken");
  await expect(page.getByText("This video could not be read.")).toBeVisible();
  await page.getByRole("button", { name: "Read again" }).click();
  await expect(page.getByText("SubMon tried again. The result is the same.")).toBeVisible({
    timeout: 20_000,
  });
  await expect(page.getByRole("button", { name: "Read again" })).toBeFocused();
  writeFileSync(`${submon.files}/films/Broken (1999)/Broken (1999).mkv`, "Another text.");
  await page.getByRole("button", { name: "Read again" }).click();
  await expect(page.getByText(/was changed. SubMon scans the folder first/)).toBeVisible();
});

test("a movie with two versions, and one with subtitles of every kind", async ({ page, submon }) => {
  await makeExample(page, submon);
  await openTitle(page, "Versions");
  const cut = page.getByRole("region", { name: "Versions (1982) Theatrical.mkv" });
  await expect(cut.getByRole("img", { name: /^Swedish: 120 lines/ })).toBeVisible();
  await expect(page.getByRole("region", { name: "Versions (1982) Final cut.mkv" })).toContainText(
    "There is a subtitle whose language is not known.",
  );
  await openTitle(page, "Black");
  await expect(lane(page, "Unknown language").getByRole("img")).toBeVisible();
  await expect(page.getByText("The text has more than one language")).toBeVisible();
  await expect(page.getByText("The track has no label")).toBeVisible();
  await expect(page.getByText("English, AAC, commentary")).toBeVisible();
});

/** What a slow computer has, for measuring. */
async function slowDown(page: Page, times: number) {
  const session = await page.context().newCDPSession(page);
  await session.send("Emulation.setCPUThrottlingRate", { rate: times });
  return session;
}

/** How long the longest task of the page took since, and how many took over 50 ms. */
async function watchTasks(page: Page) {
  const tasks = await page.evaluateHandle(() => {
    const took: number[] = [];
    new PerformanceObserver((list) => {
      took.push(...list.getEntries().map(({ duration }) => duration));
    }).observe({ entryTypes: ["longtask"] });
    return took;
  });
  return () => tasks.evaluate((took) => [Math.round(Math.max(0, ...took)), took.length] as const);
}

test("5,000 movies are one list that stays fast", { tag: ["@release", "@speed"] }, async ({
  page,
  submon,
}) => {
  test.setTimeout(400_000);
  await makeExample(page, submon);
  await submon.writeManyTitles();
  // A row grows by a few pixels once the coverage of its title is known.
  await untilIdle(page);
  const session = await slowDown(page, 4);
  const asked: string[] = [];
  page.on("request", (request) => {
    if (request.url().includes("/api/v1/titles?")) asked.push(new URL(request.url()).search);
  });
  const start = Date.now();
  await page.goto("/library?kind=movie");
  await expect(page.locator("[data-row]").first()).toBeVisible();
  console.log(`First rows, with the page: ${Date.now() - start} ms`);
  await expect(page.locator(".total")).toHaveText("5,046 titles");
  const memory = async () => {
    await session.send("HeapProfiler.enable");
    await session.send("HeapProfiler.collectGarbage");
    const { usedSize } = await session.send("Runtime.getHeapUsage");
    return Math.round(usedSize / 1e5) / 10;
  };
  const before = await memory();
  const tasks = await watchTasks(page);
  const seen = new Set((await rowsInWindow(page)).map(({ number }) => number));
  const from = Date.now();
  while (!seen.has(5_046)) {
    const before = (await rowsInWindow(page)).at(-1);
    const by = await page.evaluate(() => {
      const from = scrollY;
      scrollBy(0, 700);
      return scrollY - from;
    });
    await expectFilled(page);
    const now = await rowsInWindow(page);
    for (const { number } of now) seen.add(number);
    // Whatever was loaded meanwhile, the rows moved as far as the page was scrolled.
    const same = now.find(({ id }) => id === before?.id);
    expect(
      Math.abs((same?.top ?? Number.NaN) - (before?.top ?? 0) + by),
      JSON.stringify([before, by, now]),
    ).toBeLessThan(3);
  }
  expect(seen.size).toBe(5_046);
  const [longest, long] = await tasks();
  const rows = await page.locator("[data-row]").count();
  console.log(
    `Through 5,046 titles in ${Date.now() - from} ms: ${asked.length} requests, ${long} tasks over 50 ms, the longest ${longest} ms, ${rows} rows on the page, memory ${before} MB, then ${await memory()} MB`,
  );
  expect(rows).toBeLessThanOrEqual(200);
  expect(asked.length).toBeLessThan(200);

  await page
    .locator("[data-row]")
    .last()
    .click({ position: { x: 300, y: 8 } });
  await page.keyboard.press("Home");
  await expect(chosen(page)).toHaveAttribute("aria-rowindex", "2");
  await expect(chosen(page)).toBeFocused();
  const jump = Date.now();
  await page.keyboard.press("End");
  await expect(chosen(page)).toHaveAttribute("aria-rowindex", "5047");
  await expect(chosen(page)).toBeFocused();
  console.log(`From the first to the last with the End key: ${Date.now() - jump} ms`);
  await page.keyboard.press("ArrowUp");
  await expect(chosen(page)).toHaveAttribute("aria-rowindex", "5046");

  for (const address of [
    "/coverage?kind=series&lang=en",
    "/coverage?kind=movie&lang=en",
    "/review?tab=unmatched",
  ]) {
    const start = Date.now();
    await page.goto(address);
    await expect(page.locator("[data-row]").first()).toBeVisible();
    const first = Date.now() - start;
    const tasks = await watchTasks(page);
    let slowest = 0;
    for (const part of [0.3, 0.6, 1]) {
      const from = Date.now();
      await page.evaluate((to) => scrollTo(0, to * document.documentElement.scrollHeight), part);
      await expectFilled(page);
      slowest = Math.max(slowest, Date.now() - from);
      const at = () => page.evaluate(() => (scrollY + innerHeight) / document.documentElement.scrollHeight);
      // Decades are few, and very different in height.
      expect(Math.abs((await at()) - part)).toBeLessThan(address.includes("movie") ? 0.4 : 0.05);
    }
    const [longest] = await tasks();
    console.log(`${address}: first rows ${first} ms, a jump ${slowest} ms, the longest task ${longest} ms`);
  }
});
