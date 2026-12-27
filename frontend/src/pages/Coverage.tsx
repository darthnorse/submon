import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef } from "react";
import {
  type AtlasFilters,
  atlasQuery,
  forget,
  isAtRest,
  type MediaKind,
  overviewQuery,
  pacedBy,
  profilesQuery,
  progressQuery,
  type Root,
  rootsQuery,
} from "../api";
import { Atlas } from "../components/Atlas";
import { Away } from "../components/Away";
import { Empty } from "../components/Empty";
import { Failure } from "../components/Failure";
import { Folded } from "../components/Folded";
import { useFilters } from "../components/filters";
import { Heading } from "../components/Heading";
import { Incomplete } from "../components/Incomplete";
import { useLanguageNames } from "../components/LanguageTag";
import { Legend } from "../components/Legend";
import { STATUSES } from "../components/Mark";
import { NoLanguages, NothingAdded } from "../components/NoLanguages";
import { Pager } from "../components/Pager";
import { Select } from "../components/Select";
import { KINDS, languagesOf, numberIn, profilesFor, useChosenProfile } from "../components/scope";
import { bandOf } from "../components/squares";
import { Tabs } from "../components/Tabs";

const FILTERS = { kind: "", lang: "", profile: "", gaps: "", page: "1" };
type Filters = typeof FILTERS;

const SHOW: Record<MediaKind, readonly (readonly [string, string])[]> = {
  series: [
    ["", "All series"],
    ["1", "With missing episodes"],
  ],
  movie: [
    ["", "All movies"],
    ["1", "Missing"],
  ],
};

function askedBy({ lang, gaps, page }: Filters, kind: MediaKind, profile: number | undefined): AtlasFilters {
  return {
    kind,
    page: numberIn(page) ?? 1,
    ...(/^[a-z]{2,3}$/.test(lang) && { lang }),
    ...(profile && { profile }),
    ...(gaps === "1" && { gaps: true }),
  };
}

const kindWithin = (roots: Root[] | undefined): MediaKind =>
  roots?.some(({ kind }) => kind === "movie") && !roots.some(({ kind }) => kind === "series")
    ? "movie"
    : "series";

export default function Coverage() {
  const [filters, change] = useFilters(FILTERS);
  const roots = useQuery(rootsQuery);
  const { profiles, chosen, isKnown, failed, retry } = useChosenProfile(filters.profile);
  const { data: progress } = useQuery(progressQuery);
  const names = useLanguageNames();
  // Shows come first: a list does not show where in them the gaps are.
  const kind = KINDS.find(([key]) => key === filters.kind)?.[0] ?? kindWithin(roots.data);
  const asked = askedBy(filters, kind, chosen);
  const canAsk = !roots.isPending && isKnown;
  const { data, error, refetch, isPlaceholderData } = useQuery({
    ...atlasQuery(asked),
    enabled: canAsk,
    placeholderData: keepPreviousData,
    refetchInterval: pacedBy(progress),
  });
  const { data: numbers } = useQuery({
    ...overviewQuery({ kind, ...(chosen && { profile: chosen }) }),
    enabled: canAsk,
    refetchInterval: pacedBy(progress),
  });
  const endedAt = progress?.endedAt ?? 0;
  useEffect(() => {
    if (endedAt)
      forget(
        ...["atlas", "overview", "title"].map((key) => ({ queryKey: [key] })),
        rootsQuery,
        profilesQuery,
      );
  }, [endedAt]);
  const bands = useMemo(() => data?.items.map(bandOf) ?? [], [data?.items]);
  const top = useRef<HTMLDivElement>(null);
  const shown = data?.asked.kind ?? kind;
  const language = data?.language;
  const wanted = languagesOf(profilesFor(asked, profiles), { isRequired: true });
  const offered = [...new Set([...wanted, ...(language ? [language] : [])])];
  const isRead =
    progress !== undefined &&
    isAtRest(progress) &&
    roots.data?.every((root) => root.last_complete_scan && root.health === "ok");
  const linkTo = (key: MediaKind) => {
    const { lang, profile, gaps } = filters;
    const next = Object.entries({ kind: key, lang, profile, gaps }).filter(([, value]) => value);
    return `?${new URLSearchParams(next)}`;
  };

  function whyNothing() {
    if (roots.data?.length === 0) return <NothingAdded />;
    if (language === null) return <NoLanguages />;
    const of = shown === "movie" ? "movies" : "series";
    if (!roots.data?.some((root) => root.kind === shown)) return <NothingAdded of={of} />;
    if (data?.asked.gaps && isRead) return <Empty title="Nothing is missing." />;
    if (data?.asked.gaps) return <Empty title="Nothing is known to be missing yet." />;
    return <Empty title={isRead ? `No ${of} here.` : `SubMon knows of no ${of} here yet.`} />;
  }

  return (
    <div className="coverage">
      <div className="head">
        <Heading>Coverage</Heading>
        <div className="controls">
          {offered.length > 0 && (
            <Select
              label="Language"
              value={language ?? offered[0] ?? ""}
              options={offered.map((code) => [code, names?.of(code) ?? code] as const)}
              onChange={(lang) => change({ lang })}
            />
          )}
          <Folded name="Filters" isSet={[asked.gaps, asked.profile]}>
            <Select
              label="Show"
              value={asked.gaps ? "1" : ""}
              options={SHOW[kind]}
              onChange={(gaps) => change({ gaps })}
            />
            {(profiles.length > 1 || chosen) && (
              <Select
                label="Profile"
                value={`${chosen ?? ""}`}
                options={[["", "All"], ...profiles.map(({ id, name }) => [`${id}`, name] as const)]}
                onChange={(profile) => change({ profile, lang: "" })}
              />
            )}
          </Folded>
        </div>
      </div>
      <div ref={top}>
        <Tabs
          label="Kind"
          tabs={KINDS.toReversed().map(([key, text]) => ({ to: linkTo(key), text, current: key === kind }))}
        />
      </div>
      <Away roots={roots.data} kind={kind} />
      {roots.error && !roots.data && <Failure problem={roots.error} onRetry={roots.refetch} />}
      {failed && <Failure problem={failed} onRetry={retry} />}
      {error && !data && <Failure problem={error} onRetry={refetch} />}
      {roots.data && roots.data.length > 0 && numbers && (
        <Incomplete roots={roots.data} progress={progress} leftOut={numbers.left_out} />
      )}
      {data && names && roots.data && (
        <div className={isPlaceholderData ? "old" : undefined} aria-busy={isPlaceholderData}>
          {data.items.length === 0 || !language ? (
            whyNothing()
          ) : (
            <>
              <div className="above">
                <p className="quiet">One square is one {shown === "movie" ? "movie" : "episode"}</p>
                <Legend statuses={STATUSES} />
              </div>
              <Atlas bands={bands} language={language} names={names} />
              <Pager
                page={data.page}
                pages={data.pages}
                total={data.total}
                of={shown === "movie" ? "movie" : "series"}
                {...(shown === "series" && { many: "series" })}
                onTurn={(page) => {
                  change({ page: `${page}` });
                  top.current?.scrollIntoView({ block: "nearest" });
                }}
              />
            </>
          )}
        </div>
      )}
    </div>
  );
}
