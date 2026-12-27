import { type ChildProcess, spawn } from "node:child_process";
import { mkdirSync, renameSync } from "node:fs";
import { createInterface } from "node:readline";
import { AxeBuilder } from "@axe-core/playwright";
import { test as base, expect, type Page } from "@playwright/test";

export const PASSWORD = "correct horse battery";

interface Addresses {
  submon: string;
  media: string;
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
  /** With the library of backend/tests/gen/example.py. It is made once for a run, and copied for each test. */
  hasExample?: boolean;
}

export interface SubMon extends Addresses {
  allowAtPlex: () => Promise<unknown>;
  /** Every token that a user got by signing in stops working. */
  endSignIns: () => Promise<unknown>;
  /** The library of the films gets another id at every server. */
  makeLibraryAnew: () => Promise<unknown>;
  switchJellyfinOff: () => Promise<unknown>;
  /** Thirty days of coverage and events, once everything is read. */
  writeThirtyDays: () => Promise<unknown>;
  /** 100,000 of them, within a year. */
  writeManyEvents: () => Promise<unknown>;
}

class Server {
  private readonly process: ChildProcess;
  private readonly lines: AsyncIterator<string>;

  constructor(options: Omit<Options, "hasExample"> & { example?: string; folder: string; web: string }) {
    this.process = spawn("uv", ["run", "python", "tests/web_server.py", JSON.stringify(options)], {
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

export async function photograph(page: Page, path: string) {
  if (page.context().browser()?.browserType().name() === "webkit") photographs += 1;
  await page.screenshot({ path, fullPage: true });
}

/** Every test has a SubMon of its own, before its first setup. */
export const test = base.extend<Fixtures>({
  options: [{}, { option: true }],

  submon: async ({ options: { hasExample, ...options } }, use, info) => {
    const folder = info.outputPath("submon");
    mkdirSync(folder, { recursive: true });
    const web = `${import.meta.dirname}/../dist`;
    const example = `${info.project.outputDir}/example`;
    const server = new Server({ ...options, folder, web, ...(hasExample && { example }) });
    const addresses: Addresses = await server.answer();
    await use({
      ...addresses,
      allowAtPlex: () => server.ask("allow at Plex"),
      endSignIns: () => server.ask("end the sign-ins at Jellyfin"),
      makeLibraryAnew: () => server.ask("make the first library anew"),
      switchJellyfinOff: () => server.ask("switch Jellyfin off"),
      writeThirtyDays: () => server.ask("write thirty days"),
      writeManyEvents: () => server.ask("write many events"),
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
    ...{ profile: { id: 1, name: "Family" }, profile_source: "default", tracks: [], subtitles: [] },
    languages: wanted.map((language, place) => {
      const status = statuses(at)[place];
      const reason = status === "missing" ? "none" : "present";
      return { language, required: true, status, reason, choice: language, tracks: [], subtitles: [] };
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
    ...{ pick: { profile_id: null, differs: false }, other_languages: [], unnumbered: [], languages, files },
    seasons: Array.from({ length: seasons }, (_, at) => ({
      ...{ season: at + 1, languages },
      episodes: episodes.slice(at * length, (at + 1) * length),
    })),
  };
  await page.route("**/api/v1/titles/1", (route) => route.fulfill({ json: title }));
  await page.route("**/api/v1/titles/1/lanes*", (route) =>
    route.fulfill({ json: { items: [], total: 0, page: 1, pages: 1 } }),
  );
}

export const heading = (page: Page, name: string) => page.getByRole("heading", { name, exact: true });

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

/** The rules of the default profile. Spanish counts in every variant. */
export async function want(page: Page, codes: readonly string[], more: Rule = {}) {
  const [profile] = (await (await page.request.get("/api/v1/profiles")).json()).items;
  const choices = (code: string) => (code === "es" ? ["es", "es-ES", "es-419"] : [code]);
  const rules = codes.map((language) => ({
    language,
    choices: choices(language),
    required: true,
    unless_audio: false,
    ...more,
  }));
  await send(page, "PUT", `/profiles/${profile.id}`, { ...profile, rules });
}

export async function untilIdle(page: Page) {
  const left = async () => {
    const progress = await (await page.request.get("/api/v1/progress")).json();
    return progress.scans + progress.waiting + progress.probes + progress.checks + progress.evaluations;
  };
  await expect.poll(left, { timeout: 40_000 }).toBe(0);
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

/** The folder of the films or the series is gone, as when its disk is not mounted, and SubMon knows. */
export async function takeAway(page: Page, submon: SubMon, kind: "movie" | "series" = "movie") {
  const folder = `${submon.media}/${kind === "movie" ? "films" : "tv"}`;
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
  const beyond = await page.evaluate(() =>
    document.documentElement.scrollWidth <= innerWidth
      ? []
      : [...document.querySelectorAll("main *, header *")]
          .filter((element) => element.getBoundingClientRect().right > innerWidth)
          .map((element) => element.outerHTML.slice(0, 200)),
  );
  expect(beyond).toEqual([]);
}
