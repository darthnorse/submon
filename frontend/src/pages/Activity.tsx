import { useQuery } from "@tanstack/react-query";
import { useEffect, useId } from "react";
import { Link, useSearchParams } from "react-router";
import {
  activityQuery,
  type EventFilters,
  type EventKind,
  forget,
  isChanging,
  type ListedScan,
  progressQuery,
  rootsQuery,
  type Scan,
  scansQuery,
} from "../api";
import { Batches, isShow, OneBatch, useForOwner } from "../components/Batches";
import { Empty } from "../components/Empty";
import { EventList } from "../components/EventList";
import { Failure } from "../components/Failure";
import { Folded } from "../components/Folded";
import { useFilters, useTyped } from "../components/filters";
import { DOWNLOADS } from "../components/GetMissing";
import { Heading } from "../components/Heading";
import { useLanguageNames } from "../components/LanguageTag";
import { Gap, LongList } from "../components/LongList";
import { NewVideos, useNewVideos } from "../components/NewVideos";
import { Path } from "../components/Path";
import { PlaceName } from "../components/PlaceName";
import { Progress, ScanNow } from "../components/Progress";
import { rowOf, useLongList } from "../components/parts";
import { EVENT_KINDS } from "../components/reasons";
import { Search } from "../components/Search";
import { optionsOf, Select } from "../components/Select";
import { foundSaid } from "../components/scans";
import { numberIn } from "../components/scope";
import { Tabs } from "../components/Tabs";
import { count, plural, runningTime, when } from "../components/text";

const FILTERS = { tab: "scans", kind: "", type: "", from: "", to: "", title: "", q: "", batch: "", show: "" };
const TYPES: Record<NonNullable<EventFilters["type"]>, string> = {
  video: "Videos",
  subtitle: "Subtitles",
  title: "Titles",
  profile: "Profiles",
  settings: "Settings",
};

export default function Activity() {
  const [filters, change] = useFilters(FILTERS);
  const isHistory = filters.tab === "history";
  const isDownloads = filters.tab === "downloads";
  const batch = numberIn(filters.batch);
  const forOwner = useForOwner() + useNewVideos().length;
  const { data: progress } = useQuery(progressQuery);
  const changedAt = progress?.changedAt ?? 0;
  useEffect(() => {
    if (changedAt) forget({ queryKey: ["activity"] }, { queryKey: ["scans"] });
  }, [changedAt]);
  const endedAt = progress?.endedAt ?? 0;
  useEffect(() => {
    if (endedAt) forget(rootsQuery);
  }, [endedAt]);
  const isBusy = progress !== undefined && isChanging(progress);
  return (
    <>
      <div className="head">
        <Heading>Activity</Heading>
        {isHistory ? (
          <HistoryFilters filters={filters} change={change} />
        ) : (
          !isDownloads && (
            <div className="buttons">
              <ScanNow />
            </div>
          )
        )}
      </div>
      <Tabs
        label="Activity"
        tabs={[
          { to: "?tab=scans", text: "Scans", current: !isHistory && !isDownloads },
          {
            to: DOWNLOADS,
            text: "Downloads",
            current: isDownloads,
            ...(forOwner > 0 && { count: forOwner }),
          },
          { to: "?tab=history", text: "History", current: isHistory },
        ]}
      />
      {isHistory ? (
        <Events asked={askedBy(filters)} isBusy={isBusy} />
      ) : !isDownloads ? (
        <Scans isBusy={isBusy} />
      ) : batch ? (
        <OneBatch key={batch} id={batch} show={isShow(filters.show) ? filters.show : "all"} />
      ) : (
        <>
          <NewVideos />
          <Batches />
        </>
      )}
    </>
  );
}

type Filters = typeof FILTERS;

function isDay(day: string) {
  if (!/^(19[789]\d|20\d\d|21\d\d)-\d\d-\d\d$/.test(day)) return false;
  const time = new Date(`${day}T00:00:00Z`);
  // Some browsers take 31 February for a day in March.
  return !Number.isNaN(time.getTime()) && time.toISOString().startsWith(day);
}

/** An address can be typed, or come from an older SubMon. What makes no sense in it is not asked for. */
function askedBy({ kind, type, from, to, title, q }: Filters): EventFilters {
  const query = q.trim().slice(0, 200);
  const titleId = numberIn(title);
  return {
    ...(Object.hasOwn(EVENT_KINDS, kind) && { kind: kind as EventKind }),
    ...(Object.hasOwn(TYPES, type) && { type: type as keyof typeof TYPES }),
    ...(isDay(from) && { from }),
    ...(isDay(to) && { to }),
    ...(titleId && { title: titleId }),
    ...(query && { q: query }),
  };
}

function HistoryFilters({
  filters,
  change,
}: {
  filters: Filters;
  change: (changes: Partial<Filters>) => void;
}) {
  const { kind, type, from, to, q } = filters;
  return (
    <div className="controls">
      <Search value={q} onChange={(q) => change({ q })} hint="Title or path" />
      <Folded name="Filters" isSet={[kind, type, from, to]}>
        <Select
          label="What"
          value={kind}
          options={[["", "Everything"], ...optionsOf<string>(EVENT_KINDS)]}
          onChange={(kind) => change({ kind })}
        />
        <Select
          label="About"
          value={type}
          options={[["", "All"], ...optionsOf<string>(TYPES)]}
          onChange={(type) => change({ type })}
        />
        <div className="period">
          <Day label="From" value={from} onChange={(from) => change({ from })} />
          <Day label="To" value={to} onChange={(to) => change({ to })} />
        </div>
      </Folded>
    </div>
  );
}

