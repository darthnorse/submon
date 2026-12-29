import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { expect, test } from "vitest";
import type { SubtitleFile, Title, VideoFile } from "../api";
import {
  type Answers,
  address,
  batch,
  gaps,
  idle,
  later,
  page,
  refusal,
  serve,
  show,
  signedIn,
} from "../test-api";
import { MenuButton } from "./RowMenu";
import type { RowSubject } from "./rowActions";

const NAMES = { en: "English", sv: "Swedish" };
const languages = Object.entries(NAMES).map(([code, name]) => ({ code, name, variants: [], files: 1 }));
const rules = ["sv", "en"].map((language) => ({ language, choices: [language], required: true }));
const beside = (id: number, language: string) =>
  ({ id, language, language_before: null, path: `A/${id}.srt`, form: "full", is_text: true }) as SubtitleFile;
const file = (subtitles: SubtitleFile[], missing: string[] = [], values: Partial<VideoFile> = {}) =>
  ({
    ...{ id: 5, root_id: 1, root_health: "ok", path: "A/Film.mkv", missing_since: null },
    ...{ profile: { id: 1, name: "Mine" }, tracks: [], subtitles, on_server: [] },
    languages: missing.map((language) => ({ language, status: "missing", required: true })),
    ...values,
  }) as unknown as VideoFile;
const FULL = file([beside(8, "en"), beside(9, "sv")], ["sv"]);

const MOVIE: RowSubject = { kind: "movie", titleId: 4, name: "Film" };
const EPISODE: RowSubject = { kind: "episode", titleId: 4, name: "Episode 2", episodeId: 11, fileIds: [5] };
const titleOf = (...files: VideoFile[]) =>
  ({
    ...{ id: 4, files, unnumbered: [] },
    seasons: [{ season: 3, episodes: [{ id: 11, file_ids: files.map(({ id }) => id) }] }],
  }) as unknown as Title;

const asked: string[] = [];
function open(files: VideoFile[], more: Answers = {}, { subject = MOVIE, mayWrite = true }: Options = {}) {
  asked.length = 0;
  const sent = serve({
    "GET /titles/4": () => {
      asked.push("title");
      return [200, titleOf(...files)];
    },
    "GET /languages": () => page(...languages),
    "GET /profiles": () => page({ id: 1, name: "Mine", rules }),
    "GET /roots": () => page({ id: 1, may_write: mayWrite }),
    "GET /progress": () => [200, idle],
    "GET /timing-checks": () => page(),
    "POST /files/5/timing-checks": ({ body }) => [
      202,
      { id: Number(body.subtitle_id), file_id: 5, subtitle_id: body.subtitle_id, state: "waiting" },
    ],
    ...more,
  });
  show(<MenuButton subject={subject} />);
  return sent;
}
type Options = { subject?: RowSubject; mayWrite?: boolean };

const button = () => screen.getByRole("button", { name: /^More for/ });
const press = () => fireEvent.click(button());
const dialog = () => screen.queryByRole("dialog");
async function entries() {
  await screen.findByRole("menu");
  return screen.getAllByRole("menuitem").map(({ textContent }) => textContent);
}
const choose = async (name: string) => fireEvent.click(await screen.findByRole("menuitem", { name }));

test("a movie has all, and nothing is asked before the menu is opened", async () => {
  open([FULL]);
  expect(asked).toEqual([]);
  expect(button().getAttribute("aria-haspopup")).toBe("menu");
  press();
  expect(await entries()).toEqual(["Watch", "Get missing subtitles", "Correct timing", "Scan now"]);
  expect(asked).toEqual(["title"]);
});

test("a show has what is of all its episodes", async () => {
  open([FULL], {}, { subject: { ...MOVIE, kind: "show" } });
  press();
  expect(await entries()).toEqual(["Get missing subtitles", "Scan now"]);
});

test("an episode has no scan", async () => {
  open([FULL], {}, { subject: EPISODE });
  press();
  expect(await entries()).toEqual(["Watch", "Get missing subtitles", "Correct timing"]);
});

