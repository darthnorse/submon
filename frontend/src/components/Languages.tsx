import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import {
  ApiProblem,
  api,
  forget,
  isReading,
  type Language,
  languagesQuery,
  ok,
  type Profile,
  profilesQuery,
  progressQuery,
  queryClient,
  type Rule,
  useAction,
  useIsHere,
} from "../api";
import { Button } from "./Button";
import { Failure } from "./Failure";
import { Field } from "./Field";
import { folded, plural } from "./text";

const SHOWN_AT_FIRST = 12;

/** What browsers call languages that have another code here. */
const ALIASES: Record<string, string> = { no: "nb", fil: "tl" };

/** The codes: those the library has, the most frequent at the top, then those of the browser, then by name. */
export function inOrder(languages: Language[], ofBrowser: readonly string[] = []): string[] {
  const own = ofBrowser
    .map((tag) => tag.toLowerCase().split("-")[0] ?? "")
    .map((code) => ALIASES[code] ?? code);
  const place = ({ code }: Language) => (own.includes(code) ? own.indexOf(code) : own.length);
  return languages
    .toSorted((a, b) => b.files - a.files || place(a) - place(b) || a.name.localeCompare(b.name, "en"))
    .map(({ code }) => code);
}

/** Whether those the library has are still before all others. */
export function foundFirst(languages: Language[], order: string[]): boolean {
  const found = new Set(languages.filter(({ files }) => files > 0).map(({ code }) => code));
  return order.slice(0, found.size).every((code) => found.has(code));
}

export function matching(languages: Language[], text: string): Language[] {
  const wanted = folded(text);
  return languages.filter(
    ({ code, name, variants }) =>
      code === wanted ||
      [name, ...variants.map((each) => each.name)].some((each) => folded(each).includes(wanted)),
  );
}

export function moved(codes: string[], code: string, by: -1 | 1): string[] {
  const from = codes.indexOf(code);
  const to = from + by;
  if (to < 0 || to >= codes.length) return codes;
  const rest = codes.filter((each) => each !== code);
  return [...rest.slice(0, to), code, ...rest.slice(to)];
}

/** It accepts every variant. */
export const newRule = (code: string, languages: Language[]): Rule => ({
  language: code,
  choices: languages.find((each) => each.code === code)?.variants.map((each) => each.code) ?? [code],
  required: true,
  unless_audio: false,
});

/** Those that stay keep their rule. */
export function rulesFor(wanted: string[], profile: Profile, languages: Language[]): Rule[] {
  return wanted.map(
    (code) => profile.rules.find(({ language }) => language === code) ?? newRule(code, languages),
  );
}

/** Which languages the default profile wants. */
export function Languages({ onSaved }: { onSaved: () => void }) {
  const progress = useQuery(progressQuery);
  const languages = useQuery({
    ...languagesQuery,
    refetchInterval: progress.data && isReading(progress.data) ? 5_000 : false,
  });
  const profiles = useQuery(profilesQuery);
  const profile = profiles.data?.[0];
  if (languages.data && profile)
    return <Chooser languages={languages.data} profile={profile} onSaved={onSaved} />;
  const failed = [languages, profiles].find(({ error }) => error);
  return failed?.error && <Failure problem={failed.error} onRetry={failed.refetch} />;
}

interface ChooserProps {
  languages: Language[];
  profile: Profile;
  onSaved: () => void;
}

