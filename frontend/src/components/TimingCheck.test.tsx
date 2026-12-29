import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { TimingCheck as Check, SubtitleFile, Track, VideoFile } from "../api";
import { type Answers, page, pass, refusal, serve, show, signedIn } from "../test-api";
import type { Timing } from "./downloads";
import { isOff } from "./downloads";
import { CHECK_PROBLEMS } from "./reasons";
import { VideoDetails } from "./VideoDetails";

const beside = (id: number, name: string, values: Partial<SubtitleFile> = {}): SubtitleFile => ({
  id,
  path: `Alien (1979)/${name}`,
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
const file: VideoFile = {
  id: 5,
  root_id: 1,
  root_name: "Films",
  root_path: "/media/films",
  root_health: "ok",
  path: "Alien (1979)/Alien (1979).mkv",
  size: 24_800_000_000,
  modified: "2026-12-01T00:00:00Z",
  missing_since: null,
  duration: 7020,
  state: "ok",
  read_before: false,
  message: null,
  profile: { id: 1, name: "Family" },
  profile_source: "default",
  languages: [
    {
      language: "sv",
      required: true,
      status: "external",
      reason: "present",
      choice: "sv",
      tracks: [],
      subtitles: [8],
      on_server: [],
    },
  ],
  tracks: [],
  subtitles: [beside(8, "Alien (1979).sv.srt")],
  on_server: [],
};
const TIMING: Timing = {
  verdict: "corrected",
  reference: "subtitle",
  offset: 3,
  scale: 1,
  suggestion: null,
  too_few_lines: false,
};
const LIKELY: Timing = {
  ...TIMING,
  verdict: "unconfirmed",
  reference: "audio",
  offset: null,
  scale: null,
  suggestion: { offset: -2, scale: 1, is_used: false },
};
const check = (state: Check["state"], values: Partial<Check> = {}): Check => ({
  id: 3,
  file_id: 5,
  subtitle_id: 8,
  path: "Alien (1979)/Alien (1979).sv.srt",
  state,
  timing: null,
  error: null,
  asked_at: "2026-12-27T12:00:00Z",
  ended_at: null,
  is_active: ["waiting", "checking", "correcting"].includes(state),
  can_correct: false,
  can_undo: state === "corrected",
  ...values,
});
const off = (values: Partial<Check> = {}) => check("done", { timing: TIMING, can_correct: true, ...values });

function open(items: Check[], answers: Answers = {}, values: Partial<VideoFile> = {}, may_write = true) {
  const now = { items };
  const onAsked = vi.fn(async () => {});
  const sent = serve({
    "GET /providers": () => page(signedIn()),
    "GET /roots": () => page({ id: 1, may_write }),
    "GET /profiles": () => page(),
    "GET /downloads": () => page(),
    "GET /timing-checks": () => page(...now.items),
    ...answers,
  });
  const nameOf = (code: string | null) => (code === "sv" ? "Swedish" : `${code}`);
  const lanes = { data: { items: [], total: 0 }, error: null, isFetching: false, refetch: vi.fn() };
  show(
    <VideoDetails
      file={{ ...file, ...values }}
      names={{ of: nameOf, exact: nameOf }}
      lanes={lanes}
      isNamed={false}
      onAsked={onAsked}
    />,
  );
  return { now, sent, onAsked };
}
const button = (name: RegExp) => screen.findByRole("button", { name });
const plain = (text: string | null | undefined) => text?.replace(/[\u2068\u2069]/g, "").replace(/\s+/g, " ");
const said = () => plain(document.querySelector(".timing")?.textContent);

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true, now: new Date("2026-12-27T12:02:00Z") });
});
afterEach(() => {
  vi.useRealTimers();
});

test("each text beside the video has a button that names its file, and nothing else has", async () => {
  const subtitles = [
    beside(8, "Alien (1979).sv.srt"),
    beside(9, "Alien (1979).en.srt", { match: "uncertain" as SubtitleFile["match"] }),
    beside(10, "Alien (1979).sv.sup", { is_text: false }),
  ];
  open([], {}, { subtitles });
  await screen.findAllByRole("button", { name: /Check timing of/ });
  expect(
    screen.getAllByRole("button", { name: /Check timing/ }).map((each) => plain(each.textContent)),
  ).toEqual(["Check timing of Alien (1979).sv.srt", "Check timing of Alien (1979).en.srt"]);
});

