import { type RefObject, useLayoutEffect, useState } from "react";

/** The width that something has on the page, and the size of a letter there, both in pixels. */
export function useSize(of: RefObject<Element | null>) {
  const [size, setSize] = useState({ width: 480, rem: 16 });
  useLayoutEffect(() => {
    const element = of.current;
    if (!element) return;
    const measure = () => {
      const { width } = element.getBoundingClientRect();
      const rem = Number.parseFloat(getComputedStyle(document.documentElement).fontSize) || 16;
      if (width > 0) setSize((now) => (now.width === width && now.rem === rem ? now : { width, rem }));
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [of]);
  return size;
}
