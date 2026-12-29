import { useQuery } from "@tanstack/react-query";
import { createContext, type ReactNode, useContext, useId, useRef, useState } from "react";
import { Link, useLocation } from "react-router";
import {
  ApiProblem,
  api,
  type ClipItem,
  clipQuery,
  type Download,
  downloadsQuery,
  forgetBatches,
  noteDownload,
  noteTimingCheck,
  ok,
  rootsQuery,
  type SubtitleFile,
  useAction,
  type WatchedLine,
  watchedTextQuery,
} from "../api";
import { Button } from "./Button";
import { Choice } from "./Choice";
import { useModal } from "./Dialog";
import { paceOf } from "./downloads";
import { Failure } from "./Failure";
import { Path } from "./Path";
import { isolated, parted } from "./text";
import { WatchPlayer } from "./WatchPlayer";
import { type Chosen, CLIP_PROBLEMS, hasLine, inSeconds, MOST_MOVED, movedSaid, savingSaid } from "./watch";

export type Subject =
  | { kind: "download"; download: Download }
  | { kind: "beside"; fileId: number; rootId: number; subtitle: Pick<SubtitleFile, "id" | "path"> };

const Watching = createContext<(subject: Subject) => void>(() => {});
/** Opens the window about one subtitle. */
export const useWatch = () => useContext(Watching);

/** Holds the window for all pages, as the row that opened it can leave its list meanwhile. */
export function WatchProvider({ children }: { children: ReactNode }) {
  const { pathname } = useLocation();
  const [open, setOpen] = useState<{ subject: Subject; on: string } | null>(null);
  if (open && open.on !== pathname) setOpen(null);
  return (
    <Watching.Provider value={(subject) => setOpen({ subject, on: pathname })}>
      {children}
      {open && <Watch subject={open.subject} onClose={() => setOpen(null)} />}
    </Watching.Provider>
  );
}

const STEPS = [
  [-10, "1 s earlier"],
  [-1, "Earlier"],
  [1, "Later"],
  [10, "1 s later"],
] as const;
const CHOSEN = [
  ["found", "As it was found"],
  ["corrected", "Corrected"],
] as const;
const CHANGED: Record<string, string> = {
  changed_since: "This file was changed since you opened it. Close this and open it again.",
  video_changed: "The video was changed since you opened this. Close this and open it again.",
};

const isAnswered = (problem: Error | null) =>
  problem instanceof ApiProblem && problem.code === "nothing_asked";
const explained = (problem: ApiProblem) => new Error(CHANGED[problem.code] ?? problem.message);

