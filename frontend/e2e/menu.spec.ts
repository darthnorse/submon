import { readFileSync } from "node:fs";
import type { Page } from "@playwright/test";
import {
  allowDownloads,
  expect,
  expectAccessible,
  expectNoSidewaysScrolling,
  makeExample,
  moreFor,
  openWinterLight,
  PICTURES,
  photograph,
  test,
} from "./submon";

test.setTimeout(300_000);

const FILM = "Winter Light (1980)";
const spanish = (files: string) => `${files}/films/${FILM}/${FILM}.es.srt`;
const entry = (page: Page, name: string) => page.getByRole("menuitem", { name, exact: true });
const dialog = (page: Page) => page.getByRole("dialog");

async function look(page: Page, name: string) {
  for (const colorScheme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme });
    await expectAccessible(page);
    if (PICTURES) await photograph(page, `${PICTURES}/${name}-${colorScheme}.png`, false);
  }
  await expectNoSidewaysScrolling(page);
}

test.describe("with speech", () => {
  test.use({ options: { hasExample: true, has_speech: true } });

  test("from the library to a playing clip in two taps", async ({ page, submon }) => {
    await submon.let("put an early text beside Winter Light");
    await makeExample(page, submon);
    await page.goto("/library?kind=movie");
    await moreFor(page, "Winter Light").click();
    await expect(entry(page, "Watch")).toBeFocused();
    await look(page, "60-menu");
    await page.keyboard.press("Escape");
    await expect(dialog(page)).toHaveCount(0);
    await expect(moreFor(page, "Winter Light")).toBeFocused();
    await page.keyboard.press("Enter");
    await entry(page, "Watch").click();
    await expect(page.getByRole("button", { name: "Pause", exact: true })).toBeVisible({ timeout: 60_000 });
    await expect(page).toHaveURL(/\/library\?kind=movie/);
    await look(page, "61-menu-watch");
    await page.getByRole("button", { name: "Close", exact: true }).click();
    await expect(moreFor(page, "Winter Light")).toBeFocused();
  });

  test("two texts are compared, one of them inside the video", async ({ page, submon }) => {
    await submon.let("put an early text beside Winter Light");
    await makeExample(page, submon);
    await page.goto("/library?kind=movie");
    await moreFor(page, "Winter Light").click();
    await entry(page, "Watch").click();
    const choice = dialog(page).getByRole("combobox", { name: "Subtitle" });
    await expect(page.getByRole("button", { name: "Pause", exact: true })).toBeVisible({ timeout: 60_000 });
    await expect(choice.locator("option:checked")).toHaveText("English");
    await expect(dialog(page)).toContainText("inside the video, which SubMon does not change");
    await expect(dialog(page).locator(".shown p").first()).toBeVisible({ timeout: 20_000 });
    const clip = await dialog(page).locator("video").getAttribute("src");
    await look(page, "64-watch-inside");
    await choice.selectOption({ label: "Spanish" });
    await expect(page.getByRole("button", { name: "1 s later", exact: true })).toBeVisible();
    await expect(dialog(page).locator("video")).toHaveAttribute("src", clip ?? "");
    await look(page, "65-watch-beside");
    await page.getByRole("button", { name: "Close", exact: true }).click();

    await openWinterLight(page);
    await page.getByRole("button", { name: /^Watch \W*Winter Light\W*$/ }).click();
    await expect(choice).toBeVisible();
    await page.getByRole("button", { name: "Close", exact: true }).click();
    await page.getByRole("button", { name: /^Watch \W*English\W* inside the video$/ }).click();
    await expect(dialog(page).locator(".shown p").first()).toBeVisible({ timeout: 60_000 });
    await page.getByRole("button", { name: "Close", exact: true }).click();
    await look(page, "66-details");
  });

  test("the timing is corrected from the row, and can be undone on the page", async ({ page, submon }) => {
    await submon.let("put an early text beside Winter Light");
    const original = readFileSync(spanish(submon.files));
    await makeExample(page, submon);
    await page.goto("/library?kind=movie");
    await moreFor(page, "Winter Light").click();
    await expect(entry(page, "Check timing")).toBeVisible();
    await page.mouse.click(5, 400);
    await expect(dialog(page)).toHaveCount(0);
    await allowDownloads(page, "movie");
    await page.reload();
    await moreFor(page, "Winter Light").click();
    await entry(page, "Correct timing").click();
    await expect(dialog(page)).toContainText("It corrects what is surely off and keeps the original.");
    await look(page, "62-menu-told");
    await page.getByRole("link", { name: "See what it finds" }).click();
    await expect(page.locator(".timing").first()).toContainText(/^Corrected today/, { timeout: 60_000 });
    expect(readFileSync(spanish(submon.files)).equals(original)).toBe(false);
    await page.getByRole("button", { name: /^Undo the correction/ }).click();
    await expect(page.locator(".timing").first()).toContainText("The original subtitle is back.", {
      timeout: 60_000,
    });
    expect(readFileSync(spanish(submon.files)).equals(original)).toBe(true);
  });
});

