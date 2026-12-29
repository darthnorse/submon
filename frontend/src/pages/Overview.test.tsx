import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Route, Routes } from "react-router";
import { afterEach, expect, test, vi } from "vitest";
import { type Overview as Numbers, progressQuery, queryClient, rootsQuery } from "../api";
import { Progress } from "../components/Progress";
import { type Answers, address, idle, later, page, pass, refusal, serve, show } from "../test-api";
import Overview from "./Overview";

const NAMES: Record<string, string> = { en: "English", sv: "Swedish" };
const languages = Object.entries(NAMES).map(([code, name]) => ({
  code,
  name,
  variants: [],
  files: 1,
}));
const root = {
  id: 1,
  name: "Films",
  kind: "movie",
  health: "ok",
  last_complete_scan: "2026-12-26T04:00:00Z",
  scan: { id: 3, state: "done" },
};
const counts = (embedded = 0, external = 0, missing = 0, unknown = 0) => {
  const needed = embedded + external + missing + unknown;
  const percent = needed ? Math.floor(((embedded + external) * 100) / needed) : null;
  return { embedded, external, missing, unknown, not_needed: 0, percent };
};
const swedish = {
  ...counts(500, 300, 199, 1),
  language: "sv",
  movie: counts(100, 100, 100, 0),
  series: counts(400, 200, 99, 1),
};
const overview = (values: Partial<Numbers> = {}): Numbers => ({
  languages: [swedish],
  left_out: { unavailable: 0, unidentified: 0, unassigned: 0 },
  attention: [],
  ...values,
});
const review = (counts: object) => ({
  items: [],
  total: 0,
  skip: 0,
  counts: { language: 0, names: 0, ...counts },
});

function open(numbers: () => Numbers, more: Answers = {}, at = "") {
  const sent = serve({
    "GET /overview": () => [200, numbers()],
    "GET /coverage/history": () => [200, { from: "2026-11-27", to: "2026-12-26", languages: [] }],
    "GET /languages": () => page(...languages),
    "GET /profiles": () => page({ id: 1, name: "Family", rules: [] }, { id: 2, name: "Kids", rules: [] }),
    "GET /roots": () => page(root),
    "GET /servers": () => page({ id: 1, name: "Living room" }),
    "GET /activity": () => page(),
    "GET /review": () => [200, review({})],
    "GET /progress": () => [200, idle],
    ...more,
  });
  show(
    <Routes>
      <Route path="/overview" element={<Overview />} />
      <Route path="*" element={null} />
    </Routes>,
    `/overview${at}`,
  );
  return sent;
}
afterEach(() => {
  vi.useRealTimers();
});
/** How often each address was asked for, with the work as `now` says. */
function counted(now: () => object, more: Answers = {}) {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const times: Record<string, number> = {};
  const count = (path: string, answer: Answers[string]) => ({
    [`GET ${path}`]: (asked: Parameters<typeof answer>[0]) => {
      times[path] = (times[path] ?? 0) + 1;
      return answer(asked);
    },
  });
  open(overview, {
    ...count("/overview", () => [200, overview()]),
    ...count("/coverage/history", () => [200, recorded("2026-12-25", "2026-12-26")]),
    ...count("/activity", () => page()),
    ...count("/review", () => [200, review({})]),
    ...count("/roots", more["GET /roots"] ?? (() => page(root))),
    "GET /progress": () => [200, { ...idle, ...now() }],
  });
  return times;
}
const part = (name: string) =>
  screen.findByRole("region", { name }).catch(() => screen.findByRole("complementary", { name }));
const href = (link: HTMLElement) => link.getAttribute("href");

