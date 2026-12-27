import { type UseQueryResult, useQuery } from "@tanstack/react-query";
import { type FileLanguage, type Lane, lanesQuery, type SubtitleFile, type VideoFile } from "../api";
import { Button } from "./Button";
import { Failure } from "./Failure";
import type { Names } from "./LanguageTag";
import { Mark, type Status } from "./Mark";
import { FORMS, isAway, LANE_PROBLEMS, whyNot } from "./reasons";
import { clock, count, plural } from "./text";

export type LaneAnswer = Pick<
  UseQueryResult<{ items: Lane[]; total: number }>,
  "data" | "error" | "isFetching" | "refetch"
>;

/** The lines of the text subtitles of these files of a title, or of only one of its files. */
export function useLanes(title: number, files: readonly VideoFile[], file?: number): LaneAnswer {
  const texts = files
    .filter((each) => !isAway(each))
    .flatMap(({ subtitles }) => subtitles.filter(({ is_text, match }) => is_text && match === "exact"));
  return useQuery({
    ...lanesQuery(title, texts.map((each) => `${each.id} ${each.state}`).join(), file),
    enabled: texts.length > 0,
  });
}

interface Row {
  key: string;
  name: string;
  status: Status;
  isOptional: boolean;
  /** Either a file whose lines are drawn, or what stands in place of them. */
  subtitle?: SubtitleFile;
  text?: string;
}

const inside = (isPicture: boolean) => (isPicture ? "Inside the video, as pictures" : "Inside the video");

/** What stands for one wanted language: every file that satisfies it, and one row for all that is inside. */
function rowsOf(language: FileLanguage, file: VideoFile, names: Names): Row[] {
  const { status, required, choice, tracks, subtitles } = language;
  const row = { name: names.exact(choice ?? language.language), isOptional: !required };
  const key = `${language.language} ${required}`;
  if (status === "not_needed") {
    const audio = file.tracks.filter(({ index }) => tracks.includes(index));
    const spoken = [...new Set(audio.map((track) => names.of(track.language)))].join(", ");
    const text = spoken ? `Not needed: the audio is ${spoken}` : "Not needed";
    return [{ ...row, key, status, name: names.of(language.language), text }];
  }
  if (status === "missing" || status === "unknown")
    return [{ ...row, key, status, name: names.of(language.language), text: whyNot(language, file) ?? "" }];
  const embedded = file.tracks.filter(({ index }) => tracks.includes(index));
  const beside = file.subtitles.filter(({ id }) => subtitles.includes(id));
  const rows: Row[] = beside.map((subtitle) => ({
    ...row,
    key: `${key} ${subtitle.id}`,
    status: "external",
    ...(subtitle.is_text ? { subtitle } : { text: "Beside the video, as pictures" }),
  }));
  if (embedded.length > 0)
    rows.unshift({
      ...row,
      key,
      status: "embedded",
      text: inside(embedded.every(({ is_text }) => is_text === false)),
    });
  // For a moment after a change it is known that it is there, but not where.
  if (rows.length === 0)
    rows.push({ ...row, key, status, text: status === "external" ? "Beside the video" : inside(false) });
  return rows;
}

/** Text files that nobody asks for, or whose language is not known. */
const others = (file: VideoFile, names: Names): Row[] =>
  file.subtitles
    .filter(({ id, is_text, match }) => {
      const isUsed = file.languages.some(({ subtitles }) => subtitles.includes(id));
      return is_text && match === "exact" && !isUsed;
    })
    .map((subtitle) => ({
      key: `file ${subtitle.id}`,
      name: names.exact(subtitle.language),
      status: subtitle.language === null ? "unknown" : "external",
      isOptional: false,
      subtitle,
    }));

interface Props {
  file: VideoFile;
  names: Names;
  lanes: LaneAnswer;
}

