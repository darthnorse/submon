import { focusManager } from "@tanstack/react-query";
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import {
  changeSession,
  type Download,
  type FileLanguage,
  type FoundSubtitle,
  type Provider,
  queryClient,
  type Search,
  type SiteAnswer,
  type VideoFile,
} from "../api";
import {
  type Answer,
  type Answers,
  download,
  later,
  openSubtitles,
  page,
  pass,
  refusal,
  serve,
  show,
  signedIn,
  subVault,
} from "../test-api";
import { baseOf, isRarelyKnown, type Timing, timingSaid } from "./downloads";
import type { LaneAnswer } from "./Lanes";
import { DOWNLOAD_PROBLEMS, whyNotSaved } from "./reasons";
import { VideoDetails } from "./VideoDetails";

const NAMES: Record<string, string> = { en: "English", es: "Spanish", sv: "Swedish", yue: "Cantonese" };
const nameOf = (code: string | null) => NAMES[code ?? ""] ?? `${code}`;
const names = { of: nameOf, exact: nameOf };
const lacking = (code: string): FileLanguage => ({
  language: code,
  required: true,
  status: "missing",
  reason: "none",
  choice: null,
  tracks: [],
  subtitles: [],
  on_server: [],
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
  languages: [lacking("es"), lacking("sv")],
  tracks: [],
  subtitles: [],
  on_server: [],
};
const item = (id: string, values: Partial<FoundSubtitle> = {}): FoundSubtitle => ({
  id,
  release: `Release.${id}`,
  site: "OpenSubtitles.com",
  fit: "other",
  title_only: false,
  language: "es",
  language_name: "Spanish",
  apart: null,
  hearing_impaired: false,
  forced: false,
  machine_translated: false,
  trusted: null,
  downloads: null,
  ...values,
});
const answered = (values: Partial<SiteAnswer> = {}): SiteAnswer => ({
  ...{ id: "opensubtitlescom", name: "OpenSubtitles.com" },
  ...{ left: 7, limit: null, problem: null, retry_at: null },
  ...values,
});
const vault = (values: Partial<SiteAnswer> = {}) =>
  answered({ id: "subvault", name: "SubVault", left: null, ...values });
const found = (items: FoundSubtitle[], values: Partial<Search> = {}): Answer => [
  201,
  {
    id: "s1",
    expires_at: "2026-12-27T13:00:00Z",
    sites: [answered()],
    items,
    ...values,
  },
];
const TIMING: Timing = {
  verdict: "unconfirmed",
  reference: "audio",
  offset: null,
  scale: null,
  suggestion: null,
  too_few_lines: false,
};
const SAVED: Partial<Download> = {
  state: "saved",
  path: "Die Hard (1988)/Die Hard (1988).es.srt",
  ended_at: "2026-12-27T12:01:00Z",
  can_undo: true,
  timing: { ...TIMING, verdict: "corrected", offset: 3, scale: 1 },
};
const lanes: LaneAnswer = {
  data: { items: [], total: 0 },
  error: null,
  isFetching: false,
  refetch: vi.fn(),
};

/** `now` is what the API knows of the downloads. */
function open(
  answers: Answers = {},
  now: { items: Download[] } = { items: [] },
  values: Partial<VideoFile> = {},
) {
  const onAsked = vi.fn(async () => {});
  const sent = serve({
    "GET /providers": () => page(signedIn()),
    "GET /roots": () => page({ id: 1, may_write: true }),
    "GET /profiles": () => page(),
    "GET /downloads": () => page(...now.items),
    "GET /timing-checks": () => page(),
    "POST /files/5/searches": () => found([item("a"), item("b")]),
    "POST /downloads": () => {
      now.items = [download(), ...now.items];
      return [202, download()];
    },
    ...answers,
  });
  const { unmount } = show(
    <VideoDetails
      file={{ ...file, ...values }}
      names={names}
      lanes={lanes}
      isNamed={false}
      onAsked={onAsked}
    />,
  );
  return { sent, now, onAsked, unmount };
}
const button = (name: string | RegExp) => screen.findByRole("button", { name });
const search = async (language = "Spanish") => fireEvent.click(await button(`Search for ${language}`));
const releases = () => [...document.querySelectorAll(".results bdi")].map((each) => each.textContent);
const whys = () =>
  [...document.querySelectorAll(".results li")].map((each) =>
    plain(each.querySelector(".quiet")?.textContent),
  );
const plain = (text: string | null | undefined) => text?.replace(/[\u2068\u2069]/g, "").replace(/\s+/g, " ");
const state = () => plain(document.querySelector(".download")?.textContent);

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true, now: new Date("2026-12-27T12:02:00Z") });
});
afterEach(() => {
  focusManager.setFocused(undefined);
  vi.useRealTimers();
});

