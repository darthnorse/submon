import { useQuery } from "@tanstack/react-query";
import { type ComponentProps, lazy, useEffect, useRef, useState } from "react";
import { Link, Route, Routes, useSearchParams } from "react-router";
import {
  forget,
  idsBetween,
  isAtRest,
  type ListedTitle,
  type MediaKind,
  type Profile,
  type Progress,
  pacedBy,
  profilesQuery,
  progressQuery,
  type Root,
  rootsQuery,
  type Server,
  serversQuery,
  type TitleFilters,
  type TitleList,
  titlesQuery,
} from "../api";
import { Away } from "../components/Away";
import { Empty } from "../components/Empty";
import { Failure } from "../components/Failure";
import { Folded } from "../components/Folded";
import { useFilters, useTyped } from "../components/filters";
import { openFinder } from "../components/finding";
import { Heading } from "../components/Heading";
import { Inspector } from "../components/Inspector";
import { type Names, useLanguageNames } from "../components/LanguageTag";
import { Legend } from "../components/Legend";
import { LongList } from "../components/LongList";
import { STATUSES } from "../components/Mark";
import { NothingAdded } from "../components/NoLanguages";
import { useIsNarrow } from "../components/narrow";
import { PickBar } from "../components/PickBar";
import { ProfileFilter } from "../components/ProfileFilter";
import { type LongList as List, useLongList } from "../components/parts";
import {
  countOf,
  type Found,
  filtersOf,
  isTicked,
  MOST_PICKED,
  NO_PICKS,
  type Picks,
  reachOf,
  selectionOf,
  tick,
  tickAll,
} from "../components/picks";
import { whyNoLanguages } from "../components/reasons";
import { Select } from "../components/Select";
import {
  KIND_NAMES,
  KINDS,
  kindOf,
  languagesOf,
  numberIn,
  profilesFor,
  useChosenProfile,
} from "../components/scope";
import { Tabs } from "../components/Tabs";
import { TitleTable } from "../components/TitleTable";
import { count, plural } from "../components/text";

const Title = lazy(() => import("./Title"));

export default function LibraryPages() {
  return (
    <Routes>
      <Route index element={<Library />} />
      <Route path=":id" element={<Title />} />
    </Routes>
  );
}

const SHOW = [
  ["all", "All"],
  ["missing", "Missing"],
  ["unknown", "Unknown"],
  ["embedded", "Embedded"],
  ["external", "External"],
  ["unreadable", "Video not fully read"],
] as const;
const SORT = [
  ["name", "Name"],
  ["year", "Newest year"],
  ["added", "Last added"],
] as const;
const FILTERS = {
  kind: "",
  show: "all",
  lang: "",
  profile: "",
  q: "",
  sort: "name",
  selected: "",
};
type Filters = typeof FILTERS;

/** An address can be typed, or come from an older SubMon. What makes no sense in it is not asked for. */
function askedBy(
  { show, lang, q, sort }: Filters,
  kind: MediaKind,
  profile: number | undefined,
): TitleFilters {
  const one = <Key extends string>(options: readonly (readonly [Key, string])[], value: string) =>
    options.find(([key]) => key === value)?.[0] ?? (options[0]?.[0] as Key);
  const query = q.trim().slice(0, 200);
  return {
    kind,
    show: one(SHOW, show),
    sort: one(SORT, sort),
    ...(/^[a-z]{2,3}$/.test(lang) && { lang }),
    ...(profile && { profile }),
    ...(query && { q: query }),
  };
}

/** As many languages as have room for a column with words beside the inspector. */
const MOST_COLUMNS = 4;

