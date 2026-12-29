import type { ReactNode } from "react";
import type { Download, EventKind, HistoryEvent, Settings } from "../api";
import { type Timing, timingSaid } from "./downloads";
import { countedName, type Names } from "./LanguageTag";
import { Path } from "./Path";
import {
  EVENT_REASONS,
  type HEARING_IMPAIRED,
  optionSaid,
  PROFILE_OPTIONS,
  SCHEDULES,
  TIMING_CHECKS,
} from "./reasons";
import { isolated } from "./text";

/** What the backend stores with an event, by its kind. Any of it can be missing in an older one. */
interface Spot {
  title: string;
  season: number | null;
  episode: number | null;
}
interface Facts {
  name?: string;
  year?: number | null;
  imdb_id?: string | null;
  tmdb_id?: string | null;
  tvdb_id?: string | null;
}
interface Folder {
  root: string;
  folder: string;
}
interface ProfileChange {
  name_before?: string;
  languages_added?: string[];
  languages_removed?: string[];
  languages_changed?: string[];
  order?: string[];
  options?: Partial<Record<keyof typeof PROFILE_OPTIONS, boolean | keyof typeof HEARING_IMPAIRED>>;
  default_before?: string | null;
}

const its = ({ detail }: HistoryEvent) => (detail.type === "subtitle" ? "subtitle" : "video");

/** What happened, in a few words. A kind without a sentence does not compile. */
const SENTENCES: Record<EventKind, (event: HistoryEvent) => string> = {
  added: (event) => `New ${its(event)}`,
  back: (event) => `The ${its(event)} is there again`,
  replaced: (event) => `The ${its(event)} was replaced`,
  gone: (event) => `The ${its(event)} is gone`,
  identified: () => "Named by the media server",
  moved: ({ reason }) =>
    reason === "episode_changed" ? "Is another episode now" : "Belongs to another title now",
  unidentified: () => "Belongs to no title now",
  renamed: ({ detail }) => {
    const [from, to] = [detail.from, detail.to] as [Facts?, Facts?];
    if (from?.name && from.name !== to?.name) return `Was called ${isolated(from.name)}`;
    return from?.year ? `The year was ${from.year}` : "The year is known now";
  },
  corrected: () => "The media server says that it is another title",
  profile_picked: ({ detail }) =>
    typeof detail.to === "string"
      ? `Profile ${isolated(detail.to)} chosen`
      : "Follows the profile of its folder again",
  profile_created: () => "Profile created",
  profile_changed: () => "Profile changed",
  profile_folders_changed: () => "Folders of the profile changed",
  profile_deleted: () => "Profile deleted",
  settings_changed: () => "Settings changed",
  subtitle_saved: () => "Subtitle downloaded and saved",
  subtitle_undone: () => "Downloaded subtitle removed again",
  subtitle_retimed: () => "Timing of a subtitle corrected",
  subtitle_restored: () => "Original subtitle put back",
};

export const happened = (event: HistoryEvent) => SENTENCES[event.kind](event);

function whoDidIt({ actor, kind }: HistoryEvent): string {
  if (actor === "server") return "SubMon, after reading the media server";
  const isFromScan = kind === "added" || kind === "back" || kind === "replaced" || kind === "gone";
  if (actor === "owner") return isFromScan ? "SubMon, in a scan that you started" : "You";
  return isFromScan ? "SubMon, in a scan by schedule" : "SubMon";
}

type Row = [label: string, value: ReactNode];

const lines = (items: ReactNode[]) =>
  items.map((item, place) => (
    // biome-ignore lint/suspicious/noArrayIndexKey: The list of a past event never changes.
    <bdi className="block" key={place}>
      {item}
    </bdi>
  ));

const spots = (value: unknown) =>
  lines(
    ((value ?? []) as Spot[]).map(({ title, season, episode }) =>
      [
        isolated(title),
        season !== null && (season === 0 ? "specials" : `season ${season}`),
        episode !== null && `episode ${episode}`,
      ]
        .filter(Boolean)
        .join(", "),
    ),
  );

const FACTS: Record<keyof Facts, string> = {
  name: "Name",
  year: "Year",
  imdb_id: "IMDb",
  tmdb_id: "TMDB",
  tvdb_id: "TVDB",
};

function titleRows(from: Facts, to: Facts): Row[] {
  const keys = Object.keys(FACTS) as (keyof Facts)[];
  const said = (value: Facts[keyof Facts]) => isolated(`${value ?? "none"}`);
  return keys
    .filter((key) => (from[key] ?? null) !== (to[key] ?? null))
    .map((key) => [FACTS[key], `${said(from[key])}, now ${said(to[key])}`]);
}

const SETTINGS: { [Name in keyof Settings]?: [label: string, said?: (value: Settings[Name]) => string] } = {
  schedule: ["Look for changes", (value) => SCHEDULES[value]],
  probe_workers: ["Videos read at once"],
  language_workers: ["Subtitles checked at once"],
  timing_check: ["Check the timing of downloads", (value) => TIMING_CHECKS[value]],
  paused: ["Paused", (value) => (value ? "Yes" : "No")],
  reserve: ["Downloads to keep for yourself each day"],
};

