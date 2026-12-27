import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { api, ok, useAction, type VideoFile } from "../api";
import { Button } from "./Button";
import { Failure } from "./Failure";
import { FOLDER_PROBLEMS, retried } from "./reasons";
import { when } from "./text";

interface Props {
  file: VideoFile;
  /** Loads the title anew, and goes on doing so while the video is read. */
  onAsked: () => Promise<unknown>;
}

/** What is wrong with a video, or is still to be done with it. Nothing when all is well. */
export function FileState({ file, onAsked }: Props) {
  const { state, missing_since, root_health, read_before, message } = file;
  const [told, setTold] = useState<string | null>(null);
  const [isBeingRead, setIsBeingRead] = useState(false);
  const [before, setBefore] = useState({ state, message });
  const result = useRef<HTMLParagraphElement>(null);
  const reading = useAction(async () => {
    setTold(null);
    setIsBeingRead(false);
    setBefore({ state, message });
    const answer = await ok(api.POST("/api/v1/files/{id}/retry", { params: { path: { id: file.id } } }));
    setTold(retried(answer));
    setIsBeingRead(answer.state === "reading");
    await onAsked();
  });
  const isPending = state === "pending";
  const isAway = root_health !== "ok";
  const isOver = told !== null && !reading.busy && !isPending;
  const isSame = state === before.state && message === before.message;
  const isWaiting = isPending && isAway;
  // The button is gone when the video was read or waits for its folder, and the focus with it.
  useEffect(() => {
    if (told && (isOver || isWaiting) && document.activeElement === document.body) result.current?.focus();
  }, [told, isOver, isWaiting]);

  if (missing_since)
    return (
      <div className="state">
        <p className="need">This file has been gone since {when(missing_since)}.</p>
        <p>What is shown is what SubMon knew of it.</p>
        {root_health !== "ok" && <FolderProblem health={root_health} />}
      </div>
    );
  const waits = isAway
    ? "SubMon reads this video once its folder is available."
    : read_before
      ? "This video is read again as soon as its turn comes."
      : "This video was not read yet. SubMon does it as soon as its turn comes.";
  if (root_health === "ok" && state === "ok" && !told) return null;

  return (
    <div className="state">
      {root_health !== "ok" && <FolderProblem health={root_health} />}
      {state === "failed" && <p className="need">This video could not be read.</p>}
      {state === "partial" && (
        <p className="need">Only a part of this video could be read. It may hold more than is shown.</p>
      )}
      {(state === "failed" || state === "partial") && message && (
        <details>
          <summary>What FFprobe says</summary>
          <p className="path">{message}</p>
        </details>
      )}
      {isPending && !told && <p>{waits}</p>}
      <p role="status" ref={result} tabIndex={-1}>
        {isOver
          ? state === "ok"
            ? "The video was read."
            : `SubMon tried again.${isSame ? " The result is the same." : ""}`
          : isWaiting
            ? told && waits
            : told}
      </p>
      {reading.problem && <Failure problem={reading.problem} />}
      {(state === "failed" || state === "partial" || (isPending && told && !isAway)) && (
        <Button
          busy={reading.busy || isPending}
          waiting={isBeingRead ? "Reading…" : "Waiting…"}
          onClick={reading.start}
        >
          Read again
        </Button>
      )}
    </div>
  );
}

function FolderProblem({ health }: { health: keyof typeof FOLDER_PROBLEMS }) {
  return (
    <p className="need">
      {FOLDER_PROBLEMS[health]} What is shown is from the last scan.{" "}
      <Link to="/settings/libraries">Libraries</Link>
    </p>
  );
}
