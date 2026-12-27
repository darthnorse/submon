import { useEffect, useEffectEvent, useId, useState } from "react";

interface Props {
  value: string;
  onChange: (value: string) => void;
  /** What can be typed. */
  hint: string;
}

/** Waits a moment while the owner types. */
export function Search({ value, onChange, hint }: Props) {
  const [typed, setTyped] = useState(value);
  const [seen, setSeen] = useState(value);
  const [sent, setSent] = useState(value);
  const id = useId();
  if (value !== seen) {
    setSeen(value);
    // Somebody else changed it, such as "Show everything" or the back button.
    if (value !== sent) {
      setTyped(value);
      setSent(value);
    }
  }
  const send = useEffectEvent(() => {
    setSent(typed);
    onChange(typed);
  });
  useEffect(() => {
    if (typed === sent) return;
    const timer = setTimeout(send, 300);
    return () => clearTimeout(timer);
  }, [typed, sent]);
  return (
    <div className="field">
      <label htmlFor={id}>Find</label>
      <input
        id={id}
        type="search"
        value={typed}
        onChange={({ target }) => setTyped(target.value)}
        maxLength={200}
        placeholder={hint}
        autoComplete="off"
        autoCapitalize="none"
        spellCheck={false}
      />
    </div>
  );
}
