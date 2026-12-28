import { connect, expect, heading, PASSWORD, setPassword, test } from "./submon";

test("a password, a server, folders and languages make a library", async ({ page, submon }) => {
  await setPassword(page);
  await page.getByText("Jellyfin", { exact: true }).click();
  await page.getByLabel("Address").fill(submon.jellyfin.replace("http://", ""));
  await page.getByRole("textbox", { name: "User name" }).fill(submon.user);
  await page.getByRole("textbox", { name: "Password" }).fill("wrong");
  await page.getByRole("button", { name: "Connect" }).click();
  await expect(page.getByRole("alert")).toContainText("did not accept this user name and password");
  await expect(page.getByRole("textbox", { name: "Password" })).toHaveValue("");
  await page.getByRole("textbox", { name: "Password" }).fill(submon.password);
  await page.getByRole("button", { name: "Connect" }).click();

  await expect(heading(page, "Libraries")).toBeFocused();
  const films = page.getByRole("group", { name: "/data/films" });
  await expect(films).toContainText("The right folder, but some videos that the server lists are not there.");
  await expect(films).toContainText("Not found: Gone");
  await expect(page.getByRole("heading", { name: /^Films/ })).toHaveText(/^Films 6\d movies$/);
  await expect(page.getByRole("heading", { name: /^סדרות/ })).toHaveText("סדרות 1 show, 12 episodes");
  await expect(films.getByLabel("In SubMon")).toHaveValue(`${submon.media}/films`);
  await expect(page.getByRole("group", { name: "/data/shows" })).toContainText(
    "The right folder: its videos are here.",
  );
  await expect(page.getByRole("group", { name: "/data/anime" })).toContainText("Is it mounted?");
  await expect(page.getByRole("group", { name: "/data/home" })).toContainText("lists no videos");
  await expect(page.getByText("movies and series in one library")).toBeVisible();
  await page.getByRole("button", { name: "Add 2 folders" }).click();
  await expect(films).toContainText("Added");

  await expect(page.getByText(/^(Scanning|Reading|Waiting to scan|Asking|Updating)/).first()).toBeVisible();
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(heading(page, "Wanted languages")).toBeFocused();
  await page.getByLabel("Find a language").fill("latin american");
  await page.getByRole("checkbox", { name: "Spanish" }).check();
  await page.getByLabel("Find a language").fill("swe");
  await page.getByRole("checkbox", { name: "Swedish" }).check();
  await page.getByRole("button", { name: "Move Swedish up" }).focus();
  await page.keyboard.press("Enter");
  await page.keyboard.press("Enter");
  const wanted = page.getByRole("region", { name: "Wanted languages" }).getByRole("listitem");
  await expect(wanted).toHaveText([/^Swedish/, /^English/, /^Spanish/]);
  await page.getByRole("button", { name: "Save languages" }).click();

  await expect(heading(page, "Your library")).toBeFocused();
  await expect(page.getByRole("row", { name: /Films/ })).toContainText("61");
  await expect(page.getByRole("row", { name: /סדרות/ })).toContainText("12");
  await expect(page.getByText("Everything is read.")).toBeVisible({ timeout: 40_000 });
  await page.getByRole("link", { name: "Open SubMon" }).click();
  await expect(heading(page, "Overview")).toBeFocused();

  const answer = await page.request.get("/api/v1/profiles");
  const [profile] = (await answer.json()).items;
  expect(profile.rules.map(({ language }: { language: string }) => language)).toEqual(["sv", "en", "es"]);
  expect(profile.rules[2].choices).toContain("es-419");
});

test("setup goes on where the server is, whatever the browser knows", async ({ page, submon, browser }) => {
  await setPassword(page);
  await page.reload();
  await expect(heading(page, "Media server")).toBeVisible();
  await connect(page, submon);

  const other = await browser.newContext({ baseURL: submon.submon });
  const phone = await other.newPage();
  await phone.goto("/");
  await phone.getByLabel("Password").fill(PASSWORD);
  await phone.getByRole("button", { name: "Sign in" }).click();
  await expect(heading(phone, "Libraries")).toBeFocused();
  await phone.getByRole("button", { name: "Add 2 folders" }).click();
  await expect(phone.getByRole("button", { name: "Continue" })).toBeVisible();
  await phone.goto("/");
  await expect(heading(phone, "Overview")).toBeVisible();
  await phone.goto("/setup");
  await expect(heading(phone, "Wanted languages")).toBeVisible();
  await phone.getByRole("link", { name: "Media server" }).click();
  await expect(phone.getByText("Living room").first()).toBeVisible();
  await other.close();
});

