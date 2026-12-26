import { useSearchParams } from "react-router";

/** Filters that live in the address, so that a page can be shared, loaded again and gone back to. */
export function useFilters<T extends Record<string, string>>(
  defaults: T,
): [T, (changes: Partial<T>) => void] {
  const [params, setParams] = useSearchParams();
  const values = Object.fromEntries(
    Object.entries(defaults).map(([name, value]) => [name, params.get(name) ?? value]),
  ) as T;

  function change(changes: Partial<T>) {
    const next = new URLSearchParams(params);
    if (!("page" in changes)) next.delete("page");
    for (const [name, value] of Object.entries(changes)) {
      if (value === undefined || value === defaults[name]) next.delete(name);
      else next.set(name, value);
    }
    setParams(next, { replace: !("page" in changes) });
  }

  return [values, change];
}
