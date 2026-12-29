import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { expect, test } from "vitest";
import { type ListedTitle, queryClient } from "../api";
import { page, serve, show, signedIn } from "../test-api";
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
  subtitles: [] as unknown[],
  on_server: [],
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

/** `now` is what the API knows of the files. */
function open(values: Partial<ListedTitle> = {}, now = { files: [file] }) {
  const asked: string[] = [];
  serve({
    "GET /titles/7": () => {
      asked.push("title");
      return [200, { ...title, files: now.files }];
    },
    "GET /providers": () => page(signedIn()),
    "GET /roots": () => page({ id: 1, may_write: true }),
    "GET /downloads": () => page(),
    "GET /timing-checks": () => page(),
    "POST /files/5/searches": () => [
      201,
      {
        ...{ id: "s", items: [] },
        sites: [
          { id: "a", name: "OpenSubtitles.com", left: null, limit: null, problem: null, retry_at: null },
        ],
      },
    ],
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

test("what was found for a file goes when another one is in its place", async () => {
  const now = { files: [file] };
  open({}, now);
  fireEvent.click(await screen.findByRole("button", { name: "Search for Swedish" }));
  await screen.findByText(/OpenSubtitles.com has no/);
  now.files = [{ ...file, id: 6 }];
  await act(() => queryClient.refetchQueries({ queryKey: ["title", 7] }));
  await screen.findByRole("button", { name: "Search for Swedish" });
  expect(screen.queryByText(/OpenSubtitles.com has no/)).toBeNull();
});

test("nothing is searched for once there is a second file", async () => {
  const now = { files: [file, { ...file, id: 6 }] };
  const asked = open({}, now);
  await waitFor(() => expect(asked).toEqual(["title"]));
  await new Promise((done) => setTimeout(done, 100));
  expect(screen.queryByRole("button")).toBeNull();
});

test("the timing of each text beside the video can be checked", async () => {
  const beside = (id: number, path: string, is_text = true) => ({ id, path, is_text });
  const subtitles = [beside(8, "Alien/Alien.sv.srt"), beside(9, "Alien/Alien.sv.sup", false)];
  open({}, { files: [{ ...file, subtitles }] });
  expect(await screen.findByRole("button", { name: /Check timing of .*Alien\.sv\.srt/ })).toBeTruthy();
  expect(screen.getAllByRole("button", { name: /Check timing/ })).toHaveLength(1);
});
