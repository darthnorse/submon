import { expect, test } from "vitest";
import { when } from "./text";

const at = (day: number, hour: number) => new Date(2026, 11, day, hour, 5);

test.each([
  [at(24, 4), "today at 04:05"],
  [at(23, 23), "yesterday at 23:05"],
  [at(22, 4), "22 December 2026 at 04:05"],
])("%s is told as %s", (time, text) => {
  expect(when(time.toISOString(), at(24, 14))).toBe(text);
});
