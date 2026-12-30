import { useQuery } from "@tanstack/react-query";
import { useEffect, useId, useState } from "react";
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
import { count, plural, roughly, when } from "./text";

const leftOf = ({ counts, goes_on, left }: Batch) =>
  (goes_on ? (left ?? counts.waiting) : 0) + counts.working;
/** Of one that SubMon fills by itself: what no subtitle was found for so far. */
const notFoundOf = ({ counts, goes_on }: Batch) => counts.later + (goes_on ? 0 : counts.waiting);

const SELDOM = 30_000;
const NOW_AND_THEN = 10_000;

/** Milliseconds until the next look, or false when nothing goes on. What is held up can wait for hours. */
export function paceOf(batches: readonly Batch[] = []): number | false {
  const active = batches.filter((batch) => leftOf(batch) > 0);
  // One that SubMon fills by itself can go on at any time.
  if (active.length === 0) return batches.some(({ root_id, goes_on }) => root_id && goes_on) && SELDOM;
  if (active.every(({ held_by, counts }) => held_by && counts.working === 0)) return SELDOM;
  // These can take weeks.
  return active.every(({ is_older }) => is_older) ? NOW_AND_THEN : 3_000;
}

/** Without those about older videos: hundreds of these would hide that something new waits. */
export function useForOwner(): number {
  const { data = [] } = useQuery(batchesQuery);
  return data.reduce((sum, { counts, is_older }) => sum + (is_older ? 0 : counts.for_you), 0);
}