test("each number is a link to the list that has as many", async () => {
  open(overview);
  const coverage = await part("Coverage by language");
  const links = await within(coverage).findAllByRole("link");
  expect(links.map((link) => [link.getAttribute("aria-label"), href(link)])).toEqual([
    ["Swedish, movies: 100 embedded", "/library?kind=movie&show=embedded&lang=sv"],
    ["Swedish, movies: 100 external", "/library?kind=movie&show=external&lang=sv"],
    ["Swedish, movies: 100 missing", "/library?kind=movie&show=missing&lang=sv"],
    ["Swedish, series: 400 embedded", "/library?kind=series&show=embedded&lang=sv"],
    ["Swedish, series: 200 external", "/library?kind=series&show=external&lang=sv"],
    ["Swedish, series: 99 missing", "/library?kind=series&show=missing&lang=sv"],
    // Too small to hit in the bar.
    ["Swedish, series: 1 unknown", "/library?kind=series&show=unknown&lang=sv"],
  ]);
  expect(within(coverage).getByRole("heading", { name: "Swedish 80%" })).toBeTruthy();
});

test("the filters are asked for, are in the address, and go on to the lists", async () => {
  const asked: unknown[] = [];
  open(overview, {
    "GET /overview": ({ query }) => {
      asked.push(query);
      return [200, overview({ languages: [{ ...swedish, series: counts() }] })];
    },
  });
  fireEvent.change(await screen.findByLabelText("Show"), { target: { value: "movie" } });
  fireEvent.change(await screen.findByLabelText("Profile"), { target: { value: "2" } });
  await waitFor(() => expect(address.all).toBe("/overview?kind=movie&profile=2"));
  await waitFor(() => expect(asked.at(-1)).toEqual({ kind: "movie", profile: "2" }));
  const link = await screen.findByRole("link", { name: "Swedish, movies: 100 missing" });
  await waitFor(() => expect(href(link)).toBe("/library?kind=movie&show=missing&lang=sv&profile=2"));
  expect(screen.queryByText("Series")).toBeTruthy();
  expect(screen.queryByRole("link", { name: /series/ })).toBeNull();
});

test("until another profile has its numbers, the old ones keep their own lists", async () => {
  const late = later();
  open(overview, {
    "GET /overview": ({ query }) => (query.profile ? late.answer : [200, overview()]),
  });
  const link = await screen.findByRole("link", { name: "Swedish, movies: 100 missing" });
  fireEvent.change(await screen.findByLabelText("Profile"), { target: { value: "2" } });
  await waitFor(() => expect(address.all).toBe("/overview?profile=2"));
  expect(href(link)).toBe("/library?kind=movie&show=missing&lang=sv");
  await act(async () => late.give([200, overview()]));
  await waitFor(() => expect(href(link)).toBe("/library?kind=movie&show=missing&lang=sv&profile=2"));
});

test("without a number, a language is not needed only when every video was counted", async () => {
  const none = { language: "sv", movie: counts(), series: counts(), ...counts() };
  open(() => overview({ languages: [none] }));
  expect(await screen.findByText("No video needs it.")).toBeTruthy();
  document.body.replaceChildren();
  queryClient.clear();
  open(() => overview({ languages: [none], left_out: { unavailable: 0, unidentified: 157, unassigned: 0 } }));
  expect(await screen.findByText("No video was counted yet.")).toBeTruthy();
});

test("what the numbers do not contain is said", async () => {
  open(() => overview({ left_out: { unavailable: 120, unidentified: 1, unassigned: 0 } }), {
    "GET /roots": () => page({ ...root, last_complete_scan: null }),
    "GET /progress": () => [200, { ...idle, probes: 3 }],
  });
  expect(await screen.findByText("These numbers are not complete yet.")).toBeTruthy();
  expect(
    screen.getByText(
      "Not counted: 120 videos in a folder that is not available, 1 video that the media server has not named.",
    ),
  ).toBeTruthy();
});

test("while files wait after the first scan, the numbers can still change", async () => {
  open(overview, { "GET /progress": () => [200, { ...idle, evaluations: 3 }] });
  expect(await screen.findByText(/so these numbers can still change/)).toBeTruthy();
  expect(screen.queryByText("These numbers are not complete yet.")).toBeNull();
});

