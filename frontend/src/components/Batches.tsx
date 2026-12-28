import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link } from "react-router";
import {
  ApiProblem,
  api,
  type Batch,
  type BatchItem,
  type BatchShow,
  batchesQuery,
  batchItemsQuery,
  batchQuery,
  type Doubt,
  forget,
  forgetBatches,
  noteBatch,
  ok,
  useAction,
} from "../api";
import { Button } from "./Button";
import { DownloadState } from "./DownloadState";
import { Empty } from "./Empty";
import { Failure } from "./Failure";
import { DOWNLOADS, sumOf, toBatch } from "./GetMissing";
import { type Names, useLanguageNames } from "./LanguageTag";
import { Gap, LongList } from "./LongList";
import { Path } from "./Path";
import { PlaceName, seasonName } from "./PlaceName";
import { rowOf, useLongList } from "./parts";
import { Repair } from "./Repair";
import { whyNotSaved } from "./reasons";
import { Tabs } from "./Tabs";
import { count, plural, when } from "./text";

const leftOf = ({ counts }: Batch) => counts.waiting + counts.working;

/** Milliseconds until the next look, or false when nothing goes on. What is held up can wait for hours. */
function paceOf(batches: readonly Batch[] = []): number | false {
  const active = batches.filter((batch) => leftOf(batch) > 0);
  if (active.length === 0) return false;
  return active.every(({ held_by, counts }) => held_by && counts.working === 0) ? 30_000 : 3_000;
}

export function useForOwner(): number {
  const { data = [] } = useQuery(batchesQuery);
  return data.reduce((sum, { counts }) => sum + counts.for_you, 0);
}

