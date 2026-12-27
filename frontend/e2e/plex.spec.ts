import { expect, heading, setPassword, test } from "./submon";

test("signing in in the window of Plex", async ({ page, submon }) => {
  await setPassword(page);
  await page.getByText("Plex", { exact: true }).click();
  const opening = page.waitForEvent("popup");
  await page.getByRole("button", { name: "Sign in with Plex" }).click();
  const plex = await opening;
  await plex.waitForURL("https://app.plex.tv/**");
  await expect(page.getByText("Waiting for you to sign in at Plex")).toBeVisible();
  const closing = plex.waitForEvent("close");
  await submon.allowAtPlex();
  await closing;

  await expect(page.getByRole("radio", { name: "Living room" })).toBeChecked();
  await expect(page.getByRole("radio", { name: /Server of a friend/ })).toBeDisabled();
  await expect(page.getByText("Shared with you")).toBeVisible();
  await page.getByRole("button", { name: "Connect" }).click();
  await expect(heading(page, "Libraries")).toBeFocused();
});

test("the window of Plex closes with the step", async ({ page }) => {
  await setPassword(page);
  await page.getByText("Plex", { exact: true }).click();
  const opening = page.waitForEvent("popup");
  await page.getByRole("button", { name: "Sign in with Plex" }).click();
  const plex = await opening;
  await plex.waitForURL("https://app.plex.tv/**");
  const closing = plex.waitForEvent("close");
  await page.getByRole("link", { name: "Do this later in Settings" }).click();
  await closing;
});

test("a sign-in that another one replaced can be started again", async ({ page, submon }) => {
  await setPassword(page);
  await page.getByText("Plex", { exact: true }).click();
  await page.getByText("Code for plex.tv/link").click();
  await page.getByRole("button", { name: "Get a code" }).click();
  await expect(page.getByLabel("Code", { exact: true })).toHaveText("AB00");
  await submon.allowAtPlex();
  await expect(page.getByRole("radio", { name: "Living room" })).toBeChecked();
  const elsewhere = await page.evaluate(async () => {
    const headers = { "Content-Type": "application/json" };
    return (await fetch("/api/v1/servers/plex/sign-in", { method: "POST", headers, body: '{"link":true}' }))
      .status;
  });
  expect(elsewhere).toBeLessThan(300);
  await page.getByRole("button", { name: "Connect" }).click();
  await expect(page.getByRole("alert")).toBeVisible();
  await page.getByRole("button", { name: "Start again" }).click();
  await expect(page.getByLabel("Code", { exact: true })).toHaveText("AB02");
  await expect(page.getByRole("alert")).toBeHidden();
});

test("a window that is blocked is replaced by a code", async ({ page, submon }) => {
  await page.addInitScript(() => {
    window.open = () => null;
  });
  await setPassword(page);
  await page.getByText("Plex", { exact: true }).click();
  await page.getByRole("button", { name: "Sign in with Plex" }).click();
  await expect(page.getByText("did not open the window")).toBeVisible();
  await expect(page.getByLabel("Code", { exact: true })).toHaveText("AB00");
  await page.getByRole("button", { name: "Copy" }).click();
  await expect(page.getByRole("button", { name: "Copied" })).toBeVisible();
  await submon.allowAtPlex();
  await expect(page.getByRole("radio", { name: "Living room" })).toBeChecked();
});

test.describe("when the time to sign in is short", () => {
  test.use({ options: { plex_expires_in: 3 } });

  test("it says that it is over, and starts again", async ({ page }) => {
    await setPassword(page);
    await page.getByText("Plex", { exact: true }).click();
    await page.getByText("Code for plex.tv/link").click();
    await page.getByRole("button", { name: "Get a code" }).click();
    await expect(page.getByLabel("Code", { exact: true })).toHaveText("AB00");
    await expect(page.getByRole("alert")).toContainText("The time to sign in is over");
    await page.getByRole("button", { name: "Start again" }).click();
    await expect(page.getByLabel("Code", { exact: true })).toHaveText("AB01");
  });
});

test.describe("when nobody answers where Plex says", () => {
  test.use({ options: { plex_listed: false } });

  test("the owner enters the address, and the same sign-in goes on", async ({ page, submon }) => {
    await setPassword(page);
    await page.getByText("Plex", { exact: true }).click();
    await page.getByText("Code for plex.tv/link").click();
    await page.getByRole("button", { name: "Get a code" }).click();
    await expect(page.getByLabel("Code", { exact: true })).toHaveText("AB00");
    await submon.allowAtPlex();
    await page.getByRole("button", { name: "Connect" }).click();
    await expect(page.getByRole("alert")).toBeVisible();
    await page.getByLabel("Address of the server").fill(submon.plex);
    await page.getByRole("button", { name: "Connect" }).click();
    await expect(heading(page, "Libraries")).toBeFocused();
  });
});
