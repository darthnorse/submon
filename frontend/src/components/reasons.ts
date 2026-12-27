import type { FileLanguage, Lane, Profile, ReviewItem, ReviewTab, SubtitleFile, VideoFile } from "../api";
import type { components } from "../api-types";
import { count, parted } from "./text";

/** What codes of the API mean, in sentences for the owner. A new code without a sentence does not compile. */

type RetryAnswer = components["schemas"]["RetryItem"];

const GAPS: Record<Exclude<FileLanguage["reason"], "audio" | "present">, string> = {
  audio_unknown: "It may not be needed: the language of the audio is not known.",
  not_read: "The video was not read yet, so it may be inside.",
  format_unknown: "There is one, but SubMon does not know whether it is text or pictures.",
  language_unknown: "There is a subtitle whose language is not known.",
  region_unknown: "There is one, but it does not say for which region.",
  other_variant: "Only another variant is there.",
  picture_only: "Only pictures are there, and the profile asks for text.",
  text_only: "Only text is there, and the profile asks for pictures.",
  not_hearing_impaired: "The profile asks for one for the hearing impaired.",
  hearing_impaired_only: "There is only one for the hearing impaired, which the profile does not count.",
  forced_only: "There is only a forced one, which does not cover the whole video.",
  none: "None was found.",
};

/** Why a language is not there. Null when it is, or is not needed. */
export function whyNot({ status, reason }: FileLanguage, { state, subtitles }: VideoFile): string | null {
  if (status !== "missing" && status !== "unknown") return null;
  if (reason === "not_read" && state === "failed") return "The video could not be read, so it may be inside.";
  if (reason === "not_read" && state === "partial")
    return "The video could only be read in part, so it may be inside.";
  const waits = subtitles.some((each) => each.match === "exact" && each.state === "pending");
  if (reason === "language_unknown" && waits) return "There is a subtitle that was not checked yet.";
  return reason === "audio" || reason === "present" ? null : GAPS[reason];
}

export const WANTS_NONE = "No languages wanted";
type NoLanguages =
  "Folder not available" | "Not checked yet" | "The file is gone" | "The files are gone" | typeof WANTS_NONE;

export const isGone = ({ missing_since }: VideoFile) => missing_since !== null;
/** SubMon keeps no coverage for such a file. */
export const isAway = (file: VideoFile) => isGone(file) || file.root_health !== "ok";

/** Why nothing is known of the languages of a title or a file, or none is asked for. */
export function whyNoLanguages(
  isAway: boolean,
  ids: readonly number[],
  profiles: readonly Profile[],
): NoLanguages {
  if (isAway) return "Folder not available";
  const its = profiles.filter(({ id }) => ids.includes(id));
  return its.length > 0 && its.every(({ rules }) => rules.length === 0) ? WANTS_NONE : "Not checked yet";
}

/** The same for the files of one video. */
export function whyNoLanguagesOf(files: readonly VideoFile[], profiles: readonly Profile[]): NoLanguages {
  if (files.length > 0 && files.every(isGone))
    return files.length === 1 ? "The file is gone" : "The files are gone";
  const its = files.filter((file) => !isAway(file));
  const ids = its.flatMap(({ profile }) => (profile ? [profile.id] : []));
  return whyNoLanguages(files.length > 0 && its.length === 0, ids, profiles);
}

const FOR_SOME: Record<NoLanguages, string | null> = {
  "Folder not available": "in a folder that is not available",
  "Not checked yet": "not checked yet",
  "The file is gone": "whose file is gone",
  "The files are gone": "whose files are gone",
  // It lacks nothing.
  [WANTS_NONE]: null,
};
/** The same where it is about so many videos of several. */
export const forSome = (reason: NoLanguages, number: string) =>
  FOR_SOME[reason] && `${number} ${FOR_SOME[reason]}`;

