import { useState } from "react";
import type { Policy, Profile, ProfileFolder, Root } from "../api";
import type { Names } from "./LanguageTag";
import { HEARING_IMPAIRED, PROFILE_OPTIONS } from "./reasons";
import { isolated } from "./text";

/** What the owner can change of a profile. */
export interface Edited extends Policy {
  name: string;
  folders: ProfileFolder[];
  makes_default: boolean;
}

export interface Draft {
  /** The profile as the owner saw it when the first change was made, or as it was last saved. */
  base: Profile;
  edited: Edited;
  /** A folder that is being typed and was not added yet, as it was typed. */
  typed: ProfileFolder | null;
}

export const policyOf = ({ rules, count_text, count_picture, hearing_impaired }: Policy): Policy => ({
  rules: rules.map(({ language, choices, required, unless_audio }) => ({
    language,
    choices,
    required,
    unless_audio,
  })),
  count_text,
  count_picture,
  hearing_impaired,
});

const foldersOf = (folders: readonly ProfileFolder[]) =>
  folders.map(({ root_id, folder }) => ({ root_id, folder }));

export const editedOf = (profile: Profile): Edited => ({
  ...policyOf(profile),
  name: profile.name,
  folders: foldersOf(profile.folders),
  makes_default: false,
});

const sameJson = (one: unknown, other: unknown) => JSON.stringify(one) === JSON.stringify(other);
const inOrder = (folders: readonly ProfileFolder[]) =>
  foldersOf(folders).sort((a, b) => a.root_id - b.root_id || (a.folder < b.folder ? -1 : 1));

export const hasSameFolders = (one: Pick<Edited, "folders">, other: Pick<Edited, "folders">) =>
  sameJson(inOrder(one.folders), inOrder(other.folders));

/** All but the folders, which are saved apart. */
export const hasSameRest = (one: Edited, other: Edited) =>
  one.name === other.name &&
  one.makes_default === other.makes_default &&
  sameJson(policyOf(one), policyOf(other));

export const isSame = (one: Edited, other: Edited) => hasSameRest(one, other) && hasSameFolders(one, other);

/** After saving `sent`, with what was changed since. */
export const afterSaving = (now: Draft, sent: Edited, saved: Profile): Draft => ({
  ...now,
  base: saved,
  edited: {
    ...now.edited,
    // The API leaves out spaces at its ends.
    name: now.edited.name === sent.name ? saved.name : now.edited.name,
    makes_default: now.edited.makes_default && !sent.makes_default,
  },
});

/** The path below a folder of the library as it is stored, also when the whole one was pasted. */
export function belowRoot(text: string, root: string) {
  const path = text.trim();
  const below = root && (path === root || path.startsWith(`${root}/`)) ? path.slice(root.length) : path;
  return below
    .split("/")
    .filter((part) => part && part !== ".")
    .join("/");
}

/** With the folder that is being typed among the others. Whoever saves means it too. */
export function withTyped(draft: Draft, roots: readonly Root[]): Draft {
  const { edited, typed } = draft;
  if (!typed?.folder.trim()) return draft;
  const root = roots.find(({ id }) => id === typed.root_id);
  const place = { ...typed, folder: belowRoot(typed.folder, root?.path ?? "") };
  const folders = hasFolder(edited.folders, place) ? edited.folders : [...edited.folders, place];
  return { ...draft, edited: { ...edited, folders }, typed: null };
}

export const hasFolder = (folders: readonly ProfileFolder[], { root_id, folder }: ProfileFolder) =>
  folders.some((each) => each.root_id === root_id && each.folder === folder);

/** Of each profile, until it is saved or given up. A page that goes for another reason, such as when the owner has
 * to sign in again, finds it here. */
const drafts = new Map<number, Draft>();

export function useDraft(id: number) {
  const [draft, setDraft] = useState(() => drafts.get(id));
  return {
    draft,
    /** With what is there now, which can be newer than what was drawn. */
    change(to: (now: Draft | undefined) => Draft | undefined) {
      let next = to(drafts.get(id));
      if (next && !next.typed && isSame(next.edited, editedOf(next.base))) next = undefined;
      if (next) drafts.set(id, next);
      else drafts.delete(id);
      setDraft(next);
    },
  };
}

export const forgetDrafts = () => drafts.clear();

/** What another one did to a profile, in sentences. */
export function changesBetween(before: Profile, now: Profile, names: Names): string[] {
  const nameOf = (code: string) => isolated(names.of(code));
  const old = new Map(before.rules.map((rule) => [rule.language, rule]));
  const current = new Map(now.rules.map((rule) => [rule.language, rule]));
  const kept = [...old.keys()].filter((code) => current.has(code));
  const said = (value: boolean | Profile["hearing_impaired"]) =>
    typeof value === "string" ? HEARING_IMPAIRED[value] : value ? "count" : "do not count";
  return [
    now.name !== before.name && `It is called ${isolated(now.name)}.`,
    ...[...current.keys()].filter((code) => !old.has(code)).map((code) => `${nameOf(code)} was added.`),
    ...[...old.keys()].filter((code) => !current.has(code)).map((code) => `${nameOf(code)} was removed.`),
    ...kept
      .filter((code) => !sameJson(old.get(code), current.get(code)))
      .map((code) => `The rule for ${nameOf(code)} is another one.`),
    !sameJson(
      kept,
      [...current.keys()].filter((code) => old.has(code)),
    ) && "The languages have another order.",
    ...(Object.keys(PROFILE_OPTIONS) as (keyof typeof PROFILE_OPTIONS)[])
      .filter((option) => before[option] !== now[option])
      .map((option) => `${PROFILE_OPTIONS[option]} ${said(now[option])}.`),
    !hasSameFolders(before, now) && "It has other folders.",
    now.is_default !== before.is_default &&
      (now.is_default ? "It is used where none is set." : "Another profile is used where none is set."),
  ].filter((line) => line !== false);
}