test.describe("at a desk", () => {
  test.use({ options: { hasExample: true } });

  test("one episode gets what it lacks", async ({ page, submon }) => {
    await makeExample(page, submon);
    await allowDownloads(page, "series");
    await page.goto("/library?kind=series");
    const href = await page.getByRole("link", { name: "Łódź" }).first().getAttribute("href");
    await page.goto(`${href}?open=1`);
    const buttons = page.getByRole("button", { name: /^More for/ });
    await expect(buttons.first()).toBeVisible();
    await look(page, "63-menu-episodes");
    await buttons.first().click();
    await entry(page, "Get missing subtitles").click();
    await expect(dialog(page)).toContainText("Spanish, 1 missing");
    await look(page, "64-menu-question");
    await page.keyboard.press("Escape");
    await expect(buttons.first()).toBeFocused();
    await buttons.first().click();
    await entry(page, "Get missing subtitles").click();
    await dialog(page).getByRole("button", { name: "Get subtitles" }).click();
    await expect(dialog(page)).toContainText("SubMon is looking for");
    await page.getByRole("link", { name: "See how far it is" }).click();
    await expect(page.locator(".batch")).toContainText("1 saved", { timeout: 120_000 });
    await expect(dialog(page)).toHaveCount(0);
  });

  test("the menu opens upwards near the end of the window", async ({ page, submon }) => {
    await makeExample(page, submon);
    await page.goto("/library?kind=movie");
    const last = page.getByRole("button", { name: /^More for/ }).last();
    await last.scrollIntoViewIfNeeded();
    const button = await last.boundingBox();
    await page.setViewportSize({ width: 1440, height: Math.ceil((button?.y ?? 0) + 60) });
    await last.scrollIntoViewIfNeeded();
    await last.click();
    await expect(entry(page, "Scan now")).toBeVisible();
    const [menu, opener] = [await dialog(page).boundingBox(), await last.boundingBox()];
    expect((menu?.y ?? 0) + (menu?.height ?? 0)).toBeLessThanOrEqual((opener?.y ?? 0) + 1);
    expect(menu?.y).toBeGreaterThanOrEqual(0);
    await look(page, "65-menu-upwards");
  });

  test("the page of a title scans too, and nothing else is opened by the button", async ({
    page,
    submon,
  }) => {
    await makeExample(page, submon);
    await page.goto("/library?kind=movie");
    await moreFor(page, "Winter Light").click();
    await entry(page, "Scan now").click();
    await expect(dialog(page)).toContainText("Scanned. Nothing had changed.", { timeout: 30_000 });
    await dialog(page).getByRole("button", { name: "Close" }).click();
    await expect(page).toHaveURL(/\/library\?kind=movie/);
    await openWinterLight(page);
  });
});
