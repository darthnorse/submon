import { type KeyboardEvent, type PointerEvent, useRef, useState } from "react";
import type { CoverageHistory } from "../api";
import type { Names } from "./LanguageTag";
import { useIsNarrow } from "./narrow";
import { useSize } from "./size";
import { dayName } from "./text";

interface Line {
  language: string;
  name: string;
  values: Value[];
}
/** Of a day. Null when no video needed the language, and undefined when nothing was recorded. */
type Value = number | null | undefined;

const DAY = 86_400_000;
const numberOf = (day: string) => Date.parse(`${day}T00:00:00Z`) / DAY;
const dayOf = (number: number) => new Date(number * DAY).toISOString().slice(0, 10);

/** The days from the first one that has a record, and a line for each of the `wanted` languages. */
export function linesOf(
  history: CoverageHistory,
  wanted: readonly string[],
  nameOf: (code: string) => string,
) {
  const its = wanted.flatMap((code) => history.languages.filter(({ language }) => language === code));
  const recorded = [...new Set(its.flatMap(({ points }) => points.map(({ day }) => day)))].sort();
  const first = numberOf(recorded[0] ?? history.to);
  const days = Array.from({ length: numberOf(history.to) - first + 1 }, (_, at) => dayOf(first + at));
  const lines = its.map(({ language, points }): Line => {
    const values = new Map(points.map(({ day, percent }) => [day, percent]));
    return { language, name: nameOf(language), values: days.map((day) => values.get(day)) };
  });
  return { days, recorded, lines: lines.filter(({ values }) => values.some((value) => value != null)) };
}

/** From a round number below everything that is shown, up to 100. */
export function axisOf(lines: readonly Line[]) {
  const values = lines.flatMap(({ values }) => values.filter((value) => value != null));
  const least = Math.min(...values, 100);
  const low = least < 40 ? 0 : least < 75 ? 50 * Math.floor(least / 50) : 10 * Math.floor((least - 1) / 10);
  const step = 100 - low > 50 ? 25 : 100 - low > 20 ? 10 : 5;
  const ticks = Array.from({ length: (100 - low) / step + 1 }, (_, at) => low + at * step);
  return { low, ticks };
}

/** Days beside each other that have a value. What is between them is a gap. */
export function runsOf(values: readonly Value[]) {
  const runs: [at: number, value: number][][] = [];
  values.forEach((value, at) => {
    if (value == null) return;
    if (at > 0 && values[at - 1] != null) runs.at(-1)?.push([at, value]);
    else runs.push([[at, value]]);
  });
  return runs;
}

/** Moves places that are nearer than `apart` away from each other, as little as is needed, up to `end`. */
export function spread(places: readonly number[], apart: number, end: number) {
  const order = places.map((_, at) => at).sort((a, b) => (places[a] ?? 0) - (places[b] ?? 0));
  const moved = [...places];
  let least = Number.NEGATIVE_INFINITY;
  for (const at of order) {
    moved[at] = Math.max(moved[at] ?? 0, least);
    least = (moved[at] ?? 0) + apart;
  }
  let most = end;
  for (const at of order.reverse()) {
    moved[at] = Math.min(moved[at] ?? 0, most);
    most = (moved[at] ?? 0) - apart;
  }
  return moved;
}

/** The statuses own the colors, so lines differ in their dashes. */
const DASHES = [undefined, "7 4", "2 4", "12 4 2 4"];
/** More lines than this cannot be told apart, and have a row each. */
const MOST_TOGETHER = DASHES.length;

const said = (value: Value) =>
  value === undefined ? "not recorded" : value === null ? "not needed" : `${value}%`;
/** What the picture shows until a day is chosen. */
const LAST_RECORDED = "Last recorded";
const short = (day: string) => dayName(day, { day: "numeric", month: "short" });

interface Props {
  days: readonly string[];
  lines: readonly Line[];
}