test.each<[string, Partial<Provider>, boolean, string, string]>([
  ["no site", { is_on: false, user_name: null }, false, "Turn one on", "/settings/providers"],
  ["no key", { problem: "no_app_key" }, true, "Subtitle providers", "/settings/providers"],
  ["a refused account", { problem: "auth" }, true, "Subtitle providers", "/settings/providers"],
  ["a lost password", { problem: "password_lost" }, true, "Subtitle providers", "/settings/providers"],
  ["no permission", {}, false, "Allow it", "/settings/libraries"],
])("with %s there is one link to the setting, and no button", async (_, values, may_write, name, to) => {
  open({
    "GET /providers": () => page(signedIn(values), subVault()),
    "GET /roots": () => page({ id: 1, may_write }),
  });
  expect((await screen.findByRole("link", { name })).getAttribute("href")).toBe(to);
  expect(screen.queryByRole("button")).toBeNull();
});

test("a video that lacks nothing asks for no site", async () => {
  const asked = vi.fn((): Answer => page(openSubtitles()));
  open({ "GET /providers": asked }, { items: [] }, { languages: [] });
  await screen.findByText("There are none.");
  await pass(1);
  expect(asked).not.toHaveBeenCalled();
});

test("results are one list that says why each stands there, and a name is only text", async () => {
  const markup = '<img src=x onerror="document.title=1"> https://example.com/a';
  const items = [
    item("a", { fit: "file", release: markup }),
    item("b", {
      fit: "release",
      hearing_impaired: true,
      language: "es-419",
      language_name: "Latin American Spanish",
    }),
    item("c", { fit: "source", machine_translated: true, title_only: true }),
    item("d", { release: null }),
  ];
  const { sent } = open({
    "POST /files/5/searches": () => found(items, { sites: [answered({ left: 0, limit: 1000 })] }),
  });
  await search();
  expect(plain((await screen.findByText(/subtitles found/)).textContent)).toBe(
    "4 subtitles found. OpenSubtitles.com says that you have 0 of 1,000 downloads left. Other apps that use your account, such as Bazarr, count too. The number can be wrong, so you can still try.",
  );
  expect(sent[0]?.body).toEqual({ language: "es" });
  expect(releases()).toEqual([markup, "Release.b", "Release.c", "Without a release name"]);
  expect(document.querySelector(".results :is(img, a)")).toBeNull();
  expect(whys()).toEqual([
    "Spanish, same file name as yours",
    "Latin American Spanish, same release as this file, for the hearing impaired",
    "Spanish, same source as this file, machine translated, found by the title alone",
    "Spanish, not known to fit this file",
  ]);
  // The number is wrong at times.
  for (const get of screen.getAllByRole("button", { name: "Get" }))
    expect(get.getAttribute("aria-disabled")).toBeNull();
  fireEvent.click(await button("Close what was found for Spanish"));
  expect(releases()).toEqual([]);
});

test("two of one release name are told apart by their language", async () => {
  const release = "A.Film.2026.WEB-DL-GROUP";
  const latin = { language: "es-419", language_name: "Latin American Spanish" };
  const items = [item("a", { release, fit: "source" }), item("b", { release, fit: "source", ...latin })];
  open({ "POST /files/5/searches": () => found(items) });
  await search();
  await screen.findByText(/subtitles found/);
  expect(whys()).toEqual([
    "Spanish, same source as this file",
    "Latin American Spanish, same source as this file",
  ]);
});

