import { type RefObject, useLayoutEffect } from "react";

/** Keeps what stands at the bottom of the window above the keyboard of a phone, which covers the page without making
 * it smaller, and keeps the field that has the focus above both. */
export function useAboveKeyboard(of: RefObject<HTMLElement | null>, isOn: boolean) {
  useLayoutEffect(() => {
    const element = of.current;
    if (!isOn || !element) return;
    const view = window.visualViewport;
    const { style } = document.documentElement;
    const measure = () => {
      // Someone who zooms in sees less of the page too, without a keyboard.
      const keyboard = view && view.scale < 1.05 ? innerHeight - view.height - view.offsetTop : 0;
      style.setProperty("--keyboard", `${Math.max(0, Math.round(keyboard))}px`);
      style.setProperty("--covered", `${element.offsetHeight}px`);
    };
    const measuredField = () => {
      measure();
      const field = document.activeElement;
      return field?.matches("input, select") && !element.contains(field) ? field : null;
    };
    const show = () => measuredField()?.scrollIntoView({ block: "nearest" });
    // The bars of Safari change their size while the page is scrolled. A field that has left the window stays out.
    const keep = () => {
      const field = measuredField();
      const { top } = field?.getBoundingClientRect() ?? { top: -1 };
      if (top >= 0 && top < innerHeight) field?.scrollIntoView({ block: "nearest" });
    };
    show();
    const observer = new ResizeObserver(keep);
    observer.observe(element);
    view?.addEventListener("resize", keep);
    view?.addEventListener("scroll", measure);
    document.addEventListener("focusin", show);
    return () => {
      observer.disconnect();
      view?.removeEventListener("resize", keep);
      view?.removeEventListener("scroll", measure);
      document.removeEventListener("focusin", show);
      style.removeProperty("--keyboard");
      style.removeProperty("--covered");
    };
  }, [of, isOn]);
}
