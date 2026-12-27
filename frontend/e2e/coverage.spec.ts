import type { Locator, Page } from "@playwright/test";
import {
  expect,
  expectAccessible,
  expectNoSidewaysScrolling,
  heading,
  makeExample,
  makeLongSeason,
  makeLongShow,
  test,
  untilIdle,
} from "./submon";

test.use({ options: { hasExample: true } });
test.setTimeout(180_000);

const EIGHT = ["en", "es", "sv", "da", "ar", "pt", "zh", "he"];

const band = (page: Page, name: string) =>
  page.locator(".band").filter({ has: page.getByRole("heading", { name, exact: true }) });

async function openMap(page: Page, address: string) {
  await page.goto(address);
  await expect(page.locator(".square").first()).toBeVisible();
}

test("the map by keyboard: from square to square, in and out, and on to the episode", async ({
  page,
  submon,
}) => {
  await makeExample(page, submon);
  await openMap(page, "/coverage?kind=series&lang=sv");
  const show = band(page, "Łódź");
  const at = (name: RegExp) => show.getByRole("button", { name });
  await show.getByRole("link", { name: "Łódź" }).focus();
  await page.keyboard.press("Tab");
  await expect(at(/^Season 1, episode 1:/)).toBeFocused();
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("ArrowRight");
  await expect(at(/^Season 1, episode 3:/)).toBeFocused();
  await page.keyboard.press("End");
  await expect(at(/^Not a known episode/)).toBeFocused();
  await page.keyboard.press("Home");
  for (let step = 0; step < 20; step += 1) {
    if (await at(/^Season 3, episode 1:/).evaluate((each) => each === document.activeElement)) break;
    await page.keyboard.press("ArrowRight");
  }
  await page.keyboard.press("Enter");
  const dialog = page.getByRole("dialog", { name: /^Season 3, episode 1/ });
  await expect(dialog).toBeInViewport({ ratio: 1 });
  await expect(dialog).toContainText("Danish");
  await expect(dialog).toContainText("None was found.");
  await expect(dialog.getByRole("link", { name: "Open the episode" })).toBeFocused();
  await expectAccessible(page);
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await expect(at(/^Season 3, episode 1:/)).toBeFocused();
  await page.keyboard.press("Enter");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("button", { name: "Episode 1", exact: true })).toBeFocused();
  await expect(page.getByRole("button", { name: "Season 3", exact: true })).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  await page.goBack();
  await expect(heading(page, "Coverage")).toBeVisible();
});

test("the map says what its list says, for movies too", async ({ page, submon }) => {
  await makeExample(page, submon);
  await openMap(page, "/coverage?kind=movie&lang=es");
  const missing = await page.locator(".square.shape-missing").count();
  expect(missing).toBeGreaterThan(5);
  const answer = await page.request.get("/api/v1/titles?kind=movie&show=missing&lang=es");
  expect((await answer.json()).total).toBe(missing);
  await band(page, "2000s")
    .getByRole("button", { name: /Amélie/ })
    .click();
  await expect(page.getByRole("dialog")).toContainText("Swedish");
  await page.getByRole("dialog").getByRole("link", { name: "Open the movie" }).click();
  await expect(page.getByRole("heading", { level: 1 })).toContainText("Amélie");
  await page.goBack();
  await page.getByLabel("Show").selectOption("Missing");
  await expect(page.locator(".square.shape-embedded")).toHaveCount(0);
  await expect(page.locator(".square.shape-missing")).toHaveCount(missing);
});

/** As a picture without any color: how bright each pixel of a square is. */
async function lightness(square: Locator) {
  const picture = (await square.screenshot()).toString("base64");
  return square.page().evaluate(async (data) => {
    const bytes = Uint8Array.from(atob(data), (each) => each.charCodeAt(0));
    const image = await createImageBitmap(new Blob([bytes]));
    const canvas = new OffscreenCanvas(image.width, image.height).getContext("2d");
    if (!canvas) throw new Error("no canvas");
    canvas.drawImage(image, 0, 0);
    const { data: pixels } = canvas.getImageData(0, 0, image.width, image.height);
    return Array.from({ length: pixels.length / 4 }, (_, at) => {
      const [red = 0, green = 0, blue = 0] = pixels.slice(at * 4, at * 4 + 3);
      return (0.2126 * red + 0.7152 * green + 0.0722 * blue) / 255;
    });
  }, picture);
}

