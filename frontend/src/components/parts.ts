import { keepPreviousData, type QueryKey, replaceEqualDeep, useQuery } from "@tanstack/react-query";
import { type FocusEvent, type RefObject, useEffect, useLayoutEffect, useRef, useState } from "react";
import { useLocation } from "react-router";
import type { Answered, ListQuery, Part, Range } from "../api";
import { keepPlace, onScrolling, type Place, placeBefore, visitOf } from "./place";

/** What the API gives at once. */
const MOST = 200;
const UNMEASURED = 40;
/** What comes later above the list, such as a notice, moves it no more once its place was found again. */
const SETTLES = 3_000;
/** The scroll bar is still being pulled for as long as nothing rests. */
const REST = 100;
const RETRY = 5_000;

/** With what it answers, so that nothing is asked again that was just answered. */
type Answering<Answer extends Part> = Answer & { range: Range };

interface Seen {
  /** Null for a row that is not loaded. */
  id: number | null;
  /** Its number in the whole list, from 0. */
  place: number;
  /** From the top of the window. Null when it only has to be somewhere in it. */
  top: number | null;
}

export type Side = "before" | "after";

/** Whether rows are not loaded on this side. */
export const isShort = ({ skip, total, items }: Part, side: Side) =>
  side === "before" ? skip > 0 : skip + items.length < total;

/** For the element of a row. `place` is its number in the whole list, from 0. */
export const rowOf = (id: number, place: number, total: number) => ({
  "data-row": id,
  "aria-setsize": total,
  "aria-posinset": place + 1,
});

const rowsIn = (box: Element) => [...box.querySelectorAll<HTMLElement>("[data-row]")];
const idOf = (row: HTMLElement) => Number(row.dataset.row);
const gapIn = (box: Element, side: Side) => box.querySelector<HTMLElement>(`[data-gap=${side}]`);

/** What is seen of a list of which only one part is on the page, with empty room above and below it for the rest. */
class View {
  key = "";
  /** The rows in the window. They stay where they are, whatever happens to the list. */
  seen: Seen[] = [];
  /** How many rows a window can show. */
  fits = 0;
  /** Where the room begins that is not filled yet, if any of it is in the window. */
  side: Side | null = null;
  asked: Range | null = null;
  /** The row of a link, until an answer to a question for it is there. */
  linked: number | null = null;
  /** A row that gets the focus as soon as it is loaded. */
  aim: number | null = null;
  onAim: (id: number) => void = () => {};
  focused: { id: number; place: number } | null = null;
  /** Whether the focus is on the list or in it. What goes from the page takes it along without a word. */
  hasFocus = false;

  private above = 0;
  private row = 0;
  private width = 0;
  private boxTop = 0;
  private scrolled = 0;
  private isRising = false;
  private pageHeight = 0;
  private heldUntil = 0;

  private readonly size: number;

  constructor(size: number) {
    this.size = size;
  }

  begin(key: string, box: Element, start: Seen | null, isFirst: boolean) {
    Object.assign(this, { key, aim: null, focused: null, above: 0, row: 0, asked: null });
    this.seen = start ? [start] : [];
    this.linked = start?.top === null ? start.id : null;
    this.heldUntil = start && start.top !== null ? Date.now() + SETTLES : 0;
    const { top } = box.getBoundingClientRect();
    if (!start && !isFirst && top < 0) scrollBy(0, top);
  }

  get isHeld() {
    return Date.now() < this.heldUntil;
  }
  release() {
    this.heldUntil = 0;
    this.linked = null;
  }

  /** Whether this answer, such as one that was kept from an earlier visit, leaves out the row of the link. */
  awaitsLinked({ items, range }: Answering<Part>) {
    if (range.at === this.linked || items.some(({ id }) => id === this.linked)) this.linked = null;
    return this.linked !== null;
  }

  /** The list can have become shorter since the last row was asked for. */
  clampAim(total: number) {
    if (this.aim !== null) this.aim = total > 0 ? Math.min(this.aim, total - 1) : null;
  }

  /** The part to ask for: what is in the window and around it, with more of it where the owner scrolls to. */
  wanted(start: Seen | null = null): Range {
    const seen = start ? [start] : this.seen;
    const limit = Math.min(MOST, Math.max(this.size, 3 * this.fits));
    if (this.aim !== null) return { skip: Math.max(0, this.aim - Math.floor(limit / 2)), limit };
    const first = seen[0];
    if (!first) return { skip: 0, limit };
    const spare = Math.max(0, limit - Math.max(this.fits, seen.length));
    const before = Math.floor((spare * (this.isRising ? 2 : 1)) / 3);
    const at = seen.find(({ id }) => id !== null);
    return {
      skip: Math.max(0, first.place - before),
      limit,
      ...(at && at.id !== null && { at: at.id, before: before + at.place - first.place }),
    };
  }

