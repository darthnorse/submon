import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import type { BatchItem, Place as BatchPlace, Download } from "../api";
import Activity from "../pages/Activity";
import {
  type Answers,
  type Asked,
  address,
  batch,
  download,
  idle,
  page,
  pass,
  refusal,
  serve,
  show,
} from "../test-api";
import { paceOf } from "./Batches";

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
  next_try: null,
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
const plain = ({ textContent }: Element) => textContent;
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
  expect(rows[0]).toMatch(/allow no more downloads for now\. SubMon goes on by itself .* at \d\d:\d\d\./);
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
  expect(rows[1]).toContain("The subtitle sites have none");
  expect(rows[2]).toContain("no longer missing");
  expect(rows[3]).toContain("may not save subtitles in this library folder");
  expect(rows[4]).toContain("until the folder of this video is available again");
  expect(rows[5]).toContain("Show/6.mkv");
  expect(screen.getAllByRole("link", { name: /^Show \(2015\), season 2/ })[0]?.getAttribute("href")).toBe(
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
  await screen.findByText(/have only those that you did not keep/);
});

const tomorrow = () => new Date(Date.now() + 86_400_000).toISOString();
const ofFolder = { id: 5, root_id: 1, name: "Films", season: null, titles: 0 };

test("the list that SubMon fills by itself names its folder, and has no end to wait for", async () => {
  open("?tab=downloads", {
    "GET /batches": () =>
      page(batch(ofFolder, { saved: 12, later: 3, for_you: 1 }), batch({ id: 9 }, { waiting: 2 })),
  });
  const [first] = await texts();
  expect(first).toContain("New videos in Films");
  expect(first).toContain("12 saved, 1 for you to decide, 3 not found yet");
  expect(first).toContain("SubMon gets these by itself");
  expect(first).not.toContain("to go");
  expect(first).not.toContain("Asked for");
  expect(screen.getAllByRole("button", { name: "Cancel what is left" })).toHaveLength(1);
});

test("what it saved last is named, and each name opens the video", async () => {
  const film = { title_id: 9, kind: "movie", name: "Alien", year: 1979 } as const;
  const none = { season: null, episode: null, episode_name: null, episode_id: null };
  const part = { ...item(5, "saved").place, episode_name: "Part 5" } as BatchPlace;
  open("?tab=downloads", {
    "GET /batches": () =>
      page(batch({ ...ofFolder, last_saved: [part, { ...film, ...none }] }, { saved: 2 })),
  });
  const saved = await screen.findByRole("list", { name: "Last saved" });
  const links = within(saved).getAllByRole("link");
  expect(links.map((link) => [plain(link), link.getAttribute("href")])).toEqual([
    ["Show (2015), season 2, episode 5: Part 5", "/library/4?open=2&episodes=105#105"],
    ["Alien (1979)", "/library/9"],
  ]);
});

test("nothing is named where nothing was saved", async () => {
  open("?tab=downloads", { "GET /batches": () => page(batch(ofFolder, { later: 1 })) });
  await texts();
  expect(screen.queryByText("Last saved")).toBeNull();
});

test("downloads that are kept for the owner hold it up", async () => {
  open("?tab=downloads", {
    "GET /batches": () =>
      page(batch({ ...ofFolder, held_by: "reserve", retry_at: tomorrow() }, { waiting: 2 })),
  });
  const [first] = await texts();
  expect(first).toMatch(/2 to go/);
  expect(first).toMatch(
    /What is left for today is kept for you\. SubMon goes on by itself .* at \d\d:\d\d\./,
  );
  expect(screen.queryByRole("button", { name: /Cancel/ })).toBeNull();
});

test("when no site can be used now it says when it goes on", async () => {
  open("?tab=downloads", {
    "GET /batches": () =>
      page(
        batch({ held_by: "rate_limit", retry_at: tomorrow() }, { waiting: 2 }),
        batch({ id: 6, held_by: "transient" }, { waiting: 2 }),
        batch({ id: 5, held_by: "auth" }, { waiting: 2 }),
      ),
  });
  const rows = await texts();
  expect(rows[0]).toMatch(
    /All subtitle sites allow no more downloads for now\. SubMon goes on by itself .* at \d\d:\d\d\./,
  );
  expect(rows[1]).toContain("The subtitle sites did not answer properly. SubMon tries again soon.");
  expect(rows[2]).toContain("The subtitle sites refused your account or key.");
});

test("one that waits for its site says so", async () => {
  open("?tab=downloads&batch=7", {
    "GET /batches": () => page(batch()),
    "GET /batches/7": () => [200, batch({}, { waiting: 3 })],
    "GET /batches/7/items": () =>
      page(
        item(1, "waiting"),
        item(2, "waiting", { error: "rate_limit" }),
        item(3, "waiting", { error: "transient" }),
      ),
  });
  const rows = await texts();
  expect(rows[0]).toContain("Waits for its turn.");
  expect(rows[1]).toContain("Waits for a subtitle site that allows no more downloads for now.");
  expect(rows[2]).toContain("Waits for a subtitle site that did not answer properly.");
});

