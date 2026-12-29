import { useQuery } from "@tanstack/react-query";
import { Fragment, type ReactNode } from "react";
import {
  type Lane,
  profilesQuery,
  type ServerSubtitle,
  type SubtitleFile,
  type Track,
  type VideoFile,
} from "../api";
import { Button } from "./Button";
import { FileState } from "./FileState";
import { useSubtitleFinder } from "./FindSubtitle";
import { DownloadsUnderWay, type LaneAnswer, Lanes } from "./Lanes";
import { countedName, type Names } from "./LanguageTag";
import { Mark } from "./Mark";
import { useIsNarrow } from "./narrow";
import { Path } from "./Path";
import { FORMS, isAway, languageFrom, onServer, SERVER_NAMES, WANTS_NONE, whyNoLanguages } from "./reasons";
import {
  ChecksUnread,
  isCheckable,
  TimingCheck,
  type TimingChecks,
  UnlistedChecks,
  useTimingChecks,
} from "./TimingCheck";
import { count, isolated, parted, runningTime, size } from "./text";
import { useWatch } from "./Watch";

interface Props {
  file: VideoFile;
  names: Names;
  lanes: LaneAnswer;
  /** There are several, so that each needs its name. */
  isNamed: boolean;
  onAsked: () => Promise<unknown>;
}

/** All that SubMon knows of one video file and the subtitles in and beside it. */
export function VideoDetails({ file, names, lanes, isNamed, onAsked }: Props) {
  const [folder, name] = parted(file.path);
  const audio = file.tracks.filter(({ kind }) => kind === "audio");
  const { data: profiles = [] } = useQuery(profilesQuery);
  // What is on the page stays, and the next look follows.
  const lookAgain = () => {
    onAsked().catch(() => {});
  };
  const finder = useSubtitleFinder(file, lookAgain);
  const timing = useTimingChecks(file, lookAgain);
  // Its coverage is not kept while its folder is away, and nor is that of a file that is gone.
  const isThere = !isAway(file);
  const whyEmpty = whyNoLanguages(!isThere, file.profile ? [file.profile.id] : [], profiles);
  const wantsNone = whyEmpty === WANTS_NONE && file.languages.length === 0;
  return (
    <section className="video" aria-label={name}>
      {isNamed && (
        <h2>
          <bdi>{name}</bdi>
        </h2>
      )}
      <FileState file={file} onAsked={onAsked} />
      {wantsNone && <p className="state">Its profile asks for no languages.</p>}
      {isThere ? (
        <Lanes file={file} names={names} lanes={lanes} finder={finder} />
      ) : (
        <DownloadsUnderWay finder={finder} names={names} />
      )}
      <div className="split">
        <section>
          <h3>Subtitles of this video</h3>
          <Subtitles
            file={file}
            names={names}
            lanes={lanes.data?.items ?? []}
            hasCounts={isThere}
            isWorkedOut={file.languages.length > 0 || wantsNone}
            timing={timing}
          />
          <UnlistedChecks timing={timing} />
          <ChecksUnread timing={timing} />
        </section>
        <aside>
          <h3>File</h3>
          <dl className="facts">
            {!isNamed && (
              <>
                <dt>Name</dt>
                <dd>
                  <bdi>{name}</bdi>
                </dd>
              </>
            )}
            <dt>Folder</dt>
            <dd>
              <Path>{folder ? `${file.root_path}/${folder}` : file.root_path}</Path>
            </dd>
            <dt>Size</dt>
            <dd>{size(file.size)}</dd>
            {file.duration !== null && (
              <>
                <dt>Length</dt>
                <dd>{runningTime(file.duration)}</dd>
              </>
            )}
            {audio.length > 0 && (
              <>
                <dt>Audio</dt>
                <dd>
                  {audio.map((track) => (
                    <span className="block" key={track.index}>
                      <bdi>{names.of(track.language)}</bdi>, {codecName(track.codec)}
                      {track.commentary && ", commentary"}
                    </span>
                  ))}
                </dd>
              </>
            )}
          </dl>
        </aside>
      </div>
    </section>
  );
}

