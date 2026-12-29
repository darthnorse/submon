import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Route, Routes } from "react-router";
import { expect, test } from "vitest";
import {
  type Episode,
  type FileLanguage,
  queryClient,
  type Season,
  type SubtitleFile,
  type Title,
  type VideoFile,
} from "../api";
import TitlePage from "../pages/Title";
import { type Answers, address, gaps, idle, page, serve, show, signedIn } from "../test-api";
import { device } from "../test-setup";

type Status = FileLanguage["status"];
const NAMES: Record<string, string> = { en: "English", sv: "Swedish", da: "Danish", fr: "French" };
const WANTED = ["en", "sv", "da"];
const languages = Object.entries(NAMES).map(([code, name]) => ({ code, name, variants: [], files: 1 }));
const profile = (id: number, codes: string[]) => ({
  id,
  name: `Profile ${id}`,
  version: 2,
  is_default: id === 1,
  rules: codes.map((language) => ({ language, choices: [language], required: true, unless_audio: false })),
  movies: 0,
  series: 1,
});

const file = (id: number, statuses: Status[], values: Partial<VideoFile> = {}): VideoFile => ({
  id,
  root_id: 2,
  root_name: "Series",
  root_path: "/media/tv",
  root_health: "ok",
  path: `Show/Episode ${id}.mkv`,
  size: 1000,
  modified: "2026-12-01T00:00:00Z",
  missing_since: null,
  duration: 2400,
  state: "ok",
  read_before: false,
  message: null,
  profile: { id: 1, name: "Profile 1" },
  profile_source: "default",
  languages: statuses.map((status, place) => ({
    language: WANTED[place] ?? "",
    required: true,
    status,
    reason: status === "missing" ? "none" : status === "unknown" ? "language_unknown" : "present",
    choice: null,
    tracks: [],
    subtitles: [],
    on_server: [],
  })),
  tracks: [],
  subtitles: [],
  on_server: [],
  ...values,
});
const episode = (number: number, files: VideoFile[], values: Partial<Episode> = {}): Episode => ({
  id: 100 + (files[0]?.id ?? 0) * 10 + number,
  number,
  name: `Part ${number}`,
  file_ids: files.map(({ id }) => id),
  audio: ["en"],
  languages: (files[0]?.languages ?? []).map(({ language, required, status }) => ({
    language,
    required,
    status,
  })),
  other_languages: [],
  ...values,
});
function season(number: number, episodes: Episode[]): Season {
  const counts = WANTED.map((language) => {
    const its = episodes.flatMap((each) => each.languages.filter((one) => one.language === language));
    const of = (status: Status) => its.filter((each) => each.status === status).length;
    return {
      language,
      required: true,
      status: null,
      embedded: of("embedded") + of("both"),
      external: of("external"),
      missing: of("missing"),
      unknown: of("unknown"),
      not_needed: of("not_needed"),
      percent: null,
    };
  });
  return { season: number, episodes, languages: counts };
}
const FULL: Status[] = ["embedded", "external", "both"];
const full = (id: number) => file(id, FULL);
const lacking = file(31, ["embedded", "missing", "missing"]);
const unclear = file(32, ["embedded", "unknown", "not_needed"]);
const third = [
  episode(1, [lacking]),
  episode(2, [unclear], { name: null, other_languages: ["fr"] }),
  episode(3, [full(33)]),
];

function shown(seasons: Season[], files: VideoFile[], values: Partial<Title> = {}): Title {
  return {
    id: 1,
    kind: "series",
    name: "Show",
    year: 2015,
    poster: null,
    videos: files.length,
    unread: 0,
    away: 0,
    file_count: files.length,
    duration: null,
    folders: ["/media/tv/Show"],
    audio: ["en"],
    profiles: [{ id: 1, name: "Profile 1" }],
    languages: [],
    summary: null,
    imdb_id: null,
    tmdb_id: null,
    tvdb_id: null,
    background: null,
    pick: { profile_id: null, differs: false },
    other_languages: [],
    files,
    seasons,
    unnumbered: [],
    unnumbered_languages: [],
    ...values,
  };
}
const other = episode(0, [full(40)], { id: null, number: null, name: null });
const SHOW = shown(
  [
    season(0, [episode(1, [full(1)])]),
    season(1, [episode(1, [full(11)])]),
    season(2, [episode(1, [file(21, ["missing", "external", "embedded"])])]),
    season(3, third),
  ],
  [full(1), full(11), file(21, ["missing", "external", "embedded"]), lacking, unclear, full(33), full(40)],
  { unnumbered: [other], unnumbered_languages: season(0, [other]).languages },
);