/** What is wrong with the files of one video, as far as its languages do not say it. */
export function fileProblems(files: readonly VideoFile[]): string[] {
  const all = files.length;
  const problems: [one: string, ones: string, many: string, fits: (file: VideoFile) => boolean][] = [
    ["", "is gone", "are gone", isGone],
    ["", "is in a folder that is not available", "are in a folder that is not available", isAway],
    ["Could not be read", "could not be read", "could not be read", ({ state }) => state === "failed"],
    [
      "Only read in part",
      "was only read in part",
      "were only read in part",
      ({ state }) => state === "partial",
    ],
  ];
  const left = new Set(files);
  return problems.flatMap(([one, ones, many, fits]) => {
    const its = [...left].filter(fits);
    for (const file of its) left.delete(file);
    const number = its.length;
    // When it is so for all of them, that stands in place of the languages.
    if (number === 0 || (one === "" && number === all)) return [];
    if (all === 1) return [one];
    return [`${count(number)} of ${count(all)} files ${number === 1 ? ones : many}`];
  });
}

const UNKNOWN_LANGUAGE: Record<NonNullable<SubtitleFile["reason"]>, string> = {
  pending: "Not checked yet",
  too_short: "Too short to tell",
  low_confidence: "The text fits no language clearly",
  mixed: "The text has more than one language",
  close_languages: "The text fits several related languages",
  unreadable: "The file could not be read",
  not_text: "It holds pictures, and its name says no language",
  name_disagrees: "The file name and the text disagree",
};

const KNOWN_FROM: Record<NonNullable<SubtitleFile["language_from"]>, string> = {
  name: "File name",
  text: "Its text",
  both: "Text and file name agree",
};

/** How the language of a subtitle beside a video is known, or why it is not. */
export function languageFrom(subtitle: SubtitleFile, nameOf: (code: string) => string): string {
  const { language_from, reason, name_language, detected } = subtitle;
  if (language_from) return KNOWN_FROM[language_from];
  if (reason === "name_disagrees" && name_language) {
    const found = detected?.language ?? detected?.runner_up;
    const text = found ? `, the text is ${nameOf(found)}` : ", the text says otherwise";
    return `The file name says ${nameOf(name_language)}${text}`;
  }
  return reason ? UNKNOWN_LANGUAGE[reason] : "SubMon could not tell";
}

export const LANE_PROBLEMS: Record<NonNullable<Lane["problem"]>, string> = {
  gone: "This file went away after the last scan.",
  changed: "This file was changed since the last scan.",
  link: "This file was replaced by a link, which SubMon does not follow.",
  too_large: "This file is too large to show.",
  unreadable: "This file could not be read.",
  no_times: "This file counts in frames and does not say how many there are in a second.",
  too_slow: "The disk did not answer in time.",
};

const AFTER_SCAN: Record<NonNullable<RetryAnswer["reason"]>, string> = {
  folder_unavailable: "Its folder is not available. SubMon looks for it now, and reads the video once it is.",
  gone: "The video or a subtitle beside it is no longer there. SubMon scans the folder now.",
  changed: "The video or a subtitle beside it was changed. SubMon scans the folder first, and then reads it.",
  held: "The last try gave no result. SubMon scans the folder first, and then tries again.",
};
const RETRIED: Record<RetryAnswer["state"], string> = {
  queued: "SubMon reads this video next.",
  reading: "SubMon is reading this video now.",
  after_scan: "SubMon scans the folder first, and then reads the video.",
};
export const retried = ({ state, reason }: RetryAnswer) =>
  state === "after_scan" && reason ? AFTER_SCAN[reason] : RETRIED[state];

export const FOLDER_PROBLEMS: Record<Exclude<VideoFile["root_health"], "ok">, string> = {
  unavailable: "The folder of this video is not available now.",
  unrecognized: "The folder of this video does not hold what it did before.",
  empty: "The folder of this video is empty now.",
};

