import { Fragment } from "react";
import { Link } from "react-router";
import type { ListedTitle } from "../api";
import { LanguageMark, type Names } from "./LanguageTag";
import { Path } from "./Path";
import { pageOf } from "./TitleTable";
import { count, plural, runningTime } from "./text";

/** What the list knows of the chosen title. */
export function Inspector({ title, names }: { title: ListedTitle; names: Names }) {
  const { kind, year, videos, duration, audio, languages, folders, matching } = title;
  const length = kind === "series" ? plural(videos, "episode") : duration && runningTime(duration);
  return (
    <aside className="inspector" aria-label="Selected title">
      <h2>
        <Link to={pageOf(title)}>
          <bdi>{title.name}</bdi>
        </Link>
      </h2>
      <p className="quiet">{[year, length].filter(Boolean).join(", ")}</p>
      {matching < videos && (
        <p>
          {count(matching)} of its {count(videos)} episodes {matching === 1 ? "matches" : "match"}
        </p>
      )}
      <dl className="facts">
        {languages.map((state) => (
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
            <dd>Not checked yet</dd>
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
