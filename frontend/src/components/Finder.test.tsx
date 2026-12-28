import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Link, Route, Routes } from "react-router";
import { beforeEach, expect, test, vi } from "vitest";
import type { ListedTitle } from "../api";
import { type Answers, type Asked, address, later, page, refusal, serve, show } from "../test-api";
import { device } from "../test-setup";
import { Finder } from "./Finder";
import { openFinder } from "./finding";

const none = { embedded: 0, external: 0, missing: 0, unknown: 0, not_needed: 0, percent: null };
const title = (id: number, name: string, values: Partial<ListedTitle> = {}): ListedTitle => ({
  ...{ id, kind: "movie", name, year: 1979, poster: null, videos: 1, unread: 0, away: 0, file_count: 1 },
  ...{ duration: 7020, folders: [], audio: [], profiles: [{ id: 1, name: "Family" }], matching: 1 },
  languages: [{ ...none, language: "sv", required: true, missing: 1, status: "missing" }],
  ...values,
});
const found = (items: ListedTitle[], movies = items.length, series = 0): [number, unknown] => [
  200,
  {
    ...{ items, total: movies + series, skip: 0, videos: movies + series },
    kinds: { movie: { titles: movies, videos: movies }, series: { titles: series, videos: series } },
  },
];
const ALIENS = [title(1, "Alien"), title(2, "Aliens", { kind: "series", year: null })];

function open(
  titles: (asked: Asked) => ReturnType<typeof found> | Promise<never>,
  more: Answers = {},
  at = "/",
) {
  serve({
    "GET /titles": titles as Answers[string],
    "GET /languages": () => page({ code: "sv", name: "Swedish", variants: [], files: 1 }),
    "GET /profiles": () => page({ id: 1, name: "Family", rules: [{ language: "sv" }] }),
    "GET /roots": () => page({ id: 1 }),
    "GET /servers": () => page({ id: 1 }),
    ...more,
  });
  show(
    <>
      <Finder />
      <main tabIndex={-1}>
        <button type="button">Before</button>
        <input aria-label="Other field" />
        <p>Beside</p>
        <Routes>
          <Route path="/library" element={<Link to="/library/9">Library</Link>} />
          <Route path="*" element={null} />
        </Routes>
      </main>
    </>,
    at,
  );
}
const field = () => screen.findByRole<HTMLInputElement>("combobox", { name: "Find a title" });
const type = (value: string) =>
  fireEvent.change(document.activeElement as HTMLElement, { target: { value } });
const press = (key: string, more = {}) =>
  fireEvent.keyDown(document.activeElement ?? document.body, { key, ...more });
const options = () => screen.queryAllByRole("option");
const chosen = () => options().filter((each) => each.getAttribute("aria-selected") === "true");
const before = () => screen.getByRole("button", { name: "Before" });

beforeEach(() => {
  vi.stubGlobal("navigator", { ...navigator, platform: "Linux x86_64", userAgent: "" });
});

test("it is not there before SubMon is set up, nor during the setup", async () => {
  open(() => found([]), { "GET /roots": () => page() });
  await act(() => new Promise((resolve) => setTimeout(resolve, 50)));
  expect(screen.queryByRole("combobox")).toBeNull();
});

test.each([
  ["Control and K", "k", { ctrlKey: true }, "button"],
  ["Command and K", "k", { metaKey: true }, "button"],
  ["K of another alphabet", "л", { ctrlKey: true, code: "KeyK" }, "button"],
  ["the slash", "/", {}, "button"],
  ["the slash where it needs Shift", "/", { shiftKey: true }, "button"],
  ["Control and K in a field", "k", { ctrlKey: true }, "field"],
])("%s opens it, and Escape gives the focus back", async (_, key, more, from) => {
  open(() => found(ALIENS));
  const input = await field();
  const start = from === "field" ? screen.getByLabelText("Other field") : before();
  start.focus();
  expect(press(key, more)).toBe(false);
  expect(document.activeElement).toBe(input);
  type("alien");
  await waitFor(() => expect(options()).toHaveLength(3));
  press("Escape");
  expect(options()).toEqual([]);
  expect(input.value).toBe("");
  expect(document.activeElement).toBe(start);
});