function Library() {
  const [filters, change] = useFilters(FILTERS, ["selected"]);
  const roots = useQuery(rootsQuery);
  const { profiles, awaitsProfiles, chosen, isKnown, failed, retry } = useChosenProfile(filters.profile);
  const { data: progress } = useQuery(progressQuery);
  const { data: servers } = useQuery({
    ...serversQuery,
    refetchInterval: progress?.waiting ? 15_000 : false,
  });
  const names = useLanguageNames();
  const kind = kindOf(filters.kind, roots.data);
  const asked = askedBy(filters, kind, chosen);
  const { changedAt, endedAt } = progress ?? { changedAt: 0, endedAt: 0 };
  const [openedAt] = useState(() => Date.now());
  const isNarrow = useIsNarrow();
  const list = useLongList(titlesQuery(asked), {
    size: 120,
    enabled: !roots.isPending && isKnown,
    refetchInterval: pacedBy(progress),
    linked: numberIn(filters.selected),
    stopIn: (row) => (isNarrow ? row.querySelector("a") : row),
  });
  const { data, error, errorUpdatedAt, refetch, isFetching, isPlaceholderData } = list;
  useEffect(() => {
    if (changedAt) forget(profilesQuery, rootsQuery);
  }, [changedAt]);
  // The last state comes at once. Only what is loaded again and again has to wait.
  const neededAt = data?.total === 0 ? Math.max(endedAt, openedAt) : endedAt;
  const isOverdue = data !== undefined && data.askedAt < neededAt && errorUpdatedAt < neededAt && !isFetching;
  // Once for each need: after the clock was set back, every answer would seem too old.
  const need = `${neededAt} ${JSON.stringify(asked)}`;
  const loadedFor = useRef("");
  useEffect(() => {
    if (!isOverdue || loadedFor.current === need) return;
    loadedFor.current = need;
    refetch();
  }, [isOverdue, need, refetch]);
  // Work can have come and gone unseen since an earlier visit.
  const isCurrent =
    data !== undefined && data.askedAt >= Math.max(changedAt, openedAt) && roots.dataUpdatedAt >= changedAt;

  const offered = languagesOf(profilesFor(asked, profiles), { isRequired: true });
  const canPick = profiles.length > 1;
  // While the list from before is still shown, its boxes are about that one.
  const found: Found = {
    filters: filtersOf(data?.asked ?? asked),
    total: data?.total ?? 0,
    whole: data && data.items.length === data.total ? new Set(data.items.map(({ id }) => id)) : null,
  };
  const picking = usePicking(found);
  const { picks, said } = picking;
  const number = countOf(picks, found);
  // Only now is the dialog closed, which lets nothing behind it have the focus.
  useEffect(() => {
    if (said.isDone) focusList();
  }, [said]);

  return (
    <>
      <div className="head">
        <Heading>Library</Heading>
        <div className="controls">
          {asked.q && (
            <Searched
              query={asked.q}
              onEnd={() => {
                change({ q: "" });
                focusHeading();
              }}
            />
          )}
          <Folded
            name="Filters and order"
            isSet={[asked.show !== "all", asked.lang, asked.profile, asked.sort !== "name"]}
          >
            <Select
              label="Subtitles"
              value={asked.show ?? "all"}
              options={SHOW}
              onChange={(show) => change({ show })}
            />
            <Select
              label="Language"
              value={asked.lang ?? ""}
              options={[
                ["", "Any"],
                ...[...new Set([...offered, ...(asked.lang ? [asked.lang] : [])])].map(
                  (code) => [code, names?.of(code) ?? code] as const,
                ),
              ]}
              onChange={(lang) => change({ lang })}
            />
            <ProfileFilter
              profiles={profiles}
              chosen={chosen}
              onChange={(profile) => change({ profile, lang: "" })}
            />
            <Select
              label="Order"
              value={asked.sort ?? "name"}
              options={SORT}
              onChange={(sort) => change({ sort })}
            />
          </Folded>
        </div>
      </div>
      <Waiting progress={progress} server={servers?.[0]} />
      <Away roots={roots.data} kind={kind} />
      <KindTabs kind={kind} titles={(each) => data?.kinds[each].titles} />
      <p className="notice said" role="status">
        {said.text}
      </p>
      {/* Always there: a status that comes with its text may not be read. */}
      <p className="hidden" role="status">
        {number > 0 && `${count(number)} selected`}
      </p>
      {profiles.length > 0 && languagesOf(profilesFor(asked, profiles)).length === 0 && (
        <p className="notice">
          No languages are wanted yet. <Link to="/profiles">Choose languages</Link>
        </p>
      )}
      {failed && <Failure problem={failed} onRetry={retry} />}
      {error && !data && <Failure problem={error} onRetry={refetch} />}
      {data && names && !awaitsProfiles && (
        <>
          <p className="hidden" role="status">
            {!isPlaceholderData && (data.total > 0 || isCurrent) && plural(data.total, "title")}
          </p>
          {data.total === 0 ? (
            <Nothing
              asked={data.asked}
              isCurrent={isCurrent}
              roots={roots.data}
              progress={progress}
              list={list}
            />
          ) : (
            <Titles
              list={list}
              part={data}
              names={names}
              profiles={profiles}
              isNarrow={isNarrow}
              selected={filters.selected}
              onSelect={(selected) => change({ selected })}
              {...(canPick && {
                ticks: {
                  isOn: (id: number) => isTicked(picks, id),
                  onTick: picking.tick,
                  onTickRange: (first: number, last: number) =>
                    picking.tickAwaited(
                      // The first is not in this list when it was ticked in another one.
                      idsBetween(data.asked, first, last).then((ids) => (ids.length > 0 ? ids : [last])),
                    ),
                  reach: picking.reach,
                  onTickAll: picking.tickAll,
                },
                ticked: number,
              })}
            />
          )}
        </>
      )}
      {canPick && names && (
        <PickBar
          selected={number}
          titles={selectionOf(picks)}
          profiles={profiles}
          names={names}
          others={picking.others}
          onClear={() => {
            picking.clear();
            focusList();
          }}
          onSet={picking.finish}
        />
      )}
    </>
  );
}

