import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { type ReactNode, useEffect } from "react";
import { Link } from "react-router";
import {
  type Attention,
  activityQuery,
  coverageHistoryQuery,
  forget,
  isChanging,
  type MediaKind,
  type Overview as Numbers,
  overviewQuery,
  profilesQuery,
  progressQuery,
  type Root,
  reviewQuery,
  rootsQuery,
  type Scope,
  type Progress as Work,
} from "../api";
import { Empty } from "../components/Empty";
import { subjectOf } from "../components/EventList";
import { happened } from "../components/events";
import { Failure } from "../components/Failure";
import { useFilters } from "../components/filters";
import { Heading } from "../components/Heading";
import { History, hasLines } from "../components/HistoryChart";
import { LanguageBar, SEGMENTS } from "../components/LanguageBar";
import { useLanguageNames } from "../components/LanguageTag";
import { Legend } from "../components/Legend";
import { useIsNarrow } from "../components/narrow";
import { Progress, ScanNow } from "../components/Progress";
import { SERVER_PROBLEMS } from "../components/reasons";
import { Select } from "../components/Select";
import { plural, when } from "../components/text";

const SHOW = [
  ["", "Movies and series"],
  ["movie", "Movies"],
  ["series", "Series"],
] as const satisfies readonly (readonly ["" | MediaKind, string])[];
const DAYS = [
  ["7", "7 days"],
  ["30", "30 days"],
  ["90", "90 days"],
  ["365", "A year"],
] as const;

const FILTERS = { kind: "", profile: "", days: "30" };

const LONGEST = 365;

const LEAST_WAIT = 10_000;