for (const colorScheme of ["light", "dark"] as const)
  test(`squares are told apart without color, ${colorScheme}`, async ({ page, submon }) => {
    await makeExample(page, submon);
    await makeLongShow(page, 1, 28);
    await page.emulateMedia({ colorScheme });
    await openMap(page, "/coverage?kind=series&lang=es");
    await page.mouse.move(0, 0);
    // Those of the legend are as small as the ones on a phone.
    for (const drawn of [".square", ".legend i"]) {
      const looks: [string, number[]][] = [];
      for (const status of ["embedded", "external", "both", "missing", "unknown"])
        looks.push([status, await lightness(page.locator(`${drawn}.shape-${status}`).first())]);
      for (const [at, [name, one]] of looks.entries())
        for (const [other, two] of looks.slice(at + 1)) {
          const differing = one.filter((value, place) => Math.abs(value - (two[place] ?? 0)) > 0.2).length;
          expect(differing / one.length, `${drawn}: ${name} and ${other}`).toBeGreaterThan(0.04);
        }
    }
  });

test("600 episodes respond within 200 ms on a slow machine", async ({ page, submon }) => {
  await makeExample(page, submon);
  await makeLongShow(page, 6, 100);
  await makeLongSeason(page, 100, 6);
  await openMap(page, "/coverage?kind=series&lang=es");
  await expect(page.locator(".square")).toHaveCount(600);
  await page.locator(".square").nth(250).focus();
  // The answer for the details is there, as for every square but the first of a show.
  await page.keyboard.press("Enter");
  await expect(page.getByRole("dialog")).toContainText("Swedish");
  await page.keyboard.press("Escape");
  const session = await page.context().newCDPSession(page);
  await session.send("Emulation.setCPUThrottlingRate", { rate: 4 });
  /** From the key to the frame that shows what it did. */
  const took = (key: string, done: string) =>
    page.evaluate(
      ([key, done]) =>
        new Promise<number>((resolve) => {
          const from = document.activeElement;
          const begun = performance.now();
          const isDone = () =>
            done === "moved" ? document.activeElement !== from : Boolean(document.querySelector(".popover"));
          if (key === "Enter") (from as HTMLElement).click();
          else from?.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }));
          const look = () =>
            requestAnimationFrame(() =>
              isDone() ? setTimeout(() => resolve(performance.now() - begun)) : look(),
            );
          look();
        }),
      [key, done] as const,
    );
  const middle = (all: number[]) => all.toSorted((a, b) => a - b)[all.length >> 1] ?? Number.NaN;
  const times: Record<string, number[]> = { across: [], down: [], open: [] };
  for (let turn = 0; turn < 5; turn += 1) {
    times.across?.push(await took("ArrowRight", "moved"));
    times.down?.push(await took(turn % 2 ? "ArrowUp" : "ArrowDown", "moved"));
    times.open?.push(await took("Enter", "opened"));
    await page.keyboard.press("Escape");
  }
  for (const [what, all] of Object.entries(times)) {
    console.log(`${what}: ${all.map(Math.round).join(", ")} ms`);
    expect(middle(all), what).toBeLessThan(200);
  }
});

test("eight languages can be read on the map, a title, and in the profile, also on a phone", async ({
  page,
  submon,
}) => {
  await makeExample(page, submon, EIGHT);
  await untilIdle(page);
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 844 });
    await openMap(page, "/coverage?kind=series");
    const language = page.getByLabel("Language");
    expect((await language.locator("option").allTextContents()).slice(4, 7)).toEqual([
      "Arabic",
      "Portuguese",
      "Chinese",
    ]);
    await language.selectOption("Arabic");
    await expect(page).toHaveURL(/lang=ar/);
    await band(page, "Łódź")
      .getByRole("button", { name: /^Season 3, episode 1:/ })
      .click();
    const dialog = page.getByRole("dialog");
    await expect(dialog.locator("dt")).toHaveCount(8);
    await expect(dialog.locator("dt").first()).toHaveText("Arabic");
    await expectAccessible(page);
    await expectNoSidewaysScrolling(page);

    await dialog.getByRole("link", { name: "Open the episode" }).click();
    await expect(page.getByRole("button", { name: "Episode 1", exact: true })).toBeVisible();
    await expectAccessible(page);
    await expectNoSidewaysScrolling(page);

    await page.goto("/profiles");
    const rules = page.locator(".rule");
    await expect(rules).toHaveCount(8);
    await expect(rules.nth(5)).toContainText("Portuguese");
    await expect(rules.nth(5)).toContainText("Only Brazilian Portuguese counts");
    // No code stands where a name belongs.
    expect(await page.locator("main").innerText()).not.toMatch(/\b(pt|zh|ar|pt-BR|zh-Hans|es-419)\b/);
    await expectAccessible(page);
    await expectNoSidewaysScrolling(page);
  }
});