function Day({
  label,
  value,
  onChange,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
}) {
  const { typed, setTyped, sent, send } = useTyped(value, onChange);
  const id = useId();
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      <input
        id={id}
        type="date"
        value={typed}
        min="2000-01-01"
        max="2199-12-31"
        onChange={({ target }) => {
          // While its year is typed it is a day in the year 2, which must stay in the field.
          setTyped(target.value);
          if (target.validity.valid) send(target.value);
        }}
        // Setting what is there already would undo what "Show everything" sets next: React keeps such an update and
        // applies it once more.
        onBlur={() => typed !== sent && setTyped(sent)}
      />
    </div>
  );
}

function Events({ asked, isBusy }: { asked: EventFilters; isBusy: boolean }) {
  const names = useLanguageNames();
  const [params] = useSearchParams();
  const list = useLongList(activityQuery(asked), {
    size: 100,
    refetchInterval: isBusy ? 10_000 : false,
    stopIn: (row) => row.querySelector("button"),
  });
  const { data, error, refetch, isPlaceholderData } = list;
  if (error && !data) return <Failure problem={error} onRetry={refetch} />;
  if (!data || !names) return null;
  const isFiltered = Object.keys(asked).length > 0;
  const name = data.items.find(({ place }) => place?.title_id === asked.title)?.place?.name;
  const ofAll = new URLSearchParams(params);
  for (const each of ["title", "page"]) ofAll.delete(each);
  return (
    <>
      <h2 className="hidden">History</h2>
      {asked.title !== undefined && (
        <p className="notice">
          Only of {name ? <bdi>{name}</bdi> : "one title"}. <Link to={`?${ofAll}`}>Show all titles</Link>
        </p>
      )}
      <p className="hidden" role="status">
        {!isPlaceholderData && plural(data.total, "entry", "entries")}
      </p>
      {data.total === 0 ? (
        isFiltered ? (
          <Empty title="Nothing here matches.">
            <p>
              <Link to="?tab=history">Show everything</Link>
            </p>
          </Empty>
        ) : (
          <Empty title="Nothing has changed yet.">
            <p>What the first scan of a folder finds is not listed here.</p>
          </Empty>
        )
      ) : (
        <LongList list={list} total={plural(data.total, "entry", "entries")}>
          <EventList list={list} part={data} names={names} />
        </LongList>
      )}
    </>
  );
}

const STATES: Record<Scan["state"], string> = {
  queued: "Waiting",
  running: "Running",
  done: "Finished",
  stopped: "Stopped",
  failed: "Not finished",
  needs_confirmation: "Waits for you",
};

function Scans({ isBusy }: { isBusy: boolean }) {
  const list = useLongList(scansQuery, { size: 60, refetchInterval: isBusy ? 5_000 : false });
  const { data, error, refetch } = list;
  return (
    <>
      <section className="now" aria-labelledby="working">
        <h2 id="working">Working now</h2>
        <Progress />
      </section>
      <h2>Scans</h2>
      {error && !data && <Failure problem={error} onRetry={refetch} />}
      {data?.total === 0 && <Empty title="No folder was scanned yet." />}
      {data && data.total > 0 && (
        <LongList list={list} total={plural(data.total, "scan")}>
          <ul className="scans" aria-label="Scans" {...list.of<HTMLUListElement>()}>
            <Gap list={data} side="before" />
            {data.items.map((scan, index) => (
              <li key={scan.id} {...rowOf(scan.id, data.skip + index, data.total)}>
                <ScanRow scan={scan} />
              </li>
            ))}
            <Gap list={data} side="after" />
          </ul>
        </LongList>
      )}
    </>
  );
}

function ScanRow({ scan }: { scan: ListedScan }) {
  const {
    root_name,
    state,
    started,
    finished,
    started_by,
    files_seen,
    added,
    changed,
    missing,
    error,
    about,
    about_total,
  } = scan;
  const seconds = started && finished ? (Date.parse(finished) - Date.parse(started)) / 1000 : null;
  const hasFound = added + changed + missing > 0;
  const isProblem = state === "failed" || state === "needs_confirmation";
  return (
    <>
      <h3>
        <bdi>{root_name}</bdi>
        {scan.folders?.map((folder) => (
          <span className="quiet block" key={folder}>
            <Path>{folder}</Path>
          </span>
        ))}
      </h3>
      <p>
        {started ? when(started) : "Not started yet"}
        <span className="quiet block">{started_by === "owner" ? "Started by you" : "By schedule"}</span>
      </p>
      <p>
        <span className={isProblem ? "need" : undefined}>{STATES[state]}</span>
        {seconds !== null && ` in ${runningTime(seconds)}`}
        <span className="quiet block">{plural(files_seen, "file")} seen</span>
      </p>
      <div>
        {error && <p>{error}</p>}
        {(hasFound || state === "done") && <p>{foundSaid(scan)}</p>}
        {about.length > 0 && (
          <ul className="places-named" aria-label="What changed">
            {about.map((place) => (
              <li key={`${place.title_id} ${place.season} ${place.episode_id}`}>
                <PlaceName place={place} isLink />
              </li>
            ))}
          </ul>
        )}
        {about_total > about.length && <p className="quiet">and {count(about_total - about.length)} more</p>}
        {scan.unreadable_total > 0 && <p>{plural(scan.unreadable_total, "folder")} could not be read</p>}
        {scan.vanished_total > 0 && <p>{plural(scan.vanished_total, "folder")} went away during the scan</p>}
        {isProblem && (
          <p>
            <Link to="/settings/libraries">Libraries</Link>
          </p>
        )}
      </div>
    </>
  );
}
