import { renameSync, utimesSync } from "node:fs";
import type { Page } from "@playwright/test";
import { begin, downloads, folder, look, SLOWLY, spanish } from "./by-itself";
import { expect, type SubMon, test } from "./submon";

test.use({ options: { hasExample: true, is_quick: true } });
test.setTimeout(300_000);

const OLDER = "Also for the videos that were there before";
/** The episodes, the newest file first. */
const ORDER = [3, 1, 4, 2];

const saved = (submon: SubMon) => ORDER.filter((episode) => spanish(submon, episode).length > 0);
const older = (page: Page) => page.locator(".batches > li").filter({ hasText: "Older videos in" });
const box = (page: Page) => page.locator(".root").nth(1).getByLabel(OLDER);

/** Four episodes that lack Spanish, and a video that is none. The box for new videos is ticked. */
async function beginWithFour(page: Page, submon: SubMon) {
  await submon.let("keep only season 1");
  for (const [days, episode] of ORDER.entries()) {
    const at = Date.now() / 1000 - (days + 1) * 86_400;
    utimesSync(`${folder(submon)}/Łódź S01E0${episode}.mkv`, at, at);
  }
  await begin(page, submon);
}

async function tick(page: Page, isOn = true) {
  await page.goto("/settings/libraries");
  await box(page).setChecked(isOn);
  await expect(page.getByText("One moment…")).toHaveCount(0);
  await expect(box(page)).toBeChecked({ checked: isOn });
}

test("the older episodes get their subtitles, the newest first", async ({ page, submon }) => {
  await beginWithFour(page, submon);
  const shows = page.locator(".root").nth(1);
  await expect(shows).toContainText("4 of them lack a subtitle.");
  await expect(page.locator(".root").nth(0).getByLabel(OLDER)).toBeDisabled();
  await look(page, "95-older-libraries");
  await tick(page);
  await downloads(page);
  await expect(older(page)).toContainText("4 saved", SLOWLY);
  await expect(older(page)).toContainText("SubMon has looked for all of them.");
  expect(saved(submon)).toEqual(ORDER);
  await look(page, "96-older-list");
  await page.goto("/activity?tab=history");
  const events = page.getByRole("listitem").filter({ hasText: "Subtitle downloaded and saved" });
  await expect(events).toHaveCount(4);
  const told = await events.getByRole("link", { name: /Łódź.*, season 1, episode/ }).allTextContents();
  expect(told.map((name) => Number(/episode (\d)/.exec(name)?.[1]))).toEqual([...ORDER].reverse());
  await downloads(page);
  await older(page)
    .getByRole("link", { name: /Older videos in/ })
    .click();
  const items = page.getByRole("list", { name: "Subtitles" }).getByRole("listitem");
  await expect(items).toHaveCount(4);
  await look(page, "97-older-items");
  const link = items.first().getByRole("link", { name: /Łódź.*, season 1, episode 2/ });
  const episode = (await link.getAttribute("href"))?.split("#")[1];
  await link.click();
  await expect(page.locator(`tr.episode[data-key="${episode}"]`)).toBeInViewport();
  await page.goto("/settings/libraries");
  await expect(shows).toContainText("None of them lacks a subtitle now.");
});

test("a new episode goes first", async ({ page, submon }) => {
  await beginWithFour(page, submon);
  await submon.let("leave eight downloads");
  await tick(page);
  await downloads(page);
  await expect(older(page)).toContainText("4 to go");
  await expect(older(page)).toContainText("is kept for new videos and for you", SLOWLY);
  await submon.let("add episode 5");
  await expect.poll(() => spanish(submon, 5).length, SLOWLY).toBe(1);
  expect(saved(submon)).toEqual([]);
  await submon.let("give the downloads back");
  await expect(older(page)).toContainText("4 saved", SLOWLY);
});

test("it goes on after a restart, and after the disk was away", async ({ page, submon }) => {
  await beginWithFour(page, submon);
  await tick(page);
  await expect.poll(() => saved(submon).length, { ...SLOWLY, intervals: [50] }).toBeGreaterThan(0);
  await submon.let("restart SubMon");
  await expect.poll(() => saved(submon).length, { ...SLOWLY, intervals: [50] }).toBeGreaterThan(1);
  const shows = `${submon.files}/tv`;
  renameSync(shows, `${shows}-away`);
  await page.goto("/settings/libraries");
  const root = page.locator(".root").nth(1);
  await expect(root.locator(".need").first()).toBeVisible(SLOWLY);
  await downloads(page);
  await expect(older(page)).toContainText("SubMon goes on when the folder is available again.");
  renameSync(`${shows}-away`, shows);
  await expect(older(page)).toContainText("4 saved", SLOWLY);
  expect(saved(submon)).toEqual(ORDER);
});

test("switched off, it stops, and what was saved stays", async ({ page, submon }) => {
  await beginWithFour(page, submon);
  await tick(page);
  await expect.poll(() => saved(submon).length, { ...SLOWLY, intervals: [50] }).toBeGreaterThan(0);
  await tick(page, false);
  await downloads(page);
  await expect(older(page)).toContainText("SubMon looks for no more");
  await expect(older(page)).not.toContainText("to go", SLOWLY);
  const before = saved(submon);
  expect(before.length).toBeLessThan(4);
  // Nothing comes, which no page can say.
  await page.waitForTimeout(5_000);
  expect(saved(submon)).toEqual(before);
});
