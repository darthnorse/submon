import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Route, Routes } from "react-router";
import { afterEach, expect, test, vi } from "vitest";
import {
  type FileLanguage,
  type Lane,
  queryClient,
  type Scan,
  type ServerSubtitle,
  type SubtitleFile,
  type Title,
  type Track,
  type VideoFile,
} from "../api";
import { type Answers, idle, later, openSubtitles, page, pass, refusal, serve, show } from "../test-api";
import TitlePage from "./Title";

const languages = [
  { code: "en", name: "English", variants: [], files: 1 },
  { code: "sv", name: "Swedish", variants: [], files: 1 },
  { code: "da", name: "Danish", variants: [], files: 0 },
  {
    code: "es",
    name: "Spanish",
    variants: [
      { code: "es", name: "Spanish, region unknown" },
      { code: "es-419", name: "Latin American Spanish" },
    ],
    files: 1,
  },
];
const profile = (id: number, name: string) => ({
  id,
  name,
  version: 2,
  is_default: id === 1,
  rules: ["en", "sv"].map((language) => ({ language, choices: [language], required: true })),
  movies: 1,
  series: 0,
});
const track = (index: number, values: Partial<Track>): Track => ({
  index,
  kind: "subtitle",
  codec: "subrip",
  language: "en",
  tag: "eng",
  title: null,
  form: "full",
  is_text: true,
  is_readable: true,
  is_default: false,
  commentary: false,
  ...values,
});
const subtitle = (id: number, path: string, values: Partial<SubtitleFile> = {}): SubtitleFile => ({
  id,
  path,
  format: "srt",
  is_text: true,
  match: "exact",
  form: "full",
  state: "done",
  language: "sv",
  reason: null,
  language_from: "both",
  name_language: "sv",
  language_before: null,
  detected: null,
  older_than_video: false,
  ...values,
});
const language = (code: string, values: Partial<FileLanguage>): FileLanguage => ({
  language: code,
  required: true,
  status: "missing",
  reason: "none",
  choice: null,
  tracks: [],
  subtitles: [],
  on_server: [],
  ...values,
});
const file: VideoFile = {
  id: 5,
  root_id: 1,
  root_name: "Films",
  root_path: "/media/films",
  root_health: "ok",
  path: "Die Hard (1988)/Die Hard (1988).mkv",
  size: 24_800_000_000,
  modified: "2026-12-01T00:00:00Z",
  missing_since: null,
  duration: 7920,
  state: "ok",
  read_before: false,
  message: null,
  profile: { id: 1, name: "Family" },
  profile_source: "default",
  languages: [
    language("en", { status: "embedded", reason: "present", choice: "en", tracks: [2] }),
    language("es", { status: "embedded", reason: "present", choice: "es-419", tracks: [3] }),
    language("sv", { status: "external", reason: "present", choice: "sv", subtitles: [8] }),
    language("da", {}),
  ],
  tracks: [
    track(1, { kind: "audio", codec: "aac", form: null, is_text: null, is_readable: false }),
    track(2, {}),
    track(3, {
      codec: "hdmv_pgs_subtitle",
      language: "es-419",
      tag: "spa",
      is_text: false,
      is_readable: false,
    }),
  ],
  subtitles: [subtitle(8, "Die Hard (1988)/Die Hard (1988).sv.srt")],
  on_server: [],
};
const title: Title = {
  id: 1,
  kind: "movie",
  name: "Die Hard",
  year: 1988,
  poster: null,
  videos: 1,
  unread: 0,
  away: 0,
  file_count: 1,
  duration: 7920,
  folders: ["/media/films/Die Hard (1988)"],
  audio: ["en"],
  profiles: [{ id: 1, name: "Family" }],
  languages: [],
  summary: "A policeman visits a tower.",
  imdb_id: "tt0095016",
  tmdb_id: "562",
  tvdb_id: null,
  background: null,
  pick: { profile_id: null, differs: false },
  other_languages: [],
  files: [file],
  seasons: [],
  unnumbered: [],
  unnumbered_languages: [],
};
const lane = (subtitle_id: number, values: Partial<Lane> = {}): Lane => ({
  subtitle_id,
  file_ids: [5],
  problem: null,
  lines: 2,
  cues: [
    [10, 12],
    [7000, 7003],
  ],
  complete: true,
  ...values,
});
const lanes = (...items: Lane[]) => page(...items);