test("a text inside the video can be watched when SubMon can read it", async () => {
  const track = (index: number, language: string, is_text: boolean, is_readable: boolean) =>
    ({
      index,
      kind: "subtitle",
      codec: "x",
      language,
      tag: null,
      title: null,
      form: "full",
      is_text,
      is_readable,
    }) as Track;
  const tracks = [track(2, "sv", true, true), track(3, "en", false, false), track(4, "da", true, false)];
  open([], {}, { subtitles: [], tracks });
  fireEvent.click(await button(/^Watch \W*Swedish\W* inside the video$/));
  await screen.findByRole("heading", { name: /^Watch the \W*Swedish\W* subtitle inside the video$/ });
  expect(screen.queryByRole("button", { name: /^Check timing/ })).toBeNull();
  expect(screen.getAllByRole("button", { name: /^Watch/ })).toHaveLength(1);
});

test("each text beside the video can be watched, and is told as moved after that", async () => {
  const subtitles = [beside(8, "Alien (1979).sv.srt"), beside(10, "Alien (1979).sv.sup", { is_text: false })];
  const moved = { ...TIMING, verdict: "not_checked", reference: null, offset: null, moved: 1.3 } as const;
  const answers: Answers = {
    "GET /files/5/subtitles/8/text": () => [
      200,
      { sha256: "a", found: [], corrected: null, check_id: null, video_version: 1, can_move: true },
    ],
    "POST /files/5/clips": () => refusal(404, "not_found", "No."),
  };
  const { now, onAsked } = open(
    [],
    {
      ...answers,
      "POST /files/5/subtitles/8/move": () => {
        now.items = [check("corrected", { timing: moved })];
        return [200, now.items[0]];
      },
    },
    { subtitles },
  );
  await button(/^Watch/);
  expect(screen.getAllByRole("button", { name: /^Watch/ })).toHaveLength(1);
  fireEvent.click(await button(/^Watch/));
  fireEvent.click(await button(/^1 s later/));
  fireEvent.click(await button(/^Correct the timing/));
  await waitFor(() =>
    expect(said()).toMatch(/^Corrected\. You moved the text 1\.3 seconds later\. The original is kept\./),
  );
  expect(document.querySelector("dialog")).toBeNull();
  expect(document.activeElement).toBe(document.querySelector(".timing [role=status]"));
  await waitFor(() => expect(onAsked).toHaveBeenCalled());
});

test.each<[Timing, RegExp]>([
  [
    { ...TIMING, moved: -0.4 },
    /the text was moved 3.0 seconds later. You moved the text 0.4 seconds earlier./,
  ],
  [
    { ...LIKELY, moved: 0 },
    /moved 2.0 seconds earlier. This correction is likely, but not certain, so some lines may stay wrong. The original/,
  ],
])("a correction that the owner watched: %o", async (timing, words) => {
  open([check("corrected", { timing })]);
  await waitFor(() => expect(said()).toMatch(words));
});

test("a subtitle that is older than its video says so until its timing was checked", async () => {
  const older = { subtitles: [beside(8, "Alien (1979).sv.srt", { older_than_video: true })] };
  const { now } = open([], { "POST /files/5/timing-checks": () => [202, check("waiting")] }, older);
  const words = "The video was replaced after this subtitle came, so the timing may no longer fit.";
  expect(await screen.findByText(words)).toBeTruthy();
  now.items = [off()];
  fireEvent.click(await button(/Check timing/));
  await waitFor(() => expect(screen.queryByText(words)).toBeNull());
});

const CUT_OFF = check("failed", { error: "unfinished_changes" });
test.each([
  ["a change that goes on", check("correcting"), /^Correcting the times/, false],
  ["a change that was cut off", CUT_OFF, /in a file with a hidden name/, false],
  ["a correction", check("corrected", { timing: TIMING }), /The original is kept/, true],
])("%s is told although its subtitle is gone", async (_, its, words, canUndo) => {
  open([its], {}, { subtitles: [] });
  await screen.findByText(words);
  expect(screen.getByText("There are none.")).toBeTruthy();
  expect(plain(document.querySelector(".checked-files")?.textContent)).toContain("Alien (1979).sv.srt");
  expect(screen.queryByRole("button", { name: /Check timing/ })).toBeNull();
  expect(screen.queryAllByRole("button", { name: /^Undo/ })).toHaveLength(canUndo ? 1 : 0);
});

test("of a subtitle that is gone, an answer alone is not told", async () => {
  const asked = vi.fn(() => page(off(), check("undone", { id: 2 })));
  open([], { "GET /timing-checks": asked }, { subtitles: [] });
  await waitFor(() => expect(asked).toHaveBeenCalled());
  await pass(1);
  expect(document.querySelector(".checked-files")).toBeNull();
});

