import { fireEvent, render, screen, within } from "@testing-library/react";
import { expect, test } from "vitest";
import type { CoverageHistory } from "../api";
import { device } from "../test-setup";
import { axisOf, History, linesOf, runsOf, spread } from "./HistoryChart";

const LANGUAGES: Record<string, string> = {
  en: "English",
  sv: "Swedish",
  ar: "العربية",
  pt: "Portuguese",
  zh: "Chinese",
};
const of = (code: string | null) => LANGUAGES[code ?? ""] ?? "";
const names = { of, exact: of };
const none = { embedded: 0, external: 0, missing: 0, unknown: 0, not_needed: 0 };
const history = (days: Record<string, Record<string, number | null>>): CoverageHistory => ({
  from: "2026-11-27",
  to: "2026-12-26",
  languages: Object.entries(days).map(([language, points]) => ({
    language,
    points: Object.entries(points).map(([day, percent]) => ({ ...none, day, percent })),
  })),
});
const TWO = history({
  en: { "2026-12-22": 90, "2026-12-23": 91, "2026-12-26": 94 },
  sv: { "2026-12-22": 60, "2026-12-23": 61, "2026-12-26": 64 },
  de: { "2026-12-01": 10 },
});
const open = (
  its: CoverageHistory,
  wanted = ["sv", "en"],
  state: { isAway?: boolean; isRead?: boolean } = {},
) =>
  render(
    <History history={its} wanted={wanted} names={names} isAway={false} isRead hasOlder={false} {...state} />,
  );

test("a chart begins with the first recorded day, and a day without a record is a gap", () => {
  const { days, lines } = linesOf(TWO, ["sv", "en"], of);
  expect([days[0], days.at(-1), days.length]).toEqual(["2026-12-22", "2026-12-26", 5]);
  expect(lines.map(({ name, values }) => [name, values])).toEqual([
    ["Swedish", [60, 61, undefined, undefined, 64]],
    ["English", [90, 91, undefined, undefined, 94]],
  ]);
  expect(runsOf([60, 61, null, null, 64])).toEqual([[[0, 60], [1, 61]], [[4, 64]]]); // biome-ignore format: As pairs.
});

test.each([
  [[100, 100], 90],
  [[96], 90],
  [[90], 80],
  [[76, 99], 70],
  [[64, 94], 50],
  [[45, 94], 0],
  [[0], 0],
])("for %o the axis begins at %i", (values, low) => {
  const { low: found, ticks } = axisOf([{ language: "en", name: "English", values }]);
  expect([found, ticks[0], ticks.at(-1)]).toEqual([low, low, 100]);
  expect(ticks.length).toBeLessThanOrEqual(6);
});

test("names of lines that end near each other are moved apart, in their order", () => {
  expect(spread([10, 12, 90], 20, 100)).toEqual([10, 30, 90]);
  expect(spread([96, 95, 97], 20, 100)).toEqual([80, 60, 100]);
});

test("each day can be reached by keyboard, with the value of each language", () => {
  open(TWO);
  const slider = screen.getByRole("slider", { name: "Coverage on a day" });
  const said = () => slider.getAttribute("aria-valuetext");
  expect(said()).toBe("Last recorded: Swedish 64%, English 94%");
  fireEvent.focus(slider);
  fireEvent.keyDown(slider, { key: "ArrowLeft" });
  expect(said()).toBe("Friday, 25 December 2026: Swedish not recorded, English not recorded");
  fireEvent.keyDown(slider, { key: "Home" });
  fireEvent.keyDown(slider, { key: "ArrowLeft" });
  expect(said()).toBe("Tuesday, 22 December 2026: Swedish 60%, English 90%");
  expect(document.querySelector(".told")?.textContent).toContain("60% Swedish90% English");
  fireEvent.keyDown(slider, { key: "Escape" });
  expect(document.querySelector(".told")).toBeNull();
  expect(screen.getByText("The scale begins at 50%, not at 0.")).toBeTruthy();
});

