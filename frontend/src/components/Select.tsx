import { useId } from "react";

interface Props<Value extends string> {
  label: string;
  value: Value;
  options: readonly (readonly [Value, string])[];
  onChange: (value: Value) => void;
  hint?: string;
}

export const optionsOf = <Value extends string>(texts: Record<Value, string>) =>
  Object.entries(texts) as [Value, string][];

export function Select<Value extends string>({ label, value, options, onChange, hint }: Props<Value>) {
  const id = useId();
  const field = (
    <label className="field">
      <span>{label}</span>
      <select
        aria-describedby={hint && id}
        value={value}
        onChange={(event) => onChange(event.target.value as Value)}
      >
        {options.map(([key, text]) => (
          <option key={key} value={key}>
            {text}
          </option>
        ))}
      </select>
    </label>
  );
  if (!hint) return field;
  return (
    <div className="hinted">
      {field}
      <p id={id} className="quiet">
        {hint}
      </p>
    </div>
  );
}
