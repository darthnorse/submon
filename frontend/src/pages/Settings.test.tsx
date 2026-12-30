import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Route, Routes } from "react-router";
import { expect, test } from "vitest";
import type { Provider, Root, Server } from "../api";
import { queryClient, rootsQuery } from "../api";
import { keepFresh, keptFresh } from "../components/drafts";
import {
  type Answers,
  later,
  openSubtitles,
  page,
  refusal,
  type Sent,
  serve,
  show,
  signedIn,
  subDl,
  subVault,
} from "../test-api";
import Settings from "./Settings";

const server = {
  id: 1,
  kind: "jellyfin",
  name: "Living room",
  address: "http://nas:8096",
  token_stored: true,
  last_read: null,
  reading: false,
  problem: null,
  problem_message: null,
  roots: 0,
  roots_to_link: [],
} as Server;
const scan = {
  id: 5,
  root_id: 1,
  state: "done",
  files_seen: 40,
  unreadable: [],
  unreadable_total: 0,
  vanished: [],
  vanished_total: 0,
  links_skipped: 0,
  error: null,
} as unknown as NonNullable<Root["scan"]>;
const films = {
  id: 1,
  server_id: 1,
  library_id: "1",
  library_state: "ok",
  server_folder: "/data/films",
  name: "Films",
  kind: "movie",
  path: "/media/films",
  exclusions: ["Extras"],
  may_write: false,
  automatic: false,
  older: false,
  older_lacking: 1234,
  new_videos_waiting: null,
  health: "ok",
  health_message: null,
  last_complete_scan: null,
  videos: 40,
  needs_accept: false,
  scan,
} as Root;
const dropped = (id: number, error: string): Root => ({
  ...films,
  needs_accept: true,
  scan: { ...scan, id, state: "needs_confirmation", error },
});

function open(address: string, answers: Answers): Sent[] {
  const sent = serve({
    "GET /servers": () => page(server),
    "GET /roots": () => page(films),
    "GET /settings": () => [200, settings],
    ...answers,
  });
  show(
    <Routes>
      <Route path="/settings/*" element={<Settings />} />
    </Routes>,
    `/settings/${address}`,
  );
  return sent;
}

const settings = {
  probe_workers: 4,
  language_workers: 2,
  schedule: "nightly",
  paused: false,
  timing_check: "always",
  reserve: 20,
  most_probe_workers: 16,
  most_language_workers: 8,
};

const press = async (name: string) => fireEvent.click(await screen.findByRole("button", { name }));
const type = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
const dialog = async () => within(await screen.findByRole("dialog"));

