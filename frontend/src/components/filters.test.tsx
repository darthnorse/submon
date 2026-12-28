import { act, renderHook } from "@testing-library/react";
import { BrowserRouter } from "react-router";
import { expect, test } from "vitest";
import { useFilters, useTyped } from "./filters";

const DEFAULTS = { show: "all", language: "", row: "" };

function open(address: string) {
  history.replaceState(null, "", address);
  const { result } = renderHook(() => useFilters(DEFAULTS, ["row"]), { wrapper: BrowserRouter });
  return {
    values: () => result.current[0],
    change: (changes: Partial<typeof DEFAULTS>) => act(() => result.current[1](changes)),
  };
}

test("filters come from the address and go back into it", () => {
  const filters = open("/library?show=missing");
  expect(filters.values()).toEqual({ show: "missing", language: "", row: "" });
  filters.change({ language: "es-419" });
  expect(location.search).toBe("?show=missing&language=es-419");
  expect(open(`/library${location.search}`).values()).toEqual({
    show: "missing",
    language: "es-419",
    row: "",
  });
});

test("a page from when the lists had some is ignored, and goes with the first change", () => {
  const filters = open("/library?show=missing&page=3");
  expect(filters.values()).toEqual({ show: "missing", language: "", row: "" });
  filters.change({ row: "7" });
  expect(location.search).toBe("?show=missing&row=7");
});

test("what is not chosen is not in the address, and what belongs to others stays there", () => {
  const filters = open("/library?show=missing&selected=9");
  filters.change({ show: "all" });
  expect(location.search).toBe("?selected=9");
});

test("a chosen row goes with its list", () => {
  const filters = open("/library?show=missing");
  const before = history.length;
  filters.change({ row: "7" });
  expect(filters.values()).toMatchObject({ show: "missing", row: "7" });
  filters.change({ show: "all" });
  expect(location.search).toBe("");
  expect(history.length).toBe(before);
});

test("what was sent and comes back late does not replace what was typed since", () => {
  const { result, rerender } = renderHook(({ value }) => useTyped(value, () => {}), {
    initialProps: { value: "" },
  });
  const type = (text: string) =>
    act(() => {
      result.current.setTyped(text);
      result.current.send(text);
    });
  type("a");
  type("ab");
  rerender({ value: "a" });
  expect(result.current).toMatchObject({ typed: "ab", replaced: 0 });
  rerender({ value: "ab" });
  expect(result.current).toMatchObject({ typed: "ab", replaced: 0 });
  rerender({ value: "a" });
  expect(result.current).toMatchObject({ typed: "a", replaced: 1 });
});
