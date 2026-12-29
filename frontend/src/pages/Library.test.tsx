import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Route, Routes } from "react-router";
import { afterEach, expect, test, vi } from "vitest";
import { forget, type ListedTitle, type Profile, type Progress, queryClient } from "../api";
import { Finder } from "../components/Finder";
import {
  type Answers,
  type Asked,
  address,
  batch,
  gaps,
  idle,
  later,
  page,
  pass,
  refusal,
  serve,
  show,
  signedIn,
} from "../test-api";
import { device } from "../test-setup";
import Library from "./Library";

const LANGUAGES = {
  en: "English",
  es: "Spanish",
  sv: "Swedish",
  da: "Danish",
  fi: "Finnish",
  he: "Hebrew",
} as Record<string, string>;
const languages = Object.entries(LANGUAGES).map(([code, name]) => ({ code, name, variants: [], files: 0 }));
const profile = (id: number, codes: string[], values: Partial<Profile> = {}) =>
  ({
    id,
    name: `Profile ${id}`,
    version: 2,
    is_default: id === 1,
    rules: codes.map((language) => ({ language, choices: [language], required: true, unless_audio: false })),
    movies: 1,
    series: 0,
    ...values,
  }) as Profile;
const none = { embedded: 0, external: 0, missing: 0, unknown: 0, not_needed: 0, percent: null };
const title = (id: number, name: string, values: Partial<ListedTitle> = {}): ListedTitle => ({
  id,
  kind: "movie",
  name,
  year: 1988,
  poster: null,
  videos: 1,
  unread: 0,
  away: 0,
  file_count: 1,
  duration: 7920,
  folders: [`/media/films/${name}`],
  audio: ["en"],
  profiles: [{ id: 1, name: "Profile 1" }],
  languages: ["en", "sv"].map((language) => ({
    ...none,
    language,
    required: true,
    missing: 1,
    status: "missing",
  })),
  matching: 1,
  ...values,
});
const listed = (items: ListedTitle[], more = {}) =>
  [
    200,
    {
      items,
      total: items.length,
      skip: 0,
      videos: items.length,
      kinds: { movie: { titles: items.length, videos: 0 }, series: { titles: 4, videos: 9 } },
      ...more,
    },
  ] as [number, unknown];
const root = {
  id: 1,
  kind: "movie",
  name: "Films",
  health: "ok",
  videos: 0,
  last_complete_scan: "2026-12-01T00:00:00Z",
  scan: null,
};
const server = { id: 1, name: "Living room", problem: null };

function open(
  titles: (asked: Asked) => ReturnType<typeof listed> | Promise<never>,
  more: Answers = {},
  at = "",
) {
  serve({
    "GET /titles": titles as Answers[string],
    "GET /languages": () => page(...languages),
    "GET /profiles": () => page(profile(1, ["en", "sv"])),
    "GET /roots": () => page(root),
    "GET /servers": () => page(server),
    "GET /progress": () => [200, idle],
    ...more,
  });
  show(
    <>
      <Finder />
      <Routes>
        <Route path="/library/*" element={<Library />} />
      </Routes>
    </>,
    `/library${at}`,
  );
}
test("the folders of what is listed are scanned, and no others", async () => {
  const scanned: unknown[] = [];
  const more: Answers = {
    "GET /roots": () => page(root, { ...root, id: 2, kind: "series" }, { ...root, id: 3 }),
    "POST /scans": ({ body }) => {
      scanned.push(body.root_id);
      return [200, {}];
    },
  };
  open(() => listed([]), more, "?kind=series");
  fireEvent.click(await screen.findByRole("button", { name: "Scan now" }));
  await waitFor(() => expect(scanned).toEqual([2]));
});

const THREE = [title(1, "Alien"), title(2, "Brazil"), title(3, "Casablanca")];
const chosen = () => screen.getAllByRole("row").filter((row) => row.getAttribute("aria-selected") === "true");
const headers = () => screen.getAllByRole("columnheader").map((header) => header.textContent);

afterEach(() => {
  vi.useRealTimers();
});

test("the languages of the profile are the columns, in its order", async () => {
  open(() => listed(THREE));
  await screen.findByRole("grid");
  expect(headers()).toEqual(["", "Title", "English", "Swedish"]);
});

test.each([
  ["many languages", [profile(1, ["en", "es", "sv", "da", "fi"])]],
  ["profiles that differ", [profile(1, ["en", "sv"]), profile(2, ["es"])]],
])("with %s they share one column, and a legend explains it", async (_, profiles) => {
  open(() => listed(THREE), { "GET /profiles": () => page(...profiles) });
  await screen.findByRole("grid");
  expect(headers()).toEqual(expect.arrayContaining(["Title", "Subtitles"]));
  expect(within(screen.getByRole("list", { name: "Legend" })).getByText("Missing")).toBeTruthy();
  expect(screen.getAllByRole("img", { name: "Swedish: missing" })).toHaveLength(3);
});

test("a profile that no movie follows changes nothing", async () => {
  open(() => listed(THREE), {
    "GET /profiles": () => page(profile(1, ["en", "sv"]), profile(2, ["es"], { movies: 0, series: 3 })),
  });
  await screen.findByRole("grid");
  expect(headers()).toEqual(["", "Title", "English", "Swedish", "Profile"]);
});

test("the arrow keys choose a row, and Enter opens it", async () => {
  open(() => listed(THREE));
  await screen.findByRole("grid");
  expect(chosen().map((row) => row.textContent)).toEqual([expect.stringContaining("Alien")]);
  const [first] = chosen();
  first?.focus();
  fireEvent.keyDown(first as HTMLElement, { key: "ArrowDown" });
  await waitFor(() => expect(chosen()[0]?.textContent).toContain("Brazil"));
  expect(document.activeElement).toBe(chosen()[0]);
  expect(address.all).toBe("/library?selected=2");
  expect(within(screen.getByRole("complementary")).getByRole("heading", { level: 2 }).textContent).toBe(
    "Brazil",
  );
  fireEvent.keyDown(document.activeElement as HTMLElement, { key: "End" });
  await waitFor(() => expect(chosen()[0]?.textContent).toContain("Casablanca"));
  fireEvent.keyDown(document.activeElement as HTMLElement, { key: "Enter" });
  await waitFor(() => expect(address.all).toBe("/library/3"));
});

test("on a phone a row opens its page, and nothing is selected", async () => {
  device.dark = true;
  open(() => listed(THREE));
  await screen.findByRole("table");
  expect(screen.queryByRole("complementary")).toBeNull();
  expect(screen.getAllByRole("img", { name: "Swedish: missing" })).toHaveLength(3);
  fireEvent.click(screen.getAllByRole("img", { name: "Swedish: missing" })[1] as HTMLElement);
  await waitFor(() => expect(address.all).toBe("/library/2"));
});

/** In the bar of the page. */
async function search(text: string) {
  const field = await screen.findByRole("combobox", { name: "Find a title" });
  act(() => field.focus());
  fireEvent.change(field, { target: { value: text } });
  fireEvent.keyDown(field, { key: "Enter" });
}
const searched = () => screen.queryByRole("button", { name: /^Search:/ });