function settingRows(from: Partial<Settings>, to: Partial<Settings>): Row[] {
  return (Object.keys(SETTINGS) as (keyof Settings)[])
    .filter((name) => name in to)
    .map((name) => {
      const [label, said] = SETTINGS[name] as [string, ((value: unknown) => string)?];
      const text = (value: unknown) => said?.(value) ?? `${value}`;
      return [label, `${text(from[name])}, now ${text(to[name])}`];
    });
}

function profileRows(change: ProfileChange, names: Names): Row[] {
  const { options = {} } = change;
  const languages = (codes: string[]) => codes.map((code) => isolated(names.of(code))).join(", ");
  const listed: [string, string[] | undefined][] = [
    ["Added", change.languages_added],
    ["Removed", change.languages_removed],
    ["Changed", change.languages_changed],
    ["New order", change.order],
  ];
  return [
    ...(change.name_before ? [["Name before", <bdi key="name">{change.name_before}</bdi>] as Row] : []),
    ...listed.flatMap(([label, codes]) => (codes?.length ? [[label, languages(codes)] as Row] : [])),
    ...(Object.keys(options) as (keyof typeof options)[]).map(
      (name): Row => [PROFILE_OPTIONS[name], optionSaid(options[name])],
    ),
    ...("default_before" in change
      ? [
          [
            "Used where none is set",
            change.default_before ? `Yes, in place of ${isolated(change.default_before)}` : "Yes",
          ] as Row,
        ]
      : []),
  ];
}

/** Of a download: what the text turned out to be, and what was done to it. */
interface Saved {
  language?: string;
  timing?: Timing["verdict"];
  compared_with?: Timing["reference"];
  offset?: number;
  scale?: number;
  suggestion?: Timing["suggestion"];
  too_few_lines?: boolean;
  moved?: number;
  confirmed?: NonNullable<Download["question"]>;
  replaced?: boolean;
}

const CONFIRMED: Record<NonNullable<Saved["confirmed"]>, string> = {
  other_language: "You saved it although the text looks like another language.",
  mixed_languages: "You saved it although the text is in more than one language.",
  timing_unconfirmed: "You saved it although the timing was not confirmed.",
  language_unconfirmed: "You saved it although the text did not confirm the language.",
};

function savedRows(saved: Saved, names: Names): Row[] {
  const { language, timing: verdict, compared_with: reference = null, confirmed, replaced } = saved;
  const { offset = null, scale = null, suggestion = null, too_few_lines = false, moved = null } = saved;
  const timing = verdict && { verdict, reference, offset, scale, suggestion, too_few_lines, moved };
  return [
    ...(language ? [["Language", <bdi key="language">{countedName(names, language)}</bdi>] as Row] : []),
    // An older one has the verdict alone.
    ...(timing && (reference || verdict === "unconfirmed" || verdict === "not_checked")
      ? [["Timing", timingSaid(timing)] as Row]
      : []),
    ...(confirmed ? [["Your answer", CONFIRMED[confirmed]] as Row] : []),
    ...(replaced ? [["In place of", "One whose timing could not be confirmed. It was kept."] as Row] : []),
  ];
}

const folders = (value: unknown) =>
  lines(
    ((value ?? []) as Folder[]).map(({ root, folder }) => (
      <Path key={`${root}/${folder}`}>{folder ? `${root}/${folder}` : root}</Path>
    )),
  );

function changes({ kind, detail }: HistoryEvent, names: Names): Row[] {
  const { from, to } = detail;
  switch (kind) {
    case "moved":
    case "unidentified":
      return [["Before", spots(from)], ...((to as Spot[])?.length ? [["After", spots(to)] as Row] : [])];
    case "identified":
      return [["Title", spots(to)]];
    case "renamed":
    case "corrected":
      return titleRows((from ?? {}) as Facts, (to ?? {}) as Facts);
    case "profile_picked": {
      const before = ((from ?? []) as (string | null)[]).map((name) => name ?? "The profile of its folder");
      return [["Profile before", lines(before)]];
    }
    case "profile_changed":
      return profileRows(detail as ProfileChange, names);
    case "profile_folders_changed":
      return (["added", "removed"] as const).flatMap((key) =>
        (detail[key] as Folder[])?.length
          ? [[key === "added" ? "Added" : "Removed", folders(detail[key])] as Row]
          : [],
      );
    case "settings_changed":
      return settingRows((from ?? {}) as Partial<Settings>, (to ?? {}) as Partial<Settings>);
    case "subtitle_saved":
    case "subtitle_undone":
    case "subtitle_retimed":
      return savedRows(detail as Saved, names);
    default:
      return [];
  }
}

export function explained(event: HistoryEvent, names: Names): Row[] {
  const why = event.reason && EVENT_REASONS[event.reason];
  const { path } = event.detail;
  return [
    ...changes(event, names),
    ...(typeof path === "string" ? [["File", <Path key="file">{path}</Path>] as Row] : []),
    ...(why ? [["Why", why] as Row] : []),
    ["Who", whoDidIt(event)],
  ];
}