  /** On which side the loaded rows end too close to the window. */
  lacks({ skip, total, items }: Part): Side | null {
    const [first, last] = [this.seen[0], this.seen.at(-1)];
    if (!first || !last) return null;
    const { limit } = this.wanted();
    const slack = Math.max(1, Math.floor((limit - this.fits) / 4));
    const end = skip + items.length;
    if (skip > 0 && first.place - skip < slack) return "before";
    return end < total && end - 1 - last.place < slack ? "after" : null;
  }

  willCover() {
    if (!this.asked) return false;
    const { skip, limit } = this.asked;
    const [first, last] = [this.aim ?? this.seen[0]?.place ?? 0, this.aim ?? this.seen.at(-1)?.place ?? 0];
    return skip <= first && last < skip + limit;
  }

  private due(seen: Seen, boxTop: number) {
    const top = seen.top ?? 0;
    if (this.isHeld) return top;
    // Whoever sees where the list begins sees what grows above it too.
    if (this.boxTop >= 0) return boxTop + top - this.boxTop;
    // The owner can have scrolled since, and the event for it is still to come.
    return top - (scrollY - this.scrolled);
  }

  private give(box: Element, { skip, total, items }: Part) {
    const [before, after] = [gapIn(box, "before"), gapIn(box, "after")];
    if (before) before.style.height = `${this.above}px`;
    if (after) after.style.height = `${(total - skip - items.length) * this.row}px`;
  }

  /** After something has changed on the page: what was in the window goes back to where it was. */
  settle(box: Element, part: Part) {
    const rows = rowsIn(box);
    const [first, last] = [rows[0], rows.at(-1)];
    // Until the room around the new rows is as high as it must be, the page may be too short for where it is
    // scrolled to, and the browser would scroll it back as soon as anything is measured.
    const { style } = document.body;
    style.minHeight = `${this.pageHeight}px`;
    if (first && last && box.getBoundingClientRect().height > 0) this.restore(box, part, rows, first, last);
    style.minHeight = "";
    this.look(box, part);
  }

  private restore(box: Element, part: Part, rows: HTMLElement[], first: HTMLElement, last: HTMLElement) {
    const { skip, items } = part;
    const width = box.clientWidth;
    const isMeasured = this.row > 0 && this.width === width;
    if (!isMeasured) {
      const height = last.getBoundingClientRect().bottom - first.getBoundingClientRect().top;
      this.row = height / rows.length || UNMEASURED;
      this.width = width;
    }
    const places = new Map(items.map(({ id }, index) => [id, index]));
    const known =
      this.seen.find(({ id }) => id !== null && places.has(id)) ??
      this.seen.find(({ place }) => place >= skip && place < skip + items.length);
    const moved = known && known.id !== null ? places.get(known.id) : undefined;
    if (known && moved !== undefined) {
      const by = skip + moved - known.place;
      this.seen = this.seen.map((each) => ({ ...each, place: each.place + by }));
    }
    const guess = skip * this.row;
    if (skip === 0) this.above = 0;
    else if (!isMeasured || this.above === 0 || !known || known.id === null) this.above = guess;
    this.give(box, part);

    const row = known && rows[moved ?? known.place - skip];
    if (row && known.top === null) row.scrollIntoView({ block: "nearest" });
    else if (row) {
      const off = row.getBoundingClientRect().top - this.due(known, box.getBoundingClientRect().top);
      const above = this.above - off;
      if (Math.abs(off) < 1) {
        // It is there.
      } else if (skip > 0 && isMeasured && above > guess / 2 && above < guess * 2) {
        // Without scrolling, which would end the movement that a finger has begun.
        this.above = above;
        this.give(box, part);
      } else scrollBy(0, off);
    } else if (this.isHeld && known === undefined && this.seen[0]) {
      const { place } = this.seen[0];
      scrollBy(0, box.getBoundingClientRect().top + place * this.row);
    }
    if (this.focused) {
      const index = places.get(this.focused.id);
      if (index !== undefined) this.focused.place = skip + index;
    }
  }

