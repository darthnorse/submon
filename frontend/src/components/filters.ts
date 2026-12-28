import { useState } from "react";
import { useSearchParams } from "react-router";

/** Filters that live in the address, so that a page can be shared, loaded again and gone back to. */
export function useFilters<T extends Record<string, string>>(
  defaults: T,
  /** What is chosen in the list, such as its row. It goes when a filter changes. */
  inList: readonly (keyof T & string)[] = [],
): [T, (changes: Partial<T>) => void] {
  const [params, setParams] = useSearchParams();
  const values = Object.fromEntries(
    Object.entries(defaults).map(([name, value]) => [name, params.get(name) ?? value]),
  ) as T;

  function change(changes: Partial<T>) {
    const next = new URLSearchParams(params);
    // From when the lists had pages.
    next.delete("page");
    if (!Object.keys(changes).every((name) => inList.includes(name)))
      for (const name of inList) next.delete(name);
    for (const [name, value] of Object.entries(changes)) {
      if (value === undefined || value === defaults[name]) next.delete(name);
      else next.set(name, value);
    }
    setParams(next, { replace: true });
  }

  return [values, change];
}

/** What is in a field until it is sent, and whatever somebody else puts in its place, such as "Show everything" or
 * the back button. */
export function useTyped(value: string, onChange: (value: string) => void) {
  const [typed, setTyped] = useState(value);
  const [seen, setSeen] = useState(value);
  const [sent, setSent] = useState(value);
  /** Sent and not come back yet. On a slow machine that takes until after the next one is typed. */
  const [awaited, setAwaited] = useState<readonly string[]>([]);
  const [replaced, setReplaced] = useState(0);
  if (value !== seen) {
    setSeen(value);
    const own = awaited.indexOf(value);
    setAwaited(own < 0 ? [] : awaited.slice(own + 1));
    if (own < 0 && value !== sent) {
      setTyped(value);
      setSent(value);
      setReplaced(replaced + 1);
    }
  }
  function send(next: string) {
    setSent(next);
    setAwaited((now) => ((now.at(-1) ?? value) === next ? now : [...now, next]));
    onChange(next);
  }
  return {
    ...{ typed, setTyped, sent, send },
    /** How often somebody else put something in its place. */
    replaced,
  };
}