function open(now: () => Title, more: Answers = {}) {
  const sent = serve({
    "GET /titles/1": () => [200, now()],
    "GET /titles/1/lanes": () => lanes(lane(8)),
    "GET /languages": () => page(...languages),
    "GET /activity": () => page(),
    "GET /profiles": () => page(profile(1, "Family"), profile(2, "Kids")),
    "GET /progress": () => [200, idle],
    "GET /providers": () => page(openSubtitles()),
    "GET /roots": () => page(),
    "GET /downloads": () => page(),
    "GET /timing-checks": () => page(),
    ...more,
  });
  show(
    <Routes>
      <Route path="/library/:id" element={<TitlePage />} />
    </Routes>,
    "/library/1",
  );
  return sent;
}
afterEach(() => {
  vi.useRealTimers();
});
const having = (values: Partial<VideoFile>): Title => ({ ...title, files: [{ ...file, ...values }] });
const rows = () => screen.getAllByRole("listitem").filter((item) => item.className.includes("lane-row"));
const row = (name: string) => rows().find((each) => within(each).queryByText(name)) as HTMLElement;

test("the page says what the title is, with links that tell the other sites nothing", async () => {
  open(() => title);
  expect((await screen.findByRole("heading", { level: 1 })).textContent).toContain("Die Hard");
  expect(document.title).toBe("Die Hard (1988), SubMon");
  expect(screen.getByText("1988, 2 h 12 min")).toBeTruthy();
  expect(screen.getByText("A policeman visits a tower.")).toBeTruthy();
  const links = ["IMDb", "TMDB"].map((name) => screen.getByRole("link", { name: new RegExp(name) }));
  expect(links.map((link) => link.getAttribute("href"))).toEqual([
    "https://www.imdb.com/title/tt0095016/",
    "https://www.themoviedb.org/movie/562",
  ]);
  for (const link of links) {
    expect(link.getAttribute("rel")).toBe("noopener noreferrer");
    expect(link.getAttribute("target")).toBe("_blank");
  }
  expect(document.querySelector("img")).toBeNull();
});

test("an id of another form is no link", async () => {
  open(() => ({ ...title, imdb_id: "javascript:1", tmdb_id: null }));
  expect(await screen.findByText("javascript:1")).toBeTruthy();
  expect(screen.queryByRole("link", { name: /javascript/ })).toBeNull();
});

test("there is a row for each wanted language, in the order of the profile", async () => {
  open(() => title);
  await waitFor(() =>
    expect(within(row("Swedish")).getByRole("img").getAttribute("aria-label")).toMatch(/2 lines/),
  );
  expect(rows().map((each) => each.querySelector("b")?.textContent)).toEqual([
    "English",
    "Latin American Spanish",
    "Swedish",
    "Danish",
  ]);
  expect(within(row("English")).getByText("Inside the video")).toBeTruthy();
  expect(within(row("Latin American Spanish")).getByText("Inside the video, as pictures")).toBeTruthy();
  expect(within(row("Danish")).getByText("There is none.")).toBeTruthy();
  expect(within(row("Danish")).getByText("Missing")).toBeTruthy();
});

test("a slow lane holds nothing up, and one that fails can be tried again", async () => {
  const slow = later();
  let answer: Answers[string] = () => slow.answer;
  open(() => title, { "GET /titles/1/lanes": (asked) => answer(asked) });
  expect(await screen.findByText("Reading…")).toBeTruthy();
  expect(screen.getByRole("table")).toBeTruthy();
  answer = () => lanes(lane(8, { problem: "too_slow", cues: [], lines: 0 }));
  await act(async () => slow.give(refusal(503, "busy", "SubMon is busy.")));
  expect((await screen.findByRole("alert")).textContent).toContain("SubMon is busy.");
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByText("The disk did not answer in time.")).toBeTruthy();
  answer = () => lanes(lane(8));
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByRole("img", { name: /^Swedish: 2 lines/ })).toBeTruthy();
});

