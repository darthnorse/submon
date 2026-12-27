import { Fragment } from "react";
import { Link } from "react-router";
import type { ListedTitle } from "../api";
import { LanguageMark, type Names } from "./LanguageTag";
import { Path } from "./Path";
import { pageOf, statesOf } from "./TitleTable";
import { count, plural, runningTime } from "./text";

interface Props {
  title: ListedTitle;
  names: Names;
  whyEmpty: (title: ListedTitle) => string;
  /** Not after a reload that no longer has it. */
  isListed: boolean;
}

/** What the list knows of the chosen title. */
export function Inspector({ title, names, whyEmpty, isListed }: Props) {
  const { kind, year, videos, unread, away, duration, audio, languages, folders, matching } = title;
  const length = kind === "series" ? plural(videos, "episode") : duration && runningTime(duration);
  return (
    <aside aria-label="Selected title">
      <div className="inspector">
        <h2>
          <Link to={pageOf(title)}>
            <bdi>{title.name}</bdi>
          </Link>
        </h2>
        <p className="quiet">{[year, length].filter(Boolean).join(", ")}</p>
        {!isListed && <p>It is no longer in this list.</p>}
        {matching < videos && (
          <p>
            {count(matching)} of its {count(videos)} episodes {matching === 1 ? "matches" : "match"}
          </p>
        )}
        {kind === "series" && unread > 0 && (
          <p>
            {count(unread)} of its {count(videos)} episodes {unread === 1 ? "was" : "were"} not read yet
          </p>
        )}
        {kind === "series" && away > 0 && (
          <p>
            {count(away)} of its {count(videos)} episodes {away === 1 ? "is" : "are"} in a folder that is not
            available
          </p>
        )}
        <dl className="facts">
          {statesOf(title).map((state) => (
            <Fragment key={`${state.language} ${state.required}`}>
              <dt>
                <bdi>{names.of(state.language)}</bdi>
              </dt>
              <dd>
                <LanguageMark state={state} />
              </dd>
            </Fragment>
          ))}
          {languages.length === 0 && (
            <>
              <dt>Subtitles</dt>
              <dd>{whyEmpty(title)}</dd>
            </>
          )}
          {audio.length > 0 && (
            <>
              <dt>Audio</dt>
              <dd>
                <NameList codes={audio} names={names} />
              </dd>
            </>
          )}
        </dl>
        <h3>{folders.length === 1 ? "Folder" : "Folders"}</h3>
        {folders.map((folder) => (
          <p key={folder}>
            <Path>{folder}</Path>
          </p>
        ))}
      </div>
    </aside>
  );
}

/** Each name keeps its own direction beside the others. */
export function NameList({ codes, names }: { codes: readonly (string | null)[]; names: Names }) {
  return codes.map((code, place) => (
    <Fragment key={code}>
      {place > 0 && ", "}
      <bdi>{names.of(code)}</bdi>
    </Fragment>
  ));
}