  /** Remembers what is in the window. */
  look(box: Element, { skip, total, items }: Part) {
    const rows = rowsIn(box);
    const rects = rows.map((row) => row.getBoundingClientRect());
    const [first, last] = [rects[0], rects.at(-1)];
    const boxRect = box.getBoundingClientRect();
    if (!first || !last || boxRect.height === 0) return;
    this.boxTop = boxRect.top;
    if (scrollY !== this.scrolled) this.isRising = scrollY < this.scrolled;
    this.scrolled = scrollY;
    this.pageHeight = document.documentElement.scrollHeight;
    const seen: Seen[] = rects.flatMap(({ top, bottom }, index) => {
      const row = rows[index];
      return bottom > 0 && top < innerHeight && row ? [{ id: idOf(row), place: skip + index, top }] : [];
    });
    this.fits = Math.max(seen.length, Math.ceil(innerHeight / this.row));
    const left = total - skip - items.length;
    this.side = skip > 0 && first.top > 0 ? "before" : left > 0 && last.bottom < innerHeight ? "after" : null;
    if (this.isHeld) return;
    if (seen.length === 0) {
      const isAbove = first.top >= innerHeight;
      const start = isAbove ? first.top - this.above : last.bottom;
      const each = isAbove ? this.above / skip : this.row;
      const passed = Math.max(0, Math.floor(-start / each));
      const place = Math.min((isAbove ? 0 : skip + items.length) + passed, total - 1);
      seen.push({ id: null, place, top: start + passed * each });
    }
    this.seen = seen;
  }

  /** For when the owner comes back. */
  get place(): Place | undefined {
    const [first] = this.seen;
    if (!first || first.id === null || (this.scrolled <= 0 && !this.isHeld)) return undefined;
    return { key: `${first.id}`, number: first.place, top: first.top };
  }
}

interface Options {
  /** How many rows are asked for at once, if the window needs no more. */
  size: number;
  enabled?: boolean;
  refetchInterval?: number | false | ((query: Answered) => number | false);
  /** The row of a link, for who was not on this page before. */
  linked?: number | undefined;
  /** What in a row can have the focus. Without it the list has it, when its row goes. */
  stopIn?: (row: HTMLElement) => HTMLElement | null | undefined;
}

export type LongList<Answer extends Part> = ReturnType<typeof useLongList<Answer>>;

/** One long list, of which the part around the window is loaded and drawn. Each time the whole part comes in one
 * answer, so that its rows are of one moment: none is there twice, and none is lost between two parts. */
