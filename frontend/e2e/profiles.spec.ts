import type { Page } from "@playwright/test";
import {
  expect,
  expectAccessible,
  heading,
  makeExample,
  makeLibrary,
  send,
  test,
  untilIdle,
  want,
} from "./submon";

test.setTimeout(180_000);

const button = (page: Page, name: string | RegExp) => page.getByRole("button", { name, exact: true });
const profile = async (page: Page, id: number) =>
  (await (await page.request.get("/api/v1/profiles")).json()).items.find(
    (each: { id: number }) => each.id === id,
  );

test.describe("with the example library", () => {
  test.use({ options: { hasExample: true } });

  test("the numbers before saving are those after it", async ({ page, submon }) => {
    await makeExample(page, submon, ["en", "es"]);
    await page.goto("/profiles");
    const spanish = page.locator(".numbers-of dd").nth(1);
    await expect(spanish).toHaveText(/^\d+/);
    const before = Number.parseInt((await spanish.innerText()).replaceAll(",", ""), 10);
    await button(page, /^Spanish: All 3/).click();
    await page.getByRole("checkbox", { name: "Latin American Spanish" }).uncheck();
    await expect(heading(page, "Missing if you save")).toBeVisible();
    await expect(spanish).toContainText(`${before} becomes`);
    const after = Number(/becomes (\d+)/.exec(await spanish.innerText())?.[1]);
    expect(after).toBeGreaterThan(before);

    await page.getByRole("searchbox", { name: "Find" }).fill("die hard");
    await button(page, /^Die Hard/).click();
    await expect(page.getByRole("heading", { name: "Try it on a title" }).locator("..")).toContainText(
      "Embedded",
    );
    await expectAccessible(page);
    await button(page, "Save changes").click();
    await expect(page.getByText("Saved.")).toBeVisible();
    await expect(spanish).toHaveText(new RegExp(`^${after}(\\D|$)`));
    await untilIdle(page);
    const counted = async (kind: string) =>
      (await (await page.request.get(`/api/v1/overview?kind=${kind}`)).json()).languages.find(
        ({ language }: { language: string }) => language === "es",
      ).missing;
    expect((await counted("movie")) + (await counted("series"))).toBe(after);
  });
});

test("nothing that was changed is lost without a question", async ({ page, submon }) => {
  await makeLibrary(page, submon);
  await want(page, []);
  await page.goto("/library");
  await page.getByRole("link", { name: "Choose languages" }).click();
  await page.getByLabel("Add a language").fill("brazil");
  await button(page, /^Add Portuguese/).click();
  await expect(page.locator(".rule")).toHaveCount(1);

  // Only in the narrow layout do the buttons to save stand at the bottom.
  const kept = () =>
    page.evaluate(() => Number.parseFloat(getComputedStyle(document.documentElement).scrollPaddingBottom));
  await expect(page.locator(".is-unsaved")).toHaveCount(1);
  expect(await kept()).toBe(48);
  await page.setViewportSize({ width: 800, height: 900 });
  expect(await kept()).toBeGreaterThan(80);
  await page.setViewportSize({ width: 1440, height: 900 });

  const question = page.getByRole("dialog", { name: "Leave without saving?" });
  await page.getByRole("link", { name: "Coverage" }).click();
  await expect(question).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(question).toHaveCount(0);
  await expect(page).toHaveURL(/profiles\/1$/);
  await page.goBack();
  await expect(question).toBeVisible();
  await button(page, "Cancel").click();
  await expect(page.locator(".rule")).toHaveCount(1);

  const [asked] = await Promise.all([page.waitForEvent("dialog"), page.close({ runBeforeUnload: true })]);
  expect(asked.type()).toBe("beforeunload");
  await asked.dismiss();
  await expect(page.locator(".rule")).toHaveCount(1);

  await button(page, "Save changes").click();
  await expect(page.getByText("Saved.")).toBeVisible();
  await page.getByRole("link", { name: "Coverage" }).click();
  await expect(heading(page, "Coverage")).toBeVisible();
  await expect(question).toHaveCount(0);
});

test("what another tab saved is told, and the change here stays", async ({ page, submon }) => {
  await makeLibrary(page, submon);
  await send(page, "PUT", "/profiles/1", {
    ...(await profile(page, 1)),
    rules: [{ language: "en", choices: ["en"], required: true, unless_audio: false }],
  });
  await page.goto("/profiles");
  await page.getByLabel("English: when").selectOption("Not when spoken");
  await page.getByLabel("Add a language").fill("arab");
  await button(page, /^Add Arabic/).click();

  const other = await page.context().newPage();
  await other.goto("/profiles");
  await other.getByLabel("Add a language").fill("swed");
  await button(other, /^Add Swedish/).click();
  await button(other, "Save changes").click();
  await expect(other.getByText("Saved.")).toBeVisible();
  await other.close();

  await button(page, "Save changes").click();
  const told = page
    .getByRole("alert")
    .filter({ hasText: "This profile was changed somewhere else meanwhile." });
  await expect(told).toContainText(/Swedish.? was added\./);
  await expect(page.locator(".rule h3")).toHaveText(["English", "Arabic"]);
  await expect(page.getByLabel("English: when")).toHaveValue("unless");
  await expectAccessible(page);
  await button(page, "Save changes").click();
  await expect(page.getByText("Saved.")).toBeVisible();
  const { rules } = await profile(page, 1);
  expect(rules.map(({ language }: { language: string }) => language)).toEqual(["en", "ar"]);
});

test("a profile is made, gets a folder, and is only deleted without one", async ({ page, submon }) => {
  await makeLibrary(page, submon);
  await page.goto("/profiles");
  await page.getByRole("link", { name: "New profile" }).click();
  await page.getByLabel("Name").fill("Kids");
  await button(page, "Create profile").click();
  await expect(heading(page, "Kids")).toBeFocused();
  await page.getByLabel("Add a language").fill("swed");
  await button(page, /^Add Swedish/).click();
  await page.getByRole("link", { name: "Name and use" }).click();
  await page.getByLabel("Library folder").selectOption("Films");
  await page.getByLabel("Folder in it").fill(`${submon.media}/films/Film 1 (2001)/`);
  await button(page, "Save changes").click();
  await expect(page.getByText("Saved.")).toBeVisible();
  await expect(page.locator(".place")).toContainText("1 video");
  await untilIdle(page);
  await page.reload();
  await expect(page.getByRole("link", { name: "1 movie", exact: true })).toBeVisible();

  await button(page, "Delete profile").click();
  const question = page.getByRole("dialog");
  await question.getByRole("button", { name: "Delete profile" }).click();
  await expect(question).toContainText("This profile is still chosen for a folder or a title.");
  await question.getByRole("button", { name: "Cancel" }).click();
  await button(page, /^Remove .*Film 1/).click();
  await button(page, "Save changes").click();
  await expect(page.getByText("Saved.")).toBeVisible();
  await button(page, "Delete profile").click();
  await question.getByRole("button", { name: "Delete profile" }).click();
  await expect(page).toHaveURL(/profiles\/1$/);
  await expect(page.getByRole("link", { name: /^Kids/ })).toHaveCount(0);
});
