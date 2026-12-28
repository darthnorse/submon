import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import { type Language, type Profile, profilesQuery, queryClient, type Rule } from "../api";
import { later, page, refusal, serve, show } from "../test-api";
import { foundFirst, inOrder, Languages, matching, moved, rulesFor } from "./Languages";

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

test("those of the browser come next, before the alphabet", () => {
  const more = [...all, language("zu", "Zulu"), language("he", "Hebrew")];
  expect(inOrder(more, ["zu-ZA", "he-IL", "en-US"])).toEqual(["en", "es", "zu", "he", "sq", "nb"]);
  expect(inOrder(more, ["no", "not a tag!"])).toEqual(["en", "es", "nb", "sq", "he", "zu"]);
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

const rule = (code: string): Rule => ({
  language: code,
  choices: [code],
  required: true,
  unless_audio: false,
});
const profile = (version: number, ...wanted: string[]) =>
  ({ id: 1, version, name: "Default", rules: wanted.map(rule) }) as Profile;

function showPage(change: Parameters<typeof serve>[0][string], onSaved = vi.fn()) {
  const stored = { now: profile(1, "en") };
  const sent = serve({
    "GET /languages": () => page(...all),
    "GET /profiles": () => page(stored.now),
    "GET /progress": () => [
      200,
      { scans: 0, waiting: 0, probes: 0, checks: 0, evaluations: 0, subtitles: 0 },
    ],
    "PUT /profiles/1": change,
  });
  return { ...show(<Languages onSaved={onSaved} />), sent, stored, onSaved };
}
const save = async () => fireEvent.click(await screen.findByRole("button", { name: "Save languages" }));

test("a change from elsewhere is shown, and not overwritten before the owner saw it", async () => {
  const { sent, stored, onSaved } = showPage(({ body }) =>
    body.version === stored.now.version
      ? [200, profile(3, "en", "es")]
      : refusal(409, "profile_changed", "Somebody else changed this profile."),
  );
  fireEvent.click(await screen.findByRole("checkbox", { name: /Spanish/ }));
  stored.now = profile(2, "sq", "nb");
  await act(() => queryClient.refetchQueries(profilesQuery));
  await save();
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toContain("Albanian, Norwegian Bokmål");
  expect(sent.map(({ body }) => body.version)).toEqual([1]);
  expect(onSaved).not.toHaveBeenCalled();
  await save();
  await waitFor(() => expect(onSaved).toHaveBeenCalledOnce());
  expect(sent[1]?.body).toMatchObject({ version: 2, rules: [{ language: "en" }, { language: "es" }] });
});

test("what was saved can be changed and saved again on the same page", async () => {
  let version = 1;
  const { sent, onSaved } = showPage(() => {
    version += 1;
    return [200, profile(version, "en")];
  });
  await save();
  await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
  await save();
  await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(2));
  expect(sent.map(({ body }) => body.version)).toEqual([1, 2]);
});

test("saving does not go on from a page that was left", async () => {
  const { answer, give } = later();
  const { onSaved, unmount, sent } = showPage(() => answer);
  await save();
  await waitFor(() => expect(sent).toHaveLength(1));
  unmount();
  await act(async () => give([200, profile(2, "en")]));
  await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
  expect(onSaved).not.toHaveBeenCalled();
});

test("what was counted before the languages were saved is old", async () => {
  const { onSaved } = showPage(() => [200, profile(2, "en")]);
  queryClient.setQueryData(["overview", {}], {});
  await save();
  await waitFor(() => expect(onSaved).toHaveBeenCalledOnce());
  expect(queryClient.getQueryState(["overview", {}])?.isInvalidated).toBe(true);
});
