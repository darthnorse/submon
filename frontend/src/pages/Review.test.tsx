import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Route, Routes, useLocation } from "react-router";
import { expect, test } from "vitest";
import type { Progress, ReviewItem, ReviewTab } from "../api";
import { type Answers, type Asked, later, page, serve, show } from "../test-api";
import Review from "./Review";

const NAMES: Record<string, string> = { en: "English", sv: "Swedish", es: "Spanish", be: "Belarusian" };
const languages = Object.entries(NAMES).map(([code, name]) => ({
  code,
  name,
  name_code: code === "be" ? "bel" : code,
  variants:
    code === "es"
      ? [
          { code: "es", name: "Spanish, region unknown" },
          { code: "es-419", name: "Latin American Spanish" },
        ]
      : [],
  files: 1,
}));
const profile = { id: 1, name: "Family", version: 2, is_default: true, rules: [{ language: "sv" }] };
const idle: Progress = {
  scans: 0,
  waiting: 0,
  probes: 0,
  checks: 0,
  evaluations: 0,
  paused: false,
  running: null,
};
const place = {
  title_id: 4,
  kind: "movie",
  name: "Alien",
  year: 1979,
  season: null,
  episode: null,
  episode_name: null,
  episode_id: null,
} as const;
const subtitle = (values: Partial<ReviewItem>): ReviewItem => ({
  id: 7,
  type: "subtitle",
  root_id: 1,
  root_path: "/media/films",
  path: "Alien (1979)/Alien (1979).srt",
  places: [place],
  form: "full",
  ...values,
});
const video = (values: Partial<ReviewItem>): ReviewItem => ({
  id: 9,
  type: "video",
  root_id: 1,
  root_path: "/media/films",
  path: "Alien (1979)/Alien (1979).mkv",
  places: [],
  ...values,
});

let address = "";
function Address() {
  const { pathname, search } = useLocation();
  address = pathname + search;
  return null;
}
type Items = Partial<Record<ReviewTab, ReviewItem[]>>;
function open(items: () => Items, at = "", more: Answers = {}) {
  const sent = serve({
    "GET /review": ({ query }: Asked) => {
      const all = items();
      const its = all[query.tab as ReviewTab] ?? [];
      const of = (tab: ReviewTab) => all[tab]?.length ?? 0;
      const counts = {
        language: of("language"),
        disagree: of("disagree"),
        unmatched: of("unmatched"),
        names: of("names"),
        unknown_videos: of("unknown_videos"),
        unreadable_videos: of("unreadable_videos"),
      };
      return [200, { items: its, total: its.length, page: 1, pages: 1, counts }];
    },
    "GET /languages": () => page(...languages),
    "GET /profiles": () => page(profile),
    "GET /roots": () => page({ id: 1, name: "Films", kind: "movie", health: "ok" }),
    "GET /servers": () => page({ id: 1, name: "Living room" }),
    "GET /progress": () => [200, idle],
    ...more,
  });
  show(
    <>
      <Address />
      <Routes>
        <Route path="/review" element={<Review />} />
      </Routes>
    </>,
    `/review${at}`,
  );
  return sent;
}
const item = () =>
  screen.findByRole("heading", { level: 2 }).then((name) => name.closest("li") as HTMLElement);

test("it opens at the first tab with something in it, and each tab has its number", async () => {
  open(() => ({ names: [subtitle({ language: "es" })], unknown_videos: [video({}), video({ id: 10 })] }));
  await item();
  expect(address).toBe("/review?tab=names");
  const tabs = within(screen.getByRole("navigation", { name: "To review" })).getAllByRole("link");
  expect(tabs.map(({ textContent }) => textContent)).toEqual([
    "Unknown language 0",
    "Name and text disagree 0",
    "No matching video 0",
    "Suggested names 1",
    "Unknown videos 2",
    "Videos not fully read 0",
  ]);
});