test("a list that was switched off promises nothing", async () => {
  open("?tab=downloads", {
    "GET /batches": () => page(batch({ ...ofFolder, goes_on: false }, { saved: 1, later: 3, waiting: 2 })),
  });
  const [first] = await texts();
  expect(first).toContain("1 saved, 5 not found");
  expect(first).toContain("SubMon looks for no more");
  expect(first).not.toContain("to go");
  expect(screen.getByRole("link", { name: "Libraries" }).getAttribute("href")).toBe("/settings/libraries");
});

test("what was not found yet says why, and when SubMon tries again", async () => {
  const next_try = tomorrow();
  const items = [
    item(1, "later", { next_try }),
    item(2, "later", { next_try, error: "none_left" }),
    item(3, "later", { next_try, error: "title_only" }),
    item(4, "later", { next_try: "2026-01-01T00:00:00Z", error: "folder_away" }),
    item(5, "later", { next_try, error: "transient" }),
    item(6, "asking", { next_try, download: download({ ...question, file_id: 6 }) }),
    item(7, "later"),
  ];
  open("?tab=downloads&batch=5&show=later", {
    "GET /batches": () => page(),
    "GET /batches/5": () => [200, batch(ofFolder, { later: 6, for_you: 1 })],
    "GET /batches/5/items": () => page(...items),
  });
  const rows = await texts();
  const again = /Tries again \d+ \w+ \d{4} at \d\d:\d\d\./;
  expect(rows[0]).toMatch(/have none for this video yet\./);
  expect(rows[0]).toMatch(again);
  expect(rows[1]).toContain("Nothing that the subtitle sites have surely fits.");
  expect(rows[2]).toContain("only the title in common");
  expect(rows[3]).toContain("until the folder of this video is available again");
  expect(rows[3]).toContain("Tries again soon.");
  expect(rows[4]).toContain("Not every subtitle site answered properly.");
  expect(rows[4]).not.toContain("Try again");
  expect(rows[5]).toMatch(/SubMon goes on looking for a better one\. Tries again/);
  expect(rows[6]).not.toContain("Tries again");
  expect(screen.getByRole("link", { name: /^Not found yet ?6/ }).getAttribute("aria-current")).toBe("page");
});

test("only the list of a folder has a part for what is tried again", async () => {
  open("?tab=downloads&batch=7", {
    "GET /batches": () => page(),
    "GET /batches/7": () => [200, batch({}, { saved: 1 })],
    "GET /batches/7/items": () => page(item(1, "saved")),
  });
  await texts();
  expect(screen.queryByRole("link", { name: /^Not found yet/ })).toBeNull();
});

const asksAbout = (id: number, name: string, new_videos_waiting: number | null) => ({
  ...{ id, name, new_videos_waiting },
  health: "ok",
});

test.each([
  ["Get subtitles", true, "SubMon gets the subtitles for the new videos in \u2068Films\u2069."],
  ["Leave them out", false, "The new videos in \u2068Films\u2069 were left out."],
])("very many new videos wait for a yes: %s", async (name, get, said) => {
  let now: number | null = 1240;
  const sent = open("?tab=downloads", {
    "GET /batches": () => page(batch({}, { for_you: 2 })),
    "GET /roots": () => page(asksAbout(1, "Films", now), asksAbout(2, "Shows", null)),
    "POST /roots/1/new-videos": () => {
      now = null;
      return [200, asksAbout(1, "Films", null)];
    },
  });
  const asked = await screen.findByText(/^1,240 new videos in/);
  expect(asked.textContent).toBe("1,240 new videos in Films. Get their subtitles?");
  expect(screen.queryByText(/new videos in Shows/)).toBeNull();
  await screen.findByRole("link", { name: /^Downloads ?3/ });
  const button = screen.getByRole("button", { name: `${name} in Films` });
  button.focus();
  fireEvent.click(button);
  const answer = await screen.findByText(said);
  await waitFor(() => expect(document.activeElement).toBe(answer));
  expect(sent).toEqual([{ method: "POST", path: "/roots/1/new-videos", body: { get } }]);
  expect(screen.queryByText(/^1,240 new videos in/)).toBeNull();
});

test("a question about new videos that was answered elsewhere goes", async () => {
  let now: number | null = 101;
  open("?tab=downloads", {
    "GET /batches": () => page(),
    "GET /roots": () => page(asksAbout(1, "Films", now)),
    "POST /roots/1/new-videos": () => {
      now = null;
      return refusal(409, "nothing_to_accept", "This was answered already.");
    },
  });
  fireEvent.click(await screen.findByRole("button", { name: "Get subtitles in Films" }));
  await screen.findByText("This was answered already.");
  await waitFor(() => expect(screen.queryByText(/new videos in/)).toBeNull());
});

