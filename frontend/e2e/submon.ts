import { type ChildProcess, spawn } from "node:child_process";
import { mkdirSync, renameSync } from "node:fs";
import { createInterface } from "node:readline";
import { AxeBuilder } from "@axe-core/playwright";
import { test as base, expect, type Page } from "@playwright/test";

export const PASSWORD = "correct horse battery";

interface Addresses {
  submon: string;
  /** Where the libraries are, as SubMon sees it. */
  media: string;
  /** The same for a test that changes a file. */
  files: string;
  plex: string;
  jellyfin: string;
  emby: string;
  token: string;
  user: string;
  password: string;
}

/** As `Options` in backend/tests/web_server.py. */
interface Options {
  films?: number;
  mounted?: boolean;
  plex_expires_in?: number;
  plex_listed?: boolean;
  has_app_key?: boolean;
  /** The lines of Winter Light are spoken in it, and its picture has a clock. With `hasExample`. */
  has_speech?: boolean;
  /** What SubMon does by itself takes seconds and not hours. */
  is_quick?: boolean;
  /** With the library of backend/tests/gen/example.py. It is made once for a run, and copied for each test. */
  hasExample?: boolean;
  /** The same with that of backend/tests/gen/household.py, which looks like the one of a home. */
  hasHousehold?: boolean;
}

/** What the server for the tests does when it is told in these words. */
type Event =
  | "add episode 5"
  | "ask about each new video"
  | "give the downloads back"
  | "have no subtitles"
  | "keep only season 1"
  | "leave eight downloads"
  | "put an early text beside Winter Light"
  | "put another text beside Winter Light"
  | "replace Winter Light"
  | "restart SubMon"
  | "switch SubVault off"
  | "switch SubVault on"
  | "use up OpenSubtitles.com";

export interface SubMon extends Addresses {
  let: (event: Event) => Promise<unknown>;
  allowAtPlex: () => Promise<unknown>;
  /** Every token that a user got by signing in stops working. */
  endSignIns: () => Promise<unknown>;
  /** The library of the films gets another id at every server. */
  makeLibraryAnew: () => Promise<unknown>;
  /** Of those that the subtitle site allows. */
  leaveTwoDownloads: () => Promise<unknown>;
  switchJellyfinOff: () => Promise<unknown>;
  /** A Spanish one of Winter Light, in its own storage. */
  keepSubtitleInJellyfin: () => Promise<unknown>;
  /** Thirty days of coverage and events, once everything is read. */
  writeThirtyDays: () => Promise<unknown>;
  /** 100,000 of them, within a year. */
  writeManyEvents: () => Promise<unknown>;
  /** 5,000 movies and 1,000 shows, and a subtitle for no video next to each movie. */
  writeManyTitles: () => Promise<unknown>;
}

/** Where to put a picture of every screen. Without it, they are only checked. */
export const PICTURES = process.env.SUBMON_PICTURES;

class Server {
  private readonly process: ChildProcess;
  private readonly lines: AsyncIterator<string>;

  constructor(options: Record<string, unknown> & { folder: string }) {
    const serve = (more = {}) => [
      "uv",
      "run",
      "python",
      "tests/web_server.py",
      JSON.stringify({ ...options, ...more }),
    ];
    // In a picture, a path is as short as at home.
    const mount = ["-c", 'mount --bind "$0" /media && exec "$@"', `${options.folder}/media`];
    const [command = "", ...rest] = PICTURES
      ? ["unshare", "--map-root-user", "--mount", "sh", ...mount, ...serve({ mounted_at: "/media" })]
      : serve();
    this.process = spawn(command, rest, {
      cwd: "../backend",
      stdio: ["pipe", "pipe", "inherit"],
    });
    if (!this.process.stdout) throw new Error("no output");
    this.lines = createInterface({ input: this.process.stdout })[Symbol.asyncIterator]();
  }

  async answer() {
    const { value, done } = await this.lines.next();
    if (done) throw new Error("The server for the tests has ended.");
    return JSON.parse(value);
  }

  ask(line: string) {
    this.process.stdin?.write(`${line}\n`);
    return this.answer();
  }

  async stop() {
    const ended = new Promise((resolve) => this.process.once("exit", resolve));
    this.process.stdin?.end();
    await ended;
  }
}

interface Fixtures {
  options: Options;
  submon: SubMon;
}

/** Before a picture in WebKit, Playwright adds a style of its own, which the security policy refuses. */
const REFUSED_STYLE = "Refused to apply a stylesheet because";
let photographs = 0;

/** WebKit can draw no picture that is higher, in pixels of the screen. */
const HIGHEST = 32_000;

