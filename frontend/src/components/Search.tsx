import { useEffect, useEffectEvent, useId } from "react";
import { useTyped } from "./filters";

interface Props {
  value: string;
  onChange: (value: string) => void;
  /** What can be typed. */
  hint: string;
}

/** Waits a moment while the owner types. */
export function Search({ value, onChange, hint }: Props) {
  const { typed, setTyped, sent, send } = useTyped(value, onChange);
  const id = useId();
  const sendIt = useEffectEvent(() => send(typed));
  useEffect(() => {
    if (typed === sent) return;
    const timer = setTimeout(sendIt, 300);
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