export default function Overview() {
  const [filters, change] = useFilters(FILTERS);
  const folders = useQuery(rootsQuery);
  const roots = folders.data;
  const { data: profiles = [] } = useQuery(profilesQuery);
  const { data: progress } = useQuery(progressQuery);
  const names = useLanguageNames();
  const isNarrow = useIsNarrow();
  const kind = SHOW.find(([key]) => key === filters.kind)?.[0] ?? "";
  const profile = profiles.find(({ id }) => `${id}` === filters.profile)?.id;
  const days = DAYS.find(([key]) => key === filters.days)?.[0] ?? "30";
  const scope: Scope = { ...(kind && { kind }), ...(profile && { profile }) };
  const isBusy = progress !== undefined && isChanging(progress);
  const { changedAt, endedAt } = progress ?? { changedAt: 0, endedAt: 0 };

  const { data, error, refetch, isPlaceholderData } = useQuery({
    ...overviewQuery(scope),
    placeholderData: keepPreviousData,
    refetchInterval: ({ state: { data, dataUpdatedAt, errorUpdatedAt } }) => {
      if (!data || !(isBusy || changedAt > data.askedAt)) return false;
      // It adds up the whole library, which can take a small machine seconds.
      const wait = Math.max(LEAST_WAIT, 10 * (dataUpdatedAt - data.askedAt));
      return Math.max(1_000, Math.max(dataUpdatedAt, errorUpdatedAt) + wait - Date.now());
    },
  });
  const history = useQuery({
    ...coverageHistoryQuery({ ...scope, days: Number(days) }),
    placeholderData: keepPreviousData,
  });
  useEffect(() => {
    if (changedAt) forget(...["coverage history", "activity", "review"].map((key) => ({ queryKey: [key] })));
  }, [changedAt]);
  // These are slower, so that they do not follow every video that the media server has named.
  useEffect(() => {
    if (endedAt) forget({ queryKey: ["overview"] }, rootsQuery);
  }, [endedAt]);

  const isAway = roots?.some(({ health }) => health !== "ok") ?? false;
  const isRead = roots !== undefined && roots.length > 0 && roots.every((root) => root.last_complete_scan);
  const wanted = data?.languages.map(({ language }) => language) ?? [];
  const isShort = history.data !== undefined && wanted.length > 0 && !hasLines(history.data, wanted);
  const mayBeLonger = isShort && days !== `${LONGEST}`;
  const longest = useQuery({
    ...coverageHistoryQuery({ ...scope, days: LONGEST }),
    enabled: mayBeLonger && !history.isPlaceholderData,
  });
  const awaitsLongest = mayBeLonger && !longest.data;
  const untold = (mayBeLonger ? [history, longest] : [history]).find(({ error, data }) => error && !data);
  // In the order of the picture, for the keyboard.
  const scanNow = (
    <div className="buttons">
      <ScanNow />
    </div>
  );
  return (
    <>
      <div className="head overview">
        <Heading>Overview</Heading>
        {isNarrow && scanNow}
        {roots?.length !== 0 && (
          <div className="controls">
            <Select label="Show" value={kind} options={SHOW} onChange={(kind) => change({ kind })} />
            {profiles.length > 1 && (
              <Select
                label="Profile"
                value={profile ? `${profile}` : ""}
                options={[["", "All"], ...profiles.map(({ id, name }) => [`${id}`, name] as const)]}
                onChange={(profile) => change({ profile })}
              />
            )}
          </div>
        )}
        {!isNarrow && scanNow}
      </div>
      {error && !data && <Failure problem={error} onRetry={refetch} />}
      <div className="split numbers">
        <section aria-labelledby="coverage">
          <div className="above">
            <h2 id="coverage">Coverage by language</h2>
            {data && data.languages.length > 0 && roots?.length !== 0 && <Legend statuses={SEGMENTS} />}
          </div>
          {folders.error && !roots && <Failure problem={folders.error} onRetry={folders.refetch} />}
          {data && names && roots && (
            <>
              <Incomplete roots={roots} progress={progress} leftOut={data.left_out} />
              {data.languages.length > 0 && roots.length > 0 ? (
                <ul className={isPlaceholderData ? "old" : undefined} aria-busy={isPlaceholderData}>
                  {data.languages.map((language) => (
                    <LanguageBar
                      key={language.language}
                      language={language}
                      names={names}
                      scope={data.asked}
                      isAll={isRead && Object.values(data.left_out).every((number) => number === 0)}
                    />
                  ))}
                </ul>
              ) : (
                <NoLanguages hasRoots={roots.length > 0} />
              )}
            </>
          )}
        </section>
        <aside aria-labelledby="attention">
          <h2 id="attention">Needs a look</h2>
          {data && <NeedsALook items={data.attention} />}
        </aside>
      </div>
      <div className="split numbers">
        <section aria-labelledby="history">
          <div className="above">
            <h2 id="history">Coverage history</h2>
            <Select label="Period" value={days} options={DAYS} onChange={(days) => change({ days })} />
          </div>
          {untold?.error && <Failure problem={untold.error} onRetry={untold.refetch} />}
          {history.data && data && names && roots && !awaitsLongest && !untold && (
            <div
              className={history.isPlaceholderData ? "old" : undefined}
              aria-busy={history.isPlaceholderData}
            >
              <History
                history={history.data}
                wanted={wanted}
                names={names}
                isAway={isAway}
                isRead={isRead}
                hasOlder={longest.data !== undefined && hasLines(longest.data, wanted)}
              />
            </div>
          )}
        </section>
        <aside>
          <section aria-labelledby="working">
            <h2 id="working">Working now</h2>
            <Progress />
          </section>
          <section aria-labelledby="recent">
            <h2 id="recent">Recent</h2>
            <Recent />
          </section>
        </aside>
      </div>
    </>
  );
}

const NoLanguages = ({ hasRoots }: { hasRoots: boolean }) =>
  hasRoots ? (
    <Empty title="No languages are wanted yet.">
      <p>
        <Link to="/setup/languages">Choose languages</Link>
      </p>
    </Empty>
  ) : (
    <Empty title="No library was added yet.">
      <p>
        <Link to="/settings/libraries/add">Add folders</Link>
      </p>
    </Empty>
  );

interface IncompleteProps {
  roots: Root[];
  progress: Work | undefined;
  leftOut: Numbers["left_out"];
}

