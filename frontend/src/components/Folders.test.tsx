import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { expect, test } from "vitest";
import {
  type FolderCheck,
  type Library,
  type LibraryFolder,
  librariesQuery,
  queryClient,
  type Root,
  rootsQuery,
  type Server,
} from "../api";
import { type Answers, page, refusal, show as render, type Sent, serve } from "../test-api";
import { Folders } from "./Folders";

const server = { id: 1, name: "Living room", roots_to_link: [] } as unknown as Server;
const check = (path: string, values: Partial<FolderCheck> = {}): FolderCheck => ({
  path,
  confirmed: true,
  problem: null,
  sampled: 40,
  found: 40,
  examples: [],
  ...values,
});
const folder = (name: string, values: Partial<LibraryFolder> = {}): LibraryFolder => ({
  server_folder: `/data/${name}`,
  root_id: null,
  sampled: 40,
  problem: null,
  suggestion: check(`/media/${name}`),
  ...values,
});
const library = (name: string, folders: LibraryFolder[], values: Partial<Library> = {}): Library => ({
  id: name,
  name,
  kind: "movie",
  problem: null,
  size: null,
  folders,
  ...values,
});

type Answer = (sent: Sent) => [number, unknown];

function show(libraries: Library[], answer: Answer, connected = server, more: Answers = {}) {
  const sent = serve({
    "GET /roots": () => page(...(queryClient.getQueryData(rootsQuery.queryKey) ?? [])),
    "POST /roots": answer,
    "POST /roots/check": answer,
    "PATCH /roots/7": answer,
    ...more,
  });
  queryClient.setQueryData(librariesQuery(1).queryKey, libraries);
  queryClient.setQueryData(rootsQuery.queryKey, []);
  render(<Folders server={connected} />);
  return sent;
}

let id = 0;
const added = ({ body }: Sent): [number, Partial<Root>] => {
  id += 1;
  return [201, { id, path: body.path as string }];
};
const row = (name: string) => within(screen.getByRole("group", { name: `/data/${name}` }));

test("folders are added one after another, and one that fails stops no other", async () => {
  const sent = show([library("Films", [folder("a"), folder("b"), folder("c")])], (asked) =>
    asked.body.path === "/media/b" ? refusal(409, "empty", "This folder is empty.") : added(asked),
  );
  fireEvent.click(screen.getByRole("button", { name: "Add 3 folders" }));
  await waitFor(() =>
    expect(sent.map(({ body }) => body.path)).toEqual(["/media/a", "/media/b", "/media/c"]),
  );
  expect(await row("a").findByText(/^Added/)).toBeTruthy();
  expect(await row("c").findByText(/^Added/)).toBeTruthy();
  expect((await row("b").findByRole("alert")).textContent).toContain("This folder is empty.");
  expect(sent.every(({ body }) => body.confirm === false)).toBe(true);
  expect(await screen.findByRole("button", { name: "Add 1 folder" })).toBeTruthy();
});

test("a folder that could not be checked needs an explicit yes", async () => {
  const unsure = check("/media/a", { confirmed: false, problem: "few_compared", sampled: 3, found: 3 });
  const sent = show([library("Films", [folder("a", { suggestion: unsure })])], added);
  expect(row("a").getByText(/could not be checked/)).toBeTruthy();
  const box = row("a").getByRole<HTMLInputElement>("checkbox", { name: "Add it anyway" });
  expect(box.checked).toBe(false);
  expect(screen.queryByRole("button", { name: /^Add \d/ })).toBeNull();
  fireEvent.click(box);
  fireEvent.click(screen.getByRole("button", { name: "Add 1 folder" }));
  await waitFor(() => expect(sent[0]?.body).toMatchObject({ path: "/media/a", confirm: true }));
});

