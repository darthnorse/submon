import type { Preview } from "../api";
import { count } from "./text";

type Counts = Preview["now"][number];

interface Props {
  now: Counts | undefined;
  after: Counts | undefined;
  isWanted: boolean;
  isOptional: boolean;
}

/** How many videos lack a language now and then, such as "120 becomes 80". */
export function MissingChange({ now, after, isWanted, isOptional }: Props) {
  if (!isWanted) return `${count(now?.missing ?? 0)}, no longer wanted`;
  if (!now) {
    const { missing = 0, unknown = 0 } = after ?? {};
    return (
      <>
        <b>{count(missing)}</b>, new{isOptional && <span className="quiet">, optional</span>}
        {unknown > 0 && <span className="quiet block">Unknown: {count(unknown)}</span>}
      </>
    );
  }
  const said = (key: "missing" | "unknown") => {
    const [before, then] = [now[key], after?.[key] ?? 0];
    return before === then ? (
      count(then)
    ) : (
      <>
        {count(before)} becomes <b>{count(then)}</b>
      </>
    );
  };
  return (
    <>
      {said("missing")}
      {isOptional && <span className="quiet">, optional</span>}
      {(now.unknown > 0 || (after?.unknown ?? 0) > 0) && (
        <span className="quiet block">Unknown: {said("unknown")}</span>
      )}
    </>
  );
}