test("without wanted languages or folders it says what to do", async () => {
  open(() => overview({ languages: [] }));
  expect(href(await screen.findByRole("link", { name: "Choose languages" }))).toBe("/profiles");
});

test("each thing that needs a look leads to its list", async () => {
  open(
    () =>
      overview({
        attention: [
          { code: "server_problem", count: 1, name: "Living room", problem: "unreachable" },
          { code: "scan_to_confirm", count: 1, name: "Films", root_id: 1 },
          { code: "folder_unavailable", count: 1, name: "Shows", root_id: 2 },
          { code: "unreadable_videos", count: 2 },
          { code: "unknown_videos", count: 1 },
          { code: "unknown_languages", count: 1204 },
          { code: "replaced_videos", count: 1, since: "2026-12-20" },
        ],
      }),
    { "GET /review": () => [200, review({ names: 1 })] },
  );
  const looks = await part("Needs a look");
  await within(looks).findByRole("link", { name: "Everything to review" });
  expect(
    within(looks)
      .getAllByRole("link")
      .map((link) => [link.querySelector("b")?.textContent, href(link)]),
  ).toEqual([
    ["Living room does not answer", "/settings/server"],
    ["The scan of Films waits for you", "/settings/libraries"],
    ["Shows is not available", "/settings/libraries"],
    ["2 videos not fully read", "/review?tab=unreadable_videos"],
    ["1 video unknown to the media server", "/review?tab=unknown_videos"],
    ["1,204 subtitles in an unknown language", "/review?tab=language"],
    ["1 replaced video in the last 7 days", "/activity?tab=history&kind=replaced&type=video&from=2026-12-20"],
    [undefined, "/review"],
  ]);
});

test("with nothing to look at there is one short line", async () => {
  open(overview);
  expect(within(await part("Needs a look")).getByText("Nothing right now.")).toBeTruthy();
});

test("a running scan is stopped, and a waiting one too", async () => {
  const scanning = [
    { ...root, scan: { id: 3, state: "running", started_by: "owner" } },
    { ...root, id: 2, name: "Shows", scan: { id: 4, state: "queued", started_by: "schedule" } },
  ];
  const running = { id: 3, root_id: 1, root_name: "Films", files_seen: 3420 };
  const sent = open(overview, {
    "GET /roots": () => page(...scanning),
    "GET /progress": () => [200, { ...idle, scans: 2, running, probes: 12 }],
    "POST /scans/4/stop": () => {
      scanning.pop();
      return [200, {}];
    },
  });
  const working = await part("Working now");
  await within(working).findByText("3,420 files so far");
  expect(within(working).getByText("12 videos to read")).toBeTruthy();
  const waiting = within(working).getByText("Shows").closest("li") as HTMLElement;
  expect(waiting.textContent).toContain("Waiting to scan Shows");
  fireEvent.click(within(waiting).getByRole("button", { name: "Stop" }));
  await within(working).findByText(/was stopped. What it found until then stays./);
  await waitFor(() => expect(within(working).queryAllByRole("button", { name: "Stop" })).toHaveLength(1));
  expect(sent.map(({ method, path }) => `${method} ${path}`)).toEqual(["POST /scans/4/stop"]);
});

test("work is paused and goes on", async () => {
  let paused = false;
  const sent = open(overview, {
    "GET /progress": () => [200, { ...idle, probes: 12, paused }],
    "PATCH /settings": ({ body }) => {
      paused = body.paused as boolean;
      return [200, { paused }];
    },
  });
  fireEvent.click(await screen.findByRole("button", { name: /Pause reading/ }));
  expect(await screen.findByText(/^SubMon is paused/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: /Resume reading/ }));
  await screen.findByRole("button", { name: /Pause reading/ });
  expect(sent.map(({ body }) => body)).toEqual([{ paused: true }, { paused: false }]);
});

