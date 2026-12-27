import { render, screen } from "@testing-library/react";
import { useRef } from "react";
import { beforeEach, expect, test, vi } from "vitest";
import { useAboveKeyboard } from "./keyboard";

let tellSize = () => {};
let scrolled: string[] = [];

beforeEach(() => {
  scrolled = [];
  const view = Object.assign(new EventTarget(), { scale: 1, height: innerHeight, offsetTop: 0 });
  vi.stubGlobal("visualViewport", view);
  vi.stubGlobal(
    "ResizeObserver",
    class {
      constructor(tell: () => void) {
        tellSize = tell;
      }
      observe() {}
      disconnect() {}
    },
  );
  vi.spyOn(Element.prototype, "scrollIntoView").mockImplementation(function scroll(this: Element) {
    scrolled.push(this.id);
  });
});

function Form() {
  const bar = useRef<HTMLDivElement>(null);
  useAboveKeyboard(bar, true);
  return (
    <>
      <input id="field" />
      <div ref={bar}>
        <button type="button">Save</button>
      </div>
    </>
  );
}

function show(top: number) {
  render(<Form />);
  const field = screen.getByRole("textbox");
  field.getBoundingClientRect = () => new DOMRect(0, top, 100, 40);
  field.focus();
  return field;
}

test.each([-300, 100, innerHeight + 300])(
  "a field that gets the focus at %i px is brought into sight",
  (top) => {
    show(top);
    expect(scrolled).toEqual(["field"]);
  },
);

test.each([
  ["the window", () => visualViewport?.dispatchEvent(new Event("resize"))],
  ["the bar", () => tellSize()],
])("with another size of %s only a field in sight is kept there", (_, change) => {
  const field = show(100);
  scrolled = [];
  change();
  expect(scrolled).toEqual(["field"]);
  for (const top of [-300, innerHeight + 300]) {
    field.getBoundingClientRect = () => new DOMRect(0, top, 100, 40);
    change();
  }
  expect(scrolled).toEqual(["field"]);
});
