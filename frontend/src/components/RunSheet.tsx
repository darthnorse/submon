import { useEffect, useId, useRef, useState } from "react";
import type { Names } from "./LanguageTag";
import { Mark } from "./Mark";
import { SquareDetails } from "./SquareDetails";
import { calledBy, type Run } from "./squares";

/** So many rows are drawn at once, more than a phone shows. The rest follows while the list can be used. */
const FIRST = 30;
const STEP = 60;

function useGrowing(length: number) {
  const [drawn, setDrawn] = useState(FIRST);
  useEffect(() => {
    if (drawn >= length) return;
    const frame = requestAnimationFrame(() => setDrawn(drawn + STEP));
    return () => cancelAnimationFrame(frame);
  }, [drawn, length]);
  return drawn;
}

interface Props {
  title: string;
  run: Run;
  language: string;
  names: Names;
  onClose: () => void;
}

/** The videos of a season or decade as rows, from the bottom of a phone. */
export function RunSheet({ title, run, language, names, onClose }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const heading = useId();
  const [open, setOpen] = useState<string | null>(null);
  const drawn = useGrowing(run.squares.length);
  useEffect(() => {
    if (!dialog.current?.open) dialog.current?.showModal();
  }, []);
  return (
    // biome-ignore lint/a11y/useKeyWithClickEvents: This is a tap beside it. Escape and the button close it too.
    <dialog
      ref={dialog}
      className="sheet"
      aria-labelledby={heading}
      onClose={onClose}
      onClick={({ target }) => target === dialog.current && dialog.current.close()}
    >
      <div className="sheet-head">
        <h2 id={heading}>{title}</h2>
        <button type="button" onClick={() => dialog.current?.close()}>
          Close
        </button>
      </div>
      <ul className="sheet-rows">
        {run.squares.slice(0, drawn).map((square) => {
          const isOpen = square.key === open;
          return (
            <li key={square.key}>
              <button
                type="button"
                aria-expanded={isOpen}
                onClick={() => setOpen(isOpen ? null : square.key)}
              >
                <span>
                  {square.number && square.name && <span className="quiet">{square.number}</span>}{" "}
                  <bdi>{square.is === "movie" ? calledBy(square) : square.name || square.place}</bdi>
                </span>{" "}
                <Mark status={square.status} />
              </button>
              {isOpen && <SquareDetails square={square} language={language} names={names} />}
            </li>
          );
        })}
      </ul>
    </dialog>
  );
}
