import type { components } from "../api-types";

export type Status = components["schemas"]["CoverageStatus"];

export const STATUS_TEXTS: Record<Status, string> = {
  embedded: "Embedded",
  external: "External",
  both: "Both",
  missing: "Missing",
  unknown: "Unknown",
  not_needed: "Not needed",
};
export const STATUSES = Object.keys(STATUS_TEXTS) as Status[];

interface MarkProps {
  status: Status;
  text?: string;
  /** Nobody insists on it, so a gap is no fault. */
  isOptional?: boolean;
}

/** Color, shape and text together, so that none of them is needed alone. */
export function Mark({ status, text = STATUS_TEXTS[status], isOptional = false }: MarkProps) {
  return (
    <span className={isOptional ? "mark optional" : `mark is-${status}`}>
      <i aria-hidden="true" className={`shape-${status}`} />
      {text}
    </span>
  );
}