test("every folder is scanned by one button", async () => {
  const sent = open(overview, {
    "GET /roots": () => page(root, { ...root, id: 2 }),
    "POST /scans": () => [200, {}],
  });
  fireEvent.click(await screen.findByRole("button", { name: /Scan now/ }));
  await waitFor(() => expect(sent.map(({ body }) => body)).toEqual([{ root_id: 1 }, { root_id: 2 }]));
});

test("while something changes the numbers are loaded again, but not all the time", async () => {
  const times = counted(() => ({ probes: 3 }));
  await screen.findByRole("heading", { name: "Swedish 80%" });
  await pass(45);
  expect(times["/overview"]).toBeGreaterThanOrEqual(4);
  expect(times["/overview"]).toBeLessThanOrEqual(6);
});

test("while the server names one video after the other, the numbers keep their pace", async () => {
  let waiting = 1_000;
  const times = counted(() => {
    waiting -= 1;
    return { waiting };
  });
  await screen.findByRole("heading", { name: "Swedish 80%" });
  await pass(45);
  expect(times["/overview"]).toBeGreaterThanOrEqual(4);
  expect(times["/overview"]).toBeLessThanOrEqual(6);
});

test.each([
  ["videos wait for the media server", { waiting: 5 }, root],
  [
    "a pause holds a scan",
    { scans: 1, paused: true },
    { ...root, scan: { id: 4, state: "queued", started_by: "schedule" } },
  ],
])("while %s nothing is loaded again", async (_, now, folder) => {
  const times = counted(() => now, { "GET /roots": () => page(folder) });
  await screen.findByRole("heading", { name: "Swedish 80%" });
  await pass(5);
  const before = { ...times };
  await pass(600);
  expect(times).toEqual(before);
});

test("when work ends, everything on the page is loaded again, once", async () => {
  let probes = 1;
  const times = counted(() => ({ probes }));
  await screen.findByRole("heading", { name: "Swedish 80%" });
  await pass(3);
  const before = { ...times };
  probes = 0;
  await pass(4);
  expect(times).toEqual(Object.fromEntries(Object.entries(before).map(([path, n]) => [path, n + 1])));
  expect(Object.keys(times)).toHaveLength(5);
  await pass(60);
  expect(times["/overview"]).toBe((before["/overview"] ?? 0) + 1);
});

