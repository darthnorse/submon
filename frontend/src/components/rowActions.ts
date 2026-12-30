import type { Profile, Root, SubtitleFile, Title, VideoFile } from "../api";
import { baseOf } from "./downloads";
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

const thereOf = (subject: RowSubject, title: Title) =>
  filesOf(subject, title).filter((file) => !isAway(file));

/** What a movie or an episode can be watched with, and where in it to begin. A show is not one video. */
export function watchableOf(
  subject: RowSubject,
  title: Title,
  profiles: readonly Profile[],
  names: Names,
): Pick<RowActions, "watch" | "first"> {
  const files = thereOf(subject, title);
  const texts = subject.kind === "show" ? [] : files.flatMap((file) => textsOf(file, names));
  const labels = labelled(texts);
  const videos = texts.length > 0 && files.length > 1 ? videoNames(files) : null;
  return {
    watch: texts.map(({ key, file, source }, index) => {
      const video = videos?.get(file.id);
      const label = [labels[index], ...(video ? [isolated(video)] : [])].join(", ");
      return { key, fileId: file.id, rootId: file.root_id, label, source };
    }),
    first: firstOf(texts, files, profiles),
  };
}

/** What can be done now with a movie, a show or an episode. */
export function actionsOf(
  subject: RowSubject,
  title: Title,
  profiles: readonly Profile[],
  roots: readonly Root[],
  names: Names,
): RowActions {
  const files = thereOf(subject, title);
  const { watch, first } = watchableOf(subject, title, profiles, names);
  const timing = watch.flatMap(({ fileId, source }) =>
    source.kind === "beside" ? [{ fileId, subtitleId: source.subtitle.id }] : [],
  );
  const timed = new Set(timing.map(({ fileId }) => fileId));
  return {
    watch,
    first,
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

/** An episode can have other files than when its row was drawn. */
function filesOf(subject: RowSubject, { files, seasons }: Title): VideoFile[] {
  if (subject.kind !== "episode") return files;
  const { episodeId, fileIds } = subject;
  const known = seasons.flatMap(({ episodes }) => episodes).find(({ id }) => id === episodeId);
  const its = episodeId === null ? fileIds : (known?.file_ids ?? []);
  return files.filter(({ id }) => its.includes(id));
}

/** With the whole path only where two have the same name. */
function videoNames(files: readonly VideoFile[]): Map<number, string> {
  const named = files.map((file) => ({ ...file, name: parted(file.path)[1] }));
  return new Map(
    named.map(({ id, root_path, path, name }) => {
      const isShared = named.some((other) => other.id !== id && other.name === name);
      return [id, isShared ? `${root_path}/${path}` : name];
    }),
  );
}

/** Those for which subtitles can be searched: of a show only what the server knows as an episode. */
function searchable(subject: RowSubject, { seasons }: Title, files: VideoFile[]): VideoFile[] {
  if (subject.kind === "movie") return files;
  if (subject.kind === "episode") return subject.episodeId === null ? [] : files;
  const known = new Set(seasons.flatMap(({ episodes }) => episodes.flatMap(({ file_ids }) => file_ids)));
  return files.filter(({ id }) => known.has(id));
}

interface Text extends Pick<Watchable, "key" | "source"> {
  language: string | null;
  file: VideoFile;
  name: string;
  form: SubtitleFile["form"] | null;
  /** Its title or its file. */
  title: string | null;
}

const nameOf = (language: string | null, names: Names) =>
  language === null ? names.of(null) : countedName(names, language);

const textsOf = (file: VideoFile, names: Names): Text[] => [
  ...besideOf(file, names),
  ...insideOf(file, names),
];

const insideOf = (file: VideoFile, names: Names): Text[] =>
  file.tracks
    .filter(({ is_readable }) => is_readable)
    .map(({ index, language, form, title }) => ({
      key: `t${file.id}-${index}`,
      file,
      language,
      name: nameOf(language, names),
      form,
      title,
      source: { kind: "inside", track: index },
    }));

const besideOf = (file: VideoFile, names: Names): Text[] =>
  file.subtitles
    .filter(({ is_text }) => is_text)
    .map(({ id, path, form, language, language_before }) => {
      const known = language ?? language_before;
      return {
        // Two videos can have the same one.
        key: `s${file.id}-${id}`,
        file,
        language: known,
        name: nameOf(known, names),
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
