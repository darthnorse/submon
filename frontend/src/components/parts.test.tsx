import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { Link, Route, Routes, useSearchParams } from "react-router";
import { beforeEach, expect, test, vi } from "vitest";
import { type ListQuery, type Part, queryClient, type Range } from "../api";
import { address, show } from "../test-api";
import { Gap, LongList } from "./LongList";
import { useLongList } from "./parts";

const WINDOW = 800;
const HEAD = 200;
const ROW = 40;

/** jsdom gives nothing a place. Here each row is as high as the test says, below a head. */
const layout = { scrolled: 0, height: (_: number) => ROW, head: HEAD };
function heightOf(element: Element) {
  if (element.hasAttribute("data-gap")) return Number.parseFloat((element as HTMLElement).style.height) || 0;
  return layout.height(Number((element as HTMLElement).dataset.row));
}
function topOf(element: Element): number {
  const list = document.querySelector("ul");
  let top = layout.head - layout.scrolled;
  for (const each of list?.children ?? []) {
    if (each === element) return top;
    top += heightOf(each);
  }
  return layout.head - layout.scrolled;
}
const listHeight = () =>
  [...(document.querySelector("ul")?.children ?? [])].reduce((sum, each) => sum + heightOf(each), 0);
const farthest = () => Math.max(0, layout.head + listHeight() - WINDOW);

function scrollTo(to: number) {
  const next = Math.max(0, Math.min(to, farthest()));
  if (next === layout.scrolled) return;
  layout.scrolled = next;
  fireEvent.scroll(window);
}
const wheelTo = async (to: number) => {
  fireEvent.wheel(window);
  await act(async () => scrollTo(to));
};

let ids: number[];
let asked: Range[];
let answer: (range: Range) => Promise<void>;

function given({ skip, limit, at, before = 0 }: Range): Part {
  const place = at === undefined || at === null ? -1 : ids.indexOf(at);
  let from = place < 0 ? skip : Math.max(0, place - before);
  if (from >= ids.length) from = Math.max(0, ids.length - limit);
  const items = ids.slice(from, from + limit).map((id) => ({ id }));
  return { items, total: ids.length, skip: from, askedAt: Date.now() };
}
const query = (name: string): ListQuery<Part> => ({
  queryKey: ["rows", name],
  ask: async (range) => {
    asked.push(range);
    await answer(range);
    return given(range);
  },
});

function Rows() {
  const [params] = useSearchParams();
  const list = useLongList(query(params.get("name") ?? ""), {
    size: 60,
    stopIn: (row) => row.querySelector("button"),
    linked: Number(params.get("linked")) || undefined,
  });
  const { data } = list;
  if (!data) return null;
  if (data.total === 0) return <p>Nothing</p>;
  return (
    <LongList list={list} total={data.total}>
      <button type="button" onClick={() => list.goTo(data.total - 1, () => {})}>
        To the end
      </button>
      <Link to="?name=other">Other</Link>
      <Link to="/away">Away</Link>
      <ul {...list.of<HTMLUListElement>()}>
        <Gap list={data} side="before" />
        {data.items.map(({ id }, index) => (
          <li key={id} data-row={id} data-place={data.skip + index}>
            <button type="button">Row {id}</button>
          </li>
        ))}
        <Gap list={data} side="after" />
      </ul>
    </LongList>
  );
}

const Again = () => (
  <>
    <Link to="/?name=">Again</Link>
    <Link to="/?name=&linked=700">To one of them</Link>
  </>
);

const open = (at = "/") =>
  show(
    <Routes>
      <Route path="/" element={<Rows />} />
      <Route path="/away" element={<Again />} />
    </Routes>,
    at,
  );

const rows = () => [...document.querySelectorAll<HTMLElement>("[data-row]")];
const visible = () =>
  rows()
    .filter((row) => topOf(row) + heightOf(row) > 0 && topOf(row) < WINDOW)
    .map((row) => ({ id: Number(row.dataset.row), place: Number(row.dataset.place), top: topOf(row) }));
const loaded = () => waitFor(() => expect(visible().length).toBeGreaterThan(5));
/** Whether nothing in the window is still to be loaded. */
const isFull = () => {
  const [first, last] = [rows()[0], rows().at(-1)];
  if (!first || !last) return false;
  const isEnd = Number(last.dataset.place) === ids.length - 1;
  return (topOf(first) <= 0 || first.dataset.place === "0") && (isEnd || topOf(last) + ROW >= WINDOW);
};
const again = () =>
  act(async () => {
    await queryClient.invalidateQueries({ queryKey: ["rows"] });
    // The page is told a moment after the answer is there.
    await new Promise((resolve) => setTimeout(resolve, 10));
  });

