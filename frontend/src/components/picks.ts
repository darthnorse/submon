import type { TitleFilters, TitleSelection } from "../api";

export interface Picks {
  /** Ticked one by one or as a range, each with the filters that were set then. */
  ids: ReadonlyMap<number, string>;
  /** Everything that these filters find, but for what was unticked since. */
  all: { filters: string; without: ReadonlySet<number> } | null;
}

/** The API takes no more ids at once. */
export const MOST_PICKED = 5_000;

export const NO_PICKS: Picks = { ids: new Map(), all: null };

/** What finds the same titles, whatever their order. */
export const filtersOf = ({ kind, show, lang, profile, q }: TitleFilters) =>
  JSON.stringify({ kind, show, lang, profile, q });

export const isTicked = ({ ids, all }: Picks, id: number) => (all ? !all.without.has(id) : ids.has(id));

/** The list on the page. */
export interface Found {
  filters: string;
  /** How many titles the filters find. */
  total: number;
  /** All of their ids, where the whole list is loaded. */
  whole: ReadonlySet<number> | null;
}

/** What is left out of all. Where the whole list is known, one that has gone from it does not count. */
const leftOut = (without: ReadonlySet<number>, { whole }: Found) =>
  whole ? [...without].filter((id) => whole.has(id)).length : without.size;

export function tick({ ids, all }: Picks, some: readonly number[], isOn: boolean, found: Found): Picks {
  const next = new Map(ids);
  const without = new Set(all?.without);
  for (const id of some) {
    if (isOn) {
      next.set(id, found.filters);
      without.delete(id);
    } else {
      next.delete(id);
      without.add(id);
    }
  }
  return { ids: next, all: all && leftOut(without, found) < found.total ? { ...all, without } : null };
}

/** Whether all, some or none that the filters find are ticked. */
export function reachOf(picks: Picks, found: Found): "all" | "some" | "none" {
  const { ids, all } = picks;
  const here = all
    ? countOf(picks, found)
    : [...ids.values()].filter((each) => each === found.filters).length;
  return here === 0 ? "none" : here < found.total ? "some" : "all";
}

/** The box above the list: all that the filters find, or none of it. What was ticked with others stays ticked. */
export function tickAll(picks: Picks, isOn: boolean, filters: string): Picks {
  if (isOn) return { ...picks, all: { filters, without: new Set() } };
  return { ids: new Map([...picks.ids].filter(([, each]) => each !== filters)), all: null };
}

export const countOf = ({ ids, all }: Picks, found: Found) =>
  all ? Math.max(0, found.total - leftOut(all.without, found)) : ids.size;

export const selectionOf = ({ ids, all }: Picks): TitleSelection =>
  all ? { ...JSON.parse(all.filters), without: [...all.without] } : [...ids.keys()];
