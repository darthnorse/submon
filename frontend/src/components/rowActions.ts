import type { Profile, Root, SubtitleFile, Title, VideoFile } from "../api";
import { countedName, type Names } from "./LanguageTag";
import { isAway } from "./reasons";
import { isolated, parted } from "./text";

export type RowSubject =
  | { kind: "movie" | "show"; titleId: number; name: string }
  /** Without an id it is a video that is no known episode. */
  | { kind: "episode"; titleId: number; episodeId: number | null; name: string; fileIds: number[] };

/** A text that can be shown on its video. */
export interface Watchable {
  key: string;
  fileId: number;
  rootId: number;
  language: string | null;
  label: string;
  source: { kind: "beside"; subtitle: Pick<SubtitleFile, "id" | "path"> } | { kind: "inside"; track: number };
}

export interface RowActions {
  watch: Watchable[];
  /** Where in `watch` to begin. */
  first: number;
  missing: boolean;
  timing: { fileId: number; subtitleId: number }[];
  mayCorrect: boolean;
  scan: boolean;
}

/** What can be done now with a movie, a show or an episode. */
export function actionsOf(
  subject: RowSubject,
  title: Title,
  profiles: readonly Profile[],
  roots: readonly Root[],
  names: Names,
): RowActions {
  const files = filesOf(subject, title).filter((file) => !isAway(file));
  const texts = subject.kind === "show" ? [] : files.flatMap((file) => textsOf(file, names));
  const labels = labelled(texts);
  const timing = texts.flatMap(({ file, source }) =>
    source.kind === "beside" ? [{ fileId: file.id, subtitleId: source.subtitle.id }] : [],
  );
  const timed = new Set(timing.map(({ fileId }) => fileId));
  return {
    watch: texts.map(({ key, file, language, source }, index) => {
      const label = labels[index] ?? "";
      const video = files.length > 1 ? `, ${isolated(parted(file.path)[1])}` : "";
      return { key, fileId: file.id, rootId: file.root_id, language, label: label + video, source };
    }),
    first: firstOf(texts, files, profiles),
    missing: searchable(subject, title, files).some(({ languages }) =>
      languages.some(({ status }) => status === "missing"),
    ),
    timing,
    mayCorrect: files
      .filter(({ id }) => timed.has(id))
      .every((file) => roots.find(({ id }) => id === file.root_id)?.may_write),
    scan: subject.kind !== "episode",
  };
}

function filesOf(subject: RowSubject, { files }: Title): VideoFile[] {
  return subject.kind === "episode" ? files.filter(({ id }) => subject.fileIds.includes(id)) : files;
}

/** Those for which subtitles can be searched: of a show only what the server knows as an episode. */
function searchable(subject: RowSubject, { seasons }: Title, files: VideoFile[]): VideoFile[] {
  if (subject.kind === "movie") return files;
  if (subject.kind === "episode") return subject.episodeId === null ? [] : files;
  const known = new Set(seasons.flatMap(({ episodes }) => episodes.flatMap(({ file_ids }) => file_ids)));
  return files.filter(({ id }) => known.has(id));
}

interface Text extends Pick<Watchable, "key" | "language" | "source"> {
  file: VideoFile;
  name: string;
  form: SubtitleFile["form"] | null;
  /** Its title or its file. */
  title: string | null;
}

const textsOf = (file: VideoFile, names: Names): Text[] =>
  file.subtitles
    .filter(({ is_text }) => is_text)
    .map(({ id, path, form, language, language_before }) => {
      const known = language ?? language_before;
      return {
        // Two videos can have the same one.
        key: `s${file.id}-${id}`,
        file,
        language: known,
        name: known === null ? names.of(null) : countedName(names, known),
        form,
        title: parted(path)[1],
        source: { kind: "beside", subtitle: { id, path } },
      };
    });

const TELLING: ((text: Text) => string | null)[] = [
  ({ form }) => (form === "forced" ? "forced" : null),
  ({ form }) => (form === "sdh" ? "for the hearing impaired" : null),
  ({ source }) => (source.kind === "inside" ? "inside the video" : null),
  ({ title }) => title && isolated(title),
];

/** The language of each, and only what tells it from others of the same video and language. */
function labelled(texts: readonly Text[]): string[] {
  let labels = texts.map(({ name }) => name);
  const alike = (index: number) =>
    texts.flatMap(({ file }, other) =>
      file === texts[index]?.file && labels[other] === labels[index] ? [other] : [],
    );
  for (const tell of TELLING) {
    const told = texts.map(tell);
    labels = labels.map((label, index) => {
      const isTelling = new Set(alike(index).map((other) => told[other])).size > 1;
      return isTelling && told[index] ? `${label}, ${told[index]}` : label;
    });
  }
  return labels.map((label, index) => {
    const same = alike(index);
    return same.length > 1 ? `${label}, ${same.indexOf(index) + 1}` : label;
  });
}

const baseOf = (language: string) => language.split("-")[0];

function firstOf(texts: readonly Text[], files: readonly VideoFile[], profiles: readonly Profile[]): number {
  for (const file of files) {
    const rules = profiles.find(({ id }) => id === file.profile?.id)?.rules ?? [];
    for (const { language } of rules) {
      const found = texts.findIndex(
        (text) =>
          text.file === file &&
          text.form !== "forced" &&
          text.language !== null &&
          baseOf(text.language) === baseOf(language),
      );
      if (found >= 0) return found;
    }
  }
  return 0;
}
