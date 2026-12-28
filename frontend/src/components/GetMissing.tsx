import { useQuery } from "@tanstack/react-query";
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
  providerQuery,
  type TitleSelection,
  useAction,
} from "../api";
import { Button } from "./Button";
import { Dialog } from "./Dialog";
import { Failure } from "./Failure";
import { accountObstacle } from "./FindSubtitle";
import { allowance } from "./Found";
import { useLanguageNames } from "./LanguageTag";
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
  of: string;
  onClose: () => void;
  onBegun: (batch: Batch) => void;
}

export function MissingQuestion({ titles, season = null, of, onClose, onBegun }: QuestionProps) {
  const query = gapsQuery({ titles, season });
  const { data: gaps, error, isFetching, refetch } = useQuery(query);
  const provider = useQuery(providerQuery);
  const obstacle = accountObstacle(provider.data);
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
      batch = await ok(api.POST("/api/v1/batches", { body: { titles, season, languages, most } }));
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

  const isReady = gaps !== undefined && names !== undefined && !provider.isPending;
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
          {canStart && <Uses missing={most} each={gaps.most_each} />}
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
function Uses({ missing, each }: { missing: number; each: number }) {
  const { data, error } = useQuery(allowanceQuery);
  const left = data?.left ?? null;
  const most = missing * each;
  return (
    <>
      <p>
        {most === 0
          ? "Choose at least one language."
          : `This uses about ${plural(missing, "download")}, and at most ${count(most)}: when a subtitle does not fit, SubMon tries up to ${each}.`}{" "}
        {left !== null && data && allowance(left, data.limit)}
        {!data && !error && <span className="quiet">Asking how many you have left…</span>}
        {(error || (data && left === null)) && "SubMon could not find out how many you have left."}
      </p>
      {left !== null && most > left && (
        <p>
          When they are used up SubMon waits
          {data?.resets_at && Date.parse(data.resets_at) > Date.now()
            ? ` for new ones, ${when(data.resets_at)},`
            : " until OpenSubtitles.com allows more,"}{" "}
          and goes on by itself.
        </p>
      )}
    </>
  );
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
