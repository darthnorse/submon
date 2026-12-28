import { mkdirSync, readdirSync, renameSync, writeFileSync } from "node:fs";
import type { Page } from "@playwright/test";
import { expect, heading, makeLibrary, PASSWORD, type SubMon, setPassword, test } from "./submon";

const root = (page: Page, name: string) => page.getByRole("region", { name, exact: true });

/** Takes films away from the folder, without deleting them. */
function takeAway(submon: SubMon, from: number, to: number) {
  mkdirSync(`${submon.files}/away`, { recursive: true });
  for (let n = from; n < to; n += 1)
    renameSync(`${submon.files}/films/Film ${n} (2001)`, `${submon.files}/away/${n}`);
}

const roots = async (page: Page) => (await (await page.request.get("/api/v1/roots")).json()).items;

const post = (page: Page, path: string, body: object) =>
  page.evaluate(
    async ([to, json]) => {
      const headers = { "Content-Type": "application/json" };
      return (await fetch(`/api/v1${to}`, { method: "POST", headers, body: json })).status;
    },
    [path, JSON.stringify(body)] as const,
  );

test("files that are gone are accepted only with the numbers of the last scan", async ({ page, submon }) => {
  await makeLibrary(page, submon);
  const films = root(page, "Films");
  takeAway(submon, 0, 20);
  await films.getByRole("button", { name: "Scan now" }).click();
  await expect(films).toContainText("20 of 62 known files were not found.", { timeout: 20_000 });
  await films.getByRole("button", { name: "Accept the missing files" }).click();
  const question = page.getByRole("dialog", { name: "Are these files really gone?" });
  await expect(question).toContainText("20 of 62 known files");

  takeAway(submon, 20, 25);
  const [{ id }] = await roots(page);
  expect(await post(page, "/scans", { root_id: id })).toBe(200);
  await expect.poll(async () => (await roots(page))[0].scan.error, { timeout: 20_000 }).toContain("25 of 62");
  await expect(question).toContainText("20 of 62 known files");
  await question.getByRole("button", { name: "Accept and scan again" }).click();
  await expect(question.getByRole("alert")).toContainText("scanned again");
  await expect(question).toContainText("25 of 62 known files");
  expect((await roots(page))[0].videos).toBe(61);

  await question.getByRole("button", { name: "Accept and scan again" }).click();
  await expect(question).toBeHidden();
  await expect(films).toContainText("Videos36", { timeout: 20_000 });
  await expect(films.getByRole("button", { name: "Accept the missing files" })).toBeHidden();
});

test("a folder that moved keeps what is known, and gets its new path", async ({ page, submon }) => {
  await makeLibrary(page, submon);
  const films = root(page, "Films");
  renameSync(`${submon.files}/films`, `${submon.files}/moved`);
  await films.getByRole("button", { name: "Scan now" }).click();
  await expect(films).toContainText("The folder is not there. Is its disk or share mounted?", {
    timeout: 20_000,
  });
  await expect(films).toContainText("stays as it was");
  await expect(films).toContainText("Videos61");

  await films.getByRole("link", { name: "Change" }).click();
  await expect(page.getByRole("heading", { name: /Change .*Films/ })).toBeFocused();
  const path = page.getByLabel("Path");
  const save = page.getByRole("button", { name: "Save" });
  const anyway = page.getByRole("button", { name: "Use this folder anyway" });
  await path.fill(`${submon.media}/nowhere`);
  await save.click();
  await expect(page.getByRole("alert")).toContainText("SubMon does not see this folder.");
  await expect(anyway).toBeHidden();
  await path.fill(`${submon.media}/tv`);
  await save.click();
  await expect(page.getByRole("alert")).toContainText("added already");
  await expect(anyway).toBeHidden();
  mkdirSync(`${submon.files}/other`);
  writeFileSync(`${submon.files}/other/a.mkv`, "a");
  await path.fill(`${submon.media}/other`);
  await save.click();
  await expect(page.getByRole("alert")).toContainText("Too few of the known videos");
  await expect(anyway).toBeVisible();
  await path.fill(`${submon.media}/moved`);
  await expect(anyway).toBeHidden();
  await page.getByLabel("Left out").fill("Die Hard*");
  await save.click();
  await expect(heading(page, "Libraries")).toBeFocused();
  await expect(films).toContainText(`${submon.media}/moved`);
  await expect(films).toContainText("Videos60", { timeout: 20_000 });
  await expect(films).toContainText("Die Hard*");
});