/** After the name of the folder. */
export const ROOT_PROBLEMS: typeof FOLDER_PROBLEMS = {
  unavailable: "is not available now",
  unrecognized: "does not hold what it did before",
  empty: "is empty now",
};

export const PROFILE_FROM: Record<NonNullable<VideoFile["profile_source"]>, string> = {
  title: "chosen for this title",
  folder: "set for its folder",
  default: "used where none is set",
};

export const FORMS: Record<SubtitleFile["form"], string | null> = {
  full: null,
  sdh: "For the hearing impaired",
  forced: "Forced",
};

interface ReviewContext {
  nameOf: (code: string | null) => string;
  server: string | undefined;
  /** Of a language that the owner wants. */
  code: string | undefined;
}

const NAME_IT = "If you know the language, put its code into the name";
const REVIEW_LANGUAGE: Record<NonNullable<ReviewItem["reason"]>, [wrong: string, advice: string]> = {
  pending: ["SubMon has not checked it yet.", ""],
  too_short: ["Its text is too short to tell the language.", NAME_IT],
  low_confidence: ["Its text fits no language clearly.", NAME_IT],
  close_languages: ["Its text fits several related languages.", NAME_IT],
  not_text: ["It holds pictures, which SubMon cannot read, and its name says no language.", NAME_IT],
  mixed: [
    "Its text has more than one language, so it counts for none.",
    "Replace it with one file for each language.",
  ],
  unreadable: [
    "It could not be read.",
    "Open it in a text editor to see whether it is damaged, or replace it.",
  ],
  name_disagrees: ["The file name and the text disagree.", ""],
};

/** What is wrong with something to review, and what the owner can do about it. SubMon changes no file. */
export function reviewed(
  tab: ReviewTab,
  item: ReviewItem,
  { nameOf, server, code }: ReviewContext,
): { wrong: string; advice: string } {
  const { path, places, reason, detected, name_language, language, suggestion, state } = item;
  const found = detected?.language ?? detected?.runner_up ?? null;
  switch (tab) {
    case "language": {
      const [wrong, advice] = reason ? REVIEW_LANGUAGE[reason] : ["Its language is not known.", NAME_IT];
      const [, name] = parted(path);
      const dot = name.lastIndexOf(".");
      const example = `${name.slice(0, dot)}.${found ?? code ?? "en"}${name.slice(dot)}`;
      return { wrong, advice: advice === NAME_IT ? `${NAME_IT}, such as ${example}` : advice };
    }
    case "disagree":
      return {
        wrong: `The name says ${nameOf(name_language ?? null)}, but the text ${
          found ? `is ${nameOf(found)}` : "is in another language"
        }.`,
        advice:
          "If the text is right, change the language in the name. If the name is right, replace the file.",
      };
    case "unmatched":
      return places.length > 0
        ? {
            wrong: "It may belong to this video, but its name is another.",
            advice: "If it does, give it the name of the video, with the language after it.",
          }
        : {
            wrong: "No video beside it has this name.",
            advice: "If you know its video, put it beside it and give it the same name.",
          };
    case "names":
      return {
        wrong: `Its text is ${nameOf(language ?? null)}, and the name does not say so.`,
        advice:
          suggestion?.conflict === "taken"
            ? "Another subtitle has the suggested name already. Decide which of the two you keep."
            : suggestion?.conflict === "twice"
              ? "The same name is suggested for another subtitle too. Decide which of them gets it."
              : "If you rename it, other programs know its language too.",
      };
    case "unknown_videos":
      return {
        wrong: `${server ?? "The media server"} does not know this video.`,
        advice: "Look for it there. It may need a new scan, or a name that the media server understands.",
      };
    case "unreadable_videos":
      return {
        wrong:
          state === "partial"
            ? "Only a part of this video could be read. It may hold more than SubMon knows."
            : "This video could not be read.",
        advice: "Play it to see whether it is damaged. If it is not, let SubMon read it again.",
      };
  }
}
