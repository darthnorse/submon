import { useRef } from "react";
import { Link } from "react-router";
import type { CoveredLanguage, MediaKind, Scope } from "../api";
import type { Names } from "./LanguageTag";
import { STATUS_TEXTS } from "./Mark";
import { useSize } from "./size";
import { count } from "./text";

export const SEGMENTS = ["embedded", "external", "missing", "unknown"] as const;
type Segment = (typeof SEGMENTS)[number];

const KINDS: readonly (readonly [MediaKind, string])[] = [
  ["movie", "Movies"],
  ["series", "Series"],
];

const neededIn = (counts: Record<Segment, number>) =>
  SEGMENTS.reduce((sum, segment) => sum + counts[segment], 0);

interface Props {
  language: CoveredLanguage;
  names: Names;
  scope: Scope;
  /** Whether nothing was left out, so that no number means no need. */
  isAll: boolean;
}

/** How much of the library has subtitles in a language. Movies and series have a bar each, as the library
 * lists them apart: the list behind a segment has exactly as many as the segment says. */
export function LanguageBar({ language, names, scope, isAll }: Props) {
  const name = names.of(language.language);
  const kinds = KINDS.filter(([kind]) => neededIn(language[kind]) > 0);
  return (
    <li className="covered">
      <h3>
        <bdi>{name}</bdi> {language.percent !== null && <strong>{language.percent}%</strong>}
      </h3>
      {kinds.length === 0 && (
        <p className="quiet">{isAll ? "No video needs it." : "No video was counted yet."}</p>
      )}
      {kinds.map(([kind, text]) => (
        <Bar
          key={kind}
          label={text}
          counts={language[kind]}
          named={(segment) => `${name}, ${text.toLowerCase()}: ${count(language[kind][segment])} ${segment}`}
          listOf={(segment) => {
            const query = new URLSearchParams({ kind, show: segment, lang: language.language });
            if (scope.profile) query.set("profile", `${scope.profile}`);
            return `/library?${query}`;
          }}
        />
      ))}
    </li>
  );
}

interface BarProps {
  label: string;
  counts: CoveredLanguage[MediaKind];
  named: (segment: Segment) => string;
  listOf: (segment: Segment) => string;
}

/** Between two segments, as in styles.css. */
const GAP = 2;
/** Less than this nobody hits, neither with a finger nor with a mouse. */
const LEAST_TARGET = 24;

function Bar({ label, counts, named, listOf }: BarProps) {
  const stack = useRef<HTMLDivElement>(null);
  const { width, rem } = useSize(stack);
  const shown = SEGMENTS.filter((segment) => counts[segment] > 0);
  const room = width - GAP * (shown.length - 1);
  const widthOf = (segment: Segment) => (room * counts[segment]) / neededIn(counts);
  const fits = (segment: Segment) => {
    const digits = count(counts[segment]).length;
    return widthOf(segment) >= Math.max(LEAST_TARGET, (digits * 0.56 + 0.8) * rem);
  };
  const beside = shown.filter((segment) => !fits(segment));
  return (
    <div className="part-of">
      <p>
        {label} <span className="quiet">{counts.percent}%</span>
      </p>
      <div className="stack" ref={stack}>
        {shown.map((segment) => {
          const look = { className: `is-${segment}`, style: { flexGrow: counts[segment] } };
          if (fits(segment))
            return (
              <Link
                key={segment}
                {...look}
                to={listOf(segment)}
                aria-label={named(segment)}
                title={STATUS_TEXTS[segment]}
              >
                {count(counts[segment])}
              </Link>
            );
          // Its number is a link below the bar, for the keyboard too.
          return widthOf(segment) < LEAST_TARGET ? (
            <span key={segment} {...look} />
          ) : (
            <Link key={segment} {...look} to={listOf(segment)} tabIndex={-1} aria-hidden="true" />
          );
        })}
      </div>
      {beside.length > 0 && (
        <p className="beside">
          {beside.map((segment) => (
            <Link key={segment} to={listOf(segment)} aria-label={named(segment)}>
              <i className={`shape-${segment}`} aria-hidden="true" /> {count(counts[segment])} {segment}
            </Link>
          ))}
        </p>
      )}
    </div>
  );
}