test("a stopped scan is forgotten when its folder is scanned again", async () => {
  let folder: object = { ...root, scan: { id: 3, state: "running", started_by: "owner" } };
  let progress: object = {
    ...idle,
    scans: 1,
    running: { id: 3, root_id: 1, root_name: "Films", files_seen: 1 },
  };
  open(overview, {
    "GET /roots": () => page(folder),
    "GET /progress": () => [200, progress],
    "POST /scans/3/stop": () => {
      folder = { ...root, scan: { id: 3, state: "stopped" } };
      progress = idle;
      return [200, {}];
    },
    "POST /scans": () => {
      folder = { ...root, scan: { id: 5, state: "running", started_by: "owner" } };
      progress = { ...idle, scans: 1, running: { id: 5, root_id: 1, root_name: "Films", files_seen: 7 } };
      return [200, {}];
    },
  });
  fireEvent.click(await screen.findByRole("button", { name: "Stop" }));
  await screen.findByText(/was stopped/);
  await waitFor(() => expect(screen.queryByRole("button", { name: "Stop" })).toBeNull());
  expect(screen.getByText(/was stopped/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Scan now" }));
  await screen.findByText("7 files so far");
  expect(screen.queryByText(/was stopped/)).toBeNull();
});

test("a scan that ends or begins is seen without asking for the folders all the time", async () => {
  let id = 3;
  const files = (n: number) => ({ scans: 1, running: { id, root_id: 1, root_name: "Films", files_seen: n } });
  let n = 0;
  const times = counted(
    () => {
      n += 1;
      return id ? files(n) : {};
    },
    {
      "GET /roots": () =>
        page({ ...root, scan: { id: 3, state: id ? "running" : "done", started_by: "owner" } }),
    },
  );
  await screen.findByRole("button", { name: "Stop" });
  await pass(5);
  const before = times["/roots"] ?? 0;
  await pass(30);
  expect(times["/roots"]).toBeLessThanOrEqual(before + 2);
  id = 0;
  await pass(4);
  expect(screen.queryByRole("button", { name: "Stop" })).toBeNull();
});

const films = (state: string) => ({ ...root, scan: { id: 3, state, started_by: "owner" } });
const scanningFilms = { scans: 1, running: { id: 3, root_id: 1, root_name: "Films", files_seen: 1 } };

test("a scan that ended while another page was open does not stay", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  serve({
    "GET /progress": () => [200, { ...idle, probes: 9 }],
    "GET /roots": () => page(films("done")),
    "GET /servers": () => page(),
  });
  queryClient.setQueryData(rootsQuery.queryKey, [films("running")] as never);
  show(<Progress />);
  await screen.findByRole("button", { name: "Stop" });
  await pass(16);
  expect(screen.queryByRole("button", { name: "Stop" })).toBeNull();
  expect(screen.getByText("9 videos to read")).toBeTruthy();
});

test("a scan that ended does not stay when the folders cannot be loaded once", async () => {
  let ended = false;
  let failures = 0;
  counted(() => (ended ? { probes: 9 } : { ...scanningFilms, probes: 9 }), {
    "GET /roots": () => {
      if (ended && failures === 0) {
        failures += 1;
        return refusal(500, "internal_error", "It failed.");
      }
      return page(films(ended ? "done" : "running"));
    },
  });
  await screen.findByRole("button", { name: "Stop" });
  ended = true;
  await pass(4);
  expect(failures).toBe(1);
  expect(screen.getByRole("button", { name: "Stop" })).toBeTruthy();
  await pass(16);
  expect(screen.queryByRole("button", { name: "Stop" })).toBeNull();
});

test("the last scan does not stay either when the folders cannot be loaded once", async () => {
  let ended = false;
  let asked = 0;
  vi.useFakeTimers({ shouldAdvanceTime: true });
  serve({
    "GET /progress": () => [200, { ...idle, ...(!ended && scanningFilms) }],
    "GET /servers": () => page(),
    "GET /roots": () => {
      if (ended) asked += 1;
      return asked === 1
        ? refusal(500, "internal_error", "It failed.")
        : page(films(ended ? "done" : "running"));
    },
  });
  show(<Progress />);
  await screen.findByRole("button", { name: "Stop" });
  ended = true;
  await pass(20);
  expect(screen.queryByRole("button", { name: "Stop" })).toBeNull();
  const enough = asked;
  await pass(60);
  expect(asked).toBe(enough);
});

test("a held scan that somebody asks for elsewhere is no longer called held", async () => {
  let by = "schedule";
  counted(() => ({ ...scanningFilms, scans: 2, paused: true }), {
    "GET /roots": () =>
      page(films("running"), {
        ...root,
        id: 2,
        name: "Shows",
        scan: { id: 4, state: "queued", started_by: by },
      }),
  });
  await screen.findByText("Goes on when SubMon is no longer paused");
  by = "owner";
  await pass(16);
  expect(screen.queryByText("Goes on when SubMon is no longer paused")).toBeNull();
  expect(screen.getByText("Shows")).toBeTruthy();
});

test("when the server has named some videos, what tells of them is loaded again", async () => {
  let waiting = 10;
  const times = counted(() => ({ waiting }));
  await screen.findByRole("heading", { name: "Swedish 80%" });
  await pass(3);
  const before = { ...times };
  waiting = 5;
  await pass(4);
  for (const path of ["/activity", "/review", "/coverage/history"])
    expect([path, times[path]]).toEqual([path, (before[path] ?? 0) + 1]);
});

test("nothing is said to need no look before that is known", async () => {
  const late = later();
  open(overview, { "GET /review": () => late.answer });
  await screen.findByRole("heading", { name: "Swedish 80%" });
  const looks = await part("Needs a look");
  expect(within(looks).queryByText("Nothing right now.")).toBeNull();
  await act(async () => late.give([200, review({})]));
  expect(await within(looks).findByText("Nothing right now.")).toBeTruthy();
});

test("a review that cannot be loaded says so", async () => {
  open(overview, { "GET /review": () => refusal(400, "invalid", "The review is not there.") });
  const looks = await part("Needs a look");
  expect(await within(looks).findByRole("alert")).toBeTruthy();
  expect(within(looks).queryByText("Nothing right now.")).toBeNull();
});

test("without the folders the page says what is wrong", async () => {
  open(overview, { "GET /roots": () => refusal(400, "invalid", "The folders are not there.") });
  const coverage = within(await part("Coverage by language"));
  expect((await coverage.findByRole("alert")).textContent).toContain("The folders are not there.");
});

const recorded = (...days: string[]) => ({
  from: "2026-12-20",
  to: "2026-12-26",
  languages: [
    {
      language: "sv",
      points: days.map((day) => ({ day, ...counts(8, 0, 2) })),
    },
  ],
});

test("the lines of the filter before are dimmed", async () => {
  const late = later();
  open(overview, {
    "GET /coverage/history": ({ query }) =>
      query.kind ? late.answer : [200, recorded("2026-12-25", "2026-12-26")],
  });
  const chart = await screen.findByRole("slider");
  expect(chart.closest(".old")).toBeNull();
  fireEvent.change(screen.getByLabelText("Show"), { target: { value: "movie" } });
  await waitFor(() => expect(screen.getByRole("slider").closest(".old")).toBeTruthy());
  await act(async () => late.give([200, recorded("2026-12-25", "2026-12-26")]));
  await waitFor(() => expect(screen.getByRole("slider").closest(".old")).toBeNull());
});

test("a period with too few days leads to a longer one, when that has more", async () => {
  const answer = (query: Record<string, string>) =>
    query.days === "365" ? recorded("2026-10-01", "2026-10-02", "2026-12-26") : recorded("2026-12-26");
  open(overview, { "GET /coverage/history": ({ query }) => [200, answer(query)] });
  expect(
    await screen.findByText("Fewer than two days were recorded in this period. A longer one has more."),
  ).toBeTruthy();
  expect(screen.queryByText("Starts tomorrow.")).toBeNull();
  fireEvent.change(screen.getByLabelText("Period"), { target: { value: "365" } });
  expect(await screen.findByRole("slider")).toBeTruthy();
});

test("a longer period that could not be loaded hides no chart of another one", async () => {
  open(overview, {
    "GET /coverage/history": ({ query }) => {
      if (query.days === "365") return refusal(400, "invalid", "Too long.");
      return [200, query.days === "90" ? recorded("2026-12-25", "2026-12-26") : recorded("2026-12-26")];
    },
  });
  await screen.findByText(/Too long/);
  fireEvent.change(screen.getByLabelText("Period"), { target: { value: "90" } });
  expect(await screen.findByRole("slider")).toBeTruthy();
  expect(screen.queryByText(/Too long/)).toBeNull();
});

test("a history that has only begun starts tomorrow", async () => {
  open(overview, { "GET /coverage/history": () => [200, recorded("2026-12-26")] });
  expect(await screen.findByText("Starts tomorrow.")).toBeTruthy();
});

test("when work ends, the numbers are loaded again at once", async () => {
  let progress = { ...idle, evaluations: 5 };
  let numbers = overview();
  open(() => numbers, { "GET /progress": () => [200, progress] });
  await screen.findByRole("heading", { name: "Swedish 80%" });
  progress = idle;
  numbers = overview({ languages: [{ ...swedish, percent: 81 }] });
  await act(() => queryClient.refetchQueries(progressQuery));
  expect(await screen.findByRole("heading", { name: "Swedish 81%" })).toBeTruthy();
});

test("a folder that cannot be scanned is named, and the others are scanned", async () => {
  let looks = 0;
  const sent = open(overview, {
    "GET /roots": () => {
      looks += 1;
      return page(root, { ...root, id: 2, name: "Shows" }, { ...root, id: 3, name: "More" });
    },
    "POST /scans": ({ body }) =>
      body.root_id === 2 ? refusal(409, "root_unavailable", "The folder is not there.") : [200, {}],
  });
  await screen.findByRole("button", { name: /Scan now/ });
  const before = looks;
  fireEvent.click(screen.getByRole("button", { name: /Scan now/ }));
  expect((await screen.findByRole("alert")).textContent).toMatch(/Shows.*: The folder is not there\./);
  expect(sent.map(({ body }) => body.root_id)).toEqual([1, 2, 3]);
  await waitFor(() => expect(looks).toBeGreaterThan(before));
});

test.each([
  ["that is there is asked for from the start", "2", "2"],
  ["that is gone filters nothing", "77", undefined],
])("a profile %s", async (_, at, wanted) => {
  const asked: unknown[] = [];
  const late = later();
  open(
    overview,
    {
      "GET /overview": ({ query }) => {
        asked.push(query.profile);
        return [200, overview()];
      },
      "GET /profiles": () => late.answer,
    },
    `?profile=${at}`,
  );
  await screen.findByLabelText("Show");
  await act(() => new Promise((resolve) => setTimeout(resolve, 50)));
  late.give(page({ id: 1, name: "Family", rules: [] }, { id: 2, name: "Kids", rules: [] }));
  await screen.findByRole("heading", { name: "Swedish 80%" });
  expect(asked).toEqual([wanted]);
});

test("when the profiles cannot be loaded nothing is shown as if it were of the asked one", async () => {
  const asked: unknown[] = [];
  let fails = true;
  open(
    overview,
    {
      "GET /overview": ({ query }) => {
        asked.push(query.profile);
        return [200, overview()];
      },
      "GET /profiles": () =>
        fails
          ? refusal(500, "broken", "Profiles are not there now.")
          : page({ id: 1, name: "Family", rules: [] }, { id: 2, name: "Kids", rules: [] }),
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

test("without an answer no other folder is asked for, and none is blamed", async () => {
  let asked = 0;
  open(overview, {
    "GET /roots": () => page(root, { ...root, id: 2, name: "Shows" }, { ...root, id: 3, name: "More" }),
    "POST /scans": () => {
      asked += 1;
      throw new TypeError("Failed to fetch");
    },
  });
  fireEvent.click(await screen.findByRole("button", { name: /Scan now/ }));
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toBe("SubMon cannot be reached. Is it running?");
  expect(asked).toBe(1);
});

test("very many new videos wait for a yes among what needs a look", async () => {
  let asked: number | null = 300;
  const sent = open(overview, {
    "GET /roots": () => page({ ...root, new_videos_waiting: asked }),
    "POST /roots/1/new-videos": () => {
      asked = null;
      return [200, { ...root, new_videos_waiting: null }];
    },
  });
  const looks = within(await part("Needs a look"));
  expect((await looks.findByText(/^300 new videos in/)).textContent).toBe(
    "300 new videos in Films. Get their subtitles?",
  );
  expect(looks.queryByText("Nothing right now.")).toBeNull();
  fireEvent.click(looks.getByRole("button", { name: "Get subtitles in Films" }));
  await looks.findByText(/^SubMon gets the subtitles/);
  expect(sent.map(({ body }) => body)).toEqual([{ get: true }]);
});
