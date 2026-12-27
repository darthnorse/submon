import type { TitleFilters, TitleSelection } from "../api";

export interface Picks {
  /** Ticked one by one or as a range, each with the filters that were set then. */
  ids: ReadonlyMap<number, string>;
  /** Everything that these filters find, but for what was unticked since. */
  all: { filters: string; without: ReadonlySet<number> } | null;
}

export const NO_PICKS: Picks = { ids: new Map(), all: null };

/** What finds the same titles, whatever their order. */
export const filtersOf = ({ kind, show, lang, profile, q }: TitleFilters) =>
  JSON.stringify({ kind, show, lang, profile, q });

export const isTicked = ({ ids, all }: Picks, id: number) => (all ? !all.without.has(id) : ids.has(id));

/** `total` is how many titles the filters find. */
export function tick(
  { ids, all }: Picks,
  some: readonly number[],
  isOn: boolean,
  { filters, total }: Found,
): Picks {
  const next = new Map(ids);
  const without = new Set(all?.without);
  for (const id of some) {
    if (isOn) {
      next.set(id, filters);
      without.delete(id);
    } else {
      next.delete(id);
      without.add(id);
    }
  }
  if (all && without.size >= total) return NO_PICKS;
  return { ids: next, all: all && { ...all, without } };
}

export interface Found {
  filters: string;
  total: number;
}

/** Whether all, some or none that the filters find are ticked. */
export function reachOf({ ids, all }: Picks, { filters, total }: Found): "all" | "some" | "none" {
  const here = all
    ? Math.max(0, total - all.without.size)
    : [...ids.values()].filter((each) => each === filters).length;
  return here === 0 ? "none" : here < total ? "some" : "all";
}

/** The box above the list: all that the filters find, or none of it. What was ticked with others stays ticked. */
export function tickAll(picks: Picks, isOn: boolean, filters: string): Picks {
  if (isOn) return { ...picks, all: { filters, without: new Set() } };
  return { ids: new Map([...picks.ids].filter(([, each]) => each !== filters)), all: null };
}

/** `total` is how many titles the filters find. */
export const countOf = ({ ids, all }: Picks, total: number) =>
  all ? Math.max(0, total - all.without.size) : ids.size;

export const selectionOf = ({ ids, all }: Picks): TitleSelection =>
  all ? { ...JSON.parse(all.filters), without: [...all.without] } : [...ids.keys()];
