import { useEffect, useEffectEvent } from "react";

let open = () => {};

/** Puts the focus into the search of the bar. iOS only shows its keyboard when this happens in the tap itself. */
export const openFinder = () => open();

const isField = (element: Element | null) =>
  element instanceof HTMLElement &&
  (element.isContentEditable ||
    element.matches("input:not([type=checkbox], [type=radio]), textarea, select"));

/** Another alphabet has another letter on the key of K. */
const isK = ({ key, code }: KeyboardEvent) =>
  key.toLowerCase() === "k" || (code === "KeyK" && !/^[a-z]$/i.test(key));

function isShortcut(event: KeyboardEvent) {
  const { key, ctrlKey, metaKey, altKey, shiftKey } = event;
  if (isK(event)) return ctrlKey !== metaKey && !altKey && !shiftKey;
  // On many keyboards the slash needs Shift.
  return key === "/" && !ctrlKey && !metaKey && !altKey && !isField(document.activeElement);
}

/** What opens the search, for as long as it is on the page: its shortcuts and `openFinder`. */
export function useFinderOpens(onOpen: () => void) {
  const openIt = useEffectEvent(onOpen);
  useEffect(() => {
    open = () => openIt();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || !isShortcut(event) || document.querySelector("dialog[open]")) return;
      event.preventDefault();
      openIt();
    };
    document.addEventListener("keydown", onKeyDown);
    return () => {
      open = () => {};
      document.removeEventListener("keydown", onKeyDown);
    };
  }, []);
}

export const shortcut = () => (/Mac|iPhone|iPad/.test(navigator.platform) ? "⌘K" : "Ctrl K");
