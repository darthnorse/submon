import { keepPreviousData, useQuery } from "@tanstack/react-query";
import {
  type FocusEvent,
  type KeyboardEvent,
  type ReactNode,
  useEffect,
  useId,
  useRef,
  useState,
} from "react";
import { flushSync } from "react-dom";
import { useLocation, useNavigate, useSearchParams } from "react-router";
import {
  findQuery,
  type ListedTitle,
  type MediaKind,
  profilesQuery,
  queryClient,
  rootsQuery,
  serversQuery,
} from "../api";
import { Failure } from "./Failure";
import { shortcut, useFinderOpens } from "./finding";
import { LanguageTags, type Names, useLanguageNames } from "./LanguageTag";
import { useIsBarNarrow, useIsTouched } from "./narrow";
import { whyNoLanguages } from "./reasons";
import { pageOf, statesOf } from "./TitleTable";
import { count, isolated, plural } from "./text";

const NAME = "Find a title";
const LIBRARY = "/library";

/** The search in the bar of every page, once there is something to find. */
export function Finder() {
  const { data: servers } = useQuery(serversQuery);
  const { data: roots } = useQuery(rootsQuery);
  const { pathname } = useLocation();
  const isNarrow = useIsBarNarrow();
  if (!servers?.length || !roots?.length || pathname.startsWith("/setup")) return null;
  return isNarrow ? <OverScreen /> : <InBar />;
}

/** What had the focus before, to give it back. */
function useBefore() {
  const before = useRef<Element | null>(null);
  return {
    keep: (element: Element | null) => {
      before.current = element;
    },
    giveBack: () => {
      const element = before.current;
      if (element instanceof HTMLElement && element.isConnected && element !== document.body)
        element.focus({ preventScroll: true });
      else (document.activeElement as HTMLElement | null)?.blur();
    },
  };
}

/** The search that the library shows now, which is the one to change there. */
function useSearchNow() {
  const { pathname } = useLocation();
  const [params] = useSearchParams();
  return pathname === LIBRARY ? (params.get("q") ?? "") : "";
}

function InBar() {
  const now = useSearchNow();
  const { keep, giveBack } = useBefore();
  const box = useRef<HTMLDivElement>(null);
  const field = useRef<HTMLInputElement>(null);
  const [isOpen, setIsOpen] = useState(false);
  const [text, setText] = useState("");
  const isTouched = useIsTouched();
  const close = () => {
    setIsOpen(false);
    setText("");
  };
  useFinderOpens(() => field.current?.focus());

  useEffect(() => {
    if (!isOpen) return;
    // By now a press on something that can have the focus has given it that.
    const leave = ({ target }: Event) => {
      if (target instanceof Node && box.current?.contains(target)) return;
      setIsOpen(false);
      setText("");
      const { activeElement } = document;
      const isTaken = activeElement instanceof HTMLElement && activeElement.tabIndex >= 0;
      if (!isTaken || activeElement === field.current) giveBack();
    };
    document.addEventListener("pointerup", leave);
    return () => document.removeEventListener("pointerup", leave);
  });

  function onFocus({ target, relatedTarget }: FocusEvent) {
    if (isOpen || target !== field.current) return;
    keep(relatedTarget);
    flushSync(() => {
      setIsOpen(true);
      setText(now);
    });
    field.current?.select();
  }
  function onBlur({ relatedTarget }: FocusEvent) {
    const isElsewhere = relatedTarget instanceof HTMLElement && !box.current?.contains(relatedTarget);
    if (isElsewhere && relatedTarget.tabIndex >= 0) close();
  }

  return (
    <search className="finder" ref={box} onFocus={onFocus} onBlur={onBlur}>
      <Combobox
        field={field}
        text={text}
        isOpen={isOpen}
        onType={setText}
        onClose={() => {
          close();
          giveBack();
        }}
      />
      {!isOpen && !isTouched && <span className="keys">{shortcut()}</span>}
    </search>
  );
}

