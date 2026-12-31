import { cleanup, fireEvent, screen, within } from "@testing-library/react";
import { expect, test } from "vitest";
import type { HistoryEvent } from "../api";
import { show } from "../test-api";
import { EventList } from "./EventList";
import { happened } from "./events";
import { useLongList } from "./parts";

const LANGUAGES: Record<string, string> = { en: "English", sv: "Swedish", he: "עברית" };
const of = (code: string | null) => LANGUAGES[code ?? ""] ?? "";
const names = { of, exact: of };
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
const event = (values: Partial<HistoryEvent>): HistoryEvent => ({
  id: 1,
  at: "2026-12-26T12:00:00Z",
  day: "2026-12-26",
  kind: "added",
  reason: null,
  actor: "schedule",
  file_id: 1,
  place,
  detail: { type: "video", path: "Alien (1979)/Alien (1979).mkv" },
  ...values,
});
function List({ events }: { events: HistoryEvent[] }) {
  const part = { items: events, total: events.length, skip: 0, askedAt: 0 };
  const list = useLongList({ queryKey: ["events"], ask: async () => part }, { size: 25, enabled: false });
  return <EventList list={list} part={part} names={names} />;
}
const list = (...events: HistoryEvent[]) => show(<List events={events} />);
/** What a row says once it is opened. */
function opened(values: Partial<HistoryEvent>) {
  cleanup();
  list(event(values));
  const row = screen.getByRole("listitem");
  fireEvent.click(within(row).getByRole("button"));
  return (row.textContent ?? "").replace(/[\u2068\u2069]/g, "");
}
const profile = { type: "profile", profile_id: 1, name: "Family" };
const spot = (title: string, episode: number) => ({ title, season: 1, episode });

test.each<[Partial<HistoryEvent>, string]>([
  [{}, "New video"],
  [{ detail: { type: "subtitle", path: "a.srt" } }, "New subtitle"],
  [{ kind: "replaced" }, "The video was replaced"],
  [{ kind: "gone", detail: { type: "subtitle", path: "a.srt" } }, "The subtitle is gone"],
  [{ kind: "back" }, "The video is there again"],
  [{ kind: "subtitle_saved", actor: "owner" }, "Subtitle downloaded and saved"],
  [{ kind: "subtitle_undone", actor: "owner" }, "Downloaded subtitle removed again"],
  [{ kind: "subtitle_retimed", actor: "owner" }, "Timing of a subtitle corrected"],
  [{ kind: "subtitle_restored", actor: "owner" }, "Original subtitle put back"],
  [{ kind: "moved", reason: "episode_changed" }, "Is another episode now"],
  [{ kind: "moved", reason: "title_corrected" }, "Belongs to another title now"],
  [
    {
      kind: "renamed",
      detail: { type: "title", from: { name: "Alein", year: 1979 }, to: { name: "Alien", year: 1979 } },
    },
    "Was called \u2068Alein\u2069",
  ],
  [
    {
      kind: "renamed",
      detail: { type: "title", from: { name: "Alien", year: 1978 }, to: { name: "Alien", year: 1979 } },
    },
    "The year was 1978",
  ],
  [
    { kind: "profile_picked", detail: { type: "title", from: [null], to: "Family" } },
    "Profile \u2068Family\u2069 chosen",
  ],
  [
    { kind: "profile_picked", detail: { type: "title", from: ["Family"], to: null } },
    "Follows the profile of its folder again",
  ],
])("%o is told as %s", (values, text) => {
  expect(happened(event(values))).toBe(text);
});

test("a row opens to why, by whom, and the file", () => {
  const text = opened({ kind: "replaced", reason: "size_or_time_changed" });
  expect(text).toContain("another size or time");
  expect(text).toContain("SubMon, in a scan by schedule");
  expect(text).toContain("Alien (1979)/Alien (1979).mkv");
  expect(screen.getByRole("link", { name: "Alien (1979)" }).getAttribute("href")).toBe("/library/4");
  expect(opened({ actor: "owner" })).toContain("SubMon, in a scan that you started");
  expect(opened({ actor: "server", kind: "identified" })).toContain("SubMon, after reading the media server");
});

const episode = {
  ...{ ...place, name: "Show", year: 2015, kind: "series" as const },
  ...{ season: 1, episode: 5, episode_name: "Part 5", episode_id: 105 },
};

test("the name of a row opens the episode, and the rest of the row tells more", () => {
  list(event({ place: episode }));
  const row = screen.getByRole("listitem");
  const link = within(row).getByRole("link", { name: "Show (2015), season 1, episode 5: Part 5" });
  expect(link.getAttribute("href")).toBe("/library/4?open=1&episodes=105#105");
  const button = within(row).getByRole("button", { name: /New video$/ });
  expect(button.contains(link)).toBe(false);
  expect(button.getAttribute("aria-describedby")).toBe(link.parentElement?.id);
  fireEvent.click(button);
  expect(button.getAttribute("aria-expanded")).toBe("true");
  expect(within(row).getAllByRole("link")).toHaveLength(1);
});

test("what is in the library no more has no link", () => {
  list(event({ place: null }));
  expect(screen.queryByRole("link")).toBeNull();
  expect(screen.getByRole("button").textContent).toContain("Alien (1979).mkv");
});

