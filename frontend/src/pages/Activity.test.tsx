import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Route, Routes } from "react-router";
import { afterEach, expect, test, vi } from "vitest";
import type { HistoryEvent, ListedScan } from "../api";
import { type Answers, type Asked, address, idle, page, pass, serve, show } from "../test-api";
import Activity from "./Activity";

const alien = {
  title_id: 4,
  kind: "movie",
  name: "Alien",
  year: 1979,
  season: null,
  episode: null,
  episode_name: null,
  episode_id: null,
} as const;
const event = (id: number, values: Partial<HistoryEvent> = {}): HistoryEvent => ({
  id,
  at: "2026-12-26T12:00:00Z",
  day: "2026-12-26",
  kind: "replaced",
  reason: "size_or_time_changed",
  actor: "schedule",
  file_id: 1,
  place: alien,
  detail: { type: "video", path: "Alien/Alien.mkv" },
  ...values,
});
const scan = (values: Partial<ListedScan>): ListedScan => ({
  id: 1,
  root_id: 1,
  root_name: "Films",
  state: "done",
  started_by: "schedule",
  started: "2026-12-26T04:00:00Z",
  finished: "2026-12-26T04:02:00Z",
  files_seen: 3420,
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
  folders: null,
  about: [],
  about_total: 0,
  ...values,
});

const FIRST = { skip: "0", limit: "100" };

function open(at: string, more: Answers = {}) {
  const asked: Asked["query"][] = [];
  serve({
    "GET /activity": ({ query }) => {
      asked.push(query);
      return [200, { items: [event(2), event(1)], total: 2, skip: 0 }];
    },
    "GET /scans": () => page(scan({})),
    "GET /languages": () => page(),
    "GET /roots": () => page(),
    "GET /servers": () => page(),
    "GET /progress": () => [200, idle],
    ...more,
  });
  show(
    <Routes>
      <Route path="/activity" element={<Activity />} />
    </Routes>,
    `/activity${at}`,
  );
  return asked;
}
afterEach(() => {
  vi.useRealTimers();
});

test("the filters of the history are in the address and are asked for", async () => {
  const asked = open("?tab=history&kind=replaced&type=video&from=2026-12-20&title=4&page=2");
  expect(await screen.findAllByRole("listitem")).toHaveLength(2);
  expect(asked).toEqual([{ kind: "replaced", type: "video", from: "2026-12-20", title: "4", ...FIRST }]);
  expect(screen.getByText(/^Only of/).textContent).toBe("Only of Alien. Show all titles");
  fireEvent.change(screen.getByLabelText("What"), { target: { value: "gone" } });
  await waitFor(() =>
    expect(address.query).toBe("?tab=history&kind=gone&type=video&from=2026-12-20&title=4"),
  );
  fireEvent.change(screen.getByLabelText("To"), { target: { value: "2026-12-24" } });
  await waitFor(() => expect(asked.at(-1)).toMatchObject({ kind: "gone", to: "2026-12-24" }));
  fireEvent.change(screen.getByRole("searchbox"), { target: { value: "alien" } });
  await waitFor(() => expect(asked.at(-1)).toMatchObject({ q: "alien" }));
});

test("what makes no sense in the address is not asked for", async () => {
  const asked = open("?tab=history&kind=toString&type=x&from=soon&to=0002-01-01&title=-1&page=0");
  await screen.findAllByRole("listitem");
  expect(asked).toEqual([FIRST]);
});

test("a filter that nothing fits can be taken back", async () => {
  open("?tab=history&kind=gone", { "GET /activity": () => page() });
  await screen.findByText("Nothing here matches.");
  fireEvent.click(screen.getByRole("link", { name: "Show everything" }));
  await screen.findByText("Nothing has changed yet.");
  expect(address.query).toBe("?tab=history");
});

test("each scan says who started it and what it came to", async () => {
  open("", {
    "GET /scans": () =>
      page(
        scan({ id: 5, state: "queued", started: null, finished: null, files_seen: 0, started_by: "owner" }),
        scan({ id: 4, state: "needs_confirmation", error: "20 of 62 files were not found." }),
        scan({ id: 3, added: 2, changed: 1, missing: 4, unreadable_total: 1 }),
        scan({ id: 2 }),
        scan({ id: 1, state: "stopped" }),
      ),
  });
  await screen.findByRole("heading", { name: "Scans" });
  const rows = (await screen.findAllByRole("listitem")).map(({ textContent }) => textContent);
  expect(rows[0]).toContain("Not started yetStarted by you");
  expect(rows[1]).toContain("Waits for you in 2 min");
  expect(rows[1]).toContain("20 of 62 files were not found.");
  expect(rows[2]).toContain("2 new files, 1 file replaced, 4 files gone1 folder could not be read");
  expect(rows[3]).toContain("By scheduleFinished in 2 min3,420 files seenNothing had changed");
  expect(rows[4]).not.toContain("Nothing had changed");
  const tabs = within(screen.getByRole("navigation", { name: "Activity" }));
  expect(tabs.getByRole("link", { name: "Scans" }).getAttribute("aria-current")).toBe("page");
});

