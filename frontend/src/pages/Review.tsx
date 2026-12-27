import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link, Navigate } from "react-router";
import {
  api,
  forget,
  isAtRest,
  ok,
  type Place,
  profilesQuery,
  progressQuery,
  type ReviewItem,
  type ReviewTab,
  type Root,
  reviewQuery,
  rootsQuery,
  serversQuery,
  useAction,
} from "../api";
import { Button } from "../components/Button";
import { Empty } from "../components/Empty";
import { Failure } from "../components/Failure";
import { useFilters } from "../components/filters";
import { Heading } from "../components/Heading";
import { type Names, useLanguageNames } from "../components/LanguageTag";
import { Pager } from "../components/Pager";
import { Path } from "../components/Path";
import { ROOT_PROBLEMS, retried, reviewed } from "../components/reasons";
import { toEpisode } from "../components/Seasons";
import { Tabs } from "../components/Tabs";
import { parted, plural } from "../components/text";

const TABS: Record<ReviewTab, string> = {
  language: "Unknown language",
  disagree: "Name and text disagree",
  unmatched: "No matching video",
  names: "Suggested names",
  unknown_videos: "Unknown videos",
  unreadable_videos: "Videos not fully read",
};
const KEYS = Object.keys(TABS) as ReviewTab[];

export default function Review() {
  const [filters, change] = useFilters({ tab: "", page: "1" });
  const asked = KEYS.find((key) => key === filters.tab);
  const tab = asked ?? "language";
  const page = /^[1-9]\d{0,5}$/.test(filters.page) ? Number(filters.page) : 1;
  const { data: progress } = useQuery(progressQuery);
  const isBusy = progress !== undefined && !isAtRest(progress);
  const { data, error, refetch, isPlaceholderData } = useQuery({
    ...reviewQuery(tab, page),
    placeholderData: keepPreviousData,
    refetchInterval: isBusy ? 10_000 : false,
  });
  const { changedAt, endedAt } = progress ?? { changedAt: 0, endedAt: 0 };
  // biome-ignore lint/correctness/useExhaustiveDependencies: What was listed before the work ended is out of date.
  useEffect(() => {
    if (changedAt) forget({ queryKey: ["review"] }, rootsQuery);
  }, [changedAt, endedAt]);
  const names = useLanguageNames();
  const { data: roots = [] } = useQuery(rootsQuery);
  const { data: profiles } = useQuery(profilesQuery);
  const { data: servers } = useQuery(serversQuery);
  const [answer, setAnswer] = useState<Answer | null>(null);
  const list = useRef<HTMLDivElement>(null);
  const hadFocus = useRef(false);
  // An item that is dealt with goes, and takes the focus with it.
  useEffect(() => {
    if (data && hadFocus.current && document.activeElement === document.body) list.current?.focus();
  }, [data]);

  if (data && !asked) {
    const first = KEYS.find((key) => data.counts[key] > 0) ?? tab;
    return <Navigate to={`?tab=${first}`} replace />;
  }
  const isListed = data?.tab === tab;
  const away = roots.filter(
    ({ id, health }) => health !== "ok" && isListed && data.items.some(({ root_id }) => root_id === id),
  );
  const waiting = tab === "unknown_videos" ? (progress?.waiting ?? 0) : 0;

  return (
    <>
      <div className="head">
        <Heading>To review</Heading>
      </div>
      <Tabs
        label="To review"
        tabs={KEYS.map((key) => ({
          to: `?tab=${key}`,
          text: TABS[key],
          current: key === tab,
          ...(data && { count: data.counts[key] }),
        }))}
      />
      {waiting > 0 && (
        <p className="notice">
          {plural(waiting, "new video")} {waiting === 1 ? "is" : "are"} not listed here: SubMon still has to
          ask the media server about {waiting === 1 ? "it" : "them"}.
        </p>
      )}
      {away.map((root) => (
        <p className="notice" key={root.id}>
          <bdi>{root.name}</bdi> {root.health !== "ok" && ROOT_PROBLEMS[root.health]}. What is listed from it
          is from the last scan. <Link to={`/settings/libraries/${root.id}`}>Its settings</Link>
        </p>
      ))}
      {error && !data && <Failure problem={error} onRetry={refetch} />}
      {/* Above the list: a video that is read goes from it at once. */}
      <p role="status" className="notice">
        {answer?.tab === tab && (
          <>
            <bdi>{answer.name}</bdi>: {answer.text}
          </>
        )}
      </p>
      {isListed && names && (
        // biome-ignore lint/a11y/noStaticElementInteractions: It only remembers where the focus was.
        <div
          ref={list}
          className="reason"
          tabIndex={-1}
          onFocus={() => {
            hadFocus.current = true;
          }}
          onBlur={({ relatedTarget }) => {
            if (relatedTarget) hadFocus.current = false;
          }}
        >
          {data.items.length === 0 ? (
            <Empty title={isBusy ? "Nothing to review here so far." : "Nothing to review here."}>
              {isBusy && <p>SubMon is still working on your files.</p>}
            </Empty>
          ) : (
            <>
              <ul className={isPlaceholderData ? "review old" : "review"} aria-busy={isPlaceholderData}>
                {data.items.map((item) => (
                  <Item
                    key={item.id}
                    item={item}
                    tab={tab}
                    names={names}
                    root={roots.find(({ id }) => id === item.root_id)}
                    server={servers?.[0]?.name}
                    code={profiles?.[0]?.rules[0]?.language}
                    onAnswer={setAnswer}
                  />
                ))}
              </ul>
              <Pager
                page={data.page}
                pages={data.pages}
                total={data.total}
                of={tab.endsWith("videos") ? "video" : "subtitle"}
                onTurn={(next) => {
                  change({ page: `${next}` });
                  list.current?.scrollIntoView({ block: "nearest" });
                }}
              />
            </>
          )}
        </div>
      )}
    </>
  );
}

