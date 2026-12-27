import type { AtlasItem } from "../api";
import type { Status } from "./Mark";
import { seasonName, toEpisode, videoKey } from "./PlaceName";
import { count, isolated, plural } from "./text";

/** One episode or movie. */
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

/** What stands beside one name: a show or a decade. */
export interface Band {
  key: string;
  name: string;
  /** Its page. A decade has none. */
  to: string | null;
  note: string;
  percent: number | null;
  missing: number;
  runs: Run[];
}

type Show = Extract<AtlasItem, { type: "show" }>;
type Decade = Extract<AtlasItem, { type: "decade" }>;

function showBand({ id, name, year, seasons, unnumbered, percent, missing }: Show): Band {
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
  return { key: `${id}`, name, to: page, note: year ? `${year}` : "", percent, missing, runs };
}

function decadeBand(item: Decade): Band {
  const { decade, movies, percent, missing } = item;
  const all = item.embedded + item.external + item.missing + item.unknown + item.not_needed;
  const whole = plural(all, "movie");
  return {
    key: `${decade}`,
    name: decade === null ? "Year not known" : `${decade}s`,
    to: null,
    note: movies.length === all ? whole : `${count(movies.length)} of ${whole}`,
    percent,
    missing,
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

export const bandOf = (item: AtlasItem): Band => (item.type === "show" ? showBand(item) : decadeBand(item));

/** Its name on its own, where the place is said beside it. */
export const headingOf = (square: Square) =>
  square.is === "movie" ? calledBy(square) : square.name || square.place;

/** "Season 2, episode 6: The name", or "The name (1994)" of a movie. */
export function calledBy({ is, place, name }: Square): string {
  if (is === "movie") return place ? `${isolated(name)} (${place})` : isolated(name);
  return name ? `${place}: ${isolated(name)}` : place;
}

/** How a square and the room beside it are measured, in pixels. */
export interface Measures {
  square: number;
  gap: number;
  /** Between two seasons. */
  apart: number;
  /** The name of a season and what is around it. */
  label: number;
}

/** About how high the squares of a band are, so that the page keeps its length before they are drawn. */
export function heightOf(runs: readonly Run[], width: number, { square, gap, apart, label }: Measures) {
  const pitch = square + gap;
  const inRow = Math.max(1, Math.floor((width + gap) / pitch));
  let left = 0;
  let line = 0;
  let height = 0;
  for (const { name, squares } of runs) {
    const wide = Math.min(squares.length, inRow) * pitch - gap;
    const high = Math.ceil(squares.length / inRow) * pitch - gap + (name ? label : 0);
    if (left > 0 && left + wide > width) {
      height += line + apart / 2;
      left = 0;
      line = 0;
    }
    left += wide + apart;
    line = Math.max(line, high);
  }
  return height + line;
}