test("a subtitle that waits for its check is not called missing", async () => {
  open(() =>
    having({
      languages: [language("sv", { status: "unknown", reason: "language_unknown" })],
      subtitles: [
        subtitle(8, "a.srt", { language: null, reason: "pending", state: "pending", language_from: null }),
      ],
    }),
  );
  expect(await screen.findByText("There is a subtitle that was not checked yet.")).toBeTruthy();
  expect(screen.getByText("Not checked yet")).toBeTruthy();
  expect(screen.queryByText("Missing")).toBeNull();
});

const onPlex = (values: Partial<ServerSubtitle> = {}): ServerSubtitle => ({
  ...{ id: 30, server: "plex", title: null, format: "srt", form: "full", language: "sv", tag: "swe" },
  state: "right",
  needed: false,
  ...values,
});

test("a subtitle that only the media server has is shown as such", async () => {
  open(() =>
    having({
      languages: [language("sv", { status: "external", reason: "present", choice: "sv", on_server: [30] })],
      subtitles: [],
      on_server: [onPlex()],
    }),
  );
  const lanes = within(await screen.findByRole("list", { name: "Subtitles along the running time" }));
  expect(lanes.getByText("In Plex only")).toBeTruthy();
  const row = within(screen.getByRole("table")).getByRole("row", { name: /In Plex only/ });
  expect(row.textContent).toContain("Swedish");
  expect(row.textContent).toContain("Plex says “swe”");
  expect(screen.getByText("Its language and timing are right.")).toBeTruthy();
});

test.each([
  [
    onPlex({ state: "wrong_timing" }),
    language("sv", { reason: "server_wrong_timing" }),
    "Your media server has one, but its timing does not fit this video.",
    "It does not count: its timing does not fit this video.",
  ],
  [
    onPlex({ state: "waiting", server: "jellyfin", needed: true }),
    language("sv", { status: "unknown", reason: "server_waiting" }),
    "Your media server has one. SubMon still has to check its language and timing.",
    "Not checked yet.",
  ],
  [
    onPlex({ state: "waiting", server: "emby", language: "da" }),
    language("sv", {}),
    "There is none.",
    "Not checked, as nothing needs it.",
  ],
])("why a subtitle on the media server does not count is said", async (held, its, why, news) => {
  open(() => having({ languages: [its], subtitles: [], on_server: [held] }));
  expect(await screen.findByText(why)).toBeTruthy();
  expect(screen.getByText(news)).toBeTruthy();
});

test("a file name and a text that disagree are told apart", async () => {
  open(() =>
    having({
      subtitles: [
        subtitle(8, "a.sv.srt", {
          language: null,
          language_from: null,
          reason: "name_disagrees",
          detected: { language: "en", reason: "detected", confidence: 1, runner_up: null },
        }),
      ],
    }),
  );
  expect(await screen.findByText("The file name says Swedish, the text is English")).toBeTruthy();
});

test("every version has a section of its own", async () => {
  const other = {
    ...file,
    id: 6,
    path: "Die Hard (1988)/Die Hard (1988) 4K.mkv",
    subtitles: [],
    on_server: [],
    languages: [],
  };
  open(() => ({ ...title, files: [file, other], file_count: 2 }));
  await screen.findByRole("region", { name: "Die Hard (1988).mkv" });
  const second = within(screen.getByRole("region", { name: "Die Hard (1988) 4K.mkv" }));
  expect(second.getByText("25 GB")).toBeTruthy();
  expect(second.queryByText("Swedish")).toBeNull();
});

test("a file that is gone or whose folder is away says so", async () => {
  open(() => having({ missing_since: "2026-12-20T10:00:00Z", root_health: "unavailable" }));
  expect((await screen.findByText(/This file has been gone since/)).textContent).toContain(
    "20 December 2026",
  );
  expect(screen.getByText(/The folder of this video is not available now./)).toBeTruthy();
  expect(screen.queryByRole("img")).toBeNull();
});

