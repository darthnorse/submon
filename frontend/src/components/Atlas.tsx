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
import type { AtlasList } from "../api";
import { type Names, SPOKEN } from "./LanguageTag";
import { Gap } from "./LongList";
import { useIsTouched } from "./narrow";
import type { LongList } from "./parts";
import { RunSheet } from "./RunSheet";
import { SquareDetails } from "./SquareDetails";
import { useSize } from "./size";
import { type Band, bandOf, calledBy, headingOf, type Run, type Square } from "./squares";
import { count, isolated } from "./text";

/** In pixels: a square, the room beside it, and between two seasons. */
const MEASURES = {
  mouse: { square: 20, between: 4, apart: 22 },
  finger: { square: 12, between: 4, apart: 22 },
};

interface Props {
  list: LongList<AtlasList>;
  part: AtlasList;
  language: string;
  names: Names;
}

/** A square for each video, beside the name of its show or decade. */
export function Atlas({ list, part, language, names }: Props) {
  const isTouched = useIsTouched();
  const { square, between, apart } = MEASURES[isTouched ? "finger" : "mouse"];
  const style = {
    "--square": `${square}px`,
    "--between": `${between}px`,
    "--apart": `${apart}px`,
  } as CSSProperties;
  return (
    <ul className="atlas" style={style} aria-label="Coverage" {...list.of<HTMLUListElement>()}>
      <Gap list={part} side="before" />
      {part.items.map((item, index) => (
        <Row
          key={item.id}
          band={bandOf(item)}
          place={part.skip + index}
          total={part.total}
          language={language}
          names={names}
          isTouched={isTouched}
        />
      ))}
      <Gap list={part} side="after" />
    </ul>
  );
}

interface RowProps {
  band: Band;
  place: number;
  total: number;
  language: string;
  names: Names;
  isTouched: boolean;
}

const Row = memo(function Row({ band, place, total, language, names, isTouched }: RowProps) {
  const { id, name, to, note, share } = band;
  return (
    <li className="band" data-row={id} aria-setsize={total} aria-posinset={place + 1}>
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
      <div className="band-squares">
        {isTouched ? (
          <Seasons band={band} language={language} names={names} />
        ) : (
          <Squares band={band} language={language} names={names} />
        )}
      </div>
      {share && (
        <p className="band-part">
          {share.percent === null ? (
            <span className="quiet">Not needed</span>
          ) : (
            <>
              <strong>{share.percent}%</strong>
              {share.missing > 0 && <span className="quiet">{count(share.missing)} missing</span>}
            </>
          )}
        </p>
      )}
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
