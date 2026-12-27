import { cleanup } from "@testing-library/react";
import { afterEach, beforeEach, vi } from "vitest";

/** jsdom has no way to ask what the device prefers, no modal dialogs and nothing to scroll. */
export const device = { dark: false, changed: new Set<() => void>() };

beforeEach(() => {
  localStorage.clear();
  history.replaceState(null, "", "/");
  device.dark = false;
  device.changed.clear();
  vi.stubGlobal("matchMedia", () => ({
    get matches() {
      return device.dark;
    },
    addEventListener: (_: string, listener: () => void) => device.changed.add(listener),
    removeEventListener: (_: string, listener: () => void) => device.changed.delete(listener),
  }));
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      disconnect() {}
    },
  );
  Element.prototype.scrollIntoView ??= () => {};
  HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
    this.open = true;
  };
});

afterEach(cleanup);
