import { isChanging, type Overview, type Progress, type Root } from "../api";
import { plural } from "./text";

interface IncompleteProps {
  roots: Root[];
  progress: Progress | undefined;
  leftOut: Overview["left_out"];
}

/** What the numbers do not contain yet. */
export function Incomplete({ roots, progress, leftOut }: IncompleteProps) {
  const { unavailable, unidentified, unassigned } = leftOut;
  const isFirst = roots.some((root) => !root.last_complete_scan && root.health === "ok");
  const parts = [
    unavailable > 0 && `${plural(unavailable, "video")} in a folder that is not available`,
    unidentified > 0 && `${plural(unidentified, "video")} that the media server has not named`,
    unassigned > 0 && `${plural(unassigned, "video")} without a profile`,
  ].filter(Boolean);
  const isMoving = progress !== undefined && (isChanging(progress) || progress.probes + progress.checks > 0);
  return (
    <>
      {isFirst ? (
        <p className="notice">
          <b>These numbers are not complete yet.</b> SubMon is still looking through your library for the
          first time.
        </p>
      ) : (
        isMoving && (
          <p className="notice">
            {progress.paused
              ? "Some files are not read yet, so these numbers can still change."
              : "SubMon is still reading, so these numbers can still change."}
          </p>
        )
      )}
      {parts.length > 0 && <p className="notice">Not counted: {parts.join(", ")}.</p>}
    </>
  );
}
