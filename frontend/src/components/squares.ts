import type { AtlasItem } from "../api";
import type { Status } from "./Mark";
import { seasonName, toEpisode, videoKey } from "./PlaceName";
import { count, isolated, plural } from "./text";

export interface Square {
  is: "episode" | "video" | "movie";
  key: string;
  title: number;
  /** Where it is in the show, such as "Season 2, episode 6". Empty for a movie. */
  place: string;
  /** Its number in the season. */
  number: string;
  name: string;
  status: Status;
  /** Its page, opened at the episode. */
  to: string;
  episode: number | null;
  file: number | null;
}

/** A season, or all movies of a decade. */
export interface Run {
  key: string;
  /** Empty when the band has only this one and says all. */
  name: string;
  squares: Square[];
}

/** How much of it has subtitles. `percent` is null when it needs none. */
interface Share {
  percent: number | null;
  missing: number;
}

/** What stands beside one name: a show or a decade. */
export interface Band {
  id: number;
  name: string;
  /** Its page. A decade has none. */
  to: string | null;
  note: string;
  share: Share | null;
  runs: Run[];
}

type Show = Extract<AtlasItem, { type: "show" }>;
type Decade = Extract<AtlasItem, { type: "decade" }>;

const shareOf = ({ percent, missing }: AtlasItem): Share => ({ percent, missing });

function showBand(item: Show): Band {
  const { id, name, year, seasons, unnumbered } = item;
  const page = `/library/${id}`;
  const runs = seasons.map(({ season, episodes }): Run => {
    const its = seasonName(season);
    return {
      key: `${season}`,
      name: its,
      squares: episodes.map((episode) => ({
        is: "episode",
        key: `${episode.id}`,
        title: id,
        place: `${its}, ${episode.number === null ? "episode without a number" : `episode ${episode.number}`}`,
        number: `${episode.number ?? ""}`,
        name: episode.name ?? "",
        status: episode.status,
        to: `${page}${toEpisode(season, episode.id)}`,
        episode: episode.id,
        file: episode.file_id,
      })),
    };
  });
  // As on the page of the show, the specials come after the seasons.
  if (seasons[0]?.season === 0) runs.push(...runs.splice(0, 1));
  if (unnumbered.length > 0)
    runs.push({
      key: "other",
      name: seasonName(null),
      squares: unnumbered.map(({ file_id, status }) => ({
        is: "video",
        key: videoKey(file_id),
        title: id,
        place: "Not a known episode",
        number: "",
        name: "",
        status,
        to: `${page}${toEpisode(null, videoKey(file_id))}`,
        episode: null,
        file: file_id,
      })),
    });
  return { id, name, to: page, note: year ? `${year}` : "", share: shareOf(item), runs };
}

function decadeBand(item: Decade): Band {
  const { id, decade, movies, skip, listed } = item;
  const all = item.embedded + item.external + item.missing + item.unknown + item.not_needed;
  const whole = listed === all ? plural(all, "movie") : `${count(listed)} of ${plural(all, "movie")}`;
  const isWhole = movies.length === listed;
  return {
    id,
    name: decade === null ? "Year not known" : `${decade}s`,
    to: null,
    note: isWhole ? whole : `${whole}, here ${count(skip + 1)} to ${count(skip + movies.length)}`,
    // Of the whole decade, so that it stands beside its first part.
    share: skip === 0 ? shareOf(item) : null,
    runs: [
      {
        key: "all",
        name: "",
        squares: movies.map(({ id, name, year, status }) => ({
          is: "movie",
          key: `${id}`,
          title: id,
          place: year ? `${year}` : "",
          number: "",
          name,
          status,
          to: `/library/${id}`,
          episode: null,
          file: null,
        })),
      },
    ],
  };
}

const bands = new WeakMap<AtlasItem, Band>();
/** The same one for the same item, so that its many squares are not drawn again. */
export function bandOf(item: AtlasItem): Band {
  const band = bands.get(item) ?? (item.type === "show" ? showBand(item) : decadeBand(item));
  bands.set(item, band);
  return band;
}

/** Its name on its own, where the place is said beside it. */
export const headingOf = (square: Square) =>
  square.is === "movie" ? calledBy(square) : square.name || square.place;

/** "Season 2, episode 6: The name", or "The name (1994)" of a movie. */
export function calledBy({ is, place, name }: Square): string {
  if (is === "movie") return place ? `${isolated(name)} (${place})` : isolated(name);
  return name ? `${place}: ${isolated(name)}` : place;
}
