import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import {
  ApiProblem,
  api,
  forget,
  isReading,
  isWorking,
  type MediaKind,
  ok,
  progressQuery,
  queryClient,
  type Root,
  rootsQuery,
  serversQuery,
  settingsQuery,
  useAction,
} from "../api";
import { Button } from "./Button";
import { Failure } from "./Failure";
import { DOWNLOADS } from "./GetMissing";
import { isScanning } from "./RootFolder";
import { isolated, plural } from "./text";

export const lookAgain = () => forget(progressQuery, rootsQuery, { queryKey: ["scans"] });

interface Stopped {
  root: number;
  scan: number;
  name: string;
}

export const PAUSED_TEXT =
  "SubMon is paused. It still scans a folder when you ask, and reads the rest later.";

export function PauseButton({ paused }: { paused: boolean }) {
  const pausing = useAction(async () => {
    const answer = await ok(api.PATCH("/api/v1/settings", { body: { paused: !paused } }));
    queryClient.setQueryData(settingsQuery.queryKey, answer);
    lookAgain();
  });
  return (
    <>
      {pausing.problem && <Failure problem={pausing.problem} />}
      <Button busy={pausing.busy} waiting="Wait…" onClick={pausing.start}>
        {paused ? "Resume reading" : "Pause reading"}
      </Button>
    </>
  );
}

/** Everything that SubMon does or still has to do, with the ways to hold it back. */
export function Progress() {
  const { data: progress, error, refetch } = useQuery(progressQuery);
  const { data: roots = [] } = useQuery({
    ...rootsQuery,
    // For what the numbers below do not tell, and for when loading them once has failed. A folder
    // that is scanning when no scan is left is out of date.
    refetchInterval: ({ state }) =>
      progress && (isReading(progress) || progress.scans === 0) && state.data?.some(isScanning)
        ? 15_000
        : false,
  });
  // Mostly the scans of the folders are others only when these numbers are, which are asked for all the time.
  const scans = progress && `${progress.scans} ${progress.running?.id}`;
  const seen = useRef(scans);
  useEffect(() => {
    if (seen.current !== undefined && seen.current !== scans) forget(rootsQuery);
    seen.current = scans;
  }, [scans]);
  const { data: servers } = useQuery(serversQuery);
  const [stopped, setStopped] = useState<Stopped | null>(null);
  if (error && !progress) return <Failure problem={error} onRetry={refetch} />;
  if (!progress) return null;
  const { probes, checks, waiting, evaluations, on_server, subtitles, paused, running } = progress;
  const scanning = roots.filter(isScanning);
  if (stopped && roots.some(({ id, scan }) => id === stopped.root && scan && scan.id > stopped.scan))
    setStopped(null);
  const server = servers?.[0];
  const rest = [
    probes > 0 && `${plural(probes, "video")} to read`,
    checks > 0 && `${plural(checks, "subtitle")} whose language is to be checked`,
    evaluations > 0 && `${plural(evaluations, "video")} whose coverage is to be updated`,
    on_server > 0 && `${plural(on_server, "video")} with subtitles of the media server to check`,
  ].filter((line) => line !== false);

  return (
    <div className="progress">
      {paused && <p>{PAUSED_TEXT}</p>}
      {!paused && !isWorking(progress) && <p>Nothing to do right now.</p>}
      <ul className="lines">
        {scanning.map((root) => (
          <Scanning
            key={root.id}
            root={root}
            files={running?.root_id === root.id ? running.files_seen : null}
            isPaused={paused}
            onStopped={(scan) => setStopped({ root: root.id, scan, name: root.name })}
          />
        ))}
        {rest.map((line) => (
          <li key={line.replace(/^\S+/, "")}>{line}</li>
        ))}
        {subtitles > 0 && (
          <li>
            {plural(subtitles, "missing subtitle")} to get <Link to={DOWNLOADS}>Downloads</Link>
          </li>
        )}
        {waiting > 0 && (
          <li>
            {plural(waiting, "new video")} to be named by the media server
            {server?.problem && (
              <span>
                <bdi>{server.name}</bdi> cannot be read now. <Link to="/settings/server">Media server</Link>
              </span>
            )}
          </li>
        )}
      </ul>
      <p role="status" className="notice">
        {stopped !== null && (
          <>
            The scan of <bdi>{stopped.name}</bdi> was stopped. What it found until then stays.
          </>
        )}
      </p>
      {(paused || isWorking({ ...progress, subtitles: 0 })) && <PauseButton paused={paused} />}
    </div>
  );
}

interface ScanningProps {
  root: Root;
  /** Null while the scan waits. */
  files: number | null;
  isPaused: boolean;
  onStopped: (scan: number) => void;
}

function Scanning({ root, files, isPaused, onStopped }: ScanningProps) {
  const { id, name, scan } = root;
  const stopping = useAction(async () => {
    if (!scan) return;
    await ok(api.POST("/api/v1/scans/{id}/stop", { params: { path: { id: scan.id } } }));
    onStopped(scan.id);
    lookAgain();
  });
  // Pausing holds back only what the schedule started.
  const isHeld = isPaused && scan?.started_by !== "owner";
  return (
    <li className="scanning" key={id}>
      <div>
        {files === null ? "Waiting to scan " : "Scanning "}
        <b>
          <bdi>{name}</bdi>
        </b>
        {files !== null && <span>{plural(files, "file")} so far</span>}
        {files === null && isHeld && <span>Goes on when SubMon is no longer paused</span>}
      </div>
      <Button busy={stopping.busy} waiting="Wait…" onClick={stopping.start}>
        Stop
      </Button>
      {stopping.problem && <Failure problem={stopping.problem} />}
    </li>
  );
}

/** Whether it is about one folder, so that the next one can still be asked for. */
const isOfFolder = (error: unknown): error is ApiProblem =>
  error instanceof ApiProblem && error.code !== "offline" && error.code !== "signed_out";

/** Scans every folder, or those of one kind, one after another. */
export function ScanNow({ kind }: { kind?: MediaKind }) {
  const { data = [] } = useQuery(rootsQuery);
  const roots = data.filter((root) => !kind || root.kind === kind);
  const scanning = useAction(async () => {
    const names = new Map<string, string[]>();
    let last: ApiProblem | undefined;
    try {
      for (const { id, name } of roots) {
        try {
          await ok(api.POST("/api/v1/scans", { body: { root_id: id } }));
        } catch (error) {
          if (!isOfFolder(error) || roots.length === 1) throw error;
          last = error;
          names.set(error.message, [...(names.get(error.message) ?? []), isolated(name)]);
        }
      }
    } finally {
      lookAgain();
    }
    if (!last) return;
    const told = [...names].map(([message, its]) => `${its.join(", ")}: ${message}`);
    throw new ApiProblem(last.code, told.join(" "));
  });
  if (roots.length === 0) return null;
  return (
    <>
      <Button busy={scanning.busy} waiting="Wait…" onClick={scanning.start}>
        Scan now
      </Button>
      {scanning.problem && <Failure problem={scanning.problem} />}
    </>
  );
}
