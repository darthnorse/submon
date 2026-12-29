import type { Download, VideoFile } from "../api";
import { isWaitedFor } from "./reasons";
import { isolated } from "./text";

/** The language as a profile names it, without a region. */
export const baseOf = (code: string) => code.split("-")[0] ?? code;

/** Goes on only after something that takes its time: an answer of the owner, the provider or a disk. */
const isHeldUp = ({ state, retry_at, error }: Download) =>
  state === "asking" || (state === "waiting" && retry_at !== null) || error === "folder_away";

/** Milliseconds until the next look at them, or false when nothing goes on. */
export function paceOf(downloads: readonly Download[] | undefined): number | false {
  const active = downloads?.filter(({ is_active }) => is_active) ?? [];
  if (active.length === 0) return false;
  return active.every(isHeldUp) ? 5_000 : 1_000;
}

/** What can be searched for, without regions. Of what SubMon has not read yet, it soon knows more. */
export const lackedBy = (file: VideoFile): string[] =>
  file.languages
    .filter((each) => each.status === "missing" || (each.status === "unknown" && !isWaitedFor(each, file)))
    .map(({ language }) => language);

/** What is told of the downloads, by their language without a region, the newest first. One that asks something,
 * goes on or can be undone always is. Of the others only the last one, and only while the language is lacked. */
export function toldOf(downloads: readonly Download[], lacked: readonly string[]): Map<string, Download[]> {
  const told = new Map<string, Download[]>();
  const known = new Set<string>();
  const paths = new Set<string>();
  for (const download of downloads) {
    const language = baseOf(download.language);
    const isLast = !known.has(language);
    known.add(language);
    // A later one could only get the same name after somebody had removed this file.
    const canUndo = download.can_undo && download.path !== null && !paths.has(download.path);
    if (download.path !== null) paths.add(download.path);
    if (download.is_active || canUndo || (isLast && lacked.includes(language)))
      told.set(language, [...(told.get(language) ?? []), download]);
  }
  return told;
}

export type Timing = NonNullable<Download["timing"]>;

const REFERENCES: Record<NonNullable<Timing["reference"]>, string> = {
  subtitle: "the subtitles built into the video",
  audio: "the speech in the video",
};

/** Less than this is not a change that anybody sees. */
const LEAST_SHIFT = 0.05;
const LEAST_DRIFT = 0.0005;

interface Shift {
  offset: number | null;
  scale: number | null;
}

/** What a correction does, each way to say it: "moved … later", or "moves the text … later". */
function shiftSaid({ offset, scale }: Shift, moved: string, adjusted: string): string {
  const changes = [];
  if (offset !== null && Math.abs(offset) >= LEAST_SHIFT)
    changes.push(`${moved} ${Math.abs(offset).toFixed(1)} seconds ${offset > 0 ? "later" : "earlier"}`);
  if (scale !== null && Math.abs(scale - 1) >= LEAST_DRIFT)
    changes.push(`${adjusted} the speed of the video`);
  return changes.join(" and ");
}

export const wasMoved = (shift: Shift) => shiftSaid(shift, "moved", "adjusted to") || "corrected";
const moves = (shift: Shift) =>
  shiftSaid(shift, "moves the text", "adjusts it to") || "changes the times of the text";

/** For a correction that could not be confirmed: before it is used, and after. */
export const likelySaid = (shift: Shift) =>
  `There is a correction that is likely, but not certain: it ${moves(shift)}. Even then some lines may stay wrong.`;
export const LIKELY_USED = "This correction is likely, but not certain, so some lines may stay wrong.";

/** What a correction that is certain would do. */
export const correctionSaid = (shift: Shift) => `A correction ${moves(shift)}.`;

/** What is wrong with the times of a subtitle that a correction is known for. */
export function isOff({ offset, scale, reference }: Pick<Timing, "offset" | "scale" | "reference">): string {
  const against = reference ? REFERENCES[reference] : "the video";
  const drifts = scale !== null && Math.abs(scale - 1) >= LEAST_DRIFT;
  const seconds = offset !== null && Math.abs(offset) >= LEAST_SHIFT ? Math.abs(offset).toFixed(1) : null;
  const shifted = seconds && `${seconds} seconds too ${(offset ?? 0) > 0 ? "early" : "late"}`;
  if (drifts)
    return `The timing drifts away from ${against}, as it was made for another speed${
      shifted ? `. At the start, it is ${shifted}` : ""
    }.`;
  return shifted
    ? `The text comes ${shifted}, compared with ${against}.`
    : `The timing does not match ${against}.`;
}

/** Empty when they left it where it was. */
export const movedByHand = (moved: Timing["moved"]) => {
  const by = Math.abs(moved ?? 0);
  return by < LEAST_SHIFT
    ? ""
    : `You moved the text ${by.toFixed(1)} seconds ${(moved ?? 0) > 0 ? "later" : "earlier"}.`;
};

/** What was done to the timing, and what it was compared with. */
export function timingSaid(timing: Timing): string {
  const byHand = movedByHand(timing.moved);
  if (byHand && timing.verdict === "not_checked") return byHand;
  return `${checkSaid(timing)}${byHand && ` ${byHand}`}`;
}

function checkSaid({ verdict, reference, suggestion, too_few_lines, ...shift }: Timing): string {
  if (verdict === "not_checked") return "Timing not checked when it was saved.";
  const against = reference && REFERENCES[reference];
  if (verdict === "already_synced") return `Timing checked: it matches ${against}.`;
  if (verdict === "corrected") {
    const done = shiftSaid(shift, "moved", "adjusted to");
    return `Timing corrected${done && `: ${done}`} to match ${against}.`;
  }
  const unsure = too_few_lines
    ? "The timing could not be confirmed, as this subtitle has too few lines for that."
    : against
      ? `SubMon could not confirm that the timing matches ${against}.`
      : "SubMon found nothing in the video to compare the timing with.";
  if (!suggestion?.is_used) return unsure;
  return suggestion.like_another
    ? `Timing corrected: ${wasMoved(suggestion)}, as for another episode of the same release.`
    : `Timing corrected as you chose: ${wasMoved(suggestion)}.`;
}

/** What the text itself says of its language, where that is not simply the one that was asked for. Related
 * languages, and those that SubMon cannot tell, look like others: it did not ask about these. */
export function languageSaid(
  { detected, language, language_name, question }: Download,
  nameOf: (code: string) => string,
): string | null {
  if (!detected) return null;
  const wanted = isolated(language_name);
  if (question === "mixed_languages") return `The text is in more than one language, not only in ${wanted}.`;
  const found = detected.language ?? detected.runner_up;
  if (question === "other_language" && found && baseOf(found) !== baseOf(language))
    return `The text looks like ${isolated(nameOf(found))}, not ${wanted}.`;
  switch (detected.reason) {
    case "too_short":
      return `The text is too short to tell whether it is ${wanted}.`;
    case "low_confidence":
      return `SubMon could not tell from the text whether it is ${wanted}.`;
    default:
      if (question === "language_unconfirmed")
        return `SubMon cannot tell from the text for certain that it is ${wanted}.`;
      return question === "other_language" ? `The text does not look like ${wanted}.` : null;
  }
}

/** Languages without a code of two letters. Emby knows none of them, and Jellyfin not all, as was measured.
 * `sh` has one, which neither knows. */
export const isRarelyKnown = (language: string) => /^(sh|[a-z]{3})$/.test(baseOf(language));
export const RARELY_KNOWN = "Your media server may not show the name of this language.";