test("a likely correction still reads as likely after it was used", async () => {
  const suggestion = { offset: -2, scale: 1, is_used: true };
  open([check("corrected", { timing: { ...LIKELY, suggestion } })]);
  await screen.findByText(/^Corrected/);
  expect(said()).toContain(
    "the text was moved 2.0 seconds earlier. This correction is likely, but not certain, so some lines may stay wrong.",
  );
});

test.each([
  ["a lost connection", () => Promise.reject(new TypeError("network"))],
  ["an error of the server", () => refusal(500, "internal_error", "Something went wrong.")],
])("after %s it is looked at what became of it", async (_, answer) => {
  const { now } = open([off()], {
    "POST /timing-checks/3/correct": () => {
      now.items = [check("corrected", { timing: TIMING })];
      return answer();
    },
  });
  fireEvent.click(await button(/^Correct it/));
  await screen.findByText(/^Corrected/);
  await button(/^Undo/);
});

test("when it is not known whether SubMon may save, that is said, with a way to try again", async () => {
  let answer = refusal(500, "internal_error", "Something went wrong.");
  open([off()], { "GET /roots": () => answer });
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toContain("could not tell whether it may change files in this library folder");
  expect(screen.queryByRole("button", { name: /^Correct it/ })).toBeNull();
  answer = page({ id: 1, may_write: true });
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await button(/^Correct it/);
  expect(screen.queryByRole("alert")).toBeNull();
});

test("while a corrected text is not read again, its language is the one it had", async () => {
  const again = { state: "pending", language: null, language_before: "sv", reason: "pending" } as const;
  open([], {}, { subtitles: [beside(8, "Alien (1979).sv.srt", again)] });
  await button(/Check timing/);
  expect(screen.queryByText("Unknown language")).toBeNull();
  expect(screen.getByRole("rowheader", { name: /^Swedish/ })).toBeTruthy();
});

test("from the button to a corrected file and back", async () => {
  const { now, sent, onAsked } = open([], {
    "POST /files/5/timing-checks": () => {
      now.items = [check("waiting")];
      return [202, check("waiting")];
    },
    "POST /timing-checks/3/correct": () => {
      now.items = [check("corrected", { timing: TIMING, ended_at: "2026-12-27T12:01:00Z" })];
      return [200, now.items[0]];
    },
    "POST /timing-checks/3/undo": () => {
      now.items = [check("undone", { ended_at: "2026-12-27T12:01:00Z" })];
      return [200, now.items[0]];
    },
  });
  fireEvent.click(await button(/Check timing/));
  await screen.findByText(/as soon as its turn comes/);
  expect(sent).toEqual([{ method: "POST", path: "/files/5/timing-checks", body: { subtitle_id: 8 } }]);
  expect(screen.queryByRole("button", { name: /Check timing/ })).toBeNull();
  now.items = [check("checking")];
  await screen.findByText(/takes minutes for a large one/);
  now.items = [off()];
  await screen.findByText(
    "The text comes 3.0 seconds too early, compared with the subtitles built into the video.",
  );
  expect(said()).toContain(
    "A correction moves the text 3.0 seconds later. The text stays as it is. SubMon keeps the original, so you can undo it.",
  );
  expect(onAsked).not.toHaveBeenCalled();
  fireEvent.click(await button(/^Correct it/));
  await screen.findByText(/^Corrected .*: the text was moved 3\.0 seconds later\. The original is kept\.$/);
  await waitFor(() => expect(onAsked).toHaveBeenCalledTimes(1));
  fireEvent.click(await button(/^Undo/));
  await screen.findByText(/^Undone today at .*\. The original subtitle is back\.$/);
  await waitFor(() => expect(onAsked).toHaveBeenCalledTimes(2));
  await button(/Check timing/);
});

test.each<[string, Partial<Timing>, string]>([
  [
    "fits",
    { verdict: "already_synced", offset: null },
    "Timing checked: it matches the subtitles built into the video.",
  ],
  [
    "no clear answer",
    { verdict: "unconfirmed", reference: "audio", offset: null },
    "SubMon could not confirm that the timing matches the speech in the video.",
  ],
  [
    "nothing to compare with",
    { verdict: "unconfirmed", reference: null, offset: null },
    "SubMon found nothing in the video to compare the timing with.",
  ],
  [
    "too few lines",
    { verdict: "unconfirmed", reference: null, offset: null, too_few_lines: true },
    "The timing could not be confirmed, as this subtitle has too few lines for that.",
  ],
])("%s: that is said, and nothing can be corrected", async (_, timing, words) => {
  open([check("done", { timing: { ...TIMING, ...timing } })]);
  await screen.findByText(words);
  await button(/Check timing/);
  expect(screen.queryByRole("button", { name: /Correct it|Use this/ })).toBeNull();
});

