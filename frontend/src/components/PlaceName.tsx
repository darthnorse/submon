import { Link } from "react-router";
import type { Place } from "../api";

/** Of the videos that are no known episode, it is null. */
export const seasonName = (season: number | null) =>
  season === null ? "Other videos" : season === 0 ? "Specials" : `Season ${season}`;

/** What stands in the address for the id of an episode, for a video that is none. */
export const videoKey = (file: number | null | undefined) => `v${file}`;

/** What follows the address of a show, so that it opens at this episode. */
export const toEpisode = (season: number | null, id: number | string | null) =>
  `?open=${season ?? "other"}${id === null ? "" : `&episodes=${id}#${id}`}`;

interface Props {
  place: Place;
  /** Where the title opens, at the episode. */
  isLink?: boolean;
  /** On the page of the title, which needs no name. */
  isEpisodeOnly?: boolean;
}

/** A title and its episode, as in "Show (2001), season 1, episode 2: Name". */
export function PlaceName({ place, isLink = false, isEpisodeOnly = false }: Props) {
  const { title_id, kind, name, year, season, episode, episode_name, episode_id } = place;
  const its =
    season === null
      ? []
      : [season === 0 ? "specials" : `season ${season}`, episode === null ? "" : `episode ${episode}`];
  const of = its.filter(Boolean).join(", ");
  const title = (
    <>
      <bdi>{name}</bdi>
      {year && ` (${year})`}
    </>
  );
  const open = kind === "series" ? toEpisode(season, episode_id) : "";
  return (
    <>
      {!isEpisodeOnly && (isLink ? <Link to={`/library/${title_id}${open}`}>{title}</Link> : title)}
      {isEpisodeOnly ? of.charAt(0).toUpperCase() + of.slice(1) : of && `, ${of}`}
      {episode_name && (
        <>
          : <bdi>{episode_name}</bdi>
        </>
      )}
    </>
  );
}