test("writing is allowed for one folder, unless its disk is away", async ({ page, submon }) => {
  await makeLibrary(page, submon);
  const allowed = (name: string) =>
    root(page, name).getByRole("checkbox", { name: "SubMon may save subtitles here" });
  await allowed("Films").click();
  await expect
    .poll(async () => (await roots(page)).map(({ may_write }: { may_write: boolean }) => may_write))
    .toEqual([true, false]);
  await page.reload();
  await expect(allowed("Films")).toBeChecked();
  await expect(allowed("סדרות")).not.toBeChecked();
  expect(readdirSync(`${submon.files}/films`).filter((name) => name.startsWith("."))).toEqual([]);

  renameSync(`${submon.files}/tv`, `${submon.files}/away`);
  await allowed("סדרות").click();
  await expect(root(page, "סדרות").getByRole("alert")).toContainText("Is its disk or share mounted?");
  await expect(allowed("סדרות")).not.toBeChecked();
});

test("folders and then the server are removed, and no file is", async ({ page, submon }) => {
  await makeLibrary(page, submon);
  await page.getByRole("link", { name: "Media server" }).click();
  await expect(page.getByText("To remove this server")).toBeVisible();
  await expect(page.getByRole("button", { name: "Remove" })).toBeHidden();
  await page.getByRole("link", { name: "2 folders" }).click();
  for (const name of ["Films", "סדרות"]) {
    await root(page, name).getByRole("button", { name: "Remove" }).click();
    const question = page.getByRole("dialog", { name: "Remove this folder from SubMon?" });
    await expect(question).toContainText("No file is touched");
    await question.getByRole("button", { name: "Cancel" }).click();
    await root(page, name).getByRole("button", { name: "Remove" }).click();
    await question.getByRole("button", { name: "Remove from SubMon" }).click();
    await expect(page.getByText(`${name} was removed.`)).toBeFocused();
  }
  await expect(page.getByText("No folder was added yet.")).toBeVisible();
  renameSync(`${submon.files}/films/Film 1 (2001)/Film 1 (2001).mkv`, `${submon.files}/still-there.mkv`);

  await page.getByRole("link", { name: "Media server" }).click();
  await page.getByRole("button", { name: "Remove" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Remove from SubMon" }).click();
  await expect(heading(page, "Connect a media server")).toBeFocused();
  await page.getByRole("link", { name: "Libraries" }).click();
  await expect(page.getByRole("link", { name: "Connect a media server first" })).toBeVisible();
});

test("a question cannot be closed while its answer is carried out", async ({ page, submon }) => {
  await makeLibrary(page, submon);
  let goOn = () => {};
  const held = new Promise<void>((resolve) => {
    goOn = resolve;
  });
  await page.route("**/api/v1/roots/*", async (route) => {
    await held;
    await route.abort();
  });
  await root(page, "Films").getByRole("button", { name: "Remove" }).click();
  const question = page.getByRole("dialog");
  await question.getByRole("button", { name: "Remove from SubMon" }).click();
  for (let times = 0; times < 3; times += 1) await page.keyboard.press("Escape");
  await expect(question.getByRole("button", { name: "Removing…" })).toBeVisible();
  goOn();
  await expect(question.getByRole("alert")).toContainText("cannot be reached");
  await page.keyboard.press("Escape");
  await expect(question).toBeHidden();
});

test("another address needs the key again, and a wrong one is refused", async ({ page, submon }) => {
  await makeLibrary(page, submon);
  await page.getByRole("link", { name: "Media server" }).click();
  await page.getByRole("button", { name: "Test" }).click();
  await expect(page.getByText("Living room answered.")).toBeVisible();
  await page.getByRole("link", { name: "Change address" }).click();
  await expect(heading(page, "Change address")).toBeFocused();
  const address = page.getByLabel("Address");
  await expect(address).toHaveValue(submon.jellyfin);
  await address.fill("http://127.0.0.1:1");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("alert")).toContainText("Enter the API key.");
  await expect(page.getByRole("dialog")).toBeHidden();
  const key = page.getByRole("textbox", { name: "API key" });
  await key.fill(submon.token);
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("alert")).toContainText("could not be reached");
  const other = submon.jellyfin.replace("127.0.0.1", "localhost");
  await address.fill(other);
  await key.fill("wrong");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("alert")).toContainText("did not accept the token");
  await key.fill(submon.token);
  await page.getByRole("button", { name: "Save" }).click();
  await expect(heading(page, "Media server")).toBeFocused();
  await expect(page.getByText(other)).toBeVisible();
});

