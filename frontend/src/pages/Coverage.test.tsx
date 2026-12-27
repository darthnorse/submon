import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Route, Routes } from "react-router";
import { afterEach, expect, test, vi } from "vitest";
import { type AtlasItem, queryClient } from "../api";
import { type Answers, address, idle, later, page, pass, refusal, serve, show } from "../test-api";
import { device } from "../test-setup";
import Coverage from "./Coverage";

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

const languages = [
  ["en", "English"],
  ["es", "Spanish"],
  ["sv", "Swedish"],
].map(([code, name]) => ({ code, name, variants: [], files: 1 }));
const root = (kind: string, more = {}) => ({
  id: kind === "movie" ? 1 : 2,
  name: kind === "movie" ? "Films" : "Shows",
  kind,
  health: "ok",
  last_complete_scan: "2026-12-26T04:00:00Z",
  ...more,
});
const rule = (language: string) => ({ language, choices: [language], required: true, unless_audio: false });
const family = { id: 1, name: "Family", movies: 3, series: 2, rules: ["es", "sv"].map(rule) };
const counts = { embedded: 1, external: 1, missing: 1, unknown: 0, not_needed: 0, percent: 66 };
const episode = (id: number, number: number, status: string, name = `Part ${number}`) => ({
  ...{ id, number, name, file_id: id + 100, status },
});
const harbour = {
  ...counts,
  type: "show",
  id: 7,
  name: "Harbour Lights",
  year: 2015,
  seasons: [
    { season: 0, episodes: [episode(1, 1, "unknown")] },
    { season: 1, episodes: [episode(2, 1, "embedded"), episode(3, 2, "missing"), episode(4, 3, "both")] },
    { season: 2, episodes: [episode(5, 1, "external", "")] },
  ],
  unnumbered: [{ id: null, number: null, name: null, file_id: 999, status: "not_needed" }],
} as unknown as AtlasItem;
const nineties = {
  ...{ ...counts, missing: 40, type: "decade", decade: 1990 },
  movies: [
    { id: 21, name: "Paper Boats", year: 1994, status: "missing" },
    { id: 22, name: "Salt", year: null, status: "embedded" },
  ],
} as unknown as AtlasItem;
const atlas = (language: string | null, ...items: AtlasItem[]) => ({
  ...{ items, total: items.length, page: 1, pages: 1, language },
});
const none = { unavailable: 0, unidentified: 0, unassigned: 0 };
const file = (id: number, reason: string) => ({
  ...{ id, state: "ok", missing_since: null, root_health: "ok", subtitles: [] },
  languages: [
    { language: "es", required: true, status: "missing", reason },
    { language: "sv", required: true, status: "external", reason: "present" },
  ],
});
const title = {
  ...{ id: 7, kind: "series", files: [file(103, "forced_only")], languages: [], unnumbered: [] },
  seasons: [
    {
      season: 1,
      episodes: [
        {
          ...{ id: 3, file_ids: [103] },
          languages: [
            { language: "es", required: true, status: "missing" },
            { language: "sv", required: true, status: "external" },
          ],
        },
      ],
    },
  ],
};

function open(more: Answers = {}, at = "") {
  const asked: Record<string, string>[] = [];
  serve({
    "GET /atlas": ({ query }) => {
      asked.push(query);
      return [200, query.kind === "movie" ? atlas("es", nineties) : atlas("es", harbour)];
    },
    "GET /overview": () => [200, { languages: [], left_out: none, attention: [] }],
    "GET /languages": () => page(...languages),
    "GET /profiles": () => page(family),
    "GET /roots": () => page(root("movie"), root("series")),
    "GET /progress": () => [200, idle],
    "GET /titles/7": () => [200, title],
    ...more,
  });
  show(
    <Routes>
      <Route path="/coverage" element={<Coverage />} />
      <Route path="*" element={null} />
    </Routes>,
    `/coverage${at}`,
  );
  return asked;
}
const square = (name: string | RegExp) => screen.findByRole("button", { name });
const plain = (text: string | null | undefined) => text?.replace(/[\u2068\u2069]/g, "");

