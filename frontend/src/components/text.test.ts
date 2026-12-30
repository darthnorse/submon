import { expect, test } from "vitest";
import { clock, parted, roughly, runningTime, size, when } from "./text";

const at = (day: number, hour: number) => new Date(2026, 11, day, hour, 5);

test.each([
  [at(24, 4), "today at 04:05"],
  [at(23, 23), "yesterday at 23:05"],
  [at(22, 4), "22 December 2026 at 04:05"],
])("%s is told as %s", (time, text) => {
  expect(when(time.toISOString(), at(24, 14))).toBe(text);
});

test.each([
  [0, "0 bytes"],
  [999, "999 bytes"],
  [1500, "1.5 KB"],
  [999_600, "1.0 MB"],
  [24_800_000_000, "25 GB"],
])("%i bytes are %s", (bytes, text) => expect(size(bytes)).toBe(text));

test.each([
  [42, "42 s", "0:42"],
  [59.6, "1 min", "1:00"],
  [200, "3 min", "3:20"],
  [3600, "1 h", "1:00:00"],
  [7929, "2 h 12 min", "2:12:09"],
])("%f seconds are %s, or %s on a clock", (seconds, length, place) => {
  expect(runningTime(seconds)).toBe(length);
  expect(clock(seconds)).toBe(place);
});

test("a path is a folder and a name", () => {
  expect(parted("Film/a.mkv")).toEqual(["Film", "a.mkv"]);
  expect(parted("a.mkv")).toEqual(["", "a.mkv"]);
});

test.each([
  [1, "about a day"],
  [2, "about 2 days"],
  [13, "about 13 days"],
  [14, "about 2 weeks"],
  [59, "about 8 weeks"],
  [60, "about 2 months"],
  [120, "about 4 months"],
])("%i days are %s", (days, text) => expect(roughly(days)).toBe(text));
