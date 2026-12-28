import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { Link } from "react-router";
import {
  ApiProblem,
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
import { isOff, moves, timingSaid, wasMoved } from "./downloads";
import { Failure } from "./Failure";
import { CHECK_PROBLEMS } from "./reasons";
import { isolated, parted, when } from "./text";

export const isCheckable = ({ is_text }: SubtitleFile) => is_text;

const NONE: Check[] = [];
const paceOf = (checks: Check[] | undefined) => (checks?.some(({ is_active }) => is_active) ? 1_000 : false);

export type TimingChecks = ReturnType<typeof useTimingChecks>;

/** What is known of the timing of the subtitles beside a video. `onChanged` is called when one was corrected or
 * put back. */
export function useTimingChecks(file: VideoFile, onChanged: () => void) {
  const enabled = file.subtitles.some(isCheckable);
  const { data, error, refetch } = useQuery({
    ...timingChecksQuery(file.id),
    enabled,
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
      known?.has(id) && known.get(id) !== state && (state === "corrected" || state === "undone");
    if (!data.some(isNew)) return;
    forgetCoverage();
    forget({ queryKey: ["lanes"] });
    latest.current();
  }, [data]);

  return {
    fileId: file.id,
    checks: data ?? NONE,
    isKnown: data !== undefined,
    unread: error && { problem: error, retry: () => refetch() },
    mayWrite: roots.data?.find(({ id }) => id === file.root_id)?.may_write,
  };
}

/** Once for a video. */
export function ChecksUnread({ timing: { unread } }: { timing: TimingChecks }) {
  if (!unread) return null;
  const text = `SubMon could not tell what it knows of the timing of these subtitles. ${unread.problem.message}`;
  return <Failure problem={new Error(text)} onRetry={unread.retry} />;
}

interface Props {
  timing: TimingChecks;
  subtitle: SubtitleFile;
}

/** For one subtitle file: the button, what a check found, and its correction. */
export function TimingCheck({ timing, subtitle }: Props) {
  const { fileId, checks, isKnown, mayWrite } = timing;
  const its = checks.filter(({ subtitle_id }) => subtitle_id === subtitle.id);
  const [last] = its;
  // A check after a correction does not take its undo away.
  const correction = its.slice(1).find(({ state }) => state === "corrected");
  const name = isolated(parted(subtitle.path)[1]);

  const said = useRef<HTMLParagraphElement>(null);
  const isOwn = useRef(false);
  const act = useAction(async (send: () => Sending) => {
    isOwn.current = true;
    try {
      await noteTimingCheck(await ok(send()));
    } catch (error) {
      // It can have gone on meanwhile, here or from another device.
      if (error instanceof ApiProblem && GONE_ON.includes(error.code))
        await askAgain(timingChecksQuery(fileId)).catch(() => {});
      throw error;
    }
  });
  const state = last && `${last.id} ${last.state}`;
  // The button that was pressed goes with the state before.
  // biome-ignore lint/correctness/useExhaustiveDependencies: It is about another state.
  useEffect(() => {
    if (isOwn.current && document.activeElement === document.body) said.current?.focus();
  }, [state]);

  if (!isKnown) return null;
  const mayCancel = last?.state === "waiting" || last?.state === "checking";
  return (
    <div className="timing">
      {last && last.state !== "cancelled" && (
        <p role="status" ref={said} tabIndex={-1}>
          <Said check={last} />
        </p>
      )}
      {last?.can_correct && <Offer check={last} mayWrite={mayWrite} />}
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
        {!last?.is_active && (
          <Button held={act.busy} onClick={() => act.start(() => ask(fileId, subtitle.id))}>
            Check timing <span className="hidden">of {name}</span>
          </Button>
        )}
      </div>
      {correction && (
        <>
          <p>
            <Said check={correction} />
          </p>
          <Undo check={correction} act={act} name={name} />
        </>
      )}
    </div>
  );
}

const GONE_ON = ["nothing_to_correct", "nothing_to_undo", "in_progress", "changed_since", "not_found"];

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

function Said({ check: { state, timing, error, ended_at } }: { check: Check }) {
  switch (state) {
    case "waiting":
      return "The timing is checked as soon as its turn comes.";
    case "checking":
      return "Checking the timing. This can read the whole video, which takes minutes for a large one on a slow disk.";
    case "correcting":
      return "Correcting the times. If the folder does not answer now, SubMon goes on by itself once it does.";
    case "corrected":
      return `Corrected${ended_at ? ` ${when(ended_at)}` : ""}: the text was ${wasMoved(
        timing?.suggestion ?? timing ?? { offset: null, scale: null },
      )}. The original is kept.`;
    case "undone":
      return `Undone${ended_at ? ` ${when(ended_at)}` : ""}. The original subtitle is back.`;
    case "failed":
      return error ? CHECK_PROBLEMS[error] : "The timing could not be checked.";
    default:
      if (!timing) return null;
      return timing.verdict === "corrected" ? isOff(timing) : timingSaid(timing);
  }
}

/** What a correction would do, and what it does not touch. */
function Offer({ check: { timing }, mayWrite }: { check: Check; mayWrite: boolean | undefined }) {
  if (!timing) return null;
  const { suggestion } = timing;
  return (
    <>
      <p>
        {suggestion
          ? `There is a correction that is likely, but not certain: it ${moves(suggestion)}. Even then some lines may
            stay wrong, so play a part of the video afterwards.`
          : `A correction ${moves(timing)}.`}{" "}
        Only the times change. SubMon keeps the original, so you can undo it.
      </p>
      {mayWrite === false && (
        <p>
          SubMon may not change files in this library folder yet.{" "}
          <Link to="/settings/libraries">Allow it</Link>
        </p>
      )}
    </>
  );
}
