import { type ChildProcess, spawn } from "node:child_process";
import { mkdirSync } from "node:fs";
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
}

export interface SubMon extends Addresses {
  allowAtPlex: () => Promise<unknown>;
  /** Every token that a user got by signing in stops working. */
  endSignIns: () => Promise<unknown>;
  /** The library of the films gets another id at every server. */
  makeLibraryAnew: () => Promise<unknown>;
}

class Server {
  private readonly process: ChildProcess;
  private readonly lines: AsyncIterator<string>;

  constructor(options: Options & { folder: string; web: string }) {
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

/** Every test has a SubMon of its own, before its first setup. */
export const test = base.extend<Fixtures>({
  options: [{}, { option: true }],

  submon: async ({ options }, use, info) => {
    const folder = info.outputPath("submon");
    mkdirSync(folder, { recursive: true });
    const server = new Server({ ...options, folder, web: `${import.meta.dirname}/../dist` });
    const addresses: Addresses = await server.answer();
    await use({
      ...addresses,
      allowAtPlex: () => server.ask("allow at Plex"),
      endSignIns: () => server.ask("end the sign-ins at Jellyfin"),
      makeLibraryAnew: () => server.ask("make the first library anew"),
    });
    await server.stop();
  },

  baseURL: async ({ submon }, use) => use(submon.submon),

  context: async ({ context, submon }, use) => {
    const problems: string[] = [];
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
    expect(problems).toEqual([]);
  },
});

export { expect };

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

/** What a person with other needs would stumble over, in the colors that are shown now. */
export async function expectAccessible(page: Page) {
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
