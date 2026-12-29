import { expect, test } from "vitest";
import type { Profile, Root, SubtitleFile, Title, Track, VideoFile } from "../api";
import type { Names } from "./LanguageTag";
import { actionsOf, type RowSubject } from "./rowActions";

const NAMES: Record<string, string> = { en: "English", sv: "Swedish", es: "Spanish", "es-419": "Latin" };
const nameOf = (code: string | null) => (code === null ? "Unknown language" : (NAMES[code] ?? code));
const names: Names = { of: nameOf, exact: (code) => (code === "es" ? "Spanish, some" : nameOf(code)) };

const rule = (language: string) => ({ language, choices: [language], required: true, unless_audio: false });
const PROFILES = [{ id: 1, rules: [rule("sv"), rule("en")] }] as unknown as Profile[];
const ROOTS = [
  { id: 1, may_write: true },
  { id: 2, may_write: false },
] as Root[];

const beside = (id: number, language: string | null, values: Partial<SubtitleFile> = {}): SubtitleFile =>
  ({
    ...{ id, language, language_before: null, path: `A/${id}.srt`, form: "full", is_text: true },
    ...values,
  }) as SubtitleFile;
const file = (id: number, subtitles: SubtitleFile[] = [], values: Partial<VideoFile> = {}): VideoFile =>
  ({
    ...{ id, root_id: 1, root_health: "ok", path: `A/Film ${id}.mkv`, missing_since: null },
    ...{ profile: { id: 1, name: "Mine" }, languages: [], tracks: [], subtitles },
    ...values,
  }) as unknown as VideoFile;
const inside = (index: number, language: string | null, values: Partial<Track> = {}): Track =>
  ({
    ...{ index, language, kind: "subtitle", codec: "subrip", form: "full", is_readable: true, title: null },
    ...values,
  }) as Track;
const lacks = (id: number) =>
  file(id, [], { languages: [{ language: "sv", status: "missing" }] as VideoFile["languages"] });

const titleOf = (...files: VideoFile[]) =>
  ({ id: 4, files, seasons: [], unnumbered: [] }) as unknown as Title;
const showOf = (episodeId: number | null, video: VideoFile) => {
  const episode = { id: episodeId, file_ids: [video.id] };
  const seasons = episodeId === null ? [] : [{ season: 1, episodes: [episode] }];
  return {
    id: 4,
    files: [video],
    seasons,
    unnumbered: episodeId === null ? [episode] : [],
  } as unknown as Title;
};
const MOVIE: RowSubject = { kind: "movie", titleId: 4, name: "Film" };
const SHOW: RowSubject = { ...MOVIE, kind: "show" };
const episode = (episodeId: number | null, ...fileIds: number[]): RowSubject => ({
  ...{ kind: "episode", titleId: 4, name: "Part 1" },
  ...{ episodeId, fileIds },
});
const of = (subject: RowSubject, title: Title) => actionsOf(subject, title, PROFILES, ROOTS, names);
const plain = (text: string | undefined) => text?.replace(/[\u2068\u2069]/g, "");
const labels = (...files: VideoFile[]) => of(MOVIE, titleOf(...files)).watch.map(({ label }) => plain(label));

test("a movie with nothing at all can be scanned", () => {
  const nothing = { watch: [], first: 0, missing: false, timing: [], scan: true };
  expect(of(MOVIE, titleOf())).toMatchObject(nothing);
  expect(of(MOVIE, titleOf(file(1)))).toMatchObject(nothing);
});

test("a text beside the video can be watched and compared, and a picture cannot", () => {
  const found = of(MOVIE, titleOf(file(1, [beside(8, "sv"), beside(9, "en", { is_text: false })])));
  expect(found.watch).toHaveLength(1);
  expect(found.watch[0]).toMatchObject({
    ...{ fileId: 1, rootId: 1, label: "Swedish" },
    source: { kind: "beside", subtitle: { id: 8, path: "A/8.srt" } },
  });
  expect(found.timing).toEqual([{ fileId: 1, subtitleId: 8 }]);
});

test("a text inside the video can be watched, and not compared", () => {
  const audio = inside(1, "en", { kind: "audio", is_readable: false });
  const tracks = [audio, inside(2, "en"), inside(3, "sv", { is_readable: false })];
  const found = of(MOVIE, titleOf(file(1, [], { tracks })));
  expect(found.watch).toEqual([
    { key: "t1-2", fileId: 1, rootId: 1, label: "English", source: { kind: "inside", track: 2 } },
  ]);
  expect(found.timing).toEqual([]);
});

test("texts inside the video come after those beside it, and are told apart from them", () => {
  const tracks = [inside(2, "sv"), inside(3, "en"), inside(4, "en", { title: "Director" }), inside(5, null)];
  const both = file(1, [beside(8, "sv"), beside(9, "es")], { tracks });
  expect(labels(both)).toEqual([
    ...["Swedish", "Spanish", "Swedish, inside the video"],
    ...["English", "English, Director", "Unknown language"],
  ]);
  expect(of(MOVIE, titleOf(both)).first).toBe(0);
  expect(of(MOVIE, titleOf(file(1, [beside(9, "es")], { tracks }))).first).toBe(1);
  expect(labels(file(1, [], { tracks: [inside(2, "en"), inside(3, "en")] }))).toEqual([
    "English, 1",
    "English, 2",
  ]);
});