test("a changed path is checked before it can be added", async () => {
  const lost = folder("a", { problem: "not_found", suggestion: null });
  const sent = show([library("Films", [lost, folder("b")])], (asked) =>
    asked.path === "/roots/check"
      ? [200, check("/films", { found: 38, examples: ["Heat/Heat.mkv"] })]
      : added(asked),
  );
  expect(row("a").getByRole<HTMLInputElement>("checkbox").disabled).toBe(true);
  fireEvent.change(row("a").getByLabelText("In SubMon"), { target: { value: "/films" } });
  fireEvent.click(row("a").getByRole("button", { name: "Check" }));
  expect(await row("a").findByText(/^The right folder, but some videos/)).toBeTruthy();
  expect(screen.getByRole("group", { name: "/data/a" }).textContent).toContain("Not found: Heat/Heat.mkv");
  expect(row("a").getByRole<HTMLInputElement>("checkbox").checked).toBe(true);
  fireEvent.change(row("a").getByLabelText("In SubMon"), { target: { value: "/other" } });
  expect(row("a").getByRole<HTMLInputElement>("checkbox").disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Add 1 folder" }));
  await waitFor(() => expect(sent.at(-1)?.body.path).toBe("/media/b"));
});

test("a root that needs its library again is linked, not added a second time", async () => {
  const roots_to_link = [{ id: 7, name: "Films", path: "/media/a", kind: "movie" as const }];
  const sent = show([library("Films", [folder("a")])], () => [200, { id: 7, path: "/media/a" }], {
    ...server,
    roots_to_link,
  });
  fireEvent.click(screen.getByRole("button", { name: "Link 1 folder" }));
  await waitFor(() =>
    expect(sent).toEqual([
      {
        method: "PATCH",
        path: "/roots/7",
        body: { link: { library_id: "Films", server_folder: "/data/a" }, confirm: false },
      },
    ]),
  );
});

test("libraries that SubMon does not read are named with the reason", () => {
  show(
    [
      library("Everything", [], { id: null, kind: null, problem: "mixed" }),
      library("Music", [], { id: null, kind: null, problem: "other_kind" }),
    ],
    added,
  );
  expect(screen.getByText("Everything").closest("li")?.textContent).toMatch(
    /movies and series in one library/i,
  );
  expect(screen.getByText("Music").closest("li")?.textContent).toMatch(/neither movies nor series/i);
});

test("when nothing was found, it says how folders get into SubMon", () => {
  show([library("Films", [folder("a", { problem: "not_found", suggestion: null })])], added);
  expect(screen.getByText(/have to be mounted/).textContent).toContain("/data/a");
});

test("each library has its true size beside its name, and only when the server tells it", () => {
  const episodes = { titles: 87, episodes: 5432 };
  show(
    [
      library("Films", [folder("a")], { size: { titles: 1234, episodes: null } }),
      library("Shows", [folder("b")], { kind: "series", size: episodes }),
      library("One", [folder("c")], { kind: "series", size: { titles: 1, episodes: 1 } }),
      library("Silent", [folder("d")]),
    ],
    added,
  );
  const names = screen.getAllByRole("heading", { level: 3 }).map(({ textContent }) => textContent);
  expect(names).toEqual([
    "Films 1,234 movies",
    "Shows 87 shows, 5,432 episodes",
    "One 1 show, 1 episode",
    "Silent Movies",
  ]);
});

test.each<[Partial<FolderCheck>, string]>([
  [{}, "The right folder: its videos are here."],
  [{ found: 38 }, "The right folder, but some videos that the server lists are not there."],
  [
    { problem: "few_files_found", found: 0 },
    "None of the 40 videos that were tried is here. This may be the wrong folder.",
  ],
  [
    { problem: "few_files_found", found: 3 },
    "Only 3 of the 40 videos that were tried are here. This may be the wrong folder.",
  ],
  [
    { problem: "few_files_found", found: 0, sampled: 1 },
    "The one video that was tried is not here. This may be the wrong folder.",
  ],
  [
    { problem: "few_compared", found: 2, sampled: 3 },
    "This could not be checked for certain: only 3 videos could be tried, and 2 are here.",
  ],
])("what was found in a folder is not told as the size of the library: %o", (values, told) => {
  show([library("Films", [folder("a", { suggestion: check("/media/a", values) })])], added);
  expect(row("a").getByRole("status").textContent).toBe(told);
});

const boxOf = (name: string) => row(name).getByRole<HTMLInputElement>("checkbox");
const typePath = (name: string, value: string) =>
  fireEvent.change(row(name).getByLabelText("In SubMon"), { target: { value } });

test("the typed path of a folder that needs its library is checked as that folder", async () => {
  const roots_to_link = [{ id: 7, name: "Films", path: "/media/own", kind: "movie" as const }];
  const connected = { ...server, roots_to_link };
  const answer: Answer = ({ path, body }) => {
    if (path === "/roots/7") return [200, { id: 7, path: "/media/own" }];
    return [
      200,
      check("/media/own", body.root_id === 7 ? {} : { confirmed: false, problem: "already_added" }),
    ];
  };
  const lost = folder("a", { problem: "not_found", suggestion: null });
  const sent = show([library("Films", [lost])], answer, connected);
  typePath("a", "/media//own/ ");
  fireEvent.click(row("a").getByRole("button", { name: "Check" }));
  fireEvent.click(await screen.findByRole("button", { name: "Link 1 folder" }));
  await waitFor(() =>
    expect(sent.map(({ method, path }) => `${method} ${path}`)).toEqual([
      "POST /roots/check",
      "PATCH /roots/7",
    ]),
  );
});

test("looking again tells when it fails, and keeps the libraries", async () => {
  const gone = refusal(424, "unreachable", "The media server could not be reached.");
  show([library("Films", [folder("a")])], added, server, { "GET /servers/1/libraries": () => gone });
  fireEvent.click(screen.getByRole("button", { name: "Look again" }));
  expect((await screen.findByRole("alert")).textContent).toContain("could not be reached");
  expect(boxOf("a").checked).toBe(true);
});

test("a folder refused as unsure while it is added can be added all the same", async () => {
  const sent = show([library("Films", [folder("a")])], (asked) =>
    asked.body.confirm ? added(asked) : refusal(409, "not_in_sample", "No video was named in time."),
  );
  fireEvent.click(screen.getByRole("button", { name: "Add 1 folder" }));
  expect((await row("a").findByRole("alert")).textContent).toContain("No video was named in time.");
  expect(row("a").queryByText(/^The right folder/)).toBeNull();
  const box = row("a").getByRole<HTMLInputElement>("checkbox", { name: "Add it anyway" });
  expect(box.checked).toBe(false);
  expect(screen.queryByRole("button", { name: /^Add \d/ })).toBeNull();
  fireEvent.click(box);
  fireEvent.click(screen.getByRole("button", { name: "Add 1 folder" }));
  await waitFor(() => expect(row("a").getByText(/^Added/)).toBeTruthy());
  expect(sent.map(({ body }) => body.confirm)).toEqual([false, true]);
});

test("a yes that was given holds when the next try fails for another reason", async () => {
  let tries = 0;
  const sent = show([library("Films", [folder("a")])], (asked) => {
    tries += 1;
    if (tries === 1) return refusal(409, "few_files_found", "Too few.");
    return tries === 2 ? refusal(424, "unreachable", "The media server could not be reached.") : added(asked);
  });
  fireEvent.click(screen.getByRole("button", { name: "Add 1 folder" }));
  fireEvent.click(await row("a").findByRole("checkbox", { name: "Add it anyway" }));
  fireEvent.click(screen.getByRole("button", { name: "Add 1 folder" }));
  await row("a").findByText(/could not be reached/);
  fireEvent.click(screen.getByRole("button", { name: "Add 1 folder" }));
  await waitFor(() => expect(sent.map(({ body }) => body.confirm)).toEqual([false, true, true]));
});

test("looking again drops old errors and checks, and keeps typed paths", async () => {
  const libraries = [library("Films", [folder("a"), folder("b"), folder("c")])];
  const answer: Answer = ({ path }) =>
    path === "/roots/check"
      ? refusal(424, "unreachable", "Not checked.")
      : refusal(409, "not_in_sample", "Not named.");
  show(libraries, answer, server, { "GET /servers/1/libraries": () => page(...libraries) });
  typePath("b", "/films");
  fireEvent.click(row("b").getByRole("button", { name: "Check" }));
  await row("b").findByText("Not checked.");
  fireEvent.click(screen.getByRole("button", { name: "Add 2 folders" }));
  await row("c").findByText("Not named.");
  fireEvent.click(screen.getByRole("button", { name: "Look again" }));
  await screen.findByRole("button", { name: "Add 2 folders" });
  expect(screen.queryByRole("alert")).toBeNull();
  expect(row("a").getByText("The right folder: its videos are here.")).toBeTruthy();
  expect(row("b").getByLabelText<HTMLInputElement>("In SubMon").value).toBe("/films");
  expect(row("b").getByRole("button", { name: "Check" })).toBeTruthy();
});

test("a library without folders is not said to hold something else, and names may be the same", () => {
  const complaints: unknown[] = [];
  const { error } = console;
  console.error = (...given) => complaints.push(given);
  const other = library("Same", [], { id: null, kind: null, problem: "other_kind" });
  show([library("Empty", []), other, other], added);
  console.error = error;
  expect(screen.getByText("Empty").closest("li")?.textContent).toMatch(/no folder/i);
  expect(screen.getAllByText("Same")).toHaveLength(2);
  expect(complaints).toEqual([]);
});

test("every name in a path has a direction of its own", () => {
  show([library("Films", [folder("סדרות/ילדים")])], added);
  const names = [...(row("סדרות/ילדים").getByText("סדרות").closest(".path")?.querySelectorAll("bdi") ?? [])];
  expect(names.map((name) => name.textContent)).toEqual(["data", "סדרות", "ילדים"]);
});

test("looking again fills in a path that the owner emptied", async () => {
  const libraries = [library("Films", [folder("a")])];
  show(libraries, added, server, { "GET /servers/1/libraries": () => page(...libraries) });
  typePath("a", "  ");
  fireEvent.click(screen.getByRole("button", { name: "Look again" }));
  await screen.findByRole("button", { name: "Add 1 folder" });
  expect(row("a").getByLabelText<HTMLInputElement>("In SubMon").value).toBe("/media/a");
});

test("a suggestion that the owner unticked stays so, however often SubMon looks again", async () => {
  const libraries = [library("Films", [folder("a"), folder("b")])];
  let looked = 0;
  show(libraries, added, server, {
    "GET /servers/1/libraries": () => {
      looked += 1;
      return page(...libraries);
    },
  });
  fireEvent.click(boxOf("a"));
  for (const times of [1, 2]) {
    fireEvent.click(screen.getByRole("button", { name: "Look again" }));
    await waitFor(() => expect(looked).toBe(times));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Look again" }).getAttribute("aria-disabled")).toBeNull(),
    );
    expect(boxOf("a").checked).toBe(false);
    expect(boxOf("b").checked).toBe(true);
  }
  fireEvent.click(boxOf("a"));
  expect(screen.getByRole("button", { name: "Add 2 folders" })).toBeTruthy();
});