function OverScreen() {
  const now = useSearchNow();
  const { keep, giveBack } = useBefore();
  const dialog = useRef<HTMLDialogElement>(null);
  const field = useRef<HTMLInputElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const [isOpen, setIsOpen] = useState(false);
  const [text, setText] = useState("");
  useAsHighAsSeen(dialog, isOpen);

  function open() {
    const { activeElement } = document;
    // Safari gives no focus to a button that is tapped.
    keep(activeElement === document.body ? button.current : activeElement);
    flushSync(() => {
      setIsOpen(true);
      setText(now);
    });
    dialog.current?.showModal();
    field.current?.focus();
    field.current?.select();
  }
  useFinderOpens(open);

  return (
    <>
      <button type="button" ref={button} className="icon" aria-label={NAME} title={NAME} onClick={open}>
        <Glass />
      </button>
      <dialog
        ref={dialog}
        className="finder over-screen"
        aria-label={NAME}
        onClose={() => {
          setIsOpen(false);
          giveBack();
        }}
      >
        {isOpen && (
          <Combobox
            field={field}
            text={text}
            isOpen
            onType={setText}
            onClose={() => dialog.current?.close()}
            hasButton
          />
        )}
      </dialog>
    </>
  );
}

/** The keyboard of a phone covers the page without making it smaller. */
function useAsHighAsSeen(of: { current: HTMLElement | null }, isOn: boolean) {
  useEffect(() => {
    const view = window.visualViewport;
    if (!isOn || !view) return;
    const measure = () => {
      if (view.scale < 1.05) of.current?.style.setProperty("--seen", `${view.height + view.offsetTop}px`);
    };
    measure();
    view.addEventListener("resize", measure);
    view.addEventListener("scroll", measure);
    return () => {
      view.removeEventListener("resize", measure);
      view.removeEventListener("scroll", measure);
    };
  }, [of, isOn]);
}

const Glass = () => (
  <svg viewBox="0 0 20 20" width="20" height="20" aria-hidden="true">
    <circle cx="8.5" cy="8.5" r="5.5" fill="none" stroke="currentColor" strokeWidth="2" />
    <path d="M12.500 12.500l5 5" stroke="currentColor" strokeWidth="2" />
  </svg>
);

/** What is asked for: what was typed, once the owner stops for a moment. */
function useSettled(text: string) {
  const [settled, setSettled] = useState(text);
  useEffect(() => {
    if (text === settled) return;
    const timer = setTimeout(() => setSettled(text), 150);
    return () => clearTimeout(timer);
  }, [text, settled]);
  return settled;
}

const ALL = "all";

interface ComboboxProps {
  field: { current: HTMLInputElement | null };
  text: string;
  isOpen: boolean;
  onType: (text: string) => void;
  /** Gives the focus back, too. */
  onClose: () => void;
  hasButton?: boolean;
}

