import { useQuery } from "@tanstack/react-query";
import { type MediaKind, type Profile, profilesQuery, type Root } from "../api";

/** What the library and the coverage map show, by the filters in their addresses. */

export const KIND_NAMES: Record<MediaKind, string> = { movie: "Movies", series: "Series" };
export const KINDS = [
  ["movie", KIND_NAMES.movie],
  ["series", KIND_NAMES.series],
] as const;

/** Undefined when it makes no sense, as an address can be typed. */
export const numberIn = (value: string) => (/^[1-9]\d{0,8}$/.test(value) ? Number(value) : undefined);

/** Whoever only has series begins with them. */
export function kindOf(asked: string, roots: Root[] | undefined): MediaKind {
  if (asked === "movie" || asked === "series") return asked;
  const has = (kind: MediaKind) => roots?.some((root) => root.kind === kind);
  return has("series") && !has("movie") ? "series" : "movie";
}

const usedFor = (kind: MediaKind, profile: Profile) => profile[kind === "movie" ? "movies" : "series"] > 0;

/** The profiles that the titles can follow. */
export function profilesFor(
  { kind, profile }: { kind: MediaKind; profile?: number | null },
  profiles: Profile[],
) {
  const chosen = profiles.filter(({ id }) => id === profile);
  if (chosen.length > 0) return chosen;
  const inUse = profiles.filter((each) => usedFor(kind, each));
  return inUse.length > 0 ? inUse : profiles.slice(0, 1);
}

/** The profile of a filter in the address. Only one that exists filters: it can have been deleted since. */
export function useChosenProfile(asked: string) {
  const { data, error, isPending, refetch } = useQuery(profilesQuery);
  const wanted = numberIn(asked);
  /** Without the list it is not known what to ask for. */
  const isKnown = wanted === undefined || data !== undefined;
  return {
    profiles: data ?? [],
    awaitsProfiles: isPending,
    chosen: data?.find(({ id }) => id === wanted)?.id,
    isKnown,
    failed: isKnown ? null : error,
    retry: refetch,
  };
}

/** The filters of the API know only required ones. */
export function languagesOf(profiles: Profile[], { isRequired = false } = {}) {
  const rules = profiles.flatMap((profile) => profile.rules);
  return [...new Set(rules.filter((rule) => rule.required || !isRequired).map(({ language }) => language))];
}