test("the slash is a letter in a field, and nothing opens it over a dialog", async () => {
  open(() => found(ALIENS));
  await field();
  const other = screen.getByLabelText("Other field");
  other.focus();
  expect(press("/")).toBe(true);
  expect(document.activeElement).toBe(other);
  before().focus();
  const dialog = document.body.appendChild(document.createElement("dialog"));
  dialog.open = true;
  press("/");
  press("k", { ctrlKey: true });
  expect(document.activeElement).toBe(before());
  dialog.remove();
});

test("each match tells what it is and how it stands, and the arrow keys choose one", async () => {
  const asked: Record<string, string>[] = [];
  open(({ query }) => {
    asked.push(query);
    return found(ALIENS, 9, 3);
  });
  const input = await field();
  input.focus();
  type(" alien ");
  await waitFor(() => expect(options()).toHaveLength(3));
  expect(asked).toEqual([{ q: "alien", sort: "closest", limit: "8" }]);
  const [first, second, all] = options() as [HTMLElement, HTMLElement, HTMLElement];
  expect(first.textContent).toContain("Alien");
  expect(first.textContent).toContain("1979, movie");
  expect(within(first).getByRole("img", { name: "Swedish: missing" })).toBeTruthy();
  expect(second.textContent).toContain("series");
  expect(all.textContent).toBe("Show all 12 in the Library");
  expect(screen.getByRole("status").textContent).toBe("12 titles found");
  expect(input.getAttribute("aria-expanded")).toBe("true");
  expect(input.getAttribute("aria-controls")).toBe(screen.getByRole("listbox").id);
  expect(chosen()).toEqual([]);
  press("ArrowDown");
  expect(chosen()).toEqual([first]);
  expect(input.getAttribute("aria-activedescendant")).toBe(first.id);
  press("ArrowUp");
  expect(chosen()).toEqual([all]);
  press("ArrowDown");
  press("ArrowDown");
  expect(chosen()).toEqual([second]);
  press("Enter");
  expect(address.all).toBe("/library/2");
  expect(options()).toEqual([]);
});

test.each<[string, number, number, string, string]>([
  ["movies and series", 9, 3, "/", "/library?kind=movie&q=alien"],
  ["only series", 0, 3, "/", "/library?kind=series&q=alien"],
  [
    "both, from the series",
    9,
    3,
    "/library?kind=series&sort=year&show=missing",
    "/library?kind=series&q=alien&sort=year",
  ],
  ["only movies, from the series", 9, 0, "/library?kind=series", "/library?kind=movie&q=alien"],
  ["nothing", 0, 0, "/", "/library?kind=movie&q=alien"],
])("Enter without a chosen one opens the library, with %s", async (_, movies, series, at, to) => {
  open(() => found(movies + series ? ALIENS : [], movies, series), {}, at);
  (await field()).focus();
  type("alien");
  press("Enter");
  await waitFor(() => expect(address.all).toBe(to));
  expect((await field()).value).toBe("");
});

test("in the library it begins with the search that is set, and nothing typed ends it", async () => {
  open(() => found(ALIENS), {}, "/library?kind=series&q=die+hard");
  const input = await field();
  before().focus();
  act(() => openFinder());
  expect(document.activeElement).toBe(input);
  expect(input.value).toBe("die hard");
  type("");
  press("Enter");
  expect(address.all).toBe("/library?kind=series");
  expect(document.activeElement).toBe(before());
});

test("a late answer replaces no newer one", async () => {
  const slow = later();
  open(({ query }) => (query.q === "al" ? (slow.answer as Promise<never>) : found([title(3, "Aliens 3")])));
  (await field()).focus();
  type("al");
  expect(screen.getByRole("status").textContent).toBe("Searching…");
  await act(() => new Promise((resolve) => setTimeout(resolve, 250)));
  type("aliens 3");
  await waitFor(() => expect(options()).toHaveLength(2));
  await act(async () => slow.give(found(ALIENS)));
  expect(options()[0]?.textContent).toContain("Aliens 3");
  expect(options()[1]?.textContent).toBe("Show it in the Library");
});

