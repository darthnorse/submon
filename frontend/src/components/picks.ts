import type { TitleFilters, TitleSelection } from "../api";

export interface Picks {
  /** Ticked one by one or with their page, each with the filters that were set then. */
  ids: ReadonlyMap<number, string>;
  /** Everything that these filters find on all pages, but for what was unticked since. */
  all: { filters: string; without: ReadonlySet<number> } | null;
}

export const NO_PICKS: Picks = { ids: new Map(), all: null };

/** What finds the same titles, whatever their order and page. */
export const filtersOf = ({ kind, show, lang, profile, q }: TitleFilters) =>
  JSON.stringify({ kind, show, lang, profile, q });

export const isTicked = ({ ids, all }: Picks, id: number) => (all ? !all.without.has(id) : ids.has(id));

export function tick({ ids, all }: Picks, some: readonly number[], isOn: boolean, filters: string): Picks {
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
  return { ids: next, all: all && { ...all, without } };
}

/** `total` is how many titles the filters find. */
export const countOf = ({ ids, all }: Picks, total: number) =>
  all ? Math.max(0, total - all.without.size) : ids.size;

export const selectionOf = ({ ids, all }: Picks): TitleSelection =>
  all ? { ...JSON.parse(all.filters), without: [...all.without] } : [...ids.keys()];
