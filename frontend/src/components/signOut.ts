import { forgetAnswers, queryClient, type Session, sessionQuery } from "../api";

/** For all tabs, another value whenever the owner signs out in one. A session that ran out leaves it as it is. */
const KEY = "signed-out";
const listeners = new Set<() => void>();

/** What else must go then. Not called for a session that ran out. */
export function onSignOut(listener: () => void) {
  listeners.add(listener);
}

/** Tells one sign-out from another. Throws where storage is refused. */
export const lastSignOut = () => localStorage.getItem(KEY);

function leave() {
  for (const listener of listeners) listener();
  queryClient.setQueryData<Session>(sessionQuery.queryKey, { state: "signed_out" });
  forgetAnswers();
}

addEventListener("storage", ({ key }) => {
  if (key === KEY) leave();
});

/** The owner signed out: here, and in the other tabs. */
export function leaveEverywhere() {
  leave();
  try {
    localStorage.setItem(KEY, `${Date.now()}`);
  } catch {
    // Then the other tabs notice with their next request.
  }
}
