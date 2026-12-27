import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import {
  api,
  forget,
  isWorking,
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
import { isScanning } from "./RootFolder";
import { plural } from "./text";

const lookAgain = () => forget(progressQuery, rootsQuery, { queryKey: ["scans"] });

/** Everything that SubMon does or still has to do, with the ways to hold it back. */
export function Progress() {
  const { data: progress, error, refetch } = useQuery(progressQuery);
  const { data: roots = [] } = useQuery({
    ...rootsQuery,
    refetchInterval: progress && progress.scans > 0 ? 2_000 : false,
  });
  const { data: servers } = useQuery(serversQuery);
  const [stopped, setStopped] = useState<string | null>(null);
  const pausing = useAction(async (paused: boolean) => {
    queryClient.setQueryData(
      settingsQuery.queryKey,
      await ok(api.PATCH("/api/v1/settings", { body: { paused } })),
    );
    lookAgain();
  });
  if (error && !progress) return <Failure problem={error} onRetry={refetch} />;
  if (!progress) return null;
  const { probes, checks, waiting, evaluations, paused, running } = progress;
  const scanning = roots.filter(isScanning);
  const server = servers?.[0];
  const rest = [
    probes > 0 && `${plural(probes, "video")} to read`,
    checks > 0 && `${plural(checks, "subtitle")} whose language is to be checked`,
    evaluations > 0 && `${plural(evaluations, "video")} whose coverage is to be updated`,
  ].filter((line) => line !== false);

  return (
    <div className="progress">
      {paused && <p>SubMon is paused. It still scans a folder when you ask, and reads the rest later.</p>}
      {!paused && !isWorking(progress) && <p>Nothing to do right now.</p>}
      <ul className="lines">
        {scanning.map((root) => (
          <Scanning
            key={root.id}
            root={root}
            files={running?.root_id === root.id ? running.files_seen : null}
            isPaused={paused}
            onStopped={() => setStopped(root.name)}
          />
        ))}
        {rest.map((line) => (
          <li key={line.replace(/^\S+/, "")}>{line}</li>
        ))}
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
            The scan of <bdi>{stopped}</bdi> was stopped. What it found until then stays.
          </>
        )}
      </p>
      {pausing.problem && <Failure problem={pausing.problem} />}
      {(paused || isWorking(progress)) && (
        <Button busy={pausing.busy} waiting="Wait…" onClick={() => pausing.start(!paused)}>
          {paused ? "Resume reading" : "Pause reading"}
        </Button>
      )}
    </div>
  );
}

interface ScanningProps {
  root: Root;
  /** Null while the scan waits. */
  files: number | null;
  isPaused: boolean;
  onStopped: () => void;
}

function Scanning({ root, files, isPaused, onStopped }: ScanningProps) {
  const { id, name, scan } = root;
  const stopping = useAction(async () => {
    if (!scan) return;
    await ok(api.POST("/api/v1/scans/{id}/stop", { params: { path: { id: scan.id } } }));
    onStopped();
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

/** Scans every folder, one after another. */
export function ScanNow() {
  const { data: roots = [] } = useQuery(rootsQuery);
  const scanning = useAction(async () => {
    for (const { id } of roots) await ok(api.POST("/api/v1/scans", { body: { root_id: id } }));
    lookAgain();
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
