import { useQuery } from "@tanstack/react-query";
import { Fragment, type ReactNode } from "react";
import { Link } from "react-router";
import { forgetCoverage, type ListedTitle, titleQuery, type VideoFile } from "../api";
import {
  DownloadsUnread,
  FindSubtitle,
  newsOf,
  SearchButton,
  SearchObstacle,
  useSubtitleFinder,
} from "./FindSubtitle";
import { LanguageMark, type LanguageState, type Names } from "./LanguageTag";
import { Path } from "./Path";
import { isAway } from "./reasons";
import { useSettled } from "./settled";
import { ChecksUnread, isCheckable, TimingCheck, UnlistedChecks, useTimingChecks } from "./TimingCheck";
import { pageOf, statesOf } from "./TitleTable";
import { count, parted, plural, runningTime } from "./text";

/** Whoever goes through the list with an arrow key asks nothing of the titles on the way. */
const RESTS = 250;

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
  const isResting = useSettled(title.id, RESTS) === title.id;
  const length = kind === "series" ? plural(videos, "episode") : duration && runningTime(duration);
  const audioRows = audio.length > 0 && (
    <>
      <dt>Audio</dt>
      <dd>
        <NameList codes={audio} names={names} />
      </dd>
    </>
  );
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
        {kind === "movie" && title.file_count === 1 && away === 0 && languages.length > 0 ? (
          <Movie key={title.id} title={title} names={names} isResting={isResting}>
            {audioRows}
          </Movie>
        ) : (
          <dl className="facts">
            {statesOf(title).map((state) => (
              <LanguageRow key={rowKey(state)} state={state} names={names} />
            ))}
            {languages.length === 0 && (
              <>
                <dt>Subtitles</dt>
                <dd>{whyEmpty(title)}</dd>
              </>
            )}
            {audioRows}
          </dl>
        )}
        {kind === "movie" && title.file_count > 1 && languages.some(({ missing }) => missing > 0) && (
          <p>
            It has {count(title.file_count)} files. <Link to={pageOf(title)}>Open it</Link> to search for what
            is missing.
          </p>
        )}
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

const rowKey = ({ language, required }: LanguageState) => `${language} ${required}`;

interface RowProps {
  state: LanguageState;
  names: Names;
  children?: ReactNode;
}

const LanguageRow = ({ state, names, children }: RowProps) => (
  <>
    <dt>
      <bdi>{names.of(state.language)}</bdi>
    </dt>
    <dd>
      <LanguageMark state={state} />
      {children}
    </dd>
  </>
);

interface MovieProps {
  title: ListedTitle;
  names: Names;
  /** The owner stays with it. */
  isResting: boolean;
  children: ReactNode;
}

/** The languages of a movie with one file, once that is loaded with the search for what it lacks. */
function Movie({ title, names, isResting, children }: MovieProps) {
  const { data } = useQuery({ ...titleQuery(title.id), enabled: isResting });
  const [file, ...others] = data?.files ?? [];
  if (file && others.length === 0 && !isAway(file) && file.languages.length > 0)
    return (
      <Searchable key={file.id} file={file} names={names}>
        {children}
      </Searchable>
    );
  return (
    <dl className="facts">
      {statesOf(title).map((state) => (
        <LanguageRow key={rowKey(state)} state={state} names={names} />
      ))}
      {children}
    </dl>
  );
}

/** Coverage is worked out soon after a file has come or gone, and nothing tells when. */
const SETTLES = [1_500, 5_000];

interface SearchableProps extends Omit<MovieProps, "title" | "isResting"> {
  file: VideoFile;
}

/** What it has is told as its file knows it, as the list can have left the movie out meanwhile. */
function Searchable({ file, names, children }: SearchableProps) {
  const lookAgain = () => {
    for (const wait of SETTLES) setTimeout(forgetCoverage, wait);
  };
  const finder = useSubtitleFinder(file, lookAgain);
  const timing = useTimingChecks(file, lookAgain);
  const checkable = file.subtitles.filter(isCheckable);
  return (
    <>
      <dl className="facts">
        {file.languages.map(({ language, required, status }) => {
          const state = { language, required, status, isUnread: file.state === "pending" };
          return (
            <LanguageRow key={rowKey(state)} state={state} names={names}>
              <SearchButton finder={finder} language={language} names={names} />
            </LanguageRow>
          );
        })}
        {children}
      </dl>
      <SearchObstacle finder={finder} />
      <DownloadsUnread finder={finder} />
      {newsOf(finder).map((language) => (
        <div className="finding" key={language}>
          <FindSubtitle finder={finder} language={language} names={names} />
        </div>
      ))}
      {checkable.length + timing.unlisted.length > 0 && (
        <section className="checked-files">
          <h3>Subtitles beside the video</h3>
          {checkable.length > 0 && (
            <ul>
              {checkable.map((subtitle) => (
                <li key={subtitle.id}>
                  <Path>{parted(subtitle.path)[1]}</Path>
                  <TimingCheck timing={timing} subtitle={subtitle} />
                </li>
              ))}
            </ul>
          )}
          <UnlistedChecks timing={timing} />
        </section>
      )}
      <ChecksUnread timing={timing} />
    </>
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
