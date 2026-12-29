import { useEffect, useRef } from "react";
import {
  ApiProblem,
  api,
  askAgain,
  type Download,
  downloadsQuery,
  noteDownload,
  ok,
  useAction,
} from "../api";
import { Button } from "./Button";
import { isRarelyKnown, languageSaid, likelySaid, RARELY_KNOWN, timingSaid } from "./downloads";
import { Failure } from "./Failure";
import type { Names } from "./LanguageTag";
import { Path } from "./Path";
import { Repair } from "./Repair";
import { whyNotSaved } from "./reasons";
import { isolated, parted, when } from "./text";
import { useWatch } from "./Watch";

type Answer = "save" | "save_corrected" | "discard";

interface Props {
  download: Download;
  names: Names;
  /** The owner has just asked for it, so that the focus goes along with it. */
  isOwn: boolean;
  onTouched: () => void;
  /** After an answer or Undo, also one that came from elsewhere. */
  onChanged?: () => void;
}

/** Where a download is, what it asks, and how it ended. */
export function DownloadState({ download, names, isOwn, onTouched, onChanged }: Props) {
  const { id, file_id, site, state, release, language } = download;
  const said = useRef<HTMLParagraphElement>(null);
  const change = useAction(async (what: Answer | "undo") => {
    onTouched();
    const params = { path: { id } };
    try {
      await noteDownload(
        await ok(
          what === "undo"
            ? api.POST("/api/v1/downloads/{id}/undo", { params })
            : api.POST("/api/v1/downloads/{id}/answer", { params, body: { answer: what } }),
        ),
      );
      onChanged?.();
    } catch (error) {
      // It can have gone on meanwhile, here or from another device.
      if (error instanceof ApiProblem && error.code.startsWith("nothing_")) {
        onChanged?.();
        await askAgain(downloadsQuery(file_id));
      }
      throw error;
    }
  });
  // The button that was pressed goes with the state before.
  // biome-ignore lint/correctness/useExhaustiveDependencies: It is about another state.
  useEffect(() => {
    if (isOwn && document.activeElement === document.body) said.current?.focus();
  }, [state, isOwn]);

  const all = (
    <div className="download">
      <p role="status" ref={said} tabIndex={-1}>
        <Said download={download} />
      </p>
      {state === "asking" && (
        <Question download={download} names={names} change={change} onTouched={onTouched} />
      )}
      {state === "saved" && (
        <>
          {download.timing && <p>{timingSaid(download.timing)}</p>}
          {languageSaid(download, names.of) && <p>{languageSaid(download, names.of)}</p>}
          {isRarelyKnown(language) && <p>{RARELY_KNOWN}</p>}
          {download.replaced && (
            <p>It took the place of one whose timing could not be confirmed. Undo puts that one back.</p>
          )}
        </>
      )}
      {(state === "refused" || state === "failed") && <Repair code={download.error} />}
      {download.error !== "discarded" && (
        <p className="quiet">
          From {site}
          {release && (
            <>
              : <bdi>{release}</bdi>
            </>
          )}
          {download.same_file && ", made for this file"}
          {download.machine_translated && ", machine translated"}
        </p>
      )}
      {change.problem && <Failure problem={change.problem} />}
      {download.can_discard && state !== "asking" && (
        <Button busy={change.busy} waiting="One moment…" onClick={() => change.start("discard")}>
          Discard
        </Button>
      )}
      {download.can_undo && (
        <Button busy={change.busy} waiting="Removing…" onClick={() => change.start("undo")}>
          Undo
        </Button>
      )}
    </div>
  );
  if (!isOldNews(download)) return all;
  return (
    <details className="old-news">
      <summary>Saved by SubMon {download.ended_at && when(download.ended_at)}. Details</summary>
      {all}
    </details>
  );
}

const A_DAY = 24 * 60 * 60 * 1000;
const isOldNews = ({ state, ended_at }: Download) =>
  state === "saved" && ended_at !== null && Date.now() - Date.parse(ended_at) > A_DAY;

function Said({ download }: { download: Download }) {
  const { site, state, error, retry_at, ended_at, path } = download;
  const name = isolated(download.language_name);
  if (download.is_active && error === "folder_away")
    return `The folder of this video is not available now. SubMon keeps the ${name} subtitle for a day and goes on
      by itself once the disk or share is back.`;
  switch (state) {
    case "waiting":
      return retry_at
        ? `${site} allows no more downloads for now. This one goes on by itself ${when(retry_at)}.`
        : `The ${name} subtitle is fetched as soon as its turn comes.`;
    case "fetching":
      return `Fetching the ${name} subtitle…`;
    case "checking":
      return "Checking it. If that includes the timing, a long film can take some minutes.";
    case "asking":
      return `The ${name} subtitle is here, but not saved yet.`;
    case "saving":
      return "Saving it beside the video…";
    case "saved":
      return (
        <>
          Saved {ended_at && `${when(ended_at)} `}as {path && <Path>{parted(path)[1]}</Path>}
        </>
      );
    case "undone":
      return (
        <>
          Undone. {path && <Path>{parted(path)[1]}</Path>}{" "}
          {download.replaced ? "is again as it was." : "was removed."}
        </>
      );
    default:
      return `No ${name} subtitle was saved. ${error ? whyNotSaved(error, retry_at, site) : ""}`;
  }
}

interface QuestionProps {
  download: Download;
  names: Names;
  change: { busy: boolean; start: (answer: Answer) => void };
  onTouched: () => void;
}

type Choices = readonly (readonly [Answer, string])[];
const CHOICES: Choices = [
  ["save", "Save it anyway"],
  ["discard", "Discard"],
];
const WITH_CORRECTION: Choices = [
  ["save_corrected", "Save with this correction"],
  ["save", "Save it as it is"],
  ["discard", "Discard"],
];

function Question({ download, names, change, onTouched }: QuestionProps) {
  const watch = useWatch();
  const { question, timing } = download;
  const isUnsure = timing?.verdict === "unconfirmed";
  const suggestion = timing?.suggestion;
  return (
    <>
      {question !== "timing_unconfirmed" && <p className="need">{languageSaid(download, names.of)}</p>}
      {timing && (question === "timing_unconfirmed" || isUnsure) && (
        <p className={question === "timing_unconfirmed" ? "need" : undefined}>{timingSaid(timing)}</p>
      )}
      {suggestion && <p>{likelySaid(suggestion)}</p>}
      <p>
        {isUnsure && "Watch shows whether the text comes at the right moment. "}If you save it, you can undo
        it.
      </p>
      <div className="buttons">
        <Button
          held={change.busy}
          onClick={() => {
            onTouched();
            watch({ kind: "download", download });
          }}
        >
          Watch
        </Button>
        {(suggestion ? WITH_CORRECTION : CHOICES).map(([answer, text]) => (
          <Button key={answer} held={change.busy} onClick={() => change.start(answer)}>
            {text}
          </Button>
        ))}
      </div>
    </>
  );
}