test.each([
  [{ state: "queued", reason: null }, "SubMon reads this video next."],
  [{ state: "reading", reason: null }, "SubMon is reading this video now."],
  [{ state: "after_scan", reason: "gone" }, /no longer there/],
  [{ state: "after_scan", reason: "changed" }, /was changed/],
  [{ state: "after_scan", reason: "held" }, /gave no result/],
  [{ state: "after_scan", reason: "folder_unavailable" }, /folder is not available/],
])("reading again is told in words: %o", async (answer, words) => {
  let now = having({ state: "failed", message: "moov atom not found", tracks: [] });
  const sent = open(() => now, {
    "POST /files/5/retry": () => {
      now = having({ state: "pending", tracks: [], read_before: true });
      return [200, answer];
    },
  });
  expect(await screen.findByText("This video could not be read.")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Read again" }));
  expect(await screen.findByText(words)).toBeTruthy();
  expect(sent.map(({ path }) => path)).toEqual(["/files/5/retry"]);
  now = title;
  expect(await screen.findByText("The video was read.", {}, { timeout: 4_000 })).toBeTruthy();
  expect(screen.queryByText(words)).toBeNull();
});

test("the page asks again only while something is read", async () => {
  let asked = 0;
  open(() => {
    asked += 1;
    return title;
  });
  await screen.findByRole("table");
  await new Promise((resolve) => setTimeout(resolve, 2_500));
  expect(asked).toBe(1);
});

test("a profile is picked, and given back to the folder", async () => {
  let pick = title.pick;
  const sent = open(() => ({ ...title, pick }), {
    "PATCH /titles/1": ({ body }) => {
      pick = { profile_id: body.profile_id as number | null, differs: false };
      return [200, pick];
    },
  });
  const select = await screen.findByRole<HTMLSelectElement>("combobox", { name: "Profile" });
  expect(select.selectedOptions[0]?.textContent).toBe("As set for its folder");
  expect(screen.getByText(/used where none is set, with English, Swedish/)).toBeTruthy();
  fireEvent.change(select, { target: { value: "2" } });
  await waitFor(() => expect(sent[0]?.body).toEqual({ profile_id: 2 }));
  await waitFor(() => expect(select.value).toBe("2"));
  fireEvent.change(select, { target: { value: "" } });
  await waitFor(() => expect(sent[1]?.body).toEqual({ profile_id: null }));
});

test("files with different profiles are not said to have one", async () => {
  open(() => ({ ...title, pick: { profile_id: null, differs: true } }));
  const select = await screen.findByRole<HTMLSelectElement>("combobox", { name: "Profile" });
  expect(select.selectedOptions[0]?.textContent).toBe("Not the same for all files");
});

test("a profile that could not be picked is not shown as picked", async () => {
  open(() => title, { "PATCH /titles/1": () => refusal(404, "not_found", "There is no such profile.") });
  const select = await screen.findByRole<HTMLSelectElement>("combobox", { name: "Profile" });
  fireEvent.change(select, { target: { value: "2" } });
  expect((await screen.findByRole("alert")).textContent).toContain("There is no such profile.");
  expect(select.value).toBe("");
});

test("a title that is not there leads back to the library", async () => {
  open(() => title, { "GET /titles/1": () => refusal(404, "not_found", "No.") });
  expect(await screen.findByRole("heading", { name: "This title is not in the library" })).toBeTruthy();
  expect(screen.getByRole("link", { name: "Open the library" }).getAttribute("href")).toBe("/library");
});

test("a show has its numbers", async () => {
  const none = { embedded: 0, external: 0, missing: 0, unknown: 0, not_needed: 0, percent: 50, status: null };
  open(() => ({
    ...title,
    kind: "series",
    duration: null,
    videos: 12,
    languages: [
      { ...none, language: "en", required: true, embedded: 12 },
      { ...none, language: "sv", required: true, embedded: 6, missing: 5, unknown: 1 },
    ],
    seasons: [
      { season: 0, languages: [], episodes: [] },
      { season: 1, languages: [], episodes: [] },
    ],
  }));
  expect(await screen.findByText("1988, 1 season and specials, 12 episodes")).toBeTruthy();
  expect(screen.getByText("5 Swedish")).toBeTruthy();
  expect(screen.getByText("1 Swedish")).toBeTruthy();
  expect(screen.getByRole("link", { name: /TMDB/ }).getAttribute("href")).toContain("/tv/562");
  expect(queryClient.getQueryCache().find({ queryKey: ["lanes"], exact: false })).toBeUndefined();
});

const watchButton = (name: string) =>
  screen.queryByRole("button", { name: new RegExp(`^Watch \\W*${name}\\W*$`) });

test("a movie is watched from the top of its page, with a choice of its subtitles", async () => {
  open(() => title);
  await waitFor(() => expect(watchButton("Die Hard")).toBeTruthy());
  fireEvent.click(watchButton("Die Hard") as HTMLElement);
  await screen.findByRole("heading", { name: /^Watch \W*Die Hard/ });
  const { options } = screen.getByRole<HTMLSelectElement>("combobox", { name: "Subtitle" });
  expect([...options].map(({ text }) => text)).toEqual(["Swedish", "English"]);
});

test.each<[string, Partial<VideoFile>]>([
  ["no text that can be shown", { tracks: [], subtitles: [] }],
  ["its file gone", { missing_since: "2026-12-26T00:00:00Z" }],
])("a movie with %s has nothing to watch", async (_, values) => {
  open(() => having(values));
  await screen.findByRole("combobox", { name: "Profile" }).catch(() => screen.findByText(/file is gone/));
  expect(watchButton("Die Hard")).toBeNull();
});

test("an episode is watched from its details, and a show is not", async () => {
  const episode = (id: number, name: string, file_ids: number[]) => ({
    ...{ id, number: id - 100, name, file_ids },
    ...{ audio: [], languages: [], other_languages: [] },
  });
  open(() => ({
    ...title,
    kind: "series",
    files: [file, { ...file, id: 6, path: "Other.mkv", tracks: [], subtitles: [] }],
    seasons: [{ season: 1, languages: [], episodes: [episode(101, "One", [5]), episode(102, "Two", [6])] }],
  }));
  fireEvent.click(await screen.findByRole("button", { name: "Episode 1" }));
  fireEvent.click(screen.getByRole("button", { name: "Episode 2" }));
  await waitFor(() => expect(watchButton("Episode 1: One")).toBeTruthy());
  expect(watchButton("Episode 2: Two")).toBeNull();
  expect(watchButton("Die Hard")).toBeNull();
  fireEvent.click(watchButton("Episode 1: One") as HTMLElement);
  await screen.findByRole("heading", { name: /^Watch \W*Episode 1: One/ });
});

test("a video that is no episode is not counted as one", async () => {
  const other = (id: number) => ({
    id: null,
    number: null,
    name: null,
    file_ids: [id],
    audio: [],
    languages: [],
    other_languages: [],
  });
  let show = { ...title, kind: "series" as const, videos: 16, seasons: [], unnumbered: [other(8)] };
  open(() => show);
  expect(await screen.findByText("1988, 15 episodes and 1 other video")).toBeTruthy();
  cleanup();
  show = { ...show, videos: 2, unnumbered: [other(8), other(9)] };
  open(() => show);
  expect(await screen.findByText("1988, 2 videos")).toBeTruthy();
});

test("while its folder is away a movie keeps what is known, and nothing is made of it", async () => {
  let asked = 0;
  open(() => ({ ...having({ root_health: "unavailable", languages: [] }), away: 1 }), {
    "GET /titles/1/lanes": () => {
      asked += 1;
      return lanes(lane(8, { problem: "gone", cues: [], lines: 0 }));
    },
  });
  expect(await screen.findByText(/The folder of this video is not available now./)).toBeTruthy();
  const table = within(screen.getByRole("table"));
  expect(table.getByText("Swedish")).toBeTruthy();
  expect(table.queryByText("Covers")).toBeNull();
  expect(table.queryByText("Nothing in your profile")).toBeNull();
  expect(screen.queryByText(/went away/)).toBeNull();
  expect(screen.queryByRole("list", { name: "Subtitles along the running time" })).toBeNull();
  expect(asked).toBe(0);
});

test("a profile without languages is said to want none", async () => {
  const wantsNone = { ...profile(1, "Family"), rules: [] };
  open(() => having({ languages: [] }), { "GET /profiles": () => page(wantsNone) });
  expect(await screen.findByText("Its profile asks for no languages.")).toBeTruthy();
});

test("what a subtitle counts for is not said before it is worked out", async () => {
  open(() => having({ languages: [] }));
  const table = within(await screen.findByRole("table"));
  expect(table.queryByText("Nothing in your profile")).toBeNull();
  expect(table.getAllByText("Not checked yet")).toHaveLength(3);
});

test("a region that only the title of a track gives is said to come from it", async () => {
  const beside = [
    track(1, { language: "es-419", tag: "spa", title: "Spanish (Latin America)" }),
    track(2, { language: "es-419", tag: "es-419", title: "Latino" }),
    track(3, { language: "en", tag: "eng", title: "SDH" }),
    track(4, { language: "pt-BR", tag: "por", title: "Brazil" }),
    track(5, { language: "zh-Hans", tag: "chi", title: "Simplified" }),
    ...["pob", "pb"].map((tag, n) => track(6 + n, { language: "pt-BR", tag, title: "Brazil" })),
    ...["cht", "zht", "chs"].map((tag, n) => track(8 + n, { language: "zh-Hant", tag, title: "Chinese" })),
    track(11, { language: "es-419", tag: "not_a_tag", title: "Latino" }),
  ];
  open(() => having({ tracks: beside, subtitles: [] }));
  await screen.findByRole("table");
  const from = screen.getAllByRole("rowheader").map((each) => each.closest("tr") as HTMLElement);
  expect(from.map((each) => within(each).getAllByRole("cell")[3]?.textContent)).toEqual([
    "Track label and title",
    "Track label",
    "Track label",
    "Track label and title",
    "Track label and title",
    ...Array(6).fill("Track label"),
  ]);
});

test("a title without any file says so", async () => {
  open(() => ({
    ...having({ missing_since: "2026-12-20T10:00:00Z" }),
    kind: "series",
    videos: 0,
    file_count: 0,
    profiles: [],
  }));
  expect(await screen.findByText("Its file is gone.")).toBeTruthy();
  expect(screen.queryByText("Not worked out yet")).toBeNull();
  expect(screen.queryByText(/0 episodes/)).toBeNull();
});

test("a region that is not known is said in plain words", async () => {
  open(() => having({ languages: [language("es", { reason: "region_unknown" })] }));
  expect(await screen.findByText("There is one, but it does not say for which region.")).toBeTruthy();
});

test("of several profiles picked in a row the last one wins", async () => {
  const slow = later();
  let pick = title.pick;
  const sent = open(() => ({ ...title, pick }), {
    "PATCH /titles/1": ({ body }) => {
      const now: Title["pick"] = { profile_id: body.profile_id as number | null, differs: false };
      if (sent.length === 1) return slow.answer;
      pick = now;
      return [200, now];
    },
  });
  const select = await screen.findByRole<HTMLSelectElement>("combobox", { name: "Profile" });
  fireEvent.change(select, { target: { value: "2" } });
  await waitFor(() => expect(sent).toHaveLength(1));
  fireEvent.change(select, { target: { value: "1" } });
  expect(select.value).toBe("1");
  await act(async () => slow.give([200, { profile_id: 2, differs: false }]));
  await waitFor(() => expect(sent.map(({ body }) => body.profile_id)).toEqual([2, 1]));
  await waitFor(() => expect(select.value).toBe("1"));
});

test.each([
  ["moov atom not found", "SubMon tried again. The result is the same."],
  ["Invalid data", "SubMon tried again."],
])("another result of reading again is not called the same: %s", async (message, words) => {
  let now = having({ state: "failed", message: "moov atom not found", tracks: [] });
  open(() => now, {
    "POST /files/5/retry": () => {
      now = having({ state: "failed", message, tracks: [], read_before: true });
      return [200, { state: "queued", reason: null }];
    },
  });
  fireEvent.click(await screen.findByRole("button", { name: "Read again" }));
  const said = () => screen.getAllByRole("status").map(({ textContent }) => textContent);
  await waitFor(() => expect(said().filter(Boolean)).toEqual([words]));
});

test("a video that waits is not said to have changed", async () => {
  open(() => having({ state: "pending", read_before: true, tracks: [] }));
  expect(await screen.findByText("This video is read again as soon as its turn comes.")).toBeTruthy();
  expect(screen.queryByText(/was changed/)).toBeNull();
});

test("a video whose folder is away waits for it", async () => {
  let now = {
    ...having({ state: "failed", root_health: "unavailable", tracks: [], languages: [] }),
    away: 1,
  };
  open(() => now, {
    "POST /files/5/retry": () => {
      now = {
        ...having({ state: "pending", root_health: "unavailable", tracks: [], languages: [] }),
        away: 1,
      };
      return [200, { state: "after_scan", reason: "folder_unavailable" }];
    },
  });
  const button = await screen.findByRole("button", { name: "Read again" });
  button.focus();
  fireEvent.click(button);
  expect(await screen.findByText("SubMon reads this video once its folder is available.")).toBeTruthy();
  expect(screen.queryByText("Reading…")).toBeNull();
  await waitFor(() => expect(document.activeElement?.getAttribute("role")).toBe("status"));
});

test.each([
  ["movie", 2, 1],
  ["movie", 45, 1],
  ["series", 5, 1],
] as const)("a %s read for %i s is asked about until its coverage is there", async (kind, seconds, more) => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  let asked = 0;
  let state: VideoFile["state"] = "pending";
  open(() => {
    asked += 1;
    return { ...having({ state }), kind };
  });
  await pass(0.1);
  await pass(seconds);
  const before = asked;
  state = "ok";
  await pass(60);
  expect(asked).toBeGreaterThanOrEqual(before + 1 + more);
  const settled = asked;
  await pass(60);
  expect(asked).toBe(settled);
});

