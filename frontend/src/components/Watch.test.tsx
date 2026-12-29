import { focusManager, useQuery } from "@tanstack/react-query";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { type ClipItem, type Download, timingChecksQuery, type WatchedText } from "../api";
import { type Answer, type Answers, download, later, page, pass, refusal, serve, show } from "../test-api";
import type { Watchable } from "./rowActions";
import { type Subject, useWatch } from "./Watch";

const LINES = [{ start: 101, end: 103, text: "Hej <b>du</b> <img src=x>" }];
const text = (values: Partial<WatchedText> = {}): Answer => [
  200,
  {
    ...{ sha256: "a".repeat(64), found: LINES, corrected: null, check_id: null, video_version: 2 },
    can_move: true,
    ...values,
  },
];
const CORRECTED = { corrected: [{ start: 104, end: 106, text: "Rättad" }], check_id: 9 };
const clip = (values: Partial<ClipItem> = {}): ClipItem => ({
  ...{ id: "c1", file_id: 5, place: "start", number: 0, places: ["start", "middle", "end"] },
  ...{ state: "ready", start: 100, seconds: 20, has_speech: true, error: null, is_active: false },
  texts: null,
  ...values,
});
const wanted = ({ body }: { body: Record<string, unknown> }) =>
  ({ place: body.place, number: body.number, id: `${body.place}${body.number}` }) as Partial<ClipItem>;

const ASKING = download({ state: "asking", question: "timing_unconfirmed" });
const BESIDE: Subject = { kind: "beside", fileId: 5, rootId: 1, subtitle: { id: 8, path: "A/A.sv.srt" } };

function Opener({ subject }: { subject: Subject }) {
  const watch = useWatch();
  useQuery({ ...timingChecksQuery(5), enabled: subject.kind !== "download" });
  return (
    <button type="button" onClick={() => watch(subject)}>
      Open
    </button>
  );
}

function open(answers: Answers = {}, subject: Subject = { kind: "download", download: ASKING }) {
  const now: { items: Download[] } = { items: [ASKING] };
  const sent = serve({
    "GET /downloads": () => page(...now.items),
    "GET /downloads/3/text": () => text(),
    "GET /files/5/subtitles/8/text": () => text(),
    "GET /roots": () => page({ id: 1, may_write: true }),
    "GET /timing-checks": () => page(),
    "POST /files/5/clips": (asked) => [202, clip(wanted(asked))],
    ...answers,
  });
  show(<Opener subject={subject} />);
  fireEvent.click(screen.getByRole("button", { name: "Open" }));
  return { sent, now };
}

const press = async (name: string | RegExp) => fireEvent.click(await screen.findByRole("button", { name }));
const buttons = () =>
  [...document.querySelectorAll(".watch > .buttons button")].map((each) => each.textContent?.trim());
const video = () => document.querySelector("video") as HTMLVideoElement;
const shown = () => [...document.querySelectorAll(".shown p")].map((each) => each.textContent);
const answersIn = (sent: { path: string; body: unknown }[]) =>
  sent.filter(({ path }) => !path.endsWith("/clips")).map(({ body }) => body);
function goTo(seconds: number) {
  video().currentTime = seconds;
  fireEvent.seeked(video());
}

let play: ReturnType<typeof vi.fn>;
beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  play = vi.fn(async function (this: HTMLVideoElement) {
    fireEvent.play(this);
  });
  Object.assign(HTMLMediaElement.prototype, {
    play,
    load: () => {},
    pause(this: HTMLVideoElement) {
      fireEvent.pause(this);
    },
  });
});
afterEach(() => {
  vi.useRealTimers();
  focusManager.setFocused(undefined);
});

