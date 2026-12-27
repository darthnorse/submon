import type { ReactNode } from "react";

interface Props {
  children: ReactNode;
  busy?: boolean;
  /** Cannot be used for a moment, without `waiting` in its place. */
  held?: boolean;
  /** Shown while it is busy. The button is as wide as the longer of the two from the beginning. */
  waiting?: string;
  primary?: boolean;
  disabled?: boolean;
  /** Without it, the button sends its form. */
  onClick?: () => void;
}

export function Button({ children, busy = false, held = false, waiting, primary, disabled, onClick }: Props) {
  return (
    <button
      type={onClick ? "button" : "submit"}
      className={primary ? "primary waits" : "waits"}
      disabled={disabled}
      // Not `disabled` for a moment, which would take the focus away.
      aria-disabled={busy || held || undefined}
      onClick={(event) => {
        if (busy || held) event.preventDefault();
        else onClick?.();
      }}
    >
      <span
        className={busy && waiting ? "unseen" : undefined}
        aria-hidden={busy && waiting ? true : undefined}
      >
        {children}
      </span>
      {waiting && (
        <span className={busy ? undefined : "unseen"} aria-hidden={!busy || undefined}>
          {waiting}
        </span>
      )}
    </button>
  );
}
