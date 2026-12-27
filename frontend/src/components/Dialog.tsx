import { type ReactNode, useEffect, useId, useRef } from "react";
import { Button } from "./Button";

interface Props {
  title: string;
  children: ReactNode;
  /** The button that goes on. */
  action: ReactNode;
  /** While its action runs, which closing would neither stop nor tell about. */
  busy: boolean;
  onClose: () => void;
}

/** A question that must be answered first. The browser keeps the focus inside and gives it back. */
export function Dialog({ title, children, action, busy, onClose }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const heading = useId();
  useEffect(() => {
    if (!dialog.current?.open) dialog.current?.showModal();
  }, []);
  return (
    <dialog
      ref={dialog}
      aria-labelledby={heading}
      onCancel={(event) => {
        if (busy) event.preventDefault();
      }}
      onClose={() => {
        // Chromium lets a second Escape close it all the same.
        if (busy) dialog.current?.showModal();
        else onClose();
      }}
    >
      <h2 id={heading}>{title}</h2>
      {children}
      <div className="buttons">
        {action}
        <Button busy={busy} onClick={onClose}>
          Cancel
        </Button>
      </div>
    </dialog>
  );
}
