import type { FileLanguage, Lane, Profile, SubtitleFile, VideoFile } from "../api";
import type { components } from "../api-types";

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

/** Why nothing is known of the languages of a title or a file, or none is asked for. */
export function whyNoLanguages(isAway: boolean, ids: readonly number[], profiles: readonly Profile[]) {
  if (isAway) return "Folder not available";
  const its = profiles.filter(({ id }) => ids.includes(id));
  return its.length > 0 && its.every(({ rules }) => rules.length === 0) ? WANTS_NONE : "Not checked yet";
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