test("the text is on the picture when it comes, as plain text, and moves without another clip", async () => {
  const { sent } = open();
  await screen.findByRole("button", { name: "Pause" });
  expect(video().getAttribute("src")).toBe("/api/v1/clips/start0/video");
  goTo(0.5);
  expect(shown()).toEqual([]);
  goTo(1);
  expect(shown()).toEqual(["Hej <b>du</b> <img src=x>"]);
  expect(document.querySelector("dialog img")).toBeNull();
  screen.getByText("1:41 in the video");
  for (let step = 0; step < 13; step += 1) await press("Later");
  expect(shown()).toEqual([]);
  goTo(2.4);
  expect(shown()).toHaveLength(1);
  screen.getByText("Text 1.3 s later");
  await press("Save with the text 1.3 s later");
  await waitFor(() => expect(answersIn(sent)).toEqual([{ answer: "save", shift: 1.3 }]));
  expect(sent.filter(({ path }) => path.endsWith("/clips")).map(({ body }) => body.place)).toEqual([
    "start",
    "middle",
    "end",
  ]);
});

test("steps of a second, and back to how it was timed", async () => {
  open();
  await press("1 s earlier");
  await press("Earlier");
  screen.getByText("Text 1.1 s earlier");
  await press("Reset");
  screen.getByText("Text as it was timed");
  expect(buttons()).toEqual(["Save it anyway", "Discard", "Close"]);
});

test("a correction is chosen from the beginning, and moves too", async () => {
  const { sent } = open({
    "GET /downloads/3/text": () => text(CORRECTED),
    "POST /downloads/3/answer": () => [200, download({ state: "saving" })],
  });
  await waitFor(() => expect(buttons()).toEqual(["Save with this correction", "Discard", "Close"]));
  await press("Pause");
  goTo(4);
  expect(shown()).toEqual(["Rättad"]);
  await press("Earlier");
  expect(buttons()[0]).toBe("Save with this correction, 0.1 s earlier");
  fireEvent.click(screen.getByLabelText("As it was found"));
  expect(buttons()[0]).toBe("Save with the text 0.1 s earlier");
  fireEvent.click(screen.getByLabelText("Corrected"));
  await press(/^Save with this correction/);
  await waitFor(() => expect(document.querySelector("dialog")).toBeNull());
  expect(answersIn(sent)).toEqual([{ answer: "save_corrected", shift: -0.1 }]);
});

test("closing it without a choice sends nothing", async () => {
  const { sent } = open();
  await press("Later");
  await press("Close");
  expect(document.querySelector("dialog")).toBeNull();
  await press("Open");
  screen.getByText("Text as it was timed");
  (document.querySelector("dialog") as HTMLDialogElement).close();
  await waitFor(() => expect(document.querySelector("dialog")).toBeNull());
  expect(answersIn(sent)).toEqual([]);
});

test("two taps save once, and discarding moves nothing", async () => {
  const { answer, give } = later();
  const { sent } = open({ "POST /downloads/3/answer": () => answer });
  await press("Later");
  await press("Discard");
  await press("Discard");
  await press(/^Save with/);
  await waitFor(() => expect(answersIn(sent)).toEqual([{ answer: "discard", shift: 0 }]));
  await act(async () => give([200, download({ state: "refused", error: "discarded" })]));
  await waitFor(() => expect(document.querySelector("dialog")).toBeNull());
});

test("a refused save says why and keeps the shift", async () => {
  open({ "POST /downloads/3/answer": () => refusal(503, "storage", "The database is full.") });
  await press("1 s later");
  await press("Save with the text 1.0 s later");
  await screen.findByText("The database is full.");
  screen.getByText("Text 1.0 s later");
});

test("it was answered on another device", async () => {
  const { now } = open();
  await screen.findByRole("button", { name: "Save it anyway" });
  now.items = [download({ state: "saved" })];
  await pass(6);
  await screen.findByText("This was answered already, here or on another device.");
  expect(buttons()).toEqual(["Close"]);
  screen.getByRole("button", { name: /Pause|Play/ });
});