const focusHeading = () => document.querySelector<HTMLElement>("main h1")?.focus({ preventScroll: true });

/** The list, or what stands in its place when it is empty. */
function focusList() {
  const [list] = ["table.titles", ".reason", "main h1"].flatMap(
    (each) => document.querySelector<HTMLElement>(each) ?? [],
  );
  list?.focus({ preventScroll: true });
}

/** The search of the bar, among the filters. */
function Searched({ query, onEnd }: { query: string; onEnd: () => void }) {
  return (
    <div className="searched">
      <button type="button" onClick={openFinder}>
        <span className="quiet">Search:</span> <bdi>{query}</bdi>
      </button>
      <button type="button" aria-label="End the search" title="End the search" onClick={onEnd}>
        <svg viewBox="0 0 12 12" width="12" height="12" aria-hidden="true">
          <path d="M1 1l10 10M11 1L1 11" stroke="currentColor" strokeWidth="2" />
        </svg>
      </button>
    </div>
  );
}

interface Picking {
  picks: Picks;
  /** What was done with the last ones that were ticked, or became of them. */
  said: { text: string; isDone: boolean };
}
const NOTHING = { text: "", isDone: false };

/** Which titles are ticked. */
function usePicking(found: Found) {
  const { filters } = found;
  const [{ picks, said }, setPicking] = useState<Picking>({ picks: NO_PICKS, said: NOTHING });
  if (picks.all && picks.all.filters !== filters)
    setPicking({
      picks: { ...picks, all: null },
      said: {
        text: "All that matched were selected. With other filters they no longer are.",
        isDone: false,
      },
    });
  /** What is still awaited when it changes is for a selection that there is no longer. */
  const awaited = useRef({});
  // biome-ignore lint/correctness/useExhaustiveDependencies: It is about the change alone.
  useEffect(() => {
    awaited.current = {};
  }, [filters]);

  const change = (next: (now: Picks) => Picks) =>
    setPicking((now) => ({ picks: next(now.picks), said: NOTHING }));
  const end = (next: Picking) => {
    awaited.current = {};
    setPicking(next);
  };
  const add = (ids: readonly number[]) =>
    setPicking((now) => {
      const next = tick(now.picks, ids, true, found);
      if (next.ids.size <= MOST_PICKED) return { picks: next, said: NOTHING };
      if (ids.length === found.total) return { picks: tickAll(now.picks, true, filters), said: NOTHING };
      const text = `Only ${count(MOST_PICKED)} titles can be selected one by one. The box above the list selects all that match.`;
      return { ...now, said: { text, isDone: false } };
    });
  return {
    picks,
    said,
    reach: reachOf(picks, found),
    others: picks.all ? [...picks.ids.values()].filter((each) => each !== filters).length : 0,
    clear: () => end({ picks: NO_PICKS, said: NOTHING }),
    finish: (text: string) => end({ picks: NO_PICKS, said: { text, isDone: true } }),
    tick(ids: number[], isOn: boolean) {
      if (isOn) return add(ids);
      awaited.current = {};
      change((now) => tick(now, ids, false, found));
    },
    tickAll(isOn: boolean) {
      awaited.current = {};
      change((now) => tickAll(now, isOn, filters));
    },
    tickAwaited(ids: Promise<number[]>) {
      const begun = awaited.current;
      const ifStill = (then: () => void) => begun === awaited.current && then();
      ids.then(
        (them) => ifStill(() => add(them)),
        ({ message }) =>
          ifStill(() => setPicking((now) => ({ ...now, said: { text: message, isDone: false } }))),
      );
    },
  };
}

interface Held {
  list: string;
  title: ListedTitle;
  /** In the whole list. */
  place: number;
  /** The ids of those beside it. */
  beside: (number | undefined)[];
}

