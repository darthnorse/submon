import { useSyncExternalStore } from "react";

function mediaHook(query: string) {
  const media = () => matchMedia(query);
  const subscribe = (listener: () => void) => {
    const followed = media();
    followed.addEventListener("change", listener);
    return () => followed.removeEventListener("change", listener);
  };
  return () => useSyncExternalStore(subscribe, () => media().matches);
}

/** The width in styles.css where columns go below each other. */
export const useIsNarrow = mediaHook("(max-width: 56rem)");

/** Where the bar has no room for a field beside its links. */
export const useIsBarNarrow = mediaHook("(max-width: 63rem)");

/** Whether a finger is what the owner mostly points with. */
export const useIsTouched = mediaHook("(pointer: coarse)");
