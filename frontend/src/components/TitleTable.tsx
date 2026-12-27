import { type KeyboardEvent, type RefObject, useEffect, useLayoutEffect, useRef } from "react";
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
  /** Which row has the focus. The page keeps it, as the table can go with its last row. */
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
  const { label, titles, names, columns, showsProfile, selection, focusedRow, whyEmpty, isOld } = props;
  const navigate = useNavigate();
  const body = useRef<HTMLTableSectionElement>(null);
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

  function onKeyDown(event: KeyboardEvent<HTMLTableRowElement>, title: ListedTitle) {
    const row = event.currentTarget;
    if (event.target !== row || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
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
    const to = titles[Array.from(row.parentElement?.children ?? []).indexOf(next as Element)];
    if (!to) return;
    (next as HTMLElement).focus();
    selection?.onSelect(to.id);
  }

  return (
    <table
      className={isOld ? "titles old" : "titles"}
      aria-label={label}
      aria-busy={isOld}
      role={selection && "grid"}
    >
      <thead>
        <tr>
          <th scope="col">Title</th>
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
      <tbody
        ref={body}
        onFocus={({ target }) => {
          focusedRow.current = target.closest("tr")?.sectionRowIndex ?? null;
        }}
        onBlur={({ currentTarget }) => {
          // Another window can take the focus, and gives it back to the same row.
          if (!currentTarget.contains(document.activeElement)) focusedRow.current = null;
        }}
      >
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
              onClick={(event) => {
                if (event.target instanceof Element && event.target.closest("a")) return;
                if (selection) selection.onSelect(title.id);
                else navigate(pageOf(title));
              }}
            >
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

function Cell({ title, language }: { title: ListedTitle; language: string }) {
  const state = statesOf(title).find((each) => each.language === language);
  return state ? <LanguageMark state={state} /> : <span className="quiet">Not checked yet</span>;
}
