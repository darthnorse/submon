import { type ReactNode, type SyntheticEvent, useEffect, useId, useRef } from "react";
import { Button } from "./Button";

interface Props {
  title: string;
  children: ReactNode;
  /** The button that goes on. Without one there is only the way back. */
  action: ReactNode;
  /** While its action runs, which closing would neither stop nor tell about. */
  busy: boolean;
  onClose: () => void;
}

/** `guard` belongs on the dialog. `leave` closes it, also while it is busy. Only a dialog that is closed gives the
 * focus back, and not one that is taken away. */
export function useModal(busy: boolean, onClose: () => void) {
  const dialog = useRef<HTMLDialogElement>(null);
  const isLeft = useRef(false);
  useEffect(() => {
    if (!dialog.current?.open) dialog.current?.showModal();
  }, []);
  const guard = {
    onCancel(event: SyntheticEvent) {
      if (busy) event.preventDefault();
    },
    onClose() {
      // Chromium lets a second Escape close it all the same.
      if (busy && !isLeft.current) dialog.current?.showModal();
      else onClose();
    },
  };
  function leave() {
    isLeft.current = true;
    dialog.current?.close();
  }
  return { dialog, guard, leave };
}

/** A question that must be answered first. The browser keeps the focus inside and gives it back. */
export function Dialog({ title, children, action, busy, onClose }: Props) {
  const { dialog, guard, leave } = useModal(busy, onClose);
  const heading = useId();
  const hasAction = Boolean(action);
  // It can go while it has the focus.
  useEffect(() => {
    const open = dialog.current;
    if (!hasAction && !open?.contains(document.activeElement))
      open?.querySelector<HTMLElement>(".buttons > :last-child")?.focus();
  }, [hasAction, dialog]);
  return (
    <dialog ref={dialog} aria-labelledby={heading} {...guard}>
      <h2 id={heading}>{title}</h2>
      {children}
      <div className="buttons">
        {action}
        <Button busy={busy} onClick={leave}>
          Cancel
        </Button>
      </div>
    </dialog>
  );
}
