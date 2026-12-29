import { type ReactNode, useEffect, useRef, useState } from "react";
import type { ClipItem, WatchedLine } from "../api";
import { clock } from "./text";
import { textAt } from "./watching";

interface Props {
  /** Without one, `children` say why there is no picture. */
  clip: ClipItem | undefined;
  lines: readonly WatchedLine[];
  tenths: number;
  /** The clip cannot be played, mostly because it is gone from the server. */
  onLost: () => void;
  children: ReactNode;
}

/** The text is drawn here, so that it can be moved without another clip. The browser's own controls would lose
 * it in full screen. */
export function WatchPlayer({ clip, lines, tenths, onLost, children }: Props) {
  // One element for all clips: iOS lets it play on with sound once it was tapped, but not a new one.
  const video = useRef<HTMLVideoElement>(null);
  const [isPlaying, setIsPlaying] = useState(false);
  const [at, setAt] = useState(0);
  const source = clip && `/api/v1/clips/${clip.id}/video`;

  function play() {
    // Refused while nothing was tapped, and ended by another clip. The button stays in both cases.
    video.current?.play().catch(() => {});
  }

  // biome-ignore lint/correctness/useExhaustiveDependencies: Another clip begins by itself.
  useEffect(() => {
    setAt(0);
    setIsPlaying(false);
    if (source) play();
    else video.current?.load();
  }, [source]);

  useEffect(() => {
    if (!isPlaying) return;
    let frame = requestAnimationFrame(function look() {
      setAt(video.current?.currentTime ?? 0);
      frame = requestAnimationFrame(look);
    });
    return () => cancelAnimationFrame(frame);
  }, [isPlaying]);

  const now = (clip?.start ?? 0) + at;
  return (
    <>
      <div className="picture">
        {/* biome-ignore lint/a11y/useMediaCaption: The page draws the text itself, which is what this is for. */}
        <video
          ref={video}
          src={source}
          playsInline
          onPlay={() => setIsPlaying(true)}
          onPause={() => setIsPlaying(false)}
          onSeeked={(event) => setAt(event.currentTarget.currentTime)}
          onEnded={(event) => {
            setAt(event.currentTarget.currentTime);
            setIsPlaying(false);
          }}
          onError={() => source && onLost()}
        />
        {clip ? (
          <>
            <div className="shown">
              {textAt(lines, now, tenths).map((text, place) => (
                // biome-ignore lint/suspicious/noArrayIndexKey: Two lines can say the same at once.
                <p key={place} dir="auto">
                  <span>{text}</span>
                </p>
              ))}
            </div>
            <button
              type="button"
              className="play"
              aria-label={isPlaying ? "Pause" : "Play"}
              onClick={() => (isPlaying ? video.current?.pause() : play())}
            >
              {!isPlaying && (
                <svg viewBox="0 0 20 20" width="44" height="44" aria-hidden="true">
                  <path d="M5 2.5v15l12-7.500z" fill="currentColor" />
                </svg>
              )}
            </button>
          </>
        ) : (
          <div className="no-picture">{children}</div>
        )}
      </div>
      <p className="time quiet">{clip ? `${clock(Math.floor(now))} in the video` : "\u00a0"}</p>
    </>
  );
}