export async function photograph(page: Page, path: string, isWhole = true) {
  const height = await page.evaluate(() => document.documentElement.scrollHeight * devicePixelRatio);
  const fullPage = isWhole && height < HIGHEST;
  if (page.context().browser()?.browserType().name() === "webkit") photographs += 1;
  await page.screenshot({ path, fullPage });
}

export async function inBothThemes(page: Page, name: string, isWhole = true) {
  for (const colorScheme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme });
    await expectAccessible(page);
    if (PICTURES) await photograph(page, `${PICTURES}/${name}-${colorScheme}.png`, isWhole);
  }
}

/** The page in each width, light and dark: usable by everybody, and nothing beyond the edge. */
export async function look(page: Page, name: string, { widths = [1440, 390, 320], isWhole = true } = {}) {
  for (const width of widths) {
    await page.setViewportSize({ width, height: width > 1000 ? 900 : 844 });
    await inBothThemes(page, `${name}-${width}`, isWhole);
    await expectNoSidewaysScrolling(page);
  }
  await page.setViewportSize({ width: 1440, height: 900 });
}

/** Every test has a SubMon of its own, before its first setup. */
export const test = base.extend<Fixtures>({
  options: [{}, { option: true }],

  submon: async ({ options: { hasExample, hasHousehold, ...options } }, use, info) => {
    const folder = info.outputPath("submon");
    mkdirSync(`${folder}/media`, { recursive: true });
    const web = `${import.meta.dirname}/../dist`;
    const example = `${info.project.outputDir}/${hasHousehold ? "household" : "example"}`;
    const made = { ...((hasExample || hasHousehold) && { example }), is_household: Boolean(hasHousehold) };
    const server = new Server({ ...options, ...made, folder, web });
    const addresses: Addresses = await server.answer();
    await use({
      ...addresses,
      let: (event) => server.ask(event),
      allowAtPlex: () => server.ask("allow at Plex"),
      endSignIns: () => server.ask("end the sign-ins at Jellyfin"),
      makeLibraryAnew: () => server.ask("make the first library anew"),
      leaveTwoDownloads: () => server.ask("leave two downloads"),
      keepSubtitleInJellyfin: () => server.ask("keep a subtitle in Jellyfin"),
      switchJellyfinOff: () => server.ask("switch Jellyfin off"),
      writeThirtyDays: () => server.ask("write thirty days"),
      writeManyEvents: () => server.ask("write many events"),
      writeManyTitles: () => server.ask("write many titles"),
    });
    await server.stop();
  },

  baseURL: async ({ submon }, use) => use(submon.submon),

  context: async ({ context, submon }, use) => {
    const problems: string[] = [];
    photographs = 0;
    context.on("console", (message) => {
      // The browser reports every refusal of the API too, which the page shows in words.
      const isRefusal = message.location().url.startsWith(`${submon.submon}/api/`);
      if (message.type() === "error" && !isRefusal) problems.push(message.text());
    });
    context.on("weberror", (error) => problems.push(String(error.error())));
    await context.route(
      (url) => url.origin !== submon.submon,
      (route) => {
        const { hostname } = new URL(route.request().url());
        if (hostname === "app.plex.tv") {
          return route.fulfill({ contentType: "text/html", body: "<title>Plex</title><h1>Sign in</h1>" });
        }
        problems.push(`A request to ${hostname}`);
        return route.abort();
      },
    );
    await use(context);
    const own = problems.filter((problem) => problem.startsWith(REFUSED_STYLE)).slice(0, photographs);
    for (const problem of own) problems.splice(problems.indexOf(problem), 1);
    expect(problems).toEqual([]);
  },
});

export { expect };

/** Answers for the title 1 with seasons of so many episodes, more than any example has files. The first one has
 * the ids from 1. */