test("a sign-in that the server ended is made again", async ({ page, submon }) => {
  await setPassword(page);
  await page.goto("/settings/server");
  await page.getByText("Jellyfin", { exact: true }).click();
  await page.getByLabel("Address").fill(submon.jellyfin);
  await page.getByRole("textbox", { name: "User name" }).fill(submon.user);
  await page.getByRole("textbox", { name: "Password" }).fill(submon.password);
  await page.getByRole("button", { name: "Connect" }).click();
  await expect(heading(page, "Folders of the media server")).toBeFocused();
  await expect(page.getByRole("button", { name: "Add 2 folders" })).toBeVisible();
  await submon.endSignIns();
  await page.getByRole("button", { name: "Look again" }).click();
  await expect(page.getByRole("alert")).toBeVisible();
  await page.getByRole("link", { name: "Media server" }).click();
  await expect(heading(page, "Media server")).toBeFocused();
  await expect(page.locator(".need")).toContainText("did not accept the token");
  await page.getByRole("link", { name: "Sign in again" }).click();
  await expect(page.getByLabel("Address")).toHaveValue(submon.jellyfin);
  await page.getByRole("textbox", { name: "User name" }).fill(submon.user);
  await page.getByRole("textbox", { name: "Password" }).fill(submon.password);
  await page.getByRole("button", { name: "Connect" }).click();
  await expect(heading(page, "Media server")).toBeFocused();
  await expect(page.locator(".need")).toBeHidden();
  await page.getByRole("button", { name: "Test" }).click();
  await expect(page.getByText("Living room answered.")).toBeVisible();
});

test("switching to another server, and then giving each folder its library", async ({ page, submon }) => {
  await makeLibrary(page, submon);
  await page.getByRole("link", { name: "Media server" }).click();
  await page.getByRole("link", { name: "Switch to another server" }).click();
  await page.getByText("Emby", { exact: true }).click();
  await expect(page.getByLabel("Address")).toHaveValue("");
  await page.getByLabel("Address").fill(submon.emby);
  await page.getByText("API key", { exact: true }).click();
  await page.getByLabel("Address").fill(submon.emby);
  await page.getByRole("textbox", { name: "API key" }).fill(submon.token);
  await page.getByRole("button", { name: "Connect" }).click();
  const question = page.getByRole("dialog", { name: "This is another media server" });
  await expect(question).toContainText("no file is touched");
  await question.getByRole("button", { name: "Use this server instead" }).click();
  await expect(heading(page, "Folders of the media server")).toBeFocused();
  await expect(page.getByText("2 folders need their library")).toBeVisible();
  await page.getByRole("button", { name: "Link 2 folders" }).click();
  await page.getByRole("link", { name: "Done" }).click();
  await expect(root(page, "Films")).toContainText("Videos61");
  await expect(page.getByText("needs its library")).toBeHidden();
  expect((await roots(page)).map((each: { library_state: string }) => each.library_state)).toEqual([
    "ok",
    "ok",
  ]);
});