test("a look at the downloads that fails does not say that it was answered", async () => {
  let looks = 0;
  open({
    "GET /downloads": () => {
      looks += 1;
      return looks === 1 ? refusal(403, "nope", "No.") : page(download({ state: "saved" }));
    },
  });
  await waitFor(() => expect(looks).toBe(1));
  await screen.findByRole("button", { name: "Save it anyway" });
  expect(screen.queryByText(/answered already/)).toBeNull();
  await pass(6);
  await screen.findByText(/answered already/);
});

test("it was answered between two looks", async () => {
  open({ "POST /downloads/3/answer": () => refusal(409, "nothing_asked", "No.") });
  await press("Save it anyway");
  await screen.findByText(/answered already/);
  expect(buttons()).toEqual(["Close"]);
});

test("a subtitle beside the video is only corrected once it was moved", async () => {
  const { sent } = open(
    {
      "POST /files/5/subtitles/8/move": () => [
        200,
        { id: 12, file_id: 5, subtitle_id: 8, state: "corrected" },
      ],
    },
    BESIDE,
  );
  await screen.findByText("Text as it was timed");
  await waitFor(() => expect(video().getAttribute("src")).not.toBeNull());
  expect(buttons()).toEqual(["Close"]);
  await press("Later");
  await press("Correct the timing");
  await waitFor(() => expect(document.querySelector("dialog")).toBeNull());
  expect(answersIn(sent)).toEqual([{ shift: 0.1, sha256: "a".repeat(64), video_version: 2, check_id: null }]);
});

test("a correction without an answer can have been made, so its checks are read again", async () => {
  const checks = vi.fn(() => page());
  open(
    {
      "GET /timing-checks": checks,
      "POST /files/5/subtitles/8/move": () => refusal(502, "no_answer", "No answer."),
    },
    BESIDE,
  );
  await press("Later");
  expect(checks).toHaveBeenCalledTimes(1);
  await press("Correct the timing");
  await screen.findByText("No answer.");
  expect(checks).toHaveBeenCalledTimes(2);
});

test("the correction of a check can be saved as it is", async () => {
  const { sent } = open(
    {
      "GET /files/5/subtitles/8/text": () => text(CORRECTED),
      "POST /files/5/subtitles/8/move": () => refusal(409, "changed_since", "x"),
    },
    BESIDE,
  );
  await press("Correct the timing");
  await screen.findByText("This file was changed since you opened it. Close this and open it again.");
  expect(answersIn(sent)[0]).toMatchObject({ shift: 0, check_id: 9 });
});

test("where SubMon may not save, it can be watched, with the way to the setting", async () => {
  open({ "GET /roots": () => page({ id: 1, may_write: false }) }, BESIDE);
  await press("Later");
  await screen.findByRole("link", { name: "Allow it" });
  expect(buttons()).toEqual(["Close"]);
});

test("times that cannot be changed have no buttons for it", async () => {
  open({ "GET /downloads/3/text": () => text({ can_move: false }) });
  await screen.findByText(/SubMon cannot move this text/);
  expect(screen.queryByRole("button", { name: "Later" })).toBeNull();
  expect(buttons()).toEqual(["Save it anyway", "Discard", "Close"]);
});

test("a text that turns out not to be movable is saved where it was", async () => {
  const { answer, give } = later();
  const { sent } = open({ "GET /downloads/3/text": () => answer });
  await press("Later");
  await act(async () => give(text({ can_move: false })));
  await press("Save it anyway");
  await waitFor(() => expect(answersIn(sent)).toEqual([{ answer: "save", shift: 0 }]));
});

