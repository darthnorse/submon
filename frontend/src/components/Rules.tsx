import { useRef, useState } from "react";
import type { Language, Rule } from "../api";
import { Field } from "./Field";
import { inOrder, matching, moved, newRule } from "./Languages";
import { RuleEditor } from "./RuleEditor";
import { plural } from "./text";

const MOST_OFFERED = 8;

interface Props {
  rules: readonly Rule[];
  languages: Language[];
  onChange: (rules: Rule[]) => void;
}

/** The languages of a profile in their order, and a search for more. */
export function Rules({ rules, languages, onChange }: Props) {
  const [text, setText] = useState("");
  const [told, setTold] = useState("");
  const list = useRef<HTMLDivElement>(null);
  const byCode = new Map(languages.map((language) => [language.code, language]));
  const wanted = rules.map(({ language }) => language);
  const others = inOrder(languages, navigator.languages)
    .filter((code) => !wanted.includes(code))
    .flatMap((code) => byCode.get(code) ?? []);
  // Before anything is typed, only what the library has.
  const matches = text.trim() ? matching(others, text) : others.filter(({ files }) => files > 0);
  const nameOf = (code: string) => byCode.get(code)?.name ?? code;
  const focusField = () => list.current?.querySelector<HTMLElement>("input[type=search]")?.focus();

  return (
    <div ref={list}>
      {rules.length === 0 && <p>No languages yet. A video with this profile needs no subtitles.</p>}
      <ol className="rules">
        {rules.map((rule, place) => (
          <RuleEditor
            key={rule.language}
            rule={rule}
            language={byCode.get(rule.language)}
            isFirst={place === 0}
            isLast={place === rules.length - 1}
            onChange={(next) => onChange(rules.map((each) => (each === rule ? next : each)))}
            onMove={(by) => {
              const order = moved(wanted, rule.language, by);
              onChange(order.flatMap((code) => rules.filter(({ language }) => language === code)));
            }}
            onRemove={() => {
              onChange(rules.filter((each) => each !== rule));
              setTold(`${nameOf(rule.language)} was removed.`);
              focusField();
            }}
          />
        ))}
      </ol>
      <div className="add-language">
        <Field label="Add a language" type="search" value={text} onChange={setText} optional />
        <ul className="offered">
          {matches.slice(0, MOST_OFFERED).map(({ code, name, files }) => (
            <li key={code}>
              <button
                type="button"
                onClick={() => {
                  onChange([...rules, newRule(code, languages)]);
                  setText("");
                  setTold(`${name} was added.`);
                  focusField();
                }}
              >
                <span className="hidden">Add</span> <bdi>{name}</bdi>{" "}
                {files > 0 && <span className="quiet">{plural(files, "video")}</span>}
              </button>
            </li>
          ))}
        </ul>
        {matches.length > MOST_OFFERED && (
          <p className="quiet">{plural(matches.length - MOST_OFFERED, "more", "more")}. Type to find one.</p>
        )}
        {text.trim() && matches.length === 0 && (
          <p>
            {matching(languages, text).length > 0
              ? "It is in this profile already."
              : "No language has this name."}
          </p>
        )}
      </div>
      <p className="hidden" role="status">
        {told}
      </p>
    </div>
  );
}
