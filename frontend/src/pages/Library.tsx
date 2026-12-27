import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { lazy, useEffect, useEffectEvent, useId, useRef, useState } from "react";
import { Link, Route, Routes, useSearchParams } from "react-router";
import {
  forget,
  isReading,
  type MediaKind,
  type Profile,
  type Progress,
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
  const isBusy = progress !== undefined && (isReading(progress) || progress.evaluations > 0);
  const { data, error, refetch, isPlaceholderData } = useQuery({
    ...titlesQuery(asked),
    enabled: !roots.isPending,
    placeholderData: keepPreviousData,
    refetchInterval: isBusy ? 10_000 : false,
  });
  const wasBusy = useRef(false);
  useEffect(() => {
    if (wasBusy.current && !isBusy) forget({ queryKey: ["titles"] }, profilesQuery);
    wasBusy.current = isBusy;
  }, [isBusy]);

  const chosen = profiles.filter(({ id }) => id === asked.profile);
  const inUse = profiles.filter((profile) => usedFor(kind, profile));
  const shown = chosen.length > 0 ? chosen : inUse.length > 0 ? inUse : profiles.slice(0, 1);
  const languages = [...new Set(shown.flatMap(({ rules }) => rules.map(({ language }) => language)))];
  const table = useRef<HTMLDivElement>(null);

  return (
    <>
      <div className="head">
        <Heading>Library</Heading>
        <div className="controls">
          <Search value={filters.q} onChange={(q) => change({ q })} />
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
              ...[...new Set([...languages, ...(asked.lang ? [asked.lang] : [])])].map(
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
        </div>
      </div>
      <Waiting progress={progress} server={servers?.[0]} />
      <div ref={table}>
        <KindTabs kind={kind} titles={(each) => data?.kinds[each].titles} />
      </div>
      {!awaitsProfiles && profiles.length > 0 && languages.length === 0 && (
        <p className="notice">
          No languages are wanted yet. <Link to="/setup/languages">Choose languages</Link>
        </p>
      )}
      {error && !data && <Failure problem={error} onRetry={refetch} />}
      {data && names && !awaitsProfiles && (
        <>
          <p className="hidden" role="status">
            {!isPlaceholderData && plural(data.total, "title")}
          </p>
          {data.total === 0 ? (
            <Nothing kind={kind} asked={asked} roots={roots.data} progress={progress} />
          ) : (
            <Titles
              kind={kind}
              page={data}
              names={names}
              shown={shown}
              languages={languages}
              showsProfile={profiles.length > 1}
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

interface TitlesProps {
  kind: MediaKind;
  page: TitleList;
  names: Names;
  /** The profiles that these titles can follow. */
  shown: Profile[];
  languages: string[];
  showsProfile: boolean;
  isOld: boolean;
  selected: string;
  onSelect: (id: number) => void;
  onTurn: (page: number) => void;
}

function Titles(props: TitlesProps) {
  const { kind, page, names, shown, languages, showsProfile, isOld, selected, onSelect, onTurn } = props;
  const isNarrow = useIsNarrow();
  const { items } = page;
  const fromAddress = items.find(({ id }) => `${id}` === selected);
  const current = fromAddress ?? items[0];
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
            label={kind === "movie" ? "Movies" : "Series"}
            titles={items}
            names={names}
            columns={columns}
            showsProfile={showsProfile}
            isOld={isOld}
            {...(!isNarrow && {
              selection: { id: current?.id, isFromAddress: fromAddress !== undefined, onSelect },
            })}
          />
        </div>
        <Pager page={page.page} pages={page.pages} total={page.total} of="title" onTurn={onTurn}>
          {kind === "series" && ` with ${plural(page.videos, "episode")}`}
        </Pager>
      </section>
      {current && !isNarrow && <Inspector title={current} names={names} />}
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
  kind: MediaKind;
  asked: TitleFilters;
  roots: Root[] | undefined;
  progress: Progress | undefined;
}

function Nothing({ kind, asked, roots, progress }: NothingProps) {
  const of = kind === "movie" ? "movies" : "series";
  const isKnown =
    progress !== undefined &&
    !isReading(progress) &&
    progress.scans + progress.waiting + progress.evaluations === 0 &&
    roots?.every((root) => root.last_complete_scan);
  if (asked.q || asked.lang || asked.profile || asked.show !== "all")
    return (
      <Empty title={isKnown ? "Nothing here matches." : "Nothing here matches yet."}>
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
  if (roots && !roots.some((root) => root.kind === kind))
    return (
      <Empty title={`No library of ${of} was added yet.`}>
        <p>
          <Link to="/settings/libraries/add">Add folders</Link>
        </p>
      </Empty>
    );
  if (isKnown) return <Empty title={`There are no ${of} in your folders.`} />;
  return (
    <Empty title={`SubMon has not found any ${of} yet.`}>
      <p>They appear here as soon as the media server has named them.</p>
    </Empty>
  );
}