function open(title: Title, at = "", more: Answers = {}) {
  serve({
    "GET /titles/1": () => [200, title],
    "GET /titles/1/lanes": () => page(),
    "GET /languages": () => page(...languages),
    "GET /profiles": () => page(profile(1, WANTED)),
    "GET /progress": () => [200, idle],
    ...more,
  });
  show(
    <Routes>
      <Route path="/library/:id" element={<TitlePage />} />
    </Routes>,
    `/library/1${at}`,
  );
  return screen.findByRole("table", { name: "Episodes" });
}
const season_ = (name: string) => screen.getByRole("button", { name });
const heading = (name: string) => season_(name).closest("tr") as HTMLElement;
const row = (name: string) =>
  screen.getAllByRole("button", { name }).map((each) => each.closest("tr") as HTMLElement)[0] as HTMLElement;
const more = (of: HTMLElement) => within(of).getByRole("button", { name: /^More for/ });
const isOpen = (name: string) => season_(name).getAttribute("aria-expanded") === "true";
const tags = (of: HTMLElement) =>
  within(of)
    .queryAllByRole("img")
    .map((tag) => tag.getAttribute("aria-label"));

test("the newest season comes first and is open, the specials and other videos are last", async () => {
  await open(SHOW);
  const names = screen.getAllByRole("heading", { level: 2 }).map(({ textContent }) => textContent);
  expect(names).toEqual(["Season 3", "Season 2", "Season 1", "Specials", "Other videos", "History"]);
  expect(names.slice(0, -1).map((name) => isOpen(name ?? ""))).toEqual([true, false, false, false, false]);
  expect(screen.getAllByRole("button", { name: /^Episode/ }).map((each) => each.textContent)).toEqual([
    "1",
    "2",
    "3",
  ]);
});

test("a heading says what its season lacks, also when it is closed", async () => {
  await open(SHOW);
  expect(heading("Season 3").textContent).toContain("Missing 1 Swedish, 1 Danish");
  expect(heading("Season 3").textContent).toContain("Unknown 1 Swedish");
  expect(heading("Season 2").textContent).toContain("Missing 1 English");
  expect(heading("Season 1").textContent).toContain("Complete");
  expect(heading("Other videos").textContent).toContain("1 videoComplete");
});

test("an episode has its tags in the order of the profile, and what else was found", async () => {
  await open(SHOW);
  expect(tags(row("Episode 1"))).toEqual(["English: embedded", "Swedish: missing", "Danish: missing"]);
  const second = row("Episode 2");
  expect(tags(second)).toEqual(["English: embedded", "Swedish: unknown"]);
  expect(within(second).getByText("French")).toBeTruthy();
  expect(second.querySelectorAll("td")[0]?.textContent).toBe("");
  const tag = within(second).getByRole("img", { name: "Swedish: unknown" });
  expect(tag.dataset.tip).toBe("Swedish: unknown. There is a subtitle whose language is not known.");
});

test("what is open is in the address, and a reload opens the same", async () => {
  await open(SHOW);
  fireEvent.click(season_("Specials"));
  fireEvent.click(season_("Season 3"));
  await waitFor(() => expect(isOpen("Season 3")).toBe(false));
  expect(isOpen("Specials")).toBe(true);
  expect(address.query).toBe("?open=0");
  const at = address.query;
  cleanup();
  await open(SHOW, at);
  expect([isOpen("Specials"), isOpen("Season 3")]).toEqual([true, false]);
  fireEvent.click(season_("Specials"));
  await waitFor(() => expect(address.query).toBe("?open=none"));
  expect(isOpen("Specials")).toBe(false);
});

