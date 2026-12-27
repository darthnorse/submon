import { type ReactNode, useState } from "react";
import { useIsNarrow } from "./narrow";

interface Props {
  name: string;
  /** For each filter, whether it is set. */
  isSet: unknown[];
  /** A button that stays in sight beside them. */
  beside?: ReactNode;
  children: ReactNode;
}

/** On a phone the filters take half of the screen, so they are behind a button. */
export function Folded({ name, isSet, beside, children }: Props) {
  const [isOpen, setIsOpen] = useState(false);
  if (!useIsNarrow())
    return (
      <>
        {children}
        {beside}
      </>
    );
  const number = isSet.filter(Boolean).length;
  return (
    <>
      <div className="folded">
        <button type="button" aria-expanded={isOpen} onClick={() => setIsOpen(!isOpen)}>
          {name}
          {number > 0 && `, ${number} set`}
        </button>
        {beside}
      </div>
      {isOpen && children}
    </>
  );
}
