import { expect, test } from "vitest";
import { hasLine, inSeconds, movedSaid, savingSaid, textAt } from "./watching";

const line = (start: number, end: number, text = `${start}`) => ({ start, end, text });
const LINES = [line(10, 12), line(11, 13), line(20, 22)];

test.each([
  [9.99, 0, []],
  [10, 0, ["10"]],
  [11.5, 0, ["10", "11"]],
  [12, 0, ["11"]],
  [13, 0, []],
  [11.3, 13, ["10"]],
  [9.7, -13, ["10", "11"]],
])("at %d s, moved by %d tenths", (seconds, tenths, texts) => {
  expect(textAt(LINES, seconds, tenths)).toEqual(texts);
});

test("a line that is moved to before the video begins with it, or is not shown at all", () => {
  expect(textAt([line(1, 3, "a"), line(0.5, 1, "b")], 0, -20)).toEqual(["a"]);
});

test("only a line shorter than the clip says that there is text", () => {
  expect(hasLine(LINES, 12.5, 32.5, 0)).toBe(true);
  expect(hasLine(LINES, 22, 42, 0)).toBe(false);
  expect(hasLine(LINES, 22, 42, 1)).toBe(true);
  expect(hasLine([line(0, 7200)], 22, 42, 0)).toBe(false);
});

test("thirteen steps are 1.3 seconds", () => {
  let tenths = 0;
  for (let step = 0; step < 13; step += 1) tenths += 1;
  expect(inSeconds(tenths)).toBe(1.3);
  expect([movedSaid(13), movedSaid(-4), movedSaid(-20)]).toEqual([
    "1.3 s later",
    "0.4 s earlier",
    "2.0 s earlier",
  ]);
});

test("the button says what is saved", () => {
  expect(
    (
      [
        ["found", 0],
        ["found", 13],
        ["corrected", 0],
        ["corrected", -4],
      ] as const
    ).map(([chosen, tenths]) => savingSaid(chosen, tenths)),
  ).toEqual([
    "Save it anyway",
    "Save with the text 1.3 s later",
    "Save with this correction",
    "Save with this correction, 0.4 s earlier",
  ]);
});
