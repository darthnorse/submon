import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Link, Route, Routes, useNavigate } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { type Profile, profilesQuery, queryClient, type Rule, rootsQuery } from "../api";
import { forgetDrafts } from "../components/drafts";
import { type Answers, idle, later, page, pass, refusal, serve, show } from "../test-api";
import Profiles from "./Profiles";

const variants = [
  ["es-419", "Latin American Spanish"],
  ["es-ES", "European Spanish"],
  ["es", "Spanish, region unknown"],
].map(([code, name]) => ({ code, name }));
const languages = [
  { code: "en", name: "English", files: 90 },
  { code: "es", name: "Spanish", files: 40, variants },
  { code: "sv", name: "Swedish", files: 0 },
  { code: "ar", name: "Arabic", files: 0 },
].map((each) => ({ variants: [{ code: each.code, name: each.name }], ...each }));
const rule = (language: string, more: Partial<Rule> = {}): Rule => ({
  ...{ language, choices: [language], required: true, unless_audio: false, ...more },
});
const family = {
  ...{ id: 1, name: "Family", version: 3, is_default: true, count_text: true, count_picture: true },
  ...{ hearing_impaired: "accept", movies: 96, series: 4, folders: [] },
  rules: [rule("en"), rule("es", { choices: ["es-419", "es-ES", "es"] })],
} as Profile;
const kids = {
  ...{ ...family, id: 2, name: "Kids", version: 1, is_default: false, movies: 0, series: 2 },
  folders: [{ root_id: 1, folder: "Kids", videos: 12 }],
  rules: [rule("sv")],
} as Profile;
const roots = [
  { id: 1, name: "Films", path: "/media/movies", kind: "movie" },
  { id: 2, name: "Shows", path: "/media/series", kind: "series" },
];
const counted = (language: string, missing: number) => ({
  ...{ language, embedded: 0, external: 0, missing, unknown: 0, not_needed: 0 },
});

let go: ReturnType<typeof useNavigate>;
function Elsewhere() {
  go = useNavigate();
  return <Link to="/library">Library</Link>;
}

/** What stores the folders of a profile, and says which came. */
const keepsFolders =
  (profile: Profile): Answers[string] =>
  ({ body }) => {
    const folders = (body.folders as Profile["folders"]).map((each) => ({ ...each, videos: 1 }));
    return [200, { ...profile, version: profile.version + 1, folders }];
  };

/** Stores as the API does, for two profiles. */
function open(more: Answers = {}, at = "/profiles/1") {
  const stored = new Map([family, kids].map((each) => [each.id, each]));
  const save = (id: number, change: Partial<Profile>) => {
    const next = { ...(stored.get(id) as Profile), ...change };
    next.version += 1;
    stored.set(id, next);
    return next;
  };
  const answers: Answers = {
    "GET /profiles": () => page(...stored.values()),
    "GET /languages": () => page(...languages),
    "GET /roots": () => page(...roots),
    "GET /progress": () => [200, idle],
    "POST /profiles/1/preview": ({ body }) => [
      200,
      {
        now: [counted("en", 120), counted("es", 7)],
        after: (body.rules as Rule[]).map(({ language, unless_audio }) =>
          counted(language, unless_audio ? 80 : language === "es" ? 7 : 120),
        ),
        title: null,
      },
    ],
    "POST /profiles/2/preview": () => [200, { now: [counted("sv", 3)], after: [], title: null }],
    "PUT /profiles/1": ({ body }) => {
      const { version, make_default: _, ...change } = body as unknown as Profile & { make_default: boolean };
      if (version !== stored.get(1)?.version) return refusal(409, "profile_changed", "Load it again.");
      return [200, save(1, change)];
    },
    ...more,
  };
  const changes = serve(answers);
  show(
    <>
      <Elsewhere />
      <Routes>
        <Route path="/profiles/*" element={<Profiles />} />
        <Route path="/library" element={<p>All titles</p>} />
      </Routes>
    </>,
    at,
  );
  return {
    saves: () => changes.filter(({ path }) => !path.endsWith("/preview")),
    previews: () => changes.filter(({ path }) => path.endsWith("/preview")),
    save,
    stored,
  };
}
const button = (name: string | RegExp) => screen.getByRole("button", { name });
const press = async (name: string | RegExp) => fireEvent.click(await screen.findByRole("button", { name }));
const choose = async (name: string, value: string) =>
  fireEvent.change(await screen.findByRole("combobox", { name }), { target: { value } });
const type = (name: string, value: string, role = "textbox") =>
  fireEvent.change(screen.getByRole(role, { name }), { target: { value } });
const names = () => screen.getAllByRole("heading", { level: 3 }).map(({ textContent }) => textContent);
const saved = () => screen.findByText("Saved.");

beforeEach(forgetDrafts);
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

test("the address without a profile opens the default one", async () => {
  open({}, "/profiles");
  expect(await screen.findByRole("heading", { level: 2, name: "Family" })).toBeTruthy();
  expect(screen.getByRole("link", { name: "Family Default, 96 movies, 4 series" })).toBeTruthy();
  expect(screen.getByRole("link", { name: "96 movies" }).getAttribute("href")).toBe(
    "/library?kind=movie&profile=1",
  );
});

test("an address of no profile says so", async () => {
  open({}, "/profiles/77");
  expect(await screen.findByText("There is no such profile.")).toBeTruthy();
});