beforeEach(() => {
  queryClient.clear();
  Object.assign(layout, { scrolled: 0, height: () => ROW, head: HEAD });
  ids = Array.from({ length: 1000 }, (_, place) => place + 1);
  asked = [];
  answer = async () => {};
  vi.stubGlobal("innerHeight", WINDOW);
  vi.stubGlobal("scrollBy", (_: number, by: number) => scrollTo(layout.scrolled + by));
  vi.spyOn(window, "scrollY", "get").mockImplementation(() => layout.scrolled);
  vi.spyOn(Element.prototype, "clientWidth", "get").mockReturnValue(600);
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function rect(this: Element) {
    const [top, height] = this.tagName === "UL" ? [topOf(this), listHeight()] : [topOf(this), heightOf(this)];
    return { top, bottom: top + height, height, width: 600 } as DOMRect;
  });
  vi.spyOn(HTMLElement.prototype, "focus").mockImplementation(function focus(
    this: HTMLElement,
    options?: FocusOptions,
  ) {
    const row = this.closest("[data-row]");
    this.dispatchEvent(new FocusEvent("focusin", { bubbles: true }));
    if (row && !options?.preventScroll && (topOf(row) < 0 || topOf(row) + ROW > WINDOW))
      scrollTo(layout.scrolled + topOf(row) - WINDOW / 2);
  });
});

test("the whole list is seen by scrolling, with few requests, and never more than a part is on the page", async () => {
  open();
  await loaded();
  const seen = new Set<number>();
  while (true) {
    for (const { id, place } of visible()) {
      expect(ids[place]).toBe(id);
      seen.add(id);
    }
    expect(isFull()).toBe(true);
    expect(rows().length).toBeLessThanOrEqual(66);
    if (layout.scrolled >= farthest()) break;
    const before = visible().at(-1);
    const by = Math.min(300, farthest() - layout.scrolled);
    await wheelTo(layout.scrolled + by);
    expect(visible().find(({ id }) => id === before?.id)?.top).toBe((before?.top ?? 0) - by);
  }
  expect(seen.size).toBe(1000);
  expect(asked.length).toBeLessThan(80);
});

test("rows of all heights stay where they are when more are loaded above them", async () => {
  layout.height = (id) => 30 + (id % 7) * 10;
  open();
  await loaded();
  await wheelTo(30_000);
  await waitFor(() => expect(isFull()).toBe(true));
  while (layout.scrolled > 0) {
    const [first] = visible();
    const by = Math.min(300, layout.scrolled);
    await wheelTo(layout.scrolled - by);
    const same = visible().find(({ id }) => id === first?.id);
    if (same && first) expect(Math.abs(same.top - first.top - by)).toBeLessThan(1);
    expect(isFull()).toBe(true);
  }
  expect(visible()[0]).toEqual({ id: 1, place: 0, top: HEAD });
});

test.each([0, 100, 12_000])(
  "rows that come and go above move nothing in the window, scrolled by %i",
  async (by) => {
    open();
    await loaded();
    if (by > 0) await wheelTo(by);
    await waitFor(() => expect(isFull()).toBe(true));
    const before = visible();
    ids = [-1, -2, -3, ...ids];
    await again();
    const kept = before.slice(3).map(({ id, top }) => [id, top]);
    const now = () => new Map(visible().map(({ id, top }) => [id, top]));
    for (const [id, top] of kept) expect(now().get(id as number)).toBe(top);
    ids = ids.filter((id) => id > 0 || id === -3);
    await again();
    if (by > 0) for (const [id, top] of kept) expect(now().get(id as number)).toBe(top);
    const places = visible().map(({ id, place }) => ids[place] === id);
    expect(places).not.toContain(false);
  },
);

test("more new rows above than a part has do not take the window along", async () => {
  open();
  await loaded();
  await wheelTo(12_000);
  await waitFor(() => expect(isFull()).toBe(true));
  const before = visible().map(({ id, top }) => [id, top]);
  ids = [...Array.from({ length: 400 }, (_, place) => -1 - place), ...ids];
  await again();
  expect(visible().map(({ id, top }) => [id, top])).toEqual(before);
});

test("when the row at the top of the window goes, the next one stays", async () => {
  open();
  await loaded();
  await wheelTo(12_010);
  await waitFor(() => expect(isFull()).toBe(true));
  const [gone, next] = visible();
  ids = ids.filter((id) => id !== gone?.id);
  await again();
  expect(visible().find(({ id }) => id === next?.id)?.top).toBe(next?.top);
});

test("a notice that comes above the list pushes it only for who sees where it begins", async () => {
  open();
  await loaded();
  layout.head += 50;
  fireEvent(window, new Event("resize"));
  expect(visible()[0]?.top).toBe(HEAD + 50);
  await wheelTo(8_000);
  await waitFor(() => expect(isFull()).toBe(true));
  const before = visible();
  layout.head += 50;
  fireEvent(window, new Event("resize"));
  expect(visible()).toEqual(before);
});

test("a jump asks for what is there, and only once it rests", async () => {
  open();
  await loaded();
  await wheelTo(10_000);
  await wheelTo(20_000);
  await wheelTo(32_000);
  await waitFor(() => expect(isFull()).toBe(true));
  expect(asked).toHaveLength(2);
  expect(visible()[0]?.place).toBeGreaterThan(780);
});

