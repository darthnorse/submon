import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, Navigate } from "react-router";
import {
  api,
  forget,
  isAtRest,
  ok,
  type Place,
  progressQuery,
  type ReviewItem,
  type ReviewTab,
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
import { Gap, LongList } from "../components/LongList";
import { Path } from "../components/Path";
import { PlaceName } from "../components/PlaceName";
import { useLongList } from "../components/parts";
import { ROOT_PROBLEMS, retried, reviewed } from "../components/reasons";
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
  const [filters] = useFilters({ tab: "" });
  const asked = KEYS.find((key) => key === filters.tab);
  const tab = asked ?? "language";
  const { data: progress } = useQuery(progressQuery);
  const isBusy = progress !== undefined && !isAtRest(progress);
  const list = useLongList(reviewQuery(tab), { size: 50, refetchInterval: isBusy ? 10_000 : false });
  const { data, error, refetch } = list;
  const changedAt = progress?.changedAt ?? 0;
  useEffect(() => {
    if (changedAt) forget({ queryKey: ["review"] }, rootsQuery);
  }, [changedAt]);
  const names = useLanguageNames();
  const { data: roots = [] } = useQuery(rootsQuery);
  const { data: servers } = useQuery(serversQuery);
  const [answer, setAnswer] = useState<Answer | null>(null);

  if (data && !asked) {
    const first = KEYS.find((key) => data.counts[key] > 0) ?? tab;
    return <Navigate to={`?tab=${first}`} replace />;
  }
  const isListed = data?.asked === tab;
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
      {isListed && names && data.items.length === 0 && (
        <div className="reason" {...list.of<HTMLDivElement>()}>
          <Empty title={isBusy ? "Nothing to review here so far." : "Nothing to review here."}>
            {isBusy && <p>SubMon is still working on your files.</p>}
          </Empty>
        </div>
      )}
      {isListed && names && data.items.length > 0 && (
        <LongList list={list} total={plural(data.total, tab.endsWith("videos") ? "video" : "subtitle")}>
          <ul className="review" aria-label={TABS[tab]} {...list.of<HTMLUListElement>()}>
            <Gap list={data} side="before" />
            {data.items.map((item, index) => (
              <li
                key={item.id}
                data-row={item.id}
                aria-setsize={data.total}
                aria-posinset={data.skip + index + 1}
              >
                <Item item={item} tab={tab} names={names} server={servers?.[0]?.name} onAnswer={setAnswer} />
              </li>
            ))}
            <Gap list={data} side="after" />
          </ul>
        </LongList>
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
  server: string | undefined;
  onAnswer: (answer: Answer | null) => void;
}

function Item({ item, tab, names, server, onAnswer }: ItemProps) {
  const { root_path, path, places, suggestion, message } = item;
  const [folder, name] = parted(path);
  const { wrong, advice } = reviewed(tab, item, {
    nameOf: names.of,
    server,
  });
  return (
    <>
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
    </>
  );
}

const MOST_PLACES = 5;

function Places({ places }: { places: Place[] }) {
  return (
    <ul className="places">
      {places.slice(0, MOST_PLACES).map((place) => (
        <li key={`${place.title_id} ${place.season} ${place.episode}`}>
          <PlaceName place={place} isLink />
        </li>
      ))}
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
