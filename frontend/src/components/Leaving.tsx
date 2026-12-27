import { useEffect, useRef, useState } from "react";
import { useBlocker } from "react-router";
import { Button } from "./Button";
import { Dialog } from "./Dialog";

interface Props {
  /** Whether there is something that would be lost. */
  isUnsaved: boolean;
  /** What is lost, as a sentence. */
  children: string;
  onLeave?: () => void;
}

/** Asks before the page is left with something unsaved: by a link, the back button or closing the tab. */
export function useLeaving({ isUnsaved, children, onLeave }: Props) {
  const mayLeave = useRef(false);
  const [turn, setTurn] = useState(0);
  const blocker = useBlocker(({ currentLocation, nextLocation }) => {
    const asks = isUnsaved && !mayLeave.current && currentLocation.pathname !== nextLocation.pathname;
    if (asks) setTurn((now) => now + 1);
    return asks;
  });
  useEffect(() => {
    if (!isUnsaved) return;
    const ask = (event: BeforeUnloadEvent) => event.preventDefault();
    addEventListener("beforeunload", ask);
    return () => removeEventListener("beforeunload", ask);
  }, [isUnsaved]);
  return {
    /** The page goes by itself now. */
    letGo: () => {
      mayLeave.current = true;
    },
    question: blocker.state === "blocked" && (
      <Dialog
        // One that was just closed would stay closed when the next way out comes before it is gone.
        key={turn}
        title="Leave without saving?"
        busy={false}
        action={
          <Button
            primary
            onClick={() => {
              onLeave?.();
              blocker.proceed();
            }}
          >
            Leave without saving
          </Button>
        }
        onClose={() => blocker.reset()}
      >
        <p>{children}</p>
      </Dialog>
    ),
  };
}