test("one that took the place of another says so, also when that is undone", async () => {
  const saved = { state: "saved", path: "Show/1.sv.srt", replaced: true, can_undo: true } as const;
  let now = download({ ...saved, ended_at: new Date().toISOString() });
  open("?tab=downloads&batch=5", {
    "GET /batches": () => page(),
    "GET /batches/5": () => [200, batch(ofFolder, { saved: 1 })],
    "GET /batches/5/items": () => page(item(1, "saved", { download: now })),
    "POST /downloads/3/undo": () => {
      now = download({ ...saved, state: "undone", can_undo: false });
      return [200, now];
    },
  });
  await screen.findByText(/took the place of one whose timing could not be confirmed/);
  fireEvent.click(screen.getByRole("button", { name: "Undo" }));
  await screen.findByText(/is again as it was/);
});

test("the first list that SubMon begins by itself appears on the open page", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  let now = page();
  open("?tab=downloads", { "GET /batches": () => now });
  await screen.findByText("No missing subtitles were asked for yet.");
  now = page(batch(ofFolder, { saved: 1 }));
  await pass(31);
  expect((await texts())[0]).toContain("New videos in Films");
  vi.useRealTimers();
});

const ofOlder = { ...ofFolder, id: 6, is_older: true, left: 4210 };

test("the list of the videos that were there before says how far it is", async () => {
  open("?tab=downloads", {
    "GET /batches": () =>
      page(
        batch(ofFolder, { saved: 12, for_you: 2 }),
        batch({ ...ofOlder, days_left: 21 }, { waiting: 2, saved: 310, for_you: 7, later: 95 }),
      ),
  });
  const list = await screen.findByRole("list", { name: "Downloads" });
  const second = list.children[1]?.textContent;
  expect(second).toContain("Older videos in Films");
  expect(second).toContain("4,210 to go, 310 saved, 7 for you to decide, 95 not found yet");
  expect(second).toContain("It takes about 3 weeks more.");
  const tabs = within(screen.getByRole("navigation", { name: "Activity" }));
  expect(tabs.getByRole("link", { name: /^Downloads ?2$/ })).toBeTruthy();
});

test("in the first day nothing is said of how long it takes", async () => {
  open("?tab=downloads", { "GET /batches": () => page(batch(ofOlder)) });
  expect((await texts())[0]).not.toContain("It takes");
});

test("when all older videos were looked for it says so", async () => {
  open("?tab=downloads", {
    "GET /batches": () =>
      page(
        batch({ ...ofOlder, left: 0 }, { saved: 3 }),
        batch({ ...ofOlder, id: 8, left: 0 }, { working: 1 }),
        batch({ ...ofOlder, id: 9, left: null, goes_on: false }, { saved: 3 }),
      ),
  });
  const rows = await texts();
  expect(rows[0]).toContain("SubMon has looked for all of them.");
  expect(rows[1]).not.toContain("looked for all");
  expect(rows[2]).not.toContain("looked for all");
});

test("older videos leave downloads for new ones too", async () => {
  open("?tab=downloads", {
    "GET /batches": () => page(batch({ ...ofOlder, held_by: "reserve", retry_at: tomorrow() })),
  });
  expect((await texts())[0]).toMatch(
    /What is left for today is kept for new videos and for you\. SubMon goes on by itself .* at \d\d:\d\d\./,
  );
});

test("an older video that was replaced counts as new", async () => {
  open("?tab=downloads&batch=6", {
    "GET /batches": () => page(),
    "GET /batches/6": () => [200, batch(ofOlder, { not_saved: 1 })],
    "GET /batches/6/items": () => page(item(1, "skipped", { error: "video_changed" })),
  });
  expect((await texts())[0]).toContain("Left out, as the video was replaced. It counts as new now.");
});

test("an older video that could not be looked for yet says why, and when it is tried again", async () => {
  open("?tab=downloads&batch=6", {
    "GET /batches": () => page(),
    "GET /batches/6": () => [200, batch(ofOlder, { waiting: 2 })],
    "GET /batches/6/items": () =>
      page(
        item(1, "waiting", { error: "permanent", next_try: tomorrow() }),
        item(2, "waiting", { error: "transient", next_try: tomorrow() }),
      ),
  });
  const rows = await texts();
  expect(rows[0]).toMatch(/Not every subtitle site answered properly\.Tries again .* at \d\d:\d\d\./);
  expect(rows[1]).toMatch(/did not answer properly\.Tries again/);
});

test.each([
  [batch(ofOlder), 10_000],
  [batch(ofFolder, { working: 1 }), 3_000],
  [batch({ ...ofOlder, held_by: "reserve" }), 30_000],
  [batch({ ...ofOlder, left: 0 }), 30_000],
])("the page asks again as often as something changes (%#)", (one, pace) => expect(paceOf([one])).toBe(pace));

test("while the folder is away it says what the older videos wait for", async () => {
  open("?tab=downloads", { "GET /batches": () => page(batch({ ...ofOlder, left: null }, { saved: 2 })) });
  const [first] = await texts();
  expect(first).toContain("SubMon goes on when the folder is available again.");
  expect(first).not.toContain("looked for all");
});