/** What SubMon gets by itself, then what was asked for with one press each, the newest first. */
export function Batches() {
  const { data, error, refetch } = useQuery({
    ...batchesQuery,
    // SubMon can begin one by itself.
    refetchInterval: ({ state }) => paceOf(state.data) || SELDOM,
  });
  if (error && !data) return <Failure problem={error} onRetry={refetch} />;
  if (!data) return null;
  return (
    <>
      <h2 className="hidden">Downloads</h2>
      {data.length === 0 ? (
        <Empty title="No missing subtitles were asked for yet.">
          <p>
            Open a movie or a show, or select some in the library, and get all that they lack with one press.
            For new videos SubMon can do it by itself, when you allow that under{" "}
            <Link to="/settings/libraries">Libraries</Link>.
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
              <LastSaved batch={batch} />
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

const Name = ({ batch: { root_id, is_older, name, season, titles } }: { batch: Batch }) => (
  <>
    {root_id !== null && (is_older ? "Older videos in " : "New videos in ")}
    {name ? <bdi>{name}</bdi> : plural(titles, "title")}
    {season !== null && `, ${seasonName(season).toLowerCase()}`}
  </>
);

function LastSaved({ batch: { last_saved } }: { batch: Batch }) {
  const id = useId();
  if (last_saved.length === 0) return null;
  return (
    <div>
      <p className="quiet" id={id}>
        Last saved
      </p>
      <ul className="places-named" aria-labelledby={id}>
        {last_saved.map((place) => (
          <li key={`${place.title_id} ${place.episode_id}`}>
            <PlaceName place={place} isLink />
          </li>
        ))}
      </ul>
    </div>
  );
}

function whyHeld({ held_by, retry_at, is_older }: Batch): string | null {
  if (!held_by) return null;
  const at = retry_at && Date.parse(retry_at) > Date.now() ? when(retry_at) : "soon";
  if (held_by === "rate_limit")
    return `All subtitle sites allow no more downloads for now. SubMon goes on by itself ${at}.`;
  if (held_by === "transient") return `The subtitle sites did not answer properly. SubMon tries again ${at}.`;
  if (held_by === "reserve")
    return `What is left for today is kept for ${is_older ? "new videos and for you" : "you"}. SubMon goes on by itself ${at}.`;
  return `${whyNotSaved(held_by, null)} The rest waits until then.`;
}

function State({ batch }: { batch: Batch }) {
  const { id, root_id, goes_on, asked_at, counts, held_by, is_older, days_left } = batch;
  const left = leftOf(batch);
  const notFound = notFoundOf(batch);
  const held = goes_on ? whyHeld(batch) : null;
  const cancelling = useAction(async () => {
    await noteBatch(await ok(api.POST("/api/v1/batches/{id}/cancel", { params: { path: { id } } })));
    forgetBatches();
  });
  const told = [
    left > 0 && `${count(left)} to go`,
    counts.saved > 0 && `${count(counts.saved)} saved`,
    counts.for_you > 0 && `${count(counts.for_you)} for you to decide`,
    notFound > 0 && `${count(notFound)} not found${goes_on ? " yet" : ""}`,
    counts.not_saved > 0 && `${count(counts.not_saved)} not saved`,
  ].filter(Boolean);
  return (
    <>
      <p>
        {told.join(", ")}
        {days_left !== null && <span className="block">It takes {roughly(days_left)} more.</span>}
        {is_older && goes_on && batch.left === null && (
          <span className="block">SubMon goes on when the folder is available again.</span>
        )}
        {batch.left === 0 && left === 0 && <span className="block">SubMon has looked for all of them.</span>}
        <span className="quiet block">
          {root_id === null ? (
            `Asked for ${when(asked_at)}`
          ) : (
            <>
              {goes_on
                ? "SubMon gets these by itself, as set under "
                : "SubMon looks for no more, as set under "}
              <Link to="/settings/libraries">Libraries</Link>.
            </>
          )}
        </span>
      </p>
      {held && (
        <div>
          <p>{held}</p>
          <Repair code={held_by} />
        </div>
      )}
      {root_id === null && counts.waiting > 0 && (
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
  later: "Not found yet",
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
  const hasPart = (part: BatchShow) => part !== "later" || batch.root_id !== null;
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
        tabs={(Object.keys(SHOWN) as BatchShow[]).filter(hasPart).map((each) => ({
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
          {item.next_try && <p>SubMon goes on looking for a better one. {triesAgain(item.next_try)}</p>}
        </div>
      ) : (
        <div>
          <p>{outcomeSaid(item)}</p>
          {item.next_try && item.outcome === "later" && <p>{triesAgain(item.next_try)}</p>}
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

const triesAgain = (next: string) => `Tries again ${Date.parse(next) > Date.now() ? when(next) : "soon"}.`;

/** Why SubMon has none so far. It goes on by itself, so that the owner is told to do nothing they need not. */
function whyNotYet(error: BatchItem["error"]): string {
  if (isDoubt(error)) return DOUBTS[error];
  switch (error) {
    case null:
      return "The subtitle sites have none for this video yet.";
    case "none_left":
      return "Nothing that the subtitle sites have surely fits.";
    case "under_way":
      return "Another download is about the same subtitle.";
    case "folder_away":
      return AWAY;
    case "video_changed":
      return "The video was changed, so SubMon looks at it again first.";
    case "transient":
    case "permanent":
      return "Not every subtitle site answered properly.";
    case "rate_limit":
      return "A subtitle site that it needs allows no more downloads for now.";
    default:
      return whyNotSaved(error, null);
  }
}

const AWAY = "Waits until the folder of this video is available again.";

/** What became of one for which nothing was fetched. */
function outcomeSaid({ outcome, error }: BatchItem): string {
  switch (outcome) {
    case "waiting":
      if (error === "folder_away") return AWAY;
      if (error === "rate_limit") return "Waits for a subtitle site that allows no more downloads for now.";
      if (error === "transient") return "Waits for a subtitle site that did not answer properly.";
      return "Waits for its turn.";
    case "later":
      return whyNotYet(error);
    case "working":
      return "SubMon is working on it.";
    case "unsure":
      return `Nothing was fetched. ${isDoubt(error) ? DOUBTS[error] : "SubMon is not sure that what it found fits."} Open the title and search there to choose one.`;
    case "nothing_found":
      return error === "none_left"
        ? "The subtitle sites have only those that you did not keep, or that could not be used."
        : "The subtitle sites have none for this video. New ones are added every day.";
    case "settled":
      return "SubMon was not sure of what it found. The video has one by now.";
    case "skipped":
      if (error === "video_changed") return "Left out, as the video was replaced. It counts as new now.";
      return error === "under_way"
        ? "Left out, as it was being fetched already."
        : "Left out, as it was no longer missing.";
    case "cancelled":
      return "Cancelled before its turn.";
    default:
      return `Not saved. ${error ? whyNotSaved(error, null) : ""}`;
  }
}