/** How the coverage changed, for each day and language. */
export function HistoryChart({ days, lines }: Props) {
  const [chosen, setChosen] = useState<number | null>(null);
  const isNarrow = useIsNarrow();
  const last = days.length - 1;
  const at = chosen === null ? null : Math.min(chosen, last);
  const { low } = axisOf(lines);
  const spoken = lines.map((line) => `${line.name} ${said(at === null ? latestOf(line) : line.values[at])}`);

  function onKeyDown(event: KeyboardEvent) {
    const now = at ?? last;
    const to = {
      ArrowLeft: now - 1,
      ArrowDown: now - 1,
      ArrowRight: now + 1,
      ArrowUp: now + 1,
      PageDown: now - 7,
      PageUp: now + 7,
      Home: 0,
      End: last,
    }[event.key];
    if (event.key === "Escape") return setChosen(null);
    if (to === undefined) return;
    event.preventDefault();
    setChosen(Math.max(0, Math.min(last, to)));
  }

  function onPoint(event: PointerEvent<HTMLElement>) {
    const plot = event.currentTarget.querySelector(".over-days")?.getBoundingClientRect();
    if (!plot || plot.width === 0) return;
    const share = (event.clientX - plot.left) / plot.width;
    setChosen(Math.max(0, Math.min(last, Math.round(share * last))));
  }

  const Shown = isNarrow || lines.length > MOST_TOGETHER ? Rows : Together;
  return (
    <div className="chart">
      <div
        role="slider"
        tabIndex={0}
        aria-label="Coverage on a day"
        aria-valuemin={0}
        aria-valuemax={last}
        aria-valuenow={at ?? last}
        aria-valuetext={`${at === null ? LAST_RECORDED : dayName(days[at] ?? "")}: ${spoken.join(", ")}`}
        onKeyDown={onKeyDown}
        onFocus={() => setChosen((now) => now ?? last)}
        onBlur={() => setChosen(null)}
        onPointerDown={onPoint}
        onPointerMove={(event) => event.pointerType === "mouse" && onPoint(event)}
        onPointerLeave={(event) => {
          if (event.pointerType === "mouse" && document.activeElement !== event.currentTarget)
            setChosen(null);
        }}
      >
        <Shown days={days} lines={lines} at={at} />
      </div>
      {low > 0 && <p className="quiet">The scale begins at {low}%, not at 0.</p>}
      <AsTable days={days} lines={lines} />
    </div>
  );
}

interface ShownProps extends Props {
  /** The place of the chosen day. */
  at: number | null;
}

interface Drawing {
  x: (at: number) => number;
  y: (value: number) => number;
}

function Curve({ line, dash, x, y }: { line: Line; dash: string | undefined } & Drawing) {
  return runsOf(line.values).map((run) => {
    const [[at, value] = [0, 0]] = run;
    if (run.length === 1) return <circle key={at} className="point" cx={x(at)} cy={y(value)} r="2.5" />;
    const points = run.map(([at, value]) => `${x(at).toFixed(1)},${y(value).toFixed(1)}`).join(" ");
    return <polyline key={at} className="line" points={points} strokeDasharray={dash} />;
  });
}

/** What was recorded last, which can be that no video needs the language. */
const latestOf = ({ values }: Line) => values.findLast((value) => value !== undefined);
/** Where the line ends. */
const lastOf = ({ values }: Line) => {
  const at = values.findLastIndex((value) => value != null);
  return { at, value: values[at] ?? 0 };
};

/** All lines in one picture, with their names where they end. */
function Together({ days, lines, at }: ShownProps) {
  const frame = useRef<HTMLDivElement>(null);
  const { width, rem } = useSize(frame);
  const { low, ticks } = axisOf(lines);
  const last = days.length - 1;
  const [height, left, right, top] = [14 * rem, 2.9 * rem, 1.4 * rem, 0.6 * rem];
  const x = (day: number) => left + (day / Math.max(last, 1)) * (width - left - right);
  const y = (value: number) => top + ((100 - value) / (100 - low)) * (height - 2 * top);
  const ends = lines.map(lastOf);
  const labels = spread(
    ends.map(({ value }) => y(value)),
    1.4 * rem,
    height - top,
  );
  const isLate = at !== null && at > last / 2;
  return (
    <div className="together">
      <div ref={frame}>
        <svg width={width} height={height} aria-hidden="true">
          {ticks.map((tick) => (
            <g key={tick}>
              <line className="grid" x1={left} x2={width - right} y1={y(tick)} y2={y(tick)} />
              <text x={left - 0.5 * rem} y={y(tick) + 0.3 * rem} textAnchor="end">
                {tick}%
              </text>
            </g>
          ))}
          {at !== null && <line className="day-line" x1={x(at)} x2={x(at)} y1={top} y2={height - top} />}
          {lines.map((line, place) => (
            <g key={line.language}>
              <Curve line={line} dash={DASHES[place]} x={x} y={y} />
              <Mark at={at ?? ends[place]?.at ?? last} line={line} x={x} y={y} />
              <line
                className="leader"
                x1={x(ends[place]?.at ?? last) + 6}
                y1={y(ends[place]?.value ?? 0)}
                x2={width}
                y2={labels[place]}
              />
            </g>
          ))}
        </svg>
        <div className="over-days" style={{ marginInline: `${left}px ${right}px` }}>
          <Dates days={days} />
          {at !== null && (
            <div
              className="told"
              style={{
                [isLate ? "right" : "left"]:
                  `calc(${isLate ? 100 - (at / last) * 100 : (at / Math.max(last, 1)) * 100}% + 12px)`,
              }}
            >
              <b>{dayName(days[at] ?? "")}</b>
              {lines.map(({ language, name, values }, place) => (
                <span key={language}>
                  <Key dash={DASHES[place]} />
                  <b>{said(values[at])}</b> <bdi>{name}</bdi>
                </span>
              ))}
            </div>
          )}
        </div>
      </div>
      <div className="ends">
        {lines.map((line, place) => (
          <span key={line.language} style={{ translate: `0 calc(${labels[place]}px - 50%)` }}>
            <Key dash={DASHES[place]} />
            <bdi>{line.name}</bdi> <b>{said(latestOf(line))}</b>
          </span>
        ))}
      </div>
    </div>
  );
}