test("each episode is a square with its place, name and status, the specials after the seasons", async () => {
  open();
  await square(/Part 2/);
  const named = [...document.querySelectorAll(".square")].map((each) => [
    plain(each.getAttribute("aria-label")),
    each.className.replace("square ", ""),
  ]);
  expect(named).toEqual([
    ["Season 1, episode 1: Part 1, embedded", "shape-embedded"],
    ["Season 1, episode 2: Part 2, missing", "shape-missing"],
    ["Season 1, episode 3: Part 3, embedded and external", "shape-both"],
    ["Season 2, episode 1, external", "shape-external"],
    ["Specials, episode 1: Part 1, unknown", "shape-unknown"],
    ["Not a known episode, not needed", "shape-not_needed"],
  ]);
  expect(screen.getByRole("link", { name: "Harbour Lights" }).getAttribute("href")).toBe("/library/7");
  expect(screen.getByText("66%")).toBeTruthy();
  expect(screen.getByText("1 missing")).toBeTruthy();
});

test("arrows move through all seasons, with one stop for the tab key", async () => {
  open();
  const first = await square(/Season 1, episode 1/);
  const stops = () => document.querySelectorAll(".square[tabindex='0']");
  expect([...stops()]).toEqual([first]);
  first.focus();
  const press = (key: string) => fireEvent.keyDown(document.activeElement as Element, { key });
  for (let step = 0; step < 3; step += 1) press("ArrowRight");
  expect(document.activeElement?.ariaLabel ?? document.activeElement?.getAttribute("aria-label")).toBe(
    "Season 2, episode 1, external",
  );
  expect([...stops()]).toEqual([document.activeElement]);
  press("End");
  expect(document.activeElement?.getAttribute("aria-label")).toBe("Not a known episode, not needed");
  press("ArrowRight");
  press("Home");
  expect(document.activeElement).toBe(first);
});

test("a square tells its reason and the other languages, and leads to its episode", async () => {
  const late = later();
  open({ "GET /titles/7": () => late.answer });
  const second = await square(/Season 1, episode 2/);
  second.focus();
  fireEvent.click(second);
  const popover = within(await screen.findByRole("dialog"));
  // Before the rest has come.
  expect(popover.getByText("Missing")).toBeTruthy();
  const link = popover.getByRole("link", { name: "Open the episode" });
  expect(link.getAttribute("href")).toBe("/library/7?open=1&episodes=3#3");
  expect(document.activeElement).toBe(link);
  await act(async () => late.give([200, title]));
  expect(
    await popover.findByText("There is only a forced one, which does not cover the whole video."),
  ).toBeTruthy();
  expect(popover.getAllByRole("term").map((each) => each.textContent)).toEqual(["Spanish", "Swedish"]);
  expect(popover.getByText("External")).toBeTruthy();
  fireEvent.keyDown(link, { key: "Escape" });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.activeElement).toBe(second);
});

