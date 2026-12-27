/** Where somebody was on a page, for when they come back to it or load it again. */
export interface Place {
  /** What stood at the top of the window. */
  key: string;
  /** Its number in a list of which only a part is loaded. */
  number?: number;
  /** From the top of the window. Null when the page was at its own top. */
  top: number | null;
}

const PLACES = "places";
const MOST = 50;

/** The key is that of the router: whoever follows a link again is not on the same visit. */
export const visitOf = ({ key, pathname, search, hash }: Address) => `${key} ${pathname}${search}${hash}`;
interface Address {
  key: string;
  pathname: string;
  search: string;
  hash: string;
}

function places(): [visit: string, place: Place][] {
  try {
    const kept = JSON.parse(sessionStorage.getItem(PLACES) ?? "[]");
    return Array.isArray(kept) ? kept : [];
  } catch {
    return [];
  }
}

/** Undefined when nothing may be stored. */
export const placeBefore = (visit: string) => places().find(([its]) => its === visit)?.[1];

export function keepPlace(visit: string, place: Place | undefined) {
  const others = places().filter(([its]) => its !== visit);
  const kept = place ? [...others, [visit, place]] : others;
  try {
    if (kept.length === 0) sessionStorage.removeItem(PLACES);
    else sessionStorage.setItem(PLACES, JSON.stringify(kept.slice(-MOST)));
  } catch {
    // Then the page begins at its top.
  }
}

// All that is opened from outside has the same key. Only a reload or the way back lead to the visit from before.
const [opened] = performance.getEntriesByType("navigation") as PerformanceNavigationTiming[];
if (opened?.type === "navigate") keepPlace(visitOf({ key: "default", ...addressNow() }), undefined);

function addressNow() {
  const { pathname, search, hash } = location;
  return { pathname, search, hash };
}

/** What the owner scrolls with. The browser scrolls too, when something above grows. */
const SCROLLING = ["wheel", "touchstart", "pointerdown", "keydown"] as const;

export function onScrolling(then: (event: Event) => void) {
  for (const each of SCROLLING) addEventListener(each, then, { passive: true });
  return () => {
    for (const each of SCROLLING) removeEventListener(each, then);
  };
}
