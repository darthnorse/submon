import { type ReactNode, useId, useState } from "react";
import { Link } from "react-router";
import {
  type ApiProblem,
  api,
  askAgain,
  forget,
  ok,
  progressQuery,
  type Root,
  rootsQuery,
  useAction,
} from "../api";
import { Button } from "./Button";
import { Dialog } from "./Dialog";
import { Failure } from "./Failure";
import { Path } from "./Path";
import { goesOn } from "./scans";
import { KIND_NAMES } from "./scope";
import { count, plural, when } from "./text";

export function stateOf({ scan, health_message }: Root): { text: string; isProblem: boolean } {
  switch (scan?.state) {
    case "queued":
      return { text: "Waiting", isProblem: false };
    case "running":
      return { text: `Scanning, ${plural(scan.files_seen, "file")} so far`, isProblem: false };
    case "done":
      return { text: health_message ?? "Scanned", isProblem: health_message != null };
    case "stopped":
      return { text: health_message ?? "The scan was stopped.", isProblem: health_message != null };
    case undefined:
      return { text: "Not scanned yet", isProblem: false };
    default:
      return { text: scan?.error ?? health_message ?? "The scan did not finish.", isProblem: true };
  }
}

export const isScanning = ({ scan }: Root) => !!scan && goesOn(scan);

/** The API could not finish a change of a file, and the owner may give that up. */
export const UNFINISHED = "unfinished_changes";

/** What the scan or the look at the folder came to, which the owner is asked to accept. */
const missingIn = ({ scan, health_message }: Root) =>
  scan?.state === "needs_confirmation" ? scan.error : health_message;

/** Loads what the page shows, and starts the line about the work again. */
const lookAgain = () => {
  forget(progressQuery);
  return askAgain(rootsQuery);
};

function olderSaid(lacking: number | null): string {
  if (lacking === null) return "What they lack is counted when the folder is available again.";
  if (lacking === 0) return "None of them lacks a subtitle now.";
  if (lacking === 1) return "1 of them lacks a subtitle. SubMon gets it when nothing else is to be done.";
  return `${count(lacking)} of them lack a subtitle. SubMon gets these when nothing else is to be done, the newest first.`;
}

interface Props {
  root: Root;
  onRemoved: () => void;
}

/** A folder that was added: how it is, and what can be done with it. */
export function RootFolder({ root, onRemoved }: Props) {
  const { id, name, kind, path, scan, health, library_state } = root;
  const [isAsked, setIsAsked] = useState(false);
  const scanning = useAction(async () => {
    if (scan && isScanning(root)) {
      await ok(api.POST("/api/v1/scans/{id}/stop", { params: { path: { id: scan.id } } }));
    } else {
      await ok(api.POST("/api/v1/scans", { body: { root_id: id } }));
    }
    await lookAgain();
  });
  const removing = useAction(async (leave_unfinished: boolean) => {
    await ok(api.DELETE("/api/v1/roots/{id}", { params: { path: { id }, query: { leave_unfinished } } }));
    onRemoved();
  });
  const isUnfinished = removing.problem?.code === UNFINISHED;
  const allowing = useAction(async (may_write: boolean) => {
    await ok(
      api.PATCH("/api/v1/roots/{id}", { params: { path: { id } }, body: { may_write, shown_path: path } }),
    );
    await askAgain(rootsQuery);
  });
  const change = async (body: { automatic: boolean } | { older: boolean }) => {
    await ok(api.PATCH("/api/v1/roots/{id}", { params: { path: { id } }, body }));
    await askAgain(rootsQuery);
  };
  const automating = useAction((automatic: boolean) => change({ automatic }));
  const goingBack = useAction((older: boolean) => change({ older }));
  const hint = useId();
  const olderHint = useId();
  const accepting = useAccepting();
  const state = stateOf(root);

  return (
    <section className="library root" aria-label={name}>
      <h3>
        <bdi>{name}</bdi> <span className="quiet">{KIND_NAMES[kind]}</span>
      </h3>
      <p>
        <Path>{path}</Path>
      </p>
      {(state.isProblem || scan?.state !== "done") && (
        <p className={state.isProblem ? "need" : undefined}>{state.text}</p>
      )}
      {(health === "unavailable" || health === "empty") && !isScanning(root) && (
        <p>
          {health === "empty" && "Is its disk or share mounted? "}What SubMon knows of this folder stays as it
          was.
        </p>
      )}
      {library_state !== "ok" && (
        <p className="need">
          {library_state === "gone"
            ? "The media server no longer has the library of this folder."
            : "This folder needs its library."}{" "}
          <Link to="/settings/libraries/add">Choose its library</Link>
        </p>
      )}
      {scan && <NotRead scan={scan} />}
      <dl className="facts">
        <dt>Videos</dt>
        <dd>{count(root.videos)}</dd>
        {root.last_complete_scan && (
          <>
            <dt>Last whole scan</dt>
            <dd>{when(root.last_complete_scan)}</dd>
          </>
        )}
        {root.exclusions.length > 0 && (
          <>
            <dt>Left out</dt>
            <dd>
              {root.exclusions.map((each) => (
                <bdi className="block" key={each}>
                  {each}
                </bdi>
              ))}
            </dd>
          </>
        )}
      </dl>
      <label className="tick">
        <input
          type="checkbox"
          checked={root.may_write !== allowing.busy}
          onChange={({ target }) => allowing.start(target.checked)}
        />
        SubMon may save subtitles here
      </label>
      {allowing.problem && <Failure problem={allowing.problem} />}
      <div>
        <label className="tick">
          <input
            type="checkbox"
            checked={root.automatic !== automating.busy}
            disabled={!root.may_write}
            aria-describedby={hint}
            onChange={({ target }) => automating.start(target.checked)}
          />
          Get subtitles for new videos by itself
        </label>
        <p id={hint} className="quiet">
          {root.may_write
            ? "For videos that come from now on. SubMon gets what they lack. A subtitle with a wrong timing beside them is corrected or replaced, and its original is kept."
            : "SubMon has to be allowed to save subtitles here first."}
        </p>
      </div>
      <div>
        <label className="tick">
          <input
            type="checkbox"
            checked={root.older !== goingBack.busy}
            disabled={!root.automatic}
            aria-describedby={olderHint}
            onChange={({ target }) => goingBack.start(target.checked)}
          />
          Also for the videos that were there before
        </label>
        <p id={olderHint} className="quiet">
          {root.automatic ? olderSaid(root.older_lacking) : "For this, the box above has to be ticked."}
        </p>
      </div>
      {(allowing.busy || automating.busy || goingBack.busy) && <p role="status">One moment…</p>}
      {automating.problem && <Failure problem={automating.problem} />}
      {goingBack.problem && <Failure problem={goingBack.problem} />}
      {scanning.problem && <Failure problem={scanning.problem} />}
      {accepting.problem && !accepting.shown && <Failure problem={accepting.problem} />}
      <div className="buttons">
        {root.needs_accept && scan && (
          <Button onClick={() => accepting.ask(root)}>Accept the missing files</Button>
        )}
        <Button busy={scanning.busy} waiting="Wait…" onClick={scanning.start}>
          {isScanning(root) ? "Stop" : "Scan now"}
        </Button>
        <Link className="button" to={`/settings/libraries/${id}`}>
          Change
        </Link>
        <Button onClick={() => setIsAsked(true)}>Remove</Button>
      </div>
      {accepting.shown && <Accept {...accepting} shown={accepting.shown} />}
      {isAsked && (
        <Dialog
          title="Remove this folder from SubMon?"
          action={
            <Button
              primary
              busy={removing.busy}
              waiting="Removing…"
              onClick={() => removing.start(isUnfinished)}
            >
              {isUnfinished ? "Remove it anyway" : "Remove from SubMon"}
            </Button>
          }
          busy={removing.busy}
          onClose={() => {
            setIsAsked(false);
            removing.forgive();
          }}
        >
          <p>
            <Path>{path}</Path>
          </p>
          <p>
            SubMon forgets its {plural(root.videos, "video")}, what it knows of their subtitles, what you left
            out, and the profiles you chose for its files. No file is touched, and you can add the folder
            again.
          </p>
          {removing.problem && <Failure problem={removing.problem} />}
        </Dialog>
      )}
    </section>
  );
}

