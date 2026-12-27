import { useSyncExternalStore } from "react";

/** The width in styles.css where columns go below each other. */
const query = () => matchMedia("(max-width: 56rem)");

function subscribe(listener: () => void) {
  const media = query();
  media.addEventListener("change", listener);
  return () => media.removeEventListener("change", listener);
}

export const useIsNarrow = () => useSyncExternalStore(subscribe, () => query().matches);