test("what was before and after is told with the names of then", () => {
  const moved = opened({
    kind: "moved",
    reason: "title_changed",
    detail: {
      type: "video",
      path: "a.mkv",
      from: [spot("Alein", 1)],
      to: [spot("Aliens", 2), spot("Aliens", 3)],
    },
  });
  expect(moved).toContain("BeforeAlein, season 1, episode 1");
  expect(moved).toContain("AfterAliens, season 1, episode 2Aliens, season 1, episode 3");
  const corrected = opened({
    kind: "corrected",
    detail: {
      type: "title",
      from: { name: "Alien", year: 1979, imdb_id: "tt1", tmdb_id: null, tvdb_id: null },
      to: { name: "Alien", year: 1980, imdb_id: "tt2", tmdb_id: "7", tvdb_id: null },
    },
  });
  expect(corrected).toContain("Year1979, now 1980");
  expect(corrected).toContain("IMDbtt1, now tt2");
  expect(corrected).toContain("TMDBnone, now 7");
  expect(corrected).not.toContain("TVDB");
  expect(corrected).not.toContain("NameAlien");
});

test("a changed profile and changed settings are told in words", () => {
  const changed = opened({
    kind: "profile_changed",
    actor: "owner",
    place: null,
    detail: {
      ...profile,
      name_before: "Home",
      languages_added: ["he"],
      languages_removed: ["en"],
      order: ["he", "sv"],
      options: { count_picture: false, hearing_impaired: "reject" },
      default_before: null,
    },
  });
  expect(changed).toContain("FamilyProfile changed");
  expect(changed).toContain("Name beforeHome");
  expect(changed).toContain("Addedעברית");
  expect(changed).toContain("RemovedEnglish");
  expect(changed).toContain("New orderעברית, Swedish");
  expect(changed).toContain("Subtitles as picturesdo not count");
  expect(changed).toContain("Subtitles for the hearing impaireddo not count");
  expect(changed).toContain("Used where none is setYesWho");
  expect(changed).toContain("WhoYou");
  const other = opened({
    kind: "profile_changed",
    actor: "owner",
    place: null,
    detail: { ...profile, default_before: "Kids" },
  });
  expect(other).toContain("Used where none is setYes, in place of KidsWho");
  const settings = opened({
    kind: "settings_changed",
    actor: "owner",
    place: null,
    detail: {
      type: "settings",
      from: { schedule: "nightly", probe_workers: 2, paused: false, timing_check: "always", reserve: 20 },
      to: { schedule: "manual", probe_workers: 4, paused: true, timing_check: "never", reserve: 0 },
    },
  });
  expect(settings).toContain("Look for changesEvery night at 04:00, now Only when I ask");
  expect(settings).toContain("Videos read at once2, now 4");
  expect(settings).toContain("PausedNo, now Yes");
  expect(settings).toContain("Downloads to keep for yourself each day20, now 0");
  expect(settings).toContain("Check the timing of downloadsAlways, now Never");
  const folders = opened({
    kind: "profile_folders_changed",
    actor: "owner",
    place: null,
    detail: {
      ...profile,
      added: [{ root_id: 1, root: "Films", folder: "Kids/Old" }],
      removed: [{ root_id: 1, root: "Films", folder: "" }],
    },
  });
  expect(folders).toContain("AddedFilms/Kids/Old");
  expect(folders).toContain("RemovedFilms");
});

test("rows stand under the day of the server, and say when it is another one here", () => {
  list(
    event({ id: 3, at: "2026-12-26T12:00:00Z", day: "2026-12-27" }),
    event({ id: 2, at: "2026-12-26T12:00:00Z", day: "2026-12-26" }),
    event({ id: 1, at: "2026-12-26T11:00:00Z", day: "2026-12-26" }),
  );
  const days = screen.getAllByRole("heading");
  expect(days.map(({ textContent }) => textContent)).toEqual([
    "Sunday, 27 December 2026",
    "Saturday, 26 December 2026",
  ]);
  const times = screen.getAllByRole("listitem").map((row) => row.querySelector("time")?.textContent);
  expect(times[0]).toMatch(/^26 December, \d\d:00$/);
  expect(times[1]).toMatch(/^\d\d:00$/);
});

test("something of a kind that the page does not know well still has its file", () => {
  const text = opened({
    place: null,
    reason: "something_new",
    detail: { type: "video", path: "x/Lost.mkv" },
  });
  expect(text).toContain("Lost.mkv");
  expect(text).not.toContain("something_new");
});

test("a text that the owner moved is told as such", () => {
  const kind = "subtitle_retimed";
  const detail = { type: "subtitle", path: "a.srt", timing: "not_checked", moved: 1.3 };
  expect(opened({ kind, actor: "owner", detail })).toContain("You moved the text 1.3 seconds later.");
});

test("a saved subtitle says what was done to its timing, and against what", () => {
  const detail = { type: "subtitle", path: "a.sv.srt", language: "sv", timing: "corrected" };
  const compared = { compared_with: "audio", offset: -2.5, scale: 1 };
  const kind = "subtitle_saved";
  const said = opened({ kind, actor: "owner", detail: { ...detail, ...compared } });
  expect(said).toContain("Swedish");
  expect(said).toContain(
    "Subtitle timing corrected: moved 2.5 seconds earlier to match the speech in the video.",
  );
  expect(said).not.toContain("Your answer");
  expect(said).not.toContain("In place of");
  expect(opened({ kind, detail: { ...detail, replaced: true } })).toMatch(
    /In place ofOne whose timing could not be confirmed. It was kept.*WhoSubMon/,
  );
  const unsure = {
    ...detail,
    ...compared,
    timing: "unconfirmed",
    offset: null,
    confirmed: "timing_unconfirmed",
  };
  expect(opened({ kind, actor: "owner", detail: unsure })).toContain(
    "You saved it although the timing was not confirmed.",
  );
  // As they were written before there was more to say.
  expect(opened({ kind, actor: "owner", detail })).not.toContain("Timing");
});