/** What was asked for with one press each, the newest first. */
export function Batches() {
  const { data, error, refetch } = useQuery({
    ...batchesQuery,
    refetchInterval: ({ state }) => paceOf(state.data),
  });
  if (error && !data) return <Failure problem={error} onRetry={refetch} />;
  if (!data) return null;
  return (
    <>
      <h2 className="hidden">Downloads</h2>
      {data.length === 0 ? (
        <Empty title="No missing subtitles were asked for yet.">
          <p>
            Open a movie or a show, or select some in the <Link to="/library">library</Link>, and get all that
            they lack with one press.
          </p>
        </Empty>
      ) : (
        <ul className="batches" aria-label="Downloads">
          {data.map((batch) => (
            <li key={batch.id}>
              <h3>
                <Link to={toBatch(batch.id)}>
                  <Name batch={batch} />
                </Link>
              </h3>
              <State batch={batch} />
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

const Name = ({ batch: { name, season, titles } }: { batch: Batch }) => (
  <>
    {name ? <bdi>{name}</bdi> : plural(titles, "title")}
    {season !== null && `, ${seasonName(season).toLowerCase()}`}
  </>
);

function whyHeld({ held_by, retry_at }: Batch): string | null {
  if (!held_by) return null;
  const at = retry_at && Date.parse(retry_at) > Date.now() ? when(retry_at) : "soon";
  if (held_by === "rate_limit")
    return `OpenSubtitles.com allows no more downloads for now. SubMon goes on by itself ${at}.`;
  if (held_by === "transient")
    return `OpenSubtitles.com did not answer as it should. SubMon tries again ${at}.`;
  return `${whyNotSaved(held_by, null)} The rest waits until then.`;
}

function State({ batch }: { batch: Batch }) {
  const { id, asked_at, counts, held_by } = batch;
  const left = leftOf(batch);
  const held = whyHeld(batch);
  const cancelling = useAction(async () => {
    await noteBatch(await ok(api.POST("/api/v1/batches/{id}/cancel", { params: { path: { id } } })));
    forgetBatches();
  });
  const told = [
    left > 0 && `${count(left)} to go`,
    counts.saved > 0 && `${count(counts.saved)} saved`,
    counts.for_you > 0 && `${count(counts.for_you)} for you to decide`,
    counts.not_saved > 0 && `${count(counts.not_saved)} not saved`,
  ].filter(Boolean);
  return (
    <>
      <p>
        {told.join(", ")}
        <span className="quiet block">Asked for {when(asked_at)}</span>
      </p>
      {held && (
        <div>
          <p>{held}</p>
          <Repair code={held_by} />
        </div>
      )}
      {counts.waiting > 0 && (
        <Button busy={cancelling.busy} waiting="Cancelling…" onClick={() => cancelling.start()}>
          Cancel <span className="hidden">what is left</span>
        </Button>
      )}
      {cancelling.problem && <Failure problem={cancelling.problem} />}
    </>
  );
}

const SHOWN: Record<BatchShow, string> = {
  all: "All",
  for_you: "For you",
  saved: "Saved",
  not_saved: "Not saved",
};
export const isShow = (show: string): show is BatchShow => Object.hasOwn(SHOWN, show);

export function OneBatch({ id, show }: { id: number; show: BatchShow }) {
  const names = useLanguageNames();
  const {
    data: batch,
    error,
    refetch,
  } = useQuery({
    ...batchQuery(id),
    refetchInterval: ({ state }) => paceOf(state.data && [state.data]),
  });
  const list = useLongList(batchItemsQuery(id, show), {
    size: 60,
    refetchInterval: paceOf(batch && [batch]),
    stopIn: (row) => row.querySelector("a"),
  });
  const numbersSeen = batch && JSON.stringify(batch.counts);
  // Also for the last change, after which nothing is asked for by itself.
  useEffect(() => {
    if (numbersSeen) forget({ queryKey: ["batch items"] });
  }, [numbersSeen]);
  const [own, setOwn] = useState<number | null>(null);
  const back = (
    <p className="notice">
      <Link to={DOWNLOADS}>All downloads</Link>
    </p>
  );
  if (error instanceof ApiProblem && error.code === "not_found")
    return (
      <>
        {back}
        <Empty title="These downloads are not known any more." />
      </>
    );
  if (error && !batch) return <Failure problem={error} onRetry={refetch} />;
  if (!batch || !names) return null;
  const { counts } = batch;
  const { data } = list;
  const numbers = { ...counts, all: sumOf(counts) };
  return (
    <>
      {back}
      <div className="batch">
        <h2>
          <Name batch={batch} />
        </h2>
        <State batch={batch} />
      </div>
      <Tabs
        label="Subtitles"
        tabs={(Object.keys(SHOWN) as BatchShow[]).map((each) => ({
          to: `${toBatch(id)}${each === "all" ? "" : `&show=${each}`}`,
          text: SHOWN[each],
          count: numbers[each],
          current: each === show,
        }))}
      />
      {list.error && !data && <Failure problem={list.error} onRetry={list.refetch} />}
      {data?.total === 0 && <Empty title={show === "for_you" ? "Nothing waits for you." : "None."} />}
      {data && data.total > 0 && (
        <LongList list={list} total={plural(data.total, "subtitle")}>
          <ul className="batch-items" aria-label="Subtitles" {...list.of<HTMLUListElement>()}>
            <Gap list={data} side="before" />
            {data.items.map((item, index) => (
              <li key={item.id} {...rowOf(item.id, data.skip + index, data.total)}>
                <Item
                  item={item}
                  names={names}
                  isOwn={own !== null && own === item.download?.id}
                  onTouched={() => setOwn(item.download?.id ?? null)}
                />
              </li>
            ))}
            <Gap list={data} side="after" />
          </ul>
        </LongList>
      )}
    </>
  );
}

interface ItemProps {
  item: BatchItem;
  names: Names;
  isOwn: boolean;
  onTouched: () => void;
}

function Item({ item, names, isOwn, onTouched }: ItemProps) {
  const { place, path, language, download } = item;
  return (
    <>
      <h3>
        {place ? <PlaceName place={place} isLink /> : <Path>{path}</Path>}
        <span className="quiet block">
          <bdi>{names.of(language)}</bdi>
        </span>
      </h3>
      {download ? (
        <div>
          <DownloadState
            download={download}
            names={names}
            isOwn={isOwn}
            onTouched={onTouched}
            onChanged={forgetBatches}
          />
          {item.others_tried > 0 && (
            <p className="quiet">
              SubMon also fetched {plural(item.others_tried, "other")}, which fitted no better.
            </p>
          )}
        </div>
      ) : (
        <div>
          <p>{outcomeSaid(item)}</p>
          {item.outcome === "failed" && <Repair code={item.error} />}
        </div>
      )}
    </>
  );
}

/** What speaks against the best that was found. */
const DOUBTS: Record<Doubt, string> = {
  title_only: "What was found has only the title in common, so it may be for something else.",
  machine_translated: "What was found was translated by a machine.",
  forced_only: "What was found covers only the parts in another language.",
  region_not_stated: "What was found does not say which region its language is from.",
  other_region: "What was found is for another region than your profile asks for.",
  other_form:
    "Your profile asks for one with or without descriptions of sounds, and what was found is not surely that.",
};

const isDoubt = (error: BatchItem["error"]): error is Doubt => error !== null && error in DOUBTS;

/** What became of one for which nothing was fetched. */
function outcomeSaid({ outcome, error }: BatchItem): string {
  switch (outcome) {
    case "waiting":
      return error === "folder_away"
        ? "Waits until the folder of this video is available again."
        : "Waits for its turn.";
    case "working":
      return "SubMon is working on it.";
    case "unsure":
      return `Nothing was fetched. ${isDoubt(error) ? DOUBTS[error] : "SubMon is not sure that what it found fits."} Open the title and search there to choose one.`;
    case "nothing_found":
      return error === "none_left"
        ? "OpenSubtitles.com has only those that you did not keep, or that could not be used."
        : "OpenSubtitles.com has none for this video. New ones are added every day.";
    case "settled":
      return "SubMon was not sure of what it found. The video has one by now.";
    case "skipped":
      return error === "under_way"
        ? "Left out, as it was being fetched already."
        : "Left out, as it was no longer missing.";
    case "cancelled":
      return "Cancelled before its turn.";
    default:
      return `Not saved. ${error ? whyNotSaved(error, null) : ""}`;
  }
}