test.each([
  ["queued", null, "Waiting…"],
  ["after_scan", "changed", "Waiting…"],
  ["reading", null, "Reading…"],
])("the button does not say that a video is read before it is: %s", async (state, reason, words) => {
  const asked = later();
  let now = having({ state: "failed", tracks: [] });
  open(() => now, { "POST /files/5/retry": () => asked.answer });
  fireEvent.click(await screen.findByRole("button", { name: "Read again" }));
  expect(await screen.findByRole("button", { name: "Waiting…" })).toBeTruthy();
  now = having({ state: "pending", read_before: true, tracks: [] });
  await act(async () => asked.give([200, { state, reason }]));
  expect(await screen.findByRole("button", { name: words })).toBeTruthy();
  expect(screen.getAllByRole("button", { name: /^(?!Check timing|Watch|Scan now)/ })).toHaveLength(1);
});

const begun: Scan = {
  id: 9,
  root_id: 1,
  root_name: "Films",
  state: "queued",
  started_by: "owner",
  started: null,
  finished: null,
  files_seen: 0,
  added: 0,
  changed: 0,
  missing: 0,
  links_skipped: 0,
  last_folder: null,
  unreadable: [],
  unreadable_total: 0,
  vanished: [],
  vanished_total: 0,
  error: null,
  folders: ["Die Hard (1988)"],
};

