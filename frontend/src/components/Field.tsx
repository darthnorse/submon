import { useEffect, useId, useRef } from "react";

interface Props {
  label: string;
  value: string;
  onChange: (value: string) => void;
  /** What the owner cannot know from the label. */
  hint?: string;
  type?: "text" | "password" | "search";
  autoComplete?: string;
  /** Has the focus when it appears. For a page with nothing else to do. */
  focused?: boolean;
  optional?: boolean;
}

export function Field({
  label,
  value,
  onChange,
  hint,
  type = "text",
  autoComplete = "off",
  focused = false,
  optional = false,
}: Props) {
  const input = useRef<HTMLInputElement>(null);
  const id = useId();
  useEffect(() => {
    if (focused) input.current?.focus();
  }, [focused]);
  return (
    <div className="input">
      <label htmlFor={id}>{label}</label>
      <input
        ref={input}
        id={id}
        type={type}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        autoComplete={autoComplete}
        autoCapitalize="none"
        spellCheck={false}
        required={!optional}
        aria-describedby={hint ? `${id}-hint` : undefined}
      />
      {hint && (
        <p id={`${id}-hint`} className="quiet">
          {hint}
        </p>
      )}
    </div>
  );
}
