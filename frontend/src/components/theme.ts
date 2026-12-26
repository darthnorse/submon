import { useSyncExternalStore } from "react";

export type Theme = "device" | "light" | "dark";

const listeners = new Set<() => void>();
const device = () => matchMedia("(prefers-color-scheme: dark)");
// public/theme.js has set it before the page was drawn.
const chosen = () => (document.documentElement.dataset.theme || "device") as Theme;

function subscribe(listener: () => void) {
  const query = device();
  listeners.add(listener);
  query.addEventListener("change", listener);
  return () => {
    listeners.delete(listener);
    query.removeEventListener("change", listener);
  };
}

function choose(theme: Theme) {
  document.documentElement.dataset.theme = theme;
  try {
    localStorage.setItem("theme", theme);
  } catch {
    // Where storage is forbidden, the choice holds until the page is closed.
  }
  for (const listener of listeners) listener();
}

export function useTheme() {
  const theme = useSyncExternalStore(subscribe, chosen);
  const deviceIsDark = useSyncExternalStore(subscribe, () => device().matches);
  return { theme, isDark: theme === "device" ? deviceIsDark : theme === "dark", choose };
}