test("nothing found and a failure are said in words", async () => {
  let fails = false;
  open(() => (fails ? (refusal(500, "failed", "It did not work.") as never) : found([])));
  (await field()).focus();
  type("zzz");
  await waitFor(() => expect(screen.getByRole("status").textContent).toMatch(/^Nothing is called .zzz./));
  expect(options()).toEqual([]);
  fails = true;
  type("zzzz");
  expect((await screen.findByRole("alert")).textContent).toContain("It did not work.");
  fails = false;
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
});

test("a press beside it closes it and gives the focus back", async () => {
  open(() => found(ALIENS));
  await field();
  before().focus();
  press("/");
  type("alien");
  await waitFor(() => expect(options()).toHaveLength(3));
  fireEvent.pointerUp(options()[0] as HTMLElement);
  expect(options()).toHaveLength(3);
  screen.getByRole("main").focus();
  fireEvent.pointerUp(screen.getByText("Beside"));
  expect(options()).toEqual([]);
  expect(document.activeElement).toBe(before());
});

test("leaving it with the tab key closes it, and the focus goes on", async () => {
  open(() => found(ALIENS));
  (await field()).focus();
  type("alien");
  await waitFor(() => expect(options()).toHaveLength(3));
  before().focus();
  await waitFor(() => expect(options()).toEqual([]));
  expect(document.activeElement).toBe(before());
});

test("on a phone a button opens it over the screen, with the focus given in the tap itself", async () => {
  device.dark = true;
  open(() => found(ALIENS));
  const button = await screen.findByRole("button", { name: "Find a title" });
  expect(screen.queryByRole("combobox")).toBeNull();
  button.click();
  const input = screen.getByRole<HTMLInputElement>("combobox");
  expect(document.activeElement).toBe(input);
  expect(screen.getByRole<HTMLDialogElement>("dialog", { name: "Find a title" }).open).toBe(true);
  type("alien");
  await waitFor(() => expect(options()).toHaveLength(3));
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(screen.queryByRole("combobox")).toBeNull();
  expect(document.activeElement).toBe(button);
  fireEvent.click(button);
  type("alien");
  await waitFor(() => expect(options()).toHaveLength(3));
  fireEvent.click(options()[1] as HTMLElement);
  expect(address.all).toBe("/library/2");
  expect(screen.queryByRole("dialog")).toBeNull();
});

test.each([
  ["Linux x86_64", "Ctrl K"],
  ["MacIntel", "⌘K"],
])("the shortcut is shown as on %s, and not where a finger points", async (platform, keys) => {
  vi.stubGlobal("navigator", { ...navigator, platform, userAgent: "" });
  open(() => found(ALIENS));
  await field();
  expect(screen.getByText(keys)).toBeTruthy();
  device.isTouched = true;
  act(() => {
    for (const changed of device.changed) changed();
  });
  expect(screen.queryByText(keys)).toBeNull();
});

test("the titles of the search before stay in sight, and cannot be opened", async () => {
  const slow = later();
  open(({ query }) => (query.q === "alien" ? found(ALIENS) : (slow.answer as Promise<never>)));
  const input = await field();
  input.focus();
  type("alien");
  await waitFor(() => expect(options()).toHaveLength(3));
  type("brazil");
  const [first] = options() as [HTMLElement];
  expect(first.textContent).toContain("Alien");
  fireEvent.click(first);
  expect(address.all).toBe("/");
  expect(first.hasAttribute("inert")).toBe(true);
  press("ArrowDown");
  expect(chosen().map((each) => each.textContent)).toEqual(["Show all in the Library"]);
  press("ArrowDown");
  press("ArrowUp");
  expect(chosen().map((each) => each.textContent)).toEqual(["Show all in the Library"]);
});

test("the matches below the bar end above a keyboard on the screen", async () => {
  const view = Object.assign(new EventTarget(), { scale: 1, height: 800, offsetTop: 0 });
  vi.stubGlobal("visualViewport", view);
  open(() => found(ALIENS));
  const input = await field();
  input.focus();
  const finder = input.closest<HTMLElement>(".finder");
  expect(finder?.style.getPropertyValue("--seen")).toBe("800px");
  view.height = 420;
  act(() => void view.dispatchEvent(new Event("resize")));
  expect(finder?.style.getPropertyValue("--seen")).toBe("420px");
});
