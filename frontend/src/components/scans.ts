import type { Scan } from "../api";
import { plural } from "./text";

export const goesOn = ({ state }: Pick<Scan, "state">) => state === "queued" || state === "running";

/** What a scan found that is not as it was. */
export function foundSaid({ added, changed, missing }: Pick<Scan, "added" | "changed" | "missing">): string {
  const found = [
    added > 0 && plural(added, "new file"),
    changed > 0 && `${plural(changed, "file")} replaced`,
    missing > 0 && `${plural(missing, "file")} gone`,
  ].filter(Boolean);
  return found.join(", ") || "Nothing had changed";
}
