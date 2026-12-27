import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Route, Routes, useLocation } from "react-router";
import { expect, test } from "vitest";
import { type Overview as Numbers, progressQuery, queryClient } from "../api";
import { type Answers, later, page, serve, show } from "../test-api";
import Overview from "./Overview";

const NAMES: Record<string, string> = { en: "English", sv: "Swedish" };
const languages = Object.entries(NAMES).map(([code, name]) => ({
  code,
  name,
  name_code: code,
  variants: [],
  files: 1,
}));
const idle = { scans: 0, waiting: 0, probes: 0, checks: 0, evaluations: 0, paused: false, running: null };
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
  page: 1,
  pages: 1,
  counts: { language: 0, names: 0, ...counts },
});

let address = "";
function Address() {
  const { pathname, search } = useLocation();
  address = pathname + search;
  return null;
}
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
    <>
      <Address />
      <Routes>
        <Route path="/overview" element={<Overview />} />
        <Route path="*" element={null} />
      </Routes>
    </>,
    `/overview${at}`,
  );
  return sent;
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
  await waitFor(() => expect(address).toBe("/overview?kind=movie&profile=2"));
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
  await waitFor(() => expect(address).toBe("/overview?profile=2"));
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
  expect(href(await screen.findByRole("link", { name: "Choose languages" }))).toBe("/setup/languages");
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