test("a search in the bar is shown among the filters, where it can be changed and taken away", async () => {
  open(({ query }) => listed(query.q ? [title(1, "Alien")] : THREE), {}, "?sort=year&page=2");
  await screen.findByText("Brazil");
  expect(searched()).toBeNull();
  await search("alien");
  await waitFor(() => expect(address.all).toBe("/library?kind=movie&q=alien&sort=year"));
  await waitFor(() => expect(screen.queryByText("Brazil")).toBeNull());
  expect(searched()?.textContent).toBe("Search: alien");
  fireEvent.click(searched() as HTMLElement);
  const field = screen.getByRole<HTMLInputElement>("combobox", { name: "Find a title" });
  expect(document.activeElement).toBe(field);
  expect(field.value).toBe("alien");
  fireEvent.keyDown(field, { key: "Escape" });
  fireEvent.click(screen.getByRole("button", { name: "End the search" }));
  await screen.findByText("Brazil");
  expect(address.all).toBe("/library?kind=movie&sort=year");
  expect(searched()).toBeNull();
  expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1 }));
});

test("an old list stays, marked as old, until the one that was asked for is there", async () => {
  const slow = later();
  open(({ query }) => {
    if (query.sort === "closest") return listed(THREE);
    return query.q ? (slow.answer as Promise<never>) : listed(THREE);
  });
  await screen.findByRole("grid");
  await search("alien");
  await waitFor(() => expect(screen.getByRole("grid").closest("[aria-busy=true]")).toBeTruthy());
  expect(screen.getByText("Brazil")).toBeTruthy();
  await act(async () => slow.give(listed([title(1, "Alien")])));
  await waitFor(() => expect(screen.queryByText("Brazil")).toBeNull());
});

test("the search goes when everything is shown again", async () => {
  open(({ query }) => listed(query.q ? [] : THREE), {}, "?q=zzz&show=missing");
  expect(await screen.findByText("Nothing here matches.")).toBeTruthy();
  fireEvent.click(screen.getByRole("link", { name: "Show everything" }));
  await screen.findByRole("grid");
  expect(searched()).toBeNull();
  expect(address.all).toBe("/library?kind=movie");
});

test("an address that makes no sense shows the library", async () => {
  let query = {};
  open(
    (asked) => {
      query = asked.query;
      return listed(THREE);
    },
    {},
    "?kind=x&show=y&lang=!!&profile=z&sort=1&page=-2",
  );
  await screen.findByRole("grid");
  expect(query).toEqual({ kind: "movie", show: "all", sort: "name", skip: "0", limit: "120" });
});

test("no library yet leads to the settings", async () => {
  open(() => listed([]), { "GET /roots": () => page() });
  expect(await screen.findByText("No library was added yet.")).toBeTruthy();
  expect(screen.getByRole("link", { name: "Add folders" }).getAttribute("href")).toBe(
    "/settings/libraries/add",
  );
});

test.each<[string, Partial<Progress>, object]>([
  ["a scan runs", { scans: 1 }, root],
  ["a folder was never read whole", {}, { ...root, last_complete_scan: null }],
  ["the server is still asked", { waiting: 3 }, root],
])("nothing is not said to be there while %s", async (_, progress, folder) => {
  open(() => listed([]), {
    "GET /progress": () => [200, { ...idle, ...progress }],
    "GET /roots": () => page(folder),
  });
  expect(await screen.findByText("SubMon has not found any movies yet.")).toBeTruthy();
});

test("an empty library is said to be empty once all is known", async () => {
  open(() => listed([]));
  expect(await screen.findByText("There are no movies in your folders.")).toBeTruthy();
});

test("whoever only has series begins there", async () => {
  let kind = "";
  open(
    ({ query }) => {
      kind = query.kind ?? "";
      return listed([title(1, "Łódź", { kind: "series" })]);
    },
    { "GET /roots": () => page({ ...root, kind: "series" }) },
  );
  await screen.findByRole("grid");
  expect(kind).toBe("series");
});

test("new videos that wait for a server that is away are counted", async () => {
  open(() => listed(THREE), {
    "GET /servers": () => page({ ...server, problem: "unreachable" }),
    "GET /progress": () => [200, { ...idle, waiting: 3 }],
  });
  const line = await screen.findByText(/3 new videos wait for/);
  expect(line.textContent).toBe("3 new videos wait for Living room, which cannot be read now. Media server");
  expect(within(line).getByRole("link").getAttribute("href")).toBe("/settings/server");
});

test("a list that cannot be loaded says why, and can be tried again", async () => {
  let works = false;
  open(() => (works ? listed(THREE) : (refusal(500, "failed", "It did not work.") as never)));
  expect((await screen.findByRole("alert")).textContent).toContain("It did not work.");
  works = true;
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByRole("grid")).toBeTruthy();
});

test("a title whose languages are not known yet says so", async () => {
  open(() => listed([title(1, "Alien", { languages: [], profiles: [] })]));
  await screen.findByRole("grid");
  expect(within(screen.getByRole("grid")).getAllByText("Not checked yet")).toHaveLength(1);
  expect(within(screen.getByRole("grid")).queryByText("Missing")).toBeNull();
});

const away = { ...root, health: "unavailable", videos: 3 };

test("a folder that is away is named, and its titles are not said to wait for a check", async () => {
  open(() => listed([title(1, "Alien", { languages: [], away: 1 }), title(2, "Brazil")]), {
    "GET /roots": () => page(away, { ...root, id: 2, name: "More films" }),
  });
  const line = await screen.findByText(/is not available/);
  expect(line.textContent).toContain("Films is not available");
  expect(within(line).getByRole("link").getAttribute("href")).toBe("/settings/libraries/1");
  const row = await screen.findByRole("row", { name: /Alien/ });
  expect(within(row).getAllByText("Folder not available")).toHaveLength(1);
  expect(screen.queryByText("Not checked yet")).toBeNull();
  expect(within(screen.getByRole("complementary")).getByText("Folder not available")).toBeTruthy();
});

test("nothing is not said to match for certain while a folder is away", async () => {
  open(() => listed([]), { "GET /roots": () => page(away) }, "?show=missing");
  expect(await screen.findByText("Nothing matches in the folders that are available.")).toBeTruthy();
  expect(screen.queryByText("Nothing here matches.")).toBeNull();
});

test("a profile without languages is not taken for a check that waits", async () => {
  open(() => listed([title(1, "Alien", { languages: [] })]), {
    "GET /profiles": () => page(profile(1, []), profile(2, ["en"])),
  });
  await screen.findByRole("grid");
  expect(screen.getAllByText("No languages wanted")).toHaveLength(2);
  expect(screen.queryByText("Not checked yet")).toBeNull();
});

test("a video that was not read yet is told from one whose language is unknown", async () => {
  const unknown = { ...none, language: "en", required: true, unknown: 1, status: "unknown" as const };
  open(() =>
    listed([
      title(1, "Alien", { languages: [unknown], unread: 1 }),
      title(2, "Brazil", { languages: [unknown] }),
    ]),
  );
  await screen.findByRole("grid");
  const row = (name: RegExp) => within(screen.getByRole("row", { name }));
  expect(row(/Alien/).getByText("Not read yet")).toBeTruthy();
  expect(row(/Brazil/).getByText("Unknown")).toBeTruthy();
  expect(within(screen.getByRole("complementary")).getByText("Not read yet")).toBeTruthy();
});

test("the inspector counts what of a series is not read or not there", async () => {
  open(
    () => listed([title(1, "Łódź", { kind: "series", videos: 16, matching: 16, unread: 4, away: 1 })]),
    {},
    "?kind=series",
  );
  const inspector = within(await screen.findByRole("complementary"));
  expect(inspector.getByText("4 of its 16 episodes were not read yet")).toBeTruthy();
  expect(inspector.getByText("1 of its 16 episodes is in a folder that is not available")).toBeTruthy();
});

