import type { Page } from "@playwright/test";
import { begin, downloads, list, look, SLOWLY, spanish } from "./by-itself";
import { expect, test } from "./submon";

test.use({ options: { hasExample: true, is_quick: true } });
test.setTimeout(300_000);

const isKnown = async (page: Page, episode: number) => {
  const found = await page.request.get(`/api/v1/activity?kind=added&q=S01E0${episode}`);
  return (await found.json()).total > 0;
};

test("a new episode has its subtitle without a click, and what was there is left alone", async ({
  page,
  submon,
}) => {
  await begin(page, submon);
  await look(page, "90-automatic-libraries");
  await submon.let("add episode 5");
  await downloads(page);
  await expect(list(page)).toContainText("1 saved", SLOWLY);
  await expect(list(page)).toContainText("New videos in סדרות");
  expect(spanish(submon, 5)).toHaveLength(1);
  expect(spanish(submon, 1)).toHaveLength(0);
  await look(page, "91-automatic-list");
  const saved = list(page).getByRole("link", { name: /Łódź.*, season 1, episode 5/ });
  const episode = (await saved.getAttribute("href"))?.split("#")[1];
  await saved.click();
  await expect(page.locator(`tr.episode[data-key="${episode}"]`)).toBeInViewport();
  await page.goto("/activity");
  const found = page.getByRole("list", { name: "What changed" });
  await expect(found.getByRole("link", { name: /Łódź.*, season 1, episode 5/ })).toBeVisible();
  await look(page, "94-automatic-scans");
  await found.getByRole("link", { name: /Łódź/ }).click();
  await expect(page.locator(`tr.episode[data-key="${episode}"]`)).toBeInViewport();
  await downloads(page);
  await list(page)
    .getByRole("link", { name: /New videos in/ })
    .click();
  const item = page.getByRole("list", { name: "Subtitles" }).getByRole("listitem");
  await expect(item).toHaveCount(1);
  await expect(item).toContainText("season 1, episode 5");
  await look(page, "92-automatic-items");
  await page.goto("/activity?tab=history");
  const event = page.getByRole("listitem").filter({ hasText: "Subtitle downloaded and saved" });
  await expect(event.getByRole("link", { name: /Łódź.*, season 1, episode 5/ })).toBeVisible();
  await look(page, "93-automatic-history");
  await event.getByRole("button").click();
  await expect(event).toContainText("SubMon");
  await expect(event).not.toContainText("You");
});

test("it goes on after a restart in the middle", async ({ page, submon }) => {
  await begin(page, submon);
  await submon.let("add episode 5");
  await expect.poll(() => isKnown(page, 5), { ...SLOWLY, intervals: [100] }).toBe(true);
  await submon.let("restart SubMon");
  expect(spanish(submon, 5)).toHaveLength(0);
  await expect.poll(() => spanish(submon, 5).length, SLOWLY).toBe(1);
  await downloads(page);
  await expect(list(page)).toContainText("1 saved");
});
