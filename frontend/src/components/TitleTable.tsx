import { type KeyboardEvent, type MouseEvent, useEffect, useId, useRef } from "react";
import { Link, useNavigate } from "react-router";
import type { ListedTitle, TitleList } from "../api";
import { LanguageMark, LanguageTags, type Names } from "./LanguageTag";
import { isShort, type LongList, type Side } from "./parts";
import { MenuButton } from "./RowMenu";
import type { RowSubject } from "./rowActions";

interface Props {
  label: string;
  list: LongList<TitleList>;
  part: TitleList;
  names: Names;
  /** One for each language, or null for all of them in one. */
  columns: readonly string[] | null;
  showsProfile: boolean;
  /** Without it, as on a phone, a row opens its page and none is chosen. */
  selection?: {
    id: number | undefined;
    /** The row that the tab key goes to, also when the chosen title is on it no longer. */
    place: number;
    onSelect: (id: number) => void;
  };
  /** Each row begins with a box, and only that ticks it. */
  ticks: {
    isOn: (id: number) => boolean;
    onTick: (ids: number[], isOn: boolean) => void;
    /** All from one title to another, of which some are not loaded. */
    onTickRange: (first: number, last: number) => void;
    /** Of all that the list has. */
    reach: "all" | "some" | "none";
    onTickAll: (isOn: boolean) => void;
  };
  whyEmpty: (title: ListedTitle) => string;
}

export const pageOf = ({ id }: { id: number }) => `/library/${id}`;

/** The languages of a title, with what the list knows of why one is unknown. */
export const statesOf = ({ languages, unread }: ListedTitle) =>
  languages.map((state) => ({ ...state, isUnread: unread > 0 }));

