import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { type ComponentProps, lazy, type RefObject, useEffect, useRef, useState } from "react";
import { Link, Route, Routes, useSearchParams } from "react-router";
import {
  forget,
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
import { useFilters } from "../components/filters";
import { openFinder } from "../components/finding";
import { Heading } from "../components/Heading";
import { Inspector } from "../components/Inspector";
import { type Names, useLanguageNames } from "../components/LanguageTag";
import { Legend } from "../components/Legend";
import { STATUSES } from "../components/Mark";
import { NothingAdded } from "../components/NoLanguages";
import { useIsNarrow } from "../components/narrow";
import { Pager } from "../components/Pager";
import { PickBar } from "../components/PickBar";
import { ProfileFilter } from "../components/ProfileFilter";
import { countOf, filtersOf, isTicked, NO_PICKS, selectionOf, tick } from "../components/picks";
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
import { plural } from "../components/text";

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
  page: "1",
  selected: "",
};
type Filters = typeof FILTERS;

/** An address can be typed, or come from an older SubMon. What makes no sense in it is not asked for. */
function askedBy(
  { show, lang, q, sort, page }: Filters,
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
    page: numberIn(page) ?? 1,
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
  const { data, error, errorUpdatedAt, refetch, isFetching, isPlaceholderData } = useQuery({
    ...titlesQuery(asked),
    enabled: !roots.isPending && isKnown,
    placeholderData: keepPreviousData,
    refetchInterval: pacedBy(progress),
  });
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
  const top = useRef<HTMLDivElement>(null);
  const table = useRef<HTMLTableElement>(null);
  const focusedRow = useRef<number | null>(null);
  const canPick = profiles.length > 1;
  const picking = usePicking(filtersOf(asked));
  const { picks, said } = picking;
  // Only now is the dialog closed, which lets nothing behind it have the focus.
  useEffect(() => {
    if (!said) return;
    table.current?.focus({ preventScroll: true });
    top.current?.scrollIntoView({ block: "nearest" });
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
      <div ref={top}>
        <KindTabs kind={kind} titles={(each) => data?.kinds[each].titles} />
        <p className="notice" role="status">
          {said}
        </p>
      </div>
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
              focusedRow={focusedRow}
            />
          ) : (
            <Titles
              page={data}
              names={names}
              profiles={profiles}
              table={table}
              focusedRow={focusedRow}
              isOld={isPlaceholderData}
              selected={filters.selected}
              {...(canPick && {
                ticks: { isOn: (id: number) => isTicked(picks, id), onTick: picking.tick },
              })}
              onSelect={(id) => change({ selected: `${id}` })}
              onTurn={(page) => {
                change({ page: `${page}` });
                top.current?.scrollIntoView({ block: "nearest" });
              }}
            />
          )}
        </>
      )}
      {canPick && names && (
        <PickBar
          selected={countOf(picks, data?.total ?? 0)}
          titles={selectionOf(picks)}
          profiles={profiles}
          names={names}
          offer={
            data &&
            !isPlaceholderData &&
            picking.canTakeAll(data) &&
            `Select all ${kind === "movie" ? plural(data.total, "movie") : plural(data.total, "series", "series")}${picking.isMixed ? " instead" : ""}`
          }
          onTakeAll={picking.takeAll}
          onClear={() => {
            picking.clear();
            table.current?.focus({ preventScroll: true });
          }}
          onSet={picking.finish}
        />
      )}
    </>
  );
}

const focusHeading = () => document.querySelector<HTMLElement>("main h1")?.focus({ preventScroll: true });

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

