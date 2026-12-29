import type {
  Attention,
  ClipItem,
  Download,
  EventKind,
  FileLanguage,
  FoundSubtitle,
  Lane,
  Profile,
  Provider,
  ReviewItem,
  ReviewTab,
  ServerKind,
  ServerSubtitle,
  Settings,
  SubtitleFile,
  TimingCheck,
  VideoFile,
} from "../api";
import type { components } from "../api-types";
import type { LanguageState } from "./LanguageTag";
import { count, when } from "./text";

/** What codes of the API mean, in sentences for the owner. A new code without a sentence does not compile. */

type TitlePreview = components["schemas"]["TitlePreview"];
type RetryAnswer = components["schemas"]["RetryItem"];

const GAPS: Record<Exclude<FileLanguage["reason"], "audio" | "present">, string> = {
  audio_unknown: "It may not be needed: the language of the audio is not known.",
  not_read: "The video was not read yet, so it may be inside.",
  server_waiting: "Your media server has one. SubMon still has to check its language and timing.",
  server_wrong_timing: "Your media server has one, but its timing does not fit this video.",
  server_unconfirmed: "Your media server has one, but SubMon could not confirm its timing.",
  server_wrong_language: "Your media server has one, but its text does not seem to be in this language.",
  server_unreadable: "Your media server has one, but SubMon could not read it.",
  format_unknown: "There is one, but SubMon does not know whether it is text or pictures.",
  language_unknown: "There is a subtitle whose language is not known.",
  region_unknown: "There is one, but it does not say for which region.",
  other_variant: "Only another variant is there.",
  picture_only: "Only pictures are there, and the profile asks for text.",
  text_only: "Only text is there, and the profile asks for pictures.",
  not_hearing_impaired: "The profile asks for one for the hearing impaired.",
  hearing_impaired_only: "There is only one for the hearing impaired, which the profile does not count.",
  forced_only: "There is only a forced one, which does not cover the whole video.",
  none: "There is none.",
};

/** Why a language of a title would not be there, when it is about one video. */
export const whyGap = ({ status, reason }: Pick<TitlePreview, "status" | "reason">): string | null =>
  (status === "missing" || status === "unknown") && reason && reason !== "present" && reason !== "audio"
    ? GAPS[reason]
    : null;

/** Whether SubMon still has to read what tells it. Not for a subtitle of the media server, which can be away
 * for long: the owner can search meanwhile. */
export const isWaitedFor = ({ reason }: FileLanguage, { state, subtitles }: VideoFile): boolean =>
  (reason === "not_read" && state === "pending") ||
  (reason === "language_unknown" &&
    subtitles.some((each) => each.match === "exact" && each.state === "pending"));

export const SERVER_NAMES: Record<ServerKind, string> = {
  plex: "Plex",
  jellyfin: "Jellyfin",
  emby: "Emby",
};

const ON_SERVER: Record<Exclude<ServerSubtitle["state"], "waiting" | "beside">, string> = {
  right: "Its language and timing are right.",
  wrong_timing: "It does not count: its timing does not fit this video.",
  unconfirmed: "It does not count: SubMon could not confirm its timing.",
  wrong_language: "It does not count: its text does not seem to be in this language.",
  unreadable: "It does not count: SubMon could not read it.",
};

/** What SubMon knows of a subtitle that only the media server has. */
export function onServer({ state, needed }: ServerSubtitle): string | null {
  if (state === "beside") return null;
  if (state !== "waiting") return ON_SERVER[state];
  return needed ? "Not checked yet." : "Not checked, as nothing needs it.";
}

/** Why a language is not there. Null when it is, or is not needed. */
export function whyNot(language: FileLanguage, file: VideoFile): string | null {
  const { reason } = language;
  const { state } = file;
  const gap = whyGap(language);
  if (gap === null) return null;
  if (reason === "not_read" && state === "failed") return "The video could not be read, so it may be inside.";
  if (reason === "not_read" && state === "partial")
    return "The video could only be read in part, so it may be inside.";
  if (reason === "language_unknown" && isWaitedFor(language, file))
    return "There is a subtitle that was not checked yet.";
  return gap;
}