test("a file that the site knows says so, with what others made of it", async () => {
  const items = [
    item("a", { fit: "hash", trusted: true, downloads: 2300 }),
    item("b", { downloads: 1 }),
    item("c", { trusted: true }),
    item("d", { trusted: false, site: "SubVault" }),
  ];
  const { now } = open({ "POST /files/5/searches": () => found(items) });
  await search();
  await screen.findByText(/subtitles found/);
  const lines = [...document.querySelectorAll(".results li")].map((each) =>
    [...each.querySelectorAll(".quiet")].map((line) => line.textContent),
  );
  expect(lines).toEqual([
    ["Made for this file", "OpenSubtitles.com, trusted uploader, downloaded 2,300 times"],
    ["Not known to fit this file", "OpenSubtitles.com, downloaded 1 time"],
    ["Not known to fit this file", "OpenSubtitles.com, trusted uploader"],
    ["Not known to fit this file", "SubVault"],
  ]);
  fireEvent.click(screen.getAllByRole("button", { name: "Get" })[0] as HTMLElement);
  await pass(0.1);
  now.items = [download({ ...SAVED, same_file: true })];
  await pass(1.1);
  expect(state()).toContain("From OpenSubtitles.com: Release.a, made for this file");
});

test.each([
  [7, null, "7 downloads left."],
  [999, 1000, "999 of 1,000 downloads left."],
])("with %s of %s left it says only that", async (left, limit, says) => {
  open({ "POST /files/5/searches": () => found([item("a")], { sites: [answered({ left, limit })] }) });
  await search();
  expect(plain((await screen.findByText(/subtitle found/)).textContent)).toBe(
    `1 subtitle found. OpenSubtitles.com says that you have ${says}`,
  );
});

test("a long list begins with ten, and the rest is one tap away", async () => {
  const items = Array.from({ length: 25 }, (_, n) => item(`${n}`));
  open({ "POST /files/5/searches": () => found(items, { sites: [vault()] }) });
  await search();
  expect((await screen.findByText(/subtitles found/)).textContent).toBe("25 subtitles found.");
  expect(releases()).toHaveLength(10);
  fireEvent.click(await button("Show all 25"));
  expect(releases()).toHaveLength(25);
  expect(document.activeElement).toBe(screen.getAllByRole("button", { name: "Get" })[10]);
});

test("those without a region stand apart where the profile wants one, and are taken with one tap", async () => {
  const items = [item("a", { apart: "region_not_stated", language_name: "Spanish, region not stated" })];
  const { sent } = open({ "POST /files/5/searches": () => found(items) });
  await search();
  expect(await screen.findByRole("heading", { name: "Region not stated" })).toBeTruthy();
  expect(screen.getByText(/your profile still counts/).textContent).toContain("Spanish as missing");
  fireEvent.click(await button("Get"));
  await waitFor(() => expect(sent.at(-1)?.body).toEqual({ search_id: "s1", result_id: "a" }));
});

test("nothing found is not the same as no answer", async () => {
  let answer: Answer = found([]);
  open({ "POST /files/5/searches": () => answer });
  await search();
  expect(plain((await screen.findByText(/has no/)).textContent)).toContain(
    "no Spanish subtitle for this video",
  );
  fireEvent.click(await button(/^Close/));
  answer = refusal(424, "transient", "Unused");
  await search();
  expect((await screen.findByRole("alert")).textContent).toBe(
    "OpenSubtitles.com did not answer properly. Try again in a moment.",
  );
  expect(screen.queryByText(/has no/)).toBeNull();
});

