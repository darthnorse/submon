import { keepPreviousData, useQuery } from "@tanstack/react-query";
import {
  lazy,
  type ReactNode,
  type RefObject,
  useEffect,
  useEffectEvent,
  useId,
  useRef,
  useState,
} from "react";
import { Link, Route, Routes, useSearchParams } from "react-router";
import {
  forget,
  isAtRest,
  isChanging,
  type ListedTitle,
  type MediaKind,
  type Profile,
  type Progress,
  profilesQuery,
  progressQuery,
  type Root,
  reviewQuery,
  rootsQuery,
  type Server,
  serversQuery,
  type TitleFilters,
  type TitleList,
  titlesQuery,
} from "../api";
import { Empty } from "../components/Empty";
import { Failure } from "../components/Failure";
import { useFilters } from "../components/filters";
import { Heading } from "../components/Heading";
import { Inspector } from "../components/Inspector";
import { type Names, useLanguageNames } from "../components/LanguageTag";
import { Legend } from "../components/Legend";
import { STATUSES } from "../components/Mark";
import { useIsNarrow } from "../components/narrow";
import { Pager } from "../components/Pager";
import { ROOT_PROBLEMS, whyNoLanguages } from "../components/reasons";
import { Select } from "../components/Select";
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
const KINDS = [
  ["movie", "Movies"],
  ["series", "Series"],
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
function askedBy({ show, lang, profile, q, sort, page }: Filters, kind: MediaKind): TitleFilters {
  const one = <Key extends string>(options: readonly (readonly [Key, string])[], value: string) =>
    options.find(([key]) => key === value)?.[0] ?? (options[0]?.[0] as Key);
  const number = (value: string) => (/^[1-9]\d{0,8}$/.test(value) ? Number(value) : undefined);
  const query = q.trim().slice(0, 200);
  const profileId = number(profile);
  return {
    kind,
    show: one(SHOW, show),
    sort: one(SORT, sort),
    page: number(page) ?? 1,
    ...(/^[a-z]{2,3}$/.test(lang) && { lang }),
    ...(profileId && { profile: profileId }),
    ...(query && { q: query }),
  };
}

/** Whoever only has series begins with them. */
function kindOf(asked: string, roots: Root[] | undefined): MediaKind {
  if (asked === "movie" || asked === "series") return asked;
  const has = (kind: MediaKind) => roots?.some((root) => root.kind === kind);
  return has("series") && !has("movie") ? "series" : "movie";
}

const usedFor = (kind: MediaKind, profile: Profile) => profile[kind === "movie" ? "movies" : "series"] > 0;

/** As many languages as have room for a column with words beside the inspector. */
const MOST_COLUMNS = 4;

const LEAST_WAIT = 10_000;

function Library() {
  const [filters, change] = useFilters(FILTERS, ["selected"]);
  const roots = useQuery(rootsQuery);
  const { data: profiles = [], isPending: awaitsProfiles } = useQuery(profilesQuery);
  const { data: progress } = useQuery(progressQuery);
  const { data: servers } = useQuery({
    ...serversQuery,
    refetchInterval: progress?.waiting ? 15_000 : false,
  });
  const names = useLanguageNames();
  const kind = kindOf(filters.kind, roots.data);
  const asked = askedBy(filters, kind);
  const isBusy = progress !== undefined && isChanging(progress);
  const { changedAt, endedAt } = progress ?? { changedAt: 0, endedAt: 0 };
  const [openedAt] = useState(() => Date.now());
  const { data, error, errorUpdatedAt, refetch, isFetching, isPlaceholderData } = useQuery({
    ...titlesQuery(asked),
    enabled: !roots.isPending,
    placeholderData: keepPreviousData,
    refetchInterval: ({ state: { data, dataUpdatedAt, errorUpdatedAt } }) => {
      if (!data || !(isBusy || changedAt > data.askedAt)) return false;
      // Every answer adds up the whole library, which can take a small machine seconds.
      const wait = Math.max(LEAST_WAIT, 10 * (dataUpdatedAt - data.askedAt));
      return Math.max(1_000, Math.max(dataUpdatedAt, errorUpdatedAt) + wait - Date.now());
    },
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

  const chosen = profiles.filter(({ id }) => id === asked.profile);
  const offered = languagesOf(profilesFor(asked, profiles), { isRequired: true });
  const table = useRef<HTMLDivElement>(null);
  const focusedRow = useRef<number | null>(null);
  const away = roots.data?.filter((root) => root.kind === kind && root.health !== "ok") ?? [];

  return (
    <>
      <div className="head">
        <div className="named-page">
          <Heading>Library</Heading>
          <ToReview changedAt={changedAt} isBusy={isBusy} />
        </div>
        <div className="controls">
          <Search value={filters.q} onChange={(q) => change({ q })} />
          <Folded isSet={[asked.show !== "all", asked.lang, asked.profile, asked.sort !== "name"]}>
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
            {(profiles.length > 1 || asked.profile) && (
              <Select
                label="Profile"
                value={chosen.length > 0 ? `${asked.profile}` : ""}
                options={[["", "All"], ...profiles.map(({ id, name }) => [`${id}`, name] as const)]}
                onChange={(profile) => change({ profile, lang: "" })}
              />
            )}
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
      {away.map((root) => (
        <p className="notice" key={root.id}>
          <bdi>{root.name}</bdi> {root.health !== "ok" && ROOT_PROBLEMS[root.health]}, so SubMon cannot say
          which subtitles its videos have. <Link to={`/settings/libraries/${root.id}`}>Its settings</Link>
        </p>
      ))}
      <div ref={table}>
        <KindTabs kind={kind} titles={(each) => data?.kinds[each].titles} />
      </div>
      {profiles.length > 0 && languagesOf(profilesFor(asked, profiles)).length === 0 && (
        <p className="notice">
          No languages are wanted yet. <Link to="/setup/languages">Choose languages</Link>
        </p>
      )}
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
              focusedRow={focusedRow}
              isOld={isPlaceholderData}
              selected={filters.selected}
              onSelect={(id) => change({ selected: `${id}` })}
              onTurn={(page) => {
                change({ page: `${page}` });
                table.current?.scrollIntoView({ block: "nearest" });
              }}
            />
          )}
        </>
      )}
    </>
  );
}