/** The chosen title, or the first. It stays when it is too far away to be loaded, or a reload no longer has it. */
function useCurrent({ asked, items, skip, total }: TitleList, selected: string, start: number | undefined) {
  const [held, setHeld] = useState<Held | null>(null);
  const list = JSON.stringify(asked);
  const before = held?.list === list ? held : null;
  const chosen = items.find(({ id }) => `${id}` === selected);
  const found =
    chosen ?? items.find(({ id }) => id === (before?.title.id ?? start)) ?? (before ? undefined : items[0]);
  const index = found ? items.indexOf(found) : -1;
  const place = found ? skip + index : Math.min(before?.place ?? 0, total - 1);
  const beside = found ? [items[index - 1]?.id, items[index + 1]?.id] : [];
  if (
    found &&
    (before?.title !== found || before.place !== place || beside.some((id, at) => id !== before.beside[at]))
  )
    setHeld({ list, title: found, place, beside });
  // It is gone when one that was beside it is loaded with a row where it was.
  const [above, below] = before?.beside.map((id) => items.findIndex((each) => each.id === id)) ?? [];
  const isGone =
    !found &&
    ((above !== undefined && above >= 0 && (above < items.length - 1 || skip + items.length === total)) ||
      (below !== undefined && (below > 0 || (below === 0 && skip === 0))) ||
      items.length === total);
  return { title: found ?? before?.title, isListed: !isGone, place };
}

/** As long as an arrow key is held, the choice is not written into the address: Safari allows that only 100 times
 * in 30 seconds. */
const LEAST_BETWEEN = 350;
const MOVES = ["ArrowDown", "ArrowUp", "Home", "End", "Shift"];

interface Writing {
  sentAt: number;
  timer?: ReturnType<typeof setTimeout>;
  /** What is chosen and not in the address yet. */
  id: string | null;
  send: (id: string) => void;
}
function drop(writing: Writing) {
  clearTimeout(writing.timer);
  writing.id = null;
}
function write(writing: Writing) {
  const { id, send } = writing;
  drop(writing);
  if (id === null) return;
  writing.sentAt = Date.now();
  send(id);
}

function useChosen(selected: string, onSelect: (selected: string) => void) {
  const { typed, setTyped, send, replaced } = useTyped(selected, onSelect);
  const { current: writing } = useRef<Writing>({ sentAt: 0, id: null, send });
  useEffect(() => {
    writing.send = send;
  });
  // Another choice, such as none after a filter was changed, is not undone. What was written here can come back
  // after the next choice, which must stay.
  // biome-ignore lint/correctness/useExhaustiveDependencies: It is about the change alone.
  useEffect(() => () => drop(writing), [writing, replaced]);
  // It is written before anything that can lead to another page, and never once the page is another.
  useEffect(() => {
    const settle = (event: Event) => {
      if (!(event instanceof KeyboardEvent && MOVES.includes(event.key))) write(writing);
    };
    const forget = () => drop(writing);
    const leaving = ["keydown", "pointerdown", "click"] as const;
    for (const each of leaving) addEventListener(each, settle, { capture: true });
    addEventListener("popstate", forget);
    return () => {
      for (const each of leaving) removeEventListener(each, settle, { capture: true });
      removeEventListener("popstate", forget);
    };
  }, [writing]);
  function choose(id: number) {
    setTyped(`${id}`);
    drop(writing);
    writing.id = `${id}`;
    const left = writing.sentAt + LEAST_BETWEEN - Date.now();
    if (left <= 0) write(writing);
    else writing.timer = setTimeout(() => write(writing), left);
  }
  return [typed, choose] as const;
}

interface TitlesProps {
  list: List<TitleList>;
  part: TitleList;
  names: Names;
  profiles: Profile[];
  isNarrow: boolean;
  selected: string;
  ticks?: ComponentProps<typeof TitleTable>["ticks"];
  ticked?: number;
  onSelect: (id: string) => void;
}

