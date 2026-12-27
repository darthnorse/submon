import type { Download, FileLanguage, VideoFile } from "../api";
import { isolated } from "./text";

const ACTIVE: readonly Download["state"][] = ["waiting", "fetching", "checking", "asking", "saving"];
export const isActive = ({ state }: Download) => ACTIVE.includes(state);

/** The language as a profile names it, without a region. */
export const baseOf = (code: string) => code.split("-")[0] ?? code;

/** Goes on only after something that takes its time: an answer of the owner, the provider or a disk. */
const isHeldUp = ({ state, retry_at, error }: Download) =>
  state === "asking" || (state === "waiting" && retry_at !== null) || error === "folder_away";

/** Milliseconds until the next look at them, or false when nothing goes on. */
export function paceOf(downloads: readonly Download[] | undefined): number | false {
  const active = downloads?.filter(isActive) ?? [];
  if (active.length === 0) return false;
  return active.every(isHeldUp) ? 5_000 : 1_000;
}

export const missingIn = (file: VideoFile): FileLanguage[] =>
  file.languages.filter(({ status }) => status === "missing");

/** The last download of each language, by its code without a region. One that brought nothing is of no interest
 * once the language is there. */
export function lastOf(downloads: readonly Download[], file: VideoFile): Map<string, Download> {
  const missing = missingIn(file).map(({ language }) => language);
  const last = new Map<string, Download>();
  for (const download of downloads) {
    const language = baseOf(download.language);
    if (!last.has(language)) last.set(language, download);
  }
  for (const [language, download] of last)
    if (!isActive(download) && download.state !== "saved" && !missing.includes(language))
      last.delete(language);
  return last;
}

export type Timing = NonNullable<Download["timing"]>;

const REFERENCES: Record<Timing["reference"], string> = {
  subtitle: "a text inside the video",
  audio: "the sound of the video",
};

/** Less than this is not a change that anybody sees. */
const LEAST_SHIFT = 0.05;
const LEAST_DRIFT = 0.0005;

/** What was done to the timing, and what it was compared with. */
export function timingSaid({ verdict, reference, offset, scale, split }: Timing): string {
  const against = REFERENCES[reference];
  if (verdict === "already_synced") return `The timing fits ${against}.`;
  if (verdict === "unconfirmed") return `SubMon could not confirm that the timing fits ${against}.`;
  const changes = [];
  if (split) changes.push("moved in parts");
  if (offset !== null && Math.abs(offset) >= LEAST_SHIFT)
    changes.push(`moved ${Math.abs(offset).toFixed(1)} seconds ${offset > 0 ? "later" : "earlier"}`);
  if (scale !== null && Math.abs(scale - 1) >= LEAST_DRIFT)
    changes.push("adjusted to the speed of the video");
  return `The timing was ${changes.join(" and ") || "corrected"}, and now fits ${against}.`;
}

/** What the text itself says of its language, where that is not simply the one that was asked for. */
export function languageSaid(
  { detected, language, language_name }: Download,
  nameOf: (code: string) => string,
): string | null {
  if (!detected) return null;
  const wanted = isolated(language_name);
  const found = detected.language ?? detected.runner_up;
  switch (detected.reason) {
    case "mixed":
      return `The text is in more than one language, not only in ${wanted}.`;
    case "too_short":
      return `The text is too short to tell whether it is ${wanted}.`;
    case "low_confidence":
      return `SubMon could not tell from the text whether it is ${wanted}.`;
    default:
      return found && baseOf(found) !== baseOf(language)
        ? `The text looks like ${isolated(nameOf(found))}, not ${wanted}.`
        : null;
  }
}

/** Languages without a code of two letters. Emby knows none of them, and Jellyfin not all, as was measured.
 * `sh` has one, which neither knows. */
export const isRarelyKnown = (language: string) => /^(sh|[a-z]{3})$/.test(baseOf(language));
export const RARELY_KNOWN = "Your media server may not show the name of this language.";