export const WANTS_NONE = "No languages wanted";
type NoLanguages =
  "Folder not available" | "Not checked yet" | "The file is gone" | "The files are gone" | typeof WANTS_NONE;

/** With why it is not there, from the first file that says so. */
export function withReason(state: LanguageState, files: readonly VideoFile[]): LanguageState {
  const { language, required, status } = state;
  for (const file of files) {
    const its = file.languages.find(
      (each) => each.language === language && each.required === required && each.status === status,
    );
    const why = its && whyNot(its, file);
    if (why) return { ...state, why, isUnread: its.reason === "not_read" && file.state === "pending" };
  }
  return state;
}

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

/** It is there, but nothing is known of its languages, which its profile asks for. */
const isUnchecked = (file: VideoFile, profiles: readonly Profile[]) =>
  !isAway(file) && file.languages.length === 0 && whyNoLanguagesOf([file], profiles) !== WANTS_NONE;

type FileGap = "gone" | "away" | "unchecked" | "unread";
/** For all videos of a season, for some of them, and for videos of which another file is fine. */
const FILE_GAPS: Record<FileGap, Record<"all" | "some" | "part", (number: number) => string>> = {
  gone: {
    all: (number) => (number === 1 ? "The file is gone" : "The files are gone"),
    some: (number) => `${count(number)} whose ${number === 1 ? "file is" : "files are"} gone`,
    part: (number) => `${count(number)} with a file that is gone`,
  },
  away: {
    all: () => "Folder not available",
    some: (number) => `${count(number)} in a folder that is not available`,
    part: (number) => `${count(number)} with a file in a folder that is not available`,
  },
  unchecked: {
    all: () => "Not checked yet",
    some: (number) => `${count(number)} not checked yet`,
    part: (number) => `${count(number)} with a file not checked yet`,
  },
  unread: {
    all: (number) => `${count(number)} not read yet`,
    some: (number) => `${count(number)} not read yet`,
    part: (number) => `${count(number)} with a file not read yet`,
  },
};

/** What keeps a season from being known in full, by the files of each of its videos. */
export function seasonGaps(videos: readonly VideoFile[][], profiles: readonly Profile[]): string[] {
  const gapOf = (file: VideoFile): FileGap | null => {
    if (isGone(file)) return "gone";
    if (isAway(file)) return "away";
    if (isUnchecked(file, profiles)) return "unchecked";
    return file.state === "pending" && file.languages.length > 0 ? "unread" : null;
  };
  const gaps = videos.map((files) => (files.length === 0 ? ["unchecked" as const] : files.map(gapOf)));
  const told = (Object.keys(FILE_GAPS) as FileGap[]).flatMap((gap) => {
    const whole = gaps.filter((its) => its.every((each) => each === gap)).length;
    const part = gaps.filter((its) => its.includes(gap)).length - whole;
    const { all, some, part: ofPart } = FILE_GAPS[gap];
    return [
      ...(whole > 0 ? [(whole === videos.length ? all : some)(whole)] : []),
      ...(part > 0 ? [ofPart(part)] : []),
    ];
  });
  const wantsNone = videos.every((files) => whyNoLanguagesOf(files, profiles) === WANTS_NONE);
  return told.length === 0 && wantsNone ? [WANTS_NONE] : told;
}

