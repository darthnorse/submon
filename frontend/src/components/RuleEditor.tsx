import { useState } from "react";
import type { Language, Rule } from "../api";
import { Move, moved } from "./Languages";
import { count } from "./text";

interface Props {
  rule: Rule;
  /** Undefined when it is not in the list of languages. */
  language: Language | undefined;
  isFirst: boolean;
  isLast: boolean;
  onChange: (rule: Rule) => void;
  onMove: (by: -1 | 1) => void;
  onRemove: () => void;
}

/** What a profile wants of one language. */
export function RuleEditor({ rule, language, isFirst, isLast, onChange, onMove, onRemove }: Props) {
  const name = language?.name ?? rule.language;
  const [showsVariants, setShowsVariants] = useState(false);
  const variants = language?.variants ?? [];
  const accepted = variants.filter(({ code }) => rule.choices.includes(code)).length;
  const preferred = variants.find(({ code }) => code === rule.choices[0])?.name;
  return (
    <li className="rule">
      <h3>
        <bdi>{name}</bdi>
      </h3>
      <span className="rule-choices">
        <select
          aria-label={`${name}: how important`}
          value={rule.required ? "required" : "optional"}
          onChange={({ target }) => onChange({ ...rule, required: target.value === "required" })}
        >
          <option value="required">Required</option>
          <option value="optional">Optional</option>
        </select>
        <select
          aria-label={`${name}: when`}
          value={rule.unless_audio ? "unless" : "always"}
          onChange={({ target }) => onChange({ ...rule, unless_audio: target.value === "unless" })}
        >
          <option value="always">Always</option>
          <option value="unless">Not when spoken</option>
        </select>
      </span>
      <span className="order">
        <Move name={name} by={-1} atEnd={isFirst} onMove={() => onMove(-1)} />
        <Move name={name} by={1} atEnd={isLast} onMove={() => onMove(1)} />
        <button type="button" aria-label={`Remove ${name}`} onClick={onRemove}>
          Remove
        </button>
      </span>
      {variants.length > 1 && (
        <div className="variants">
          <button
            type="button"
            aria-expanded={showsVariants}
            onClick={() => setShowsVariants(!showsVariants)}
          >
            <span className="hidden">{name}:</span>{" "}
            {accepted === 1 ? (
              <span>
                Only <bdi>{preferred}</bdi> counts
              </span>
            ) : accepted === variants.length ? (
              `All ${count(accepted)} variants count`
            ) : (
              `${count(accepted)} of ${count(variants.length)} variants count`
            )}
            {accepted > 1 && rule.choices[0] !== rule.language && (
              <span className="quiet">
                <bdi>{preferred}</bdi> first
              </span>
            )}
          </button>
          {showsVariants && <Variants rule={rule} variants={variants} onChange={onChange} />}
        </div>
      )}
    </li>
  );
}

interface VariantsProps {
  rule: Rule;
  variants: Language["variants"];
  onChange: (rule: Rule) => void;
}

function Variants({ rule, variants, onChange }: VariantsProps) {
  // Those that do not count keep their place too, so that nothing moves away when a box is ticked.
  const [kept, setKept] = useState<readonly string[]>(() => [
    ...new Set([...rule.choices, ...variants.map(({ code }) => code)]),
  ]);
  const isCounted = (code: string) => rule.choices.includes(code);
  // After discarding, or a change somewhere else, the rule has an order of its own.
  const order =
    `${kept.filter(isCounted)}` === `${rule.choices}`
      ? kept
      : [...rule.choices, ...kept.filter((code) => !isCounted(code))];
  const accept = (codes: readonly string[], inOrder: readonly string[]) => {
    setKept(inOrder);
    onChange({ ...rule, choices: inOrder.filter((code) => codes.includes(code)) });
  };
  return (
    <ol className="rows">
      {order.map((code, place) => {
        const name = variants.find((each) => each.code === code)?.name ?? code;
        const counts = isCounted(code);
        const move = (by: -1 | 1) => accept(rule.choices, moved([...order], code, by));
        return (
          <li key={code}>
            <label>
              <input
                type="checkbox"
                checked={counts}
                // One has to count. To want none of them, the language is removed.
                disabled={counts && rule.choices.length === 1}
                onChange={() =>
                  accept(
                    counts ? rule.choices.filter((each) => each !== code) : [...rule.choices, code],
                    order,
                  )
                }
              />
              <bdi>{name}</bdi>
            </label>
            <span className="order">
              <Move name={name} by={-1} atEnd={place === 0} onMove={() => move(-1)} />
              <Move name={name} by={1} atEnd={place === order.length - 1} onMove={() => move(1)} />
            </span>
          </li>
        );
      })}
    </ol>
  );
}
