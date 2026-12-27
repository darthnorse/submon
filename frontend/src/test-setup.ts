import { cleanup } from "@testing-library/react";
import { afterEach, beforeEach, vi } from "vitest";

/** jsdom has no way to ask what the device prefers, no modal dialogs and nothing to scroll. */
export const device = { dark: false, isTouched: false, changed: new Set<() => void>() };

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  history.replaceState(null, "", "/");
  device.dark = false;
  device.isTouched = false;
  device.changed.clear();
  vi.stubGlobal("matchMedia", (query: string) => ({
    get matches() {
      return query === "(pointer: coarse)" ? device.isTouched : device.dark;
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
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      tell: (seen: { isIntersecting: boolean }[]) => void;
      constructor(tell: (seen: { isIntersecting: boolean }[]) => void) {
        this.tell = tell;
      }
      observe() {
        this.tell([{ isIntersecting: true }]);
      }
      disconnect() {}
    },
  );
  Element.prototype.scrollIntoView ??= () => {};
  HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
    this.open = false;
    this.dispatchEvent(new Event("close"));
  };
});

afterEach(cleanup);
