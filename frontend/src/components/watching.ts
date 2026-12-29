import type { WatchedLine } from "../api";

/** The shift is counted in tenths of a second, as 0.1 thirteen times is not 1.3. */
export const inSeconds = (tenths: number) => tenths / 10;

/** What is on the picture at this time of the video, the first one first. */
export function textAt(lines: readonly WatchedLine[], seconds: number, tenths: number): string[] {
  const shift = inSeconds(tenths);
  return lines
    .filter(({ start, end }) => start + shift <= seconds && seconds < end + shift)
    .map(({ text }) => text);
}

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