/** On a phone the filters take half of the screen, so they are behind a button. */
function Folded({ isSet, children }: { isSet: unknown[]; children: ReactNode }) {
  const [isOpen, setIsOpen] = useState(false);
  if (!useIsNarrow()) return children;
  const number = isSet.filter(Boolean).length;
  return (
    <>
      <button type="button" aria-expanded={isOpen} onClick={() => setIsOpen(!isOpen)}>
        Filters and order{number > 0 && `, ${number} set`}
      </button>
      {isOpen && children}
    </>
  );
}

/** Until the overview says it. */
function ToReview({ changedAt, isBusy }: { changedAt: number; isBusy: boolean }) {
  const query = reviewQuery("language", 1);
  const { data } = useQuery({ ...query, refetchInterval: isBusy ? 10_000 : false });
  useEffect(() => {
    if (changedAt) forget({ queryKey: ["review"] });
  }, [changedAt]);
  // One file can be in several tabs, so that their numbers cannot be added up.
  const hasSome = data && Object.values(data.counts).some((number) => number > 0);
  return hasSome && <Link to="/review">To review</Link>;
}

/** The profiles that the titles can follow. */
function profilesFor({ kind, profile }: TitleFilters, profiles: Profile[]) {
  const chosen = profiles.filter(({ id }) => id === profile);
  if (chosen.length > 0) return chosen;
  const inUse = profiles.filter((each) => usedFor(kind, each));
  return inUse.length > 0 ? inUse : profiles.slice(0, 1);
}

/** The filters of the API know only required ones. */
function languagesOf(profiles: Profile[], { isRequired = false } = {}) {
  const rules = profiles.flatMap((profile) => profile.rules);
  return [...new Set(rules.filter((rule) => rule.required || !isRequired).map(({ language }) => language))];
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
  focusedRow: RefObject<number | null>;
  isOld: boolean;
  selected: string;
  onSelect: (id: number) => void;
  onTurn: (page: number) => void;
}

function Titles(props: TitlesProps) {
  const { page, names, profiles, focusedRow, isOld, selected, onSelect, onTurn } = props;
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
            label={asked.kind === "movie" ? "Movies" : "Series"}
            titles={items}
            names={names}
            columns={columns}
            showsProfile={profiles.length > 1}
            focusedRow={focusedRow}
            whyEmpty={whyEmpty}
            isOld={isOld}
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

/** Waits a moment while the owner types. */
function Search({ value, onChange }: { value: string; onChange: (value: string) => void }) {
  const [typed, setTyped] = useState(value);
  const [seen, setSeen] = useState(value);
  const [sent, setSent] = useState(value);
  const id = useId();
  if (value !== seen) {
    setSeen(value);
    // Somebody else changed it, such as "Show everything" or the back button.
    if (value !== sent) {
      setTyped(value);
      setSent(value);
    }
  }
  const send = useEffectEvent(() => {
    setSent(typed);
    onChange(typed);
  });
  useEffect(() => {
    if (typed === sent) return;
    const timer = setTimeout(send, 300);
    return () => clearTimeout(timer);
  }, [typed, sent]);
  return (
    <div className="field">
      <label htmlFor={id}>Find</label>
      <input
        id={id}
        type="search"
        value={typed}
        onChange={({ target }) => setTyped(target.value)}
        maxLength={200}
        placeholder="Name, path or IMDb id"
        autoComplete="off"
        autoCapitalize="none"
        spellCheck={false}
      />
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
  if (roots?.length === 0)
    return (
      <Empty title="No library was added yet.">
        <p>
          <Link to="/settings/libraries/add">Add folders</Link>
        </p>
      </Empty>
    );
  if (roots && its.length === 0)
    return (
      <Empty title={`No library of ${of} was added yet.`}>
        <p>
          <Link to="/settings/libraries/add">Add folders</Link>
        </p>
      </Empty>
    );
  if (isKnown && its.some(({ videos }) => videos > 0))
    return <Empty title={`The media server names no ${of} in your folders.`} />;
  if (isKnown) return <Empty title={`There are no ${of} in your folders.`} />;
  return (
    <Empty title={`SubMon has not found any ${of} yet.`}>
      <p>They appear here as soon as the media server has named them.</p>
    </Empty>
  );
}