test("files that are away are left out everywhere", () => {
  const language = [{ language: "en", status: "missing" }] as VideoFile["languages"];
  const gone = file(1, [beside(8, "sv")], { missing_since: "2026-12-01T00:00:00Z", languages: language });
  const away = file(2, [beside(9, "sv")], {
    root_health: "missing" as VideoFile["root_health"],
    languages: language,
  });
  expect(of(MOVIE, titleOf(gone, away))).toMatchObject({ watch: [], missing: false, timing: [] });
  expect(labels(gone, file(3, [beside(10, "sv")]))).toEqual(["Swedish"]);
});

test("it begins with the first language of the profile that has a text", () => {
  const first = (...subtitles: SubtitleFile[]) => of(MOVIE, titleOf(file(1, subtitles))).first;
  expect(first(beside(7, "es"), beside(8, "en"), beside(9, "sv"))).toBe(2);
  expect(first(beside(7, "es"), beside(8, "en-GB"))).toBe(1);
  expect(first(beside(7, "es"), beside(8, "sv", { form: "forced" }), beside(9, "en"))).toBe(2);
  expect(first(beside(7, "es"), beside(8, "sv", { form: "forced" }))).toBe(0);
  const unprofiled = titleOf(file(1, [beside(7, "es"), beside(8, "sv")], { profile: null }));
  expect(of(MOVIE, unprofiled).first).toBe(0);
});

test("a later file has the text that an earlier one lacks", () => {
  expect(of(MOVIE, titleOf(file(1, [beside(7, "es")]), file(2, [beside(8, "sv")]))).first).toBe(1);
});

test("a label says no more than the language where that is enough", () => {
  expect(labels(file(1, [beside(8, "sv", { form: "forced" }), beside(9, "en"), beside(10, null)]))).toEqual([
    "Swedish",
    "English",
    "Unknown language",
  ]);
  expect(labels(file(1, [beside(8, "es"), beside(9, "es-419")]))).toEqual(["Spanish", "Latin"]);
  expect(labels(file(1, [beside(8, null, { language_before: "sv" })]))).toEqual(["Swedish"]);
});

test("a label says what tells two of one language apart, and nothing else", () => {
  const forms = [beside(7, "sv"), beside(8, "sv", { form: "forced" }), beside(9, "sv", { form: "sdh" })];
  expect(labels(file(1, forms))).toEqual(["Swedish", "Swedish, forced", "Swedish, for the hearing impaired"]);
  expect(labels(file(1, [beside(7, "sv"), beside(8, "sv"), beside(9, "sv", { form: "forced" })]))).toEqual([
    "Swedish, 7.srt",
    "Swedish, 8.srt",
    "Swedish, forced",
  ]);
});

test("with the same name in two folders a number tells them apart", () => {
  const same = [beside(7, "sv", { path: "A/x.srt" }), beside(8, "sv", { path: "A/Subs/x.srt" })];
  expect(labels(file(1, same))).toEqual(["Swedish, 1", "Swedish, 2"]);
});

test("with several files the video is named, and one subtitle of both is told apart", () => {
  const files = [file(1, [beside(8, "sv")]), file(2, [beside(8, "sv")])];
  expect(labels(...files)).toEqual(["Swedish, Film 1.mkv", "Swedish, Film 2.mkv"]);
  expect(new Set(of(MOVIE, titleOf(...files)).watch.map(({ key }) => key)).size).toBe(2);
});

test("two videos of one name are told apart by their folders", () => {
  const named = (id: number, root_path: string, path: string) =>
    file(id, [beside(8, "sv")], { root_path, path });
  const files = [
    named(1, "/films", "A/x.mkv"),
    named(2, "/films4k", "A/x.mkv"),
    named(3, "/films", "A/y.mkv"),
  ];
  expect(labels(...files)).toEqual([
    "Swedish, /films/A/x.mkv",
    "Swedish, /films4k/A/x.mkv",
    "Swedish, y.mkv",
  ]);
});

test("an episode has the files that it has now", () => {
  const title = showOf(11, file(2, [beside(9, "en")]));
  title.files.push(file(1, [beside(8, "sv")]));
  expect(of(episode(11, 1), title).watch.map(({ fileId }) => fileId)).toEqual([2]);
  expect(of(episode(12, 1), title).watch).toEqual([]);
});

test("an episode has only what is of its own files, and no scan", () => {
  const title = showOf(11, file(2, [beside(9, "en")]));
  title.files.push(file(1, [beside(8, "sv")]));
  const found = of(episode(11, 2), title);
  expect(found.watch.map(({ fileId }) => fileId)).toEqual([2]);
  expect(found.scan).toBe(false);
});

test("something is missing where the server can search for it", () => {
  expect(of(MOVIE, titleOf(lacks(1))).missing).toBe(true);
  expect(of(episode(11, 1), showOf(11, lacks(1))).missing).toBe(true);
  expect(of(episode(null, 1), showOf(null, lacks(1))).missing).toBe(false);
  expect(of(SHOW, showOf(11, lacks(1))).missing).toBe(true);
  expect(of(SHOW, showOf(null, lacks(1))).missing).toBe(false);
});

test("a show has neither a text to watch nor one to correct", () => {
  const found = of(SHOW, showOf(11, file(1, [beside(8, "sv")])));
  expect(found).toMatchObject({ watch: [], timing: [], scan: true });
});

test("it may correct when SubMon may save in every folder of these", () => {
  const closed = file(2, [beside(9, "sv")], { root_id: 2 });
  expect(of(MOVIE, titleOf(file(1, [beside(8, "sv")]), file(3, [], { root_id: 2 }))).mayCorrect).toBe(true);
  expect(of(MOVIE, titleOf(file(1, [beside(8, "sv")]), closed)).mayCorrect).toBe(false);
});
