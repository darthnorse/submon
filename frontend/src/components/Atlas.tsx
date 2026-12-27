import {
  type CSSProperties,
  type FocusEvent,
  type KeyboardEvent,
  type MouseEvent,
  memo,
  type RefObject,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { Link } from "react-router";
import { type Names, SPOKEN } from "./LanguageTag";
import { useIsTouched } from "./narrow";
import { RunSheet } from "./RunSheet";
import { SquareDetails } from "./SquareDetails";
import { useSize } from "./size";
import { type Band, calledBy, headingOf, heightOf, type Measures, type Run, type Square } from "./squares";
import { count, isolated } from "./text";

const MEASURES: Record<"mouse" | "finger", Measures> = {
  mouse: { square: 20, gap: 4, apart: 22, label: 24 },
  finger: { square: 12, gap: 4, apart: 22, label: 38 },
};
/** So many are drawn at once, about as many as any screen shows. */
const FIRST = 3;

interface Props {
  bands: readonly Band[];
  language: string;
  names: Names;
}

/** A square for each video, beside the name of its show or decade. */
export function Atlas({ bands, language, names }: Props) {
  const isTouched = useIsTouched();
  const measures = MEASURES[isTouched ? "finger" : "mouse"];
  const style = {
    "--square": `${measures.square}px`,
    "--between": `${measures.gap}px`,
    "--apart": `${measures.apart}px`,
  } as CSSProperties;
  return (
    <ul className="atlas" style={style}>
      {bands.map((band, place) => (
        <Row
          key={band.key}
          band={band}
          language={language}
          names={names}
          isTouched={isTouched}
          measures={measures}
          isFirst={place < FIRST}
        />
      ))}
    </ul>
  );
}

/** Whether something was ever near the window. */
function useWasNear(of: RefObject<Element | null>, isFirst: boolean) {
  const [wasNear, setWasNear] = useState(isFirst);
  useEffect(() => {
    if (wasNear || !of.current) return;
    const observer = new IntersectionObserver(
      (seen) => {
        if (seen.some(({ isIntersecting }) => isIntersecting)) setWasNear(true);
      },
      { rootMargin: "100% 0px" },
    );
    observer.observe(of.current);
    return () => observer.disconnect();
  }, [of, wasNear]);
  return wasNear;
}

interface RowProps {
  band: Band;
  language: string;
  names: Names;
  isTouched: boolean;
  measures: Measures;
  isFirst: boolean;
}

const Row = memo(function Row({ band, language, names, isTouched, measures, isFirst }: RowProps) {
  const { name, to, note, percent, missing, runs } = band;
  const place = useRef<HTMLDivElement>(null);
  const isDrawn = useWasNear(place, isFirst);
  const { width } = useSize(place);
  return (
    <li className="band">
      <div className="band-name">
        <h2>
          {to ? (
            <Link to={to}>
              <bdi>{name}</bdi>
            </Link>
          ) : (
            name
          )}
        </h2>
        <span className="quiet">{note}</span>
      </div>
      <div className="band-squares" ref={place}>
        {!isDrawn ? (
          <div style={{ height: heightOf(runs, width, measures) }} />
        ) : isTouched ? (
          <Seasons band={band} language={language} names={names} />
        ) : (
          <Squares band={band} language={language} names={names} />
        )}
      </div>
      <p className="band-part">
        {percent === null ? (
          <span className="quiet">Not needed</span>
        ) : (
          <>
            <strong>{percent}%</strong>
            {missing > 0 && <span className="quiet">{count(missing)} missing</span>}
          </>
        )}
      </p>
    </li>
  );
});

interface InBand {
  band: Band;
  language: string;
  names: Names;
}

const cellOf = (target: EventTarget) =>
  target instanceof Element ? target.closest<HTMLButtonElement>(".square") : null;

/** The one in the row of squares above or below that is nearest. */
function acrossRows(cells: readonly HTMLElement[], from: HTMLElement, by: -1 | 1) {
  const at = from.getBoundingClientRect();
  let best: HTMLElement | undefined;
  let least = [Number.POSITIVE_INFINITY, Number.POSITIVE_INFINITY] as const;
  for (const cell of cells) {
    const { top, left } = cell.getBoundingClientRect();
    const down = (top - at.top) * by;
    const aside = Math.abs(left - at.left);
    if (down <= 1 || down > least[0] + 1 || (Math.abs(down - least[0]) <= 1 && aside >= least[1])) continue;
    least = [down, aside];
    best = cell;
  }
  return best;
}

/** For a mouse and the keyboard: all squares are one stop of the tab key, and each opens what is known of it. */
function Squares({ band, language, names }: InBand) {
  const { runs } = band;
  const squares = runs.flatMap((run) => run.squares);
  const box = useRef<HTMLDivElement>(null);
  const [stop, setStop] = useState(squares[0]?.key);
  const [open, setOpen] = useState<string | null>(null);
  const shown = squares.find(({ key }) => key === open);
  // The one that was the stop can be gone after a reload.
  const stopKey = squares.some(({ key }) => key === stop) ? stop : squares[0]?.key;

  function onKeyDown(event: KeyboardEvent) {
    const from = cellOf(event.target);
    if (!from || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
    const cells = [...(box.current?.querySelectorAll<HTMLButtonElement>(".square") ?? [])];
    const at = cells.indexOf(from);
    const ways: Record<string, () => HTMLElement | undefined> = {
      ArrowLeft: () => cells[at - 1],
      ArrowRight: () => cells[at + 1],
      ArrowUp: () => acrossRows(cells, from, -1),
      ArrowDown: () => acrossRows(cells, from, 1),
      Home: () => cells[0],
      End: () => cells.at(-1),
    };
    const way = ways[event.key];
    if (!way) return;
    event.preventDefault();
    way()?.focus();
  }

  const cell = (key: string) =>
    box.current?.querySelector<HTMLElement>(`.square[data-key="${CSS.escape(key)}"]`);

  return (
    // biome-ignore lint/a11y/noStaticElementInteractions: What the squares in it do arrives here.
    <div
      ref={box}
      className="runs"
      onKeyDown={onKeyDown}
      onFocus={({ target }: FocusEvent) => {
        const key = cellOf(target)?.dataset.key;
        if (key) setStop(key);
      }}
      onClick={({ target }: MouseEvent) => {
        const key = cellOf(target)?.dataset.key;
        if (key) setOpen((now) => (now === key ? null : key));
      }}
    >
      {runs.map((run) => (
        <RunOfSquares
          key={run.key}
          run={run}
          stop={run.squares.some(({ key }) => key === stopKey) ? (stopKey ?? null) : null}
          open={run.squares.some(({ key }) => key === open) ? open : null}
        />
      ))}
      {shown && (
        <Popover
          key={shown.key}
          square={shown}
          language={language}
          names={names}
          box={box}
          at={() => cell(shown.key) ?? null}
          onClose={() => setOpen(null)}
        />
      )}
    </div>
  );
}

const RunOfSquares = memo(function RunOfSquares(props: {
  run: Run;
  stop: string | null;
  open: string | null;
}) {
  const { run, stop, open } = props;
  return (
    <div className="run">
      {run.name && <span className="quiet">{run.name}</span>}
      <div className="squares">
        {run.squares.map((square) => {
          const said = `${calledBy(square)}, ${SPOKEN[square.status]}`;
          return (
            <button
              key={square.key}
              type="button"
              className={`square shape-${square.status}${square.key === open ? " is-open" : ""}`}
              data-key={square.key}
              tabIndex={square.key === stop ? 0 : -1}
              aria-label={said}
              aria-haspopup="dialog"
              title={said}
            />
          );
        })}
      </div>
    </div>
  );
});

interface PopoverProps {
  square: Square;
  language: string;
  names: Names;
  box: RefObject<HTMLElement | null>;
  /** The square on the page. */
  at: () => HTMLElement | null;
  onClose: () => void;
}

const BESIDE = 8;

function Popover({ square, language, names, box, at, onClose }: PopoverProps) {
  const popover = useRef<HTMLDivElement>(null);
  const [place, setPlace] = useState<{ left: number; top: number } | { left: number; bottom: number }>();
  const { width } = useSize(box);
  const { width: own } = useSize(popover);

  // biome-ignore lint/correctness/useExhaustiveDependencies: Another width moves the squares, and larger text widens the popover.
  useLayoutEffect(() => {
    const [cell, inside, its] = [at(), box.current, popover.current];
    if (!cell || !inside || !its) return;
    const [from, around, size] = [cell, inside, its].map((each) => each.getBoundingClientRect()) as [
      DOMRect,
      DOMRect,
      DOMRect,
    ];
    const left = Math.max(0, Math.min(from.left - around.left - 16, around.width - size.width));
    // It grows when the rest is loaded.
    const needed = size.height + 160;
    const isAbove = from.bottom + needed > innerHeight && from.top > innerHeight - from.bottom;
    setPlace(
      isAbove
        ? { left, bottom: around.bottom - from.top + BESIDE }
        : { left, top: from.bottom - around.top + BESIDE },
    );
  }, [width, own]);

  const isPlaced = place !== undefined;
  useEffect(() => {
    // Until then it is hidden, and cannot have the focus.
    if (isPlaced) popover.current?.querySelector("a")?.focus({ preventScroll: true });
  }, [isPlaced]);
  useEffect(() => {
    const leave = ({ target }: Event) => {
      if (target instanceof Node && !popover.current?.contains(target) && !at()?.contains(target)) onClose();
    };
    document.addEventListener("pointerdown", leave);
    document.addEventListener("focusin", leave);
    return () => {
      document.removeEventListener("pointerdown", leave);
      document.removeEventListener("focusin", leave);
    };
  }, [at, onClose]);

  return (
    <div
      ref={popover}
      className="popover"
      role="dialog"
      aria-label={calledBy(square)}
      style={place ?? { visibility: "hidden" }}
      onKeyDown={(event) => {
        if (event.key !== "Escape") return;
        event.stopPropagation();
        at()?.focus();
        onClose();
      }}
    >
      <p>
        <b>
          <bdi>{headingOf(square)}</bdi>
        </b>
        {square.is !== "movie" && square.name && <span className="quiet block">{square.place}</span>}
      </p>
      <SquareDetails square={square} language={language} names={names} />
    </div>
  );
}

/** For a finger, which hits a season and not a square: a season opens as a list. */
function Seasons({ band, language, names }: InBand) {
  const [open, setOpen] = useState<string | null>(null);
  const shown = band.runs.find(({ key }) => key === open);
  return (
    <div className="runs">
      {band.runs.map((run) => (
        <button
          key={run.key}
          type="button"
          className="run"
          aria-haspopup="dialog"
          aria-label={`${isolated(band.name)}${run.name && `, ${run.name.toLowerCase()}`}, ${summaryOf(run)}`}
          onClick={() => setOpen(run.key)}
        >
          {run.name && <span className="quiet">{run.name}</span>}
          <span className="squares">
            {run.squares.map(({ key, status }) => (
              <i key={key} className={`shape-${status}`} />
            ))}
          </span>
        </button>
      ))}
      {shown && (
        <RunSheet
          title={shown.name ? `${isolated(band.name)}, ${shown.name.toLowerCase()}` : band.name}
          run={shown}
          language={language}
          names={names}
          onClose={() => setOpen(null)}
        />
      )}
    </div>
  );
}

function summaryOf({ squares }: Run) {
  const missing = squares.filter(({ status }) => status === "missing").length;
  return `${count(missing)} of ${count(squares.length)} missing`;
}