test("the preview says what a change does before it is saved", async () => {
  const { previews, saves } = open();
  await screen.findByRole("heading", { name: "Missing now" });
  await waitFor(() => expect(screen.getByText("English", { selector: "dt *" })).toBeTruthy());
  await choose("English: when", "unless");
  expect(screen.getByRole("heading", { name: "Missing if you save" })).toBeTruthy();
  // Until the new numbers are there, the old ones are not shown as if they were.
  expect(screen.queryByText("120")).toBeNull();
  await waitFor(() => expect(document.body.textContent).toContain("120 becomes 80"));
  expect(previews().at(-1)?.body.rules).toMatchObject([{ unless_audio: true }, { unless_audio: false }]);
  expect(saves()).toEqual([]);
});

test("a late answer about older rules is not shown", async () => {
  const slow = later();
  let calls = 0;
  open({
    "POST /profiles/1/preview": ({ body }) => {
      calls += 1;
      if (calls === 2) return slow.answer;
      const missing = calls === 1 ? 120 : 55;
      return [
        200,
        {
          now: [counted("en", 120), counted("es", 7)],
          after: (body.rules as Rule[]).map(({ language }) => counted(language, missing)),
          title: null,
        },
      ];
    },
  });
  await choose("English: when", "unless");
  await waitFor(() => expect(calls).toBe(2));
  await choose("English: how important", "optional");
  await waitFor(() => expect(document.body.textContent).toContain("120 becomes 55"));
  await act(async () =>
    slow.give([200, { now: [counted("en", 120)], after: [counted("en", 99)], title: null }]),
  );
  expect(document.body.textContent).not.toContain("99");
});

test("languages are added, ordered and removed, and saved in words of the API", async () => {
  const { saves } = open();
  await press("Move Spanish up");
  expect(names()).toEqual(["Spanish", "English"]);
  type("Add a language", "arab", "searchbox");
  await press(/^Add Arabic/);
  await press("Remove English");
  await waitFor(() => expect(document.body.textContent).toContain("120, no longer wanted"));
  expect(document.body.textContent).toMatch(/Arabic120, new/);
  await press("Save changes");
  await saved();
  expect(saves()).toHaveLength(1);
  expect(saves()[0]?.body).toEqual({
    ...{ name: "Family", version: 3, make_default: false },
    ...{ count_text: true, count_picture: true, hearing_impaired: "accept" },
    rules: [rule("es", { choices: ["es-419", "es-ES", "es"] }), rule("ar")],
  });
  expect(button("Save changes")).toHaveProperty("disabled", true);
});

test("variants are refused and put in another order, and one always counts", async () => {
  const { saves } = open();
  await press(/^Spanish: .*variants count/);
  fireEvent.click(screen.getByRole("checkbox", { name: "Spanish, region unknown" }));
  await press("Move European Spanish up");
  expect(button(/^Spanish: 2 of 3 variants count/).textContent).toContain("European Spanish first");
  await press("Save changes");
  await saved();
  expect(saves()[0]?.body.rules).toMatchObject([{}, { choices: ["es-ES", "es-419"] }]);
  fireEvent.click(screen.getByRole("checkbox", { name: "European Spanish" }));
  expect(screen.getByRole("checkbox", { name: "Latin American Spanish" })).toHaveProperty("disabled", true);
});

test("a change that is taken back is none", async () => {
  open();
  await choose("English: when", "unless");
  expect(button("Discard")).toBeTruthy();
  await choose("English: when", "always");
  expect(screen.queryByRole("button", { name: "Discard" })).toBeNull();
  expect(button("Save changes")).toHaveProperty("disabled", true);
});

test("discarding brings back what is stored", async () => {
  open();
  await press(/^Spanish: .*variants count/);
  await press("Move European Spanish up");
  await press("Discard");
  await press(/^Spanish: .*variants count/);
  const boxes = screen.getAllByRole("checkbox").map((box) => box.closest("label")?.textContent);
  expect(boxes).toEqual(["Latin American Spanish", "European Spanish", "Spanish, region unknown"]);
});

