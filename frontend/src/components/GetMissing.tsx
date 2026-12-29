import { useQueries, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import {
  ApiProblem,
  allowanceQuery,
  api,
  askAgain,
  type Batch,
  forgetBatches,
  type Gaps,
  gapsQuery,
  noteBatch,
  ok,
  type Provider,
  providersQuery,
  type TitleSelection,
  useAction,
} from "../api";
import { Button } from "./Button";
import { Dialog } from "./Dialog";
import { Failure } from "./Failure";
import { useLanguageNames } from "./LanguageTag";
import { allowance, isUsable, siteObstacle } from "./sites";
import { count, plural, when } from "./text";

export const DOWNLOADS = "/activity?tab=downloads";
export const toBatch = (id: number) => `${DOWNLOADS}&batch=${id}`;

interface Props {
  titles: TitleSelection;
  /** What they are, for the question and for the name of the button. */
  of: string;
}

/** A button that gets what is missing, once the owner has seen how much that is. */
export function GetMissing({ titles, of }: Props) {
  const [isAsked, setAsked] = useState(false);
  const [begun, setBegun] = useState<Batch | null>(null);
  return (
    <div className="get">
      <Button onClick={() => setAsked(true)}>
        Get missing subtitles <span className="hidden">of {of}</span>
      </Button>
      <p role="status">{begun && <Begun batch={begun} />}</p>
      {isAsked && (
        <MissingQuestion
          titles={titles}
          of={of}
          onClose={() => setAsked(false)}
          onBegun={(batch) => {
            setAsked(false);
            setBegun(batch);
          }}
        />
      )}
    </div>
  );
}

export const sumOf = (counts: Batch["counts"]) => Object.values(counts).reduce((sum, each) => sum + each, 0);

export const Begun = ({ batch: { id, counts } }: { batch: Batch }) => (
  <>
    SubMon is looking for {plural(sumOf(counts), "missing subtitle")}.{" "}
    <Link to={toBatch(id)}>See how far it is</Link>
  </>
);

interface QuestionProps {
  titles: TitleSelection;
  /** Null for all of these titles. */
  season?: number | null;
  /** The id of one episode, and then without a season. */
  episode?: number | null;
  of: string;
  onClose: () => void;
  onBegun: (batch: Batch) => void;
}

export function MissingQuestion(props: QuestionProps) {
  const { titles, season = null, episode = null, of, onClose, onBegun } = props;
  const about = { titles, season, ...(episode !== null && { episode }) };
  const query = gapsQuery(about);
  const { data: gaps, error, isFetching, refetch } = useQuery(query);
  const sites = useQuery(providersQuery);
  // Not those that have nothing of the kind.
  const suited = sites.data?.filter(
    ({ media }) => !gaps?.media.length || media.some((kind) => gaps.media.includes(kind)),
  );
  const obstacle = siteObstacle(suited);
  const [chosen, setChosen] = useState<ReadonlySet<string> | null>(null);
  const names = useLanguageNames();

  const offered = [...(gaps?.languages ?? [])].sort(
    (one, other) => Number(other.required) - Number(one.required) || other.missing - one.missing,
  );
  const isOn = ({ language, required }: Gaps["languages"][number]) =>
    chosen ? chosen.has(language) : required;
  const wanted = offered.filter(isOn);
  const most = wanted.reduce((sum, { missing }) => sum + missing, 0);

  const starting = useAction(async () => {
    const languages = wanted.map(({ language }) => language);
    let batch: Batch;
    try {
      batch = await ok(api.POST("/api/v1/batches", { body: { ...about, languages, most } }));
    } catch (problem) {
      const isOld =
        problem instanceof ApiProblem && ["more_missing", "nothing_missing"].includes(problem.code);
      if (isOld) await askAgain(query).catch(() => {});
      throw problem;
    }
    await noteBatch(batch);
    forgetBatches();
    onBegun(batch);
  });

  const isReady = gaps !== undefined && names !== undefined && !sites.isPending;
  const canStart = isReady && !obstacle && offered.length > 0;
  return (
    <Dialog
      title={`Get missing subtitles of ${of}?`}
      busy={starting.busy}
      action={
        (!isReady || canStart) && (
          <Button
            primary
            busy={starting.busy}
            waiting="Starting…"
            held={!isReady || isFetching || most === 0}
            onClick={() => starting.start()}
          >
            Get subtitles
          </Button>
        )
      }
      onClose={onClose}
    >
      {starting.problem && <Failure problem={starting.problem} />}
      {error && !gaps && <Failure problem={error} onRetry={refetch} />}
      {!isReady && !error && <p className="quiet">Working it out…</p>}
      {isReady && (
        <div className="impact" aria-busy={isFetching}>
          {offered.length > 0 && (
            <fieldset className="wanted-languages">
              <legend>Languages</legend>
              {offered.map((each) => (
                <label key={each.language}>
                  <input
                    type="checkbox"
                    checked={isOn(each)}
                    onChange={({ target }) => {
                      const next = new Set(wanted.map(({ language }) => language));
                      if (target.checked) next.add(each.language);
                      else next.delete(each.language);
                      setChosen(next);
                    }}
                  />{" "}
                  <bdi>{names.of(each.language)}</bdi>, {count(each.missing)} missing
                  {!each.required && <span className="quiet"> (optional)</span>}
                </label>
              ))}
            </fieldset>
          )}
          {offered.length === 0 && <p>{nothingSaid(gaps)}</p>}
          {canStart && <Uses missing={most} each={gaps.most_each} sites={(suited ?? []).filter(isUsable)} />}
          <LeftOut gaps={gaps} isAll={offered.length === 0} />
          {canStart && (
            <p>
              SubMon saves only those whose language and timing it is sure of. The others are listed in
              Activity, under Downloads, where you decide.
            </p>
          )}
          {obstacle && offered.length + gaps.not_allowed > 0 && (
            <p>
              {obstacle.text} <Link to={obstacle.to}>{obstacle.link}</Link>
            </p>
          )}
        </div>
      )}
    </Dialog>
  );
}

const nothingSaid = ({ not_allowed, under_way }: Gaps) =>
  not_allowed + under_way > 0
    ? "There is nothing that SubMon can get now."
    : "Nothing is missing that SubMon can search for.";

/** What it may use of the allowance, and what happens when that is not enough. */
function Uses({ missing, each, sites }: { missing: number; each: number; sites: Provider[] }) {
  const telling = sites.filter(({ limit }) => limit === "told");
  const answers = useQueries({ queries: telling.map(({ id }) => allowanceQuery(id)) });
  const asked = telling.map(({ name }, index) => ({ name, answer: answers[index] }));
  const known = asked.flatMap(({ name, answer }) =>
    answer?.data && answer.data.left !== null ? [{ ...answer.data, name, left: answer.data.left }] : [],
  );
  const isAsking = answers.some(({ isPending }) => isPending);
  const unknown = asked.filter(({ answer }) => !answer?.isPending && (answer?.data?.left ?? null) === null);
  const silent = sites.filter(({ limit }) => limit === "untold");
  const most = missing * each;
  const isShort = known.length > 0 && most > known.reduce((sum, { left }) => sum + left, 0);
  return (
    <>
      <p>
        {most === 0
          ? "Choose at least one language."
          : `This uses about ${plural(missing, "download")}, and at most ${count(most)}: when a subtitle does not fit, SubMon tries up to ${each}.`}{" "}
        {known.length > 0 && allowance(known)}
        {isAsking && <span className="quiet"> Asking how many you have left…</span>}
        {unknown.map(({ name }) => ` SubMon could not find out how many you have left at ${name}.`)}
        {silent.map(({ name }) => ` ${name} does not say how many are left.`)}
      </p>
      {isShort && !isAsking && <p>{whenUsedUp(known, sites)}</p>}
    </>
  );
}

function whenUsedUp(known: { name: string; resets_at: string | null }[], sites: Provider[]): string {
  if (known.length < sites.length)
    return "When they are used up SubMon goes on with the other sites, and gets the rest by itself once there are new ones.";
  const [next] = known.flatMap(({ resets_at }) => (resets_at === null ? [] : [resets_at])).sort();
  const until =
    next && Date.parse(next) > Date.now()
      ? ` for new ones, ${when(next)},`
      : ` until ${known.length === 1 ? known[0]?.name : "a site"} allows more,`;
  return `When they are used up SubMon waits${until} and goes on by itself.`;
}

function LeftOut({ gaps: { not_allowed, under_way }, isAll }: { gaps: Gaps; isAll: boolean }) {
  const more = isAll ? "" : " more";
  return (
    <>
      {not_allowed > 0 && (
        <p>
          {count(not_allowed)}
          {more} {not_allowed === 1 ? "is" : "are"} missing in library folders where SubMon may not save.{" "}
          <Link to="/settings/libraries">Allow it</Link>
        </p>
      )}
      {under_way > 0 && (
        <p>
          {count(under_way)}
          {more} {under_way === 1 ? "is" : "are"} being fetched already, or{" "}
          {under_way === 1 ? "waits" : "wait"} for your answer. <Link to={DOWNLOADS}>Downloads</Link>
        </p>
      )}
    </>
  );
}