function Combobox({ field, text, isOpen, onType, onClose, hasButton = false }: ComboboxProps) {
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const [params] = useSearchParams();
  const names = useLanguageNames();
  const { data: profiles = [] } = useQuery(profilesQuery);
  const id = useId();
  const query = text.trim();
  const settled = useSettled(query);
  const { data, error, refetch, isFetching } = useQuery({
    ...findQuery(settled),
    enabled: isOpen && settled !== "" && query !== "",
    placeholderData: keepPreviousData,
  });
  const [chosen, setChosen] = useState<string | null>(null);
  const shown = isOpen && query && names ? data : undefined;
  const isCurrent = data?.asked === query;
  const hasFailed = error !== null && settled === query && !isFetching && !isCurrent;
  const items = hasFailed ? [] : (shown?.items ?? []);
  const keys = items.length > 0 ? [...items.map((title) => `${title.id}`), ALL] : [];
  const place = chosen === null ? -1 : keys.indexOf(chosen);
  const optionId = (key: string) => `${id}-${key}`;
  const latest = useRef(query);
  useEffect(() => {
    latest.current = isOpen ? query : "";
    return () => {
      latest.current = "";
    };
  }, [query, isOpen]);
  const [isLeaving, setIsLeaving] = useState(false);

  function openTitle(title: ListedTitle) {
    onClose();
    navigate(pageOf(title));
  }

  async function openLibrary() {
    const isThere = pathname === LIBRARY;
    if (!query && !(isThere && params.has("q"))) return;
    const next = new URLSearchParams();
    if (query) {
      setIsLeaving(true);
      // Whether there are movies among them decides where the library opens.
      const found = await queryClient.fetchQuery(findQuery(query)).catch(() => undefined);
      setIsLeaving(false);
      if (latest.current !== query) return;
      const has = (kind: MediaKind) => (found?.kinds[kind].titles ?? 0) > 0;
      const isSeries = isThere && params.get("kind") === "series";
      const kinds: MediaKind[] = isSeries ? ["series", "movie"] : ["movie", "series"];
      next.set("kind", kinds.find(has) ?? "movie");
      next.set("q", query);
    } else if (params.has("kind")) next.set("kind", params.get("kind") ?? "");
    const sort = isThere && params.get("sort");
    if (sort) next.set("sort", sort);
    onClose();
    navigate(`${LIBRARY}?${next}`);
  }

  function choose(key: string) {
    const title = items.find((each) => `${each.id}` === key);
    if (title) openTitle(title);
    else openLibrary();
  }

  function onKeyDown(event: KeyboardEvent) {
    if (event.nativeEvent.isComposing || event.ctrlKey || event.metaKey || event.altKey) return;
    const { key } = event;
    if (key === "Escape") onClose();
    else if (key === "Enter") choose(keys[place] ?? ALL);
    else if (key === "ArrowDown" || key === "ArrowUp") {
      const next = key === "ArrowDown" ? place + 1 : Math.max(place, 0) - 1;
      setChosen(keys.at(next % keys.length) ?? null);
    } else return;
    event.preventDefault();
  }

  function status() {
    if (!isOpen || !query || hasFailed) return "";
    if (isLeaving || !isCurrent || !names) return "Searching…";
    if (data.total === 0) return `Nothing is called ${isolated(query)}, or has it in its path.`;
    return `${plural(data.total, "title")} found`;
  }
  const said = status();

  return (
    <>
      <div className="finder-field">
        <input
          ref={field}
          type="text"
          role="combobox"
          aria-label={NAME}
          aria-autocomplete="list"
          aria-expanded={keys.length > 0}
          aria-controls={keys.length > 0 ? id : undefined}
          aria-activedescendant={place >= 0 ? optionId(keys[place] as string) : undefined}
          aria-keyshortcuts="Control+K Meta+K /"
          value={text}
          onChange={({ target }) => {
            onType(target.value);
            setChosen(null);
          }}
          onKeyDown={onKeyDown}
          maxLength={200}
          placeholder={hasButton ? "Name, path or IMDb id" : NAME}
          autoComplete="off"
          autoCapitalize="none"
          autoCorrect="off"
          spellCheck={false}
          enterKeyHint="search"
        />
        {hasButton && (
          <button type="button" onClick={onClose}>
            Close
          </button>
        )}
      </div>
      <div className={isOpen && query ? "found" : undefined}>
        <p role="status" className={said.endsWith("found") ? "hidden" : "quiet"}>
          {said}
        </p>
        {hasFailed && query && <Failure problem={error} onRetry={refetch} />}
        {keys.length > 0 && names && data && (
          <div role="listbox" id={id} aria-label="Titles" aria-busy={!isCurrent}>
            {items.map((title) => (
              <Option
                key={title.id}
                id={optionId(`${title.id}`)}
                isChosen={keys[place] === `${title.id}`}
                onChoose={() => openTitle(title)}
              >
                <Match
                  title={title}
                  names={names}
                  empty={whyNoLanguages(
                    title.away > 0,
                    title.profiles.map(({ id }) => id),
                    profiles,
                  )}
                />
              </Option>
            ))}
            <Option id={optionId(ALL)} isChosen={keys[place] === ALL} onChoose={openLibrary}>
              {!isCurrent
                ? "Show all in the Library"
                : data.total === 1
                  ? "Show it in the Library"
                  : `Show all ${count(data.total)} in the Library`}
            </Option>
          </div>
        )}
      </div>
    </>
  );
}

interface OptionProps {
  id: string;
  isChosen: boolean;
  onChoose: () => void;
  children: ReactNode;
}

function Option({ id, isChosen, onChoose, children }: OptionProps) {
  const option = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (isChosen) option.current?.scrollIntoView({ block: "nearest" });
  }, [isChosen]);
  return (
    // biome-ignore lint/a11y/useKeyWithClickEvents: The keys are those of the field, which keeps the focus.
    <div
      ref={option}
      id={id}
      role="option"
      tabIndex={-1}
      aria-selected={isChosen}
      onMouseDown={(event) => event.preventDefault()}
      onClick={onChoose}
    >
      {children}
    </div>
  );
}

function Match({ title, names, empty }: { title: ListedTitle; names: Names; empty: string }) {
  const { name, year, kind, poster } = title;
  return (
    <>
      {poster ? <img src={poster} alt="" width="36" height="54" /> : <span className="no-poster" />}
      <span>
        <bdi>{name}</bdi>
        <span className="quiet">{[year, kind].filter(Boolean).join(", ")}</span>
        <LanguageTags languages={statesOf(title)} names={names} empty={empty} />
      </span>
    </>
  );
}
