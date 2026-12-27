import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Route, Routes } from "react-router";
import { expect, test } from "vitest";
import {
  type FileLanguage,
  type Lane,
  queryClient,
  type SubtitleFile,
  type Title,
  type Track,
  type VideoFile,
} from "../api";
import { type Answers, later, page, refusal, serve, show } from "../test-api";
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
  detected: null,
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
    track(1, { kind: "audio", codec: "aac", form: null, is_text: null }),
    track(2, {}),
    track(3, { codec: "hdmv_pgs_subtitle", language: "es-419", tag: "spa", is_text: false }),
  ],
  subtitles: [subtitle(8, "Die Hard (1988)/Die Hard (1988).sv.srt")],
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
    "GET /profiles": () => page(profile(1, "Family"), profile(2, "Kids")),
    "GET /progress": () => [
      200,
      { scans: 0, waiting: 0, probes: 0, checks: 0, evaluations: 0, paused: false, running: null },
    ],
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
  expect(within(row("Danish")).getByText("None was found.")).toBeTruthy();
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
  expect(await screen.findByText("There is a subtitle whose language is not known.")).toBeTruthy();
  expect(screen.getByText("Not checked yet")).toBeTruthy();
  expect(screen.queryByText("Missing")).toBeNull();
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

test("a show has its numbers and its files", async () => {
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
  const files = within(screen.getByRole("table", { name: "Files" }));
  expect(files.getByText("Die Hard (1988).mkv")).toBeTruthy();
  expect(files.getByRole("img", { name: "Danish: missing" })).toBeTruthy();
  expect(queryClient.getQueryCache().find({ queryKey: ["lanes"], exact: false })).toBeUndefined();
});
