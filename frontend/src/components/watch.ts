import type { ClipItem, WatchedLine } from "../api";

/** The shift is counted in tenths of a second, as 0.1 thirteen times is not 1.3. */
export const inSeconds = (tenths: number) => tenths / 10;
/** What the server accepts, in tenths. */
export const MOST_MOVED = 6_000;

/** What is on the picture at this time of the video, the first one first. */
export const textAt = (lines: readonly WatchedLine[], seconds: number, tenths: number): string[] =>
  lines
    .filter(({ start, end }) => {
      const [from, to] = [start, end].map((time) => Math.max(0, time + inSeconds(tenths))) as [
        number,
        number,
      ];
      return from <= seconds && seconds < to;
    })
    .map(({ text }) => text);

/** Whether a text comes in this part of the video. One that stays for longer than a clip, such as a note of
 * whoever made the subtitle, says nothing about the timing. */
export const hasLine = (lines: readonly WatchedLine[], from: number, to: number, tenths: number): boolean =>
  lines.some(({ start, end }) => {
    const shift = inSeconds(tenths);
    return end - start < to - from && start + shift < to && end + shift > from;
  });

export const movedSaid = (tenths: number) =>
  `${inSeconds(Math.abs(tenths)).toFixed(1)} s ${tenths > 0 ? "later" : "earlier"}`;

export type Chosen = "found" | "corrected";

/** What saving a download does, on its button. */
export function savingSaid(chosen: Chosen, tenths: number): string {
  if (chosen === "corrected")
    return `Save with this correction${tenths === 0 ? "" : `, ${movedSaid(tenths)}`}`;
  return tenths === 0 ? "Save it anyway" : `Save with the text ${movedSaid(tenths)}`;
}

export const CLIP_PROBLEMS: Record<NonNullable<ClipItem["error"]>, string> = {
  folder_away: "The folder of this video is not available. Bring its disk or share back, then try again.",
  video_changed:
    "The video was changed or removed since SubMon last looked. Scan its folder, then try again.",
  unreadable: "SubMon cannot make a clip of this video, as it cannot read it.",
  too_slow: "Making the clip took too long, so SubMon gave it up.",
  no_space: "There is too little space in the config folder of SubMon for a clip. Make room, then try again.",
  unexpected: "The clip could not be made. The log of SubMon says more.",
};