export function TitleTable(props: Props) {
  const { label, list, part, names, columns, showsProfile, selection, ticks, whyEmpty } = props;
  const { items: titles, skip, total } = part;
  const navigate = useNavigate();
  const body = useRef<HTMLTableSectionElement>(null);
  /** Where a range begins that is ticked with Shift. */
  const lastTicked = useRef<number | null>(null);
  const toShow = useRef<number | null>(null);
  const allBox = useId();
  const isStopLoaded = selection && selection.place >= skip && selection.place < skip + titles.length;

  // The bar can have come over it just now. The focus does not tell: Safari gives none to a box that is tapped.
  useEffect(() => {
    if (toShow.current === null) return;
    body.current?.querySelector(`[data-row="${toShow.current}"]`)?.scrollIntoView({ block: "nearest" });
    toShow.current = null;
  });

  function ticked(id: number) {
    lastTicked.current = id;
    toShow.current = id;
  }
  function tick(title: ListedTitle) {
    ticks.onTick([title.id], !ticks.isOn(title.id));
    ticked(title.id);
  }
  function tickRange(from: number, to: number) {
    const [first, last] = [from, to].map((id) => titles.findIndex((title) => title.id === id)) as [
      number,
      number,
    ];
    if (first < 0 || last < 0) ticks.onTickRange(from, to);
    else
      ticks.onTick(
        titles.slice(Math.min(first, last), Math.max(first, last) + 1).map(({ id }) => id),
        true,
      );
    ticked(to);
  }

  function onClick(event: MouseEvent<HTMLTableRowElement>, title: ListedTitle) {
    const isOn = (selector: string) => event.target instanceof Element && event.target.closest(selector);
    if (isOn("a, .more")) return;
    if (isOn(".tick-box")) {
      const from = lastTicked.current;
      if (event.shiftKey && from !== null && ticks.isOn(from)) tickRange(from, title.id);
      else tick(title);
      // Not the box in it, where the arrow keys do nothing.
      if (selection) event.currentTarget.focus();
    } else if (selection) selection.onSelect(title.id);
    else navigate(pageOf(title));
  }

  function onKeyDown(event: KeyboardEvent<HTMLTableElement>) {
    const { target, currentTarget, key } = event;
    const row = target instanceof HTMLElement && target.matches("tr[data-row]") ? target : null;
    const button = target instanceof HTMLElement && target.matches(".more") ? target : null;
    if (!selection || !(row || button || target === currentTarget)) return;
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    const beside = {
      ArrowRight: row?.querySelector<HTMLElement>(".more"),
      ArrowLeft: button?.closest<HTMLElement>("tr[data-row]"),
    }[key];
    if (beside) {
      event.preventDefault();
      return beside.focus();
    }
    // The table has the focus when its row is too far away to be drawn, or none had it yet.
    const known = list.focusedPlace();
    const place = known ?? list.firstPlace();
    const title = titles[place - skip];
    if (row && title && key === " ") {
      event.preventDefault();
      return tick(title);
    }
    if (row && title && key === "Enter") return navigate(pageOf(title));
    const step = known === null ? 0 : 1;
    const next = {
      ArrowDown: Math.min(place + step, total - 1),
      ArrowUp: Math.max(place - step, 0),
      Home: 0,
      End: total - 1,
    }[key];
    if (next === undefined) return;
    event.preventDefault();
    list.goTo(next, (id) => {
      if (event.shiftKey && title) tickRange(title.id, id);
      selection.onSelect(id);
    });
  }

  return (
    <table
      {...list.of<HTMLTableElement>()}
      {...(selection && !isStopLoaded && { tabIndex: 0 })}
      className="titles"
      style={{ minWidth: columns ? `${23 + 8.5 * columns.length}rem` : undefined }}
      aria-label={label}
      aria-rowcount={total + 1}
      role={selection && "grid"}
      onKeyDown={onKeyDown}
    >
      <thead>
        <tr aria-rowindex={1}>
          <th scope="col" className="tick-box">
            <AllBox id={allBox} {...ticks} />
          </th>
          {!selection ? (
            <th scope="col" aria-label="Title">
              <label htmlFor={allBox}>Select all</label>
            </th>
          ) : (
            <th scope="col">Title</th>
          )}
          {columns?.map((language) => (
            <th scope="col" className="language" key={language}>
              <bdi>{names.of(language)}</bdi>
            </th>
          ))}
          {selection && !columns && <th scope="col">Subtitles</th>}
          {selection && showsProfile && (
            <th scope="col" className="wide">
              Profile
            </th>
          )}
          <td className="more-of" />
        </tr>
      </thead>
      <RowsGap part={part} side="before" />
      <tbody ref={body}>
        {titles.map((title, index) => {
          const place = skip + index;
          const isSelected = title.id === selection?.id;
          return (
            <tr
              key={title.id}
              data-row={title.id}
              aria-rowindex={place + 2}
              {...(selection && {
                "aria-selected": isSelected,
                tabIndex: place === selection.place ? 0 : -1,
              })}
              onClick={(event) => onClick(event, title)}
            >
              <td
                className="tick-box"
                // Shift and a click would mark the text in between.
                onMouseDown={(event) => event.shiftKey && event.preventDefault()}
              >
                {/* The click goes on to the row, so that all of the cell ticks. */}
                <input
                  type="checkbox"
                  aria-label={title.name}
                  checked={ticks.isOn(title.id)}
                  readOnly
                  tabIndex={selection && -1}
                />
              </td>
              <th scope="row">
                <Link to={pageOf(title)} tabIndex={selection && -1}>
                  <bdi>{title.name}</bdi>
                </Link>{" "}
                {title.year && <span className="quiet">{title.year}</span>}
                {!selection && (
                  <LanguageTags languages={statesOf(title)} names={names} empty={whyEmpty(title)} />
                )}
              </th>
              {title.languages.length > 0
                ? columns?.map((language) => (
                    <td key={language}>
                      <Cell title={title} language={language} />
                    </td>
                  ))
                : columns &&
                  columns.length > 0 && (
                    <td colSpan={columns.length} className="quiet">
                      {whyEmpty(title)}
                    </td>
                  )}
              {selection && !columns && (
                <td>
                  <LanguageTags languages={statesOf(title)} names={names} empty={whyEmpty(title)} />
                </td>
              )}
              {selection && showsProfile && (
                <td className="wide quiet">
                  <bdi>{title.profiles.map(({ name }) => name).join(", ")}</bdi>
                </td>
              )}
              <td className="more-of">
                <MenuButton subject={subjectOf(title)} tabIndex={selection && -1} />
              </td>
            </tr>
          );
        })}
      </tbody>
      <RowsGap part={part} side="after" />
    </table>
  );
}

const subjectOf = ({ id, kind, name }: ListedTitle): RowSubject => ({
  kind: kind === "movie" ? "movie" : "show",
  titleId: id,
  name,
});

/** The room of the rows that are not loaded. */
function RowsGap({ part, side }: { part: TitleList; side: Side }) {
  if (!isShort(part, side)) return null;
  return (
    <tbody aria-hidden="true">
      <tr className="gap" data-gap={side}>
        <td />
      </tr>
    </tbody>
  );
}

function AllBox({ id, reach, onTickAll }: { id: string } & Pick<Ticks, "reach" | "onTickAll">) {
  return (
    <label>
      <input
        id={id}
        type="checkbox"
        aria-label="Select all"
        checked={reach === "all"}
        ref={(box) => {
          if (box) box.indeterminate = reach === "some";
        }}
        onChange={() => onTickAll(reach !== "all")}
      />
    </label>
  );
}
type Ticks = Props["ticks"];

function Cell({ title, language }: { title: ListedTitle; language: string }) {
  const state = statesOf(title).find((each) => each.language === language);
  return state ? <LanguageMark state={state} /> : <span className="quiet">Not checked yet</span>;
}