/** Only what the owner has seen is accepted, so the question keeps its numbers until it is asked anew. */
function useAccepting() {
  const [shown, setShown] = useState<Root | null>(null);
  const { start, busy, problem, forgive } = useAction(async ({ id, scan }: Root) => {
    try {
      const body = { scan_id: scan?.id ?? 0 };
      await ok(api.POST("/api/v1/roots/{id}/accept", { params: { path: { id } }, body }));
    } catch (error) {
      if (!["newer_scan", "nothing_to_accept"].includes((error as ApiProblem).code)) throw error;
      const now = (await lookAgain()).find((root) => root.id === id);
      setShown(now?.needs_accept ? now : null);
      throw error;
    }
    setShown(null);
    await lookAgain();
  });
  return {
    shown,
    busy,
    problem,
    accept: start,
    ask: (root: Root) => {
      forgive();
      setShown(root);
    },
    close: () => {
      forgive();
      setShown(null);
    },
  };
}

type AcceptProps = Omit<ReturnType<typeof useAccepting>, "shown" | "ask"> & { shown: Root };

function Accept({ shown, busy, problem, accept, close }: AcceptProps) {
  return (
    <Dialog
      title="Are these files really gone?"
      action={
        <Button primary busy={busy} waiting="One moment…" onClick={() => accept(shown)}>
          Accept and scan again
        </Button>
      }
      busy={busy}
      onClose={close}
    >
      {problem && <Failure problem={problem} />}
      <p>
        <b>{missingIn(shown)}</b> SubMon knows {plural(shown.videos, "video")} in this folder.
      </p>
      <p>
        If you accept, SubMon scans the folder again and marks everything it does not find as missing. No file
        is touched. If a disk or share is away, bring it back and scan again instead.
      </p>
    </Dialog>
  );
}

function NotRead({ scan }: { scan: NonNullable<Root["scan"]> }) {
  const { unreadable, unreadable_total, vanished, vanished_total, links_skipped } = scan;
  return (
    <>
      {unreadable_total > 0 && (
        <Names names={unreadable} total={unreadable_total}>
          {plural(unreadable_total, "folder")} could not be read. Check the permissions.
        </Names>
      )}
      {vanished_total > 0 && (
        <Names names={vanished} total={vanished_total}>
          {plural(vanished_total, "folder")} went away during the scan. What SubMon knows of them stays as it
          was.
        </Names>
      )}
      {links_skipped > 0 && (
        <p className="quiet">
          {plural(links_skipped, "link")} {links_skipped === 1 ? "was" : "were"} not followed.
        </p>
      )}
    </>
  );
}

function Names({ children, names, total }: { children: ReactNode; names: string[]; total: number }) {
  return (
    <div>
      <p className="need">{children}</p>
      <ul>
        {names.map((name) => (
          <li key={name}>
            <Path>{name === "." ? "The folder itself" : name}</Path>
          </li>
        ))}
        {total > names.length && <li className="quiet">and {count(total - names.length)} more</li>}
      </ul>
    </div>
  );
}