test("neither text nor pictures cannot be saved", async () => {
  const { previews } = open({}, "/profiles/1?tab=preferences");
  fireEvent.click(await screen.findByRole("checkbox", { name: "Subtitles as text" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Subtitles as pictures" }));
  expect(screen.getByText("Let text or pictures count, or both.")).toBeTruthy();
  expect(button("Save changes")).toHaveProperty("disabled", true);
  expect(previews().every(({ body }) => body.count_text || body.count_picture)).toBe(true);
});

test("leaving with a change asks first, by a link and by the back button", async () => {
  open();
  await choose("English: when", "unless");
  fireEvent.click(screen.getByRole("link", { name: "Library" }));
  const asked = await screen.findByRole("dialog", { name: "Leave without saving?" });
  fireEvent.click(within(asked).getByRole("button", { name: "Cancel" }));
  expect(screen.getByRole("combobox", { name: "English: when" })).toHaveProperty("value", "unless");

  fireEvent.click(screen.getByRole("link", { name: /^Kids/ }));
  await press("Leave without saving");
  await screen.findByRole("heading", { level: 2, name: "Kids" });
  await act(async () => go(-1));
  await screen.findByRole("heading", { level: 2, name: "Family" });
  expect(await screen.findByRole("combobox", { name: "English: when" })).toHaveProperty("value", "always");
  await choose("English: when", "unless");
  await act(async () => go(1));
  expect(await screen.findByRole("dialog", { name: "Leave without saving?" })).toBeTruthy();
});

test("going back right after the question was closed asks again", async () => {
  open({}, "/profiles/2");
  await screen.findByRole("combobox", { name: "Swedish: when" });
  fireEvent.click(screen.getByRole("link", { name: /^Family/ }));
  await choose("English: when", "unless");
  await act(async () => go(-1));
  const question = await screen.findByRole<HTMLDialogElement>("dialog");
  await act(async () => {
    question.close();
    go(-1);
  });
  expect(screen.getByRole("dialog", { name: "Leave without saving?" })).toBeTruthy();
});

test("closing the tab asks only with a change", async () => {
  open();
  const close = () => {
    const event = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(event);
    return event.defaultPrevented;
  };
  await screen.findByRole("combobox", { name: "English: when" });
  expect(close()).toBe(false);
  await choose("English: when", "unless");
  expect(close()).toBe(true);
});

test("another part of the profile is opened without a question, and keeps the change", async () => {
  open();
  await choose("English: when", "unless");
  fireEvent.click(screen.getByRole("link", { name: "Preferences" }));
  fireEvent.click(await screen.findByRole("link", { name: "Languages" }));
  expect(await screen.findByRole("combobox", { name: "English: when" })).toHaveProperty("value", "unless");
});

test("a change from elsewhere is told, and what was typed here stays until it is saved again", async () => {
  const { save, saves, stored } = open();
  await choose("English: when", "unless");
  save(1, { rules: [rule("en"), rule("ar")], count_picture: false });
  await press("Save changes");
  const told = await screen.findByText("This profile was changed somewhere else meanwhile.");
  const lines = within(told.closest(".failure") as HTMLElement).getAllByRole("listitem");
  expect(lines.map(({ textContent }) => textContent?.replace(/[\u2068\u2069]/g, ""))).toEqual([
    "Arabic was added.",
    "Spanish was removed.",
    "Subtitles as pictures do not count.",
  ]);
  expect(screen.getByRole("combobox", { name: "English: when" })).toHaveProperty("value", "unless");
  expect(stored.get(1)?.version).toBe(4);
  await press("Save changes");
  await saved();
  expect(saves().map(({ body }) => body.version)).toEqual([3, 4]);
  expect(stored.get(1)?.rules.map(({ language }) => language)).toEqual(["en", "es"]);
  expect(screen.queryByText("This profile was changed somewhere else meanwhile.")).toBeNull();
});

test("a profile that was deleted elsewhere can be saved again", async () => {
  const { stored, saves } = open(
    {
      "PUT /profiles/2": () => refusal(404, "not_found", "There is no such profile."),
      "POST /profiles": ({ body }) => {
        const made = { ...kids, ...(body as Partial<Profile>), id: 9, version: 1, folders: [] };
        stored.set(9, made);
        return [201, made];
      },
      "PUT /profiles/9/folders": () => {
        const made = { ...(stored.get(9) as Profile), version: 2, folders: kids.folders };
        stored.set(9, made);
        return [200, made];
      },
      "POST /profiles/9/preview": () => [200, { now: [], after: [], title: null }],
    },
    "/profiles/2",
  );
  await choose("Swedish: when", "unless");
  stored.delete(2);
  await press("Save changes");
  expect(await screen.findByText(/was deleted somewhere else/)).toBeTruthy();
  expect(screen.getByRole("combobox", { name: "Swedish: when" })).toHaveProperty("value", "unless");
  await press("Save changes");
  await waitFor(() => expect(stored.get(9)?.folders).toHaveLength(1));
  await waitFor(() => expect(screen.queryByText(/was deleted somewhere else/)).toBeNull());
  expect(saves().map(({ method, path }) => `${method} ${path}`)).toEqual([
    "PUT /profiles/2",
    "POST /profiles",
    "PUT /profiles/9/folders",
  ]);
});

test("a folder that is still being typed is saved too, and one that is taken is told at once", async () => {
  const { saves, stored } = open(
    {
      "PUT /profiles/1/folders": ({ body }) => {
        const folders = (body.folders as Profile["folders"]).map((each) => ({ ...each, videos: 0 }));
        const next = { ...(stored.get(1) as Profile), version: 4, folders };
        stored.set(1, next);
        return [200, next];
      },
    },
    "/profiles/1?tab=use",
  );
  await screen.findByRole("textbox", { name: "Folder in it" });
  type("Folder in it", "/media/movies/Kids/");
  expect(screen.getByText("has this folder already.", { exact: false }).textContent).toBe(
    "Kids has this folder already.",
  );
  expect(button("Add folder")).toHaveProperty("disabled", true);
  await choose("Library folder", "1");
  type("Folder in it", "Classics/");
  await press("Save changes");
  await saved();
  expect(saves()).toEqual([
    {
      method: "PUT",
      path: "/profiles/1/folders",
      body: { version: 3, folders: [{ root_id: 1, folder: "Classics" }] },
    },
  ]);
  expect(await screen.findByText("No videos there")).toBeTruthy();
  expect(screen.getByRole("textbox", { name: "Folder in it" })).toHaveProperty("value", "");
});

test("a stored folder is taken out", async () => {
  const { saves } = open(
    { "PUT /profiles/2/folders": () => [200, { ...kids, version: 2, folders: [] }] },
    "/profiles/2?tab=use",
  );
  await press("Remove /media/movies/Kids");
  expect(screen.queryByText("/media/movies/Kids")).toBeNull();
  await press("Save changes");
  await saved();
  expect(saves().map(({ body }) => body)).toEqual([{ version: 1, folders: [] }]);
});

test("when only the folders are refused, the rest is saved and the folder stays", async () => {
  const { saves } = open(
    { "PUT /profiles/1/folders": () => refusal(409, "folder_taken", "The profile Kids has one of these.") },
    "/profiles/1?tab=use",
  );
  await screen.findByRole("textbox", { name: "Name" });
  type("Name", "Everyone");
  await choose("Library folder", "1");
  type("Folder in it", "Classics");
  await press("Add folder");
  await press("Save changes");
  expect(
    await screen.findByText("Everything but the folders was saved. The profile Kids has one of these."),
  ).toBeTruthy();
  expect(screen.getByText("Not saved yet")).toBeTruthy();
  await press("Save changes");
  await waitFor(() => expect(saves()).toHaveLength(3));
  expect(saves().map(({ path, body }) => [path, body.version])).toEqual([
    ["/profiles/1", 3],
    ["/profiles/1/folders", 4],
    ["/profiles/1/folders", 4],
  ]);
});

test("what is changed while it is saved stays unsaved", async () => {
  const slow = later();
  open({ "PUT /profiles/1": () => slow.answer });
  await choose("English: when", "unless");
  await press("Save changes");
  await choose("Spanish: when", "unless");
  const rules = [rule("en", { unless_audio: true }), family.rules[1]];
  await act(async () => slow.give([200, { ...family, version: 4, rules }]));
  expect(screen.getByRole("combobox", { name: "Spanish: when" })).toHaveProperty("value", "unless");
  expect(await screen.findByRole("button", { name: "Discard" })).toBeTruthy();
  expect(screen.queryByText("Saved.")).toBeNull();
});

test("a change outlives signing in again", async () => {
  open();
  await choose("English: when", "unless");
  document.body.replaceChildren();
  open();
  expect(await screen.findByRole("combobox", { name: "English: when" })).toHaveProperty("value", "unless");
});

test("a new profile is stored first and then opened", async () => {
  const { stored, saves } = open(
    {
      "POST /profiles": ({ body }) => {
        const made = { ...kids, ...(body as Partial<Profile>), id: 3, movies: 0, series: 0, folders: [] };
        stored.set(3, made);
        return [201, made];
      },
      "POST /profiles/3/preview": () => [200, { now: [], after: [], title: null }],
    },
    "/profiles/new",
  );
  await screen.findByRole("textbox", { name: "Name" });
  type("Name", "Guests");
  await choose("Languages", "1");
  await press("Create profile");
  expect(await screen.findByRole("heading", { level: 2, name: "Guests" })).toBeTruthy();
  expect(saves()[0]?.body).toMatchObject({ name: "Guests", rules: family.rules });
  expect(await screen.findByText("No video uses it.")).toBeTruthy();
});

test("a name that is taken is told, and the name stays", async () => {
  open(
    { "POST /profiles": () => refusal(409, "name_taken", "Another profile has this name.") },
    "/profiles/new",
  );
  await screen.findByRole("textbox", { name: "Name" });
  type("Name", "Kids");
  await press("Create profile");
  expect(await screen.findByText("Another profile has this name.")).toBeTruthy();
  expect(screen.getByRole("textbox", { name: "Name" })).toHaveProperty("value", "Kids");
  fireEvent.click(screen.getByRole("link", { name: "Library" }));
  expect(await screen.findByRole("dialog", { name: "Leave without saving?" })).toBeTruthy();
});

test("deleting tells why it is refused, and leads to the default profile when it is done", async () => {
  let isRefused = true;
  const { stored } = open(
    {
      "DELETE /profiles/2": () => {
        if (isRefused) return refusal(409, "profile_assigned", "This profile is still chosen for a folder.");
        stored.delete(2);
        return [200, null];
      },
    },
    "/profiles/2?tab=use",
  );
  await press("Delete profile");
  const dialog = screen.getByRole("dialog", { name: /Delete .Kids.\?/ });
  fireEvent.click(within(dialog).getByRole("button", { name: "Delete profile" }));
  expect(await within(dialog).findByText("This profile is still chosen for a folder.")).toBeTruthy();
  isRefused = false;
  fireEvent.click(within(dialog).getByRole("button", { name: "Delete profile" }));
  expect(await screen.findByRole("heading", { level: 2, name: "Family" })).toBeTruthy();
  expect(screen.queryByRole("link", { name: /^Kids/ })).toBeNull();
});

test("the default profile cannot be deleted, and another one can take its place", async () => {
  const asked: unknown[] = [];
  const { stored } = open(
    {
      "PUT /profiles/2": ({ body }) => {
        asked.push(body.make_default);
        const next = { ...kids, version: 2, is_default: true };
        stored.set(2, next);
        stored.set(1, { ...family, is_default: false });
        return [200, next];
      },
    },
    "/profiles/2?tab=use",
  );
  fireEvent.click(await screen.findByRole("checkbox", { name: "Use this profile where no other is set" }));
  await press("Save changes");
  await saved();
  expect(asked).toEqual([true]);
  expect(screen.getByRole("checkbox")).toHaveProperty("disabled", true);
  expect(screen.queryByRole("button", { name: "Delete profile" })).toBeNull();
  await waitFor(() =>
    expect(queryClient.getQueryData(profilesQuery.queryKey)?.map(({ is_default }) => is_default)).toEqual([
      false,
      true,
    ]),
  );
});

test("a title shows what the rules on the screen would make of it", async () => {
  const { previews } = open({
    "GET /titles": ({ query }) =>
      page(...(query.kind === "movie" ? [{ id: 21, name: "Paper Boats", year: 1994 }] : [])),
    "POST /profiles/1/preview": ({ body }) => [
      200,
      {
        ...{ now: [counted("en", 120)], after: [counted("en", 120)] },
        title: body.title_id
          ? [
              {
                ...{ ...counted("en", 1), required: true, percent: 0 },
                ...{ status: "missing", reason: "forced_only", choice: null },
              },
            ]
          : null,
      },
    ],
  });
  await screen.findByRole("heading", { name: "Try it on a title" });
  type("Find", "paper", "searchbox");
  await press(/^Paper Boats/);
  expect(
    await screen.findByText("There is only a forced one, which does not cover the whole video."),
  ).toBeTruthy();
  expect(previews().at(-1)?.body.title_id).toBe(21);
});

test("a whole library that is chosen is told and saved without a click more", async () => {
  const { saves } = open({ "PUT /profiles/1/folders": keepsFolders(family) }, "/profiles/1?tab=use");
  await choose("Library folder", "2");
  expect(screen.getByText("is saved too.", { exact: false }).textContent).toBe("/media/series is saved too.");
  await press("Save changes");
  await saved();
  expect(saves().map(({ body }) => body)).toEqual([{ version: 3, folders: [{ root_id: 2, folder: "" }] }]);
});

const library = () => screen.getByRole("combobox", { name: "Library folder" });
const told = () => screen.getByText("is saved too.", { exact: false }).textContent;

test("a library that is selected is one that was chosen, also the first", async () => {
  const { saves } = open({ "PUT /profiles/1/folders": keepsFolders(family) }, "/profiles/1?tab=use");
  await screen.findByRole("textbox", { name: "Folder in it" });
  expect(library()).toHaveProperty("value", "");
  expect(button("Add folder")).toHaveProperty("disabled", true);
  await choose("Library folder", "2");
  await choose("Library folder", "1");
  expect(told()).toBe("/media/movies is saved too.");
  type("Name", "Everyone");
  await press("Save changes");
  await saved();
  expect(saves().at(-1)?.body.folders).toEqual([{ root_id: 1, folder: "" }]);
  expect(library()).toHaveProperty("value", "");
  await choose("Library folder", "2");
  await choose("Library folder", "");
  expect(screen.queryByRole("button", { name: "Discard" })).toBeNull();
});

test("after a folder was added, the next one can be chosen from the keyboard", async () => {
  open({}, "/profiles/1?tab=use");
  await choose("Library folder", "2");
  button("Add folder").focus();
  await press("Add folder");
  expect(screen.getByText("Not saved yet")).toBeTruthy();
  expect(document.activeElement).toBe(library());
});

test("a folder without a library is not saved, and that is said on every part of the page", async () => {
  const { saves } = open({ "PUT /profiles/1/folders": keepsFolders(family) }, "/profiles/1?tab=use");
  await screen.findByRole("textbox", { name: "Folder in it" });
  type("Folder in it", "Classics");
  expect(screen.getByText("Choose the library that it is in.")).toBeTruthy();
  expect(button("Save changes")).toHaveProperty("disabled", true);
  fireEvent.click(screen.getByRole("link", { name: "Preferences" }));
  expect(await screen.findByText("The folder under Name and use is in no library yet.")).toBeTruthy();
  fireEvent.click(screen.getByRole("link", { name: "Name and use" }));
  await choose("Library folder", "2");
  await press("Save changes");
  await saved();
  expect(saves().at(-1)?.body.folders).toEqual([{ root_id: 2, folder: "Classics" }]);
});

test("a pasted path finds its library, and one of no library is not made into a folder", async () => {
  const { saves } = open({ "PUT /profiles/1/folders": keepsFolders(family) }, "/profiles/1?tab=use");
  await screen.findByRole("textbox", { name: "Folder in it" });
  type("Folder in it", "/mnt/other/Kids");
  expect(screen.getByText("is in no library folder.", { exact: false }).textContent).toBe(
    "/mnt/other/Kids is in no library folder.",
  );
  expect(button("Save changes")).toHaveProperty("disabled", true);
  await choose("Library folder", "1");
  expect(button("Save changes")).toHaveProperty("disabled", true);
  type("Folder in it", "/media/series/Kids/");
  expect(told()).toBe("/media/series/Kids is saved too.");
  expect(library()).toHaveProperty("value", "2");
  await press("Save changes");
  await saved();
  expect(saves().at(-1)?.body.folders).toEqual([{ root_id: 2, folder: "Kids" }]);
});

test("a library chosen after a path was pasted wins, and the folder in it stays", async () => {
  open({}, "/profiles/1?tab=use");
  await screen.findByRole("textbox", { name: "Folder in it" });
  type("Folder in it", "/media/series/Drama/Old");
  await choose("Library folder", "1");
  expect(library()).toHaveProperty("value", "1");
  expect(screen.getByRole("textbox", { name: "Folder in it" })).toHaveProperty("value", "Drama/Old");
  expect(told()).toBe("/media/movies/Drama/Old is saved too.");
});

test.each(["/media//movies/A", "/media/./movies/A/", "//media/movies/./A"])(
  "%s is a folder of the library",
  async (path) => {
    open({}, "/profiles/1?tab=use");
    await screen.findByRole("textbox", { name: "Folder in it" });
    type("Folder in it", path);
    expect(told()).toBe("/media/movies/A is saved too.");
  },
);

test("open variants follow an order that was changed elsewhere", async () => {
  const { save, saves } = open();
  await press(/^Spanish: .*variants count/);
  save(1, { rules: [rule("en"), rule("es", { choices: ["es", "es-ES", "es-419"] })] });
  await act(() => queryClient.refetchQueries({ queryKey: profilesQuery.queryKey }));
  await waitFor(() =>
    expect(screen.getAllByRole("checkbox").map((box) => box.closest("label")?.textContent)).toEqual([
      "Spanish, region unknown",
      "European Spanish",
      "Latin American Spanish",
    ]),
  );
  fireEvent.click(screen.getByRole("checkbox", { name: "European Spanish" }));
  await press("Save changes");
  await saved();
  expect(saves()[0]?.body.rules).toMatchObject([{}, { choices: ["es", "es-419"] }]);
});

/** Kids, deleted elsewhere while it is on the screen. Saved again it is 9. */
function openDeleted(more: Answers = {}) {
  const gone = open(
    {
      "PUT /profiles/2": () => refusal(404, "not_found", "There is no such profile."),
      "POST /profiles": ({ body }) => {
        if (gone.stored.has(9)) return refusal(409, "name_taken", "Another profile has this name.");
        const made = { ...kids, ...(body as Partial<Profile>), id: 9, version: 1, folders: [] };
        gone.stored.set(9, made);
        return [201, made];
      },
      "PUT /profiles/9": ({ body }) => {
        const { make_default, ...change } = body as unknown as Profile & { make_default: boolean };
        return [200, gone.save(9, { ...change, is_default: make_default, version: change.version })];
      },
      "PUT /profiles/9/folders": ({ body }) => [
        200,
        gone.save(9, {
          folders: (body.folders as Profile["folders"]).map((each) => ({ ...each, videos: 1 })),
        }),
      ],
      "POST /profiles/9/preview": () => [200, { now: [], after: [], title: null }],
      ...more,
    },
    "/profiles/2?tab=use",
  );
  return gone;
}
const calls = (sent: { method: string; path: string }[]) =>
  sent.map(({ method, path }) => `${method} ${path}`);

test("a deleted profile that is saved again is the default when that was ticked", async () => {
  const { stored, saves } = openDeleted();
  fireEvent.click(await screen.findByRole("checkbox"));
  stored.delete(2);
  await press("Save changes");
  await screen.findByText(/was deleted somewhere else/);
  await press("Save changes");
  await saved();
  expect(stored.get(9)).toMatchObject({ is_default: true, folders: [{ root_id: 1, folder: "Kids" }] });
  expect(calls(saves())).toEqual([
    "PUT /profiles/2",
    "POST /profiles",
    "PUT /profiles/9",
    "PUT /profiles/9/folders",
  ]);
});

test("when the folders of a profile that was made again are refused, it is not made twice", async () => {
  const { stored, saves } = openDeleted({
    "PUT /profiles/9/folders": () => refusal(409, "folder_taken", "Family has it."),
  });
  await screen.findByRole("textbox", { name: "Name" });
  type("Name", "Children");
  stored.delete(2);
  await press("Save changes");
  await screen.findByText(/was deleted somewhere else/);
  await press("Save changes");
  expect(await screen.findByText(/Family has it\./)).toBeTruthy();
  expect(await screen.findByRole("heading", { level: 2, name: "Children" })).toBeTruthy();
  await press("Save changes");
  await waitFor(() => expect(saves()).toHaveLength(4));
  expect(calls(saves()).filter((call) => call === "POST /profiles")).toHaveLength(1);
  expect(screen.queryByText(/Another profile has this name/)).toBeNull();
});

test("what is changed while a deleted profile is made again stays unsaved", async () => {
  const slow = later();
  const { stored } = openDeleted({ "POST /profiles": () => slow.answer });
  await screen.findByRole("textbox", { name: "Name" });
  type("Name", "Children");
  stored.delete(2);
  await press("Save changes");
  await screen.findByText(/was deleted somewhere else/);
  await press("Save changes");
  type("Name", "Young ones");
  const made = { ...kids, id: 9, name: "Children", folders: [] };
  stored.set(9, made);
  await act(async () => slow.give([201, made]));
  await waitFor(() => expect(stored.get(9)?.folders).toHaveLength(1));
  expect(await screen.findByRole("heading", { level: 2, name: "Children" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Discard" })).toBeTruthy();
  fireEvent.click(screen.getByRole("link", { name: "Name and use" }));
  expect(await screen.findByRole("textbox", { name: "Name" })).toHaveProperty("value", "Young ones");
});

test("folders that were not saved because of a change elsewhere do not deny the rest", async () => {
  open(
    { "PUT /profiles/1/folders": () => refusal(409, "profile_changed", "Load it again.") },
    "/profiles/1?tab=use",
  );
  await screen.findByRole("textbox", { name: "Name" });
  type("Name", "Everyone");
  await choose("Library folder", "1");
  type("Folder in it", "Classics");
  await press("Save changes");
  expect(await screen.findByText(/^Everything but the folders was saved/)).toBeTruthy();
  expect(screen.queryByText(/This was not saved/)).toBeNull();
});

test("the name of a new profile outlives signing in again", async () => {
  open({}, "/profiles/new");
  await screen.findByRole("textbox", { name: "Name" });
  type("Name", "Guests");
  await choose("Languages", "2");
  cleanup();
  open({}, "/profiles/new");
  expect(await screen.findByRole("textbox", { name: "Name" })).toHaveProperty("value", "Guests");
  expect(screen.getByRole("combobox", { name: "Languages" })).toHaveProperty("value", "2");
  fireEvent.click(screen.getByRole("link", { name: "Library" }));
  await press("Leave without saving");
  await act(async () => go(-1));
  expect(await screen.findByRole("textbox", { name: "Name" })).toHaveProperty("value", "");
});

test("a name does not turn the words before it around", async () => {
  open({}, "/profiles/new");
  await screen.findByRole("combobox", { name: "Languages" });
  expect(screen.getByRole("option", { name: /Kids/ }).textContent).toBe("As in \u2068Kids\u2069");
});

test("when the coverage is counted anew, the profiles and the preview are too", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  let evaluations = 9;
  const { save, previews } = open({ "GET /progress": () => [200, { ...idle, evaluations }] });
  await screen.findByRole("link", { name: "96 movies" });
  await pass(3);
  const before = previews().length;
  save(1, { movies: 97, version: 2 });
  evaluations = 0;
  await pass(4);
  expect(screen.getByRole("link", { name: "97 movies" })).toBeTruthy();
  expect(previews().length).toBeGreaterThan(before);
});

/** As after a reload: only what the browser stored is left. */
async function reload(at = "/profiles/1") {
  cleanup();
  vi.resetModules();
  const [{ serve, show }, { default: Page }] = await Promise.all([
    import("../test-api"),
    import("./Profiles"),
  ]);
  serve({
    "GET /profiles": () => page(family, kids),
    "GET /languages": () => page(...languages),
    "GET /roots": () => page(...roots),
    "GET /progress": () => [200, idle],
    "POST /profiles/1/preview": () => [200, { now: [], after: [], title: null }],
  });
  show(
    <Routes>
      <Route path="/profiles/*" element={<Page />} />
    </Routes>,
    at,
  );
}

test("a change outlives a reload, until it is saved or discarded", async () => {
  open();
  await choose("English: when", "unless");
  await reload();
  expect(await screen.findByRole("combobox", { name: "English: when" })).toHaveProperty("value", "unless");
  await press("Discard");
  await reload();
  expect(await screen.findByRole("combobox", { name: "English: when" })).toHaveProperty("value", "always");
  expect(sessionStorage.length).toBe(0);
});

test("signing out in another tab takes the drafts of this one too", async () => {
  open();
  await choose("English: when", "unless");
  localStorage.setItem("signed-out", "1");
  act(() => void dispatchEvent(new StorageEvent("storage", { key: "signed-out", newValue: "1" })));
  expect(screen.getByRole("combobox", { name: "English: when" })).toHaveProperty("value", "always");
  expect(sessionStorage.length).toBe(0);
});

test("a tab that was thrown away while another one signed out has no drafts either", async () => {
  open();
  await choose("English: when", "unless");
  localStorage.setItem("signed-out", "1");
  await reload();
  expect(await screen.findByRole("combobox", { name: "English: when" })).toHaveProperty("value", "always");
  await choose("English: when", "unless");
  await reload();
  expect(await screen.findByRole("combobox", { name: "English: when" })).toHaveProperty("value", "unless");
});

test.each([
  ["no JSON", "{"],
  ["nothing", "null"],
  ["a list", "[]"],
  ["a draft without its parts", '{"profiles":[{"base":{"id":1}}],"fresh":4}'],
  [
    "a rule without its variants",
    JSON.stringify({
      profiles: [
        {
          base: family,
          edited: { ...family, makes_default: false, rules: [{ language: "en" }] },
          typed: null,
        },
      ],
    }),
  ],
])("stored drafts that are %s are left alone", async (_, text) => {
  sessionStorage.setItem("drafts", text);
  await reload();
  expect(await screen.findByRole("combobox", { name: "English: when" })).toHaveProperty("value", "always");
  expect(button("Save changes")).toHaveProperty("disabled", true);
});

test("where the browser stores nothing, the page works all the same", async () => {
  vi.stubGlobal("sessionStorage", {
    getItem() {
      throw new DOMException("no", "SecurityError");
    },
    setItem() {
      throw new DOMException("no", "SecurityError");
    },
    removeItem() {
      throw new DOMException("no", "SecurityError");
    },
  });
  await reload();
  await choose("English: when", "unless");
  expect(button("Discard")).toBeTruthy();
});

test("the buttons to save stand above the keyboard of a phone, until nothing is unsaved", async () => {
  const view = Object.assign(new EventTarget(), { scale: 1, offsetTop: 0, height: innerHeight });
  vi.stubGlobal("visualViewport", view);
  const lifted = () => document.documentElement.style.getPropertyValue("--keyboard");
  open();
  await choose("English: when", "unless");
  expect(lifted()).toBe("0px");
  const shown = vi.spyOn(Element.prototype, "scrollIntoView");
  const field = screen.getByRole("combobox", { name: "English: when" });
  field.focus();
  shown.mockClear();
  view.height -= 300;
  view.dispatchEvent(new Event("resize"));
  expect(lifted()).toBe("300px");
  expect(shown.mock.contexts).toEqual([field]);
  view.offsetTop = 100;
  view.dispatchEvent(new Event("scroll"));
  expect(lifted()).toBe("200px");
  expect(shown).toHaveBeenCalledTimes(1);
  view.scale = 2;
  view.dispatchEvent(new Event("scroll"));
  expect(lifted()).toBe("0px");
  await press("Discard");
  expect(lifted()).toBe("");
});

test("a change that is taken back while it is saved is the newest one", async () => {
  const slow = later();
  const { saves } = open({ "PUT /profiles/1": () => slow.answer });
  await choose("English: when", "unless");
  await press("Save changes");
  await choose("English: when", "always");
  await waitFor(() => expect(saves()).toHaveLength(1));
  const rules = [rule("en", { unless_audio: true }), family.rules[1]];
  await act(async () => slow.give([200, { ...family, version: 4, rules }]));
  expect(await screen.findByRole("button", { name: "Discard" })).toBeTruthy();
  expect(screen.getByRole("combobox", { name: "English: when" })).toHaveProperty("value", "always");
  expect(screen.queryByText("Saved.")).toBeNull();
  expect(button("Save changes")).toHaveProperty("disabled", false);
});

test("a change that is taken back while saving fails is none", async () => {
  const slow = later();
  open({ "PUT /profiles/1": () => slow.answer });
  await choose("English: when", "unless");
  await press("Save changes");
  await choose("English: when", "always");
  await act(async () => slow.give(refusal(503, "busy", "SubMon is busy.")));
  await waitFor(() => expect(screen.queryByRole("button", { name: "Discard" })).toBeNull());
  expect(sessionStorage.length).toBe(0);
});

const COUNTED = [
  ["titles", {}],
  ["title", 1],
  ["overview", {}],
  ["atlas", {}],
  ["review", "language", 1],
];
test.each([
  ["", keepsFolders(family)],
  [", also when only a part was saved", () => refusal(503, "busy", "SubMon is busy.")],
] as const)("what was counted before a profile was saved is old%s", async (_, folders) => {
  open({ "PUT /profiles/1/folders": folders }, "/profiles/1?tab=use");
  await screen.findByRole("textbox", { name: "Name" });
  for (const queryKey of COUNTED) queryClient.setQueryData(queryKey, {});
  type("Name", "Everyone");
  await choose("Library folder", "1");
  await press("Add folder");
  await press("Save changes");
  await waitFor(() =>
    expect(COUNTED.map((queryKey) => queryClient.getQueryState(queryKey)?.isInvalidated)).toEqual(
      COUNTED.map(() => true),
    ),
  );
});

test("a profile without a name says why it cannot be saved", async () => {
  open({}, "/profiles/1?tab=use");
  await screen.findByRole("textbox", { name: "Name" });
  type("Name", " ");
  expect(button("Save changes")).toHaveProperty("disabled", true);
  expect(screen.getByText("Give the profile a name.")).toBeTruthy();
});

test("a chosen folder whose library is gone can be left out", async () => {
  let there = roots;
  open({ "GET /roots": () => page(...there) }, "/profiles/1?tab=use");
  await choose("Library folder", "1");
  there = [];
  await act(() => queryClient.refetchQueries(rootsQuery));
  expect(await screen.findByText("No library was added yet.")).toBeTruthy();
  await press("Leave the folder out");
  expect(screen.queryByRole("button", { name: "Discard" })).toBeNull();
});

test("a folder removed and a default taken back while a deleted profile is made again are kept", async () => {
  const slow = later();
  const { stored, saves } = openDeleted({ "POST /profiles": () => slow.answer });
  fireEvent.click(await screen.findByRole("checkbox"));
  stored.delete(2);
  await press("Save changes");
  await screen.findByText(/was deleted somewhere else/);
  await press("Save changes");
  await press(/^Remove .*Kids/);
  fireEvent.click(screen.getByRole("checkbox"));
  const made = { ...kids, id: 9, version: 1, folders: [] };
  stored.set(9, made);
  await act(async () => slow.give([201, made]));
  await waitFor(() => expect(stored.get(9)?.folders).toHaveLength(1));
  expect(await screen.findByRole("button", { name: "Discard" })).toBeTruthy();
  expect(screen.queryByText("Saved.")).toBeNull();
  expect(stored.get(9)?.is_default).toBe(false);
  await press("Save changes");
  await saved();
  expect(saves().at(-1)).toMatchObject({ path: "/profiles/9/folders", body: { folders: [] } });
});
