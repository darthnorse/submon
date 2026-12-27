import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { type Language, type ListedTitle, languagesQuery } from "../api";
import { Mark, STATUS_TEXTS, type Status } from "./Mark";
import { count } from "./text";

type Counts = Omit<ListedTitle["languages"][number], "language" | "required" | "status" | "percent">;
/** One language of one video, or of a title with the numbers of its videos. */
export type LanguageState = {
  language: string;
  required: boolean;
  /** Null when it is about several videos. */
  status: Status | null;
  /** The video waits to be read, which is why a language is unknown. */
  isUnread?: boolean;
  /** Why it is not there, in a sentence. */
  why?: string;
} & Partial<Counts>;

export interface Names {
  /** Null is a language that is not known. */
  of: (code: string | null) => string;
  /** For what a file holds: one without a region is told apart from the variants of its language. */
  exact: (code: string | null) => string;
  /** The code of a language for the name of a file. */
  inFileName: (code: string) => string | undefined;
}

/** Undefined until they are loaded. When they cannot be, the codes stand for them. */
export function useLanguageNames(): Names | undefined {
  const { data, error } = useQuery({ ...languagesQuery, staleTime: Number.POSITIVE_INFINITY });
  const hasEnded = data !== undefined || error !== null;
  return useMemo(() => (hasEnded ? namesFrom(data) : undefined), [data, hasEnded]);
}

function namesFrom(data: Language[] | undefined): Names {
  const languages = new Map(data?.map(({ code, name }) => [code, name]));
  const variants = new Map(data?.flatMap((each) => each.variants.map(({ code, name }) => [code, name])));
  const first =
    (...maps: ReadonlyMap<string, string>[]) =>
    (code: string | null) => {
      if (code === null) return "Unknown language";
      return maps.map((map) => map.get(code)).find((name) => name !== undefined) ?? code;
    };
  const nameCodes = new Map(data?.map(({ code, name_code }) => [code, name_code]));
  return {
    of: first(languages, variants),
    exact: first(variants, languages),
    inFileName: (code) => nameCodes.get(code),
  };
}

export const SPOKEN: Record<Status, string> = {
  embedded: "embedded",
  external: "external",
  both: "embedded and external",
  missing: "missing",
  unknown: "unknown",
  not_needed: "not needed",
};

interface Look {
  look: Status;
  text: string;
  spoken: (name: string) => string;
}

/** How a language stands, in one way for every page. */
export function stateOf(state: LanguageState): Look {
  const { status, required, embedded = 0, external = 0, missing = 0, unknown = 0 } = state;
  const say = (look: Status, text: string, spoken: string): Look => {
    const more = !required && (look === "missing" || look === "unknown") ? ", optional" : "";
    return { look, text: text + more, spoken: (name) => `${name}: ${spoken}${more}` };
  };
  if (status === "unknown" && state.isUnread) return say(status, "Not read yet", "not read yet");
  if (status) return say(status, STATUS_TEXTS[status], SPOKEN[status]);
  const present = embedded + external;
  const needed = present + missing + unknown;
  if (needed === 0) return say("not_needed", STATUS_TEXTS.not_needed, SPOKEN.not_needed);
  if (present === needed) {
    const look = external === 0 ? "embedded" : embedded === 0 ? "external" : "both";
    return say(look, `All ${count(needed)}`, `all ${count(needed)}, ${SPOKEN[look]}`);
  }
  const text = `${count(present)} of ${count(needed)}`;
  const gaps = [
    [missing, "missing"],
    [unknown, "unknown"],
  ] as const;
  const told = gaps.filter(([number]) => number > 0).map(([number, what]) => `${count(number)} ${what}`);
  return say(missing > 0 ? "missing" : "unknown", text, [text, ...told].join(", "));
}

/** For a place that names the language already. */
export function LanguageMark({ state }: { state: LanguageState }) {
  const { look, text } = stateOf(state);
  return <Mark status={look} text={text} isOptional={!state.required} />;
}

interface TagProps {
  state: LanguageState;
  names: Names;
  /** Its meaning is then also shown to who goes there by keyboard. Not where a row has the focus. */
  tabIndex?: 0 | -1;
}

export function LanguageTag({ state, names, tabIndex }: TagProps) {
  const { look, text, spoken } = stateOf(state);
  const meaning = spoken(names.of(state.language));
  const hasGap = state.status === null && (look === "missing" || look === "unknown");
  return (
    <span
      className={`tag shape-${look}${state.required ? "" : " optional"}`}
      role="img"
      aria-label={meaning}
      data-tip={state.why ? `${meaning}. ${state.why}` : meaning}
      tabIndex={tabIndex}
    >
      {state.language}
      {hasGap && ` ${text.replace(" of ", "/").replace(", optional", "")}`}
      {look === "unknown" && " ?"}
    </span>
  );
}

interface TagsProps {
  /** In the order of the profile. */
  languages: readonly LanguageState[];
  names: Names;
  /** Found although nobody asks for them. */
  others?: readonly string[];
  /** What to say when there are none, from `whyNoLanguages`. */
  empty?: string;
  /** The place of the tag that the tab key goes to, or -1 when it goes to none. Without it, no tag can have the
   * focus. */
  tabStop?: number;
}

/** Those that have a tag. */
export const tagged = (languages: readonly LanguageState[]) =>
  languages.filter((state) => stateOf(state).look !== "not_needed");

export function LanguageTags(props: TagsProps) {
  const { languages, names, others = [], empty = "Not checked yet", tabStop } = props;
  const needed = tagged(languages);
  return (
    <span className="tags">
      {needed.map((state, place) => (
        <LanguageTag
          key={`${state.language} ${state.required}`}
          state={state}
          names={names}
          {...(tabStop !== undefined && { tabIndex: place === tabStop ? 0 : -1 })}
        />
      ))}
      {needed.length === 0 && (
        <span className="quiet">{languages.length === 0 ? empty : "Nothing needed"}</span>
      )}
      {others.map((code) => (
        <bdi className="quiet" key={code}>
          {names.of(code)}
        </bdi>
      ))}
    </span>
  );
}
