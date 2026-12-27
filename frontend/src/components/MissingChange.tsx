import type { Preview } from "../api";
import { count } from "./text";

type Counts = Pick<Preview["now"][number], "missing" | "unknown">;

interface Props {
  now: Counts | undefined;
  after: Counts | undefined;
  isWanted: boolean;
  /** Such as "optional". */
  note?: string | false;
}

/** How many videos lack a language now and then, such as "120 becomes 80". */
export function MissingChange({ now, after, isWanted, note }: Props) {
  if (!isWanted) return `${count(now?.missing ?? 0)}, no longer wanted`;
  const noted = note && <span className="quiet">, {note}</span>;
  if (!now) {
    const { missing = 0, unknown = 0 } = after ?? {};
    return (
      <>
        <b>{count(missing)}</b>, new{noted}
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
      {noted}
      {(now.unknown > 0 || (after?.unknown ?? 0) > 0) && (
        <span className="quiet block">Unknown: {said("unknown")}</span>
      )}
    </>
  );
}