const CODECS: Record<string, string> = {
  hdmv_pgs_subtitle: "PGS",
  subrip: "SRT",
  mov_text: "MP4",
  dvd_subtitle: "VobSub",
  dvb_subtitle: "DVB",
  webvtt: "WebVTT",
  eac3: "E-AC-3",
  ac3: "AC-3",
  truehd: "TrueHD",
  opus: "Opus",
  vorbis: "Vorbis",
};
const codecName = (codec: string) => CODECS[codec] ?? codec.toUpperCase().replaceAll("_", " ");
const formatOf = (codec: string, isText: boolean | null) =>
  isText === null ? codecName(codec) : `${codecName(codec)}, ${isText ? "text" : "pictures"}`;

interface Subtitle {
  key: string;
  language: string;
  /** Its title or its file. */
  title: ReactNode;
  form: Track["form"];
  where: ReactNode;
  format: string;
  lines: number | undefined;
  knownFrom: string;
  /** The languages of the profile that it satisfies. */
  countsFor: string[];
  mayBeOfAnother: boolean;
  /** Its file, when its times can be compared with the video. */
  checkable: SubtitleFile | undefined;
  /** Of one inside the video, when its text can be watched. */
  track: number | undefined;
  /** What was found out about one that only the media server has. */
  news: string | null;
}

/** Whether a label names this language and no variant of it. Labels of SubMon's own, such as "pob", do not. */
function isWithoutVariant(tag: string | null, language: string) {
  try {
    return tag !== null && Intl.getCanonicalLocales(tag)[0] === language;
  } catch {
    return false;
  }
}

/** That a region is not known only matters where the profile asks for one. */
const nameIn = (names: Names, language: string | null, countsFor: string[]) =>
  language !== null && countsFor.length > 0 ? countedName(names, language) : names.exact(language);

function ofTrack(track: Track, file: VideoFile, names: Names): Subtitle {
  const { index, language, tag, title, form, codec, is_text, is_readable } = track;
  const label = tag ? `The track is labelled “${tag}”` : "The track has no label";
  const [base = "", variant] = language?.split("-") ?? [];
  const countsFor = file.languages
    .filter(({ tracks }) => tracks.includes(index))
    .map((each) => names.of(each.language));
  const isTold = variant && title && isWithoutVariant(tag, base);
  return {
    key: `track ${index}`,
    language: nameIn(names, language, countsFor),
    title: title && <bdi>{title}</bdi>,
    form,
    where: <Mark status="embedded" text="Inside" />,
    format: formatOf(codec, is_text),
    lines: undefined,
    knownFrom: language === null ? label : isTold ? "Track label and title" : "Track label",
    countsFor,
    mayBeOfAnother: false,
    checkable: undefined,
    track: is_readable ? index : undefined,
    news: null,
  };
}

function ofFile(subtitle: SubtitleFile, file: VideoFile, names: Names, lanes: Lane[]): Subtitle {
  const { id, path, language, language_before, form, format, is_text, match } = subtitle;
  const lane = lanes.find(({ subtitle_id }) => subtitle_id === id);
  const countsFor = file.languages
    .filter(({ subtitles }) => subtitles.includes(id))
    .map((each) => names.of(each.language));
  return {
    key: `file ${id}`,
    language: nameIn(names, language ?? language_before, countsFor),
    title: <Path>{parted(path)[1]}</Path>,
    form,
    where: <Mark status="external" text="Beside" />,
    format: formatOf(format, is_text),
    lines: lane?.problem === null ? lane.lines : undefined,
    knownFrom: languageFrom(subtitle, names.exact),
    countsFor,
    mayBeOfAnother: match !== "exact",
    checkable: isCheckable(subtitle) ? subtitle : undefined,
    track: undefined,
    news: null,
  };
}

