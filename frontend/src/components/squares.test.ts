import { expect, test } from "vitest";
import type { AtlasItem } from "../api";
import { bandOf } from "./squares";

const movies = (number: number) => Array.from({ length: number }, (_, id) => ({ id, name: "", year: 1994 }));
const decade = (skip: number, number: number, listed: number, all: number) =>
  ({
    ...{ type: "decade", id: 1990001, decade: 1990, percent: 40, missing: 700 },
    ...{ embedded: 0, external: all - 700, unknown: 0, not_needed: 0 },
    ...{ skip, listed, movies: movies(number) },
  }) as unknown as AtlasItem;

test.each<[string, AtlasItem, string, boolean]>([
  ["all of a decade", decade(0, 900, 900, 900), "900 movies", true],
  ["those with something missing", decade(0, 3, 3, 900), "3 of 900 movies", true],
  ["the first part", decade(0, 500, 1204, 1204), "1,204 movies, here 1 to 500", true],
  ["the next part", decade(500, 500, 1204, 1204), "1,204 movies, here 501 to 1,000", false],
])("beside %s stands how many there are, and its share only once", (_, item, note, hasShare) => {
  const band = bandOf(item);
  expect(band.note).toBe(note);
  expect(band.share !== null).toBe(hasShare);
  expect(bandOf(item)).toBe(band);
});