test("a video that is no known episode has nothing to search for", async () => {
  open([FULL], {}, { subject: { ...EPISODE, episodeId: null } as RowSubject });
  press();
  expect(await entries()).toEqual(["Watch", "Correct timing"]);
});

test("a row whose only text is inside the video can be watched", async () => {
  const track = { index: 2, kind: "subtitle", language: "en", title: null, form: "full", is_readable: true };
  open([file([], [], { tracks: [track] as VideoFile["tracks"] })], {}, { subject: EPISODE });
  press();
  expect(await entries()).toEqual(["Watch"]);
});

test("where nothing can be done the menu says so", async () => {
  open([file([])], {}, { subject: EPISODE });
  press();
  await screen.findByText("There is nothing to do here now.");
  expect(screen.queryByRole("menuitem")).toBeNull();
});

test("it opens at once, and closes while it still loads", async () => {
  const answer = later();
  open([], { "GET /titles/4": () => answer.answer });
  press();
  expect(within(dialog() as HTMLElement).getByRole("heading").textContent).toContain("Film");
  screen.getByText("Loading…");
  fireEvent.click(dialog() as HTMLElement);
  expect(dialog()).toBeNull();
  await waitFor(() => expect(document.activeElement).toBe(button()));
  answer.give([200, titleOf(FULL)]);
  expect(dialog()).toBeNull();
});

test("a title that cannot be loaded can be tried again", async () => {
  let isBroken = true;
  open([], {
    "GET /titles/4": () => (isBroken ? refusal(400, "unexpected", "It broke.") : [200, titleOf(FULL)]),
  });
  press();
  await screen.findByText("It broke.");
  isBroken = false;
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await entries()).toHaveLength(4);
});

test("Correct timing asks for each text, and says what follows", async () => {
  const sent = open([FULL], {}, { subject: EPISODE });
  press();
  await choose("Correct timing");
  await screen.findByText(
    /comparing 2 subtitles with the video\. It corrects what is surely off and keeps the original\./,
  );
  expect(sent).toEqual(
    [8, 9].map((subtitle_id) => ({
      ...{ method: "POST", path: "/files/5/timing-checks" },
      body: { subtitle_id, correct: true },
    })),
  );
  expect(screen.queryByRole("menu")).toBeNull();
  fireEvent.click(screen.getByRole("link", { name: "See what it finds" }));
  await waitFor(() => expect(dialog()).toBeNull());
  expect(address.all).toBe("/library/4?open=3&episodes=11#11");
});

test("where SubMon may not save it only checks", async () => {
  const sent = open([FULL], {}, { mayWrite: false });
  press();
  await choose("Check timing");
  await screen.findByText(/comparing 2 subtitles with the video\. It changes nothing\./);
  expect(sent.map(({ body }) => body.correct)).toEqual([false, false]);
});

test("a check that is refused is told beside the one that was begun", async () => {
  open([FULL], {
    "POST /files/5/timing-checks": ({ body }) =>
      body.subtitle_id === 9
        ? refusal(404, "not_found", "The subtitle is gone.")
        : [202, { id: 1, file_id: 5, subtitle_id: 8, state: "waiting" }],
  });
  press();
  await choose("Correct timing");
  await screen.findByText(/comparing 1 subtitle with the video/);
  screen.getByText("1 of 2 could not be compared. The subtitle is gone.");
});

test("a check whose answer was lost is not said to be refused", async () => {
  open([FULL], {
    "POST /files/5/timing-checks": ({ body }) =>
      body.subtitle_id === 9
        ? refusal(503, "busy", "SubMon is busy.")
        : [202, { id: 1, file_id: 5, subtitle_id: 8, state: "waiting" }],
  });
  press();
  await choose("Correct timing");
  await screen.findByText(/comparing 1 subtitle with the video/);
  screen.getByText("It is not certain that 1 of 2 was begun. SubMon is busy.");
  expect(screen.queryByText(/could not be compared/)).toBeNull();
});