const again = () => act(() => queryClient.refetchQueries({ queryKey: ["titles"] }));
const inspected = () =>
  within(screen.getByRole("complementary")).getByRole("heading", { level: 2 }).textContent;

test("a reload by itself keeps the title in the inspector", async () => {
  let items = THREE;
  open(() => listed(items));
  await screen.findByRole("grid");
  items = [title(9, "Aaron"), ...THREE];
  await again();
  expect(await screen.findByText("Aaron")).toBeTruthy();
  expect(inspected()).toBe("Alien");
  expect(chosen()[0]?.textContent).toContain("Alien");
});

test.each(["", "?selected=2"])(
  "a title that leaves the page stays inspected, and the focus stays in its place (%s)",
  async (at) => {
    let items = THREE;
    open(() => listed(items), {}, at);
    await screen.findByRole("grid");
    const [row] = chosen();
    const name = inspected();
    act(() => row?.focus());
    const place = screen.getAllByRole("row").indexOf(row as HTMLElement);
    items = THREE.filter((each) => each.name !== name);
    await again();
    await waitFor(() => expect(within(screen.getByRole("grid")).queryByText(name as string)).toBeNull());
    expect(inspected()).toBe(name);
    expect(within(screen.getByRole("complementary")).getByText("It is no longer in this list.")).toBeTruthy();
    expect(document.activeElement).toBe(screen.getAllByRole("row")[place]);
    expect(chosen()).toHaveLength(0);
    fireEvent.keyDown(document.activeElement as HTMLElement, { key: "Home" });
    await waitFor(() => expect(inspected()).toBe(items[0]?.name));
  },
);

test("the last row leaves the focus where the reason stands", async () => {
  let items = [title(1, "Alien")];
  open(() => listed(items), {}, "?show=missing");
  await screen.findByRole("grid");
  act(() => chosen()[0]?.focus());
  items = [];
  await again();
  const reason = await screen.findByText("Nothing here matches.");
  expect(document.activeElement?.contains(reason)).toBe(true);
  expect(document.activeElement).not.toBe(document.body);
});

test("an old answer is not judged by new filters", async () => {
  const slow = later();
  open(({ query }) =>
    query.kind === "series" ? (slow.answer as Promise<never>) : listed(query.show === "missing" ? [] : THREE),
  );
  await screen.findByRole("grid", { name: "Movies" });
  fireEvent.click(screen.getByRole("link", { name: /Series/ }));
  await waitFor(() => expect(screen.getByRole("grid").closest("[aria-busy=true]")).toBeTruthy());
  expect(screen.getByRole("grid", { name: "Movies" })).toBeTruthy();
  expect(screen.queryByText(/episodes/)).toBeNull();
});

test("an empty old answer says nothing of the filters that were just taken away", async () => {
  const slow = later();
  open(
    ({ query }) => (query.show === "missing" ? listed([]) : (slow.answer as Promise<never>)),
    {},
    "?show=missing",
  );
  await screen.findByText("Nothing here matches.");
  fireEvent.click(screen.getByRole("link", { name: "Show everything" }));
  await waitFor(() => expect(address.all).toBe("/library?kind=movie"));
  expect(screen.queryByText("There are no movies in your folders.")).toBeNull();
  await act(async () => slow.give(listed(THREE)));
  expect(await screen.findByRole("grid")).toBeTruthy();
});

test("videos that the server does not know are in the folders too", async () => {
  open(() => listed([]), { "GET /roots": () => page({ ...root, videos: 5 }) });
  expect(await screen.findByText("The media server names no movies in your folders.")).toBeTruthy();
});

test("only languages that a profile requires can be chosen", async () => {
  const wanted = profile(1, ["en", "sv"]);
  wanted.rules[1] = { ...(wanted.rules[1] as Profile["rules"][number]), required: false };
  open(() => listed(THREE), { "GET /profiles": () => page(wanted) });
  await screen.findByRole("grid");
  const field = screen.getByLabelText<HTMLSelectElement>("Language");
  expect([...field.options].map(({ text }) => text)).toEqual(["Any", "English"]);
  expect(headers()).toEqual(["", "Title", "English", "Swedish"]);
});

/** How often the list was asked for, with a clock that the test turns. */
function counted(progress: () => Partial<Progress>, answers: () => Promise<void> = async () => {}) {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  let times = 0;
  open(
    (async () => {
      times += 1;
      await answers();
      return listed(THREE);
    }) as never,
    { "GET /progress": () => [200, { ...idle, ...progress() }] },
  );
  return () => times;
}
test("the list is loaded again when fewer videos wait for the server", async () => {
  let waiting = 3;
  const times = counted(() => ({ waiting }));
  await screen.findByRole("grid");
  await pass(30);
  expect(times()).toBe(1);
  waiting = 2;
  await pass(30);
  expect(times()).toBe(2);
  await pass(60);
  expect(times()).toBe(2);
});

test("a list that takes long is loaded less often", async () => {
  const slowly = () => new Promise<void>((resolve) => setTimeout(resolve, 3_000));
  const times = counted(() => ({ probes: 5 }), slowly);
  await pass(4);
  await screen.findByRole("grid");
  expect(times()).toBe(1);
  await pass(25);
  expect(times()).toBe(1);
  await pass(10);
  expect(times()).toBe(2);
});

/** What the page says of an empty list, each time it says something else. */
function saying() {
  const said: string[] = [];
  const look = () => {
    const now = document.querySelector(".reason")?.textContent ?? "";
    if (now && said.at(-1) !== now) said.push(now);
  };
  const observer = new MutationObserver(look);
  observer.observe(document.body, { subtree: true, childList: true, characterData: true });
  return { said, stop: () => observer.disconnect() };
}
const CERTAIN = /Nothing here matches\.|Nothing matches|names no|There are no/;

test.each([
  ["", "work ends", { probes: 2 }, {}],
  ["?show=missing", "work ends", { probes: 2 }, {}],
  ["", "the server has named all", { waiting: 3 }, {}],
  ["", "all is named and the reading goes on", { waiting: 3, probes: 2 }, { probes: 2 }],
])("an empty list from before is not taken for the last word (%s, %s)", async (at, _, before, after) => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  let progress: Progress = { ...idle, ...before };
  let isDone = false;
  let times = 0;
  open(
    (async () => {
      times += 1;
      const items = isDone ? THREE : [];
      if (isDone) await new Promise<void>((resolve) => setTimeout(resolve, 3_000));
      return listed(items);
    }) as never,
    {
      "GET /progress": () => [200, progress],
      "GET /roots": () => page({ ...root, videos: 3 }),
    },
    at,
  );
  await waitFor(() => expect(document.querySelector(".reason")).toBeTruthy());
  const { said, stop } = saying();
  isDone = true;
  progress = { ...idle, ...after };
  await pass(6);
  stop();
  expect(screen.getByRole("grid")).toBeTruthy();
  expect(said.filter((each) => CERTAIN.test(each))).toEqual([]);
  expect(times).toBe(2);
});

test("a list that was asked for before the work ended is asked for once more", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  let progress: Progress = { ...idle, evaluations: 1 };
  let times = 0;
  open(
    (async () => {
      times += 1;
      const items = times === 1 ? [] : THREE;
      await new Promise<void>((resolve) => setTimeout(resolve, 5_000));
      return listed(items);
    }) as never,
    { "GET /progress": () => [200, progress], "GET /roots": () => page({ ...root, videos: 3 }) },
  );
  await pass(1);
  progress = idle;
  const { said, stop } = saying();
  await pass(12);
  stop();
  expect(times).toBe(2);
  expect(said.filter((each) => CERTAIN.test(each))).toEqual([]);
  expect(screen.getByRole("grid")).toBeTruthy();
});

