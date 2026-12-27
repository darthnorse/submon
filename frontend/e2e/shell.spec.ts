import { expect, heading, makeLibrary, PASSWORD, setPassword, test } from "./submon";

test("signing out, and in again to the same page", async ({ page, context }) => {
  await setPassword(page);
  await page.goto("/settings/account");
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(heading(page, "Sign in")).toBeVisible();
  await page.goto("/settings/appearance?a=1");
  await expect(page.getByLabel("Password")).toBeFocused();
  await page.getByLabel("Password").fill("not the password");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("alert")).toContainText("The password is not right.");
  await page.getByLabel("Password").fill(PASSWORD);
  await page.keyboard.press("Enter");
  await expect(heading(page, "Appearance")).toBeVisible();
  expect(page.url()).toMatch(/\/settings\/appearance\?a=1$/);

  await page.goto("/setup/languages");
  await expect(heading(page, "Wanted languages")).toBeVisible();
  await context.clearCookies();
  await page.getByRole("button", { name: "Save languages" }).click();
  await expect(heading(page, "Sign in")).toBeVisible();
  await page.getByLabel("Password").fill(PASSWORD);
  await page.keyboard.press("Enter");
  await expect(heading(page, "Wanted languages")).toBeFocused();
});

test("the theme is chosen in one click and stays", async ({ page }) => {
  await setPassword(page);
  const ground = () => page.evaluate(() => getComputedStyle(document.body).backgroundColor);
  expect(await ground()).toBe("rgb(255, 255, 255)");
  await page.getByRole("button", { name: "Switch to dark" }).click();
  expect(await ground()).toBe("rgb(26, 28, 30)");
  await page.goto("/settings/appearance");
  expect(await ground()).toBe("rgb(26, 28, 30)");
  await expect(page.getByRole("radio", { name: "Dark" })).toBeChecked();
  await page.getByText("Same as this device").click();
  expect(await ground()).toBe("rgb(255, 255, 255)");
});

test("while SubMon starts, the page waits and then opens", async ({ page }) => {
  await setPassword(page);
  const refusal = (code: string, message: string) => ({
    status: 503,
    json: { error: { code, message, retryable: code === "starting", correlation_id: "c" } },
  });
  let isStarting = true;
  await page.route("**/api/v1/session", (route) =>
    isStarting ? route.fulfill(refusal("starting", "SubMon is starting.")) : route.continue(),
  );
  await page.goto("/settings");
  await expect(heading(page, "SubMon is starting")).toBeVisible();
  isStarting = false;
  await expect(heading(page, "Settings")).toBeVisible();

  let asked = 0;
  await page.route("**/api/v1/session", (route) => {
    asked += 1;
    return route.fulfill(refusal("migration_failed", "The database could not be upgraded."));
  });
  await page.goto("/settings");
  await expect(heading(page, "SubMon cannot start")).toBeVisible();
  await expect(page.getByRole("alert")).toContainText("The database could not be upgraded.");
  await page.waitForTimeout(2_500);
  expect(asked).toBe(1);
});

test("by keyboard: the skip link, and the name of the page in the tab", async ({ page }) => {
  await setPassword(page);
  await page.goto("/settings");
  await expect(page).toHaveTitle("Connect a media server, Settings, SubMon");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("main")).toBeFocused();
  await page.goto("/nothing-here");
  await expect(heading(page, "There is no page here")).toBeVisible();
});

test("signing out in one tab ends the others, with what was typed there", async ({ page, context }) => {
  await setPassword(page);
  await page.goto("/profiles/new?a=1#name");
  await page.getByLabel("Name").fill("Guests");
  const other = await context.newPage();
  await other.goto("/settings/account");
  await other.getByRole("button", { name: "Sign out" }).click();
  await expect(heading(other, "Sign in")).toBeVisible();
  await expect(heading(page, "Sign in")).toBeVisible();
  await page.getByLabel("Password").fill(PASSWORD);
  await page.keyboard.press("Enter");
  await expect(page.getByLabel("Name")).toHaveValue("");
  expect(page.url()).toMatch(/\/profiles\/new\?a=1#name$/);
});

test("a date is typed, changed and taken back", async ({ page, submon }) => {
  await makeLibrary(page, submon);
  await page.goto("/activity?tab=history");
  const from = page.getByLabel("From", { exact: true });
  const typeDay = async (keys: string) => {
    // On the month, which comes first in English.
    await from.click({ position: { x: 12, y: 12 } });
    await page.keyboard.type(keys, { delay: 30 });
  };
  await typeDay("12242098");
  await expect(from).toHaveValue("2098-12-24");
  await expect(page).toHaveURL(/from=2098-12-24$/);
  await typeDay("11152097");
  await expect(from).toHaveValue("2097-11-15");
  await expect(page).toHaveURL(/from=2097-11-15$/);
  await page.getByRole("link", { name: "Show everything" }).click();
  await expect(from).toHaveValue("");
  await page.goBack();
  await expect(from).toHaveValue("2097-11-15");
  await from.click({ position: { x: 12, y: 12 } });
  await page.keyboard.type("120102", { delay: 30 });
  await page.keyboard.press("Tab");
  await page.keyboard.press("Tab");
  await expect(from).not.toBeFocused();
  await expect(page).toHaveURL(/from=2097-12-01$/);
  await expect(from).toHaveValue("2097-12-01");
});
