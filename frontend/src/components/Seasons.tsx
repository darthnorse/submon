import { useQuery } from "@tanstack/react-query";
import {
  type KeyboardEvent,
  memo,
  type ReactNode,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { useLocation, useSearchParams } from "react-router";
import {
  type Batch,
  type Episode,
  type Profile,
  profilesQuery,
  type Season,
  type Title,
  type VideoFile,
} from "../api";
import { Begun, MissingQuestion } from "./GetMissing";
import { NameList } from "./Inspector";
import { useLanes } from "./Lanes";
import { LanguageTags, type Names, tagged } from "./LanguageTag";
import { Legend } from "./Legend";
import { Mark, STATUSES } from "./Mark";
import { useIsNarrow } from "./narrow";
import { seasonName, videoKey } from "./PlaceName";
import { keepPlace, onScrolling, placeBefore, visitOf } from "./place";
import { MenuButton } from "./RowMenu";
import { fileProblems, isAway, seasonGaps, whyNoLanguagesOf, withReason } from "./reasons";
import type { RowSubject } from "./rowActions";
import { count, isolated, parted, plural } from "./text";
import { VideoDetails } from "./VideoDetails";
import { WatchButton } from "./WatchButton";

interface Props {
  title: Title;
  names: Names;
  onAsked: () => Promise<unknown>;
}

interface Group {
  /** In the address: the number of the season, or `other`. */
  key: string;
  name: string;
  episodes: Episode[];
  languages: Season["languages"];
}

/** The newest season first, then the specials, then the videos that are no known episode. */
function groupsOf({ seasons, unnumbered, unnumbered_languages }: Title): Group[] {
  const numbered = seasons.filter(({ season }) => season > 0).reverse();
  const specials = seasons.filter(({ season }) => season === 0);
  const groups: Group[] = [...numbered, ...specials].map(({ season, episodes, languages }) => ({
    key: `${season}`,
    name: seasonName(season),
    episodes,
    languages,
  }));
  if (unnumbered.length > 0)
    groups.push({
      key: "other",
      name: seasonName(null),
      episodes: unnumbered,
      languages: unnumbered_languages,
    });
  return groups;
}

const keyOf = ({ id, file_ids }: Episode) => (id === null ? videoKey(file_ids[0]) : `${id}`);

/** What is open is in the address: it survives a reload and the way back also where nothing may be stored. */
const NONE = "none";
function useOpened(groups: Group[]) {
  const [params, setParams] = useSearchParams();
  /** A second click can come before the page is drawn for the first. */
  const latest = useRef(params);
  useEffect(() => {
    latest.current = params;
  }, [params]);
  const read = (from: URLSearchParams) => ({
    seasons: new Set(from.get("open")?.split(",") ?? groups.slice(0, 1).map(({ key }) => key)),
    episodes: new Set(from.get("episodes")?.split(",") ?? []),
  });
  function write(change: (opened: ReturnType<typeof read>) => void) {
    const opened = read(latest.current);
    change(opened);
    const next = new URLSearchParams(latest.current);
    const open = groups.map(({ key }) => key).filter((key) => opened.seasons.has(key));
    next.set("open", open.join() || NONE);
    if (opened.episodes.size > 0) next.set("episodes", [...opened.episodes].join());
    else next.delete("episodes");
    latest.current = next;
    setParams(next, { replace: true });
  }
  return { ...read(params), write };
}

function toggle(keys: Set<string>, key: string) {
  if (!keys.delete(key)) keys.add(key);
}

/** So many rows are drawn at once, more than any screen shows. The rest follows while the page can be used. */
const FIRST = 40;
const STEP = 60;

/** How many rows of each open season are drawn, at first at least as far as the row `to`. */
function useDrawn(groups: Group[], opened: ReadonlySet<string>, to: string | undefined) {
  const start = (keys: ReadonlySet<string>, before: Record<string, number>, to?: string) => {
    const now = { ...before };
    let left = FIRST;
    for (const { key, episodes } of groups) {
      if (!keys.has(key)) continue;
      const place = to === undefined ? -1 : episodes.findIndex((episode) => keyOf(episode) === to);
      now[key] = Math.min(episodes.length, Math.max(left, place + 1 + (place < 0 ? 0 : FIRST)));
      left = Math.max(0, left - now[key]);
    }
    return now;
  };
  const [drawn, setDrawn] = useState(() => start(opened, {}, to));
  const next = groups.find(
    ({ key, episodes }) => opened.has(key) && (drawn[key] ?? 0) < episodes.length,
  )?.key;
  const already = next === undefined ? 0 : (drawn[next] ?? 0);
  useEffect(() => {
    if (next === undefined) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    // After the browser has shown what is there.
    const frame = requestAnimationFrame(() => {
      timer = setTimeout(() => setDrawn((now) => ({ ...now, [next]: already + STEP })));
    });
    return () => {
      cancelAnimationFrame(frame);
      clearTimeout(timer);
    };
  }, [next, already]);
  return {
    drawn,
    isComplete: next === undefined,
    begin: (keys: ReadonlySet<string>) => setDrawn((now) => start(keys, now)),
  };
}

/** Rows above this one that are still to be drawn, whose place is only guessed. */
const hasGapAbove = (row: HTMLElement) =>
  [...(row.closest("table")?.querySelectorAll("tr.gap") ?? [])].some(
    (gap) => gap.compareDocumentPosition(row) & Node.DOCUMENT_POSITION_FOLLOWING,
  );

/** Where to begin on the page: where it was before a reload, or at the episode of a link. */
function useBeginning(isReady: boolean) {
  const location = useLocation();
  const { hash } = location;
  const visit = useRef("");
  useEffect(() => {
    visit.current = visitOf(location);
  }, [location]);
  const table = useRef<HTMLTableElement>(null);
  const [before] = useState(() => placeBefore(visitOf(location)));
  const linked = hash.slice(1) || undefined;
  const to = useRef(before?.key ?? linked);
  const top = useRef<number | null>(null);
  const rowOf = (key: string) =>
    table.current?.querySelector<HTMLElement>(`tr.episode[data-key="${CSS.escape(key)}"]`);

  // Not before the header has its last height, as not every browser makes up for what grows above.
  useEffect(() => {
    if (!isReady || to.current === undefined) return;
    const row = rowOf(to.current);
    const keepAt = (wanted: number) => row && scrollBy(0, row.getBoundingClientRect().top - wanted);
    if (top.current !== null) {
      keepAt(top.current);
    } else if (before) {
      keepPlace(visit.current, undefined);
      top.current = before.top;
      if (before.top !== null) keepAt(before.top);
    } else if (row) {
      row.scrollIntoView({ block: "start" });
      row.querySelector("button")?.focus({ preventScroll: true });
      top.current = row.getBoundingClientRect().top;
    }
    if (!row || top.current === null || !hasGapAbove(row)) to.current = undefined;
  });
  useEffect(() => {
    const leaveIt = () => {
      if (top.current !== null) to.current = undefined;
    };
    return onScrolling(leaveIt);
  }, []);
  // The browser gives up its own place before the episodes are there.
  useEffect(() => {
    const keep = () => {
      for (const row of table.current?.querySelectorAll<HTMLElement>("tr.episode") ?? []) {
        const { top, bottom } = row.getBoundingClientRect();
        if (bottom <= 0) continue;
        keepPlace(visit.current, { key: row.dataset.key ?? "", top: scrollY > 0 ? top : null });
        return;
      }
    };
    addEventListener("pagehide", keep);
    return () => removeEventListener("pagehide", keep);
  }, []);
  return { table, to: before?.key ?? linked };
}

/** What can have the focus in the row of an episode: its button, its tags, and then that of its menu. */
const itemsOf = (row: Element) => [...row.querySelectorAll<HTMLElement>("button, .tag")];

interface Stop {
  row: string;
  /** Where the row was, for when it is gone. */
  place: number;
  item: number;
}

/** The episodes of a season are one stop of the tab key. */
function useStops() {
  const [stops, setStops] = useState<Record<string, Stop>>({});
  /** The season with the focus on an episode. */
  const focused = useRef<HTMLTableSectionElement | null>(null);

  // What has the focus can go when the page is loaded again. What is now the stop gets it.
  useLayoutEffect(() => {
    if (!focused.current || document.activeElement !== document.body) return;
    const season = focused.current;
    const stop = season.querySelector<HTMLElement>('tr.episode [tabindex="0"]');
    (stop ?? season.querySelector("button"))?.focus();
  });

  function onKeyDown(event: KeyboardEvent<HTMLElement>) {
    const { target, key, currentTarget } = event;
    const row = target instanceof Element && target.closest("tr.episode");
    if (!row || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
    const items = itemsOf(row);
    const item = items.indexOf(target as HTMLElement);
    const inRow = { ArrowLeft: items[item - 1], ArrowRight: items[item + 1] };
    if (key in inRow) {
      event.preventDefault();
      return inRow[key as keyof typeof inRow]?.focus();
    }
    const rows = [...currentTarget.querySelectorAll("tr.episode")];
    const place = rows.indexOf(row);
    const to = { ArrowDown: rows[place + 1], ArrowUp: rows[place - 1], Home: rows[0], End: rows.at(-1) };
    if (!(key in to)) return;
    event.preventDefault();
    const next = to[key as keyof typeof to];
    const its = next ? itemsOf(next) : [];
    // From one menu to the next, however many tags are before it.
    const at = item === items.length - 1 ? its.length : Math.min(item + 1, its.length - 1);
    its[at - 1]?.focus();
  }

  return {
    /** Which item of which of these rows is the stop. */
    stopOf(season: string, rows: readonly Episode[]) {
      const stop = stops[season] ?? { row: "", place: 0, item: 0 };
      const found = rows.findIndex((episode) => keyOf(episode) === stop.row);
      return { place: found < 0 ? Math.min(stop.place, rows.length - 1) : found, item: stop.item };
    },
    handlers: (season: string) => ({
      onKeyDown,
      onFocus({ target, currentTarget }: { target: Element; currentTarget: HTMLTableSectionElement }) {
        const row = target.closest<HTMLElement>("tr.episode");
        focused.current = row ? currentTarget : null;
        if (!row) return;
        const place = [...currentTarget.querySelectorAll("tr.episode")].indexOf(row);
        const stop = { row: row.dataset.key ?? "", place, item: itemsOf(row).indexOf(target as HTMLElement) };
        setStops((now) => ({ ...now, [season]: stop }));
      },
      onBlur({ currentTarget }: { currentTarget: Element }) {
        // Another window can take the focus, and gives it back.
        if (!currentTarget.contains(document.activeElement)) focused.current = null;
      },
    }),
  };
}

const NO_PROFILES: Profile[] = [];

/** All episodes of a show, by season. */
export function Seasons({ title, names, onAsked }: Props) {
  const { data: profiles = NO_PROFILES, isPending: awaitsProfiles } = useQuery(profilesQuery);
  const isNarrow = useIsNarrow();
  const groups = groupsOf(title);
  const { seasons, episodes, write } = useOpened(groups);
  const { table, to } = useBeginning(!awaitsProfiles);
  const { drawn, isComplete, begin } = useDrawn(groups, seasons, to);
  const { stopOf, handlers } = useStops();
  const files = useFilesById(title.files);
  const columns = isNarrow ? 3 : 5;
  const [asked, setAsked] = useState<Group | null>(null);
  const [begun, setBegun] = useState<Batch | null>(null);

  function onToggle(target: Element) {
    if (target.closest("a, .details, .get, .more")) return;
    const row = target.closest<HTMLElement>("tr[data-key]");
    const key = row?.dataset.key;
    if (!key) return;
    if (row.classList.contains("episode")) return write((opened) => toggle(opened.episodes, key));
    if (!seasons.has(key)) begin(new Set([key]));
    write((opened) => toggle(opened.seasons, key));
  }

  return (
    <section className="seasons" aria-label="Episodes">
      <div className="above">
        <Legend statuses={STATUSES.filter((status) => status !== "not_needed")} />
        {groups.length > 1 && (
          <div className="buttons">
            <button
              type="button"
              onClick={() => {
                begin(new Set(groups.map(({ key }) => key).filter((key) => !seasons.has(key))));
                write((opened) => {
                  for (const { key } of groups) opened.seasons.add(key);
                });
              }}
            >
              Open all
            </button>
            <button
              type="button"
              onClick={() =>
                write((opened) => {
                  opened.seasons.clear();
                  opened.episodes.clear();
                })
              }
            >
              Close all
            </button>
          </div>
        )}
      </div>
      <p className="notice" role="status">
        {begun && <Begun batch={begun} />}
      </p>
      {asked && (
        <MissingQuestion
          titles={[title.id]}
          season={Number(asked.key)}
          of={`${isolated(title.name)}, ${asked.name.toLowerCase()}`}
          onClose={() => setAsked(null)}
          onBegun={(batch) => {
            setAsked(null);
            setBegun(batch);
          }}
        />
      )}
      {/* biome-ignore lint/a11y/useKeyWithClickEvents: Each row has a button, whose clicks arrive here too. */}
      <table
        ref={table}
        aria-label="Episodes"
        aria-busy={!isComplete}
        onClick={({ target }) => target instanceof Element && onToggle(target)}
      >
        <colgroup>
          <col className="number" />
          <col />
          {!isNarrow && (
            <>
              <col className="audio" />
              <col className="languages-of" />
            </>
          )}
          <col className="more-of" />
        </colgroup>
        <thead className={isNarrow ? "hidden" : undefined}>
          <tr>
            <th scope="col">Episode</th>
            <th scope="col">Name</th>
            {!isNarrow && (
              <>
                <th scope="col">Audio</th>
                <th scope="col">Subtitles</th>
              </>
            )}
            <td />
          </tr>
        </thead>
        {groups.map((group) => {
          const isOpen = seasons.has(group.key);
          const shown = isOpen ? group.episodes.slice(0, drawn[group.key] ?? 0) : [];
          const left = isOpen ? group.episodes.length - shown.length : 0;
          const stop = stopOf(group.key, shown);
          return (
            <tbody key={group.key} {...handlers(group.key)}>
              <tr className="season" data-key={group.key}>
                <th scope="rowgroup" colSpan={columns}>
                  <h2>
                    <button type="button" aria-expanded={isOpen}>
                      {group.name}
                    </button>
                  </h2>
                  <span className="quiet">
                    {plural(group.episodes.length, group.key === "other" ? "video" : "episode")}
                  </span>
                  <span className="lacks">
                    <Lacks group={group} files={files} profiles={profiles} names={names} />
                  </span>
                  {group.key !== "other" && group.languages.some(({ missing }) => missing > 0) && (
                    <button type="button" className="get" onClick={() => setAsked(group)}>
                      Get missing <span className="hidden">subtitles of {group.name}</span>
                    </button>
                  )}
                </th>
              </tr>
              {shown.map((episode, place) => {
                const key = keyOf(episode);
                const isShown = episodes.has(key);
                return [
                  <EpisodeRow
                    key={key}
                    id={key}
                    titleId={title.id}
                    episode={episode}
                    files={files}
                    profiles={profiles}
                    names={names}
                    isOpen={isShown}
                    isNarrow={isNarrow}
                    stop={place === stop.place ? stop.item : null}
                  />,
                  isShown && (
                    <tr className="details" key={`${key} details`}>
                      <td colSpan={columns}>
                        <WatchButton
                          subject={namesOf(title.id, episode, files).subject}
                          title={title}
                          names={names}
                        />
                        {filesOf(episode, files).map((file) => (
                          <EpisodeFile
                            key={file.id}
                            title={title.id}
                            file={file}
                            names={names}
                            isNamed={episode.file_ids.length > 1}
                            onAsked={onAsked}
                          />
                        ))}
                      </td>
                    </tr>
                  ),
                ];
              })}
              {left > 0 && (
                // Keeps the place of what is still to be drawn, so that nothing below it moves far.
                <tr className="gap">
                  <td colSpan={columns} style={{ height: `${left * (isNarrow ? 4.5 : 2.7)}rem` }} />
                </tr>
              )}
            </tbody>
          );
        })}
      </table>
    </section>
  );
}

type Files = ReadonlyMap<number, VideoFile>;

/** The same map for as long as the files are the same, so that no row is drawn again without need. */
function useFilesById(files: VideoFile[]): Files {
  const [held, setHeld] = useState(() => ({ files, byId: new Map(files.map((file) => [file.id, file])) }));
  if (held.files === files) return held.byId;
  const byId = new Map(files.map((file) => [file.id, file]));
  setHeld({ files, byId });
  return byId;
}

const filesOf = ({ file_ids }: Episode, files: Files) =>
  file_ids.map((id) => files.get(id)).filter((file) => file !== undefined);

interface LacksProps {
  group: Group;
  files: Files;
  profiles: readonly Profile[];
  names: Names;
}

/** What a season does not have, or is not known of it. */
function Lacks({ group, files, profiles, names }: LacksProps) {
  const { episodes, languages } = group;
  const told: [key: string, ReactNode][] = (["missing", "unknown"] as const).flatMap((what) => {
    const gaps = languages.filter((each) => each.required && each[what] > 0);
    if (gaps.length === 0) return [];
    const list = gaps.map((each, place) => [
      place > 0 && ", ",
      <bdi key={each.language}>{`${count(each[what])} ${names.of(each.language)}`}</bdi>,
    ]);
    return [[what, [<Mark key="mark" status={what} />, " ", ...list]] as [string, ReactNode]];
  });
  const videos = episodes.map((episode) => filesOf(episode, files));
  for (const gap of seasonGaps(videos, profiles)) told.push([gap, gap]);
  if (told.length === 0) return "Complete";
  return told.map(([key, text]) => <span key={key}>{text}</span>);
}

interface RowProps {
  id: string;
  titleId: number;
  episode: Episode;
  files: Files;
  profiles: readonly Profile[];
  names: Names;
  isOpen: boolean;
  isNarrow: boolean;
  /** The place of its item that the tab key goes to. Null when it goes to another row. */
  stop: number | null;
}

/** What stands in its row, what its button is called, and what is said of it elsewhere. */
function namesOf(titleId: number, episode: Episode, files: Files) {
  const isKnown = episode.id !== null;
  const name = isKnown ? episode.name : parted(filesOf(episode, files)[0]?.path ?? "")[1];
  const spoken = isKnown ? `Episode ${episode.number ?? "without a number"}` : name || "Video";
  const subject: RowSubject = {
    ...{ kind: "episode", titleId, episodeId: episode.id, fileIds: episode.file_ids },
    name: isKnown && name ? `${spoken}: ${name}` : spoken,
  };
  return { name, spoken, subject };
}

const EpisodeRow = memo(function EpisodeRow(props: RowProps) {
  const { id, titleId, episode, files, profiles, names, isOpen, isNarrow, stop } = props;
  const { number, audio, other_languages } = episode;
  const its = filesOf(episode, files);
  const { name, spoken, subject } = namesOf(titleId, episode, files);
  const problems = fileProblems(its, profiles);
  const isKept = its.some((file) => !isAway(file));
  const languages = isKept ? episode.languages.map((state) => withReason(state, its)) : [];
  // The last one when a reload took the one that was the stop.
  const at = stop === null ? -1 : Math.min(stop, tagged(languages).length + 1);
  const tags = (
    <LanguageTags
      languages={languages}
      names={names}
      others={isKept ? other_languages : []}
      empty={whyNoLanguagesOf(its, profiles)}
      tabStop={at - 1}
    />
  );
  return (
    <tr className="episode" data-key={id}>
      <th scope="row">
        <button type="button" tabIndex={at === 0 ? 0 : -1} aria-expanded={isOpen} aria-label={spoken}>
          {number}
        </button>
      </th>
      <td>
        <bdi>{name}</bdi>
        {problems.map((problem) => (
          <span className="need block" key={problem}>
            {problem}
          </span>
        ))}
        {isNarrow && (
          <>
            {tags}
            {audio.length > 0 && (
              <span className="quiet block">
                Audio: <NameList codes={audio} names={names} />
              </span>
            )}
          </>
        )}
      </td>
      {!isNarrow && (
        <>
          <td>
            <NameList codes={audio} names={names} />
          </td>
          <td>{tags}</td>
        </>
      )}
      <td className="more-of">
        <MenuButton subject={subject} tabIndex={at === tagged(languages).length + 1 ? 0 : -1} />
      </td>
    </tr>
  );
});

interface EpisodeFileProps {
  title: number;
  file: VideoFile;
  names: Names;
  isNamed: boolean;
  onAsked: () => Promise<unknown>;
}

function EpisodeFile({ title, file, ...rest }: EpisodeFileProps) {
  const lanes = useLanes(title, [file], file.id);
  return <VideoDetails file={file} lanes={lanes} {...rest} />;
}
