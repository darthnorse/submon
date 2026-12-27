import { render, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import { type LanguageState, LanguageTags, stateOf } from "./LanguageTag";

const of = (code: string | null) => ({ sv: "Swedish", es: "Spanish", fa: "فارسی" })[code ?? ""] ?? "";
const names = { of, exact: of, inFileName: () => undefined };
const counted = (counts: Partial<LanguageState>): LanguageState => ({
  language: "sv",
  required: true,
  status: null,
  embedded: 0,
  external: 0,
  missing: 0,
  unknown: 0,
  not_needed: 0,
  ...counts,
});

test.each<[Partial<LanguageState>, string, string, string]>([
  [{ status: "missing" }, "missing", "Missing", "Swedish: missing"],
  [{ status: "unknown" }, "unknown", "Unknown", "Swedish: unknown"],
  [{ status: "both" }, "both", "Both", "Swedish: embedded and external"],
  [{ status: "missing", required: false }, "missing", "Missing, optional", "Swedish: missing, optional"],
  [{ status: "embedded", required: false }, "embedded", "Embedded", "Swedish: embedded"],
  [{ embedded: 9, missing: 2, unknown: 1 }, "missing", "9 of 12", "Swedish: 9 of 12, 2 missing, 1 unknown"],
  [{ external: 9, unknown: 3 }, "unknown", "9 of 12", "Swedish: 9 of 12, 3 unknown"],
  [{ embedded: 12, not_needed: 1 }, "embedded", "All 12", "Swedish: all 12, embedded"],
  [{ external: 12 }, "external", "All 12", "Swedish: all 12, external"],
  [{ embedded: 1, external: 11 }, "both", "All 12", "Swedish: all 12, embedded and external"],
  [{ not_needed: 12 }, "not_needed", "Not needed", "Swedish: not needed"],
])("%o is %s, in short %s", (values, look, text, spoken) => {
  const state = stateOf(counted(values));
  expect(state.look).toBe(look);
  expect(state.text).toBe(text);
  expect(state.spoken("Swedish")).toBe(spoken);
});

test("tags keep their order, leave out what is not needed, and say what they mean", () => {
  render(
    <LanguageTags
      names={names}
      languages={[
        counted({ language: "fa", status: "external" }),
        counted({ language: "es", status: "not_needed" }),
        counted({ status: "unknown" }),
      ]}
      others={["es"]}
      tabStop={1}
    />,
  );
  const tags = screen.getAllByRole("img");
  expect(tags.map((tag) => tag.getAttribute("aria-label"))).toEqual(["فارسی: external", "Swedish: unknown"]);
  expect(tags.map((tag) => tag.tabIndex)).toEqual([-1, 0]);
  expect(tags[1]?.textContent).toContain("sv ?");
  expect(screen.getByText("Spanish")).toBeTruthy();
});

test("nothing is said to be missing before it was checked", () => {
  const { container, rerender } = render(<LanguageTags names={names} languages={[]} />);
  expect(container.textContent).toBe("Not checked yet");
  rerender(<LanguageTags names={names} languages={[counted({ status: "not_needed" })]} />);
  expect(container.textContent).toBe("Nothing needed");
});
