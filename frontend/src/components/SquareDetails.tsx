import { useQuery } from "@tanstack/react-query";
import { Fragment } from "react";
import { Link } from "react-router";
import { type Title, titleQuery } from "../api";
import { Failure } from "./Failure";
import { LanguageMark, type LanguageState, type Names } from "./LanguageTag";
import { withReason } from "./reasons";
import type { Square } from "./squares";

/** What the page of the title knows of this video. */
function knownOf({ seasons, unnumbered, files, languages, kind }: Title, { episode, file }: Square) {
  if (kind === "movie") return languages.map((state) => withReason(state, files));
  const its =
    episode === null
      ? unnumbered.find(({ file_ids }) => file_ids.some((id) => id === file))
      : seasons.flatMap(({ episodes }) => episodes).find(({ id }) => id === episode);
  const videos = files.filter(({ id }) => its?.file_ids.includes(id));
  return its?.languages.map((state) => withReason(state, videos)) ?? [];
}

interface Props {
  square: Square;
  /** The one that the squares are about. */
  language: string;
  names: Names;
}

/** The status of one video in each language, with the reason, and the way to its page. */
export function SquareDetails({ square, language, names }: Props) {
  // The page of a long show is over a megabyte, so that it serves for the next squares too.
  const { data, error, refetch } = useQuery({ ...titleQuery(square.title), staleTime: 60_000 });
  const known = data ? knownOf(data, square) : [];
  const shown: LanguageState = { language, required: true, status: square.status };
  const first = known.find((each) => each.language === language && each.status === square.status) ?? shown;
  const others = known.filter((each) => each.language !== language);
  return (
    <div className="square-details">
      <dl className="facts">
        {[first, ...others].map((state) => (
          <Fragment key={state.language}>
            <dt>
              <bdi>{names.of(state.language)}</bdi>
            </dt>
            <dd>
              <LanguageMark state={state} />
              {state.why && <span className="quiet block">{state.why}</span>}
            </dd>
          </Fragment>
        ))}
      </dl>
      {!data && !error && <p className="quiet">Loading the rest…</p>}
      {error && !data && <Failure problem={error} onRetry={refetch} />}
      <p>
        <Link to={square.to}>Open the {square.is}</Link>
      </p>
    </div>
  );
}
