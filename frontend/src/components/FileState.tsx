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
  const result = useRef<HTMLParagraphElement>(null);
  const reading = useAction(async () => {
    setTold(null);
    const answer = await ok(api.POST("/api/v1/files/{id}/retry", { params: { path: { id: file.id } } }));
    setTold(retried(answer));
    await onAsked();
  });
  const isPending = state === "pending";
  const isOver = told !== null && !reading.busy && !isPending;
  // The button is gone when the video was read, and the focus with it.
  useEffect(() => {
    if (isOver && document.activeElement === document.body) result.current?.focus();
  }, [isOver]);

  if (missing_since)
    return (
      <div className="state">
        <p className="need">This file has been gone since {when(missing_since)}.</p>
        <p>What is shown is what SubMon knew of it.</p>
        {root_health !== "ok" && <FolderProblem health={root_health} />}
      </div>
    );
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
      {isPending && !told && (
        <p>
          {read_before
            ? "This video was changed and is read again as soon as its turn comes."
            : "This video was not read yet. SubMon does it as soon as its turn comes."}
        </p>
      )}
      <p role="status" ref={result} tabIndex={-1}>
        {isOver
          ? state === "ok"
            ? "The video was read."
            : "SubMon tried again. The result is the same."
          : told}
      </p>
      {reading.problem && <Failure problem={reading.problem} />}
      {(state === "failed" || state === "partial" || (isPending && told)) && (
        <Button busy={reading.busy || isPending} waiting="Reading…" onClick={reading.start}>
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