function Chooser({ languages, profile: current, onSaved }: ChooserProps) {
  // What the choice began with. The query may load what somebody else saved meanwhile.
  const [profile, setProfile] = useState(current);
  const [wanted, setWanted] = useState(() => profile.rules.map(({ language }) => language));
  // Kept while the counts grow, so that nothing moves away from under the pointer.
  const [order, setOrder] = useState(() => inOrder(languages, navigator.languages));
  const [text, setText] = useState("");
  const [showsAll, setShowsAll] = useState(false);

  const isHere = useIsHere();
  const byCode = new Map(languages.map((language) => [language.code, language]));

  const save = useAction(async () => {
    const { id, version, name, count_text, count_picture, hearing_impaired } = profile;
    const rules = rulesFor(wanted, profile, languages);
    const body = { version, name, count_text, count_picture, hearing_impaired, rules };
    try {
      const saved = await ok(api.PUT("/api/v1/profiles/{id}", { params: { path: { id } }, body }));
      setProfile(saved);
      queryClient.setQueryData(profilesQuery.queryKey, (now) =>
        now?.map((each) => (each.id === id ? saved : each)),
      );
    } catch (error) {
      if ((error as ApiProblem).code !== "profile_changed") throw error;
      const stored = (await queryClient.fetchQuery({ ...profilesQuery, staleTime: 0 })).find(
        (each) => each.id === id,
      );
      if (!stored) throw error;
      setProfile(stored);
      const names = stored.rules.map(({ language }) => byCode.get(language)?.name ?? language);
      throw new ApiProblem(
        "profile_changed",
        `The languages were changed somewhere else to: ${names.join(", ") || "none"}. Save again to use yours instead.`,
      );
    }
    forget(profilesQuery, progressQuery);
    if (isHere.current) onSaved();
  });

  const listed = order.flatMap((code) => byCode.get(code) ?? []);
  const matches = matching(listed, text);
  const found = listed.filter(({ files }) => files > 0).length;
  const isShort = !text && !showsAll;
  const shown = isShort ? matches.slice(0, Math.max(SHOWN_AT_FIRST, found)) : matches;
  const hasRightOrder = foundFirst(languages, order);
  const toggle = (code: string) =>
    setWanted((now) => (now.includes(code) ? now.filter((each) => each !== code) : [...now, code]));

  return (
    <div className="languages">
      <div>
        <Field label="Find a language" type="search" value={text} onChange={setText} optional />
        <div className="ordered">
          <span className="quiet">
            {!hasRightOrder
              ? "More were found in your library"
              : found > 0
                ? "Those in your library come first"
                : "None were found in your library yet"}
          </span>
          <button
            type="button"
            className={hasRightOrder ? "unseen" : undefined}
            onClick={() => setOrder(inOrder(languages, navigator.languages))}
          >
            Sort again
          </button>
        </div>
        <ul className="rows">
          {shown.map(({ code, name, files }) => (
            <li key={code}>
              <label>
                <input type="checkbox" checked={wanted.includes(code)} onChange={() => toggle(code)} />{" "}
                <bdi>{name}</bdi>
                {files > 0 && <span className="quiet num">{plural(files, "video")}</span>}
              </label>
            </li>
          ))}
        </ul>
        {matches.length === 0 && <p role="status">No language has this name.</p>}
        {shown.length < matches.length && (
          <button type="button" onClick={() => setShowsAll(true)}>
            Show all {matches.length} languages
          </button>
        )}
      </div>
      <section className="wanted" aria-label="Wanted languages">
        <h3>Wanted, in this order</h3>
        {wanted.length === 0 && <p className="quiet">None yet</p>}
        <ol className="rows">
          {wanted.map((code, index) => {
            const name = byCode.get(code)?.name ?? code;
            return (
              <li key={code}>
                <bdi>{name}</bdi>
                <span className="order">
                  <Move
                    name={name}
                    by={-1}
                    atEnd={index === 0}
                    onMove={() => setWanted(moved(wanted, code, -1))}
                  />
                  <Move
                    name={name}
                    by={1}
                    atEnd={index === wanted.length - 1}
                    onMove={() => setWanted(moved(wanted, code, 1))}
                  />
                  <button type="button" aria-label={`Remove ${name}`} onClick={() => toggle(code)}>
                    Remove
                  </button>
                </span>
              </li>
            );
          })}
        </ol>
        {save.problem && <Failure problem={save.problem} />}
        <Button
          primary
          busy={save.busy}
          waiting="Saving…"
          disabled={wanted.length === 0}
          onClick={save.start}
        >
          Save languages
        </Button>
      </section>
    </div>
  );
}

interface MoveProps {
  name: string;
  by: -1 | 1;
  atEnd: boolean;
  onMove: () => void;
}

export function Move({ name, by, atEnd, onMove }: MoveProps) {
  const text = by < 0 ? "Up" : "Down";
  return (
    // Not `disabled`, which would take the focus from a language that has just arrived at the end.
    <button
      type="button"
      aria-label={`Move ${name} ${text.toLowerCase()}`}
      aria-disabled={atEnd}
      onClick={() => atEnd || onMove()}
    >
      {text}
    </button>
  );
}