function ofServer(subtitle: ServerSubtitle, file: VideoFile, names: Names): Subtitle {
  const { id, server, title, format, form, language, tag } = subtitle;
  const countsFor = file.languages
    .filter(({ on_server }) => on_server.includes(id))
    .map((each) => names.of(each.language));
  return {
    key: `server ${id}`,
    language: nameIn(names, language, countsFor),
    title: title && <bdi>{title}</bdi>,
    form,
    where: <Mark status="external" text={`In ${SERVER_NAMES[server]} only`} />,
    format: formatOf(format, true),
    lines: undefined,
    knownFrom: tag ? `${SERVER_NAMES[server]} says “${tag}”` : language ? "Its text" : "Nothing says it",
    countsFor,
    mayBeOfAnother: false,
    checkable: undefined,
    track: undefined,
    news: onServer(subtitle),
  };
}

interface SubtitlesProps {
  file: VideoFile;
  names: Names;
  lanes: Lane[];
  hasCounts: boolean;
  isWorkedOut: boolean;
  timing: TimingChecks;
}

function Subtitles({ file, names, lanes, hasCounts, isWorkedOut, timing }: SubtitlesProps) {
  const isNarrow = useIsNarrow();
  const watch = useWatch();
  const found = [
    ...file.tracks.filter(({ kind }) => kind === "subtitle").map((track) => ofTrack(track, file, names)),
    ...file.subtitles.map((subtitle) => ofFile(subtitle, file, names, lanes)),
    ...file.on_server.map((subtitle) => ofServer(subtitle, file, names)),
  ];
  if (found.length === 0)
    return (
      <p className="quiet">
        {file.state === "ok" ? "There are none." : "None are beside it. What is inside is not known yet."}
      </p>
    );
  const columns = (isNarrow ? 1 : 5) + (hasCounts ? 1 : 0);
  return (
    <table>
      <thead>
        <tr>
          <th scope="col">Language</th>
          {!isNarrow && (
            <>
              <th scope="col">Where</th>
              <th scope="col">Format</th>
              <th scope="col">Lines</th>
              <th scope="col">Language known from</th>
            </>
          )}
          {hasCounts && <th scope="col">Covers</th>}
        </tr>
      </thead>
      <tbody>
        {found.map((each) => {
          const { track } = each;
          const form = each.form && FORMS[each.form];
          return (
            <Fragment key={each.key}>
              <tr>
                <th scope="row">
                  <bdi>{each.language}</bdi>
                  {form && <span className="quiet">, {form.toLowerCase()}</span>}
                  {each.title && <span className="quiet block">{each.title}</span>}
                  {isNarrow && (
                    <span className="quiet block">
                      {each.where} <span className="block">{each.format}</span>
                      <span className="block">{each.knownFrom}</span>
                    </span>
                  )}
                </th>
                {!isNarrow && (
                  <>
                    <td>{each.where}</td>
                    <td>{each.format}</td>
                    <td className="num-facts">{each.lines !== undefined && count(each.lines)}</td>
                    <td className="quiet">{each.knownFrom}</td>
                  </>
                )}
                {hasCounts && (
                  <td className="quiet">
                    {each.mayBeOfAnother
                      ? "Nothing in your profile: it may belong to another video"
                      : each.countsFor.join(", ") ||
                        (isWorkedOut ? "Nothing in your profile" : "Not checked yet")}
                  </td>
                )}
              </tr>
              {each.news && hasCounts && (
                <tr className="below">
                  <td colSpan={columns} className="quiet">
                    {each.news}
                  </td>
                </tr>
              )}
              {each.checkable && hasCounts && (
                <tr className="below">
                  <td colSpan={columns}>
                    <TimingCheck timing={timing} subtitle={each.checkable} />
                  </td>
                </tr>
              )}
              {track !== undefined && hasCounts && (
                <tr className="below">
                  <td colSpan={columns}>
                    <div className="buttons">
                      <Button
                        onClick={() =>
                          watch({ kind: "inside", fileId: file.id, track, language: each.language })
                        }
                      >
                        Watch <span className="hidden">{isolated(each.language)} inside the video</span>
                      </Button>
                    </div>
                  </td>
                </tr>
              )}
            </Fragment>
          );
        })}
      </tbody>
    </table>
  );
}
