import { expect, test } from "vitest";
import type { Language, Profile } from "../api";
import { foundFirst, inOrder, matching, moved, rulesFor } from "./Languages";

const language = (code: string, name: string, files = 0, variants: string[] = [code]): Language => ({
  code,
  name,
  files,
  variants: variants.map((each) => ({
    code: each,
    name: each === "es-419" ? "Latin American Spanish" : name,
  })),
});
const spanish = language("es", "Spanish", 40, ["es", "es-419", "es-ES"]);
const all = [
  language("sq", "Albanian"),
  language("en", "English", 90),
  spanish,
  language("nb", "Norwegian Bokmål"),
];
const codes = (languages: Language[]) => languages.map(({ code }) => code);

test("those of the library come first, the most frequent at the top, then the alphabet", () => {
  expect(inOrder([language("zu", "Zulu"), ...all].reverse())).toEqual(["en", "es", "sq", "nb", "zu"]);
});

test("a language is found by its name, a variant or its code, whatever the accents", () => {
  expect(codes(matching(all, "bokmal"))).toEqual(["nb"]);
  expect(codes(matching(all, " LATIN american"))).toEqual(["es"]);
  expect(codes(matching(all, "sq"))).toEqual(["sq"]);
  expect(codes(matching(all, "xyz"))).toEqual([]);
  expect(matching(all, " ")).toHaveLength(4);
});

test("it is noticed when more were found than the order knows", () => {
  expect(foundFirst(all, ["en", "es", "sq", "nb"])).toBe(true);
  expect(foundFirst([...all, language("zu", "Zulu", 1)], ["en", "es", "sq", "nb", "zu"])).toBe(false);
});

test("a language can be moved, and not beyond the ends", () => {
  expect(moved(["en", "es", "sv"], "sv", -1)).toEqual(["en", "sv", "es"]);
  expect(moved(["en", "es", "sv"], "en", 1)).toEqual(["es", "en", "sv"]);
  expect(moved(["en", "es"], "es", 1)).toEqual(["en", "es"]);
  expect(moved(["en", "es"], "en", -1)).toEqual(["en", "es"]);
});

test("kept languages keep their rule, new ones accept every variant", () => {
  const kept = { language: "en", choices: ["en-GB"], required: false, unless_audio: true };
  const profile = { rules: [kept] } as unknown as Profile;
  expect(rulesFor(["es", "en"], profile, all)).toEqual([
    { language: "es", choices: ["es", "es-419", "es-ES"], required: true, unless_audio: false },
    kept,
  ]);
});