test("where every answer was lost there is still the way to what was found", async () => {
  open([FULL], { "POST /files/5/timing-checks": () => refusal(503, "busy", "SubMon is busy.") });
  press();
  await choose("Correct timing");
  await screen.findByText(/^It is not certain that 2 of 2 were begun\./);
  expect(screen.queryByText(/is comparing/)).toBeNull();
  screen.getByRole("link", { name: "See what it finds" });
});

test("when none is begun only the reason is told", async () => {
  open([FULL], { "POST /files/5/timing-checks": () => refusal(404, "not_found", "The subtitle is gone.") });
  press();
  await choose("Correct timing");
  await screen.findByText("2 of 2 could not be compared. The subtitle is gone.");
  expect(screen.queryByText(/is comparing/)).toBeNull();
  expect(screen.queryByRole("link")).toBeNull();
});

test("Get missing asks the question for the one episode, and tells what was begun", async () => {
  const bodies: unknown[] = [];
  const answers: Answers = {
    "GET /providers": () => page(signedIn()),
    "GET /providers/opensubtitlescom/allowance": () => [200, { left: 9, limit: 10, resets_at: null }],
    "POST /batches/preview": ({ body }) => {
      bodies.push(body);
      return gaps({ languages: [{ language: "sv", missing: 1, required: true }] });
    },
    "POST /batches": () => [202, batch({}, { waiting: 1 })],
  };
  const sent = open([FULL], answers, { subject: EPISODE });
  press();
  await choose("Get missing subtitles");
  await screen.findByRole("dialog", { name: /Get missing subtitles of .*Episode 2/ });
  expect(screen.queryByRole("menu")).toBeNull();
  const start = await screen.findByRole("button", { name: /^Get subtitles/ });
  await waitFor(() => expect(start.getAttribute("aria-disabled")).toBeNull());
  fireEvent.click(start);
  await screen.findByText(/looking for 1 missing subtitle\./);
  expect(bodies[0]).toEqual({ titles: [4], season: null, episode: 11 });
  expect(sent.at(-1)?.body).toMatchObject({ titles: [4], season: null, episode: 11, languages: ["sv"] });
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  await waitFor(() => expect(dialog()).toBeNull());
  expect(document.activeElement).toBe(button());
});

test("Scan now tells what the scan found", async () => {
  const scan = { id: 3, root_id: 1, state: "running", added: 0, changed: 0, missing: 0, error: null };
  const sent = open([FULL], {
    "POST /titles/4/scans": () => [202, { items: [scan] }],
    "GET /scans/3": () => [200, { ...scan, state: "done", added: 2 }],
  });
  press();
  await choose("Scan now");
  await screen.findByText("Scanned. 2 new files.");
  expect(sent.map(({ path }) => path)).toEqual(["/titles/4/scans"]);
});

test("Watch opens the window with the first language of the profile", async () => {
  open([FULL]);
  press();
  await choose("Watch");
  await screen.findByRole("heading", { name: /^Watch .*Film/ });
  const { selectedOptions } = screen.getByRole<HTMLSelectElement>("combobox", { name: "Subtitle" });
  expect(selectedOptions[0]?.text).toBe("Swedish");
  expect(screen.queryByRole("menu")).toBeNull();
});

test("the arrow keys go through the entries, and Escape gives the focus back", async () => {
  open([FULL]);
  press();
  await entries();
  const focused = () => document.activeElement?.textContent;
  const key = (key: string) => fireEvent.keyDown(document.activeElement as Element, { key });
  await waitFor(() => expect(focused()).toBe("Watch"));
  key("ArrowDown");
  expect(focused()).toBe("Get missing subtitles");
  key("End");
  expect(focused()).toBe("Scan now");
  key("ArrowDown");
  expect(focused()).toBe("Watch");
  key("ArrowUp");
  expect(focused()).toBe("Scan now");
  key("Home");
  expect(focused()).toBe("Watch");
  // jsdom has no Escape for a dialog, which only closes it.
  (dialog() as HTMLDialogElement).close();
  await waitFor(() => expect(dialog()).toBeNull());
  expect(document.activeElement).toBe(button());
});