export async function makeLongSeason(page: Page, length: number, seasons = 1) {
  const wanted = ["en", "es", "sv", "da"];
  const statuses = (n: number) => ["embedded", "embedded", n % 3 ? "external" : "missing", "missing"];
  const files = Array.from({ length: length * seasons }, (_, at) => ({
    ...{ id: at + 1, root_id: 2, root_name: "Series", root_path: "/media/tv", root_health: "ok" },
    ...{
      path: `Long/Long S0${Math.floor(at / length) + 1}E${(at % length) + 1}.mkv`,
      size: 1e9,
      modified: "2026-12-01T00:00:00Z",
    },
    ...{ missing_since: null, duration: 1500, state: "ok", read_before: false, message: null },
    ...{
      profile: { id: 1, name: "Family" },
      profile_source: "default",
      tracks: [],
      subtitles: [],
      on_server: [],
    },
    languages: wanted.map((language, place) => {
      const status = statuses(at)[place];
      const reason = status === "missing" ? "none" : "present";
      return {
        language,
        required: true,
        status,
        reason,
        choice: language,
        tracks: [],
        subtitles: [],
        on_server: [],
      };
    }),
  }));
  const episodes = files.map(({ id, languages }, at) => ({
    ...{ id, number: (at % length) + 1, name: `The one with number ${id}`, file_ids: [id], audio: ["en"] },
    languages: languages.map(({ language, required, status }) => ({ language, required, status })),
    other_languages: at % 5 ? [] : ["fr"],
  }));
  const counts = { embedded: length, external: 0, missing: 0, unknown: 0, not_needed: 0, percent: 100 };
  const languages = wanted.map((language) => ({ ...counts, language, required: true, status: null }));
  const title = {
    ...{ id: 1, kind: "series", name: "Long", year: 2001, poster: null, background: null, summary: null },
    ...{
      videos: length,
      unread: 0,
      away: 0,
      file_count: length,
      duration: null,
      folders: ["/media/tv/Long"],
    },
    ...{ audio: ["en"], profiles: [{ id: 1, name: "Family" }], imdb_id: null, tmdb_id: null, tvdb_id: null },
    ...{ pick: { profile_id: null, differs: false }, other_languages: [], languages, files },
    ...{ unnumbered: [], unnumbered_languages: [] },
    seasons: Array.from({ length: seasons }, (_, at) => ({
      ...{ season: at + 1, languages },
      episodes: episodes.slice(at * length, (at + 1) * length),
    })),
  };
  await page.route("**/api/v1/titles/1", (route) => route.fulfill({ json: title }));
  await page.route("**/api/v1/titles/1/lanes*", (route) =>
    route.fulfill({ json: { items: [], total: 0, skip: 0 } }),
  );
}

/** Answers for the map with a show of so many episodes, which is the title 1. */
export async function makeLongShow(page: Page, seasons: number, length: number) {
  const statuses = ["embedded", "external", "missing", "both", "unknown", "embedded", "missing"];
  const show = {
    ...{ type: "show", id: 1, name: "Long", year: 2001, unnumbered: [] },
    ...{ embedded: 300, external: 100, missing: 200, unknown: 0, not_needed: 0, percent: 66 },
    seasons: Array.from({ length: seasons }, (_, at) => ({
      season: at + 1,
      episodes: Array.from({ length }, (_, place) => {
        const id = at * length + place + 1;
        const name = `The one with number ${id}`;
        return { id, number: place + 1, name, file_id: id, status: statuses[(id * 5) % 7] };
      }),
    })),
  };
  const answer = { items: [show], total: 1, skip: 0, titles: 1, language: "es" };
  await page.route("**/api/v1/atlas?*", (route) => route.fulfill({ json: answer }));
}

/** Whether a long list has a row wherever one belongs in the window. */
export const expectFilled = (page: Page) =>
  expect
    .poll(() =>
      page.evaluate(() => {
        const rows = [...document.querySelectorAll("[data-row]")].map((row) => row.getBoundingClientRect());
        const gap = (side: string) => document.querySelector(`[data-gap=${side}]`);
        const [first, last] = [rows[0], rows.at(-1)];
        if (!first || !last) return false;
        return (!gap("before") || first.top <= 0) && (!gap("after") || last.bottom >= innerHeight);
      }),
    )
    .toBe(true);

/** The rows of a long list that are in the window: their ids, numbers and places. */
export const rowsInWindow = (page: Page) =>
  page.evaluate(() =>
    [...document.querySelectorAll<HTMLElement>("[data-row]")].flatMap((row) => {
      const { top, bottom } = row.getBoundingClientRect();
      const number = row.ariaRowIndex ? Number(row.ariaRowIndex) - 1 : Number(row.ariaPosInSet);
      return bottom > 0 && top < innerHeight ? [{ id: row.dataset.row, number, top: Math.round(top) }] : [];
    }),
  );

/** Whether the same rows are where they were, but for a part of a pixel. */
export const expectSamePlace = (page: Page, before: Awaited<ReturnType<typeof rowsInWindow>>) =>
  expect
    .poll(async () => {
      const now = await rowsInWindow(page);
      return before.filter(({ id, top }) => now.every((row) => row.id !== id || Math.abs(row.top - top) > 1));
    })
    .toEqual([]);

export const heading = (page: Page, name: string) => page.getByRole("heading", { name, exact: true });