const gone = { id: 7, path: "/media/own", library_state: "gone", server_folder: "/data/a" } as Root;
const knowing = (...roots: Root[]) => act(() => void queryClient.setQueryData(rootsQuery.queryKey, roots));

test("a folder whose library was made anew is offered its own path when nothing was found", async () => {
  const lost = folder("a", { problem: "not_found", suggestion: null });
  const answer: Answer = ({ path }) => [200, path === "/roots/check" ? check("/media/own") : gone];
  const sent = show([library("Films", [lost])], answer);
  knowing(gone);
  await waitFor(() =>
    expect(row("a").getByLabelText<HTMLInputElement>("In SubMon").value).toBe("/media/own"),
  );
  fireEvent.click(row("a").getByRole("button", { name: "Check" }));
  fireEvent.click(await screen.findByRole("button", { name: "Link 1 folder" }));
  await waitFor(() => expect(sent.map(({ path }) => path)).toEqual(["/roots/check", "/roots/7"]));
  expect(sent[0]?.body.root_id).toBe(7);
});

test("folders that are here already are linked, and only new ones are added", async () => {
  const unsure = check("/media/own", { confirmed: false, problem: "few_compared", sampled: 3, found: 3 });
  const sent = show([library("Films", [folder("a", { suggestion: unsure }), folder("b")])], (asked) =>
    asked.path === "/roots/7" ? [200, gone] : added(asked),
  );
  knowing(gone);
  fireEvent.click(await row("a").findByRole("checkbox", { name: "Link it anyway" }));
  expect(row("b").getByRole("checkbox", { name: "Add" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Add 1 folder and link 1" }));
  await waitFor(() => expect(sent.map(({ path }) => path)).toEqual(["/roots/7", "/roots"]));
});

test("a folder that was removed since the libraries were read is not shown as added", async () => {
  show(
    [library("Films", [folder("a", { root_id: 9, suggestion: null }), folder("b", { root_id: 3 })])],
    added,
  );
  knowing({ ...gone, id: 3, path: "/media/b", library_state: "ok" });
  expect(await row("a").findByLabelText("In SubMon")).toBeTruthy();
  expect(row("a").queryByText(/^Added/)).toBeNull();
  expect(row("b").getByText("Added to SubMon as")).toBeTruthy();
});

test("looking again shows a folder that was added in another tab", async () => {
  let elsewhere: Root[] = [];
  const now = library("Films", [folder("a", { root_id: 8, suggestion: null })]);
  show([library("Films", [folder("a")])], added, server, {
    "GET /servers/1/libraries": () => page(now),
    "GET /roots": () => page(...elsewhere),
  });
  expect(row("a").getByLabelText("In SubMon")).toBeTruthy();
  elsewhere = [{ ...gone, id: 8, path: "/media/a", library_state: "ok" }];
  fireEvent.click(screen.getByRole("button", { name: "Look again" }));
  await waitFor(() => expect(row("a").getByText("Added to SubMon as")).toBeTruthy());
  expect(row("a").queryByLabelText("In SubMon")).toBeNull();
});

const moved = () => screen.queryByRole("link", { name: "change its path" });

test("a folder that moved is not taken for a new one", async () => {
  const sent = show(
    [
      library("Films", [folder("a", { suggestion: check("/media/renamed") })]),
      library("Anime", [folder("anime")]),
    ],
    added,
  );
  knowing({ ...gone, name: "Films", kind: "movie" });
  await waitFor(() => expect(moved()).toBeTruthy());
  expect(moved()?.getAttribute("href")).toBe("/settings/libraries/7");
  expect(moved()?.closest("li")?.textContent).toContain("/media/own");
  expect(boxOf("a").checked).toBe(false);
  expect(boxOf("anime").checked).toBe(true);
  expect(screen.getByRole("button", { name: "Add 1 folder" })).toBeTruthy();
  fireEvent.click(boxOf("a"));
  fireEvent.click(screen.getByRole("button", { name: "Add 2 folders" }));
  await waitFor(() => expect(sent.map(({ body }) => body.path)).toEqual(["/media/renamed", "/media/anime"]));
});

test("after a switch, a folder that moved may be any new one of its kind", () => {
  const roots_to_link = [{ id: 7, name: "Films", path: "/media/own", kind: "movie" as const }];
  const connected = { ...server, roots_to_link };
  show(
    [library("Movies", [folder("a")]), library("Shows", [folder("tv")], { kind: "series" })],
    added,
    connected,
  );
  expect(moved()).toBeTruthy();
  expect(boxOf("a").checked).toBe(false);
  expect(boxOf("tv").checked).toBe(true);
});

test("a folder that is among the suggestions has not moved", () => {
  const roots_to_link = [{ id: 7, name: "Films", path: "/media/a", kind: "movie" as const }];
  show([library("Films", [folder("a"), folder("b")])], added, { ...server, roots_to_link });
  expect(screen.getByText(/1 folder needs its library/)).toBeTruthy();
  expect(moved()).toBeNull();
  expect(boxOf("a").checked).toBe(true);
  expect(boxOf("b").checked).toBe(true);
});

test("a library that the server lists again needs no choice", async () => {
  show([library("Films", [folder("a", { root_id: 7, suggestion: null })])], added);
  knowing(gone);
  await waitFor(() => expect(row("a").getByText("Added to SubMon as")).toBeTruthy());
  expect(screen.queryByText(/needs its library/)).toBeNull();
});
