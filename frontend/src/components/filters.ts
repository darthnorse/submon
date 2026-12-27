import { useState } from "react";
import { useSearchParams } from "react-router";

/** Filters that live in the address, so that a page can be shared, loaded again and gone back to. */
export function useFilters<T extends Record<string, string>>(
  defaults: T,
  /** What is chosen on a page, such as its row. It goes when the page or a filter changes. */
  onPage: readonly (keyof T & string)[] = [],
): [T, (changes: Partial<T>) => void] {
  const [params, setParams] = useSearchParams();
  const values = Object.fromEntries(
    Object.entries(defaults).map(([name, value]) => [name, params.get(name) ?? value]),
  ) as T;

  function change(changes: Partial<T>) {
    const next = new URLSearchParams(params);
    if (!Object.keys(changes).every((name) => onPage.includes(name)))
      for (const name of ["page", ...onPage]) next.delete(name);
    for (const [name, value] of Object.entries(changes)) {
      if (value === undefined || value === defaults[name]) next.delete(name);
      else next.set(name, value);
    }
    setParams(next, { replace: !("page" in changes) });
  }

  return [values, change];
}

/** What is in a field until it is sent, and whatever somebody else puts in its place, such as "Show everything" or
 * the back button. */
export function useTyped(value: string, onChange: (value: string) => void) {
  const [typed, setTyped] = useState(value);
  const [seen, setSeen] = useState(value);
  const [sent, setSent] = useState(value);
  if (value !== seen) {
    setSeen(value);
    if (value !== sent) {
      setTyped(value);
      setSent(value);
    }
  }
  function send(next: string) {
    setSent(next);
    onChange(next);
  }
  return { typed, setTyped, sent, send };
}
