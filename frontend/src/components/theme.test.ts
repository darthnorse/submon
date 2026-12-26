import { act, renderHook } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import { device } from "../test-setup";
import { useTheme } from "./theme";

const shown = () => document.documentElement.dataset.theme;

async function openPage() {
  vi.resetModules();
  // The file that index.html loads before the page is drawn.
  // @ts-expect-error It is not a module.
  await import("../../public/theme.js");
}

test("follows the device until a theme is chosen, then remembers it", async () => {
  await openPage();
  const { result } = renderHook(useTheme);
  expect([result.current.theme, result.current.isDark, shown()]).toEqual(["device", false, "device"]);

  act(() => {
    device.dark = true;
    for (const changed of device.changed) changed();
  });
  expect([result.current.theme, result.current.isDark]).toEqual(["device", true]);

  act(() => result.current.choose("light"));
  expect([result.current.theme, result.current.isDark, shown()]).toEqual(["light", false, "light"]);

  document.documentElement.dataset.theme = "";
  await openPage();
  expect(shown()).toBe("light");
});

test("can follow the device again", async () => {
  const { result } = renderHook(useTheme);
  act(() => result.current.choose("dark"));
  act(() => result.current.choose("device"));
  await openPage();
  expect(shown()).toBe("device");
});

test("a stored value that means nothing is ignored", async () => {
  localStorage.setItem("theme", "sepia");
  await openPage();
  expect(shown()).toBe("device");
});

test("works where the browser forbids storage", async () => {
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
    throw new DOMException("denied", "SecurityError");
  });
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new DOMException("denied", "SecurityError");
  });
  await openPage();
  const { result } = renderHook(useTheme);
  act(() => result.current.choose("dark"));
  expect([result.current.theme, shown()]).toEqual(["dark", "dark"]);
});
