import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { Link } from "react-router";
import {
  api,
  askAgain,
  type TimingCheck as Check,
  forget,
  forgetCoverage,
  noteTimingCheck,
  ok,
  rootsQuery,
  type SubtitleFile,
  timingChecksQuery,
  useAction,
  type VideoFile,
} from "../api";
import { Button } from "./Button";
import {
  correctionSaid,
  isOff,
  LIKELY_USED,
  likelySaid,
  movedByHand,
  type Timing,
  timingSaid,
  wasMoved,
} from "./downloads";
import { Failure } from "./Failure";
import { Path } from "./Path";
import { CHECK_PROBLEMS } from "./reasons";
import { isolated, parted, when } from "./text";
import { useWatch } from "./Watch";

export const isCheckable = ({ is_text }: SubtitleFile) => is_text;

const NONE: Check[] = [];
const paceOf = (checks: Check[] | undefined) => (checks?.some(({ is_active }) => is_active) ? 1_000 : false);

export type TimingChecks = ReturnType<typeof useTimingChecks>;

/** What is known of the timing of the subtitles beside a video. `onChanged` is called when one was corrected or
 * put back. */
export function useTimingChecks(file: VideoFile, onChanged: () => void) {
  const { data, error, refetch } = useQuery({
    ...timingChecksQuery(file.id),
    refetchInterval: ({ state }) => paceOf(state.data),
  });
  const offers = data?.some(({ can_correct }) => can_correct) ?? false;
  const roots = useQuery({ ...rootsQuery, enabled: offers });

  const latest = useRef(onChanged);
  useEffect(() => {
    latest.current = onChanged;
  });
  const before = useRef<ReadonlyMap<number, Check["state"]> | null>(null);
  useEffect(() => {
    if (!data) return;
    const known = before.current;
    before.current = new Map(data.map(({ id, state }) => [id, state]));
    const isNew = ({ id, state }: Check) =>
      known !== null && known.get(id) !== state && (state === "corrected" || state === "undone");
    if (!data.some(isNew)) return;
    forgetCoverage();
    forget({ queryKey: ["lanes"] });
    latest.current();
  }, [data]);

  return {
    fileId: file.id,
    rootId: file.root_id,
    checks: data ?? NONE,
    isKnown: data !== undefined,
    unread: error && { problem: error, retry: () => refetch() },
    mayWrite: roots.data?.find(({ id }) => id === file.root_id)?.may_write,
    rootsUnread: roots.data ? null : roots.error && { problem: roots.error, retry: () => roots.refetch() },
    unlisted: unlistedOf(data ?? NONE, file),
  };
}

const wasCutOff = ({ error }: Check) => error === "unfinished_changes";

/** What still matters when its subtitle is not there: where the original is, and what can be undone. */
const outlasts = (check: Check) =>
  check.state === "correcting" || check.state === "corrected" || wasCutOff(check);

/** The subtitles that are not listed at the video although something of them still matters. */
function unlistedOf(checks: Check[], { subtitles }: VideoFile): Checked[] {
  const listed = new Set(subtitles.filter(isCheckable).map(({ id }) => id));
  const others = checks.filter((check) => !listed.has(check.subtitle_id) && outlasts(check));
  return [...new Map(others.map(({ subtitle_id: id, path }) => [id, { id, path }])).values()];
}

/** Once for a video. */
export function UnlistedChecks({ timing }: { timing: TimingChecks }) {
  if (timing.unlisted.length === 0) return null;
  return (
    <ul className="checked-files">
      {timing.unlisted.map((subtitle) => (
        <li key={subtitle.id}>
          <Path>{parted(subtitle.path)[1]}</Path>
          <TimingCheck timing={timing} subtitle={subtitle} isUnlisted />
        </li>
      ))}
    </ul>
  );
}

/** Once for a video. */
export function ChecksUnread({ timing: { unread } }: { timing: TimingChecks }) {
  if (!unread) return null;
  const text = `SubMon could not tell what it knows of the timing of the subtitles beside this video. ${unread.problem.message}`;
  return <Failure problem={new Error(text)} onRetry={unread.retry} />;
}

type Checked = Pick<SubtitleFile, "id" | "path"> & Partial<Pick<SubtitleFile, "older_than_video">>;

interface Props {
  timing: TimingChecks;
  subtitle: Checked;
  isUnlisted?: boolean;
}