test("only one square is open, and a click elsewhere closes it", async () => {
  open();
  const [one, two] = [await square(/Season 1, episode 1/), await square(/Season 1, episode 2/)];
  fireEvent.click(one);
  fireEvent.pointerDown(two);
  fireEvent.click(two);
  expect(screen.getAllByRole("dialog").map((each) => plain(each.getAttribute("aria-label")))).toEqual([
    "Season 1, episode 2: Part 2",
  ]);
  fireEvent.click(two);
  expect(screen.queryByRole("dialog")).toBeNull();
  fireEvent.click(two);
  fireEvent.pointerDown(document.body);
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("when the rest of a square cannot be loaded, that is said and what is known stays", async () => {
  open({ "GET /titles/7": () => refusal(400, "invalid", "It cannot be read.") });
  fireEvent.click(await square(/Season 1, episode 2/));
  const popover = within(await screen.findByRole("dialog"));
  expect((await popover.findByRole("alert")).textContent).toContain("It cannot be read.");
  expect(popover.getByText("Missing")).toBeTruthy();
});

test("the movies stand by decade, with how many of them are shown", async () => {
  const asked = open({}, "?kind=movie&gaps=1");
  expect(await screen.findByRole("heading", { name: "1990s" })).toBeTruthy();
  expect(asked).toEqual([{ kind: "movie", page: "1", gaps: "true" }]);
  expect(screen.getByText("2 of 42 movies")).toBeTruthy();
  const labels = [...document.querySelectorAll(".square")].map((each) =>
    plain(each.getAttribute("aria-label")),
  );
  expect(labels).toEqual(["Paper Boats (1994), missing", "Salt, embedded"]);
});

test("the filters are in the address, and what makes no sense in it is not asked for", async () => {
  const asked = open({}, "?kind=robots&lang=%3Cb%3E&profile=-1&page=x&gaps=2");
  await square(/Part 2/);
  expect(asked).toEqual([{ kind: "series", page: "1" }]);
  fireEvent.change(screen.getByLabelText("Language"), { target: { value: "sv" } });
  await waitFor(() => expect(asked.at(-1)).toEqual({ kind: "series", page: "1", lang: "sv" }));
  fireEvent.change(screen.getByLabelText("Show"), { target: { value: "1" } });
  await waitFor(() => expect(address.all).toMatch(/lang=sv.*&gaps=1$/));
  expect(screen.getByRole("link", { name: "Movies" }).getAttribute("href")).toContain("kind=movie&lang=sv");
});

test("the language is the one of the answer when none was asked for", async () => {
  open();
  const select = (await screen.findByLabelText("Language")) as HTMLSelectElement;
  await waitFor(() => expect(select.value).toBe("es"));
  expect([...select.options].map(({ text }) => text)).toEqual(["Spanish", "Swedish"]);
});

test.each<[string, Answers, string, string]>([
  [
    "no folder",
    { "GET /roots": () => page(), "GET /atlas": () => [200, atlas("es")] },
    "",
    "No library was added yet.",
  ],
  ["no wanted language", { "GET /atlas": () => [200, atlas(null)] }, "", "No languages are wanted yet."],
  ["no show", { "GET /atlas": () => [200, atlas("es")] }, "", "No series here."],
  ["no gap", { "GET /atlas": () => [200, atlas("es")] }, "?gaps=1", "Nothing is missing."],
  [
    "no gap so far",
    { "GET /atlas": () => [200, atlas("es")], "GET /progress": () => [200, { ...idle, probes: 9 }] },
    "?gaps=1",
    "Nothing is known to be missing yet.",
  ],
  [
    "no gap where the folder is there",
    {
      "GET /atlas": () => [200, atlas("es")],
      "GET /roots": () => page(root("series", { health: "unavailable" })),
    },
    "?gaps=1",
    "Nothing is known to be missing yet.",
  ],
])("with %s it says so", async (_, answers, at, said) => {
  open(answers, at);
  expect(await screen.findByText(said)).toBeTruthy();
});

test("what has no square is said", async () => {
  open({
    "GET /overview": () => [200, { languages: [], left_out: { ...none, unidentified: 4 }, attention: [] }],
    "GET /roots": () => page(root("series", { health: "unavailable" })),
  });
  expect(await screen.findByText(/^Not counted: 4 videos that the media server has not named/)).toBeTruthy();
  expect(screen.getByRole("link", { name: "Its settings" }).getAttribute("href")).toBe(
    "/settings/libraries/2",
  );
});

test("for a finger a season opens as a list, whose rows open", async () => {
  device.isTouched = true;
  open();
  const season = await square(/season 1, 1 of 3 missing/);
  expect(document.querySelectorAll(".square")).toHaveLength(0);
  fireEvent.click(season);
  const sheet = within(await screen.findByRole("dialog"));
  expect(plain(sheet.getByRole("heading").textContent)).toBe("Harbour Lights, season 1");
  const row = sheet.getByRole("button", { name: /^2 Part 2 Missing/ });
  expect(row.textContent).toContain("Missing");
  fireEvent.click(row);
  expect(await sheet.findByText(/There is only a forced one/)).toBeTruthy();
  expect(sheet.getByRole("link", { name: "Open the episode" })).toBeTruthy();
  fireEvent.click(sheet.getByRole("button", { name: "Close" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
});

/** The places of the squares on the page, by the id of the episode. */
function layOut(places: Record<string, [left: number, top: number]>) {
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    const [left, top] = places[(this as HTMLElement).dataset.key ?? ""] ?? [0, 0];
    return new DOMRect(left, top, 20, 20);
  });
}

test("arrows go up and down to the nearest square of the next row", async () => {
  open();
  const first = await square(/Season 1, episode 1/);
  layOut({ 2: [0, 0], 3: [24, 0], 4: [48, 0], 5: [0, 50], 1: [60, 50], v999: [30, 100] });
  const press = (key: string) => {
    fireEvent.keyDown(document.activeElement as Element, { key });
    return document.activeElement?.getAttribute("aria-label");
  };
  first.focus();
  press("ArrowRight");
  press("ArrowRight");
  expect(press("ArrowDown")).toMatch(/^Specials, episode 1/);
  expect(press("ArrowDown")).toMatch(/^Not a known episode/);
  expect(press("ArrowDown")).toMatch(/^Not a known episode/);
  expect(press("ArrowUp")).toMatch(/^Season 2, episode 1/);
  expect(press("ArrowUp")).toMatch(/^Season 1, episode 1/);
});

test("when the square with the tab stop goes, the first one has it", async () => {
  let now = harbour;
  open({ "GET /atlas": () => [200, atlas("es", now)] });
  (await square(/Season 2, episode 1/)).focus();
  const { seasons, ...rest } = harbour as unknown as { seasons: unknown[] };
  now = { ...rest, seasons: seasons.slice(0, 2) } as unknown as AtlasItem;
  await act(() => queryClient.refetchQueries({ queryKey: ["atlas"] }));
  await waitFor(() => expect(screen.queryByRole("button", { name: /Season 2, episode 1/ })).toBeNull());
  const stops = [...document.querySelectorAll(".square[tabindex='0']")];
  expect(stops.map((each) => plain(each.getAttribute("aria-label")))).toEqual([
    "Season 1, episode 1: Part 1, embedded",
  ]);
});

test("an open square closes when the focus goes elsewhere", async () => {
  open();
  fireEvent.click(await square(/Season 1, episode 2/));
  await screen.findByRole("dialog");
  act(() => screen.getByRole("link", { name: "Harbour Lights" }).focus());
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("a square that knows more than the page of its title keeps what it says", async () => {
  const other = structuredClone(title);
  const [first] = other.seasons[0]?.episodes[0]?.languages ?? [];
  if (first) first.status = "embedded";
  open({ "GET /titles/7": () => [200, other] });
  fireEvent.click(await square(/Season 1, episode 2/));
  const popover = within(await screen.findByRole("dialog"));
  await popover.findByText("Swedish");
  const [spanish] = popover.getAllByRole("definition");
  expect(spanish?.textContent).toBe("Missing");
});

test("a video that is no known episode tells of itself, not of the one beside it", async () => {
  const lost = (id: number, status: string) => ({
    file_ids: [id],
    languages: [
      { language: "es", required: true, status: "not_needed" },
      { language: "sv", required: true, status },
    ],
  });
  open({
    "GET /titles/7": () => [200, { ...title, unnumbered: [lost(998, "missing"), lost(999, "embedded")] }],
  });
  fireEvent.click(await square(/Not a known episode/));
  const popover = within(await screen.findByRole("dialog"));
  await popover.findByText("Swedish");
  expect(popover.getAllByRole("definition").map(({ textContent }) => textContent)).toEqual([
    "Not needed",
    "Embedded",
  ]);
});

test("a show is drawn when it comes near the window", async () => {
  const near = new Map<Element, () => void>();
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      tell: (seen: { isIntersecting: boolean }[]) => void;
      constructor(tell: (seen: { isIntersecting: boolean }[]) => void) {
        this.tell = tell;
      }
      observe(element: Element) {
        this.tell([{ isIntersecting: false }]);
        near.set(element, () => this.tell([{ isIntersecting: true }]));
      }
      disconnect() {}
    },
  );
  const shows = [1, 2, 3, 4, 5].map((id) => ({ ...harbour, id, name: `Show ${id}` }) as AtlasItem);
  open({ "GET /atlas": () => [200, atlas("es", ...shows)] });
  await screen.findByRole("link", { name: "Show 5" });
  const drawn = () =>
    [...document.querySelectorAll(".band")].map((band) => band.querySelectorAll(".square").length);
  expect(drawn()).toEqual([6, 6, 6, 0, 0]);
  const last = [...near.keys()].find((each) => each.closest(".band")?.textContent?.includes("Show 5"));
  act(() => near.get(last as Element)?.());
  expect(drawn()).toEqual([6, 6, 6, 0, 6]);
});

test("while files are read the map is loaded again now and then, and at once when that ends", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  let probes = 99;
  const count = () => {
    // It is asked for less often while nothing in it changes.
    probes = Math.max(0, probes - 1);
    return probes;
  };
  const asked = open({ "GET /progress": () => [200, { ...idle, probes: count() }] });
  await square(/Part 2/);
  await pass(8);
  expect(asked).toHaveLength(1);
  await pass(4);
  expect(asked).toHaveLength(2);
  probes = 0;
  await pass(3);
  expect(asked).toHaveLength(3);
  await pass(60);
  expect(asked).toHaveLength(3);
});

test("when another square is opened from the keyboard, the focus goes into what it opens", async () => {
  open();
  const [one, two] = [await square(/Season 1, episode 1/), await square(/Season 1, episode 2/)];
  fireEvent.click(one);
  fireEvent.click(two);
  const popover = await screen.findByRole("dialog");
  expect(plain(popover.getAttribute("aria-label"))).toBe("Season 1, episode 2: Part 2");
  expect(popover.contains(document.activeElement)).toBe(true);
  act(() => two.focus());
  fireEvent.click(one);
  const next = await screen.findByRole("dialog");
  expect(next.contains(document.activeElement)).toBe(true);
});

test("a movie tells its reason and the other languages", async () => {
  const movie = { ...title, id: 21, kind: "movie", files: [file(103, "forced_only")], seasons: [] };
  const languages = [
    { language: "es", required: true, status: "missing" },
    { language: "sv", required: true, status: "external" },
  ];
  open({ "GET /titles/21": () => [200, { ...movie, languages }] }, "?kind=movie");
  fireEvent.click(await square(/Paper Boats/));
  const popover = within(await screen.findByRole("dialog"));
  await popover.findByText("Swedish");
  expect(popover.getAllByRole("definition").map(({ textContent }) => textContent)).toEqual([
    expect.stringMatching(/^Missing.+/),
    "External",
  ]);
});

test("what is not in the numbers yet is asked for the kind that is shown", async () => {
  const kinds: unknown[] = [];
  open(
    {
      "GET /overview": ({ query }) => {
        kinds.push(query.kind);
        return [200, { languages: [], left_out: none, attention: [] }];
      },
    },
    "?kind=movie",
  );
  await square(/Paper Boats/);
  expect(kinds).toEqual(["movie"]);
});

test.each([
  ["that is there is asked for from the start", "2", "2"],
  ["that is gone filters nothing", "77", undefined],
])("a profile %s", async (_, at, wanted) => {
  const late = later();
  const asked = open({ "GET /profiles": () => late.answer }, `?profile=${at}`);
  await act(() => new Promise((resolve) => setTimeout(resolve, 50)));
  late.give(page(family, { ...family, id: 2, name: "Kids" }));
  await square(/Part 2/);
  expect(asked.map(({ profile }) => profile)).toEqual([wanted]);
});

test("when the profiles cannot be loaded nothing is shown as if it were of the asked one", async () => {
  const asked: unknown[] = [];
  let fails = true;
  open(
    {
      "GET /atlas": ({ query }) => {
        asked.push(query.profile);
        return [200, atlas("es", harbour)];
      },
      "GET /profiles": () =>
        fails ? refusal(500, "broken", "Profiles are not there now.") : page(family, { ...family, id: 2 }),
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