test("the last state of a list comes at once, and only once", async () => {
  let probes = 5;
  const times = counted(() => ({ probes }));
  await screen.findByRole("grid");
  await pass(1);
  expect(times()).toBe(1);
  probes = 0;
  await pass(3);
  expect(times()).toBe(2);
  await pass(60);
  expect(times()).toBe(2);
});

test("a last load that fails is not repeated without a pause", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  let progress: Progress = { ...idle, probes: 1 };
  let times = 0;
  open(
    (async () => {
      times += 1;
      if (times === 1) return listed(THREE);
      await new Promise<void>((resolve) => setTimeout(resolve, 500));
      return refusal(500, "failed", "It did not work.");
    }) as never,
    { "GET /progress": () => [200, progress] },
  );
  await screen.findByRole("grid");
  progress = idle;
  await pass(8);
  expect(times).toBe(2);
  await pass(10);
  expect(times).toBe(3);
});

test("an empty list from an earlier visit is not taken for the last word", async () => {
  const slow = later();
  let visits = 0;
  open(
    () => {
      visits += 1;
      return visits === 1 ? listed([]) : (slow.answer as Promise<never>);
    },
    { "GET /roots": () => page({ ...root, videos: 3 }) },
  );
  await screen.findByText("The media server names no movies in your folders.");
  cleanup();
  show(
    <Routes>
      <Route path="/library/*" element={<Library />} />
    </Routes>,
    "/library",
  );
  expect(await screen.findByText("SubMon has not found any movies yet.")).toBeTruthy();
  await act(async () => slow.give(listed(THREE)));
  expect(await screen.findByRole("grid")).toBeTruthy();
});

test("folders from before the work are not taken for what is in them now", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  let progress: Progress = { ...idle, probes: 1 };
  const slow = later();
  let asked = 0;
  open(() => listed([]), {
    "GET /progress": () => [200, progress],
    "GET /roots": () => {
      asked += 1;
      return asked === 1 ? page(root) : slow.answer;
    },
  });
  await waitFor(() => expect(document.querySelector(".reason")).toBeTruthy());
  progress = idle;
  await pass(4);
  expect(screen.queryByText("There are no movies in your folders.")).toBeNull();
  await act(async () => slow.give(page({ ...root, videos: 3 })));
  expect(await screen.findByText("The media server names no movies in your folders.")).toBeTruthy();
});

test("work that ends again while the last state is loaded asks for it once more", async () => {
  let probes = 1;
  let takes = 0;
  const slowly = () => new Promise<void>((resolve) => setTimeout(resolve, takes));
  const times = counted(() => ({ probes, waiting: 1 }), slowly);
  await screen.findByRole("grid");
  takes = 9_000;
  for (const now of [0, 1, 0]) {
    probes = now;
    await pass(3);
  }
  expect(times()).toBe(2);
  await pass(8);
  expect(times()).toBe(3);
  await pass(120);
  expect(times()).toBe(3);
});

test("a clock that is set back does not make the list load without a pause", async () => {
  let probes = 1;
  const times = counted(() => ({ probes }));
  await screen.findByRole("grid");
  probes = 0;
  await pass(3);
  expect(times()).toBe(2);
  vi.setSystemTime(Date.now() - 3_600_000);
  fireEvent.change(screen.getByRole("combobox", { name: "Order" }), { target: { value: "year" } });
  await pass(8);
  expect(times()).toBeLessThanOrEqual(4);
});

test("on a phone the filters are behind a button that says how many are set", async () => {
  device.dark = true;
  open(() => listed(THREE));
  await screen.findByRole("table");
  const folded = () => screen.getByRole("button", { name: /^Filters and order/ });
  expect(screen.queryByRole("combobox")).toBeNull();
  expect(folded().textContent).toBe("Filters and order");
  fireEvent.click(folded());
  expect(folded().getAttribute("aria-expanded")).toBe("true");
  fireEvent.change(screen.getByRole("combobox", { name: "Subtitles" }), { target: { value: "missing" } });
  await waitFor(() => expect(folded().textContent).toBe("Filters and order, 1 set"));
  fireEvent.change(screen.getByRole("combobox", { name: "Order" }), { target: { value: "year" } });
  await waitFor(() => expect(folded().textContent).toBe("Filters and order, 2 set"));
  fireEvent.click(folded());
  expect(screen.queryByRole("combobox")).toBeNull();
  expect(folded().textContent).toBe("Filters and order, 2 set");
});

test.each([
  ["that is there is asked for from the start", "2", "2"],
  ["that is gone filters nothing", "77", undefined],
])("a profile %s", async (_, at, wanted) => {
  const asked: unknown[] = [];
  const late = later();
  open(
    ({ query }) => {
      asked.push(query.profile);
      return listed(THREE);
    },
    { "GET /profiles": () => late.answer },
    `?profile=${at}`,
  );
  await act(() => new Promise((resolve) => setTimeout(resolve, 50)));
  late.give(page(profile(1, ["en"]), profile(2, ["sv"])));
  await screen.findByRole("grid");
  expect(asked).toEqual([wanted]);
});

test("when the profiles cannot be loaded nothing is shown as if it were of the asked one", async () => {
  const asked: unknown[] = [];
  let fails = true;
  open(
    ({ query }) => {
      asked.push(query.profile);
      return listed(THREE);
    },
    {
      "GET /profiles": () =>
        fails
          ? refusal(500, "broken", "Profiles are not there now.")
          : page(profile(1, ["en"]), profile(2, ["sv"])),
    },
    "?profile=2",
  );
  const failure = await screen.findByRole("alert");
  expect(failure.textContent).toContain("Profiles are not there now.");
  expect(asked).toEqual([]);
  fails = false;
  fireEvent.click(within(failure).getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(asked).toEqual(["2"]));
  await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
});

const KIDS = profile(2, ["sv"], { name: "Kids", movies: 0 });
const asEnglish = { ...none, language: "en", required: true };
const impact = (more: object = {}): [number, unknown] => [
  200,
  {
    ...{ titles: 2, videos: 2, titles_changed: 2, videos_changed: 2, picks: 2, seen: "shown" },
    now: [{ ...asEnglish, missing: 7 }],
    after: [{ ...asEnglish, language: "sv", missing: 1234 }],
    ...more,
  },
];
/** The first three of 140 movies. */
const many = () =>
  listed(THREE, {
    total: 140,
    kinds: { movie: { titles: 140, videos: 140 }, series: { titles: 4, videos: 9 } },
  });
async function select(titles: Parameters<typeof open>[0] = () => listed(THREE), more: Answers = {}, at = "") {
  const sent: { path: string; body: Record<string, unknown> }[] = [];
  const kept = (path: string, answer: Answers[string] | undefined, first: [number, unknown]) => ({
    [`POST ${path}`]: (asked: Asked) => {
      sent.push({ path, body: asked.body });
      return answer?.(asked) ?? first;
    },
  });
  open(
    titles,
    {
      "GET /profiles": () => page(profile(1, ["en", "sv"]), KIDS),
      ...more,
      ...kept("/titles/profile/preview", more["POST /titles/profile/preview"], impact()),
      ...kept("/titles/profile", more["POST /titles/profile"], [204, null]),
    },
    at,
  );
  await screen.findByRole("row", { name: /Alien/ });
  return sent;
}
const box = (name: string) => screen.getByRole<HTMLInputElement>("checkbox", { name });
const ticked = () =>
  screen
    .getAllByRole<HTMLInputElement>("checkbox")
    .filter((each) => each.checked)
    .map((each) => each.getAttribute("aria-label") ?? "all");
