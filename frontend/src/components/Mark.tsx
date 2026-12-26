import type { components } from "../api-types";

export type Status = components["schemas"]["CoverageStatus"];

const TEXTS: Record<Status, string> = {
  embedded: "Embedded",
  external: "External",
  both: "Both",
  missing: "Missing",
  unknown: "Language unknown",
  not_needed: "Not needed",
};
export const STATUSES = Object.keys(TEXTS) as Status[];

/** Color, shape and text together, so that none of them is needed alone. */
export function Mark({ status, text = TEXTS[status] }: { status: Status; text?: string }) {
  return (
    <span className={`mark is-${status}`}>
      <i aria-hidden="true" className={`shape-${status}`} />
      {text}
    </span>
  );
}
