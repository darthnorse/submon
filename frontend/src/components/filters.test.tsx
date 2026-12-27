import { act, renderHook } from "@testing-library/react";
import { BrowserRouter } from "react-router";
import { expect, test } from "vitest";
import { useFilters } from "./filters";

const DEFAULTS = { show: "all", language: "", page: "1", row: "" };

function open(address: string) {
  history.replaceState(null, "", address);
  const { result } = renderHook(() => useFilters(DEFAULTS, ["row"]), { wrapper: BrowserRouter });
  return {
    values: () => result.current[0],
    change: (changes: Partial<typeof DEFAULTS>) => act(() => result.current[1](changes)),
  };
}

test("filters come from the address and go back into it", () => {
  const filters = open("/library?show=missing&page=3");
  expect(filters.values()).toEqual({ show: "missing", language: "", page: "3", row: "" });
  filters.change({ language: "es-419" });
  expect(location.search).toBe("?show=missing&language=es-419");
  expect(open(`/library${location.search}`).values()).toEqual({
    show: "missing",
    language: "es-419",
    page: "1",
    row: "",
  });
});

test("a change begins at the first page again, and a turn of the page keeps the filters", () => {
  const filters = open("/library?show=missing&page=3");
  filters.change({ page: "4" });
  expect(filters.values()).toMatchObject({ show: "missing", page: "4" });
  filters.change({ show: "unknown" });
  expect(filters.values()).toMatchObject({ show: "unknown", page: "1" });
});

test("what is not chosen is not in the address, and what belongs to others stays there", () => {
  const filters = open("/library?show=missing&selected=9");
  filters.change({ show: "all" });
  expect(location.search).toBe("?selected=9");
});

test("a chosen row stays on its page, and goes with it", () => {
  const filters = open("/library?show=missing&page=3");
  const before = history.length;
  filters.change({ row: "7" });
  expect(filters.values()).toMatchObject({ page: "3", row: "7" });
  expect(history.length).toBe(before);
  filters.change({ page: "4" });
  expect(filters.values()).toMatchObject({ page: "4", row: "" });
  filters.change({ row: "8" });
  filters.change({ show: "all" });
  expect(location.search).toBe("");
});