test("the first clip plays while the others are made", async () => {
  let isMade = false;
  open({
    "POST /files/5/clips": (asked) => [
      202,
      clip({
        ...wanted(asked),
        ...(asked.body.place === "middle" && { state: "making", is_active: true }),
      }),
    ],
    "GET /clips/middle0": () => [
      200,
      clip({ id: "middle0", place: "middle", ...(!isMade && { state: "making", is_active: true }) }),
    ],
  });
  await screen.findByRole("button", { name: "Pause" });
  fireEvent.click(await screen.findByLabelText("Middle"));
  await screen.findByText("Making the clip…");
  expect(screen.getByRole("button", { name: "Another moment" }).getAttribute("aria-disabled")).toBe("true");
  isMade = true;
  await waitFor(() => expect(video().getAttribute("src")).toBe("/api/v1/clips/middle0/video"));
});

test("another moment is the next one of this place, and the shift stays", async () => {
  const { sent } = open();
  await screen.findByRole("button", { name: "Pause" });
  await press("Later");
  await press("Another moment");
  await waitFor(() => expect(video().getAttribute("src")).toBe("/api/v1/clips/start1/video"));
  expect(sent.at(-1)?.body).toEqual({ place: "start", number: 1 });
  screen.getByText("Text 0.1 s later");
  screen.getByLabelText("Middle");
});

test("a browser that refuses to begin leaves the button", async () => {
  play.mockRejectedValue(new DOMException("no", "NotAllowedError"));
  open();
  await screen.findByRole("button", { name: "Play" });
});

test("a clip that is gone is asked for again once", async () => {
  const { sent } = open();
  await screen.findByRole("button", { name: "Pause" });
  const asked = () => sent.filter(({ body }) => body.place === "start").length;
  fireEvent.error(video());
  await waitFor(() => expect(asked()).toBe(2));
  await waitFor(() => expect(video().getAttribute("src")).not.toBeNull());
  fireEvent.error(video());
  await screen.findByText("This clip cannot be played.");
  expect(asked()).toBe(2);
  await press("Try again");
  await waitFor(() => expect(asked()).toBe(3));
});

test("a page in the background asks nothing, and goes on with a new clip when its own is gone", async () => {
  let looks = 0;
  const { sent } = open({
    "POST /files/5/clips": (asked) => [
      202,
      clip({ ...wanted(asked), places: ["start"], state: "listening", is_active: true }),
    ],
    "GET /clips/start0": () => {
      looks += 1;
      return refusal(404, "not_found", "gone");
    },
  });
  await screen.findByText("Looking for a moment with speech…");
  await act(async () => focusManager.setFocused(false));
  await pass(1);
  const [before, posts] = [looks, sent.length];
  await pass(5);
  expect([looks, sent.length]).toEqual([before, posts]);
  await act(async () => focusManager.setFocused(true));
  await pass(1);
  expect(looks).toBeGreaterThan(before);
  expect(sent.length).toBeGreaterThan(posts);
});

test("a short video has no choice of places", async () => {
  open({ "POST /files/5/clips": () => [202, clip({ places: ["start"] })] });
  await screen.findByRole("button", { name: "Pause" });
  expect(screen.queryByLabelText("Start")).toBeNull();
});

test.each<[Partial<ClipItem>, RegExp]>([
  [{ state: "no_speech", start: null }, /found no speech here. Try another moment/],
  [{ state: "failed", error: "folder_away" }, /folder of this video was not available/],
  [{ has_speech: null }, /could not listen to this video/],
  [{ start: 500 }, /There is speech here, but this subtitle has no text for it/],
])("%o is told", async (values, words) => {
  open({ "POST /files/5/clips": () => [202, clip(values)] });
  await screen.findByText(words);
  if (values.state === "failed") within(screen.getByRole("alert")).getByRole("button", { name: "Try again" });
  // The question can be answered all the same.
  await screen.findByRole("button", { name: "Save it anyway" });
});

