import { useQuery } from "@tanstack/react-query";
import {
  createContext,
  type KeyboardEvent,
  type ReactNode,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { Link, useLocation } from "react-router";
import {
  ApiProblem,
  api,
  type Batch,
  changeTiming,
  forgetCoverage,
  ok,
  profilesQuery,
  rootsQuery,
  type Title,
  titleQuery,
  useAction,
} from "../api";
import { Sheet, useModal } from "./Dialog";
import { Failure } from "./Failure";
import { Begun, MissingQuestion } from "./GetMissing";
import { useLanguageNames } from "./LanguageTag";
import { useIsNarrow } from "./narrow";
import { toEpisode, videoKey } from "./PlaceName";
import { actionsOf, type RowActions, type RowSubject } from "./rowActions";
import { useTitleScan } from "./ScanTitle";
import { count, isolated, plural } from "./text";
import { useWatch } from "./Watch";

type Open = (opened: Pick<Opened, "subject" | "button" | "isByKey">) => void;
const Opening = createContext<Open>(() => {});

interface Opened {
  subject: RowSubject;
  button: HTMLElement;
  isByKey: boolean;
  on: string;
  step: "menu" | "missing";
  begun: Batch | null;
}

/** Holds the menu for all pages, as the row that opened it can leave its list meanwhile. */
export function RowMenuProvider({ children }: { children: ReactNode }) {
  const { pathname } = useLocation();
  const [opened, setOpened] = useState<Opened | null>(null);
  if (opened && opened.on !== pathname) setOpened(null);
  // The same one for as long as the page is, so that no row is drawn again when the menu opens.
  const open = useCallback<Open>(
    (by) => setOpened({ ...by, on: pathname, step: "menu", begun: null }),
    [pathname],
  );
  const close = () => setOpened(null);
  const goTo = (change: Partial<Opened>) => setOpened((now) => now && { ...now, ...change });
  return (
    <Opening.Provider value={open}>
      {children}
      {opened?.step === "menu" && (
        <RowMenu {...opened} onMissing={() => goTo({ step: "missing" })} onClose={close} />
      )}
      {opened?.step === "missing" && (
        <MissingQuestion
          titles={[opened.subject.titleId]}
          episode={opened.subject.kind === "episode" ? opened.subject.episodeId : null}
          of={isolated(opened.subject.name)}
          onClose={close}
          onBegun={(begun) => goTo({ step: "menu", begun })}
        />
      )}
    </Opening.Provider>
  );
}

interface ButtonProps {
  subject: RowSubject;
  tabIndex?: 0 | -1 | undefined;
}

export function MenuButton({ subject, tabIndex }: ButtonProps) {
  const open = useContext(Opening);
  return (
    <button
      type="button"
      className="more"
      aria-label={`More for ${isolated(subject.name)}`}
      aria-haspopup="menu"
      tabIndex={tabIndex}
      onClick={({ currentTarget, detail }) => {
        // Safari gives a button that is clicked no focus, and the menu gives it back to what had it.
        currentTarget.focus();
        open({ subject, button: currentTarget, isByKey: detail === 0 });
      }}
    >
      …
    </button>
  );
}

// TypeScript does not know this option yet.
const UNFRAMED: FocusOptions & { focusVisible: boolean } = { focusVisible: false };

/** The least room below the button, so that the menu does not change sides once it is loaded. */
const ROOM = 240;
const EDGE = 8;

function placeBy(button: HTMLElement, menu: HTMLElement) {
  if (!button.isConnected) return;
  const { top, bottom, right } = button.getBoundingClientRect();
  const { offsetHeight: height, offsetWidth: width, style } = menu;
  const needed = Math.max(height, ROOM) + EDGE;
  const isAbove = bottom + needed > innerHeight && top >= needed;
  const wanted = isAbove ? top - height : bottom;
  style.top = `${Math.max(EDGE, Math.min(wanted, innerHeight - height - EDGE))}px`;
  style.left = `${Math.max(EDGE, Math.min(right, innerWidth - EDGE) - width)}px`;
}

interface MenuProps extends Pick<Opened, "subject" | "button" | "isByKey" | "begun"> {
  onMissing: () => void;
  onClose: () => void;
}

function RowMenu({ subject, button, isByKey, begun, onMissing, onClose }: MenuProps) {
  const isNarrow = useIsNarrow();
  const watch = useWatch();
  const next = useRef<(() => void) | null>(null);
  const modal = useModal(false, () => {
    button.focus();
    (next.current ?? onClose)();
  });
  const { dialog, leave } = modal;
  /** Once it has closed, or the focus would go back to an entry of it. */
  function goOn(then: () => void) {
    next.current = then;
    leave();
  }

  useEffect(() => {
    if (isNarrow) return;
    const place = () => dialog.current && placeBy(button, dialog.current);
    place();
    addEventListener("resize", place);
    addEventListener("scroll", place, { capture: true, passive: true });
    return () => {
      removeEventListener("resize", place);
      removeEventListener("scroll", place, { capture: true });
    };
  }, [button, isNarrow, dialog]);
  useLayoutEffect(() => {
    const menu = dialog.current;
    if (!menu) return;
    if (isNarrow) menu.removeAttribute("style");
    else placeBy(button, menu);
  });

  const { title, actions, problem, retry } = useActions(subject);
  const scan = useTitleScan(subject.titleId, async () => forgetCoverage());
  const timing = useAction(() => checkAll(actions));
  const [checked, setChecked] = useState<Checked | null>(null);

  function told(): ReactNode {
    if (begun) return <Begun batch={begun} />;
    if (scan.isBusy) return "Scanning…";
    if (scan.result) return scan.result;
    if (timing.busy) return "One moment…";
    if (checked && title)
      return <CheckedSaid checked={checked} to={pageOf(subject, title)} onFollow={leave} />;
    return null;
  }
  const said = told();
  const failed = scan.problem ?? timing.problem;

  const isLoaded = actions !== undefined;
  const hasAnswered = Boolean(said || failed);
  // biome-ignore lint/correctness/useExhaustiveDependencies: What had the focus goes with what stood there before.
  useEffect(() => {
    const focused = document.activeElement;
    const isFree = !focused?.closest('[role="menuitem"], .failure, a');
    if (!isFree) return;
    const [close, entry] = [".sheet-head button", '[role="menuitem"]'].map((each) =>
      dialog.current?.querySelector<HTMLElement>(each),
    );
    // Safari would frame the first entry after a tap too, as if it were chosen already.
    if (entry) entry.focus(isByKey ? {} : UNFRAMED);
    else close?.focus();
  }, [isLoaded, hasAnswered]);

  return (
    <Sheet
      modal={modal}
      className={isNarrow ? "row-menu sheet" : "row-menu"}
      title={<bdi>{subject.name}</bdi>}
    >
      {!said && !failed && problem && <Failure problem={problem} onRetry={retry} />}
      {!said && !failed && !problem && !actions && <p role="status">Loading…</p>}
      {!said && !failed && actions && (
        <Entries
          actions={actions}
          onWatch={() =>
            goOn(() => {
              onClose();
              watch({ kind: "choice", name: subject.name, watchable: actions.watch, first: actions.first });
            })
          }
          onMissing={() => goOn(onMissing)}
          onTiming={async () => {
            const done = await timing.start();
            if (done) setChecked(done);
          }}
          onScan={scan.start}
        />
      )}
      {said && <div role="status">{said}</div>}
      {failed && <Failure problem={failed} />}
    </Sheet>
  );
}

/** Undefined until all of it is loaded. */
function useActions(subject: RowSubject) {
  const names = useLanguageNames();
  const title = useQuery(titleQuery(subject.titleId));
  const profiles = useQuery(profilesQuery);
  const roots = useQuery(rootsQuery);
  const failed = [title, profiles, roots].filter(({ data, error }) => error && data === undefined);
  const isLoaded = title.data && profiles.data && roots.data && names;
  return {
    title: title.data,
    actions: isLoaded ? actionsOf(subject, title.data, profiles.data, roots.data, names) : undefined,
    problem: failed[0]?.error,
    retry: () => {
      for (const { refetch } of failed) refetch();
    },
  };
}

interface EntriesProps {
  actions: RowActions;
  onWatch: () => void;
  onMissing: () => void;
  onTiming: () => void;
  onScan: () => void;
}

function Entries({ actions, onWatch, onMissing, onTiming, onScan }: EntriesProps) {
  function onKeyDown(event: KeyboardEvent<HTMLElement>) {
    const items = [...event.currentTarget.querySelectorAll<HTMLElement>("button")];
    const at = items.indexOf(event.target as HTMLElement);
    const to = {
      ArrowDown: items[(at + 1) % items.length],
      ArrowUp: items.at(at < 1 ? -1 : at - 1),
      Home: items[0],
      End: items.at(-1),
    }[event.key];
    if (!to) return;
    event.preventDefault();
    to.focus();
  }

  const entries: [name: string, isThere: boolean, act: () => void][] = [
    ["Watch", actions.watch.length > 0, onWatch],
    ["Get missing subtitles", actions.missing, onMissing],
    [actions.mayCorrect ? "Correct timing" : "Check timing", actions.timing.length > 0, onTiming],
    ["Scan now", actions.scan, onScan],
  ];
  const there = entries.filter(([, isThere]) => isThere);
  if (there.length === 0) return <p>There is nothing to do here now.</p>;
  return (
    <div role="menu" aria-label="What to do" onKeyDown={onKeyDown}>
      {there.map(([name, , act], place) => (
        <button key={name} type="button" role="menuitem" tabIndex={place === 0 ? 0 : -1} onClick={act}>
          {name}
        </button>
      ))}
    </div>
  );
}

interface Checked {
  begun: number;
  videos: number;
  corrects: boolean;
  refused: ApiProblem[];
  /** Each can have begun, although no answer said so. */
  uncertain: ApiProblem[];
}

async function checkAll(actions: RowActions | undefined): Promise<Checked> {
  const { timing = [], mayCorrect: correct = false } = actions ?? {};
  const files = new Set<number>();
  const refused: ApiProblem[] = [];
  const uncertain: ApiProblem[] = [];
  for (const { fileId, subtitleId } of timing) {
    const params = { path: { id: fileId } };
    const body = { subtitle_id: subtitleId, correct };
    try {
      await changeTiming(fileId, () => ok(api.POST("/api/v1/files/{id}/timing-checks", { params, body })));
      files.add(fileId);
    } catch (error) {
      if (!(error instanceof ApiProblem)) throw error;
      (error.isRefusal ? refused : uncertain).push(error);
    }
  }
  const begun = timing.length - refused.length - uncertain.length;
  return { begun, videos: files.size, corrects: correct, refused, uncertain };
}

interface SaidProps {
  checked: Checked;
  to: string;
  onFollow: () => void;
}

function CheckedSaid({ checked, to, onFollow }: SaidProps) {
  const { begun, videos, corrects, refused, uncertain } = checked;
  const all = count(begun + refused.length + uncertain.length);
  const link = (
    <Link to={to} onClick={onFollow}>
      See what it finds
    </Link>
  );
  return (
    <>
      {begun > 0 && (
        <p>
          SubMon is comparing {plural(begun, "subtitle")} with {videos > 1 ? "their videos" : "the video"}.{" "}
          {corrects ? "It corrects what is surely off and keeps the original." : "It changes nothing."} {link}
        </p>
      )}
      {uncertain.length > 0 && (
        <p className="need">
          {`It is not certain that ${count(uncertain.length)} of ${all} ${uncertain.length === 1 ? "was" : "were"} begun. ${uncertain[0]?.message}`}{" "}
          {begun === 0 && link}
        </p>
      )}
      {refused.length > 0 && (
        <p className="need">
          {`${count(refused.length)} of ${all} could not be compared. ${refused[0]?.message}`}
        </p>
      )}
    </>
  );
}

/** With the episode open, if it is one. */
function pageOf(subject: RowSubject, { seasons }: Title): string {
  const page = `/library/${subject.titleId}`;
  if (subject.kind !== "episode") return page;
  const { episodeId, fileIds } = subject;
  if (episodeId === null) return page + toEpisode(null, videoKey(fileIds[0]));
  const its = seasons.find(({ episodes }) => episodes.some(({ id }) => id === episodeId));
  return page + (its ? toEpisode(its.season, episodeId) : "");
}
