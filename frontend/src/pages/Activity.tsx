import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { type ReactNode, useEffect, useId, useRef } from "react";
import { Link, useSearchParams } from "react-router";
import {
  activityQuery,
  type EventFilters,
  type EventKind,
  forget,
  isChanging,
  progressQuery,
  type Scan,
  scansQuery,
} from "../api";
import { Empty } from "../components/Empty";
import { EventList } from "../components/EventList";
import { Failure } from "../components/Failure";
import { Folded } from "../components/Folded";
import { useFilters, useTyped } from "../components/filters";
import { Heading } from "../components/Heading";
import { useLanguageNames } from "../components/LanguageTag";
import { Pager } from "../components/Pager";
import { Progress, ScanNow } from "../components/Progress";
import { EVENT_KINDS } from "../components/reasons";
import { Search } from "../components/Search";
import { optionsOf, Select } from "../components/Select";
import { Tabs } from "../components/Tabs";
import { plural, runningTime, when } from "../components/text";

const FILTERS = { tab: "scans", kind: "", type: "", from: "", to: "", title: "", q: "", page: "1" };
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
  const { data: progress } = useQuery(progressQuery);
  const { changedAt, endedAt } = progress ?? { changedAt: 0, endedAt: 0 };
  // biome-ignore lint/correctness/useExhaustiveDependencies: What was listed before the work ended is out of date.
  useEffect(() => {
    if (changedAt) forget({ queryKey: ["activity"] }, { queryKey: ["scans"] });
  }, [changedAt, endedAt]);
  const isBusy = progress !== undefined && isChanging(progress);
  const page = /^[1-9]\d{0,8}$/.test(filters.page) ? Number(filters.page) : 1;
  const onTurn = (to: number) => change({ page: `${to}` });
  return (
    <>
      <div className="head">
        <Heading>Activity</Heading>
        {isHistory ? (
          <HistoryFilters filters={filters} change={change} />
        ) : (
          <div className="buttons">
            <ScanNow />
          </div>
        )}
      </div>
      <Tabs
        label="Activity"
        tabs={[
          { to: "?tab=scans", text: "Scans", current: !isHistory },
          { to: "?tab=history", text: "History", current: isHistory },
        ]}
      />
      {isHistory ? (
        <Events asked={askedBy(filters, page)} isBusy={isBusy} onTurn={onTurn} />
      ) : (
        <Scans page={page} isBusy={isBusy} onTurn={onTurn} />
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
function askedBy({ kind, type, from, to, title, q }: Filters, page: number): EventFilters {
  const query = q.trim().slice(0, 200);
  return {
    page,
    ...(Object.hasOwn(EVENT_KINDS, kind) && { kind: kind as EventKind }),
    ...(Object.hasOwn(TYPES, type) && { type: type as keyof typeof TYPES }),
    ...(isDay(from) && { from }),
    ...(isDay(to) && { to }),
    ...(/^[1-9]\d{0,14}$/.test(title) && { title: Number(title) }),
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

interface ListProps {
  isBusy: boolean;
  onTurn: (page: number) => void;
}

/** A list that stays, dimmed, until the next one is there. Turning a page leads to its top. */
function Listed({ isOld, onTurn, children, ...pager }: Omit<ListProps, "isBusy"> & ListedProps) {
  const top = useRef<HTMLDivElement>(null);
  return (
    <div ref={top} className="listed">
      <div className={isOld ? "old" : undefined} aria-busy={isOld}>
        {children}
      </div>
      <Pager
        {...pager}
        onTurn={(page) => {
          onTurn(page);
          top.current?.scrollIntoView({ block: "nearest" });
        }}
      />
    </div>
  );
}
interface ListedProps {
  page: number;
  pages: number;
  total: number;
  of: string;
  many?: string;
  isOld: boolean;
  children: ReactNode;
}

function Events({ asked, isBusy, onTurn }: ListProps & { asked: EventFilters }) {
  const names = useLanguageNames();
  const [params] = useSearchParams();
  const { data, error, refetch, isPlaceholderData } = useQuery({
    ...activityQuery(asked),
    placeholderData: keepPreviousData,
    refetchInterval: isBusy ? 10_000 : false,
  });
  if (error && !data) return <Failure problem={error} onRetry={refetch} />;
  if (!data || !names) return null;
  const { page: _, ...filters } = asked;
  const isFiltered = Object.keys(filters).length > 0;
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
        <Listed {...data} of="entry" many="entries" isOld={isPlaceholderData} onTurn={onTurn}>
          <EventList events={data.items} names={names} />
        </Listed>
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

function Scans({ page, isBusy, onTurn }: ListProps & { page: number }) {
  const { data, error, refetch, isPlaceholderData } = useQuery({
    ...scansQuery(page),
    placeholderData: keepPreviousData,
    refetchInterval: isBusy ? 5_000 : false,
  });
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
        <Listed {...data} of="scan" isOld={isPlaceholderData} onTurn={onTurn}>
          <ul className="scans">
            {data.items.map((scan) => (
              <ScanRow key={scan.id} scan={scan} />
            ))}
          </ul>
        </Listed>
      )}
    </>
  );
}

function ScanRow({ scan }: { scan: Scan }) {
  const { root_name, state, started, finished, started_by, files_seen, added, changed, missing, error } =
    scan;
  const seconds = started && finished ? (Date.parse(finished) - Date.parse(started)) / 1000 : null;
  const found = [
    added > 0 && plural(added, "new file"),
    changed > 0 && `${plural(changed, "file")} replaced`,
    missing > 0 && `${plural(missing, "file")} gone`,
  ].filter(Boolean);
  const isProblem = state === "failed" || state === "needs_confirmation";
  return (
    <li>
      <h3>
        <bdi>{root_name}</bdi>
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
        {(found.length > 0 || state === "done") && <p>{found.join(", ") || "Nothing had changed"}</p>}
        {scan.unreadable_total > 0 && <p>{plural(scan.unreadable_total, "folder")} could not be read</p>}
        {scan.vanished_total > 0 && <p>{plural(scan.vanished_total, "folder")} went away during the scan</p>}
        {isProblem && (
          <p>
            <Link to="/settings/libraries">Libraries</Link>
          </p>
        )}
      </div>
    </li>
  );
}