const watchable = (id: number, label: string, fileId = 5): Watchable => ({
  ...{ key: `s${fileId}-${id}`, fileId, rootId: 1, label },
  source: { kind: "beside", subtitle: { id, path: `A/${id}.srt` } },
});
const CHOICE: Subject = {
  ...{ kind: "choice", name: "Film", first: 1 },
  watchable: [watchable(7, "English"), watchable(8, "Swedish"), watchable(9, "Danish", 6)],
};
const TEXTS: Answers = {
  "GET /files/5/subtitles/7/text": () =>
    text({ sha256: "b".repeat(64), found: [{ start: 101, end: 103, text: "Hi" }], video_version: 3 }),
  "GET /files/6/subtitles/9/text": () => text({ found: [{ start: 101, end: 103, text: "Hej dig" }] }),
  "POST /files/6/clips": (asked) => [
    202,
    clip({ ...wanted(asked), id: `other-${asked.body.place}`, file_id: 6 }),
  ],
};
const subtitle = () => screen.getByRole<HTMLSelectElement>("combobox", { name: "Subtitle" });
const change = (key: string) => fireEvent.change(subtitle(), { target: { value: key } });

test("with several to choose from it begins with the first one, and a change keeps the clip and the moment", async () => {
  const { sent } = open(TEXTS, CHOICE);
  await press("Pause");
  expect(screen.getByRole("dialog").getAttribute("aria-labelledby")).toBe(
    screen.getByRole("heading", { name: /^Watch .*Film/ }).id,
  );
  expect([...subtitle().options].map((each) => each.text)).toEqual(["English", "Swedish", "Danish"]);
  expect(subtitle().value).toBe("s5-8");
  goTo(1.5);
  expect(shown()).toEqual(["Hej <b>du</b> <img src=x>"]);
  const clips = sent.length;
  change("s5-7");
  await waitFor(() => expect(shown()).toEqual(["Hi"]));
  expect(video().currentTime).toBe(1.5);
  expect(sent).toHaveLength(clips);
});

test("each keeps how far it was moved, and only the one that is shown is saved", async () => {
  const { sent } = open(
    {
      ...TEXTS,
      "GET /files/5/subtitles/8/text": () => text(CORRECTED),
      "POST /files/5/subtitles/7/move": () => refusal(409, "changed_since", "x"),
      "POST /files/5/subtitles/8/move": () => [
        200,
        { id: 12, file_id: 5, subtitle_id: 8, state: "corrected" },
      ],
    },
    CHOICE,
  );
  await press("1 s later");
  fireEvent.click(await screen.findByLabelText("As it was found"));
  change("s5-7");
  await screen.findByText("Text as it was timed");
  await press("Earlier");
  await press("Correct the timing");
  await screen.findByText(/^This file was changed since you opened it/);
  change("s5-8");
  await screen.findByText("Text 1.0 s later");
  expect(screen.queryByText(/^This file was changed/)).toBeNull();
  expect(screen.getByLabelText<HTMLInputElement>("As it was found").checked).toBe(true);
  await press("Correct the timing");
  await waitFor(() => expect(document.querySelector("dialog")).toBeNull());
  expect(answersIn(sent)).toEqual([
    { shift: -0.1, sha256: "b".repeat(64), video_version: 3, check_id: null },
    { shift: 1, sha256: "a".repeat(64), video_version: 2, check_id: null },
  ]);
});

test("a text of another video has clips of its own", async () => {
  open(TEXTS, CHOICE);
  await waitFor(() => expect(video().getAttribute("src")).toBe("/api/v1/clips/start0/video"));
  change("s6-9");
  await waitFor(() => expect(video().getAttribute("src")).toBe("/api/v1/clips/other-start/video"));
});