test("all are opened and closed at once", async () => {
  await open(SHOW);
  fireEvent.click(screen.getByRole("button", { name: "Open all" }));
  await waitFor(() => expect(screen.getAllByRole("button", { name: "Episode 1" })).toHaveLength(4));
  expect(screen.getByRole("button", { name: "Episode 40.mkv" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Close all" }));
  await waitFor(() => expect(screen.queryByRole("button", { name: /^Episode/ })).toBeNull());
});

test("a row opens to its file, and only the lanes of that file are asked for", async () => {
  const asked: string[] = [];
  const beside = { id: 8, path: "Show/a.srt", is_text: true, match: "exact", state: "done", form: "full" };
  const subtitles = [{ ...beside, format: "srt", language: "sv", language_from: "text" } as SubtitleFile];
  const own = file(31, FULL, { subtitles });
  await open(shown([season(1, [episode(1, [own]), episode(2, [own])])], [own]), "", {
    "GET /titles/1/lanes": ({ query }) => {
      asked.push(query.file ?? "");
      return page();
    },
  });
  expect(asked).toEqual([]);
  fireEvent.click(row("Episode 2"));
  const details = await screen.findByRole("region", { name: "Episode 31.mkv" });
  expect(within(details).getByText("Subtitles of this video")).toBeTruthy();
  await waitFor(() => expect(asked).toEqual(["31"]));
  fireEvent.click(details);
  expect(screen.getByRole("region", { name: "Episode 31.mkv" })).toBeTruthy();
  fireEvent.click(within(row("Episode 2")).getByRole("button", { name: "Episode 2" }));
  await waitFor(() => expect(screen.queryByRole("region", { name: "Episode 31.mkv" })).toBeNull());
});

test("the bars of an episode are explained in the same words as those of a movie", async () => {
  const beside = { id: 8, path: "Show/a.srt", is_text: true, match: "exact", state: "done", form: "full" };
  const subtitles = [{ ...beside, format: "srt", language: "sv", language_from: "text" } as SubtitleFile];
  const own = file(31, FULL, { subtitles });
  const drawn = { subtitle_id: 8, file_ids: [31], problem: null, lines: 1, cues: [[1, 2]], complete: true };
  await open(shown([season(1, [episode(1, [own])])], [own]), "", {
    "GET /titles/1/lanes": () => page(drawn),
  });
  fireEvent.click(row("Episode 1"));
  expect(
    await screen.findByText(
      "The bars show when there is text on screen, from the start of the video to its end.",
    ),
  ).toBeTruthy();
});

test("a file that is gone or whose folder is away says so, and is not said to wait", async () => {
  const away = file(1, [], { root_health: "unavailable" });
  const waiting = file(2, []);
  await open(
    shown(
      [season(1, [episode(1, [away], { other_languages: ["fr"] }), episode(2, [waiting])])],
      [away, waiting],
    ),
  );
  expect(row("Episode 1").textContent).toContain("Folder not available");
  expect(row("Episode 1").textContent).not.toMatch(/Not checked yet|French/);
  expect(row("Episode 2").textContent).toContain("Not checked yet");
  expect(heading("Season 1").textContent).toContain("1 in a folder that is not available");
  expect(heading("Season 1").textContent).toContain("1 not checked yet");
  expect(heading("Season 1").textContent).not.toContain("Complete");
  cleanup();
  const gone = file(1, ["missing"], { missing_since: "2026-12-01T00:00:00Z" });
  await open(shown([season(1, [episode(1, [gone])])], [gone]));
  expect(row("Episode 1").textContent).toContain("The file is gone");
  expect(tags(row("Episode 1"))).toEqual([]);
  expect(heading("Season 1").textContent).toContain("The file is gone");
});

test("one of two versions that is away or broken is named beside the tags of the other", async () => {
  const fine = full(1);
  const away = file(2, [], { root_health: "empty" });
  const broken = file(3, ["embedded", "unknown", "unknown"], { state: "failed" });
  await open(shown([season(1, [episode(1, [fine, away]), episode(2, [broken])])], [fine, away, broken]));
  expect(row("Episode 1").textContent).toContain("1 of 2 files is in a folder that is not available");
  expect(tags(row("Episode 1"))).toHaveLength(3);
  expect(row("Episode 2").textContent).toContain("Could not be read");
  expect(heading("Season 1").textContent).toContain("1 with a file in a folder that is not available");
});

test.each<[string, Partial<VideoFile>, string, string]>([
  ["not worked out yet", {}, "1 with a file not checked yet", "1 of 2 files is not checked yet"],
  ["gone", { missing_since: "2026-12-01T00:00:00Z" }, "1 with a file that is gone", "1 of 2 files is gone"],
  [
    "in a folder that is away",
    { root_health: "unavailable" },
    "1 with a file in a folder that is not available",
    "1 of 2 files is in a folder that is not available",
  ],
])("a season is not complete while one of two versions is %s", async (_, values, inHeading, inRow) => {
  const [fine, other, whole] = [full(1), file(2, [], values), full(3)];
  await open(shown([season(1, [episode(1, [fine, other]), episode(2, [whole])])], [fine, other, whole]));
  await waitFor(() => expect(row("Episode 1").textContent).toContain(inRow));
  expect(heading("Season 1").textContent).toBe(`Season 12 episodes${inHeading}`);
  expect(tags(row("Episode 1"))).toHaveLength(3);
});

test("a version whose profile wants nothing keeps no season from being complete", async () => {
  const [fine, other] = [full(1), file(2, [], { profile: { id: 2, name: "Profile 2" } })];
  await open(shown([season(1, [episode(1, [fine, other])])], [fine, other]), "", {
    "GET /profiles": () => page(profile(1, WANTED), profile(2, [])),
  });
  await waitFor(() => expect(heading("Season 1").textContent).toBe("Season 11 episodeComplete"));
  expect(row("Episode 1").textContent).not.toContain("not checked");
});

test("a season whose files are all gone says so in the plural", async () => {
  const missing_since = "2026-12-01T00:00:00Z";
  const [one, two, three] = [1, 2, 3].map((id) => file(id, [], { missing_since })) as [
    VideoFile,
    VideoFile,
    VideoFile,
  ];
  await open(shown([season(1, [episode(1, [one]), episode(2, [two, three])])], [one, two, three]));
  expect(heading("Season 1").textContent).toBe("Season 12 episodesThe files are gone");
});

test("a season that was not read yet is not said to lack anything", async () => {
  const pending = file(1, ["unknown", "unknown", "unknown"], { state: "pending" });
  for (const each of pending.languages) each.reason = "not_read";
  await open(shown([season(1, [episode(1, [pending])])], [pending]));
  expect(heading("Season 1").textContent).toContain("1 not read yet");
  expect(heading("Season 1").textContent).not.toContain("Missing");
  expect(tags(row("Episode 1"))[0]).toBe("English: not read yet");
});

test("a show whose profile wants nothing is not said to wait", async () => {
  const plain = file(1, []);
  await open(shown([season(1, [episode(1, [plain])])], [plain]), "", {
    "GET /profiles": () => page(profile(1, [])),
  });
  await waitFor(() => expect(heading("Season 1").textContent).toContain("No languages wanted"));
  expect(row("Episode 1").textContent).toContain("No languages wanted");
});

test("a long season is drawn in parts, until all of it is there", async () => {
  const files = Array.from({ length: 300 }, (_, n) => full(n + 1));
  const table = await open(
    shown(
      [
        season(
          1,
          files.map((each, n) => episode(n + 1, [each])),
        ),
      ],
      files,
    ),
  );
  const rows = () => screen.getAllByRole("button", { name: /^Episode/ }).length;
  expect(rows()).toBeLessThan(100);
  expect(table.getAttribute("aria-busy")).toBe("true");
  await waitFor(() => expect(rows()).toBe(300), { timeout: 5_000 });
  expect(table.getAttribute("aria-busy")).toBe("false");
}, 15_000);

const long = (length: number) => {
  const files = Array.from({ length }, (_, n) => full(n + 1));
  return shown(
    [
      season(
        1,
        files.map((each, n) => episode(n + 1, [each], { id: n + 1 })),
      ),
    ],
    files,
  );
};
const stops = () =>
  [...document.querySelectorAll<HTMLElement>("tr.episode :is(button, .tag)")].filter(
    ({ tabIndex }) => tabIndex === 0,
  );
const focused = () => {
  const { activeElement } = document;
  return [activeElement?.closest("tr")?.querySelector("button")?.ariaLabel, activeElement?.ariaLabel];
};
const press = (key: string) => fireEvent.keyDown(document.activeElement ?? document.body, { key });

test("the episodes of a season are one stop, and the arrow keys go between them", async () => {
  await open(SHOW);
  fireEvent.click(season_("Season 2"));
  await waitFor(() => expect(isOpen("Season 2")).toBe(true));
  expect(stops().map(({ ariaLabel }) => ariaLabel)).toEqual(["Episode 1", "Episode 1"]);
  stops()[0]?.focus();
  press("ArrowUp");
  press("ArrowLeft");
  expect(focused()).toEqual(["Episode 1", "Episode 1"]);
  press("ArrowRight");
  press("ArrowRight");
  press("ArrowRight");
  expect(focused()).toEqual(["Episode 1", "Danish: missing"]);
  expect(stops()[0]).toBe(document.activeElement);
  expect(stops()).toHaveLength(2);
  press("ArrowRight");
  press("ArrowRight");
  expect(document.activeElement).toBe(more(row("Episode 1")));
  press("ArrowLeft");
  expect(focused()).toEqual(["Episode 1", "Danish: missing"]);
  // The second has only two languages that it needs.
  press("ArrowDown");
  expect(focused()).toEqual(["Episode 2", "Swedish: unknown"]);
  press("End");
  expect(focused()[0]).toBe("Episode 3");
  press("ArrowDown");
  expect(focused()[0]).toBe("Episode 3");
  press("Home");
  press("ArrowLeft");
  press("ArrowLeft");
  expect(focused()).toEqual(["Episode 1", "Episode 1"]);
  expect(stops()).toHaveLength(2);
});

test("the stop stays through a reload that takes its tag, and through closing its season", async () => {
  let title = SHOW;
  await open(SHOW, "", { "GET /titles/1": () => [200, title] });
  within(row("Episode 1")).getByRole("img", { name: "Danish: missing" }).focus();
  press("ArrowDown");
  expect(focused()).toEqual(["Episode 2", "Swedish: unknown"]);
  const better = file(32, ["embedded", "not_needed", "not_needed"]);
  const [first, , last] = third as [Episode, Episode, Episode];
  title = shown([season(3, [first, episode(2, [better]), last])], [lacking, better, full(33)]);
  await act(() => queryClient.invalidateQueries());
  await waitFor(() => expect(tags(row("Episode 2"))).toEqual(["English: embedded"]));
  expect(document.activeElement).toBe(more(row("Episode 2")));
  title = shown([season(3, [first])], [lacking]);
  await act(() => queryClient.invalidateQueries());
  await waitFor(() => expect(screen.queryByRole("button", { name: "Episode 2" })).toBeNull());
  expect(focused()[0]).toBe("Episode 1");
  expect(stops()).toHaveLength(1);
  fireEvent.click(season_("Season 3"));
  await waitFor(() => expect(isOpen("Season 3")).toBe(false));
  fireEvent.click(season_("Season 3"));
  await waitFor(() => expect(stops()).toHaveLength(1));
});

test("a long season has its one stop while it is drawn, and the focus stays where it is", async () => {
  const table = await open(long(300));
  expect(stops()).toHaveLength(1);
  stops()[0]?.focus();
  press("End");
  const at = focused();
  expect(at[0]).not.toBe("Episode 1");
  await waitFor(() => expect(table.getAttribute("aria-busy")).toBe("false"), { timeout: 5_000 });
  expect(focused()).toEqual(at);
  expect(stops()).toHaveLength(1);
}, 15_000);

test("a link to an episode opens it, scrolls to it and gives it the focus", async () => {
  const seen: string[] = [];
  Element.prototype.scrollIntoView = function scrollIntoView(this: Element) {
    seen.push(this.querySelector("button")?.ariaLabel ?? "");
  };
  await open(long(300), "?open=1&episodes=250#250");
  await waitFor(() => expect(focused()).toEqual(["Episode 250", "Episode 250"]));
  expect(seen).toEqual(["Episode 250"]);
  expect(row("Episode 250").getAttribute("data-key")).toBe("250");
  expect(
    within(row("Episode 250")).getByRole("button", { name: "Episode 250" }).getAttribute("aria-expanded"),
  ).toBe("true");
  expect(screen.getByRole("region", { name: "Episode 250.mkv" })).toBeTruthy();
}, 15_000);

test("a link to an episode that is there no longer shows the show", async () => {
  await open(SHOW, "?open=3&episodes=999#999");
  await waitFor(() => expect(isOpen("Season 3")).toBe(true));
  expect(stops()).toHaveLength(1);
});

test("on a phone the languages stand below the name", async () => {
  device.dark = true;
  await open(SHOW);
  const cells = row("Episode 1").querySelectorAll("td");
  expect(cells).toHaveLength(2);
  expect(cells[0]?.textContent).toMatch(/^Part 1/);
  expect(tags(row("Episode 1"))).toHaveLength(3);
});

test("a season that lacks something has a button for it, which does not open the season", async () => {
  const bodies: unknown[] = [];
  const seasons = [season(1, [episode(1, [full(11)])]), season(3, third)];
  const files = [full(11), lacking, unclear, full(33)];
  serve({
    "GET /titles/1": () => [200, shown(seasons, files)],
    "GET /profiles": () => page(profile(1, WANTED)),
    "GET /languages": () => page(...languages),
    "GET /progress": () => [200, idle],
    "GET /activity": () => page(),
    "GET /providers": () => page(signedIn()),
    "GET /providers/opensubtitlescom/allowance": () => [200, { left: 9, limit: 20, resets_at: null }],
    "POST /batches/preview": ({ body }) => {
      bodies.push(body);
      return gaps({ languages: [{ language: "sv", missing: 1, required: true }] });
    },
  });
  show(
    <Routes>
      <Route path="/library/:id" element={<TitlePage />} />
    </Routes>,
    "/library/1?open=none",
  );
  const buttons = await screen.findAllByRole("button", { name: /^Get missing subtitles of Season/ });
  expect(buttons.map(({ textContent }) => textContent)).toEqual(["Get missing subtitles of Season 3"]);
  fireEvent.click(buttons[0] as HTMLElement);
  await screen.findByRole("dialog", { name: /Get missing subtitles of .Show., season 3\?/ });
  await waitFor(() => expect(bodies).toEqual([{ titles: [1], season: 3 }]));
  expect(address.query).toBe("?open=none");
});

test("the button of an episode opens its menu, and not the episode", async () => {
  await open(SHOW, "", { "GET /roots": () => page({ id: 2, may_write: true }) });
  fireEvent.click(more(row("Episode 1")));
  const menu = await screen.findByRole("menu");
  expect(within(menu).getByRole("menuitem", { name: "Get missing subtitles" })).toBeTruthy();
  expect(screen.getByRole("dialog").textContent).toContain("Episode 1: Part 1");
  expect(screen.queryByRole("region", { name: /mkv/ })).toBeNull();
});

test("the arrow keys reach the button after the tags, and go from one to the next", async () => {
  await open(SHOW);
  const press = (key: string) => fireEvent.keyDown(document.activeElement as Element, { key });
  within(row("Episode 1")).getByRole("button", { name: "Episode 1" }).focus();
  for (let step = 0; step < 4; step += 1) press("ArrowRight");
  expect(document.activeElement).toBe(more(row("Episode 1")));
  await waitFor(() => expect(more(row("Episode 1")).tabIndex).toBe(0));
  press("ArrowDown");
  expect(document.activeElement).toBe(more(row("Episode 2")));
  press("ArrowDown");
  expect(document.activeElement).toBe(more(row("Episode 3")));
  press("ArrowLeft");
  expect(document.activeElement?.getAttribute("role")).toBe("img");
});