const bar = () => screen.queryByRole("region", { name: "Selected titles" });
const number = () => {
  const shown = bar();
  return shown?.querySelector("p")?.textContent ?? null;
};
const row = (name: RegExp) => screen.getByRole("row", { name });
const press = (key: string, more = {}) =>
  fireEvent.keyDown(document.activeElement as HTMLElement, { key, ...more });
const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));

test("with one profile, titles are selected to get what they lack", async () => {
  const bodies: unknown[] = [];
  const keep =
    (answer: [number, unknown]) =>
    ({ body }: Asked): [number, unknown] => {
      bodies.push(body);
      return answer;
    };
  open(() => listed(THREE), {
    "GET /providers": () => page(signedIn()),
    "GET /providers/opensubtitlescom/allowance": () => [200, { left: 20, limit: 20, resets_at: null }],
    "POST /batches/preview": keep(gaps({ languages: [{ language: "en", missing: 3, required: true }] })),
    "POST /batches": keep([202, batch({ season: null }, { waiting: 3 })]),
  });
  await screen.findByRole("grid");
  fireEvent.click(box("Alien"));
  fireEvent.click(box("Brazil"));
  expect(screen.queryByRole("combobox", { name: "Profile to set" })).toBeNull();
  click("Get missing subtitles");
  const dialog = within(await screen.findByRole("dialog", { name: "Get missing subtitles of 2 titles?" }));
  await dialog.findByText(/about 3 downloads/);
  fireEvent.click(dialog.getByRole("button", { name: /^Get subtitles/ }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(bodies).toEqual([
    { titles: [1, 2], season: null },
    { titles: [1, 2], season: null, languages: ["en"], most: 3 },
  ]);
  expect(ticked()).toEqual([]);
  expect(screen.getByText(/looking for 3 missing subtitles/).getAttribute("role")).toBe("status");
  expect(screen.getByRole("link", { name: "See how far it is" }).getAttribute("href")).toBe(
    "/activity?tab=downloads&batch=7",
  );
});

test("a box ticks, and the rest of its row chooses the title as ever", async () => {
  await select();
  expect(screen.queryByRole("button", { name: "Select" })).toBeNull();
  expect(bar()).toBeNull();
  fireEvent.click(box("Brazil"));
  fireEvent.click(box("Casablanca").closest("td") as HTMLElement);
  expect(ticked()).toEqual(["Brazil", "Casablanca"]);
  expect(chosen().map((each) => each.textContent)).toEqual([expect.stringContaining("Alien")]);
  expect(number()).toBe("2 selected");
  fireEvent.click(row(/Brazil/));
  expect(chosen().map((each) => each.textContent)).toEqual([expect.stringContaining("Brazil")]);
  expect(ticked()).toEqual(["Brazil", "Casablanca"]);
  fireEvent.click(box("Brazil"));
  expect(number()).toBe("1 selected");
  fireEvent.click(box("Casablanca"));
  expect(bar()).toBeNull();
  expect(address.path).toBe("/library");
  fireEvent.click(within(row(/Brazil/)).getByRole("link"));
  expect(address.path).toBe("/library/2");
});

test("on a phone only the box ticks, too, and the head says what its box is for", async () => {
  device.dark = true;
  await select();
  fireEvent.click(box("Brazil").closest("td") as HTMLElement);
  expect(ticked()).toEqual(["Brazil"]);
  expect(address.all).toBe("/library");
  fireEvent.click(screen.getByText("Select all"));
  expect(number()).toBe("3 selected");
  fireEvent.click(screen.getByText("Select all"));
  expect(bar()).toBeNull();
  fireEvent.click(screen.getAllByRole("img", { name: "Swedish: missing" })[1] as HTMLElement);
  expect(address.path).toBe("/library/2");
});

test("a range is ticked with Shift, a row with Space, and Enter opens it", async () => {
  await select(() => listed([...THREE, title(4, "Dune"), title(5, "Eraserhead")]));
  fireEvent.click(box("Brazil"));
  fireEvent.click(box("Dune"), { shiftKey: true });
  expect(ticked()).toEqual(["Brazil", "Casablanca", "Dune"]);
  click("Clear");
  fireEvent.click(box("Eraserhead"), { shiftKey: true });
  expect(ticked()).toEqual(["Eraserhead"]);
  click("Clear");
  row(/Alien/).focus();
  press(" ");
  expect(ticked()).toEqual(["Alien"]);
  press("ArrowDown");
  press("ArrowDown");
  expect(ticked()).toEqual(["Alien"]);
  press("ArrowDown", { shiftKey: true });
  expect(ticked()).toEqual(["Alien", "Casablanca", "Dune"]);
  expect(document.activeElement).toBe(row(/Dune/));
  press(" ");
  expect(ticked()).toEqual(["Alien", "Casablanca"]);
  press("Home", { shiftKey: true });
  expect(ticked()).toEqual(["Alien", "Brazil", "Casablanca", "Dune"]);
  press("Enter");
  expect(address.path).toBe("/library/1");
});

test("ticks stay when something else is searched", async () => {
  await select((asked) => (asked.query.q ? listed([title(1, "Alien"), title(9, "Aliens")]) : many()));
  fireEvent.click(box("Alien"));
  fireEvent.click(box("Brazil"));
  await search("alien");
  await screen.findByRole("row", { name: /Aliens/ });
  expect(ticked()).toEqual(["Alien"]);
  expect(number()).toBe("2 selected");
});

test("the box in the head ticks all that match, and single ones are left out", async () => {
  const sent = await select(many, {}, "?show=missing&lang=sv&sort=year");
  fireEvent.click(box("Alien"));
  expect(box("Select all").indeterminate).toBe(true);
  fireEvent.click(box("Select all"));
  expect(number()).toBe("140 selected");
  expect(box("Select all").checked).toBe(true);
  expect(screen.queryByRole("button", { name: /^Select all/ })).toBeNull();
  fireEvent.click(box("Brazil"));
  expect(number()).toBe("139 selected");
  expect(box("Select all").indeterminate).toBe(true);
  click("Set profile");
  await screen.findByRole("dialog");
  const titles = { kind: "movie", show: "missing", lang: "sv", without: [2] };
  await waitFor(() => expect(sent[0]?.body).toEqual({ titles, profile_id: null }));
});

test("the box in the head unticks all that match", async () => {
  await select(many);
  fireEvent.click(box("Select all"));
  fireEvent.click(box("Brazil"));
  fireEvent.click(box("Select all"));
  expect(number()).toBe("140 selected");
  fireEvent.click(box("Select all"));
  expect(number()).toBeNull();
  expect(ticked()).toEqual([]);
});

test("when each title is unticked by hand, none that comes later is ticked", async () => {
  let items = THREE;
  await select(() => listed(items));
  fireEvent.click(box("Select all"));
  for (const { name } of THREE) fireEvent.click(box(name));
  expect(bar()).toBeNull();
  items = [...THREE, title(4, "Dune")];
  await again();
  expect(await screen.findByRole("row", { name: /Dune/ })).toBeTruthy();
  expect(ticked()).toEqual([]);
});

test("a range with Shift reaches a title that is not loaded any more", async () => {
  let items = THREE;
  const asked: unknown[] = [];
  let answers = true;
  await select(() => listed(items, { total: 5 }), {
    "GET /titles/between": ({ query }) => {
      asked.push(query);
      return answers ? page(1, 2, 3, 4) : refusal(500, "broken", "SubMon is not there now.");
    },
  });
  fireEvent.click(box("Alien"));
  items = [title(4, "Dune"), title(5, "Eraserhead")];
  await again();
  fireEvent.click(await screen.findByRole("checkbox", { name: "Dune" }), { shiftKey: true });
  await waitFor(() => expect(number()).toBe("4 selected"));
  expect(asked).toEqual([{ kind: "movie", show: "all", sort: "name", first: "1", last: "4" }]);
  answers = false;
  items = THREE;
  await again();
  fireEvent.click(await screen.findByRole("checkbox", { name: "Casablanca" }), { shiftKey: true });
  expect(await screen.findByText("SubMon is not there now.")).toBeTruthy();
});

test.each([
  ["a filter", () => fireEvent.change(screen.getByLabelText("Subtitles"), { target: { value: "missing" } })],
  ["the kind", () => fireEvent.click(screen.getByRole("link", { name: /^Series/ }))],
])("all that match ends with another value of %s, and that is said", async (_, change) => {
  await select(many);
  fireEvent.click(box("Alien"));
  fireEvent.click(box("Select all"));
  expect(number()).toBe("140 selected");
  change();
  await waitFor(() => expect(number()).toBe("1 selected"));
  expect(screen.getByText(/With other filters they no longer are/).getAttribute("role")).toBe("status");
});

test("what was ticked elsewhere is not dropped without a word", async () => {
  await select((asked) => (asked.query.q ? listed([title(9, "Zelig")]) : many()));
  await search("zelig");
  fireEvent.click(await screen.findByRole("checkbox", { name: "Zelig" }));
  await search("");
  await screen.findByRole("row", { name: /Brazil/ });
  fireEvent.click(box("Select all"));
  expect(number()).toBe("140 selectedWithout 1 from other filters");
  fireEvent.click(box("Select all"));
  expect(number()).toBe("1 selected");
});

test("how many are selected is told by a status that is there before", async () => {
  await select();
  const [status] = screen
    .getAllByRole("status")
    .filter((each) => each.textContent === "" && each.className === "hidden");
  fireEvent.click(box("Alien"));
  expect(status?.textContent).toBe("1 selected");
  expect(status?.isConnected).toBe(true);
});

test("the row that was ticked last is kept in sight, whatever has the focus", async () => {
  await select();
  const shown: string[] = [];
  vi.spyOn(Element.prototype, "scrollIntoView").mockImplementation(function show(this: Element) {
    shown.push(this.textContent ?? "");
  });
  fireEvent.click(box("Brazil"));
  expect(shown).toEqual([expect.stringContaining("Brazil")]);
});

test("the dialog tells what would change, and that is what is set", async () => {
  let evaluations = 0;
  const lists: string[] = [];
  const sent = await select(
    () => {
      lists.push(evaluations ? "early" : "done");
      return listed(THREE);
    },
    {
      "GET /progress": () => [200, { ...idle, evaluations }],
      "POST /titles/profile": () => {
        evaluations = 2;
        return [204, null];
      },
    },
  );
  fireEvent.click(box("Alien"));
  fireEvent.click(box("Brazil"));
  const choice = screen.getByRole("combobox", { name: "Profile to set" });
  expect(
    within(choice)
      .getAllByRole("option")
      .map((each) => each.textContent),
  ).toEqual(["As set for its folder", "Profile 1", "Kids"]);
  fireEvent.change(choice, { target: { value: "2" } });
  click("Set profile");
  const dialog = within(await screen.findByRole("dialog", { name: /Set .Kids. for 2 titles\?/ }));
  expect(await dialog.findByText("2 titles get another profile.")).toBeTruthy();
  expect(dialog.getAllByRole("definition").map((each) => each.textContent)).toEqual([
    "1,234, new",
    "7, no longer wanted",
  ]);
  expect(sent).toEqual([{ path: "/titles/profile/preview", body: { titles: [1, 2], profile_id: 2 } }]);
  vi.useFakeTimers({ shouldAdvanceTime: true });
  fireEvent.click(dialog.getByRole("button", { name: "Set profile" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(sent.at(-1)).toEqual({
    path: "/titles/profile",
    body: { titles: [1, 2], profile_id: 2, seen: "shown" },
  });
  expect(ticked()).toEqual([]);
  expect(bar()).toBeNull();
  const said = screen.getByText(/^.Kids. is set for 2 titles\.$/);
  expect(said.getAttribute("role")).toBe("status");
  expect(document.activeElement).toBe(screen.getByRole("grid"));
  await waitFor(() => expect(lists.at(-1)).toBe("early"));
  evaluations = 0;
  await pass(4);
  expect(lists.at(-1)).toBe("done");
  fireEvent.click(box("Alien"));
  expect(number()).toBe("1 selected");
  expect(said.textContent).toBe("");
});

test("titles that changed meanwhile are told, and shown anew before anything is set", async () => {
  let titles = 2;
  const sent = await select(() => listed(THREE), {
    "POST /titles/profile/preview": () => impact({ titles, titles_changed: titles, seen: `${titles}` }),
    "POST /titles/profile": ({ body }) => {
      if (body.seen === "1") return [204, null];
      titles = 1;
      return refusal(409, "titles_changed", "These are other titles by now.");
    },
  });
  fireEvent.click(box("Alien"));
  fireEvent.click(box("Brazil"));
  click("Set profile");
  const dialog = within(await screen.findByRole("dialog", { name: "Let 2 titles follow their folders?" }));
  await dialog.findByText("2 titles get another profile.");
  fireEvent.click(dialog.getByRole("button", { name: "Set profile" }));
  expect((await dialog.findByRole("alert")).textContent).toContain("These are other titles by now.");
  expect(await dialog.findByText("1 title gets another profile.")).toBeTruthy();
  expect(dialog.getByText("1 of them is no longer in the library.")).toBeTruthy();
  expect(ticked()).toEqual(["Alien", "Brazil"]);
  expect(sent.map(({ path }) => path.split("/").at(-1))).toEqual(["preview", "profile", "preview"]);
  fireEvent.click(dialog.getByRole("button", { name: "Set profile" }));
  expect(await screen.findByText("1 title follows its folder now.")).toBeTruthy();
  expect(sent.at(-1)?.body.seen).toBe("1");
});

test("another refusal keeps the selection, too", async () => {
  await select(() => listed(THREE), {
    "POST /titles/profile": () => refusal(503, "busy", "SubMon is busy."),
  });
  fireEvent.click(box("Alien"));
  click("Set profile");
  const dialog = within(await screen.findByRole("dialog"));
  await dialog.findByText("2 titles get another profile.");
  fireEvent.click(dialog.getByRole("button", { name: "Set profile" }));
  expect((await dialog.findByRole("alert")).textContent).toContain("SubMon is busy.");
  fireEvent.click(dialog.getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(ticked()).toEqual(["Alien"]);
});

test.each([
  [{ titles_changed: 0, picks: 0 }, "Nothing would change. They follow their folders already.", false],
  [
    { titles_changed: 0, picks: 2 },
    "They keep the profile that they have. They would follow their folders from now on.",
    true,
  ],
])("when no title gets another profile, it says so: %o", async (counts, said, canSet) => {
  await select(() => listed(THREE), { "POST /titles/profile/preview": () => impact(counts) });
  fireEvent.click(box("Alien"));
  click("Set profile");
  const dialog = within(await screen.findByRole("dialog"));
  expect(await dialog.findByText(said)).toBeTruthy();
  expect(dialog.queryAllByRole("definition")).toEqual([]);
  expect(dialog.queryByRole("button", { name: "Set profile" }) !== null).toBe(canSet);
});

test("Escape leaves the selection alone", async () => {
  await select();
  fireEvent.click(box("Alien"));
  fireEvent.keyDown(screen.getByRole("combobox", { name: "Order" }), { key: "Escape" });
  row(/Alien/).focus();
  press("Escape");
  expect(ticked()).toEqual(["Alien"]);
});

const setIt = () => {
  const dialog = within(screen.getByRole("dialog"));
  fireEvent.click(dialog.getByRole("button", { name: "Set profile" }));
  return dialog;
};

test.each([false, true])(
  "fewer that match the filters are not said to be gone, after a 409: %s",
  async (isLate) => {
    let titles = isLate ? 140 : 137;
    await select(many, {
      "POST /titles/profile/preview": () => impact({ titles, titles_changed: titles, seen: `${titles}` }),
      "POST /titles/profile": () => {
        titles = 137;
        return refusal(409, "titles_changed", "These are other titles by now.");
      },
    });
    fireEvent.click(box("Select all"));
    click("Set profile");
    if (isLate) {
      await screen.findByText("140 titles get another profile.");
      setIt();
    }
    expect(await screen.findByText("137 titles get another profile.")).toBeTruthy();
    expect(screen.getByRole("dialog", { name: "Let 137 titles follow their folders?" })).toBeTruthy();
    expect(screen.queryByText(/no longer in the library/)).toBeNull();
  },
);

test.each([
  ["filters that find", true, "Nothing matches these filters now."],
  ["ticks that have", false, "None of these titles is in the library now."],
])("%s nothing any more say so", async (_, isAll, said) => {
  await select(many, {
    "POST /titles/profile/preview": () => impact({ titles: 0, titles_changed: 0, picks: 0 }),
  });
  fireEvent.click(box(isAll ? "Select all" : "Alien"));
  click("Set profile");
  expect(await screen.findByText(said)).toBeTruthy();
  expect(document.activeElement?.textContent).toBe("Cancel");
});

test("while the numbers are asked for again, the focus stays and Escape keeps the selection", async () => {
  const again = later();
  let asked = 0;
  const sent = await select(() => listed(THREE), {
    "POST /titles/profile/preview": () => {
      asked += 1;
      return asked === 1 ? impact() : again.answer;
    },
  });
  fireEvent.click(box("Alien"));
  click("Set profile");
  await screen.findByText("2 titles get another profile.");
  const button = within(screen.getByRole("dialog")).getByRole<HTMLButtonElement>("button", {
    name: "Set profile",
  });
  button.focus();
  act(() => forget({ queryKey: ["pick preview"] }));
  await waitFor(() => expect(asked).toBe(2));
  expect(button.disabled).toBe(false);
  expect(button.getAttribute("aria-disabled")).toBe("true");
  expect(document.activeElement).toBe(button);
  setIt();
  button.blur();
  expect(document.activeElement).toBe(document.body);
  press("Escape");
  expect(ticked()).toEqual(["Alien"]);
  await act(async () => again.give(impact()));
  await waitFor(() => expect(button.getAttribute("aria-disabled")).toBeNull());
  expect(sent.filter(({ path }) => path === "/titles/profile")).toEqual([]);
});

const wanted = (required: boolean, missing: number, language = "en") => ({
  ...{ ...none, language, required, missing },
});
test.each([
  ["to optional", [wanted(true, 7)], [wanted(false, 9)], "7 becomes 9, now optional"],
  ["to required", [wanted(false, 7)], [wanted(true, 7)], "7, now required"],
  ["from both", [wanted(true, 7), wanted(false, 2)], [wanted(true, 9)], "9, now required for all"],
  ["to both", [wanted(true, 9)], [wanted(true, 7), wanted(false, 2)], "9, optional for some"],
  ["as before", [wanted(false, 7)], [wanted(false, 1)], "7 becomes 1, optional"],
  ["to nothing", [wanted(true, 7), wanted(false, 2)], [], "9, no longer wanted"],
])("a language that goes %s has one row", async (_, now, after, said) => {
  await select(() => listed(THREE), { "POST /titles/profile/preview": () => impact({ now, after }) });
  fireEvent.click(box("Alien"));
  click("Set profile");
  await screen.findByText("2 titles get another profile.");
  const dialog = within(screen.getByRole("dialog"));
  expect(dialog.getAllByRole("definition").map((each) => each.textContent)).toEqual([said]);
});

test.each([
  ["the table", THREE],
  ["the reason", []],
])("after Clear %s has the focus", async (_, left) => {
  let items = THREE;
  await select(() => listed(items));
  fireEvent.click(box("Alien"));
  items = left;
  await again();
  const clear = screen.getByRole("button", { name: "Clear" });
  clear.focus();
  fireEvent.click(clear);
  expect(bar()).toBeNull();
  expect(document.activeElement).toBe(document.querySelector(items.length ? "table" : ".reason"));
});

test("the reason gets the focus when nothing is left to list after setting", async () => {
  let isSet = false;
  await select(() => listed(isSet ? [] : THREE), {
    "POST /titles/profile": () => {
      isSet = true;
      return [204, null];
    },
  });
  fireEvent.click(box("Alien"));
  click("Set profile");
  await screen.findByText("2 titles get another profile.");
  setIt();
  await waitFor(() => expect(screen.queryByRole("grid")).toBeNull());
  expect(document.activeElement?.className).toBe("reason");
  expect(screen.getByText("2 titles follow their folders now.")).toBeTruthy();
});

test("the dialog stays when the last title that matches goes meanwhile", async () => {
  let total = 140;
  await select(() => (total ? many() : listed([])));
  fireEvent.click(box("Select all"));
  click("Set profile");
  await screen.findByText("2 titles get another profile.");
  total = 0;
  act(() => forget({ queryKey: ["titles"] }));
  await waitFor(() => expect(screen.queryByRole("grid")).toBeNull());
  expect(screen.getByRole("dialog")).toBeTruthy();
});

/** A range from Alien to a title that comes after it was ticked, whose ids are still on their way. */
async function awaitedRange(more: Answers = {}) {
  const ids = later();
  let items = THREE;
  const sent = await select(
    (asked) => (asked.query.show === "missing" ? listed([title(7, "Gandhi")]) : listed(items, { total: 5 })),
    { ...more, "GET /titles/between": () => ids.answer },
  );
  fireEvent.click(box("Alien"));
  items = [title(4, "Dune"), title(5, "Eraserhead")];
  await again();
  fireEvent.click(await screen.findByRole("checkbox", { name: "Dune" }), { shiftKey: true });
  return { sent, arrive: () => act(async () => ids.give(page(1, 2, 3, 4))) };
}

test("a range that comes after Clear ticks nothing", async () => {
  const { arrive } = await awaitedRange();
  click("Clear");
  await arrive();
  expect(ticked()).toEqual([]);
  expect(bar()).toBeNull();
});

test("a range that comes after a profile was set ticks nothing", async () => {
  const { arrive } = await awaitedRange();
  click("Set profile");
  await screen.findByText("2 titles get another profile.");
  setIt();
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  await arrive();
  expect(bar()).toBeNull();
});

test("a range that comes after another filter was set ticks nothing", async () => {
  const { arrive } = await awaitedRange();
  fireEvent.change(screen.getByLabelText("Subtitles"), { target: { value: "missing" } });
  await screen.findByRole("row", { name: /Gandhi/ });
  await arrive();
  expect(number()).toBe("1 selected");
});

test("while the list from before is still shown, its boxes are about that list", async () => {
  const slow = later();
  const sent = await select((asked) =>
    asked.query.show === "missing" ? (slow.answer as Promise<never>) : many(),
  );
  fireEvent.change(screen.getByLabelText("Subtitles"), { target: { value: "missing" } });
  await waitFor(() => expect(address.query).toContain("show=missing"));
  fireEvent.click(box("Select all"));
  expect(number()).toBe("140 selected");
  click("Set profile");
  await waitFor(() => expect(sent[0]?.body.titles).toEqual({ kind: "movie", show: "all", without: [] }));
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel" }));
  await act(async () => slow.give(listed([title(7, "Gandhi")])));
  await screen.findByRole("row", { name: /Gandhi/ });
  expect(bar()).toBeNull();
  expect(screen.getByText(/With other filters they no longer are/)).toBeTruthy();
});

test("Shift and a click tick the title itself when the one before it is not in this list", async () => {
  await select((asked) => (asked.query.q ? listed([title(9, "Zelig")]) : many()), {
    "GET /titles/between": () => page(),
  });
  fireEvent.click(box("Alien"));
  await search("zelig");
  fireEvent.click(await screen.findByRole("checkbox", { name: "Zelig" }), { shiftKey: true });
  await waitFor(() => expect(number()).toBe("2 selected"));
  expect(box("Zelig").checked).toBe(true);
});

test("Shift and End tick to the end also when that is not loaded", async () => {
  const asked: unknown[] = [];
  await select(
    ({ query }) =>
      Number(query.skip) > 0
        ? listed([title(139, "Yojimbo"), title(140, "Zelig")], { total: 140, skip: 138 })
        : many(),
    {
      "GET /titles/between": ({ query }) => {
        asked.push([query.first, query.last]);
        return page(2, 3, 139, 140);
      },
    },
  );
  row(/Brazil/).focus();
  press("End", { shiftKey: true });
  await screen.findByRole("row", { name: /Zelig/ });
  await waitFor(() => expect(number()).toBe("4 selected"));
  expect(asked).toEqual([["2", "140"]]);
});

test("unticking all that match by hand leaves what was ticked with other filters", async () => {
  await select((asked) => (asked.query.q ? listed([title(9, "Zelig")]) : listed(THREE)));
  await search("zelig");
  fireEvent.click(await screen.findByRole("checkbox", { name: "Zelig" }));
  await search("");
  await screen.findByRole("row", { name: /Brazil/ });
  fireEvent.click(box("Select all"));
  for (const { name } of THREE) fireEvent.click(box(name));
  expect(ticked()).toEqual([]);
  expect(number()).toBe("1 selected");
});

test("a title that was left out and has gone does not count any more", async () => {
  let items = THREE;
  await select(() => listed(items));
  fireEvent.click(box("Select all"));
  fireEvent.click(box("Alien"));
  items = THREE.slice(1);
  await again();
  await waitFor(() => expect(screen.queryByRole("row", { name: /Alien/ })).toBeNull());
  expect(number()).toBe("2 selected");
  fireEvent.click(box("Brazil"));
  expect(ticked()).toEqual(["Casablanca"]);
  expect(number()).toBe("1 selected");
});

test.each([
  ["a part of the list", 6000, 5001, null, "Only 5,000 titles can be selected one by one."],
  ["the whole list", 5046, 5046, "5,046 selected", ""],
])("a range over %s that has more titles than can be sent one by one", async (_, total, size, says, why) => {
  let items = THREE;
  const sent = await select(() => listed(items, { total }), {
    "GET /titles/between": () => page(...Array.from({ length: size }, (_, n) => n + 1)),
  });
  fireEvent.click(box("Alien"));
  items = [title(5046, "Zelig")];
  await again();
  fireEvent.click(await screen.findByRole("checkbox", { name: "Zelig" }), { shiftKey: true });
  if (why) expect(await screen.findByText(new RegExp(why))).toBeTruthy();
  await waitFor(() => expect(number()).toBe(says ?? "1 selected"));
  click("Set profile");
  const titles = says ? { kind: "movie", show: "all", without: [] } : [1];
  await waitFor(() => expect(sent[0]?.body.titles).toEqual(titles));
});

test("Enter soon after the arrow keys opens the title, and the way back leads to its row", async () => {
  open(() => listed(THREE), { "GET /titles/3": () => refusal(404, "not_found", "Gone") });
  await screen.findByRole("grid");
  chosen()[0]?.focus();
  press("ArrowDown");
  press("ArrowDown");
  await waitFor(() => expect(chosen()[0]?.textContent).toContain("Casablanca"));
  press("Enter");
  await waitFor(() => expect(address.path).toBe("/library/3"));
  await act(() => new Promise((resolve) => setTimeout(resolve, 500)));
  expect(address.all).toBe("/library/3");
  await act(async () => address.back());
  expect(address.all).toBe("/library?selected=3");
});

const more = (name: string) => screen.getByRole("button", { name: new RegExp(`More for .*${name}`) });

test("the button of a row opens its menu, and neither opens, chooses nor ticks the row", async () => {
  const asked: string[] = [];
  open(() => listed(THREE), {
    "GET /titles/2": () => {
      asked.push("title");
      return later().answer;
    },
  });
  await screen.findByRole("grid");
  await waitFor(() => expect(chosen()[0]?.textContent).toContain("Alien"));
  expect(asked).toEqual([]);
  fireEvent.click(more("Brazil"));
  expect(screen.getByRole("dialog").textContent).toContain("Brazil");
  await waitFor(() => expect(asked).toEqual(["title"]));
  fireEvent.click(screen.getByRole("dialog"));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(chosen()[0]?.textContent).toContain("Alien");
  expect(address.path).toBe("/library");
  expect(screen.getByRole<HTMLInputElement>("checkbox", { name: "Brazil" }).checked).toBe(false);
});

test("the arrow keys go to the button of a row and on from there", async () => {
  open(() => listed(THREE));
  await screen.findByRole("grid");
  const row = (name: string) => screen.getByRole("row", { name: new RegExp(name) });
  const press = (key: string) => fireEvent.keyDown(document.activeElement as Element, { key });
  row("Alien").focus();
  press("ArrowRight");
  expect(document.activeElement).toBe(more("Alien"));
  press("ArrowLeft");
  expect(document.activeElement).toBe(row("Alien"));
  press("ArrowRight");
  press("ArrowDown");
  expect(document.activeElement).toBe(row("Brazil"));
  await waitFor(() => expect(chosen()[0]?.textContent).toContain("Brazil"));
  press("ArrowRight");
  press("Enter");
  expect(address.path).toBe("/library");
});

test("on a phone a tap on the button does not open the page of the title", async () => {
  device.dark = true;
  open(() => listed(THREE));
  await screen.findByRole("table", { name: "Movies" });
  fireEvent.click(more("Brazil"));
  expect(screen.getByRole("dialog").className).toContain("sheet");
  expect(address.path).toBe("/library");
});