function Watch({ subject, onClose }: { subject: Subject; onClose: () => void }) {
  const dialog = useModal();
  const heading = useId();
  const isDone = useRef(false);
  const download = subject.kind === "download" ? subject.download : null;
  const beside = subject.kind === "beside" ? subject : null;
  const fileId = download ? download.file_id : (beside?.fileId ?? 0);

  const text = useQuery(
    watchedTextQuery(
      subject.kind === "download"
        ? { download: subject.download.id }
        : { file: subject.fileId, subtitle: subject.subtitle.id },
    ),
  );
  const downloads = useQuery({
    ...downloadsQuery(fileId),
    enabled: download !== null,
    refetchOnMount: "always",
    refetchInterval: ({ state }) => paceOf(state.data),
  });
  const roots = useQuery({ ...rootsQuery, enabled: beside !== null });
  const mayWrite = roots.data?.find(({ id }) => id === beside?.rootId)?.may_write;

  const [picked, setPicked] = useState<Chosen>("corrected");
  const [tenths, setTenths] = useState(0);
  const chosen = text.data?.corrected ? picked : "found";
  const canMove = text.data?.can_move !== false;

  const act = useAction(async (what: "save" | "discard") => {
    const shift = inSeconds(tenths);
    if (subject.kind === "download") {
      const answer = what === "save" && chosen === "corrected" ? ("save_corrected" as const) : what;
      const params = { path: { id: subject.download.id } };
      const body = { answer, shift: what === "save" ? shift : 0 };
      const answered = await ok(api.POST("/api/v1/downloads/{id}/answer", { params, body }));
      leave();
      await noteDownload(answered);
      forgetBatches();
    } else if (text.data) {
      const { sha256, video_version, check_id } = text.data;
      const params = { path: { id: subject.fileId, subtitle_id: subject.subtitle.id } };
      const body = {
        shift,
        sha256,
        video_version: video_version ?? 0,
        check_id: chosen === "corrected" ? check_id : null,
      };
      const moved = await ok(api.POST("/api/v1/files/{id}/subtitles/{subtitle_id}/move", { params, body }));
      leave();
      await noteTimingCheck(moved);
    }
  });

  /** Before the page behind tells what came of it, so that the focus is there by then. */
  function leave() {
    isDone.current = true;
    dialog.current?.close();
  }

  const row = downloads.data?.find(({ id }) => id === download?.id);
  const isOver =
    isAnswered(act.problem) ||
    isAnswered(text.error) ||
    (download !== null && downloads.isFetchedAfterMount && row?.state !== "asking");
  const isChanged = tenths !== 0 || chosen === "corrected";

  return (
    <dialog
      ref={dialog}
      className="watch"
      aria-labelledby={heading}
      onCancel={(event) => {
        if (act.busy) event.preventDefault();
      }}
      onClose={() => {
        // Chromium lets a second Escape close it all the same.
        if (act.busy && !isDone.current) dialog.current?.showModal();
        else onClose();
      }}
    >
      <h2 id={heading}>
        {subject.kind === "download" ? (
          `Watch the ${isolated(subject.download.language_name)} subtitle`
        ) : (
          <>
            Watch <Path>{parted(subject.subtitle.path)[1]}</Path>
          </>
        )}
      </h2>
      <Clips fileId={fileId} lines={text.data?.[chosen] ?? undefined} tenths={tenths} />
      {text.error && !isAnswered(text.error) && <Failure problem={text.error} onRetry={text.refetch} />}
      {text.data?.corrected && (
        <Choice label="Times of the text" value={chosen} options={CHOSEN} onChange={setPicked} />
      )}
      {canMove ? (
        <fieldset className="moving">
          <legend className="hidden">Move the text</legend>
          <div className="steps">
            {STEPS.map(([step, name]) => (
              <button
                key={step}
                type="button"
                onClick={() => setTenths((now) => Math.max(-MOST_MOVED, Math.min(MOST_MOVED, now + step)))}
              >
                {name}
              </button>
            ))}
          </div>
          <div className="moved">
            <span role="status">{tenths === 0 ? "Text as it was timed" : `Text ${movedSaid(tenths)}`}</span>
            <button
              type="button"
              className={tenths === 0 ? "unseen" : undefined}
              onClick={() => setTenths(0)}
            >
              Reset
            </button>
          </div>
        </fieldset>
      ) : (
        <p>SubMon cannot move this text, because of how its times are written.</p>
      )}
      {act.problem && !isAnswered(act.problem) && <Failure problem={explained(act.problem)} />}
      {isOver && <p className="need">This was answered already, here or on another device.</p>}
      {beside && mayWrite === false && (
        <p>
          SubMon may not change files in this library folder yet.{" "}
          <Link to="/settings/libraries">Allow it</Link>
        </p>
      )}
      {beside && !roots.data && roots.error && <Failure problem={roots.error} onRetry={roots.refetch} />}
      <div className="buttons">
        {download && !isOver && (
          <>
            {text.data && (
              <Button busy={act.busy} onClick={() => act.start("save")}>
                {savingSaid(chosen, tenths)}
              </Button>
            )}
            <Button held={act.busy} onClick={() => act.start("discard")}>
              Discard
            </Button>
          </>
        )}
        {beside && text.data && mayWrite && isChanged && (
          <Button busy={act.busy} waiting="One moment…" onClick={() => act.start("save")}>
            Correct the timing
          </Button>
        )}
        <Button held={act.busy} onClick={onClose}>
          Close
        </Button>
      </div>
    </dialog>
  );
}