const INSIDE = (track: number, label: string, fileId = 5): Watchable => ({
  ...{ key: `t${fileId}-${track}`, fileId, rootId: 1, label },
  source: { kind: "inside", track },
});
const BOTH: Subject = {
  ...{ kind: "choice", name: "Film", first: 0 },
  watchable: [watchable(8, "Swedish"), INSIDE(2, "English"), INSIDE(3, "Danish")],
};
const spoken = (track: number, text: string, start = 101) => ({
  track,
  lines: [{ start, end: start + 2, text }],
});
const WITH_TEXTS: Answers = {
  "POST /files/5/clips": (asked) => [
    202,
    clip({
      ...wanted(asked),
      texts:
        asked.body.place === "start"
          ? [spoken(2, "Hello"), spoken(3, "Hej, Danmark")]
          : [spoken(2, "Later", 100), spoken(3, "Senere", 100)],
    }),
  ],
};
const UNCHANGED = "This subtitle is inside the video, which SubMon does not change.";

test("a text inside the video comes with each clip, and is not moved", async () => {
  const { sent } = open(WITH_TEXTS, BOTH);
  await press("Pause");
  await press("1 s later");
  goTo(1.5);
  const asked = sent.length;
  change("t5-2");
  expect(shown()).toEqual(["Hello"]);
  screen.getByText(UNCHANGED);
  expect(screen.queryByRole("button", { name: "Later" })).toBeNull();
  expect(buttons()).toEqual(["Close"]);
  change("t5-3");
  expect(shown()).toEqual(["Hej, Danmark"]);
  fireEvent.click(screen.getByLabelText("Middle"));
  await waitFor(() => expect(shown()).toEqual(["Senere"]));
  expect(sent).toHaveLength(asked);
  change("s5-8");
  screen.getByText("Text 1.0 s later");
  expect(screen.queryByText(UNCHANGED)).toBeNull();
});

test("a text inside the video that could not be read is told, and the clip plays", async () => {
  open({ "POST /files/5/clips": (asked) => [202, clip({ ...wanted(asked), has_speech: null })] }, BOTH);
  await screen.findByRole("button", { name: "Pause" });
  change("t5-2");
  screen.getByText("SubMon could not read the text inside this video.");
  change("s5-8");
  await screen.findByText(/could not listen to this video/);
});

test("a text inside the video that was left out is told, though another was read", async () => {
  open(
    { "POST /files/5/clips": (asked) => [202, clip({ ...wanted(asked), texts: [{ track: 3, lines: [] }] })] },
    BOTH,
  );
  await screen.findByRole("button", { name: "Pause" });
  change("t5-2");
  screen.getByText("SubMon could not read the text inside this video.");
});

test("a text inside the video that says nothing there is not said to be unread", async () => {
  open(
    { "POST /files/5/clips": (asked) => [202, clip({ ...wanted(asked), texts: [{ track: 2, lines: [] }] })] },
    BOTH,
  );
  await screen.findByRole("button", { name: "Pause" });
  change("t5-2");
  screen.getByText("There is speech here, but this subtitle has no text for it.");
});

test("one text inside the video asks for no text of a file", async () => {
  const texts = vi.fn(() => text());
  open(
    { ...WITH_TEXTS, "GET /files/5/subtitles/8/text": texts },
    { kind: "inside", fileId: 5, track: 2, language: "English" },
  );
  await press("Pause");
  goTo(1.5);
  expect(shown()).toEqual(["Hello"]);
  screen.getByRole("heading", { name: /^Watch the \W*English\W* subtitle inside the video$/ });
  expect(texts).not.toHaveBeenCalled();
});

test("the only text of a title is named by its language when it is inside the video", async () => {
  open(WITH_TEXTS, { ...BOTH, watchable: [INSIDE(2, "English")] } as Subject);
  await screen.findByRole("button", { name: "Pause" });
  screen.getByRole("heading", { name: /^Watch the \W*English\W* subtitle inside the video$/ });
});

test("where there is only one there is nothing to choose", async () => {
  open(TEXTS, { ...CHOICE, first: 0, watchable: [watchable(8, "Swedish")] });
  await screen.findByRole("button", { name: "Pause" });
  expect(screen.queryByRole("combobox")).toBeNull();
  screen.getByRole("heading", { name: "Watch 8.srt" });
});