/** By the search in the bar, which opens the library with it. */
export async function search(page: Page, text: string) {
  await page.keyboard.press("Control+k");
  const field = page.getByRole("combobox", { name: "Find a title" });
  await expect(field).toBeFocused();
  await field.fill(text);
  await field.press("Enter");
  await expect(field).not.toBeFocused();
}

export async function setPassword(page: Page) {
  await page.goto("/");
  await page.getByLabel("Password", { exact: true }).fill(PASSWORD);
  await page.getByLabel("The same password again").fill(PASSWORD);
  await page.getByRole("button", { name: "Set password" }).click();
  await expect(heading(page, "Media server")).toBeFocused();
}

/** By the API key of Jellyfin, for tests that are about what comes afterwards. */
export async function connect(page: Page, submon: SubMon) {
  await page.getByText("Jellyfin", { exact: true }).click();
  await page.getByText("API key", { exact: true }).click();
  await page.getByLabel("Address").fill(submon.jellyfin);
  await page.getByLabel("API key", { exact: true }).last().fill(submon.token);
  await page.getByRole("button", { name: "Connect" }).click();
  await expect(heading(page, "Libraries")).toBeFocused();
}

/** Films with 61 videos, and series with 12, on Jellyfin. All of them were scanned. */
export async function makeLibrary(page: Page, submon: SubMon) {
  await setPassword(page);
  await connect(page, submon);
  await page.getByRole("button", { name: "Add 2 folders" }).click();
  await expect(page.getByRole("button", { name: "Continue" })).toBeVisible();
  await page.goto("/settings/libraries");
  for (const videos of ["61", "12"]) {
    const folder = page.locator(".root", { has: page.getByText(videos, { exact: true }) });
    await expect(folder).toContainText("Last whole scan", { timeout: 20_000 });
  }
}

type Rule = Record<string, unknown>;

/** Sent from the page, as SubMon refuses changes that come from elsewhere. */
export async function send(page: Page, method: string, path: string, body: object) {
  const answer = await page.evaluate(
    async ([how, to, json]) => {
      const headers = { "Content-Type": "application/json" };
      const response = await fetch(`/api/v1${to}`, { method: how, headers, body: json });
      return { status: response.status, body: await response.json() };
    },
    [method, path, JSON.stringify(body)] as const,
  );
  expect(answer.status, JSON.stringify(answer.body)).toBeLessThan(300);
  return answer.body;
}

/** The rules of the default profile. Spanish counts in every variant, Portuguese and Chinese in one. */
export async function want(page: Page, codes: readonly string[], more: Rule = {}) {
  const [profile] = (await (await page.request.get("/api/v1/profiles")).json()).items;
  const variants: Record<string, string[]> = {
    es: ["es", "es-ES", "es-419"],
    pt: ["pt-BR"],
    zh: ["zh-Hans"],
  };
  const choices = (code: string) => variants[code] ?? [code];
  const rules = codes.map((language) => ({
    language,
    choices: choices(language),
    required: true,
    unless_audio: false,
    ...more,
  }));
  await send(page, "PUT", `/profiles/${profile.id}`, { ...profile, rules });
}

export async function untilIdle(page: Page, timeout = 40_000) {
  const left = async () => {
    const progress = await (await page.request.get("/api/v1/progress")).json();
    return progress.scans + progress.waiting + progress.probes + progress.checks + progress.evaluations;
  };
  await expect.poll(left, { timeout }).toBe(0);
}

/** The library of a home, with a profile of its own for the children and thirty days of history. */
export async function makeHousehold(page: Page, submon: SubMon) {
  await setPassword(page);
  await send(page, "PATCH", "/settings", { probe_workers: 3, language_workers: 2 });
  await connect(page, submon);
  await want(page, ["en", "es", "sv"]);
  const [family] = (await (await page.request.get("/api/v1/profiles")).json()).items;
  await send(page, "PUT", `/profiles/${family.id}`, { ...family, name: "Family" });
  await page.getByRole("button", { name: "Add 2 folders" }).click();
  await expect(page.getByRole("button", { name: "Continue" })).toBeVisible();
  const { items: roots } = await (await page.request.get("/api/v1/roots")).json();
  const swedish = { language: "sv", choices: ["sv"], required: true, unless_audio: true };
  const counted = { count_text: true, count_picture: true, hearing_impaired: "accept" };
  const kids = await send(page, "POST", "/profiles", { name: "Kids", rules: [swedish], ...counted });
  await send(page, "PUT", `/profiles/${kids.id}/folders`, {
    version: kids.version,
    folders: roots.map(({ id }: { id: number }) => ({ root_id: id, folder: "Kids" })),
  });
  await untilIdle(page, 240_000);
  await submon.writeThirtyDays();
}