type Place = ClipItem["place"];
const PLACES: Record<Place, string> = { start: "Start", middle: "Middle", end: "End" };

/** `time` counts the wishes for a place. */
type Wish = { number: number; time: number };
const FIRST: Wish = { number: 0, time: 0 };

interface ClipsProps {
  fileId: number;
  /** Undefined until they were read. */
  lines: readonly WatchedLine[] | undefined;
  tenths: number;
}

function Clips({ fileId, lines, tenths }: ClipsProps) {
  const [wishes, setWishes] = useState<Record<Place, Wish>>({ start: FIRST, middle: FIRST, end: FIRST });
  const [places, setPlaces] = useState<Place[]>([]);
  const [place, setPlace] = useState<Place>("start");
  /** The wishes whose clip could not be played, although it had been made. */
  const [lost, setLost] = useState<Partial<Record<Place, "once" | "again">>>({});

  const of = (each: Place) => clipQuery(fileId, each, wishes[each].number, wishes[each].time);
  const clips = {
    start: useQuery(of("start")),
    middle: useQuery({ ...of("middle"), enabled: places.includes("middle") }),
    end: useQuery({ ...of("end"), enabled: places.includes("end") }),
  };
  const told = clips.start.data?.places;
  if (told && places.length === 0) setPlaces(told);

  const { data: clip, error, refetch } = clips[place];
  const isBroken = lost[place] === "again";
  const ready = clip?.state === "ready" && !isBroken ? clip : undefined;

  function wish(number: number) {
    setWishes((now) => ({ ...now, [place]: { number, time: now[place].time + 1 } }));
  }
  function askAnew(number: number) {
    setLost((now) => ({ ...now, [place]: undefined }));
    wish(number);
  }

  function instead() {
    if (error) return <Failure problem={error} onRetry={refetch} />;
    const why = isBroken
      ? "This clip cannot be played."
      : clip?.state === "failed" && CLIP_PROBLEMS[clip.error ?? "unexpected"];
    if (why) return <Failure problem={new Error(why)} onRetry={() => askAnew(wishes[place].number)} />;
    if (clip?.state === "no_speech")
      return <p role="status">SubMon found no speech here. Try another moment.</p>;
    return (
      <p role="status">
        {clip?.state === "making" ? "Making the clip…" : "Looking for a moment with speech…"}
      </p>
    );
  }

  return (
    <>
      <WatchPlayer
        clip={ready}
        lines={lines ?? []}
        tenths={tenths}
        onLost={() => {
          setLost((now) => ({ ...now, [place]: now[place] ? "again" : "once" }));
          if (!lost[place]) wish(wishes[place].number);
        }}
      >
        {instead()}
      </WatchPlayer>
      <div className="places-of">
        {places.length > 1 && (
          <Choice
            label="Part of the video"
            value={place}
            options={places.map((each) => [each, PLACES[each]] as const)}
            onChange={setPlace}
          />
        )}
        <Button
          held={!clip || clip.is_active || clip.state === "failed"}
          onClick={() => clip && askAnew(clip.number + 1)}
        >
          Another moment
        </Button>
      </div>
      <p className="note" role="status">
        {ready && noteOn(ready, lines, tenths)}
      </p>
    </>
  );
}

function noteOn(
  { start, seconds, has_speech }: ClipItem,
  lines: readonly WatchedLine[] | undefined,
  tenths: number,
): string | null {
  if (has_speech === null) return "SubMon could not listen to this video, so there may be no speech here.";
  if (!has_speech) return "There is hardly any speech here.";
  const from = start ?? 0;
  if (!lines || hasLine(lines, from, from + (seconds ?? 0), tenths)) return null;
  return "There is speech here, but this subtitle has no text for it.";
}