/** For one subtitle file: the button, what a check found, and its correction. */
export function TimingCheck({ timing, subtitle, isUnlisted = false }: Props) {
  const { fileId, rootId, checks, isKnown, mayWrite, rootsUnread } = timing;
  const watch = useWatch();
  const its = checks.filter((check) => check.subtitle_id === subtitle.id && (!isUnlisted || outlasts(check)));
  const [last] = its;
  // A check after a correction does not take its undo away.
  const correction = its.slice(1).find(({ state }) => state === "corrected");
  const cutOff = last && !wasCutOff(last) && its.find(wasCutOff);
  const name = isolated(parted(subtitle.path)[1]);

  const said = useRef<HTMLParagraphElement>(null);
  const isOwn = useRef(false);
  const act = useAction(async (send: () => Sending) => {
    isOwn.current = true;
    try {
      await noteTimingCheck(await ok(send()));
    } catch (error) {
      // It can have gone on meanwhile, here or from another device, also when no answer came.
      await askAgain(timingChecksQuery(fileId)).catch(() => {});
      throw error;
    }
  });
  const state = last && `${last.id} ${last.state} ${last.is_active}`;
  // The button that was pressed goes with the state before.
  // biome-ignore lint/correctness/useExhaustiveDependencies: It is about another state.
  useEffect(() => {
    if (isOwn.current && document.activeElement === document.body) said.current?.focus();
  }, [state]);

  if (!isKnown) return null;
  const mayCancel = last?.state === "waiting" || last?.state === "checking";
  return (
    <div className="timing">
      {subtitle.older_than_video && !last?.is_active && last?.state !== "done" && (
        <p className="need">
          The video was replaced after this subtitle came, so the timing may no longer fit.
        </p>
      )}
      {last && last.state !== "cancelled" && (
        <p role="status" ref={said} tabIndex={-1}>
          <Said check={last} />
        </p>
      )}
      {last?.can_correct && <Offer check={last} mayWrite={mayWrite} unread={rootsUnread} />}
      {act.problem && <Failure problem={act.problem} />}
      <div className="buttons">
        {last?.can_correct && mayWrite && (
          <Button
            busy={act.busy}
            waiting="One moment…"
            onClick={() => act.start(() => CHANGES.correct(last.id))}
          >
            {last.timing?.suggestion ? "Use this correction" : "Correct it"}{" "}
            <span className="hidden">in {name}</span>
          </Button>
        )}
        {last?.can_undo && <Undo check={last} act={act} name={name} />}
        {mayCancel && (
          <Button held={act.busy} onClick={() => act.start(() => CHANGES.cancel(last.id))}>
            Cancel <span className="hidden">the check of {name}</span>
          </Button>
        )}
        {!last?.is_active && !isUnlisted && (
          <Button held={act.busy} onClick={() => act.start(() => ask(fileId, subtitle.id))}>
            Check timing <span className="hidden">of {name}</span>
          </Button>
        )}
        {!last?.is_active && !isUnlisted && (
          <Button
            held={act.busy}
            onClick={() => {
              isOwn.current = true;
              watch({ kind: "beside", fileId, rootId, subtitle });
            }}
          >
            Watch <span className="hidden">{name}</span>
          </Button>
        )}
      </div>
      {cutOff && (
        <p>
          <Said check={cutOff} />
        </p>
      )}
      {correction && (
        <>
          <p>
            <Said check={correction} />
          </p>
          {correction.can_undo && <Undo check={correction} act={act} name={name} />}
        </>
      )}
    </div>
  );
}

const ask = (id: number, subtitle_id: number) =>
  api.POST("/api/v1/files/{id}/timing-checks", { params: { path: { id } }, body: { subtitle_id } });
const about = (id: number) => ({ params: { path: { id } } });
const CHANGES = {
  cancel: (id: number) => api.POST("/api/v1/timing-checks/{id}/cancel", about(id)),
  correct: (id: number) => api.POST("/api/v1/timing-checks/{id}/correct", about(id)),
  undo: (id: number) => api.POST("/api/v1/timing-checks/{id}/undo", about(id)),
};

type Sending = ReturnType<typeof ask>;

interface UndoProps {
  check: Check;
  act: { busy: boolean; start: (send: () => Sending) => void };
  name: string;
}

const Undo = ({ check, act, name }: UndoProps) => (
  <Button held={act.busy} onClick={() => act.start(() => CHANGES.undo(check.id))}>
    Undo the correction <span className="hidden">of {name}</span>
  </Button>
);

function Said({ check: { state, timing, error, ended_at, is_active } }: { check: Check }) {
  switch (state) {
    case "waiting":
      return "The timing is checked as soon as its turn comes.";
    case "checking":
      return "Checking the timing. This can read the whole video, which takes minutes for a large one on a slow disk.";
    case "correcting":
      return "Correcting the times. If the folder does not answer now, SubMon goes on by itself once it does.";
    case "corrected":
      if (is_active)
        return "Putting the original back. If the folder does not answer now, SubMon goes on by itself once it does.";
      return `Corrected${ended_at ? ` ${when(ended_at)}` : ""}${timing ? correctedBy(timing) : "."} The original is kept.`;
    case "undone":
      return `Undone${ended_at ? ` ${when(ended_at)}` : ""}. The original subtitle is back.`;
    case "failed":
      return error ? CHECK_PROBLEMS[error] : "The timing could not be checked.";
    default:
      if (!timing) return null;
      return timing.verdict === "corrected" ? isOff(timing) : timingSaid(timing);
  }
}

/** What a check knew of it, and what the owner did by hand. */
function correctedBy({ suggestion, moved, ...timing }: Timing): string {
  const byHand = movedByHand(moved);
  if (byHand && !suggestion && timing.verdict !== "corrected") return `. ${byHand}`;
  const likely = suggestion && moved == null ? ` ${LIKELY_USED}` : "";
  return `: the text was ${wasMoved(suggestion ?? timing)}.${likely}${byHand && ` ${byHand}`}`;
}

interface OfferProps {
  check: Check;
  mayWrite: boolean | undefined;
  unread: TimingChecks["rootsUnread"];
}

/** What a correction would do, and what it does not touch. */
function Offer({ check: { timing }, mayWrite, unread }: OfferProps) {
  if (!timing) return null;
  const { suggestion } = timing;
  return (
    <>
      <p>
        {suggestion
          ? `${likelySaid(suggestion)} Watch shows whether the text comes at the right moment.`
          : correctionSaid(timing)}{" "}
        The text stays as it is. SubMon keeps the original, so you can undo it.
      </p>
      {mayWrite === false && (
        <p>
          SubMon may not change files in this library folder yet.{" "}
          <Link to="/settings/libraries">Allow it</Link>
        </p>
      )}
      {unread && (
        <Failure
          problem={
            new Error(
              `SubMon could not tell whether it may change files in this library folder. ${unread.problem.message}`,
            )
          }
          onRetry={unread.retry}
        />
      )}
    </>
  );
}