test("a scan leads to what it found: the episode, or the season when there are several", async () => {
  const its = { title_id: 4, kind: "series", name: "Show", year: 2015 } as const;
  const about = [
    { ...its, season: 2, episode: 6, episode_name: "Six", episode_id: 106 },
    { ...its, season: 1, episode: null, episode_name: null, episode_id: null },
  ];
  open("", { "GET /scans": () => page(scan({ added: 9, about, about_total: 5 })) });
  const found = await screen.findByRole("list", { name: "What changed" });
  const links = within(found).getAllByRole("link");
  expect(links.map((link) => [link.textContent, link.getAttribute("href")])).toEqual([
    ["Show (2015), season 2, episode 6: Six", "/library/4?open=2&episodes=106#106"],
    ["Show (2015), season 1", "/library/4?open=1"],
  ]);
  expect(screen.getByText("and 3 more")).toBeTruthy();
});

test("an address from when the history had pages opens it, and it says how many entries there are", async () => {
  open("?tab=history&page=9");
  expect(await screen.findByText("2 entries", { ignore: "[role=status]" })).toBeTruthy();
  const [first, second] = await screen.findAllByRole("listitem");
  expect(first?.getAttribute("aria-setsize")).toBe("2");
  expect(second?.getAttribute("aria-posinset")).toBe("2");
});

test("a day that no calendar has is not asked for", async () => {
  const asked = open("?tab=history&from=2026-02-31&to=2024-02-29");
  await screen.findAllByRole("listitem");
  expect(asked).toEqual([{ to: "2024-02-29", ...FIRST }]);
});

test("all titles are shown with the other filters as they are", async () => {
  open("?tab=history&kind=replaced&from=2026-12-20&q=alien&title=4&page=2");
  fireEvent.click(await screen.findByRole("link", { name: "Show all titles" }));
  await waitFor(() => expect(address.query).toBe("?tab=history&kind=replaced&from=2026-12-20&q=alien"));
});

test.each(["", "?tab=history"])("under the name of the page, no heading of %o skips a level", async (at) => {
  open(at);
  await screen.findAllByRole("listitem");
  const levels = screen.getAllByRole("heading").map(({ tagName }) => Number(tagName[1]));
  expect(levels[0]).toBe(1);
  for (const [place, level] of levels.entries())
    expect(level).toBeLessThanOrEqual((levels[place - 1] ?? 0) + 1);
});

test.each([
  ["", "/scans", 5],
  ["?tab=history", "/activity", 10],
])(
  "at %o the list is loaded again while something changes, and once more at the end",
  async (at, path, pace) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let progress: object = { probes: 3 };
    let times = 0;
    let sinceTheEnd: number | undefined;
    open(at, {
      [`GET ${path}`]: () => {
        times += 1;
        if (sinceTheEnd !== undefined) sinceTheEnd += 1;
        return path === "/scans" ? page(scan({})) : page(event(1));
      },
      "GET /progress": () => {
        if ("waiting" in progress) sinceTheEnd ??= 0;
        return [200, { ...idle, ...progress }];
      },
    });
    await screen.findAllByRole("listitem");
    await pass(31);
    expect(Math.abs(times - 1 - 30 / pace)).toBeLessThanOrEqual(1);
    progress = { waiting: 5 };
    await pass(16);
    expect(sinceTheEnd).toBe(1);
    const settled = times;
    await pass(600);
    expect(times).toBe(settled);
    progress = { scans: 1, paused: true };
    await pass(600);
    expect(times).toBeLessThanOrEqual(settled + 1);
  },
);

test("a year that is being typed stays in its field, and is asked for once it is whole", async () => {
  const asked = open("?tab=history&from=2026-12-20");
  await screen.findAllByRole("listitem");
  const from = screen.getByLabelText<HTMLInputElement>("From");
  for (const day of ["0002-12-20", "0020-12-20", "0202-12-20"]) {
    fireEvent.change(from, { target: { value: day } });
    expect(from.value).toBe(day);
  }
  expect(address.query).toContain("from=2026-12-20");
  fireEvent.change(from, { target: { value: "2025-12-20" } });
  await waitFor(() => expect(asked.at(-1)).toMatchObject({ from: "2025-12-20" }));
  expect(asked).toHaveLength(2);
  fireEvent.change(from, { target: { value: "0002-12-20" } });
  fireEvent.blur(from);
  expect(from.value).toBe("2025-12-20");
});