test.each<[ReviewTab, ReviewItem, string[]]>([
  [
    "language",
    subtitle({ reason: "low_confidence" }),
    ["Its text fits no language clearly.", "such as Alien (1979).sv.srt"],
  ],
  [
    "language",
    subtitle({ reason: "too_short", form: "forced", path: "Alien (1979)/Alien (1979).forced.srt" }),
    ["such as Alien (1979).sv.forced.srt"],
  ],
  [
    "language",
    subtitle({ reason: "not_text", form: "sdh", path: "Alien (1979)/Alien (1979).SDH.sup" }),
    ["such as Alien (1979).sv.sdh.sup"],
  ],
  [
    "language",
    subtitle({ reason: "too_short", form: "sdh", path: "Alien (1979)/Alien (1979).cc.srt" }),
    ["such as Alien (1979).sv.sdh.srt"],
  ],
  [
    "language",
    subtitle({
      reason: "close_languages",
      detected: { language: null, reason: "close_languages", confidence: null, runner_up: "be" },
    }),
    ["such as Alien (1979).bel.srt"],
  ],
  // Without a marker that is known, nothing of the name is taken away.
  [
    "language",
    subtitle({ reason: "too_short", path: "The Forced/The Forced.srt" }),
    ["such as The Forced.sv.srt"],
  ],
  ["language", subtitle({ reason: "mixed" }), ["counts for none", "one file for each language"]],
  [
    "disagree",
    subtitle({
      reason: "name_disagrees",
      name_language: "sv",
      detected: { language: "en", reason: "detected", confidence: 1, runner_up: null },
    }),
    ["The name says Swedish, but the text is English.", "change the language in the name"],
  ],
  [
    "disagree",
    subtitle({
      reason: "name_disagrees",
      name_language: "es-419",
      detected: { language: null, reason: "close_languages", confidence: null, runner_up: "en" },
    }),
    ["The name says Latin American Spanish, but the text is English."],
  ],
  ["unmatched", subtitle({ places: [] }), ["No video beside it has this name."]],
  ["unmatched", subtitle({}), ["It may belong to this video", "Alien"]],
  [
    "unmatched",
    subtitle({ places: [place, { ...place, title_id: 5 }] }),
    ["It may belong to one of these videos, but"],
  ],
  [
    "names",
    subtitle({ language: "es", suggestion: { name: "Alien (1979).es.srt", conflict: null } }),
    ["Its text is Spanish, and the name", "Name nowAlien (1979).srt", "SuggestedAlien (1979).es.srt"],
  ],
  [
    "names",
    subtitle({ language: "es", suggestion: { name: "Alien (1979).es.srt", conflict: "taken" } }),
    ["Another subtitle has the suggested name already."],
  ],
  [
    "names",
    subtitle({ language: "es", suggestion: { name: "Alien (1979).es.srt", conflict: "twice" } }),
    ["The same name is suggested for another subtitle too."],
  ],
  ["unknown_videos", video({}), ["Living room does not know this video."]],
  [
    "unreadable_videos",
    video({ state: "failed", message: "moov atom not found" }),
    ["This video could not be read.", "moov atom not found"],
  ],
  ["unreadable_videos", video({ state: "partial" }), ["Only a part of this video could be read."]],
])("%s: what is wrong, and what can be done", async (tab, its, words) => {
  open(() => ({ [tab]: [its] }), `?tab=${tab}`);
  const text = (await item()).textContent;
  await waitFor(() => expect(screen.getByRole("navigation", { name: "Pages" })).toBeTruthy());
  for (const each of words) expect(text).toContain(each);
  const buttons = screen.queryAllByRole("button").map(({ textContent }) => textContent);
  expect(buttons.filter((name) => name?.includes("Read again"))).toHaveLength(
    tab === "unreadable_videos" ? 1 : 0,
  );
  expect(buttons).toHaveLength(tab === "unreadable_videos" ? 1 : 0);
});

test("an episode leads to itself, and a video that is none to where it is listed", async () => {
  const its = { ...place, kind: "series", name: "Show", year: null, season: 0, episode: 3 } as const;
  open(() => ({
    language: [
      subtitle({
        reason: "mixed",
        places: [
          { ...its, episode_name: "Three", episode_id: 31 },
          { ...place, kind: "series", name: "Other" },
        ],
      }),
    ],
  }));
  const link = await screen.findByRole("link", { name: "Show" });
  expect(link.getAttribute("href")).toBe("/library/4?open=0&episodes=31#31");
  expect(screen.getByRole("link", { name: "Other (1979)" }).getAttribute("href")).toBe(
    "/library/4?open=other",
  );
  expect(link.closest("li")?.textContent).toBe("Show, specials, episode 3: Three");
});

test("videos that still wait are not among those that the server does not know", async () => {
  open(() => ({}), "?tab=unknown_videos", { "GET /progress": () => [200, { ...idle, waiting: 3 }] });
  expect(await screen.findByText(/^3 new videos are not listed here/)).toBeTruthy();
  expect(screen.getByText("Nothing to review here so far.")).toBeTruthy();
});

test("an empty tab says that there is nothing to review", async () => {
  open(() => ({}));
  expect(await screen.findByText("Nothing to review here.")).toBeTruthy();
});

test("a video is read again, and the focus stays on the page when it goes from the list", async () => {
  let isThere = true;
  const sent = open(
    () => ({ unreadable_videos: isThere ? [video({ state: "failed" })] : [] }),
    "?tab=unreadable_videos",
    {
      "POST /files/9/retry": () => {
        isThere = false;
        return [200, { state: "queued", reason: null }];
      },
    },
  );
  const button = await screen.findByRole("button", { name: "Read again" });
  button.focus();
  fireEvent.click(button);
  expect(await screen.findByText("Nothing to review here.")).toBeTruthy();
  expect(sent).toHaveLength(1);
  await waitFor(() => expect(document.activeElement?.className).toBe("reason"));
  expect(screen.getByRole("status").textContent).toBe("Alien (1979).mkv: SubMon reads this video next.");
  fireEvent.click(screen.getByRole("link", { name: /^Unknown videos/ }));
  await waitFor(() => expect(screen.getByRole("status").textContent).toBe(""));
});

test("the list does not wait for the profiles, which only give an example", async () => {
  open(() => ({ language: [subtitle({ reason: "too_short" })] }), "", {
    "GET /profiles": () => later().answer,
  });
  expect((await item()).textContent).toContain("Its text is too short to tell the language.");
});

test("a folder that is away is named", async () => {
  open(() => ({ unknown_videos: [video({})] }), "", {
    "GET /roots": () => page({ id: 1, name: "Films", kind: "movie", health: "unavailable" }),
  });
  expect(await screen.findByText(/What is listed from it is from the last scan/)).toBeTruthy();
});