test("before a day is chosen the slider says what the picture shows", () => {
  open(
    history({
      en: { "2026-12-22": 90, "2026-12-23": 91 },
      sv: { "2026-12-22": 60, "2026-12-24": 61 },
    }),
  );
  const slider = screen.getByRole("slider");
  expect(slider.getAttribute("aria-valuetext")).toBe("Last recorded: Swedish 61%, English 91%");
  expect(document.querySelector(".ends")?.textContent).toBe("Swedish 61%English 91%");
});

test("the table has every day, the newest first", () => {
  open(TWO);
  const details = screen.getByText("As a table").closest("details") as HTMLDetailsElement;
  details.open = true;
  fireEvent(details, new Event("toggle"));
  const rows = within(screen.getByRole("table")).getAllByRole("row");
  expect(rows.map((row) => [...row.children].map(({ textContent }) => textContent))).toEqual([
    ["Day", "Swedish", "English"],
    ["26 Dec 2026", "64%", "94%"],
    ["25 Dec 2026", "not recorded", "not recorded"],
    ["24 Dec 2026", "not recorded", "not recorded"],
    ["23 Dec 2026", "61%", "91%"],
    ["22 Dec 2026", "60%", "90%"],
  ]);
});

test("many languages, and all on a phone, have a row each", () => {
  const five = history(
    Object.fromEntries(Object.keys(LANGUAGES).map((code) => [code, { "2026-12-25": 80, "2026-12-26": 81 }])),
  );
  open(five, Object.keys(LANGUAGES));
  expect(document.querySelectorAll(".in-row polyline")).toHaveLength(5);
  device.dark = true;
  document.body.replaceChildren();
  open(TWO);
  expect(document.querySelectorAll(".in-row bdi")).toHaveLength(2);
});

test("one day is no history", () => {
  const one = { en: { "2026-12-26": 90 } };
  open(history(one));
  expect(screen.getByText("Starts tomorrow.")).toBeTruthy();
  expect(screen.queryByRole("slider")).toBeNull();
  document.body.replaceChildren();
  open(history({ en: {} }));
  expect(screen.getByText("Starts tomorrow.")).toBeTruthy();
  document.body.replaceChildren();
  open(history({ en: {} }), ["en"], { isRead: false });
  expect(screen.getByText("Starts once your library has been read.")).toBeTruthy();
  document.body.replaceChildren();
  open(history({}), []);
  expect(screen.getByText("Starts once a language is wanted.")).toBeTruthy();
  document.body.replaceChildren();
  open(history(one), ["en"], { isAway: true });
  expect(screen.getByText("Nothing is recorded while a folder is not available.")).toBeTruthy();
});

test("a day on which no video needed a language is told from one without a record", () => {
  open(
    history({
      en: { "2026-12-23": 90, "2026-12-24": 90, "2026-12-26": 91 },
      sv: { "2026-12-23": 60, "2026-12-24": null, "2026-12-26": null },
    }),
  );
  const slider = screen.getByRole("slider");
  expect(slider.getAttribute("aria-valuetext")).toBe("Last recorded: Swedish not needed, English 91%");
  expect(document.querySelector(".ends")?.textContent).toBe("Swedish not neededEnglish 91%");
  fireEvent.focus(slider);
  fireEvent.keyDown(slider, { key: "ArrowLeft" });
  expect(slider.getAttribute("aria-valuetext")).toContain("Swedish not recorded, English not recorded");
  fireEvent.keyDown(slider, { key: "ArrowLeft" });
  expect(slider.getAttribute("aria-valuetext")).toContain("Swedish not needed, English 90%");
  expect(document.querySelector(".told")?.textContent).toContain("not needed Swedish");
  const details = screen.getByText("As a table").closest("details") as HTMLDetailsElement;
  details.open = true;
  fireEvent(details, new Event("toggle"));
  const rows = within(screen.getByRole("table")).getAllByRole("row");
  expect(rows.slice(1).map((row) => row.children[1]?.textContent)).toEqual([
    ...["not needed", "not recorded", "not needed", "60%"],
  ]);
  expect(runsOf([60, null, undefined, 64])).toEqual([[[0, 60]], [[3, 64]]]);
});