test("one jump after another leaves the scroll bar where it was put", async () => {
  layout.height = (id) => 30 + (id % 3) * 10;
  open();
  await loaded();
  for (const to of [12_000, 30_000, 8_000, 34_000]) {
    await wheelTo(to);
    await waitFor(() => expect(isFull()).toBe(true));
    expect(layout.scrolled).toBe(to);
    expect(Math.abs(farthest() - 39_400)).toBeLessThan(500);
    expect(Math.abs((visible()[0]?.place ?? 0) - (to - HEAD) / 40)).toBeLessThan(12);
  }
});

test("the last row gets the focus also when it is not loaded", async () => {
  open();
  await loaded();
  fireEvent.click(screen.getByRole("button", { name: "To the end" }));
  await waitFor(() => expect(visible().at(-1)?.id).toBe(1000));
  expect(asked).toHaveLength(2);
});

test("a part that cannot be loaded says so, and is loaded when it is tried again", async () => {
  open();
  await loaded();
  answer = () => Promise.reject(new Error("SubMon cannot be reached."));
  await wheelTo(10_000);
  expect((await screen.findByRole("alert")).textContent).toContain("SubMon cannot be reached.");
  await act(() => new Promise((resolve) => setTimeout(resolve, 300)));
  expect(asked).toHaveLength(2);
  answer = async () => {};
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(isFull()).toBe(true));
  expect(screen.queryByRole("alert")).toBeNull();
  expect(visible()[0]?.place).toBe(245);
});

test("whoever comes back is where they were, also when rows came meanwhile", async () => {
  open();
  await loaded();
  await wheelTo(20_010);
  await waitFor(() => expect(isFull()).toBe(true));
  const before = visible();
  fireEvent.click(screen.getByRole("link", { name: "Away" }));
  layout.scrolled = 0;
  queryClient.clear();
  ids = [-1, -2, ...ids];
  await act(async () => address.back());
  await loaded();
  expect(visible().map(({ id, top }) => [id, top])).toEqual(before.map(({ id, top }) => [id, top]));
  expect(asked).toHaveLength(3);
});

test("another list begins at its first row", async () => {
  open();
  await loaded();
  await wheelTo(20_000);
  await waitFor(() => expect(isFull()).toBe(true));
  fireEvent.click(screen.getByRole("link", { name: "Other" }));
  await waitFor(() => expect(visible()[0]?.place).toBe(0));
  expect(asked.at(-1)).toEqual({ skip: 0, limit: 60 });
  await act(async () => address.back());
  await waitFor(() => expect(visible()[0]?.place).toBe(495));
});

test("nothing is asked for again when all is there", async () => {
  ids = ids.slice(0, 12);
  open();
  await loaded();
  await wheelTo(50);
  cleanup();
  expect(asked).toEqual([{ skip: 0, limit: 60 }]);
});

const rest = () => act(() => new Promise((resolve) => setTimeout(resolve, 400)));

test.each([500, 30, 0])("a list that has only %i rows left when its end is asked for", async (left) => {
  open();
  await loaded();
  ids = ids.slice(0, left);
  fireEvent.click(screen.getByRole("button", { name: "To the end" }));
  await waitFor(() => expect(asked.length).toBeGreaterThan(1));
  await rest();
  expect(asked.length).toBeLessThan(4);
  if (left) expect(visible().at(-1)?.id).toBe(left);
  else expect(screen.getByText("Nothing")).toBeTruthy();
});

test("a link to a row counts, also when another part of the list is still known", async () => {
  open();
  await loaded();
  fireEvent.click(screen.getByRole("link", { name: "Away" }));
  layout.scrolled = 0;
  fireEvent.click(screen.getByRole("link", { name: "To one of them" }));
  await waitFor(() => expect(rows().map((row) => row.dataset.row)).toContain("700"));
  expect(asked.at(-1)?.at).toBe(700);
});

test("a link to a row that is gone is asked for once", async () => {
  ids = ids.filter((id) => id !== 700);
  open("/?name=&linked=700");
  await loaded();
  await rest();
  expect(asked).toHaveLength(1);
});

test("whoever comes back to rows that have moved far asks for them once", async () => {
  open();
  await loaded();
  await wheelTo(20_010);
  await waitFor(() => expect(isFull()).toBe(true));
  const before = visible();
  fireEvent.click(screen.getByRole("link", { name: "Away" }));
  layout.scrolled = 0;
  queryClient.clear();
  asked = [];
  ids = [...Array.from({ length: 300 }, (_, place) => -1 - place), ...ids];
  await act(async () => address.back());
  await loaded();
  await rest();
  expect(visible().map(({ id, top }) => [id, top])).toEqual(before.map(({ id, top }) => [id, top]));
  expect(asked).toHaveLength(1);
});

test("no page names one subtitle site where it means whichever is on", () => {
  const sources = import.meta.glob<string>(
    ["../**/*.{ts,tsx}", "!../**/*.test.*", "!../test-*", "!../api-types.ts"],
    {
      ...{ query: "?raw", import: "default", eager: true },
    },
  );
  expect(Object.keys(sources).length).toBeGreaterThan(50);
  const naming = Object.entries(sources).filter(([, text]) => /OpenSubtitles|SubDL|SubVault/.test(text));
  expect(naming.map(([path]) => path)).toEqual([]);
});