/** Which titles are ticked. `filters` are those of the list that is asked for. */
function usePicking(filters: string) {
  const [picks, setPicks] = useState(NO_PICKS);
  const [said, setSaid] = useState("");
  if (picks.all && picks.all.filters !== filters) setPicks({ ...picks, all: null });
  const places = [...picks.ids.values()];
  return {
    picks,
    /** What was done with the last ones that were ticked. */
    said,
    /** Whether some were ticked with other filters, and would not be among all that these find. */
    isMixed: places.some((each) => each !== filters),
    canTakeAll: ({ items, pages, total }: TitleList) =>
      !picks.all &&
      pages > 1 &&
      items.every(({ id }) => picks.ids.has(id)) &&
      places.filter((each) => each === filters).length < total,
    clear: () => setPicks(NO_PICKS),
    finish: (said: string) => {
      setPicks(NO_PICKS);
      setSaid(said);
    },
    takeAll: () => setPicks((now) => ({ ...now, all: { filters, without: new Set() } })),
    tick: (ids: number[], isOn: boolean) => {
      setPicks((now) => tick(now, ids, isOn, filters));
      setSaid("");
    },
  };
}

/** The chosen title, or the first. It stays when a reload takes it off the page, with the place it had. */
function useCurrent({ asked, items }: TitleList, selected: string) {
  const [held, setHeld] = useState<{ page: string; title: ListedTitle; place: number } | null>(null);
  const page = JSON.stringify(asked);
  const before = held?.page === page ? held : null;
  const fromAddress = items.find(({ id }) => `${id}` === selected);
  const found = fromAddress ?? (before ? items.find(({ id }) => id === before.title.id) : items[0]);
  const place = found ? items.indexOf(found) : Math.min(before?.place ?? 0, items.length - 1);
  if (found && (before?.title !== found || before.place !== place)) setHeld({ page, title: found, place });
  return {
    title: found ?? before?.title,
    isListed: found !== undefined,
    place,
    isFromAddress: fromAddress !== undefined,
  };
}

interface TitlesProps {
  page: TitleList;
  names: Names;
  profiles: Profile[];
  table: RefObject<HTMLTableElement | null>;
  focusedRow: RefObject<number | null>;
  isOld: boolean;
  selected: string;
  ticks?: ComponentProps<typeof TitleTable>["ticks"];
  onSelect: (id: number) => void;
  onTurn: (page: number) => void;
}

function Titles(props: TitlesProps) {
  const { page, names, profiles, table, focusedRow, isOld, selected, ticks, onSelect, onTurn } = props;
  const isNarrow = useIsNarrow();
  const { items, asked } = page;
  const shown = profilesFor(asked, profiles);
  const languages = languagesOf(shown);
  const { title: current, isListed, ...where } = useCurrent(page, selected);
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
  const columns = isAlike && !isNarrow ? languages : null;

  return (
    <div className="split">
      <section>
        {!columns && <Legend statuses={STATUSES.filter((status) => status !== "not_needed")} />}
        <div className="scrolls">
          <TitleTable
            table={table}
            label={KIND_NAMES[asked.kind]}
            titles={items}
            names={names}
            columns={columns}
            showsProfile={profiles.length > 1}
            focusedRow={focusedRow}
            whyEmpty={whyEmpty}
            isOld={isOld}
            {...(ticks && { ticks })}
            {...(!isNarrow && {
              selection: { id: isListed ? current?.id : undefined, onSelect, ...where },
            })}
          />
        </div>
        <Pager page={page.page} pages={page.pages} total={page.total} of="title" onTurn={onTurn}>
          {asked.kind === "series" && ` with ${plural(page.videos, "episode")}`}
        </Pager>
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
  focusedRow: RefObject<number | null>;
}

function Nothing({ focusedRow, ...known }: NothingProps) {
  const reason = useRef<HTMLDivElement>(null);
  // The last row has just gone, and the focus with it.
  useEffect(() => {
    if (focusedRow.current !== null && document.activeElement === document.body) reason.current?.focus();
    focusedRow.current = null;
  }, [focusedRow]);
  return (
    <div ref={reason} className="reason" tabIndex={-1}>
      <WhyNothing {...known} />
    </div>
  );
}

function WhyNothing({ asked, isCurrent, roots, progress }: Omit<NothingProps, "focusedRow">) {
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
