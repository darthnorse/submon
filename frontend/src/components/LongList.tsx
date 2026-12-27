import type { ReactNode } from "react";
import type { Part } from "../api";
import { Failure } from "./Failure";
import type { LongList as List, Side } from "./parts";

interface Props<Answer extends Part> {
  list: List<Answer>;
  /** How many there are. It stays in sight. */
  total: ReactNode;
  children: ReactNode;
}

/** What is around the rows of a long list: how many there are, and what is said where some are still to come. */
export function LongList<Answer extends Part>({ list, total, children }: Props<Answer>) {
  const { isPlaceholderData } = list;
  return (
    <div className="long">
      <p className="total">{total}</p>
      <Awaited list={list} side="before" />
      <div className={isPlaceholderData ? "old" : undefined} aria-busy={isPlaceholderData}>
        {children}
      </div>
      <Awaited list={list} side="after" />
    </div>
  );
}

function Awaited<Answer extends Part>({ list, side }: { list: List<Answer>; side: Side }) {
  const { error, isFetching, refetch } = list;
  if (list.side !== side) return null;
  return (
    <div className={`awaited ${side}`}>
      <div>{error && !isFetching ? <Failure problem={error} onRetry={refetch} /> : <p>Loading…</p>}</div>
    </div>
  );
}

/** The room of the rows that are not loaded. */
export function Gap({ list, side }: { list: Part; side: Side }) {
  const { skip, total, items } = list;
  const isNeeded = side === "before" ? skip > 0 : skip + items.length < total;
  return isNeeded && <li className="gap" data-gap={side} aria-hidden="true" />;
}
