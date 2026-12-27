import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Route, Routes, useLocation } from "react-router";
import { expect, test } from "vitest";
import type { HistoryEvent, Scan } from "../api";
import { type Answers, type Asked, page, serve, show } from "../test-api";
import Activity from "./Activity";

const idle = { scans: 0, waiting: 0, probes: 0, checks: 0, evaluations: 0, paused: false, running: null };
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
const scan = (values: Partial<Scan>): Scan => ({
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
  ...values,
});

let address = "";
function Address() {
  const { search } = useLocation();
  address = search;
  return null;
}
function open(at: string, more: Answers = {}) {
  const asked: Asked["query"][] = [];
  serve({
    "GET /activity": ({ query }) => {
      asked.push(query);
      return [200, { items: [event(2), event(1)], total: 30, page: Number(query.page), pages: 2 }];
    },
    "GET /scans": () => page(scan({})),
    "GET /languages": () => page(),
    "GET /roots": () => page(),
    "GET /servers": () => page(),
    "GET /progress": () => [200, idle],
    ...more,
  });
  show(
    <>
      <Address />
      <Routes>
        <Route path="/activity" element={<Activity />} />
      </Routes>
    </>,
    `/activity${at}`,
  );
  return asked;
}

test("the filters of the history are in the address and are asked for", async () => {
  const asked = open("?tab=history&kind=replaced&type=video&from=2026-12-20&title=4&page=2");
  expect(await screen.findAllByRole("listitem")).toHaveLength(2);
  expect(asked).toEqual([{ kind: "replaced", type: "video", from: "2026-12-20", title: "4", page: "2" }]);
  expect(screen.getByText(/^Only of/).textContent).toBe("Only of Alien. Show all titles");
  fireEvent.change(screen.getByLabelText("What"), { target: { value: "gone" } });
  await waitFor(() => expect(address).toBe("?tab=history&kind=gone&type=video&from=2026-12-20&title=4"));
  fireEvent.change(screen.getByLabelText("To"), { target: { value: "2026-12-24" } });
  await waitFor(() => expect(asked.at(-1)).toMatchObject({ kind: "gone", to: "2026-12-24", page: "1" }));
  fireEvent.change(screen.getByRole("searchbox"), { target: { value: "alien" } });
  await waitFor(() => expect(asked.at(-1)).toMatchObject({ q: "alien" }));
});

test("what makes no sense in the address is not asked for", async () => {
  const asked = open("?tab=history&kind=toString&type=x&from=soon&to=0002-01-01&title=-1&page=0");
  await screen.findAllByRole("listitem");
  expect(asked).toEqual([{ page: "1" }]);
});

test("a filter that nothing fits can be taken back", async () => {
  open("?tab=history&kind=gone", { "GET /activity": () => page() });
  await screen.findByText("Nothing here matches.");
  fireEvent.click(screen.getByRole("link", { name: "Show everything" }));
  await screen.findByText("Nothing has changed yet.");
  expect(address).toBe("?tab=history");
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