test("what a scan did not find is accepted only as it was shown", async () => {
  let now = dropped(5, "12 of 40 known files were not found.");
  const sent = open("libraries", {
    "GET /roots": () => page(now),
    "POST /roots/1/accept": ({ body }) => {
      if (body.scan_id === 5) {
        now = dropped(6, "30 of 40 known files were not found.");
        return refusal(409, "newer_scan", "This folder was scanned again.");
      }
      now = { ...films, scan: { ...scan, id: 7, state: "queued" } };
      return [200, now];
    },
  });
  await press("Accept the missing files");
  const question = await dialog();
  expect(question.getByText(/12 of 40 known files/)).toBeTruthy();
  expect(question.getByText(/No file is touched/)).toBeTruthy();
  fireEvent.click(question.getByRole("button", { name: "Accept and scan again" }));
  expect(await question.findByText(/30 of 40 known files/)).toBeTruthy();
  expect(question.queryByText(/12 of 40/)).toBeNull();
  expect(question.getByRole("alert").textContent).toContain("scanned again");
  fireEvent.click(question.getByRole("button", { name: "Accept and scan again" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(sent.map(({ body }) => body)).toEqual([{ scan_id: 5 }, { scan_id: 6 }]);
});

test("the numbers in the question stay while the folder is scanned behind it", async () => {
  let now = dropped(5, "12 of 40 known files were not found.");
  const sent = open("libraries", {
    "GET /roots": () => page(now),
    "POST /scans": () => [200, scan],
    "POST /roots/1/accept": () => refusal(409, "newer_scan", "This folder was scanned again."),
  });
  await press("Accept the missing files");
  const question = await dialog();
  now = dropped(6, "30 of 40 known files were not found.");
  // What the page does by itself every few seconds.
  fireEvent.click(screen.getByRole("button", { name: "Scan now", hidden: true }));
  await screen.findByText(/30 of 40/, { ignore: "dialog *" });
  expect(question.getByText(/12 of 40/)).toBeTruthy();
  fireEvent.click(question.getByRole("button", { name: "Accept and scan again" }));
  await waitFor(() => expect(sent.at(-1)?.body).toEqual({ scan_id: 5 }));
});

test("the question goes away when a newer scan found the files again", async () => {
  let now = dropped(5, "12 of 40 known files were not found.");
  open("libraries", {
    "GET /roots": () => page(now),
    "POST /roots/1/accept": () => {
      now = films;
      return refusal(409, "newer_scan", "This folder was scanned again.");
    },
  });
  await press("Accept the missing files");
  fireEvent.click((await dialog()).getByRole("button", { name: "Accept and scan again" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(screen.getByRole("alert").textContent).toContain("scanned again");
  expect(screen.queryByRole("button", { name: "Accept the missing files" })).toBeNull();
});

const mayWrite = () =>
  screen.findByRole<HTMLInputElement>("checkbox", { name: "SubMon may save subtitles here" });

test("writing is allowed for a folder, and taken back", async () => {
  let now = films;
  const { answer, give } = later();
  const sent = open("libraries", {
    "GET /roots": () => page(now),
    "PATCH /roots/1": ({ body }) => {
      now = { ...films, may_write: body.may_write as boolean };
      return body.may_write ? answer : [200, now];
    },
  });
  const box = await mayWrite();
  expect(box.checked).toBe(false);
  fireEvent.click(box);
  expect(await screen.findByText("One moment…")).toBeTruthy();
  expect(box.checked).toBe(true);
  fireEvent.click(box);
  await act(async () => give([200, now]));
  await waitFor(() => expect(screen.queryByText("One moment…")).toBeNull());
  expect(box.checked).toBe(true);
  fireEvent.click(box);
  await waitFor(() => expect(box.checked).toBe(false));
  await waitFor(() =>
    expect(sent.map(({ body }) => body)).toEqual([
      { may_write: true, shown_path: films.path },
      { may_write: false, shown_path: films.path },
    ]),
  );
});

test("a folder that cannot be written says why, and stays closed", async () => {
  const reason = "This folder is mounted read-only. Mount it with write access and try again.";
  open("libraries", { "PATCH /roots/1": () => refusal(409, "folder_read_only", reason) });
  const box = await mayWrite();
  fireEvent.click(box);
  expect((await screen.findByRole("alert")).textContent).toBe(reason);
  expect(box.checked).toBe(false);
});

test("a removed folder is forgotten, and the page says so", async () => {
  let roots = [films];
  const sent = open("libraries", {
    "GET /roots": () => page(...roots),
    "DELETE /roots/1": () => {
      roots = [];
      return [200, null];
    },
  });
  await press("Remove");
  const question = await dialog();
  expect(question.getByText(/forgets/).textContent).toMatch(/40 videos.*No file is touched/);
  fireEvent.click(question.getByRole("button", { name: "Remove from SubMon" }));
  const removed = await screen.findByText(/was removed/);
  await waitFor(() => expect(document.activeElement).toBe(removed));
  expect(sent.map(({ method, path }) => `${method} ${path}`)).toEqual(["DELETE /roots/1"]);
  expect(await screen.findByText("No folder was added yet.")).toBeTruthy();
});

const unfinished = "SubMon has not finished a change of a file in this folder.";

test("a folder with an unfinished change is removed only after another yes", async () => {
  const asked: (string | undefined)[] = [];
  open("libraries", {
    "DELETE /roots/1": ({ query }) => {
      asked.push(query.leave_unfinished);
      return asked.length > 1 ? [200, null] : refusal(409, "unfinished_changes", unfinished);
    },
  });
  await press("Remove");
  const question = await dialog();
  fireEvent.click(question.getByRole("button", { name: "Remove from SubMon" }));
  expect((await question.findByRole("alert")).textContent).toContain(unfinished);
  fireEvent.click(question.getByRole("button", { name: "Remove it anyway" }));
  await screen.findByText(/was removed/);
  expect(asked).toEqual(["false", "true"]);
});

test("a path is changed in spite of an unfinished change only after a yes of its own", async () => {
  const sent = open("libraries/1", {
    "PATCH /roots/1": ({ body }) => {
      if (!body.confirm) return refusal(409, "few_files_found", "Too few of the known videos.");
      return body.leave_unfinished ? [200, films] : refusal(409, "unfinished_changes", unfinished);
    },
  });
  await screen.findByLabelText("Path");
  type("Path", "/media/new");
  await press("Save");
  await press("Use this folder anyway");
  await press("Change the path anyway");
  await screen.findByRole("button", { name: "Scan now" });
  expect(sent.map(({ body }) => [body.confirm, body.leave_unfinished])).toEqual([
    [false, false],
    [true, false],
    [true, true],
  ]);
});

test("a folder says what a scan could not read", async () => {
  const seen = {
    ...scan,
    unreadable: ["Heat"],
    unreadable_total: 1,
    vanished: ["Alien", "Dune"],
    vanished_total: 22,
    links_skipped: 3,
  };
  open("libraries", { "GET /roots": () => page({ ...films, scan: seen }) });
  expect((await screen.findByText(/could not be read/)).textContent).toContain("1 folder");
  expect(screen.getByText(/went away/).textContent).toContain("22 folders");
  expect(screen.getByText("and 20 more")).toBeTruthy();
  expect(screen.getByText(/3 links/)).toBeTruthy();
});

test("a scan is started, and stopped by its own number", async () => {
  let now: Root = films;
  const sent = open("libraries", {
    "GET /roots": () => page(now),
    "POST /scans": () => {
      now = { ...films, scan: { ...scan, id: 9, state: "running", files_seen: 3 } };
      return [200, now.scan];
    },
    "POST /scans/9/stop": () => {
      now = { ...films, scan: { ...scan, id: 9, state: "stopped" } };
      return [200, now.scan];
    },
  });
  await press("Scan now");
  expect(await screen.findByText("Scanning, 3 files so far")).toBeTruthy();
  await press("Stop");
  expect(await screen.findByText("The scan was stopped.")).toBeTruthy();
  expect(sent.map(({ path, body }) => [path, body])).toEqual([
    ["/scans", { root_id: 1 }],
    ["/scans/9/stop", {}],
  ]);
});

test("only what was changed is sent, and an unsure path needs a yes of its own", async () => {
  const sent = open("libraries/1", {
    "PATCH /roots/1": ({ body }) =>
      body.confirm
        ? [200, { ...films, path: "/media/new" }]
        : refusal(409, "few_files_found", "Too few of the known videos are in this folder."),
  });
  await screen.findByLabelText("Path");
  type("Path", "/media/new");
  await press("Save");
  expect((await screen.findByRole("alert")).textContent).toContain("Too few");
  expect(screen.getByRole("button", { name: "Use this folder anyway" })).toBeTruthy();
  type("Path", "/media/newer");
  expect(screen.queryByRole("button", { name: "Use this folder anyway" })).toBeNull();
  type("Path", "/media/new");
  await press("Use this folder anyway");
  await screen.findByRole("button", { name: "Scan now" });
  expect(sent.map(({ body }) => body)).toEqual([
    { path: "/media/new", confirm: false, leave_unfinished: false },
    { path: "/media/new", confirm: true, leave_unfinished: false },
  ]);
});

test("what is typed stays when SubMon cannot be asked meanwhile", async () => {
  let works = true;
  open("libraries/1", {
    "GET /roots": () => (works ? page(films) : refusal(500, "internal_error", "Something went wrong.")),
  });
  await screen.findByLabelText("Path");
  type("Path", "/media/new");
  works = false;
  await act(() => queryClient.refetchQueries(rootsQuery));
  await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
  expect(screen.getByLabelText<HTMLInputElement>("Path").value).toBe("/media/new");
});

test("a form does not open with an old address when the new one cannot be loaded", async () => {
  let works = true;
  open("server", {
    "GET /servers": () => (works ? page(server) : refusal(500, "internal_error", "Something went wrong.")),
  });
  const link = await screen.findByRole("link", { name: "Change address" });
  works = false;
  fireEvent.click(link);
  expect((await screen.findByRole("alert")).textContent).toContain("Something went wrong.");
  expect(screen.queryByLabelText("Address")).toBeNull();
});

test("exclusions are one on each line", async () => {
  const sent = open("libraries/1", { "PATCH /roots/1": () => [200, films] });
  expect((await screen.findByLabelText<HTMLTextAreaElement>("Left out")).value).toBe("Extras");
  type("Left out", "Extras\n\n Kids/Old \n");
  await press("Save");
  await waitFor(() =>
    expect(sent.map(({ body }) => body)).toEqual([
      { exclusions: ["Extras", "Kids/Old"], confirm: false, leave_unfinished: false },
    ]),
  );
});

test("a changed address asks for the key when it is needed, and never for another yes", async () => {
  const sent = open("server/address", {
    "PUT /servers/1": ({ body }) => {
      if (!body.token) return refusal(422, "token_needed", "Enter the token.");
      return body.confirm
        ? refusal(422, "token_needed", "Enter the token again.")
        : refusal(409, "another_server", "This is another server.");
    },
  });
  expect((await screen.findByLabelText<HTMLInputElement>("Address")).value).toBe("http://nas:8096");
  expect(screen.queryByLabelText("API key")).toBeNull();
  type("Address", "http://other:8096");
  await press("Save");
  expect((await screen.findByRole("alert")).textContent).toContain("Enter the API key.");
  expect(screen.queryByRole("dialog")).toBeNull();
  type("API key", "secret");
  await press("Save");
  await press("Use this server instead");
  expect((await screen.findByRole("alert")).textContent).toContain("Enter the API key again.");
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.getByLabelText("API key")).toBeTruthy();
  expect(sent.map(({ body }) => [body.address, body.token, body.confirm])).toEqual([
    ["http://other:8096", "", false],
    ["http://other:8096", "secret", false],
    ["http://other:8096", "secret", true],
  ]);
});

test("whoever has no key signs in at the address that was typed", async () => {
  open("server/address", { "PUT /servers/1": () => refusal(422, "token_needed", "Enter the token.") });
  await screen.findByLabelText("Address");
  type("Address", "http://other:8096");
  await press("Save");
  await press("Sign in instead");
  expect(screen.getByLabelText<HTMLInputElement>("Address").value).toBe("http://other:8096");
  expect(screen.getByLabelText("User name")).toBeTruthy();
  expect(screen.queryByRole("group", { name: "Kind" })).toBeNull();
});

test("a form opens with the address that the server has now", async () => {
  let address = "http://nas:8096";
  open("server", { "GET /servers": () => page({ ...server, address }) });
  const link = await screen.findByRole("link", { name: "Change address" });
  address = "https://nas:8096";
  fireEvent.click(link);
  expect((await screen.findByLabelText<HTMLInputElement>("Address")).value).toBe("https://nas:8096");
});

test("a server that refuses SubMon leads to signing in again", async () => {
  open("server", {
    "GET /servers": () => page({ ...server, problem: "refused", problem_message: "It did not accept it." }),
  });
  expect(await screen.findByText("It did not accept it.")).toBeTruthy();
  expect(screen.getByRole("link", { name: "Sign in again" }).className).toContain("primary");
});

test("a test tells whether the server answers", async () => {
  let works = true;
  const sent = open("server", {
    "POST /servers/test": () => (works ? [200, { address: server.address, name: "Living room" }] : gone),
  });
  const gone = refusal(424, "unreachable", "The media server could not be reached.");
  await press("Test");
  expect((await screen.findByText(/answered/)).textContent).toBe("Living room answered.");
  works = false;
  await press("Test");
  expect((await screen.findByRole("alert")).textContent).toContain("could not be reached");
  expect(screen.queryByText(/answered/)).toBeNull();
  expect(sent[0]?.body).toEqual({ kind: "jellyfin", address: "http://nas:8096" });
});

test("a test that works takes a stored problem away", async () => {
  let now: Server = { ...server, problem: "unreachable", problem_message: "It could not be reached." };
  open("server", {
    "GET /servers": () => page(now),
    "PUT /servers/1": () => {
      now = server;
      return [200, now];
    },
  });
  await screen.findByText("It could not be reached.");
  await press("Test");
  expect(await screen.findByText(/answered/)).toBeTruthy();
  expect(screen.queryByText("It could not be reached.")).toBeNull();
});

test("a server with folders is not removed", async () => {
  open("server", { "GET /servers": () => page({ ...server, roots: 2 }) });
  await screen.findByText("Living room");
  expect(screen.queryByRole("button", { name: "Remove" })).toBeNull();
  expect(screen.getByText(/To remove this server/).textContent).toMatch(/2 folders first/);
});

test("a server that has folders meanwhile stays, and the question says why", async () => {
  open("server", {
    "DELETE /servers/1": () =>
      refusal(409, "has_libraries", "Remove the folders of this media server first."),
  });
  await press("Remove");
  const question = await dialog();
  fireEvent.click(question.getByRole("button", { name: "Remove from SubMon" }));
  expect((await question.findByRole("alert")).textContent).toContain("Remove the folders");
});

test("only changed settings are saved, and a change made meanwhile is kept", async () => {
  const { answer, give } = later();
  const sent = open("reading", {
    "GET /settings": () => [200, settings],
    "PATCH /settings": () => answer,
  });
  const videos = await screen.findByLabelText<HTMLSelectElement>("Videos read at once");
  expect(videos.options).toHaveLength(16);
  expect(screen.getByLabelText<HTMLSelectElement>("Subtitles checked at once").options).toHaveLength(8);
  type("Videos read at once", "6");
  await press("Save");
  type("Look for changes", "manual");
  give([200, { ...settings, probe_workers: 6 }]);
  await screen.findByRole("button", { name: "Save" });
  expect(screen.queryByText("Saved")).toBeNull();
  expect(sent.map(({ body }) => body)).toEqual([{ probe_workers: 6 }]);
  expect(videos.value).toBe("6");
  expect(screen.getByLabelText<HTMLSelectElement>("Look for changes").value).toBe("manual");
});

test("when the timing is checked can be chosen, and what that costs is said", async () => {
  const sent = open("reading", {
    "GET /settings": () => [200, settings],
    "PATCH /settings": () => [200, { ...settings, timing_check: "never" }],
  });
  const choice = await screen.findByLabelText<HTMLSelectElement>("Check the timing of downloads");
  expect([...choice.options].map(({ text }) => text)).toEqual([
    "Always",
    "Unless it was made for this file",
    "Never",
  ]);
  expect(document.getElementById(choice.getAttribute("aria-describedby") ?? "")?.textContent).toContain(
    "read the whole video",
  );
  type("Check the timing of downloads", "never");
  await press("Save");
  await waitFor(() => expect(sent.map(({ body }) => body)).toEqual([{ timing_check: "never" }]));
});

test("reading is paused and goes on", async () => {
  let paused = false;
  const sent = open("reading", {
    "GET /settings": () => [200, settings],
    "PATCH /settings": ({ body }) => {
      paused = body.paused as boolean;
      return [200, { ...settings, paused }];
    },
  });
  await press("Pause reading");
  await press("Resume reading");
  await screen.findByRole("button", { name: "Pause reading" });
  expect(sent.map(({ body }) => body)).toEqual([{ paused: true }, { paused: false }]);
});

test("a path that was changed elsewhere is not sent back, nor are its exclusions", async () => {
  let now: Root = films;
  const sent = open("libraries/1", {
    "GET /roots": () => page(now),
    "PATCH /roots/1": () => refusal(409, "changed", "Try again."),
  });
  await screen.findByLabelText("Path");
  type("Left out", "Extras\nKids");
  now = { ...films, path: "/media/moved", exclusions: ["Trailers"] };
  await act(() => queryClient.refetchQueries(rootsQuery));
  await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
  await press("Save");
  await screen.findByRole("alert");
  type("Left out", "Extras");
  type("Path", "/media/new");
  await press("Save");
  await waitFor(() =>
    expect(sent.map(({ body }) => body)).toEqual([
      { exclusions: ["Extras", "Kids"], confirm: false, leave_unfinished: false },
      { path: "/media/new", confirm: false, leave_unfinished: false },
    ]),
  );
});

test.each([
  ["works", [200, films] as [number, unknown]],
  ["is refused", refusal(409, "missing", "SubMon does not see this folder.")],
])("a save that %s after the owner left does not take them away", async (what, last) => {
  const { answer, give } = later();
  open("libraries/1", {
    "PATCH /roots/1": () => answer,
    "GET /settings": () => [200, settings],
  });
  await screen.findByLabelText("Path");
  type("Path", "/media/new");
  await press("Save");
  fireEvent.click(screen.getByRole("link", { name: "Reading" }));
  await screen.findByLabelText("Videos read at once");
  type("Videos read at once", "9");
  await act(async () => give(last));
  await act(() => new Promise((resolve) => setTimeout(resolve, 50)));
  expect(screen.getByLabelText<HTMLSelectElement>("Videos read at once").value).toBe("9");

  fireEvent.click(screen.getByRole("link", { name: "Libraries" }));
  await screen.findByRole("button", { name: "Scan now" });
  if (what === "works") {
    expect(screen.queryByRole("alert")).toBeNull();
    return;
  }
  expect(screen.getByRole("alert").textContent).toMatch(/Films.*not saved.*SubMon does not see this folder/);
  await press("Close");
  await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
});

test("the address typed for Plex is used after signing in", async () => {
  const plex = { ...server, kind: "plex", address: "https://old.plex.direct:32400" } as Server;
  const owned = { server_id: "s", name: "Living room", owned: true, addresses: [] };
  const sent = open("server/address", {
    "GET /servers": () => page(plex),
    "PUT /servers/1": () => refusal(422, "token_needed", "Enter the token."),
    "POST /servers/plex/sign-in": () => [201, { id: "a", code: "ABCD", window: null }],
    "GET /servers/plex/sign-in/a": () => [200, { state: "ready", servers: [owned] }],
    "POST /servers/plex/choose": () => [200, plex],
  });
  await screen.findByLabelText("Address");
  type("Address", "http://10.0.0.9:32400");
  await press("Save");
  await press("Sign in instead");
  fireEvent.click(await screen.findByLabelText("Code for plex.tv/link"));
  await press("Get a code");
  expect((await screen.findByLabelText<HTMLInputElement>("Address of the server")).value).toBe(
    "http://10.0.0.9:32400",
  );
  await press("Connect");
  await waitFor(() => expect(sent.at(-1)?.path).toBe("/servers/plex/choose"));
  expect(sent.at(-1)?.body.address).toBe("http://10.0.0.9:32400");
});

test("a test tells when another server answers", async () => {
  open("server", {
    "POST /servers/test": () => refusal(422, "token_needed", "Another media server answers at this address."),
  });
  await press("Test");
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toContain("Another media server");
  expect(screen.getByRole("link", { name: "Sign in again" }).className).toContain("primary");
  expect(document.body.textContent).not.toContain("answered.");
});

test("a test says that the lists are read again until that has ended", async () => {
  const ill: Server = { ...server, problem: "bad_answer", problem_message: "It sent a strange list." };
  let now = ill;
  const reading = { ...ill, reading: true };
  open("server", {
    "GET /servers": () => page(now),
    "PUT /servers/1": () => {
      now = reading;
      return [200, reading];
    },
  });
  await press("Test");
  expect((await screen.findByText(/answered/)).textContent).toMatch(/is reading its lists again/);
  expect(screen.getByText("It sent a strange list.")).toBeTruthy();
  // It ends with the same problem, and the page notices by itself.
  now = ill;
  await waitFor(() => expect(screen.getByText(/answered/).textContent).toBe("Living room answered."), {
    timeout: 4_000,
  });
  expect(screen.getByText("It sent a strange list.")).toBeTruthy();
});

test("a test that started no reading does not speak of one", async () => {
  let now = server;
  open("server", {
    "GET /servers": () => page(now),
    "POST /servers/test": () => [200, { address: server.address, name: "Living room" }],
  });
  await press("Test");
  await screen.findByText(/answered/);
  now = { ...server, problem: "bad_answer", problem_message: "It sent a strange list.", reading: true };
  await act(() => queryClient.refetchQueries({ queryKey: ["servers"] }));
  expect(await screen.findByText("It sent a strange list.")).toBeTruthy();
  expect(screen.getByText(/answered/).textContent).toBe("Living room answered.");
});

test.each([
  ["jellyfin", "API key"],
  ["plex", "token"],
] as const)("a test asks for what the server calls it (%s)", async (kind, word) => {
  open("server", {
    "GET /servers": () => page({ ...server, kind }),
    "POST /servers/test": () =>
      refusal(422, "token_needed", "SubMon can no longer read the stored token. Enter it again."),
  });
  await press("Test");
  expect((await screen.findByRole("alert")).textContent).toContain(`the stored ${word}.`);
});

const unknown = (state: string) =>
  ({
    ...films,
    needs_accept: true,
    health: "unrecognized",
    health_message: "Only 3 of 40 known files were found.",
    scan: { ...scan, state, error: state === "failed" ? "Only 3 of 40 known files were found." : null },
  }) as Root;

test.each(["failed", "stopped", "done"])(
  "a folder that is not recognized says why (scan %s)",
  async (state) => {
    const sent = open("libraries", {
      "GET /roots": () => page(unknown(state)),
      "POST /roots/1/accept": () => [200, films],
    });
    expect((await screen.findByText("Only 3 of 40 known files were found.")).className).toContain("need");
    await press("Accept the missing files");
    const question = await dialog();
    expect(question.getByText("Only 3 of 40 known files were found.")).toBeTruthy();
    expect(question.getByText(/40 videos in this folder/)).toBeTruthy();
    fireEvent.click(question.getByRole("button", { name: "Accept and scan again" }));
    await waitFor(() => expect(sent[0]?.body).toEqual({ scan_id: 5 }));
  },
);

test("a question stays while its answer is carried out, and shows how that failed", async () => {
  const { answer, give } = later();
  open("libraries", { "DELETE /roots/1": () => answer });
  await press("Remove");
  const question = await dialog();
  expect(question.getByText(/forgets/).textContent).toMatch(/left out.*profiles/);
  fireEvent.click(question.getByRole("button", { name: "Remove from SubMon" }));
  const element = screen.getByRole<HTMLDialogElement>("dialog");
  fireEvent.click(question.getByRole("button", { name: "Cancel" }));
  expect(fireEvent(element, new Event("cancel", { cancelable: true }))).toBe(false);
  // A second Escape closes it in Chromium whatever the page says.
  element.open = false;
  fireEvent(element, new Event("close"));
  expect(element.isConnected).toBe(true);
  expect(element.open).toBe(true);
  await act(async () => give(refusal(503, "busy", "SubMon is busy.")));
  expect((await question.findByRole("alert")).textContent).toContain("SubMon is busy.");
  fireEvent.click(question.getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("signing out forgets what was not saved", async () => {
  keepFresh({ name: "Guests", from: "" });
  open("account", { "POST /logout": () => [200, { state: "signed_out" }] });
  fireEvent.click(await screen.findByRole("button", { name: /Sign out/ }));
  await waitFor(() => expect(sessionStorage.length).toBe(0));
  expect(keptFresh()).toBeNull();
  // The other tabs see it by this.
  expect(localStorage.getItem("signed-out")).toBeTruthy();
});

const SITE = "/providers/opensubtitlescom";
const REFUSED = "OpenSubtitles.com refused the user name, the password or the key of this SubMon.";
const part = async (name: string) => within(await screen.findByRole("region", { name }));

test("each site says what it has and what it needs", async () => {
  open("providers", { "GET /providers": () => page(openSubtitles(), subVault(), subDl()) });
  const vault = await part("SubVault");
  expect(vault.getByRole("heading").textContent).toBe("SubVault Off");
  vault.getByText("Series only. No account needed.");
  const subdl = await part("SubDL");
  const needs = subdl.getByText(/Needs a free key/);
  expect(needs.textContent).toBe("Needs a free key. You can make one on SubDL (new tab).");
  expect(within(needs).getByRole("link").getAttribute("href")).toBe("https://subdl.com");
  (await part("OpenSubtitles.com")).getByText(/Needs your account, and a free one is enough/);
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.queryByLabelText(/^Keep for downloads/)).toBeNull();
});

test("a site that needs nothing is turned on and off with one tap", async () => {
  const sent = open("providers", {
    "GET /providers": () => page(subVault()),
    "PUT /providers/subvault": () => [200, subVault({ is_on: true })],
    "POST /providers/subvault/off": () => [200, subVault()],
  });
  (await screen.findByRole("button", { name: "Turn on SubVault" })).focus();
  await press("Turn on SubVault");
  expect(await screen.findByText("SubVault is on.")).toBe(document.activeElement);
  await press("Turn off SubVault");
  await screen.findByText("SubVault is off.");
  expect(sent.map(({ method, body }) => [method, body])).toEqual([
    ["PUT", {}],
    ["POST", {}],
  ]);
});

test("a key is stored once it works, is never shown again, and stays when it is refused", async () => {
  let answer = refusal(424, "auth", "SubDL refused the key.");
  const sent = open("providers", {
    "GET /providers": () => page(subDl()),
    "PUT /providers/subdl": () => answer,
  });
  await press("Turn on SubDL");
  const key = await screen.findByLabelText<HTMLInputElement>("Key");
  expect([key.type, key.getAttribute("autocomplete")]).toEqual(["password", "new-password"]);
  expect(key).toBe(document.activeElement);
  type("Key", "k3y");
  await press("Save");
  expect((await screen.findByRole("alert")).textContent).toContain("SubDL refused the key.");
  expect(key.value).toBe("k3y");
  answer = [200, subDl({ is_on: true, is_stored: true })];
  await press("Save");
  await screen.findByText("The key works, and is stored.");
  screen.getByText("SubDL does not say how many downloads are left, so nothing is kept back for you there.");
  await press("Change SubDL");
  expect(screen.getByLabelText<HTMLInputElement>("Key").value).toBe("");
  expect(sent.map(({ body }) => body)).toEqual(Array(2).fill({ secret: "k3y" }));
});

test("what is typed for one site does not touch another", async () => {
  open("providers", {
    "GET /providers": () => page(openSubtitles(), subDl()),
    "PUT /providers/subdl": () => [200, subDl({ is_on: true, is_stored: true })],
  });
  await press("Turn on OpenSubtitles.com");
  type("User name", "ann");
  await press("Turn on SubDL");
  type("Key", "k3y");
  fireEvent.click((await part("SubDL")).getByRole("button", { name: "Save" }));
  await screen.findByText("The key works, and is stored.");
  expect(screen.getByLabelText<HTMLInputElement>("User name").value).toBe("ann");
});

test("the account at a site is stored once it works, and what was typed stays when it does not", async () => {
  let answer = refusal(424, "auth", REFUSED);
  const sent = open("providers", {
    "GET /providers": () => page(openSubtitles()),
    [`PUT ${SITE}`]: () => answer,
  });
  await press("Turn on OpenSubtitles.com");
  expect((await screen.findByLabelText("Password")).getAttribute("autocomplete")).toBe("new-password");
  type("User name", "ann");
  type("Password", "s3cret");
  fireEvent.click(screen.getByLabelText("This is a VIP account"));
  await press("Save");
  expect((await screen.findByRole("alert")).textContent).toContain("refused the user name");
  expect(screen.getByLabelText<HTMLInputElement>("User name").value).toBe("ann");
  answer = [200, signedIn({ vip: true })];
  screen.getByRole("button", { name: "Save" }).focus();
  await press("Save");
  expect(await screen.findByText("The account works, and is stored.")).toBe(document.activeElement);
  expect(screen.queryByLabelText("Password")).toBeNull();
  expect(screen.getByText("ann").parentElement?.textContent).toBe("ann, VIP");
  expect(sent.map(({ body }) => body)).toEqual(
    Array(2).fill({ user_name: "ann", secret: "s3cret", vip: true }),
  );
});

test.each<[string, Provider, string, string | null]>([
  [
    "a refused account",
    signedIn({ problem: "auth" }),
    "OpenSubtitles.com refused your account. Enter it again.",
    "Password",
  ],
  [
    "a refused key",
    subDl({ is_on: true, is_stored: true, problem: "auth" }),
    "SubDL refused your key. Enter it again.",
    "Key",
  ],
  [
    "a lost password",
    signedIn({ problem: "password_lost" }),
    "SubMon can no longer read the stored password for OpenSubtitles.com.",
    "Password",
  ],
  [
    "a lost key",
    subDl({ is_on: true, is_stored: true, problem: "password_lost" }),
    "SubMon can no longer read the stored key for SubDL.",
    "Key",
  ],
  ["a SubMon without a key", openSubtitles({ problem: "no_app_key" }), "SUBMON_OPENSUBTITLES_KEY", null],
  [
    "a site that refused SubMon",
    subVault({ is_on: true, problem: "auth" }),
    "SubVault refused what SubMon asked.",
    null,
  ],
])("%s says what to do", async (_, provider, words, label) => {
  open("providers", { "GET /providers": () => page(provider) });
  const site = await part(provider.name);
  expect(site.getByText(/SubMon|refused/, { selector: ".need" }).textContent).toContain(words);
  expect(site.queryByLabelText(/^(Password|Key)$/)).toBe(label && site.getByLabelText(label));
  expect(site.queryByRole("button", { name: /^Turn off/ }) !== null).toBe(provider.is_on);
  expect(site.queryByRole("button", { name: /^Remove/ }) !== null).toBe(provider.is_stored);
  expect(site.queryByRole("button", { name: /^Turn on/ })).toBeNull();
});

test("a stored account is changed or removed", async () => {
  open("providers", {
    "GET /providers": () => page(signedIn()),
    [`DELETE ${SITE}`]: () => [200, openSubtitles()],
  });
  await press("Change OpenSubtitles.com");
  expect(screen.getByLabelText<HTMLInputElement>("User name").value).toBe("ann");
  expect(screen.getByLabelText<HTMLInputElement>("Password").value).toBe("");
  await press("Cancel");
  screen.getByRole("button", { name: "Remove account OpenSubtitles.com" }).focus();
  await press("Remove account OpenSubtitles.com");
  expect(await screen.findByText("The account was removed.")).toBe(document.activeElement);
  await press("Turn on OpenSubtitles.com");
  expect(screen.getByLabelText<HTMLInputElement>("User name").value).toBe("");
});

test.each<[string, Provider, string | null]>([
  ["account", signedIn(), "ann"],
  ["key", subDl({ is_on: true, is_stored: true }), null],
])("a site is turned off and on again with the same %s", async (what, provider, user) => {
  const sent = open("providers", {
    "GET /providers": () => page(provider),
    [`POST /providers/${provider.id}/off`]: () => [200, { ...provider, is_on: false }],
    [`POST /providers/${provider.id}/on`]: () => [200, provider],
  });
  const site = await part(provider.name);
  site.getByRole("button", { name: `Turn off ${provider.name}` }).focus();
  await press(`Turn off ${provider.name}`);
  await site.findByText(`${provider.name} is off.`);
  expect(site.getByRole("heading").textContent).toBe(`${provider.name} Off`);
  site.getByText(`Its ${what} is stored.`);
  if (user) site.getByText(user);
  expect(site.queryByText(/You can make one/)).toBeNull();
  site.getByRole("button", { name: `Remove ${what} ${provider.name}` });
  await press(`Turn on ${provider.name}`);
  expect(await site.findByText(`${provider.name} is on.`)).toBe(document.activeElement);
  expect(site.queryByLabelText(/^(Password|Key)$/)).toBeNull();
  expect(sent.map(({ method, path }) => `${method} ${path}`)).toEqual([
    `POST /providers/${provider.id}/off`,
    `POST /providers/${provider.id}/on`,
  ]);
});

test("an account that was read before a change does not come back", async () => {
  const { answer, give } = later();
  let isLate = false;
  open("providers", {
    "GET /providers": () => (isLate ? answer : page(signedIn())),
    [`DELETE ${SITE}`]: () => [200, openSubtitles()],
  });
  await screen.findByRole("button", { name: "Remove account OpenSubtitles.com" });
  isLate = true;
  const reading = queryClient.refetchQueries({ queryKey: ["providers"] });
  await press("Remove account OpenSubtitles.com");
  await screen.findByText("The account was removed.");
  await act(async () => {
    give(page(signedIn()));
    await reading;
  });
  expect(queryClient.getQueryData<Provider[]>(["providers"])?.[0]?.user_name).toBeNull();
});

test("an account is not removed while it is being stored, nor stored while it is removed", async () => {
  const { answer, give } = later();
  const sent = open("providers", {
    "GET /providers": () => page(signedIn({ problem: "auth" })),
    [`PUT ${SITE}`]: () => answer,
    [`DELETE ${SITE}`]: () => [200, openSubtitles()],
  });
  await screen.findByLabelText("Password");
  type("Password", "s3cret");
  await press("Save");
  await press("Remove account OpenSubtitles.com");
  expect(sent.map(({ method }) => method)).toEqual(["PUT"]);
  await act(async () => give(refusal(424, "auth", "No.")));
  await press("Remove account OpenSubtitles.com");
  await screen.findByText("The account was removed.");
  await press("Turn on OpenSubtitles.com");
  expect(screen.getByLabelText<HTMLInputElement>("User name").value).toBe("");
  expect(screen.getByLabelText<HTMLInputElement>("Password").value).toBe("");
});

const BY_ITSELF = "Get subtitles for new videos by itself";
const hintOf = (field: HTMLElement) =>
  document.getElementById(field.getAttribute("aria-describedby") ?? "")?.textContent;

test("subtitles for new videos are off, and need the permission to save", async () => {
  let now: Root = films;
  const sent = open("libraries", {
    "GET /roots": () => page(now),
    "PATCH /roots/1": ({ body }) => {
      now = { ...now, ...(body as Partial<Root>) };
      if (!now.may_write) now = { ...now, automatic: false };
      return [200, now];
    },
  });
  const itself = await screen.findByRole<HTMLInputElement>("checkbox", { name: BY_ITSELF });
  const mayWrite = screen.getByRole<HTMLInputElement>("checkbox", { name: "SubMon may save subtitles here" });
  expect([itself.checked, itself.disabled]).toEqual([false, true]);
  expect(hintOf(itself)).toBe("SubMon has to be allowed to save subtitles here first.");
  fireEvent.click(mayWrite);
  await waitFor(() => expect(itself.disabled).toBe(false));
  expect(hintOf(itself)).toMatch(/come from now on.*wrong timing.*original is kept/);
  fireEvent.click(itself);
  await waitFor(() => expect(sent.at(-1)?.body).toEqual({ automatic: true }));
  await waitFor(() => expect(itself.checked).toBe(true));
  await waitFor(() => expect(screen.queryByText("One moment…")).toBeNull());
  fireEvent.click(mayWrite);
  await waitFor(() => expect([itself.checked, itself.disabled]).toEqual([false, true]));
});

const OLDER = "Also for the videos that were there before";

test("the videos that were there before need the switch for new ones", async () => {
  let now: Root = { ...films, may_write: true };
  const sent = open("libraries", {
    "GET /roots": () => page(now),
    "PATCH /roots/1": ({ body }) => {
      now = { ...now, ...(body as Partial<Root>) };
      return [200, now];
    },
  });
  const older = await screen.findByRole<HTMLInputElement>("checkbox", { name: OLDER });
  expect([older.checked, older.disabled]).toEqual([false, true]);
  expect(hintOf(older)).toBe("For this, the box above has to be ticked.");
  fireEvent.click(screen.getByRole("checkbox", { name: BY_ITSELF }));
  await waitFor(() => expect(older.disabled).toBe(false));
  expect(hintOf(older)).toBe(
    "1,234 of them lack a subtitle. SubMon gets these when nothing else is to be done, the newest first.",
  );
  fireEvent.click(older);
  await waitFor(() => expect(sent.at(-1)?.body).toEqual({ older: true }));
  await waitFor(() => expect(older.checked).toBe(true));
});

test.each([
  [null, "What they lack is counted when the folder is available again."],
  [0, "None of them lacks a subtitle now."],
  [1, "1 of them lacks a subtitle. SubMon gets it when nothing else is to be done."],
])("%s older videos that lack one", async (older_lacking, told) => {
  open("libraries", {
    "GET /roots": () => page({ ...films, may_write: true, automatic: true, older_lacking }),
  });
  expect(hintOf(await screen.findByRole("checkbox", { name: OLDER }))).toBe(told);
});

const KEPT = "Keep for downloads by hand, on each site that says what is left";

test("downloads are kept for the owner, as many as they say", async () => {
  let now = settings;
  const sent = open("providers", {
    "GET /providers": () => page(signedIn()),
    "GET /settings": () => [200, now],
    "PATCH /settings": ({ body }) => {
      now = { ...now, ...body };
      return [200, now];
    },
  });
  const kept = await screen.findByLabelText<HTMLSelectElement>(KEPT);
  expect([kept.value, kept.options[0]?.text]).toEqual(["20", "None"]);
  expect(hintOf(kept)).toContain("a quarter");
  fireEvent.change(kept, { target: { value: "0" } });
  await screen.findByText("Saved");
  expect(sent.map(({ body }) => body)).toEqual([{ reserve: 0 }]);
  expect(kept.value).toBe("0");
});

test("a number that is not offered is shown as it is stored", async () => {
  open("providers", {
    "GET /providers": () => page(signedIn()),
    "GET /settings": () => [200, { ...settings, reserve: 35 }],
  });
  const kept = await screen.findByLabelText<HTMLSelectElement>(KEPT);
  expect(kept.value).toBe("35");
  expect([...kept.options].map(({ value }) => Number(value)).slice(3, 6)).toEqual([20, 35, 50]);
});
