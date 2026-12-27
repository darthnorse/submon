import { useSyncExternalStore } from "react";
import type { Profile, ProfileFolder, Rule } from "../api";
import { afterSaving, type Draft, type Edited, editedOf, isSame, type Typed } from "./profile";
import { HEARING_IMPAIRED } from "./reasons";
import { lastSignOut, onSignOut } from "./signOut";

/** What was typed for a profile that does not exist yet. */
export interface Fresh {
  name: string;
  /** The id of the profile whose languages it gets, as in the list to choose from. */
  from: string;
}

const KEY = "drafts";

type Check = (value: unknown) => boolean;
const isText: Check = (value) => typeof value === "string";
const isNumber: Check = (value) => typeof value === "number";
const isTruth: Check = (value) => typeof value === "boolean";
/** A part of `T` without a check does not compile. */
const has =
  <T>(parts: Record<keyof T, Check>): Check =>
  (value) =>
    typeof value === "object" &&
    value !== null &&
    Object.entries<Check>(parts).every(([name, check]) => check((value as Record<string, unknown>)[name]));
const listOf =
  (check: Check): Check =>
  (value) =>
    Array.isArray(value) && value.every(check);

const COMMON: Record<Exclude<keyof Edited, "makes_default">, Check> = {
  name: isText,
  rules: listOf(
    has<Rule>({ language: isText, choices: listOf(isText), required: isTruth, unless_audio: isTruth }),
  ),
  count_text: isTruth,
  count_picture: isTruth,
  hearing_impaired: (value) => isText(value) && Object.hasOwn(HEARING_IMPAIRED, value as string),
  folders: listOf(has<ProfileFolder>({ root_id: isNumber, folder: isText })),
};
const isDraft = has<Draft>({
  base: has<Profile>({
    ...COMMON,
    id: isNumber,
    version: isNumber,
    is_default: isTruth,
    movies: isNumber,
    series: isNumber,
  }),
  edited: has<Edited>({ ...COMMON, makes_default: isTruth }),
  typed: (value) =>
    value === null || has<Typed>({ root_id: (id) => id === null || isNumber(id), folder: isText })(value),
});
const isFresh = has<Fresh>({ name: isText, from: isText });

/** What was not saved yet, by the id of its profile. It outlives the page, which goes when the owner has to sign in
 * again, and also a reload: a phone throws away a page that was not looked at for a while. */
const drafts = new Map<number, Draft>();
let fresh: Fresh | null = null;
const listeners = new Set<() => void>();

function load() {
  try {
    const stored = JSON.parse(sessionStorage.getItem(KEY) ?? "null");
    if (stored?.signedOut !== lastSignOut()) return;
    if (Array.isArray(stored?.profiles))
      for (const draft of stored.profiles) if (isDraft(draft)) drafts.set(draft.base.id, draft);
    if (isFresh(stored?.fresh)) fresh = stored.fresh;
  } catch {
    // Storage can be refused, and can hold anything.
  }
}
load();

function store() {
  try {
    if (drafts.size === 0 && !fresh) sessionStorage.removeItem(KEY);
    else {
      const kept = { profiles: [...drafts.values()], fresh, signedOut: lastSignOut() };
      sessionStorage.setItem(KEY, JSON.stringify(kept));
    }
  } catch {
    // Then it lasts as long as the page.
  }
}

function hasChanged() {
  store();
  for (const listener of listeners) listener();
}

/** Those that are on their way to the server. A change that is taken back meanwhile is one too: it differs from
 * what will be stored. */
const saving = new Set<number>();

/** With what is there now, which can be newer than what was drawn. */
export function changeDraft(id: number, to: (now: Draft | undefined) => Draft | undefined) {
  const next = to(drafts.get(id));
  if (next && (saving.has(id) || next.typed || !isSame(next.edited, editedOf(next.base))))
    drafts.set(id, next);
  else drafts.delete(id);
  hasChanged();
}
export const dropDraft = (id: number) => changeDraft(id, () => undefined);

/** Until `releaseDraft`, every change is kept. */
export function holdDraft(id: number, draft: Draft) {
  saving.add(id);
  changeDraft(id, (now) => now ?? draft);
}
export function releaseDraft(id: number) {
  saving.delete(id);
  changeDraft(id, (now) => now);
}

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
};
export const draftOf = (id: number) => drafts.get(id);
export const useDraft = (id: number) => useSyncExternalStore(subscribe, () => draftOf(id));

export const keptFresh = () => fresh;
export function keepFresh(next: Fresh | null) {
  fresh = next;
  store();
}

export function forgetDrafts() {
  drafts.clear();
  fresh = null;
  hasChanged();
}

onSignOut(forgetDrafts);

/** The draft of a deleted profile goes on with the one that was made in its place. It is held there too, until
 * the rest of it is saved. */
export function moveDraft(old: number, made: Profile, sent: Edited) {
  const now = drafts.get(old);
  // Being the default cannot be asked for when a profile is made.
  if (now) holdDraft(made.id, afterSaving(now, { ...sent, makes_default: false }, made));
}

/** What the page of a profile that was just made has still to save, so that it tells of what goes wrong. */
let unfinished: { old: number; id: number; sent: Edited } | null = null;
export function leaveRest(old: number, id: number, sent: Edited) {
  unfinished = { old, id, sent };
}
/** Once. */
export function takeRest(id: number) {
  if (unfinished?.id !== id) return null;
  const { old, sent } = unfinished;
  unfinished = null;
  // Not before: the page of the old one would be empty for a moment.
  dropDraft(old);
  return sent;
}