test("a wrong token and a server that is off are explained", async ({ page, submon }) => {
  await setPassword(page);
  await page.getByText("Emby", { exact: true }).click();
  await page.getByText("API key", { exact: true }).click();
  await page.getByLabel("Address").fill(submon.emby);
  await page.getByRole("textbox", { name: "API key" }).fill("wrong");
  await page.getByRole("button", { name: "Connect" }).click();
  await expect(page.getByRole("alert")).toContainText("did not accept the token");
  await page.getByLabel("Address").fill("http://127.0.0.1:1");
  await page.getByRole("button", { name: "Connect" }).click();
  await expect(page.getByRole("alert")).toContainText("could not be reached");
});

test.describe("without mounted folders", () => {
  test.use({ options: { mounted: false } });

  test("it says how to mount them", async ({ page, submon }) => {
    await setPassword(page);
    await connect(page, submon);
    await expect(page.getByText("None of these folders were found.")).toContainText("/media/films");
    const films = page.getByRole("group", { name: "/data/films" });
    await films.getByLabel("In SubMon").fill(`${submon.media}/films`);
    await films.getByRole("button", { name: "Check" }).click();
    await expect(films).toContainText("SubMon does not see this folder. Is it mounted?");
    await expect(films.getByRole("checkbox")).toBeDisabled();
  });
});

test("everything after the password can wait", async ({ page }) => {
  await setPassword(page);
  await page.getByRole("link", { name: "Do this later in Settings" }).click();
  await expect(heading(page, "Wanted languages")).toBeFocused();
  await page.getByRole("link", { name: "Do this later" }).click();
  await expect(heading(page, "SubMon has no library yet")).toBeFocused();
  await page.getByRole("link", { name: "Open SubMon" }).click();
  await expect(heading(page, "Overview")).toBeFocused();
});

test("another server takes the place of the first only after a question", async ({ page, submon }) => {
  await setPassword(page);
  await connect(page, submon);
  await page.getByRole("link", { name: "Media server" }).click();
  await page.getByRole("button", { name: "Connect again or change it" }).click();
  await page.getByText("Emby", { exact: true }).click();
  await page.getByLabel("Address").fill(submon.emby);
  await page.getByRole("textbox", { name: "User name" }).fill(submon.user);
  await page.getByRole("textbox", { name: "Password" }).fill(submon.password);
  await page.getByRole("button", { name: "Connect" }).click();
  const question = page.getByRole("dialog", { name: "This is another media server" });
  await question.getByRole("button", { name: "Cancel" }).click();
  await expect(question).toBeHidden();
  await expect(page.getByRole("textbox", { name: "Password" })).toHaveValue("");
  await page.getByRole("textbox", { name: "Password" }).fill(submon.password);
  await page.getByRole("button", { name: "Connect" }).click();
  await question.getByRole("button", { name: "Use this server instead" }).click();
  await expect(heading(page, "Libraries")).toBeFocused();
  await page.getByRole("link", { name: "Media server" }).click();
  await expect(page.getByText(submon.emby)).toBeVisible();
});