/** The example library on Jellyfin, read and checked, with its pictures. */
export async function makeExample(page: Page, submon: SubMon, languages = ["en", "es", "sv", "da"]) {
  await setPassword(page);
  await connect(page, submon);
  await want(page, languages);
  await page.getByRole("button", { name: "Add 2 folders" }).click();
  await expect(page.getByRole("button", { name: "Continue" })).toBeVisible();
  await untilIdle(page);
  const white = async () => {
    const found = await page.request.get("/api/v1/titles?q=white&kind=movie");
    return (await found.json()).items[0]?.poster;
  };
  await expect.poll(white, { timeout: 20_000 }).toBeTruthy();
}

/** An account at OpenSubtitles.com, and saving allowed in the folder of the movies or series. */
export async function allowDownloads(page: Page, ...kinds: ("movie" | "series")[]) {
  await send(page, "PUT", "/providers/opensubtitlescom", { user_name: "pat-example", secret: "r1ght" });
  const { items } = await (await page.request.get("/api/v1/roots")).json();
  for (const { id, kind, path } of items)
    if (kinds.includes(kind))
      await send(page, "PATCH", `/roots/${id}`, { may_write: true, shown_path: path });
}

/** The id of *Winter Light*. */
export async function winterLight(page: Page): Promise<number> {
  const { items } = await (await page.request.get("/api/v1/titles?kind=movie&q=winter+light")).json();
  return items.find(({ name }: { name: string }) => name === "Winter Light").id;
}
/** The button of the menu of a row. Its name has characters around the title that keep the direction of it. */
export const moreFor = (page: Page, name: string) =>
  page.getByRole("button", { name: new RegExp(`^More for \\W*${name}\\W*$`) });

export const openWinterLight = async (page: Page) => page.goto(`/library/${await winterLight(page)}`);

/** Gets the Spanish subtitle of *Winter Light* with this in its name, about which SubMon has a question. */
export async function askAbout(page: Page, group: string) {
  await page.getByRole("button", { name: "Search for Spanish" }).click();
  await expect(page.locator(".results li").first()).toBeVisible();
  const show = page.getByRole("button", { name: /^Show all/ });
  if (await show.isVisible()) await show.click();
  await page.locator(".results li").filter({ hasText: group }).getByRole("button", { name: "Get" }).click();
  await expect(page.locator(".download").getByRole("button", { name: "Watch" })).toBeVisible({
    timeout: 60_000,
  });
}

/** Whatever changed in the folder of the films is known afterwards. */
export async function scanFilms(page: Page) {
  const { items } = await (await page.request.get("/api/v1/roots")).json();
  const { id } = items.find(({ kind }: { kind: string }) => kind === "movie");
  await send(page, "POST", "/scans", { root_id: id });
  await untilIdle(page);
}

/** The folder of the films or the series is gone, as when its disk is not mounted, and SubMon knows. */
export async function takeAway(page: Page, submon: SubMon, kind: "movie" | "series" = "movie") {
  const folder = `${submon.files}/${kind === "movie" ? "films" : "tv"}`;
  renameSync(folder, `${folder}-away`);
  const root = async () =>
    (await (await page.request.get("/api/v1/roots")).json()).items.find(
      (each: { kind: string }) => each.kind === kind,
    );
  await send(page, "POST", "/scans", { root_id: (await root()).id });
  await expect.poll(async () => (await root()).health, { timeout: 40_000 }).not.toBe("ok");
  await untilIdle(page);
}

/** What a person with other needs would stumble over, in the colors that are shown now. */
export async function expectAccessible(page: Page) {
  // What is about to be replaced is pale for a moment.
  await expect(page.locator(".old")).toHaveCount(0);
  const { violations } = await new AxeBuilder({ page }).analyze();
  const serious = violations.filter(({ impact }) => impact === "serious" || impact === "critical");
  expect(serious.map(({ id, nodes }) => [id, nodes.map(({ html }) => html)])).toEqual([]);
}

export async function expectNoSidewaysScrolling(page: Page) {
  const beyond = () =>
    page.evaluate(() =>
      document.documentElement.scrollWidth <= innerWidth
        ? []
        : [...document.querySelectorAll("main *, header *")]
            .filter((element) => element.getBoundingClientRect().right > innerWidth)
            .map((element) => element.outerHTML.slice(0, 200)),
    );
  // A chart follows the width of the screen a moment later.
  await expect.poll(beyond).toEqual([]);
}