function Titles(props: TitlesProps) {
  const { list, part, names, profiles, isNarrow, ticks, ticked = 0 } = props;
  const { items, asked } = part;
  const [selected, onSelect] = useChosen(props.selected, props.onSelect);
  const shown = profilesFor(asked, profiles);
  const languages = languagesOf(shown);
  const { title: current, isListed, place } = useCurrent(part, selected, list.startsAt);
  const whyEmpty = (title: ListedTitle) =>
    whyNoLanguages(
      title.away > 0,
      title.profiles.map(({ id }) => id),
      profiles,
    );
  const isAlike =
    shown.length === 1 &&
    items.every(({ profiles }) => profiles.every(({ id }) => id === shown[0]?.id)) &&
    languages.length <= MOST_COLUMNS;
  // Once one is different the columns stay away, or they would come and go while the list is scrolled.
  const of = JSON.stringify([asked, shown]);
  const [mixed, setMixed] = useState("");
  if (!isAlike && mixed !== of) setMixed(of);
  const columns = isAlike && mixed !== of && !isNarrow ? languages : null;

  return (
    <div className="split">
      <section>
        {!columns && <Legend statuses={STATUSES.filter((status) => status !== "not_needed")} />}
        {isNarrow && ticked > 0 && (
          <a className="skip" href="#picks">
            Skip to the {count(ticked)} selected
          </a>
        )}
        <LongList
          list={list}
          total={
            <>
              {plural(part.total, "title")}
              {asked.kind === "series" && ` with ${plural(part.videos, "episode")}`}
            </>
          }
        >
          <div className="scrolls">
            <TitleTable
              list={list}
              part={part}
              label={KIND_NAMES[asked.kind]}
              names={names}
              columns={columns}
              showsProfile={profiles.length > 1}
              whyEmpty={whyEmpty}
              {...(ticks && { ticks })}
              {...(!isNarrow && { selection: { id: isListed ? current?.id : undefined, onSelect, place } })}
            />
          </div>
        </LongList>
      </section>
      {current && !isNarrow && (
        <Inspector title={current} names={names} whyEmpty={whyEmpty} isListed={isListed} />
      )}
    </div>
  );
}

function KindTabs({ kind, titles }: { kind: MediaKind; titles: (kind: MediaKind) => number | undefined }) {
  const [params] = useSearchParams();
  const tabs = KINDS.map(([key, text]) => {
    const next = new URLSearchParams(params);
    for (const name of ["page", "selected"]) next.delete(name);
    next.set("kind", key);
    const number = titles(key);
    return { to: `?${next}`, text, current: key === kind, ...(number !== undefined && { count: number }) };
  });
  return <Tabs label="Kind" tabs={tabs} />;
}

/** New videos have no title until the media server has said what they are. */
function Waiting({ progress, server }: { progress: Progress | undefined; server: Server | undefined }) {
  if (!progress?.waiting || !server?.problem) return null;
  return (
    <p className="notice">
      {plural(progress.waiting, "new video")} {progress.waiting === 1 ? "waits" : "wait"} for{" "}
      <bdi>{server.name}</bdi>, which cannot be read now. <Link to="/settings/server">Media server</Link>
    </p>
  );
}

interface NothingProps {
  /** What the empty answer was given to. */
  asked: TitleFilters;
  /** Whether nothing has changed since then. */
  isCurrent: boolean;
  roots: Root[] | undefined;
  progress: Progress | undefined;
  list: List<TitleList>;
}

function Nothing({ list, ...known }: NothingProps) {
  // The last row has just gone, and the focus with it.
  useEffect(() => {
    if (list.hadFocus() && document.activeElement === document.body) focusList();
  }, [list]);
  return (
    <div className="reason" tabIndex={-1}>
      <WhyNothing {...known} />
    </div>
  );
}

function WhyNothing({ asked, isCurrent, roots, progress }: Omit<NothingProps, "list">) {
  const { kind } = asked;
  const of = kind === "movie" ? "movies" : "series";
  const its = roots?.filter((root) => root.kind === kind) ?? [];
  const isAway = its.some(({ health }) => health !== "ok");
  const isRead =
    isCurrent &&
    progress !== undefined &&
    isAtRest(progress) &&
    roots?.every((root) => root.last_complete_scan);
  const isKnown = isRead && !isAway;
  if (asked.q || asked.lang || asked.profile || asked.show !== "all")
    return (
      <Empty
        title={
          isKnown
            ? "Nothing here matches."
            : isRead
              ? "Nothing matches in the folders that are available."
              : "Nothing here matches yet."
        }
      >
        <p>
          <Link to={`?kind=${kind}`}>Show everything</Link>
        </p>
      </Empty>
    );
  if (roots?.length === 0) return <NothingAdded />;
  if (roots && its.length === 0) return <NothingAdded of={of} />;
  if (isKnown && its.some(({ videos }) => videos > 0))
    return <Empty title={`The media server names no ${of} in your folders.`} />;
  if (isKnown) return <Empty title={`There are no ${of} in your folders.`} />;
  return (
    <Empty title={`SubMon has not found any ${of} yet.`}>
      <p>They appear here as soon as the media server has named them.</p>
    </Empty>
  );
}
