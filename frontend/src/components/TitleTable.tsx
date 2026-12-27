import { type KeyboardEvent, useEffect, useRef } from "react";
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
  selection?: { id: number | undefined; isFromAddress: boolean; onSelect: (id: number) => void };
  /** These are not yet the ones that were asked for. */
  isOld: boolean;
}

export const pageOf = ({ id }: { id: number }) => `/library/${id}`;

export function TitleTable({ label, titles, names, columns, showsProfile, selection, isOld }: Props) {
  const navigate = useNavigate();
  const body = useRef<HTMLTableSectionElement>(null);
  const comesBack = useRef(selection?.isFromAddress);
  useEffect(() => {
    if (comesBack.current)
      body.current?.querySelector("[aria-selected=true]")?.scrollIntoView({ block: "nearest" });
  }, []);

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
      <tbody ref={body}>
        {titles.map((title) => {
          const isSelected = title.id === selection?.id;
          return (
            <tr
              key={title.id}
              {...(selection && {
                "aria-selected": isSelected,
                tabIndex: isSelected ? 0 : -1,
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
                {!selection && <LanguageTags languages={title.languages} names={names} />}
              </th>
              {columns?.map((language) => (
                <td key={language}>
                  <Cell title={title} language={language} />
                </td>
              ))}
              {selection && !columns && (
                <td>
                  <LanguageTags languages={title.languages} names={names} />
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
  const state = title.languages.find((each) => each.language === language);
  return state ? <LanguageMark state={state} /> : <span className="quiet">Not checked yet</span>;
}