export function useLongList<Answer extends Part>(
  { queryKey, ask }: ListQuery<Answer>,
  { size, enabled = true, refetchInterval = false, linked, stopIn }: Options,
) {
  const key = JSON.stringify(queryKey);
  const visit = visitOf(useLocation());
  const box = useRef<HTMLElement>(null);
  const [view] = useState(() => new View(size));
  const [side, setSide] = useState<Side | null>(null);

  const [began, setBegan] = useState(() => ({ key, start: startOf(visit, linked) }));
  if (began.key !== key) setBegan({ key, start: startOf(visit, linked) });
  const { start } = began;

  const query = useQuery<Answering<Answer>>({
    queryKey: queryKey as QueryKey,
    queryFn: async ({ signal }) => {
      const range = view.key === key ? view.wanted() : new View(size).wanted(start);
      view.asked = range;
      return { ...(await ask(range, signal)), range };
    },
    // The same rows stay the same objects, wherever they are in the next part.
    structuralSharing: (before, now) =>
      sameRows(before as Answering<Answer> | undefined, now as Answering<Answer>),
    enabled,
    placeholderData: keepPreviousData,
    refetchInterval,
  });
  const { data, isFetching, isPlaceholderData, error, errorUpdatedAt, refetch } = query;
  const isCurrent = data !== undefined && !isPlaceholderData;

  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  function follow(isScrolling = false) {
    clearTimeout(timer.current);
    if (!isCurrent || view.key !== key) return;
    const isOut =
      view.linked !== null ||
      (view.aim !== null
        ? view.aim < data.skip || view.aim >= data.skip + data.items.length
        : view.lacks(data) !== null);
    if (!isOut || (isFetching && view.willCover())) return;
    const mayRetry =
      view.aim !== null ? !view.willCover() : isScrolling && Date.now() - errorUpdatedAt > RETRY;
    if (error && !isFetching && !mayRetry) return;
    const range = view.wanted();
    const isAnswered = JSON.stringify(range) === JSON.stringify(data.range);
    const isSame = view.linked === null && range.skip === data.skip && data.items.length === range.limit;
    if (!error && !isFetching && (isAnswered || isSame)) return;
    if (view.side && view.aim === null) timer.current = setTimeout(refetch, REST);
    else refetch();
  }

  function tell() {
    if (!data) return;
    const beyond = view.aim !== null && (view.aim < data.skip ? "before" : "after");
    setSide(beyond || (view.side ?? (error ? view.lacks(data) : null)));
  }

  function settle() {
    if (!isCurrent) return;
    if (view.key === key) view.clampAim(data.total);
    if (!box.current) return;
    if (view.key !== key) view.begin(key, box.current, start, view.key === "");
    if (error) view.linked = null;
    if (view.awaitsLinked(data)) return;
    view.settle(box.current, data);
    if (view.aim !== null) {
      const row = rowsIn(box.current)[view.aim - data.skip];
      if (row) {
        view.aim = null;
        (stopIn?.(row) ?? box.current).focus();
        view.onAim(idOf(row));
      }
    }
    if (view.hasFocus && document.activeElement === document.body) {
      const rows = rowsIn(box.current);
      const place = view.focused?.place ?? -1;
      const isWithin = place >= data.skip && (place < data.skip + rows.length || rows.length === data.total);
      const row = isWithin ? rows[Math.min(place - data.skip, rows.length - 1)] : undefined;
      const stop = row && stopIn?.(row);
      if (stop) stop.focus();
      else box.current.focus({ preventScroll: true });
    }
    tell();
  }

  function onScroll() {
    if (!box.current || !isCurrent || view.key !== key || view.linked !== null) return;
    if (view.isHeld) view.settle(box.current, data);
    else view.look(box.current, data);
    tell();
    follow(true);
  }

  // Another list begins where it was left, and the one before it must be remembered while it is still known.
  const last = useRef({ visit, key });
  useLayoutEffect(() => {
    if (last.current.key !== key && view.key === last.current.key) keepPlace(last.current.visit, view.place);
    last.current = { visit, key };
  }, [view, visit, key]);
  const latest = useRef({ settle, onScroll });
  useLayoutEffect(() => {
    latest.current = { settle, onScroll };
    settle();
  });
  useEffect(() => follow());

  useEffect(() => {
    const keep = () => {
      if (view.key === last.current.key) keepPlace(last.current.visit, view.place);
    };
    const scrolled = () => latest.current.onScroll();
    const resized = () => latest.current.settle();
    const observer = new ResizeObserver(resized);
    observer.observe(document.body);
    addEventListener("scroll", scrolled, { passive: true });
    addEventListener("resize", resized);
    addEventListener("pagehide", keep);
    const stop = onScrolling(({ type }) => {
      view.release();
      if (type !== "keydown") view.aim = null;
    });
    // The browser would look for its place before the rows are there.
    history.scrollRestoration = "manual";
    return () => {
      keep();
      observer.disconnect();
      removeEventListener("scroll", scrolled);
      removeEventListener("resize", resized);
      removeEventListener("pagehide", keep);
      stop();
      clearTimeout(timer.current);
      history.scrollRestoration = "auto";
    };
  }, [view]);

  return {
    ...{ data, error, refetch, isFetching, isPlaceholderData, errorUpdatedAt },
    /** Where rows are missing in the window, or could not be loaded for it. */
    side,
    /** For the element around the rows. */
    of: <Of extends HTMLElement>() => ({
      ref: box as RefObject<Of | null>,
      tabIndex: -1,
      onFocus({ target }: FocusEvent) {
        const row = target.closest<HTMLElement>("[data-row]");
        const index = data?.items.findIndex(({ id }) => row && id === idOf(row)) ?? -1;
        view.hasFocus = true;
        if (row && data && index >= 0) view.focused = { id: idOf(row), place: data.skip + index };
      },
      onBlur({ currentTarget }: FocusEvent) {
        // Another window can take the focus, and gives it back.
        if (currentTarget.contains(document.activeElement)) return;
        view.focused = null;
        view.hasFocus = false;
      },
    }),
    /** The row that the page began at, if it was not at its top. */
    startsAt: start?.id ?? undefined,
    /** The number of the first row in the window. */
    firstPlace: () => view.seen[0]?.place ?? 0,
    /** The number of the row that has the focus, or had it before it went too far away to be drawn. */
    focusedPlace: () => view.focused?.place ?? null,
    hadFocus: () => view.hasFocus,
    /** Gives a row the focus, wherever it is in the whole list. `then` is called with its id, once it is loaded. */
    goTo(place: number, then: (id: number) => void) {
      if (!data) return;
      const row = box.current && rowsIn(box.current)[place - data.skip];
      if (row) {
        (stopIn?.(row) ?? box.current)?.focus();
        return then(idOf(row));
      }
      view.onAim = then;
      view.aim = Math.max(0, Math.min(place, data.total - 1));
      settle();
      follow();
    },
  };
}

function startOf(visit: string, linked: number | undefined): Seen | null {
  const before = placeBefore(visit);
  if (before) return { id: Number(before.key), place: before.number ?? 0, top: before.top };
  return linked === undefined ? null : { id: linked, place: 0, top: null };
}

function sameRows<Answer extends Part>(before: Answer | undefined, now: Answer): Answer {
  // An answer that stands in for the next one comes here again and again.
  if (!before || before === now) return now;
  const known = new Map(before.items.map((item) => [item.id, item]));
  const items = now.items.map((item) => replaceEqualDeep(known.get(item.id), item));
  return { ...now, items };
}