/** When there is something to read, for each language along the running time. */
export function Lanes({ file, names, lanes }: Props) {
  const rows = [...file.languages.flatMap((each) => rowsOf(each, file, names)), ...others(file, names)];
  if (rows.length === 0) return null;
  const laneOf = ({ id }: SubtitleFile) => lanes.data?.items.find(({ subtitle_id }) => subtitle_id === id);
  const lastLines = rows.map(({ subtitle }) => (subtitle && laneOf(subtitle)?.cues.at(-1)?.[1]) || 0);
  const end = Math.max(file.duration ?? 0, ...lastLines);
  const isDrawn = lastLines.some((last) => last > 0);

  return (
    <div className="lanes">
      {lanes.error && !lanes.data && <Failure problem={lanes.error} onRetry={lanes.refetch} />}
      {isDrawn && (
        <p className="quiet">
          The bars show when there is text on screen, from the start of the video to its end.
        </p>
      )}
      <ul aria-label="Subtitles along the running time">
        {rows.map(({ key, name, status, isOptional, subtitle, text }) => (
          <li className="lane-row" key={key}>
            <div className="lane-name">
              <b>
                <bdi>{name}</bdi>
              </b>
              <Mark status={status} isOptional={isOptional && status === "missing"} />
              {subtitle && FORMS[subtitle.form] && <span className="quiet">{FORMS[subtitle.form]}</span>}
            </div>
            {subtitle ? (
              <Drawn lane={laneOf(subtitle)} name={name} status={status} end={end} lanes={lanes} />
            ) : (
              <div className={`hole is-${isOptional && status === "missing" ? "optional" : status}`}>
                {text}
              </div>
            )}
          </li>
        ))}
      </ul>
      {isDrawn && <Axis end={end} />}
    </div>
  );
}

interface DrawnProps {
  lane: Lane | undefined;
  name: string;
  status: Status;
  end: number;
  lanes: LaneAnswer;
}

function Drawn({ lane, name, status, end, lanes }: DrawnProps) {
  if (!lane) {
    if (lanes.data)
      return <div className="hole">Not shown: SubMon draws the first {lanes.data.items.length}</div>;
    return <div className="hole">{lanes.isFetching ? "Reading…" : "Not read"}</div>;
  }
  if (lane.problem)
    return (
      <div className="hole">
        {LANE_PROBLEMS[lane.problem]}
        {lane.problem === "too_slow" && (
          <Button busy={lanes.isFetching} waiting="Reading…" onClick={() => lanes.refetch()}>
            Try again
          </Button>
        )}
      </div>
    );
  const first = lane.cues[0];
  const last = lane.cues.at(-1);
  if (!first || !last) return <div className="hole">There are no lines in this file.</div>;
  const spoken = `${name}: ${plural(lane.lines, "line")} from ${clock(first[0])} to ${clock(last[1])}`;
  return (
    <div>
      <svg
        className={`lane is-${status}`}
        viewBox={`0 0 ${end} 10`}
        preserveAspectRatio="none"
        role="img"
        aria-label={spoken}
      >
        <path d={lane.cues.map(([from, to]) => `M${from} 0H${to}V10H${from}z`).join("")} />
      </svg>
      {!lane.complete && (
        <p className="quiet">
          Drawn until {clock(last[1])}. The file has {count(lane.lines)} lines.
        </p>
      )}
    </div>
  );
}

const STEPS = [5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 14_400, 43_200, 86_400];

function Axis({ end }: { end: number }) {
  const step = STEPS.find((each) => end / each <= 6) ?? end / 6;
  const places = Array.from({ length: Math.floor(end / step) + 1 }, (_, place) => place * step);
  return (
    <div className="lane-row axis" aria-hidden="true">
      <span />
      <div>
        {places
          // The last one would go beyond the edge.
          .filter((place) => place <= end * 0.96)
          .map((place) => (
            <span key={place} style={{ left: `${(place / end) * 100}%` }}>
              {clock(place)}
            </span>
          ))}
      </div>
    </div>
  );
}