interface Answer {
  tab: ReviewTab;
  name: string;
  text: string;
}

interface ItemProps {
  item: ReviewItem;
  tab: ReviewTab;
  names: Names;
  root: Root | undefined;
  server: string | undefined;
  /** Of a language that the owner wants, for an example. */
  code: string | undefined;
  onAnswer: (answer: Answer | null) => void;
}

function Item({ item, tab, names, server, code, onAnswer }: ItemProps) {
  const { root_path, path, places, suggestion, message } = item;
  const [folder, name] = parted(path);
  const { wrong, advice } = reviewed(tab, item, {
    nameOf: names.of,
    inFileName: names.inFileName,
    server,
    code,
  });
  return (
    <li>
      <h2>
        <bdi>{name}</bdi>
      </h2>
      <p className="quiet">
        <Path>{folder ? `${root_path}/${folder}` : root_path}</Path>
      </p>
      {places.length > 0 && <Places places={places} />}
      <p>
        {wrong} {!suggestion && advice}
      </p>
      {suggestion && (
        <dl className="facts">
          <dt>Name now</dt>
          <dd>
            <Path>{name}</Path>
          </dd>
          <dt>Suggested</dt>
          <dd>
            <Path>{suggestion.name}</Path>
          </dd>
        </dl>
      )}
      {suggestion && <p>{advice}</p>}
      {tab === "unreadable_videos" && (
        <>
          {message && (
            <details>
              <summary>What FFprobe says</summary>
              <p className="path">{message}</p>
            </details>
          )}
          <ReadAgain id={item.id} onAnswer={(text) => onAnswer(text ? { tab, name, text } : null)} />
        </>
      )}
    </li>
  );
}

const MOST_PLACES = 5;

function Places({ places }: { places: Place[] }) {
  return (
    <ul className="places">
      {places.slice(0, MOST_PLACES).map((place) => {
        const { title_id, kind, name, year, season, episode, episode_name, episode_id } = place;
        const its =
          season === null
            ? []
            : [season === 0 ? "specials" : `season ${season}`, episode !== null && `episode ${episode}`];
        const open = kind === "series" ? toEpisode(season, episode_id) : "";
        return (
          <li key={`${title_id} ${season} ${episode}`}>
            <Link to={`/library/${title_id}${open}`}>
              <bdi>{name}</bdi>
              {year && ` (${year})`}
            </Link>
            {its.filter(Boolean).map((part) => `, ${part}`)}
            {episode_name && (
              <>
                : <bdi>{episode_name}</bdi>
              </>
            )}
          </li>
        );
      })}
      {places.length > MOST_PLACES && <li className="quiet">and {places.length - MOST_PLACES} more</li>}
    </ul>
  );
}

function ReadAgain({ id, onAnswer }: { id: number; onAnswer: (text: string | null) => void }) {
  const reading = useAction(async () => {
    onAnswer(null);
    onAnswer(retried(await ok(api.POST("/api/v1/files/{id}/retry", { params: { path: { id } } }))));
    forget(progressQuery, { queryKey: ["review"] });
  });
  return (
    <>
      {reading.problem && <Failure problem={reading.problem} />}
      <Button busy={reading.busy} waiting="Wait…" onClick={reading.start}>
        Read again
      </Button>
    </>
  );
}
