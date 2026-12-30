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
  /** To the title, open at the episode. */
  isLink?: boolean;
  /** On the page of the title, which needs no name. */
  isEpisodeOnly?: boolean;
}

/** Named by `label`, or by the element with the id `labelledBy`. */
export const PlaceList = (props: { places: Place[]; label?: string; labelledBy?: string }) => (
  <ul className="places-named" aria-label={props.label} aria-labelledby={props.labelledBy}>
    {props.places.map((place) => (
      <li key={`${place.title_id} ${place.season} ${place.episode_id}`}>
        <PlaceName place={place} isLink />
      </li>
    ))}
  </ul>
);

/** A title and its episode, as in "Show (2001), season 1, episode 2: Name". */
export function PlaceName({ place, isLink = false, isEpisodeOnly = false }: Props) {
  const { title_id, kind, name, year, season, episode, episode_name, episode_id } = place;
  const its =
    season === null
      ? []
      : [season === 0 ? "specials" : `season ${season}`, episode === null ? "" : `episode ${episode}`];
  const of = its.filter(Boolean).join(", ");
  const told = (
    <>
      {!isEpisodeOnly && (
        <>
          <bdi>{name}</bdi>
          {year && ` (${year})`}
        </>
      )}
      {isEpisodeOnly ? of.charAt(0).toUpperCase() + of.slice(1) : of && `, ${of}`}
      {episode_name && (
        <>
          : <bdi>{episode_name}</bdi>
        </>
      )}
    </>
  );
  const open = kind === "series" ? toEpisode(season, episode_id) : "";
  return isLink ? <Link to={`/library/${title_id}${open}`}>{told}</Link> : told;
}
