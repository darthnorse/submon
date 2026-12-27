import {
  type KeyboardEvent,
  type MouseEvent,
  type RefObject,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
} from "react";
import { Link, useNavigate } from "react-router";
import type { ListedTitle } from "../api";
import { LanguageMark, LanguageTags, type Names } from "./LanguageTag";

interface Props {
  label: string;
  titles: readonly ListedTitle[];
  names: Names;
  /** One for each language, or null for all of them in one. */
  columns: readonly string[] | null;
  showsProfile: boolean;
  /** Without it, as on a phone, a row opens its page and none is chosen. */
  selection?: {
    id: number | undefined;
    /** The row that the tab key goes to, also when the chosen title is on it no longer. */
    place: number;
    isFromAddress: boolean;
    onSelect: (id: number) => void;
  };
  /** With them each row begins with a box, and only that ticks it. */
  ticks?: {
    isOn: (id: number) => boolean;
    onTick: (ids: number[], isOn: boolean) => void;
  };
  table: RefObject<HTMLTableElement | null>;
  /** Which row has the focus, or the first for the rest of the table. The page keeps it, as the table can go with its last row. */
  focusedRow: RefObject<number | null>;
  whyEmpty: (title: ListedTitle) => string;
  /** These are not yet the ones that were asked for. */
  isOld: boolean;
}

export const pageOf = ({ id }: { id: number }) => `/library/${id}`;

/** The languages of a title, with what the list knows of why one is unknown. */
export const statesOf = ({ languages, unread }: ListedTitle) =>
  languages.map((state) => ({ ...state, isUnread: unread > 0 }));

export function TitleTable(props: Props) {
  const { label, titles, names, columns, showsProfile, selection, ticks, whyEmpty, isOld } = props;
  const { table, focusedRow } = props;
  const navigate = useNavigate();
  const body = useRef<HTMLTableSectionElement>(null);
  /** Where a range begins that is ticked with Shift. */
  const lastTicked = useRef<number | null>(null);
  const pageBox = useId();
  const comesBack = useRef(selection?.isFromAddress);
  useEffect(() => {
    if (comesBack.current)
      body.current?.querySelector("[aria-selected=true]")?.scrollIntoView({ block: "nearest" });
  }, []);

  // A row that goes takes the focus with it. The one that is now in its place gets it.
  useLayoutEffect(() => {
    const rows = [...(body.current?.rows ?? [])];
    if (focusedRow.current === null) return;
    const at = rows.findIndex((row) => row.contains(document.activeElement));
    if (at >= 0) focusedRow.current = at;
    else if (document.activeElement === document.body) {
      const row = rows[Math.min(focusedRow.current, rows.length - 1)];
      (selection ? row : row?.querySelector("a"))?.focus();
    }
  });

  function tick(title: ListedTitle) {
    ticks?.onTick([title.id], !ticks.isOn(title.id));
    lastTicked.current = title.id;
  }
  function tickRange(from: number, to: number) {
    const some = titles.slice(Math.min(from, to), Math.max(from, to) + 1).map(({ id }) => id);
    ticks?.onTick(some, true);
    lastTicked.current = titles[to]?.id ?? null;
  }

  function onClick(event: MouseEvent<HTMLTableRowElement>, title: ListedTitle, place: number) {
    const isOn = (selector: string) => event.target instanceof Element && event.target.closest(selector);
    if (isOn("a")) return;
    if (ticks && isOn(".tick-box")) {
      const from = titles.findIndex(({ id }) => id === lastTicked.current && ticks.isOn(id));
      if (event.shiftKey && from >= 0) tickRange(from, place);
      else tick(title);
      // Not the box in it, where the arrow keys do nothing.
      if (selection) event.currentTarget.focus();
    } else if (selection) selection.onSelect(title.id);
    else navigate(pageOf(title));
  }

  function onKeyDown(event: KeyboardEvent<HTMLTableRowElement>, title: ListedTitle) {
    const row = event.currentTarget;
    if (event.target !== row || event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.shiftKey && !ticks) return;
    if (ticks && event.key === " ") {
      event.preventDefault();
      return tick(title);
    }
    if (event.key === "Enter") return navigate(pageOf(title));
    const next = {
      ArrowDown: row.nextElementSibling,
      ArrowUp: row.previousElementSibling,
      Home: row.parentElement?.firstElementChild,
      End: row.parentElement?.lastElementChild,
    }[event.key];
    if (next === undefined) return;
    event.preventDefault();
    // The row knows where it is, also when keys come faster than the page is drawn.
    const rows = Array.from(row.parentElement?.children ?? []);
    const place = rows.indexOf(next as Element);
    const to = titles[place];
    if (!to) return;
    if (event.shiftKey) tickRange(rows.indexOf(row), place);
    (next as HTMLElement).focus();
    selection?.onSelect(to.id);
  }

  return (
    <table
      ref={table}
      tabIndex={-1}
      className={isOld ? "titles old" : "titles"}
      aria-label={label}
      aria-busy={isOld}
      role={selection && "grid"}
      onFocus={({ target }) => {
        focusedRow.current = target.closest<HTMLTableRowElement>("tbody tr")?.sectionRowIndex ?? 0;
      }}
      onBlur={({ currentTarget }) => {
        // Another window can take the focus, and gives it back to the same row.
        if (!currentTarget.contains(document.activeElement)) focusedRow.current = null;
      }}
    >
      <thead>
        <tr>
          {ticks && (
            <th scope="col" className="tick-box">
              <PageBox id={pageBox} titles={titles} {...ticks} />
            </th>
          )}
          {ticks && !selection ? (
            <th scope="col" aria-label="Title">
              <label htmlFor={pageBox}>Select all</label>
            </th>
          ) : (
            <th scope="col">Title</th>
          )}
          {columns?.map((language) => (
            <th scope="col" key={language}>
              <bdi>{names.of(language)}</bdi>
            </th>
          ))}
          {selection && !columns && <th scope="col">Subtitles</th>}
          {selection && showsProfile && (
            <th scope="col" className="wide">
              Profile
            </th>
          )}
        </tr>
      </thead>
      <tbody ref={body}>
        {titles.map((title, place) => {
          const isSelected = title.id === selection?.id;
          return (
            <tr
              key={title.id}
              {...(selection && {
                "aria-selected": isSelected,
                tabIndex: place === selection.place ? 0 : -1,
                onKeyDown: (event) => onKeyDown(event, title),
              })}
              onClick={(event) => onClick(event, title, place)}
            >
              {ticks && (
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
              )}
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
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

interface PageBoxProps extends NonNullable<Props["ticks"]> {
  id: string;
  titles: readonly ListedTitle[];
}

function PageBox({ id, titles, isOn, onTick }: PageBoxProps) {
  const ids = titles.map(({ id }) => id);
  const number = ids.filter(isOn).length;
  const isWhole = number === ids.length;
  return (
    <label>
      <input
        id={id}
        type="checkbox"
        aria-label="Select all on this page"
        checked={isWhole}
        ref={(box) => {
          if (box) box.indeterminate = number > 0 && !isWhole;
        }}
        onChange={() => onTick(ids, !isWhole)}
      />
    </label>
  );
}

function Cell({ title, language }: { title: ListedTitle; language: string }) {
  const state = statesOf(title).find((each) => each.language === language);
  return state ? <LanguageMark state={state} /> : <span className="quiet">Not checked yet</span>;
}
