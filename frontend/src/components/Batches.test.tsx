import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { expect, test } from "vitest";
import type { BatchItem, Download } from "../api";
import Activity from "../pages/Activity";
import {
  type Answers,
  type Asked,
  address,
  batch,
  download,
  idle,
  page,
  refusal,
  serve,
  show,
} from "../test-api";

const question: Partial<Download> = {
  state: "asking",
  question: "language_unconfirmed",
  detected: { language: "sv", runner_up: "nb", reason: "close_languages" } as Download["detected"],
};
const item = (id: number, outcome: BatchItem["outcome"], values: Partial<BatchItem> = {}): BatchItem => ({
  id,
  file_id: id,
  place: {
    title_id: 4,
    kind: "series",
    name: "Show",
    year: 2015,
    season: 2,
    episode: id,
    episode_name: null,
    episode_id: 100 + id,
  },
  path: `Show/${id}.mkv`,
  language: "sv",
  outcome,
  error: null,
  others_tried: 0,
  download: null,
  ...values,
});

function open(at: string, more: Answers) {
  return serveAndShow(at, {
    "GET /languages": () => page({ code: "sv", name: "Swedish", variants: [], files: 1 }),
    "GET /progress": () => [200, idle],
    "GET /roots": () => page(),
    "GET /servers": () => page(),
    "GET /scans": () => page(),
    ...more,
  });
}
function serveAndShow(at: string, answers: Answers) {
  const sent = serve(answers);
  show(<Activity />, `/activity${at}`);
  return sent;
}
const texts = async () => (await screen.findAllByRole("listitem")).map(({ textContent }) => textContent);

test("each press is listed with what became of it, and the tab counts what waits for the owner", async () => {
  const at = new Date(Date.now() + 3 * 86_400_000).toISOString();
  open("?tab=downloads", {
    "GET /batches": () =>
      page(
        batch(
          { id: 9, name: null, season: null, titles: 14, held_by: "rate_limit", retry_at: at },
          { waiting: 30, saved: 20 },
        ),
        batch({ id: 8, held_by: "auth", retry_at: at }, { waiting: 1 }),
        batch({ id: 7 }, { saved: 8, for_you: 2, not_saved: 1 }),
      ),
  });
  const rows = await texts();
  expect(rows[0]).toContain("14 titles");
  expect(rows[0]).toContain("30 to go, 20 saved");
  expect(rows[0]).toMatch(/allows no more downloads for now\. SubMon goes on by itself .* at \d\d:\d\d\./);
  expect(rows[1]).toContain("refused your account");
  expect(screen.getByRole("link", { name: "Subtitle providers" }).getAttribute("href")).toBe(
    "/settings/providers",
  );
  expect(rows[2]).toContain("Show, season 2");
  expect(rows[2]).toContain("8 saved, 2 for you to decide, 1 not saved");
  expect(screen.getAllByRole("button", { name: "Cancel what is left" })).toHaveLength(2);
  const tabs = within(screen.getByRole("navigation", { name: "Activity" }));
  expect(tabs.getByRole("link", { name: /^Downloads ?2/ }).getAttribute("aria-current")).toBe("page");
});

test("before the first one it says where to begin", async () => {
  open("?tab=downloads", { "GET /batches": () => page() });
  await screen.findByText("No missing subtitles were asked for yet.");
});

test("cancelling ends what is left", async () => {
  let now = batch({}, { waiting: 3, saved: 1 });
  const sent = open("?tab=downloads", {
    "GET /batches": () => page(now),
    "POST /batches/7/cancel": () => {
      now = batch({}, { saved: 1, not_saved: 3 });
      return [200, now];
    },
  });
  fireEvent.click(await screen.findByRole("button", { name: "Cancel what is left" }));
  await screen.findByText(/^1 saved, 3 not saved/);
  expect(sent.map(({ path }) => path)).toEqual(["/batches/7/cancel"]);
  expect(screen.queryByRole("button", { name: "Cancel what is left" })).toBeNull();
});