test("a site that did not answer is named above what the others have", async () => {
  let sites = [answered(), vault({ problem: "transient" })];
  let items = [item("a")];
  open({ "POST /files/5/searches": () => found(items, { sites }) });
  await search();
  const said = await screen.findByText(/SubVault did not answer/);
  expect(said.textContent).toBe("SubVault did not answer. These are from the others.");
  const list = document.querySelector(".results") as Element;
  expect(said.compareDocumentPosition(list) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  fireEvent.click(await button(/^Close/));
  items = [];
  sites = [answered(), vault({ problem: "auth", name: "SubDL" })];
  await search();
  expect((await screen.findByText(/SubDL refused/)).textContent).not.toContain("These are");
  expect(screen.getByRole("link", { name: "Subtitle providers" })).toBeTruthy();
  expect(plain(screen.getByText(/have no/).textContent)).toMatch(/^The others have no Spanish subtitle/);
});

test("nothing found at several sites, and what each of them has left", async () => {
  let items: FoundSubtitle[] = [];
  const sites = [answered({ left: 5, limit: 20 }), answered({ id: "b", name: "Other", left: 1 }), vault()];
  open({ "POST /files/5/searches": () => found(items, { sites }) });
  await search();
  expect(plain((await screen.findByText(/None of the sites/)).textContent)).toMatch(
    /^None of the sites has a subtitle in Spanish for this video\./,
  );
  fireEvent.click(await button(/^Close/));
  items = [item("a")];
  await search();
  expect((await screen.findByText(/subtitle found/)).textContent).toBe(
    "1 subtitle found. OpenSubtitles.com says that you have 5 of 20 downloads left. Other says that you have 1 download left.",
  );
});

test("when all of several sites refuse, no single one is named", async () => {
  open({
    "GET /providers": () => page(signedIn(), subVault({ is_on: true })),
    "POST /files/5/searches": () => refusal(424, "transient", "m"),
  });
  await search();
  expect((await screen.findByRole("alert")).textContent).toBe(
    "The subtitle sites did not answer properly. Try again in a moment.",
  );
});

test("a limit says when it ends, and a refused account where to enter it again", async () => {
  const limit = { code: "rate_limit", message: "m", retryable: true, correlation_id: "c" };
  let answer: Answer = [424, { error: { ...limit, retry_at: "2026-12-28T02:00:00Z" } }];
  open({ "POST /files/5/searches": () => answer });
  await search();
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toMatch(
    /^OpenSubtitles.com allows no more for now. Try again .* at \d\d:\d\d\.$/,
  );
  answer = refusal(424, "auth", "m");
  await search("Swedish");
  expect((await screen.findByRole("link", { name: "Subtitle providers" })).getAttribute("href")).toBe(
    "/settings/providers",
  );
});

test("one tap gets it, and the steps are told until it is saved", async () => {
  const waiting = later();
  const { sent, now, onAsked } = open({ "POST /downloads": () => waiting.answer });
  await search();
  const [first] = await screen.findAllByRole("button", { name: "Get" });
  if (!first) throw new Error("no result");
  fireEvent.click(first);
  fireEvent.click(first);
  now.items = [download()];
  await act(async () => waiting.give([202, download()]));
  expect(sent.filter(({ path }) => path === "/downloads")).toHaveLength(1);
  expect(state()).toContain("is fetched as soon as its turn comes");
  expect(releases()).toEqual([]);
  expect(screen.queryByRole("button", { name: "Search for Spanish" })).toBeNull();
  expect(screen.getByRole("button", { name: "Search for Swedish" })).toBeTruthy();
  for (const [step, words] of [
    ["fetching", "Fetching the Spanish subtitle…"],
    ["checking", "Checking it."],
    ["saving", "Saving it beside the video…"],
  ] as const) {
    now.items = [download({ state: step })];
    await pass(1.1);
    expect(state()).toContain(words);
  }
  expect(screen.queryByRole("button", { name: "Discard" })).toBeNull();
  expect(onAsked).not.toHaveBeenCalled();
  now.items = [download(SAVED)];
  await pass(1.1);
  expect(state()).toMatch(/^Saved today at \d\d:\d\d as Die Hard \(1988\)\.es\.srt/);
  expect(state()).toContain("moved 3.0 seconds later to match the speech in the video.");
  expect(onAsked).toHaveBeenCalledTimes(1);
});

test("it is asked again only while a download goes on, and only for a page that is seen", async () => {
  const asked = vi.fn();
  const now = { items: [download({ state: "checking" })] };
  open(
    {
      "GET /downloads": () => {
        asked();
        return page(...now.items);
      },
    },
    now,
  );
  await waitFor(() => expect(state()).toContain("Checking"));
  await pass(3.1);
  expect(asked.mock.calls.length).toBeGreaterThanOrEqual(3);
  act(() => focusManager.setFocused(false));
  await pass(1.1);
  const before = asked.mock.calls.length;
  await pass(5);
  expect(asked).toHaveBeenCalledTimes(before);
  now.items = [download(SAVED)];
  act(() => focusManager.setFocused(true));
  await pass(1.1);
  expect(state()).toContain("Saved");
  const after = asked.mock.calls.length;
  await pass(10);
  expect(asked).toHaveBeenCalledTimes(after);
});

const unsure = TIMING;
const likely: Timing = { ...TIMING, suggestion: { offset: 3, scale: 1, is_used: false } };
const looksLike = (language: string | null, reason: NonNullable<Download["detected"]>["reason"]) => ({
  ...{ language, reason, confidence: 0.9, runner_up: null },
});

test.each<[string, Partial<Download>, string[]]>([
  [
    "another language",
    { question: "other_language", detected: looksLike("en", "detected") },
    ["The text looks like English, not Spanish."],
  ],
  [
    "another language, and the timing",
    { question: "other_language", detected: looksLike("en", "detected"), timing: unsure },
    ["looks like English", "could not confirm that the timing matches the speech in the video"],
  ],
  [
    "several languages",
    { question: "mixed_languages", detected: looksLike(null, "mixed") },
    ["The text is in more than one language, not only in Spanish."],
  ],
  [
    "the timing",
    { question: "timing_unconfirmed", timing: unsure },
    [
      "could not confirm that the timing matches the speech in the video",
      "Watch shows whether the text comes at the right moment. If you save it, you can undo it.",
    ],
  ],
])("a question about %s is asked in words, with an answer for each button", async (_, values, words) => {
  const now = { items: [download({ state: "asking", ...values })] };
  const { sent } = open(
    {
      "POST /downloads/3/answer": ({ body }) => {
        now.items = [
          body.answer === "save"
            ? download({ state: "saving" })
            : download({ state: "refused", error: "discarded" }),
        ];
        return [200, now.items[0]];
      },
    },
    now,
  );
  await button("Watch");
  fireEvent.click(await button("Discard"));
  for (const each of words) expect(state()).toContain(each);
  expect(state()).not.toMatch(/in sync|synced/i);
  await waitFor(() => expect(state()).toContain("No Spanish subtitle was saved. You discarded it."));
  expect(sent.map(({ body }) => body)).toEqual([{ answer: "discard" }]);
  expect(document.activeElement?.textContent).toContain("You discarded it.");
});

test("saving it anyway is told to the API, and an answer that comes too late is explained", async () => {
  const now = { items: [download({ state: "asking", question: "timing_unconfirmed", timing: unsure })] };
  const { sent } = open(
    {
      "POST /downloads/3/answer": () => {
        now.items = [download({ state: "refused", error: "discarded" })];
        return refusal(409, "nothing_asked", "SubMon does not wait for an answer any more.");
      },
    },
    now,
  );
  fireEvent.click(await button("Save it anyway"));
  expect((await screen.findByRole("alert")).textContent).toContain("does not wait");
  expect(sent[0]?.body).toEqual({ answer: "save" });
  expect(state()).toContain("You discarded it.");
});

test("a likely correction is a choice of its own, which is told as a guess", async () => {
  const now = { items: [download({ state: "asking", question: "timing_unconfirmed", timing: likely })] };
  const used = { ...likely, suggestion: { offset: 3, scale: 1, is_used: true } };
  const { sent } = open(
    {
      "POST /downloads/3/answer": () => {
        now.items = [download({ ...SAVED, question: "timing_unconfirmed", timing: used })];
        return [200, now.items[0]];
      },
    },
    now,
  );
  const save = await button("Save with this correction");
  expect([...document.querySelectorAll(".download button")].map((each) => plain(each.textContent))).toEqual([
    "Watch",
    "Save with this correction",
    "Save it as it is",
    "Discard",
  ]);
  expect(save.className).not.toContain("primary");
  expect(state()).toContain("moves the text 3.0 seconds later");
  expect(state()).toContain("some lines may stay wrong");
  expect(state()).not.toContain("timing corrected");
  fireEvent.click(save);
  await waitFor(() => expect(state()).toContain("Saved"));
  expect(sent[0]?.body).toEqual({ answer: "save_corrected" });
  expect(state()).toContain("Subtitle timing corrected as you chose: moved 3.0 seconds later.");
  expect(state()).not.toContain("could not confirm");
});

test("after a day a saved one is a single line, and one that asks is not", async () => {
  const old = "2026-12-20T12:01:00Z";
  open({}, { items: [download({ ...SAVED, ended_at: old })] });
  const line = await screen.findByText(/^Saved by SubMon .*Details$/);
  const details = line.closest("details");
  expect(details?.open).toBe(false);
  expect(details?.textContent).toContain("Undo");
  cleanup();
  open({}, { items: [download({ state: "asking", question: "timing_unconfirmed", asked_at: old })] });
  await button("Discard");
  expect(document.querySelector("details")).toBeNull();
});

test("what waits says for what, and can be discarded", async () => {
  const now = { items: [download({ retry_at: "2026-12-28T02:00:00Z" })] };
  open({}, now);
  await waitFor(() => expect(state()).toMatch(/goes on by itself .* at \d\d:\d\d\./));
  expect(screen.getByRole("button", { name: "Discard" })).toBeTruthy();
  now.items = [download({ state: "saving", error: "folder_away", can_discard: true })];
  await pass(5.1);
  expect(state()).toContain("keeps the Spanish subtitle for a day");
  expect(screen.getByRole("button", { name: "Discard" })).toBeTruthy();
});

test("while the folder is away, its download is still told", async () => {
  open(
    {},
    { items: [download({ state: "checking", error: "folder_away" })] },
    { root_health: "unavailable" },
  );
  await waitFor(() => expect(state()).toContain("goes on by itself once the disk or share is back"));
});

test("an undo removes it, and a refusal leaves it as it is", async () => {
  const reason = "The file was changed or removed after SubMon saved it, so it stays as it is.";
  let answer: Answer = refusal(409, "changed_since", reason);
  const now = { items: [download(SAVED)] };
  const { onAsked } = open({ "POST /downloads/3/undo": () => answer }, now);
  fireEvent.click(await button("Undo"));
  expect((await screen.findByRole("alert")).textContent).toBe(reason);
  expect(state()).toContain("Saved");
  now.items = [download({ ...SAVED, state: "undone", can_undo: false })];
  answer = [200, now.items[0]];
  fireEvent.click(await button("Undo"));
  await waitFor(() => expect(state()).toContain("Undone. Die Hard (1988).es.srt was removed."));
  expect(onAsked).toHaveBeenCalledTimes(1);
  expect(await button("Search for Spanish")).toBeTruthy();
});

test("a result that was refused leaves the others to choose from", async () => {
  const { now } = open();
  await search();
  fireEvent.click((await screen.findAllByRole("button", { name: "Get" }))[0] as HTMLElement);
  await waitFor(() => expect(state()).toContain("fetched"));
  now.items = [download({ state: "refused", error: "web_page" })];
  await pass(1.1);
  expect(state()).toContain("No Spanish subtitle was saved. OpenSubtitles.com sent a web page");
  expect(releases()).toEqual(["Release.a", "Release.b"]);
});

test("results that are too old are searched for again", async () => {
  const { sent } = open({ "POST /downloads": () => refusal(410, "search_again", "m") });
  await search();
  fireEvent.click((await screen.findAllByRole("button", { name: "Get" }))[0] as HTMLElement);
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toContain("These results are too old.");
  fireEvent.click(within(alert).getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(sent.map(({ path }) => path).at(-1)).toBe("/files/5/searches"));
  await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
});

test("only the last download of a language is told, and none that failed once it is there", async () => {
  const items = [
    download({ id: 9, language: "sv", language_name: "Swedish", state: "failed", error: "transient" }),
    download({ id: 8, language: "es-419", language_name: "Latin American Spanish", ...SAVED }),
    download({ id: 7, state: "failed", error: "unexpected" }),
  ];
  const there: FileLanguage = { ...lacking("sv"), status: "embedded", reason: "present", choice: "sv" };
  open({}, { items }, { languages: [lacking("es"), there] });
  await waitFor(() => expect(state()).toContain("Saved"));
  expect(document.querySelectorAll(".download")).toHaveLength(1);
});

test("a newer download hides neither an open question nor the undo of what was saved", async () => {
  const items = [
    download({ id: 9, state: "refused", error: "name_taken" }),
    download({ id: 8, ...SAVED }),
    download({ id: 7, state: "asking", question: "timing_unconfirmed", timing: unsure }),
    download({ id: 6, ...SAVED }),
    download({ id: 5, state: "failed", error: "unexpected" }),
  ];
  open({}, { items });
  await waitFor(() => expect(document.querySelectorAll(".download")).toHaveLength(3));
  expect(state()).toContain("There is a file with the name");
  // Of two with the same name, only the last one can still be there.
  expect(screen.getAllByRole("button", { name: "Undo" })).toHaveLength(1);
  expect(screen.getByRole("button", { name: "Save it anyway" })).toBeTruthy();
});

const results = () => plain(document.querySelector(".results")?.textContent);
const bySearch = ({ body }: { body: Record<string, unknown> }) =>
  found([item(`${body.language}`)], { id: `${body.language}` });

test("a language that is saved leaves the results of another open", async () => {
  const now = { items: [download({ state: "checking" })] };
  open({ "POST /files/5/searches": bySearch }, now);
  await search("Swedish");
  await waitFor(() => expect(results()).toContain("Release.sv"));
  now.items = [download(SAVED)];
  await pass(1.1);
  expect(state()).toContain("Saved");
  expect(results()).toContain("Release.sv");
});

test("why one was not fetched is told at its own language", async () => {
  const { answer, give } = later();
  open({ "POST /files/5/searches": bySearch, "POST /downloads": () => answer });
  await search();
  fireEvent.click(await button("Get"));
  await search("Swedish");
  await waitFor(() => expect(results()).toContain("Release.sv"));
  await act(async () => give(refusal(410, "search_again", "m")));
  const alert = await screen.findByRole("alert");
  expect(alert.closest("li")?.querySelector(".results")).toBeNull();
  fireEvent.click(within(alert).getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(results()).toContain("Release.es"));
});

test("when the answer to Get is lost, what became of it is looked at before the next", async () => {
  const looked = later();
  const now = { items: [] as Download[] };
  let isLost = false;
  const { sent } = open(
    {
      "GET /downloads": () => (isLost ? looked.answer : page(...now.items)),
      "POST /downloads": () => {
        isLost = true;
        throw new TypeError("network");
      },
    },
    now,
  );
  await search();
  const [get] = await screen.findAllByRole("button", { name: "Get" });
  if (!get) throw new Error("no result");
  fireEvent.click(get);
  await pass(1);
  fireEvent.click(get);
  await act(async () => looked.give(page(download())));
  expect(state()).toContain("fetched as soon as its turn comes");
  expect(screen.queryByRole("alert")).toBeNull();
  expect(sent.filter(({ path }) => path === "/downloads")).toHaveLength(1);
});

test.each([
  ["a refusal", () => refusal(409, "video_changed", "m"), {}, true],
  [
    "a lost answer, with another result",
    () => Promise.reject(new TypeError("network")),
    { release: "Else" },
    true,
  ],
  ["a lost answer, with this result", () => Promise.reject(new TypeError("network")), {}, false],
  ["a server error, with this result", () => refusal(500, "internal_error", "m"), {}, false],
])("after %s, only a download of the same result is taken for it", async (_, answer, values, isTold) => {
  const now = { items: [] as Download[] };
  open(
    {
      "POST /downloads": () => {
        now.items = [download({ release: "Release.a", ...values })];
        return answer();
      },
    },
    now,
  );
  await search();
  fireEvent.click((await screen.findAllByRole("button", { name: "Get" }))[0] as HTMLElement);
  await pass(1);
  if (isTold) expect(await screen.findByRole("alert")).toBeTruthy();
  else {
    await waitFor(() => expect(state()).toContain("fetched as soon as its turn comes"));
    expect(screen.queryByRole("alert")).toBeNull();
  }
});

test("while the downloads cannot be read, that is said and none can be begun", async () => {
  let answer: Answer = refusal(500, "unexpected", "SubMon had a problem.");
  const { sent } = open({ "GET /downloads": () => answer });
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toContain("SubMon had a problem.");
  expect(screen.queryByRole("button", { name: "Search for Spanish" })).toBeNull();
  answer = page();
  fireEvent.click(within(alert).getByRole("button", { name: "Try again" }));
  await search();
  await screen.findAllByRole("button", { name: "Get" });
  answer = refusal(500, "unexpected", "SubMon had a problem.");
  await act(() => queryClient.refetchQueries({ queryKey: ["downloads", 5] }));
  await screen.findByRole("alert");
  fireEvent.click(screen.getAllByRole("button", { name: "Get" })[0] as HTMLElement);
  await pass(0.1);
  expect(sent.map(({ path }) => path)).toEqual(["/files/5/searches"]);
});

test("an answer about a download that comes after signing out is not kept", async () => {
  const { answer, give } = later();
  open({ "POST /downloads": () => answer });
  await search();
  fireEvent.click((await screen.findAllByRole("button", { name: "Get" }))[0] as HTMLElement);
  await pass(0.1);
  act(() => changeSession({ state: "signed_out" }));
  await act(async () => give([202, download({ path: "secret" })]));
  await pass(0.1);
  expect(
    JSON.stringify(
      queryClient
        .getQueryCache()
        .getAll()
        .map(({ state }) => state.data),
    ),
  ).not.toContain("secret");
});

test("a related language is only told where SubMon asked about it", async () => {
  const its = {
    language: "hr",
    language_name: "Croatian",
    detected: { ...looksLike(null, "close_languages"), runner_up: "bs" },
  };
  const now = { items: [download({ ...SAVED, ...its })] };
  const { unmount } = open({}, now);
  await waitFor(() => expect(state()).toContain("Saved"));
  expect(state()).not.toContain("looks like");
  unmount();
  open({}, { items: [download({ ...SAVED, ...its, question: "other_language" })] });
  await waitFor(() => expect(state()).toContain("The text looks like bs, not Croatian."));
});

test("a file in an unknown language takes the search from no language that is not there", async () => {
  const unknown = (code: string, reason: FileLanguage["reason"]): FileLanguage => ({
    ...lacking(code),
    status: "unknown",
    reason,
  });
  open(
    {},
    { items: [] },
    { languages: [unknown("es", "language_unknown"), unknown("sv", "language_unknown")] },
  );
  expect(await button("Search for Spanish")).toBeTruthy();
  expect(await button("Search for Swedish")).toBeTruthy();
});

test("what SubMon still has to read is not searched for", async () => {
  const unread: FileLanguage = { ...lacking("sv"), status: "unknown", reason: "not_read" };
  open({}, { items: [] }, { state: "pending", languages: [lacking("es"), unread] });
  await button("Search for Spanish");
  expect(screen.queryByRole("button", { name: "Search for Swedish" })).toBeNull();
});

test("every way to end has a sentence that ends", () => {
  for (const text of Object.values(DOWNLOAD_PROBLEMS)) expect(text).toMatch(/^([A-Z]|\{site\}).*\.$/);
  expect(whyNotSaved("busy", null, undefined, "SubMon is busy.")).toBe("SubMon is busy.");
});

test("the timing is told with what it was compared with", () => {
  const timing: Timing = {
    ...TIMING,
    ...{ verdict: "corrected", reference: "subtitle", offset: 3.04, scale: 1 },
  };
  const ending = " to match the subtitles built into the video.";
  expect(timingSaid(timing)).toBe(`Subtitle timing corrected: moved 3.0 seconds later${ending}`);
  expect(timingSaid({ ...timing, offset: -1.26, scale: 1.0427 })).toBe(
    `Subtitle timing corrected: moved 1.3 seconds earlier and adjusted in speed${ending}`,
  );
  expect(timingSaid({ ...timing, offset: 0.01 })).toBe(
    "Subtitle timing corrected to match the subtitles built into the video.",
  );
  expect(timingSaid({ ...timing, verdict: "already_synced" })).toBe(
    "Timing checked: it matches the subtitles built into the video.",
  );
  expect(timingSaid({ ...TIMING, reference: null, verdict: "not_checked" })).toBe(
    "Timing not checked when it was saved.",
  );
  expect(timingSaid({ ...TIMING, reference: null, verdict: "not_checked", moved: 1.3 })).toBe(
    "You moved the text 1.3 seconds later.",
  );
  expect(timingSaid({ ...TIMING, moved: -0.4 })).toMatch(
    /could not confirm .* You moved the text 0\.4 seconds earlier\.$/,
  );
  expect(timingSaid({ ...TIMING, reference: null })).toBe(
    "SubMon found nothing in the video to compare the timing with.",
  );
  const suggestion = { offset: -2.41, scale: 0.999, is_used: true, like_another: true };
  expect(timingSaid({ ...TIMING, suggestion })).toBe(
    "Subtitle timing corrected: moved 2.4 seconds earlier and adjusted in speed, as for another episode of the same release.",
  );
  expect(timingSaid({ ...TIMING, reference: null, too_few_lines: true })).toBe(
    "The timing could not be confirmed, as this subtitle has too few lines for that.",
  );
});

test("a language that servers may not know is told before and after it is taken", async () => {
  expect(["yue", "haw", "sh"].every(isRarelyKnown)).toBe(true);
  expect(["es", "es-419", "zh-Hans", "am"].some(isRarelyKnown)).toBe(false);
  expect(baseOf("zh-Hans")).toBe("zh");
  const its = { language: "yue", language_name: "Cantonese" };
  const { now } = open(
    { "POST /files/5/searches": () => found([item("a", its)]) },
    { items: [] },
    { languages: [lacking("yue")] },
  );
  await search("Cantonese");
  expect(await screen.findByText(/may not show the name of this language/)).toBeTruthy();
  fireEvent.click(await button("Get"));
  now.items = [download({ ...SAVED, ...its })];
  await pass(1.1);
  expect(state()).toContain("may not show the name of this language");
});
