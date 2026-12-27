import { screen } from "@testing-library/react";
import { expect, test } from "vitest";
import type { ListedTitle } from "../api";
import { page, serve, show } from "../test-api";
import { Inspector } from "./Inspector";

const NAMES: Record<string, string> = { en: "English", sv: "Swedish" };
const of = (code: string | null) => NAMES[code ?? ""] ?? "";
const language = { language: "sv", required: true, status: "missing" };
const file = {
  id: 5,
  root_id: 1,
  root_health: "ok",
  state: "ok",
  missing_since: null,
  languages: [language, { ...language, language: "en", status: "embedded" }],
};
const count = { embedded: 0, external: 0, unknown: 0, not_needed: 0, percent: null };
const title = {
  id: 7,
  kind: "movie",
  name: "Alien",
  year: 1979,
  videos: 1,
  matching: 1,
  unread: 0,
  away: 0,
  file_count: 1,
  duration: 7000,
  audio: [],
  folders: ["/media/films/Alien"],
  languages: [{ ...count, ...language, missing: 1 }],
} as unknown as ListedTitle;

function open(values: Partial<ListedTitle> = {}) {
  const asked: string[] = [];
  serve({
    "GET /titles/7": () => {
      asked.push("title");
      return [200, { ...title, files: [file] }];
    },
    "GET /providers/opensubtitles": () => [200, { problem: null, user_name: "ann", vip: false }],
    "GET /roots": () => page({ id: 1, may_write: true }),
    "GET /downloads": () => page(),
  });
  show(<Inspector title={{ ...title, ...values }} names={{ of, exact: of }} whyEmpty={() => ""} isListed />);
  return asked;
}

test("a movie with one file can be searched for beside each language that it lacks", async () => {
  open();
  expect(screen.getByText("Missing")).toBeTruthy();
  expect(await screen.findByRole("button", { name: "Search for Swedish" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Search for English" })).toBeNull();
});

test("a movie with several files leads to its page, where each has its own search", async () => {
  const asked = open({ file_count: 2, videos: 1 });
  expect(screen.getByRole("link", { name: "Open it" }).getAttribute("href")).toBe("/library/7");
  await new Promise((done) => setTimeout(done, 400));
  expect(asked).toEqual([]);
  expect(screen.queryByRole("button")).toBeNull();
});