/** What is wrong with the files of one video, as far as its languages do not say it. */
export function fileProblems(files: readonly VideoFile[], profiles: readonly Profile[]): string[] {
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
    ["", "is not checked yet", "are not checked yet", (file) => isUnchecked(file, profiles)],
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

type DownloadProblem = NonNullable<Download["error"]>;

/** Why there is no subtitle, and what the owner can do. The refusals of a search have the same codes. `{site}`
 * is the one it is about, or all of them. */
export const DOWNLOAD_PROBLEMS: Record<Exclude<DownloadProblem, "rate_limit">, string> = {
  too_large: "This file is too large for a subtitle. Take another result.",
  web_page: "{site} sent a web page in place of the subtitle. Try again later, or take another result.",
  archive: "This file is an archive and not a subtitle. Take another result.",
  empty: "This file is empty. Take another result.",
  not_subtitle: "SubMon cannot read this file as a subtitle. Take another result.",
  too_few_lines: "This file has fewer than five lines. Take another result.",
  folder_read_only:
    "The folder of this video is mounted read-only. Mount it with write access, then try again.",
  folder_not_permitted:
    "SubMon may not write in the folder of this video. Check its owner and permissions, then try again.",
  disk_full: "The disk of this video is full. Make room on it, then try again.",
  folder_not_supported:
    "The disk or share of this video cannot save a file without risk to others. SubMon needs another one to save on.",
  folder_not_writable:
    "SubMon could not save a file in the folder of this video. Look into its log for the reason.",
  folder_elsewhere:
    "The library folder leads to another place than when you allowed SubMon to save in it. If that is right, allow it again.",
  unfinished_changes:
    "An earlier change of a file in this library folder is not finished. If its disk or share is away, bring it back, then try again.",
  name_taken:
    "There is a file with the name that this subtitle needs, and SubMon replaces none. Move it or give it another name, then try again.",
  no_app_key: "This SubMon has no key for {site}. The settings say what to do.",
  no_account: "No subtitle site is on. Turn one on in the settings.",
  auth: "{site} refused your account or key. Enter it again in the settings.",
  password_lost:
    "SubMon can no longer read the stored password or key for {site}. Enter it again in the settings.",
  language_not_offered:
    "None of the sites that are on can look for this language and this video, so another search will not help.",
  unknown_file: "This video is no longer there. Scan its folder to see what became of it.",
  not_identified:
    "The media server does not say which film or episode this is. Correct it there, then search again.",
  search_again: "These results are too old. Search again.",
  video_changed: "The video was changed after the search. Search again for the one that is there now.",
  folder_away: "The folder of this video was not available. Bring its disk or share back, then try again.",
  not_allowed:
    "SubMon may not save subtitles in this library folder. Allow it in the settings, then try again.",
  name_too_long:
    "With a language added, the name of this video is too long for the disk. Give it a shorter one.",
  not_wanted: "By the time it was here the video had one, or its profile no longer asked for it.",
  discarded: "You discarded it.",
  changed_since:
    "The subtitle that was to be replaced was changed or removed meanwhile, so SubMon did not touch it.",
  another_tried: "It did not surely fit, so SubMon went on to the next one.",
  same_text: "It is the same as one from another site that SubMon had tried already.",
  interrupted:
    "SubMon ended before it had the subtitle, which {site} may have counted as a download. Search again.",
  unexpected: "Something went wrong in SubMon. Look into its log for the reason, or try again.",
  transient: "{site} did not answer properly. Try again in a moment.",
  permanent: "{site} gave an answer that SubMon cannot use. Take another result.",
};
/** Why the timing of a subtitle that is there could not be checked. */
export const CHECK_PROBLEMS: Record<NonNullable<TimingCheck["error"]>, string> = {
  too_large: "This file is too large for a subtitle, so its timing cannot be checked.",
  web_page: "This file is a web page and not a subtitle.",
  archive: "This file is an archive and not a subtitle.",
  empty: "This file is empty.",
  not_subtitle: "SubMon cannot read this file as a subtitle with times, so its timing cannot be checked.",
  too_few_lines: "This file has fewer than five lines, too few to compare them with the video.",
  picture: "This subtitle holds pictures and no text, so its timing cannot be checked.",
  subtitle_changed:
    "The subtitle was changed or removed since SubMon last looked. Scan its folder, then check it again.",
  subtitle_unreadable: "SubMon cannot read this file. Check its permissions, then try again.",
  video_changed:
    "The video was changed or removed since SubMon last looked. Scan its folder, then try again.",
  folder_away: "The folder of this video was not available. Bring its disk or share back, then try again.",
  interrupted: "SubMon ended before the check did. Check the timing again.",
  unexpected: DOWNLOAD_PROBLEMS.unexpected,
  unfinished_changes:
    "The correction was not finished, and its library folder no longer waits for that. If the subtitle is missing, its original is beside the video, in a file with a hidden name that starts with .submon-",
};
/** Why there is no clip to watch. */
export const CLIP_PROBLEMS: Record<NonNullable<ClipItem["error"]>, string> = {
  folder_away: CHECK_PROBLEMS.folder_away,
  video_changed: CHECK_PROBLEMS.video_changed,
  unreadable: "SubMon cannot make a clip of this video, as it cannot read it.",
  too_slow: "Making the clip took too long, so SubMon gave it up.",
  no_space: "There is too little space in the config folder of SubMon for a clip. Make room, then try again.",
  unexpected: "The clip could not be made. The log of SubMon says more.",
};
/** In the settings, beside the site itself. */
export function siteProblem(problem: NonNullable<Provider["problem"]>, { name, needs }: Provider): string {
  if (problem === "no_app_key")
    return `This SubMon has no key for ${name}, so it cannot search there. Set SUBMON_OPENSUBTITLES_KEY where you start SubMon, as its install guide shows, and start it again.`;
  if (needs === "nothing") return `${name} refused what SubMon asked. Try again later, or turn it off.`;
  if (problem === "auth") return `${name} refused your ${needs}. Enter it again.`;
  return `SubMon can no longer read the stored ${needs === "key" ? "key" : "password"} for ${name}. Enter it again.`;
}
const isDownloadProblem = (code: string): code is keyof typeof DOWNLOAD_PROBLEMS =>
  Object.hasOwn(DOWNLOAD_PROBLEMS, code);

/** Without a `site` it is about all of them. `other` is for a code that has no sentence here. */
export function whyNotSaved(code: string, retryAt: string | null, site?: string, other = ""): string {
  if (code === "rate_limit")
    return `${site ? `${site} allows` : "The subtitle sites allow"} no more for now. Try again ${retryAt ? when(retryAt) : "later"}.`;
  if (!isDownloadProblem(code)) return other;
  const text = DOWNLOAD_PROBLEMS[code];
  return text.replace(
    "{site}",
    site ?? (text.startsWith("{site}") ? "The subtitle sites" : "the subtitle sites"),
  );
}

const [PROVIDERS, LIBRARIES] = [
  ["/settings/providers", "Subtitle providers"],
  ["/settings/libraries", "Libraries"],
] as const;
const REPAIRS: Partial<Record<DownloadProblem, readonly [to: string, name: string]>> = {
  ...{ no_app_key: PROVIDERS, no_account: PROVIDERS, auth: PROVIDERS, password_lost: PROVIDERS },
  language_not_offered: PROVIDERS,
  ...{ not_allowed: LIBRARIES, folder_elsewhere: LIBRARIES },
};
/** The settings where it can be put right. */
export const repairOf = (code: string) => (isDownloadProblem(code) ? REPAIRS[code] : undefined);

/** Why a result stands where it does. */
export const FITS: Record<FoundSubtitle["fit"], string> = {
  hash: "Made for this file",
  file: "Same file name as yours",
  release: "Same release as this file",
  source: "Same source as this file",
  other: "Not known to fit this file",
};

/** What does not give the profile what it wants. After the first sentence comes that it does not count. */
export const APART: Record<NonNullable<FoundSubtitle["apart"]>, [heading: string, why: string]> = {
  region_not_stated: ["Region not stated", "The site does not say for which region these are."],
  other_region: ["For another region", "Your profile does not ask for this region."],
  forced_only: ["Forced", "These have only a few lines, such as those in a foreign language."],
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
  { nameOf, server }: ReviewContext,
): { wrong: string; advice: string } {
  const { places, reason, detected, name_language, language, suggestion, example, state } = item;
  const found = detected?.language ?? detected?.runner_up ?? null;
  switch (tab) {
    case "language": {
      const [wrong, advice] = reason ? REVIEW_LANGUAGE[reason] : ["Its language is not known.", NAME_IT];
      return { wrong, advice: advice === NAME_IT && example ? `${NAME_IT}, such as ${example}` : advice };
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
            wrong: `It may belong to ${places.length === 1 ? "this video" : "one of these videos"}, but its name is another.`,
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

/** Why the media server cannot be read, after its name. */
export const SERVER_PROBLEMS: Record<NonNullable<Attention["problem"]>, string> = {
  unreachable: "does not answer",
  refused: "wants you to sign in again",
  wrong_server: "is not what answers at its address",
  bad_answer: "gives answers that SubMon cannot read",
  busy: "is busy",
  another_server: "is not the server that answers at its address",
  not_administrator: "does not show everything to this user",
  encryption_required: "only allows an encrypted address",
};

export const SCHEDULES: Record<Settings["schedule"], string> = {
  nightly: "Every night at 04:00",
  six_hours: "Every 6 hours",
  manual: "Only when I ask",
};

export const TIMING_CHECKS: Record<Settings["timing_check"], string> = {
  always: "Always",
  unless_exact_file: "Unless it was made for this file",
  never: "Never",
};

export const PROFILE_OPTIONS = {
  count_text: "Subtitles as text",
  count_picture: "Subtitles as pictures",
  hearing_impaired: "Subtitles for the hearing impaired",
} satisfies Partial<Record<keyof Profile, string>>;

export const HEARING_IMPAIRED: Record<Profile["hearing_impaired"], string> = {
  accept: "count too",
  require: "are the only ones that count",
  reject: "do not count",
};

/** What an option of a profile is set to, after its name in PROFILE_OPTIONS. */
export const optionSaid = (value: boolean | Profile["hearing_impaired"] | undefined) =>
  typeof value === "string" ? HEARING_IMPAIRED[value] : value ? "count" : "do not count";

/** The same where each stands alone. */
export const HEARING_IMPAIRED_CHOICES: typeof HEARING_IMPAIRED = {
  accept: "Count too",
  require: "Only these count",
  reject: "Do not count",
};

/** Of a profile that is picked for titles: none. */
export const AS_ITS_FOLDER = "As set for its folder";

/** For the filter of the history. */
export const EVENT_KINDS: Record<EventKind, string> = {
  added: "New",
  replaced: "Replaced",
  gone: "Gone",
  back: "Back",
  identified: "Named by the server",
  moved: "Moved to another title",
  unidentified: "Lost its title",
  renamed: "Title renamed",
  corrected: "Title corrected",
  profile_picked: "Profile chosen",
  profile_created: "Profile created",
  profile_changed: "Profile changed",
  profile_folders_changed: "Folders of a profile",
  profile_deleted: "Profile deleted",
  settings_changed: "Settings",
  subtitle_saved: "Subtitle downloaded",
  subtitle_undone: "Download undone",
  subtitle_retimed: "Timing corrected",
  subtitle_restored: "Correction undone",
};

/** Why something is in the history. The API does not list these codes, so an unknown one is not told. */
export const EVENT_REASONS: Readonly<Record<string, string>> = {
  new_file: "A scan found it for the first time.",
  found_again: "A scan found it again, unchanged.",
  found_again_changed: "A scan found it again, with another size or time.",
  size_or_time_changed: "The file has the same name as before, but another size or time.",
  not_found: "A scan of the folder no longer found it.",
  excluded: "The settings of its folder leave it out now.",
  found_on_server: "The media server lists this file.",
  episode_changed: "The media server lists it as another episode.",
  title_changed: "The media server lists it under another title.",
  title_corrected: "The title was corrected on the media server.",
  ids_changed: "The media server says that this title is another one.",
  name_changed: "The media server gives another name or year.",
  owner_picked: "It was chosen for this title.",
};