test("one of them shows each subtitle, and why it was not saved", async () => {
  const asked: Asked["query"][] = [];
  const items = [
    item(1, "unsure", { error: "machine_translated" }),
    item(2, "nothing_found"),
    item(3, "skipped", { error: "not_missing" }),
    item(4, "failed", { error: "not_allowed" }),
    item(5, "waiting", { error: "folder_away" }),
    item(6, "cancelled", { place: null }),
  ];
  open("?tab=downloads&batch=7", {
    "GET /batches": () => page(batch()),
    "GET /batches/7": () => [200, batch({}, { waiting: 1, for_you: 1, not_saved: 4 })],
    "GET /batches/7/items": ({ query }) => {
      asked.push(query);
      return page(...(query.show === "all" ? items : items.slice(0, 1)));
    },
  });
  const rows = await texts();
  expect(rows[0]).toContain("Show (2015), season 2, episode 1Swedish");
  expect(rows[0]).toContain("Nothing was fetched. What was found was translated by a machine.");
  expect(rows[1]).toContain("OpenSubtitles.com has none");
  expect(rows[2]).toContain("no longer missing");
  expect(rows[3]).toContain("may not save subtitles in this library folder");
  expect(rows[4]).toContain("until the folder of this video is available again");
  expect(rows[5]).toContain("Show/6.mkv");
  expect(screen.getAllByRole("link", { name: "Show (2015)" })[0]?.getAttribute("href")).toBe(
    "/library/4?open=2&episodes=101#101",
  );
  fireEvent.click(screen.getByRole("link", { name: /^For you ?1/ }));
  await waitFor(() => expect(screen.getAllByRole("listitem")).toHaveLength(1));
  expect(address.query).toBe("?tab=downloads&batch=7&show=for_you");
  expect(asked.at(-1)?.show).toBe("for_you");
});

test("a question is answered in the list", async () => {
  let now = item(1, "asking", { download: download(question) });
  const sent = open("?tab=downloads&batch=7", {
    "GET /batches": () => page(batch()),
    "GET /batches/7": () => [200, batch({}, now.outcome === "asking" ? { for_you: 1 } : { saved: 1 })],
    "GET /batches/7/items": () => page(now),
    "POST /downloads/3/answer": () => {
      const saved = download({
        ...{ state: "saved", can_undo: true },
        ...{ path: "Show/1.sv.srt", ended_at: "2026-12-28T01:02:00Z" },
      });
      now = item(1, "saved", { download: saved });
      return [200, saved];
    },
  });
  await screen.findByText(/cannot tell from the text for certain that it is .Spanish/);
  fireEvent.click(screen.getByRole("button", { name: "Save it anyway" }));
  await screen.findByText("1.sv.srt");
  expect(sent.map(({ path, body }) => [path, body])).toEqual([["/downloads/3/answer", { answer: "save" }]]);
  expect(screen.getByRole("button", { name: "Undo" })).toBeTruthy();
});

test("one that is gone says so", async () => {
  open("?tab=downloads&batch=70", { "GET /batches": () => page() });
  await screen.findByText("These downloads are not known any more.");
});

test("a question that was answered elsewhere goes when the answer is refused", async () => {
  let now = item(1, "asking", { download: download(question) });
  open("?tab=downloads&batch=7", {
    "GET /batches": () => page(batch()),
    "GET /batches/7": () => [200, batch({}, { for_you: 1 })],
    "GET /batches/7/items": () => page(now),
    "POST /downloads/3/answer": () => {
      now = item(1, "refused", { download: download({ state: "refused", error: "discarded" }) });
      return refusal(409, "nothing_asked", "It asks nothing any more.");
    },
  });
  fireEvent.click(await screen.findByRole("button", { name: "Save it anyway" }));
  await screen.findByText(/You discarded it/);
  expect(screen.queryByRole("button", { name: "Save it anyway" })).toBeNull();
});

test("a result that was not kept is not said to be missing at the site", async () => {
  open("?tab=downloads&batch=7", {
    "GET /batches": () => page(batch()),
    "GET /batches/7": () => [200, batch({}, { not_saved: 1 })],
    "GET /batches/7/items": () => page(item(1, "nothing_found", { error: "none_left" })),
  });
  await screen.findByText(/has only those that you did not keep/);
});