test("a likely correction is offered as likely", async () => {
  open([off({ timing: LIKELY })]);
  await button(/^Use this correction/);
  expect(said()).toContain("SubMon could not confirm that the timing matches the speech in the video.");
  expect(said()).toContain("likely, but not certain: it moves the text 2.0 seconds earlier.");
  expect(screen.queryByRole("button", { name: /^Correct it/ })).toBeNull();
});

test("where SubMon may not save, the setting is one tap away", async () => {
  open([off()], {}, {}, false);
  expect((await screen.findByRole("link", { name: "Allow it" })).getAttribute("href")).toBe(
    "/settings/libraries",
  );
  expect(screen.queryByRole("button", { name: /^Correct it/ })).toBeNull();
});

test("a check that waits or runs can be cancelled", async () => {
  const { now, sent } = open([check("checking")], {
    "POST /timing-checks/3/cancel": () => {
      now.items = [check("cancelled")];
      return [200, now.items[0]];
    },
  });
  fireEvent.click(await button(/^Cancel/));
  await button(/Check timing/);
  expect(sent.map(({ path }) => path)).toEqual(["/timing-checks/3/cancel"]);
  expect(said()).toBe("Check timing of Alien (1979).sv.srtWatch Alien (1979).sv.srt");
});

test("a refusal is said, and what is known is asked for again", async () => {
  const { now } = open([off()], {
    "POST /timing-checks/3/correct": () => {
      now.items = [];
      return refusal(409, "changed_since", "This file was changed meanwhile.");
    },
  });
  fireEvent.click(await button(/^Correct it/));
  await screen.findByText("This file was changed meanwhile.");
  await waitFor(() => expect(screen.queryByRole("button", { name: /^Correct it/ })).toBeNull());
});

test("a check after a correction leaves its undo", async () => {
  const again = check("done", { id: 4, timing: { ...TIMING, verdict: "already_synced", offset: null } });
  const { sent } = open([again, check("corrected", { timing: TIMING })], {
    "POST /timing-checks/3/undo": () => [200, check("undone")],
  });
  await screen.findByText("Timing checked: it matches the subtitles built into the video.");
  fireEvent.click(await button(/^Undo/));
  await waitFor(() => expect(sent.map(({ path }) => path)).toEqual(["/timing-checks/3/undo"]));
});

test.each<[string, Partial<Check>]>([
  ["a cancelled one", { state: "cancelled" }],
  ["one that runs", { state: "checking", is_active: true }],
  ["an answer", { state: "done", timing: { ...TIMING, verdict: "already_synced", offset: null } }],
  ["another that was cut off", { state: "failed", error: "unfinished_changes" }],
])("%s hides no correction that was cut off, which is said once", async (_, values) => {
  open([{ ...check("done"), id: 5, ...values }, { ...CUT_OFF, id: 4 }, CUT_OFF]);
  await waitFor(() => expect(screen.getAllByText(/in a file with a hidden name/)).toHaveLength(1));
});

test("while the original is put back, that is said until it is done", async () => {
  const { now } = open([check("corrected", { timing: TIMING, is_active: true, can_undo: false })]);
  await screen.findByText(/^Putting the original back/);
  expect(screen.queryByRole("button", { name: /Undo|Check timing/ })).toBeNull();
  now.items = [check("undone")];
  await screen.findByText(/^Undone/);
});

test.each(Object.entries(CHECK_PROBLEMS))("%s has words of its own", async (error, words) => {
  open([check("failed", { error: error as NonNullable<Check["error"]> })]);
  await screen.findByText(words);
  await button(/Check timing/);
});

test("what cannot be read is said, with a way to try again", async () => {
  open([], { "GET /timing-checks": () => refusal(500, "internal_error", "Something went wrong.") });
  await waitFor(() => expect(screen.getByText(/could not tell what it knows of the timing/)).toBeTruthy(), {
    timeout: 10_000,
  });
  expect(screen.queryByRole("button", { name: /Check timing/ })).toBeNull();
});

test.each<[Partial<Timing>, string]>([
  [
    { offset: -1.26 },
    "The text comes 1.3 seconds too late, compared with the subtitles built into the video.",
  ],
  [
    { offset: 0.01, scale: 25 / 23.976, reference: "audio" },
    "The timing drifts away from the speech in the video, as it was made for another speed.",
  ],
  [
    { offset: 4, scale: 0.959 },
    "The timing drifts away from the subtitles built into the video, as it was made for another speed. At the start, it is 4.0 seconds too early.",
  ],
])("how far it is off", (timing, words) => {
  expect(isOff({ ...TIMING, ...timing })).toBe(words);
});