/** What the numbers do not contain yet. */
function Incomplete({ roots, progress, leftOut }: IncompleteProps) {
  const { unavailable, unidentified, unassigned } = leftOut;
  const isFirst = roots.some((root) => !root.last_complete_scan && root.health === "ok");
  const parts = [
    unavailable > 0 && `${plural(unavailable, "video")} in a folder that is not available`,
    unidentified > 0 && `${plural(unidentified, "video")} that the media server has not named`,
    unassigned > 0 && `${plural(unassigned, "video")} without a profile`,
  ].filter(Boolean);
  const isMoving = progress !== undefined && (isChanging(progress) || progress.probes + progress.checks > 0);
  return (
    <>
      {isFirst ? (
        <p className="notice">
          <b>These numbers are not complete yet.</b> SubMon is still looking through your library for the
          first time.
        </p>
      ) : (
        isMoving && (
          <p className="notice">
            {progress.paused
              ? "Some files are not read yet, so these numbers can still change."
              : "SubMon is still reading, so these numbers can still change."}
          </p>
        )
      )}
      {parts.length > 0 && <p className="notice">Not counted: {parts.join(", ")}.</p>}
    </>
  );
}

const LISTS = "/review?tab=";
/** What each of them is, and where exactly that is listed. A new code without an entry does not compile. */
const LOOKS: Record<Attention["code"], (item: Attention) => { to: string; title: ReactNode; more?: string }> =
  {
    server_problem: ({ name, problem }) => ({
      to: "/settings/server",
      title: (
        <>
          <bdi>{name}</bdi> {problem ? SERVER_PROBLEMS[problem] : "cannot be read"}
        </>
      ),
      more: "Everything SubMon knows already stays.",
    }),
    scan_to_confirm: ({ name }) => ({
      to: "/settings/libraries",
      title: (
        <>
          The scan of <bdi>{name}</bdi> waits for you
        </>
      ),
      more: "Many files were not found.",
    }),
    folder_unavailable: ({ name }) => ({
      to: "/settings/libraries",
      title: (
        <>
          <bdi>{name}</bdi> is not available
        </>
      ),
      more: "Nothing was removed.",
    }),
    unreadable_videos: ({ count: number }) => ({
      to: `${LISTS}unreadable_videos`,
      title: `${plural(number, "video")} not fully read`,
    }),
    unknown_videos: ({ count: number }) => ({
      to: `${LISTS}unknown_videos`,
      title: `${plural(number, "video")} unknown to the media server`,
    }),
    unknown_languages: ({ count: number }) => ({
      to: `${LISTS}language`,
      title: `${plural(number, "subtitle")} in an unknown language`,
    }),
    replaced_videos: ({ count: number, since }) => ({
      to: `/activity?tab=history&kind=replaced&type=video&from=${since}`,
      title: `${plural(number, "replaced video")} in the last 7 days`,
      more: number === 1 ? "Its subtitles may no longer fit." : "Their subtitles may no longer fit.",
    }),
  };

function NeedsALook({ items }: { items: Numbers["attention"] }) {
  const { data: review, error, refetch } = useQuery(reviewQuery("language", 1));
  // One file can be in several tabs, so that their numbers cannot be added up.
  const hasReview = review !== undefined && Object.values(review.counts).some((number) => number > 0);
  return (
    <>
      {items.length === 0 && review && !hasReview && <p>Nothing right now.</p>}
      {items.length > 0 && (
        <ul className="lines looks">
          {items.map((item) => {
            const { to, title, more } = LOOKS[item.code](item);
            return (
              <li key={`${item.code} ${item.root_id ?? ""}`}>
                <Link to={to}>
                  <b>{title}</b>
                  {more && <span>{more}</span>}
                </Link>
              </li>
            );
          })}
        </ul>
      )}
      {error && !review && <Failure problem={error} onRetry={refetch} />}
      {hasReview && (
        <p className="onward">
          <Link to="/review">Everything to review</Link>
        </p>
      )}
    </>
  );
}

const MOST_RECENT = 5;

function Recent() {
  const { data, error, refetch } = useQuery(activityQuery({ page: 1 }));
  if (error && !data) return <Failure problem={error} onRetry={refetch} />;
  if (!data) return null;
  if (data.total === 0) return <p>Nothing has changed yet.</p>;
  return (
    <>
      <ul className="lines">
        {data.items.slice(0, MOST_RECENT).map((event) => {
          const subject = subjectOf(event);
          return (
            <li key={event.id}>
              {subject && <b>{subject}</b>} {happened(event)}
              <span>{when(event.at)}</span>
            </li>
          );
        })}
      </ul>
      <p className="onward">
        <Link to="/activity?tab=history">The whole history</Link>
      </p>
    </>
  );
}