test("a library that was made anew on the server is chosen again", async ({ page, submon }) => {
  await makeLibrary(page, submon);
  await submon.makeLibraryAnew();
  const films = root(page, "Films");
  await films.getByRole("button", { name: "Scan now" }).click();
  await expect(films).toContainText("no longer has the library", { timeout: 40_000 });
  await films.getByRole("link", { name: "Choose its library" }).click();
  const folder = page.getByRole("group", { name: "/data/films" });
  await expect(folder.getByLabel("In SubMon")).toHaveValue(`${submon.media}/films`);
  await expect(folder.getByRole("checkbox", { name: "Link" })).toBeChecked();
  await expect(folder).toContainText("The right folder, but some videos");
  await page.getByRole("button", { name: "Link 1 folder" }).click();
  await page.getByRole("link", { name: "Done" }).click();
  await expect(films).toContainText("Videos61");
  await expect(films).not.toContainText("no longer has the library");
});

test("a folder that was renamed gets its library with what is known of it", async ({ page, submon }) => {
  await makeLibrary(page, submon);
  await submon.makeLibraryAnew();
  const films = root(page, "Films");
  await films.getByRole("button", { name: "Scan now" }).click();
  await expect(films).toContainText("no longer has the library", { timeout: 40_000 });
  renameSync(`${submon.files}/films`, `${submon.files}/renamed`);
  await films.getByRole("link", { name: "Choose its library" }).click();
  const folder = page.getByRole("group", { name: "/data/films" });
  await expect(folder.getByLabel("In SubMon")).toHaveValue(`${submon.media}/renamed`);
  await expect(folder.getByRole("checkbox", { name: "Add" })).not.toBeChecked();
  await page.getByRole("link", { name: "change its path" }).click();
  await page.getByLabel("Path").fill(`${submon.media}/renamed`);
  await page.getByRole("button", { name: "Save" }).click();
  await films.getByRole("link", { name: "Choose its library" }).click();
  await expect(folder.getByRole("checkbox", { name: "Link" })).toBeChecked();
  await page.getByRole("button", { name: "Link 1 folder" }).click();
  await page.getByRole("link", { name: "Done" }).click();
  await expect(films).toContainText("Videos61");
  expect(await roots(page)).toHaveLength(2);
});

test("the settings for reading stay, and a pause can be ended", async ({ page }) => {
  await setPassword(page);
  await page.goto("/settings/reading");
  await expect(page.getByRole("button", { name: "Save" })).toBeDisabled();
  await page.getByLabel("Look for changes").selectOption("Every 6 hours");
  await page.getByLabel("Videos read at once").selectOption("6");
  await page.getByLabel("Check the timing of downloads").selectOption("Never");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByText("Saved")).toBeVisible();
  await page.getByRole("button", { name: "Pause reading" }).click();
  await expect(page.getByText("SubMon is paused.")).toBeVisible();
  await page.reload();
  await expect(page.getByLabel("Look for changes")).toHaveValue("six_hours");
  await expect(page.getByLabel("Videos read at once")).toHaveValue("6");
  await expect(page.getByLabel("Check the timing of downloads")).toHaveValue("never");
  await page.getByRole("button", { name: "Resume reading" }).click();
  await expect(page.getByRole("button", { name: "Pause reading" })).toBeVisible();
});

test("a session that ended leads back to the section", async ({ page, context }) => {
  await setPassword(page);
  await page.goto("/settings/reading");
  await expect(page.getByLabel("Look for changes")).toBeVisible();
  await context.clearCookies();
  await page.getByRole("button", { name: "Pause reading" }).click();
  await page.getByLabel("Password").fill(PASSWORD);
  await page.keyboard.press("Enter");
  await expect(heading(page, "Reading")).toBeFocused();
});