test("the folder of a title is scanned, and then the page is asked for again", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  let now = begun;
  let [loaded, checks, downloads] = [0, 0, 0];
  open(
    () => {
      loaded += 1;
      return title;
    },
    {
      "POST /titles/1/scans": () => page(begun),
      "GET /scans/9": () => [200, now],
      "GET /timing-checks": () => {
        checks += 1;
        return page();
      },
      "GET /downloads": () => {
        downloads += 1;
        return page();
      },
    },
  );
  fireEvent.click(await screen.findByRole("button", { name: /^Scan now/ }));
  expect(await screen.findByRole("button", { name: /^Scanning/ })).toBeTruthy();
  const before = [loaded, checks, downloads];
  now = { ...begun, state: "done", added: 2, missing: 1 };
  await pass(3);
  expect(await screen.findByText("Scanned. 2 new files, 1 file gone.")).toBeTruthy();
  expect([loaded, checks, downloads].map((times, place) => times > (before[place] ?? 0))).toEqual([
    true,
    true,
    true,
  ]);
  expect(screen.getByRole("button", { name: /^Scan now/ })).toBeTruthy();
});

test("a scan of a title that fails says why", async () => {
  const failed: Scan = { ...begun, state: "failed", error: "The folder is empty." };
  open(() => title, {
    "POST /titles/1/scans": () => page(begun),
    "GET /scans/9": () => [200, failed],
  });
  fireEvent.click(await screen.findByRole("button", { name: /^Scan now/ }));
  expect(await screen.findByText("The folder is empty.")).toBeTruthy();
});