function Mark({ at, line, x, y }: { at: number; line: Line } & Drawing) {
  const value = line.values[at];
  return value == null ? null : <circle className="mark-at" cx={x(at)} cy={y(value)} r="4" />;
}

const Key = ({ dash }: { dash: string | undefined }) => (
  <svg className="key" width="26" height="8" aria-hidden="true">
    <line className="line" x1="1" x2="25" y1="4" y2="4" strokeDasharray={dash} />
  </svg>
);

/** The days end with today, as the server counts them. */
const Dates = ({ days }: { days: readonly string[] }) => (
  <p className="dates">
    <span>{short(days[0] ?? "")}</span>
    <span>Today</span>
  </p>
);

/** One small picture for each language, all with the same scale. */
function Rows({ days, lines, at }: ShownProps) {
  const frame = useRef<HTMLDivElement>(null);
  const { width, rem } = useSize(frame);
  const { low } = axisOf(lines);
  const last = days.length - 1;
  const height = 2.4 * rem;
  const x = (day: number) => 5 + (day / Math.max(last, 1)) * (width - 10);
  const y = (value: number) => 5 + ((100 - value) / (100 - low)) * (height - 10);
  return (
    <div className="in-rows">
      <p className="on-day">
        {at === null
          ? LAST_RECORDED
          : dayName(days[at] ?? "", { weekday: "short", day: "numeric", month: "long" })}
      </p>
      {lines.map((line, place) => (
        <div className="in-row" key={line.language}>
          <bdi>{line.name}</bdi>
          <div className={place === 0 ? "over-days" : undefined} ref={place === 0 ? frame : undefined}>
            <svg width={width} height={height} aria-hidden="true">
              {[low, 100].map((tick) => (
                <line key={tick} className="grid" x1={0} x2={width} y1={y(tick)} y2={y(tick)} />
              ))}
              {at !== null && <line className="day-line" x1={x(at)} x2={x(at)} y1={0} y2={height} />}
              <Curve line={line} dash={undefined} x={x} y={y} />
              <Mark at={at ?? lastOf(line).at} line={line} x={x} y={y} />
            </svg>
          </div>
          <b className="num">{said(at === null ? latestOf(line) : line.values[at])}</b>
        </div>
      ))}
      <div className="in-row">
        <span />
        <Dates days={days} />
        <span />
      </div>
    </div>
  );
}

function AsTable({ days, lines }: Props) {
  const [isOpen, setIsOpen] = useState(false);
  return (
    <details onToggle={({ currentTarget }) => setIsOpen(currentTarget.open)}>
      <summary>As a table</summary>
      {isOpen && (
        // biome-ignore lint/a11y/noNoninteractiveTabindex: What scrolls must be reached by keyboard.
        <section className="scrolls" tabIndex={0} aria-label="Coverage by day">
          <table>
            <thead>
              <tr>
                <th scope="col">Day</th>
                {lines.map(({ language, name }) => (
                  <th scope="col" className="num" key={language}>
                    {name}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {days
                .map((day, at) => (
                  <tr key={day}>
                    <th scope="row">{dayName(day, { day: "numeric", month: "short", year: "numeric" })}</th>
                    {lines.map(({ language, values }) => (
                      <td className="num" key={language}>
                        {said(values[at])}
                      </td>
                    ))}
                  </tr>
                ))
                .reverse()}
            </tbody>
          </table>
        </section>
      )}
    </details>
  );
}

/** Whether there is enough for a chart. A single day is no history. */
export function hasLines(history: CoverageHistory, wanted: readonly string[]) {
  const { recorded, lines } = linesOf(history, wanted, (code) => code);
  return recorded.length >= 2 && lines.length > 0;
}

interface HistoryProps {
  history: CoverageHistory;
  /** The languages in the order of the overview. Others are not wanted any more. */
  wanted: readonly string[];
  names: Names;
  /** Whether the folder of some videos is not available. No day is recorded then. */
  isAway: boolean;
  /** Whether every folder was read to its end once. The day itself is recorded some minutes later. */
  isRead: boolean;
  /** Whether a longer period has enough days. */
  hasOlder: boolean;
}

/** The chart, or why there is none. */
export function History({ history, wanted, names, isAway, isRead, hasOlder }: HistoryProps) {
  const { days, recorded, lines } = linesOf(history, wanted, names.of);
  if (hasLines(history, wanted)) return <HistoryChart days={days} lines={lines} />;
  if (hasOlder) return <p>Fewer than two days were recorded in this period. A longer one has more.</p>;
  if (isAway) return <p>Nothing is recorded while a folder is not available.</p>;
  if (wanted.length === 0) return <p>Starts once a language is wanted.</p>;
  if (recorded.length === 0 && !isRead) return <p>Starts once your library has been read.</p>;
  return <p>Starts tomorrow.</p>;
}
