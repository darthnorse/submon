import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { api, begunScansQuery, forget, ok, type Scan, useAction } from "../api";
import { Button } from "./Button";
import { Failure } from "./Failure";
import { lookAgain } from "./Progress";
import { foundSaid, goesOn } from "./scans";

interface Props {
  id: number;
  /** What it is, for the name of the button. */
  of: string;
  /** Loads the title anew. */
  onEnded: () => Promise<unknown>;
}

/** Looks only at the folders of one title. `onEnded` is called as long as this is on the page. */
export function useTitleScan(id: number, onEnded: () => Promise<unknown>) {
  const [begun, setBegun] = useState<Scan[]>([]);
  const starting = useAction(async () => {
    const { items } = await ok(api.POST("/api/v1/titles/{id}/scans", { params: { path: { id } } }));
    setBegun(items);
    lookAgain();
  });
  const { data: scans = begun, error } = useQuery({
    ...begunScansQuery(begun.map((scan) => scan.id)),
    enabled: begun.length > 0,
    refetchInterval: ({ state }) => (!state.data || state.data.some(goesOn) ? 1_000 : false),
  });
  const isGoingOn = !error && scans.some(goesOn);

  const latest = useRef(onEnded);
  useEffect(() => {
    latest.current = onEnded;
  });
  const wasGoingOn = useRef(false);
  useEffect(() => {
    if (wasGoingOn.current && !isGoingOn) {
      forget({ queryKey: ["timing checks"] }, { queryKey: ["downloads"] });
      latest.current().catch(() => {});
    }
    wasGoingOn.current = isGoingOn;
  }, [isGoingOn]);

  return {
    start: () => starting.start(),
    isBusy: starting.busy || isGoingOn,
    result: !error && !isGoingOn && scans.length > 0 ? resultOf(scans) : null,
    problem: error ?? starting.problem,
  };
}

export function ScanTitle({ id, of, onEnded }: Props) {
  const { start, isBusy, result, problem } = useTitleScan(id, onEnded);
  return (
    <div className="get">
      <Button busy={isBusy} waiting="Scanning…" onClick={start}>
        Scan now <span className="hidden">the folder of {of}</span>
      </Button>
      <p role="status">{result}</p>
      {problem && <Failure problem={problem} />}
    </div>
  );
}

function resultOf(scans: Scan[]): string {
  const problem = scans.find(({ state }) => state !== "done");
  if (problem) return problem.error ?? "The scan was stopped.";
  const sum = (what: "added" | "changed" | "missing") => scans.reduce((all, scan) => all + scan[what], 0);
  return `Scanned. ${foundSaid({ added: sum("added"), changed: sum("changed"), missing: sum("missing") })}.`;
}
