import { expect, test } from "vitest";
import { heightOf, type Run } from "./squares";

const run = (number: number, name = "Season 1") =>
  ({ name, squares: Array(number).fill({}) }) as unknown as Run;
const measures = { square: 20, gap: 4, apart: 20, label: 20 };

test.each<[string, Run[], number]>([
  ["seasons beside each other", [run(3), run(3)], 40],
  ["a season below another one", [run(8), run(3)], 90],
  ["a season of several rows", [run(25)], 20 + 3 * 24 - 4],
  ["movies, which have no name above them", [run(10, "")], 20],
])("the height of %s", (_, runs, height) => {
  expect(heightOf(runs, 240, measures)).toBe(height);
});