test("the few newest events lead to all of this title", async () => {
  const event = (id: number) => ({
    ...{
      id,
      at: "2026-12-26T12:00:00Z",
      day: "2026-12-26",
      kind: "replaced",
      reason: null,
      actor: "schedule",
    },
    ...{ file_id: 5, place: null, detail: { type: "video", path: "a.mkv" } },
  });
  const asked: unknown[] = [];
  open(() => title, {
    "GET /activity": ({ query }) => {
      asked.push(query);
      return [200, { items: [1, 2, 3, 4, 5, 6].map(event), total: 1204, skip: 0 }];
    },
  });
  const all = await screen.findByRole("link", { name: "All 1,204" });
  expect(all.getAttribute("href")).toBe("/activity?tab=history&title=1");
  expect(asked).toEqual([{ title: "1", skip: "0", limit: "25" }]);
  expect(within(screen.getByRole("region", { name: "History" })).getAllByRole("listitem")).toHaveLength(5);
});

const BARS = "The bars show when there is text on screen, from the start of the video to its end.";

test("what the bars mean is said once one is drawn, and only then", async () => {
  let answer: ReturnType<typeof lanes> = lanes(lane(8, { problem: "too_slow", cues: [], lines: 0 }));
  open(() => title, { "GET /titles/1/lanes": () => answer });
  const again = await screen.findByRole("button", { name: "Try again" });
  expect(screen.queryByText(BARS)).toBeNull();
  answer = lanes(lane(8));
  fireEvent.click(again);
  expect(await screen.findByText(BARS)).toBeTruthy();
});

test("when work ends the title is loaded again", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  let evaluations = 3;
  let asked = 0;
  open(
    () => {
      asked += 1;
      return title;
    },
    { "GET /progress": () => [200, { ...idle, evaluations }] },
  );
  await screen.findByRole("table");
  await pass(3);
  const before = asked;
  evaluations = 0;
  await pass(5);
  expect(asked).toBe(before + 1);
});

test("a picked profile is followed by the history and the progress", async () => {
  const times = { activity: 0, progress: 0 };
  open(() => title, {
    "GET /activity": () => {
      times.activity += 1;
      return page();
    },
    "GET /progress": () => {
      times.progress += 1;
      return [200, idle];
    },
    "PATCH /titles/1": () => [200, { profile_id: 2, differs: false }],
  });
  const select = await screen.findByRole("combobox", { name: "Profile" });
  await waitFor(() => expect(times).toEqual({ activity: 1, progress: 1 }));
  fireEvent.change(select, { target: { value: "2" } });
  await waitFor(() => expect(times).toEqual({ activity: 2, progress: 2 }));
});