test("folders that are here get their library on another server, also by a typed path", async ({
  page,
  submon,
}) => {
  await setPassword(page);
  await connect(page, submon);
  await page.getByRole("button", { name: "Add 2 folders" }).click();
  await expect(page.getByRole("button", { name: "Continue" })).toBeVisible();
  const rootsNow = async () => (await (await page.request.get("/api/v1/roots")).json()).items;
  const before = await rootsNow();

  await page.getByRole("link", { name: "Media server" }).click();
  await page.getByRole("button", { name: "Connect again or change it" }).click();
  await page.getByText("Emby", { exact: true }).click();
  await page.getByText("API key", { exact: true }).click();
  await page.getByLabel("Address").fill(submon.emby);
  await page.getByRole("textbox", { name: "API key" }).fill(submon.token);
  await page.getByRole("button", { name: "Connect" }).click();
  await page.getByRole("button", { name: "Use this server instead" }).click();
  await expect(heading(page, "Libraries")).toBeFocused();

  const films = page.getByRole("group", { name: "/data/films" });
  await films.getByLabel("In SubMon").fill(`${submon.media}/films/`);
  await films.getByRole("button", { name: "Check" }).click();
  await expect(films).toContainText("The right folder, but some videos");
  await page.getByRole("button", { name: "Link 2 folders" }).click();
  await expect(films).toContainText("Added");
  await expect(page.getByRole("group", { name: "/data/shows" })).toContainText("Added");
  const after = await rootsNow();
  expect(after.map(({ id }: { id: number }) => id)).toEqual(before.map(({ id }: { id: number }) => id));
  expect(after.map((root: { library_state: string }) => root.library_state)).toEqual(["ok", "ok"]);
});

test("a server that answers late does not take the owner back", async ({ page, submon }) => {
  await setPassword(page);
  let answer = () => {};
  const held = new Promise<void>((resolve) => {
    answer = resolve;
  });
  await page.route("**/api/v1/servers", async (route) => {
    if (route.request().method() === "POST") await held;
    await route.continue();
  });
  await page.getByText("Jellyfin", { exact: true }).click();
  await page.getByText("API key", { exact: true }).click();
  await page.getByLabel("Address").fill(submon.jellyfin);
  await page.getByRole("textbox", { name: "API key" }).fill(submon.token);
  await page.getByRole("button", { name: "Connect" }).click();
  await page.getByRole("link", { name: "Do this later in Settings" }).click();
  await page.getByLabel("Find a language").fill("swe");
  await page.getByRole("checkbox", { name: "Swedish" }).check();
  answer();
  await expect(page.getByRole("navigation", { name: "Steps" })).toContainText("Living room");
  await expect(heading(page, "Wanted languages")).toBeVisible();
  await expect(page.getByRole("checkbox", { name: "Swedish" })).toBeChecked();
});

test.describe("in a browser set to Swedish", () => {
  test.use({ locale: "sv-SE" });

  test("Swedish is the first of the languages while none was found", async ({ page }) => {
    await setPassword(page);
    await page.goto("/setup/languages");
    await expect(page.getByText("None were found in your library yet")).toBeVisible();
    await expect(page.getByRole("checkbox").first()).toHaveAccessibleName("Swedish");
  });
});

test("the folders of a path stay in their order, whatever their language", async ({ page, submon }) => {
  await page.route("**/libraries", async (route) => {
    const answer = await route.fetch();
    const body = await answer.json();
    body.items[0].folders[0].server_folder = "/data/סדרות/ילדים";
    await route.fulfill({ json: body });
  });
  await setPassword(page);
  await connect(page, submon);
  const names = page.getByRole("group", { name: "/data/סדרות/ילדים" }).locator(".path bdi");
  await expect(names.first()).toHaveText("data");
  const places = await names.evaluateAll((all) => all.map((name) => name.getBoundingClientRect().left));
  expect(places.slice(0, 3)).toEqual(places.slice(0, 3).toSorted((a, b) => a - b));
  await expect(names.nth(1)).toHaveText("סדרות");
});

test("the first setup is refused under a public name", async ({ page }) => {
  await page.route("**/api/v1/setup", (route) =>
    route.fulfill({
      status: 403,
      json: {
        error: { code: "setup_not_here", message: "Open SubMon by its IP address.", retryable: false },
      },
    }),
  );
  await page.goto("/");
  await page.getByLabel("Password", { exact: true }).fill(PASSWORD);
  await page.getByLabel("The same password again").fill("something else");
  await page.getByRole("button", { name: "Set password" }).click();
  await expect(page.getByRole("alert")).toContainText("not the same");
  await page.getByLabel("The same password again").fill(PASSWORD);
  await page.getByRole("button", { name: "Set password" }).click();
  await expect(page.getByRole("alert")).toContainText("Open SubMon by its IP address.");
});
