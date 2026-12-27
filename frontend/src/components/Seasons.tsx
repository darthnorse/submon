import { useQuery } from "@tanstack/react-query";
import { memo, type ReactNode, useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router";
import { type Episode, type Profile, profilesQuery, type Season, type Title, type VideoFile } from "../api";
import { NameList } from "./Inspector";
import { useLanes } from "./Lanes";
import { type LanguageState, LanguageTags, type Names } from "./LanguageTag";
import { Legend } from "./Legend";
import { Mark, STATUSES } from "./Mark";
import { useIsNarrow } from "./narrow";
import { fileProblems, forSome, isAway, whyNoLanguagesOf, whyNot } from "./reasons";
import { count, parted, plural } from "./text";
import { VideoDetails } from "./VideoDetails";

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
function groupsOf({ seasons, unnumbered }: Title): Group[] {
  const numbered = seasons.filter(({ season }) => season > 0).reverse();
  const specials = seasons.filter(({ season }) => season === 0);
  const groups: Group[] = [...numbered, ...specials].map(({ season, episodes, languages }) => ({
    key: `${season}`,
    name: season === 0 ? "Specials" : `Season ${season}`,
    episodes,
    languages,
  }));
  if (unnumbered.length > 0)
    groups.push({ key: "other", name: "Other videos", episodes: unnumbered, languages: counted(unnumbered) });
  return groups;
}

/** The API adds up the seasons only. */
function counted(episodes: Episode[]): Group["languages"] {
  const found = new Map<string, Group["languages"][number]>();
  for (const { languages } of episodes)
    for (const { language, required, status } of languages) {
      const key = `${language} ${required}`;
      const none = { embedded: 0, external: 0, missing: 0, unknown: 0, not_needed: 0, percent: null };
      const counts = found.get(key) ?? { ...none, language, required, status: null };
      counts[status === "both" ? "embedded" : status] += 1;
      found.set(key, counts);
    }
  return [...found.values()];
}

const keyOf = ({ id, file_ids }: Episode) => (id === null ? `v${file_ids[0]}` : `${id}`);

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

/** How many rows of each open season are drawn. */
function useDrawn(groups: Group[], opened: ReadonlySet<string>) {
  const start = (keys: ReadonlySet<string>, before: Record<string, number> = {}) => {
    const now = { ...before };
    let left = FIRST;
    for (const { key, episodes } of groups) {
      if (!keys.has(key)) continue;
      now[key] = Math.min(episodes.length, left);
      left -= now[key];
    }
    return now;
  };
  const [drawn, setDrawn] = useState(() => start(opened));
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

const NO_PROFILES: Profile[] = [];

/** All episodes of a show, by season. */
export function Seasons({ title, names, onAsked }: Props) {
  const { data: profiles = NO_PROFILES } = useQuery(profilesQuery);
  const isNarrow = useIsNarrow();
  const groups = groupsOf(title);
  const { seasons, episodes, write } = useOpened(groups);
  const { drawn, isComplete, begin } = useDrawn(groups, seasons);
  const files = useFilesById(title.files);
  const columns = isNarrow ? 2 : 4;

  function onToggle(target: Element) {
    if (target.closest("a, .details")) return;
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
      {/* biome-ignore lint/a11y/useKeyWithClickEvents: Each row has a button, whose clicks arrive here too. */}
      <table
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
          </tr>
        </thead>
        {groups.map((group) => {
          const isOpen = seasons.has(group.key);
          const shown = isOpen ? group.episodes.slice(0, drawn[group.key] ?? 0) : [];
          const left = isOpen ? group.episodes.length - shown.length : 0;
          return (
            <tbody key={group.key}>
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
                </th>
              </tr>
              {shown.map((episode) => {
                const key = keyOf(episode);
                const isShown = episodes.has(key);
                return [
                  <EpisodeRow
                    key={key}
                    id={key}
                    episode={episode}
                    files={files}
                    profiles={profiles}
                    names={names}
                    isOpen={isShown}
                    isNarrow={isNarrow}
                  />,
                  isShown && (
                    <tr className="details" key={`${key} details`}>
                      <td colSpan={columns}>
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
                <tr>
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
  const videos = episodes.map((episode) => filesOf(episode, files));
  const reasons = videos.map((its, place) =>
    its.every(isAway) || episodes[place]?.languages.length === 0 ? whyNoLanguagesOf(its, profiles) : null,
  );
  const unread = videos.filter(
    (its, place) => reasons[place] === null && its.some((file) => !isAway(file) && file.state === "pending"),
  ).length;
  const told: [key: string, ReactNode][] = (["missing", "unknown"] as const).flatMap((what) => {
    const gaps = languages.filter((each) => each.required && each[what] > 0);
    if (gaps.length === 0) return [];
    const list = gaps.map((each, place) => [
      place > 0 && ", ",
      <bdi key={each.language}>{`${count(each[what])} ${names.of(each.language)}`}</bdi>,
    ]);
    return [[what, [<Mark key="mark" status={what} />, " ", ...list]] as [string, ReactNode]];
  });
  if (unread > 0) told.push(["unread", `${count(unread)} not read yet`]);
  for (const reason of new Set(reasons)) {
    if (reason === null) continue;
    const number = reasons.filter((each) => each === reason).length;
    const text = number === episodes.length ? reason : forSome(reason, count(number));
    if (text) told.push([reason, text]);
  }
  if (told.length === 0) return "Complete";
  return told.map(([key, text]) => <span key={key}>{text}</span>);
}

interface RowProps {
  id: string;
  episode: Episode;
  files: Files;
  profiles: readonly Profile[];
  names: Names;
  isOpen: boolean;
  isNarrow: boolean;
}

const EpisodeRow = memo(function EpisodeRow(props: RowProps) {
  const { id, episode, files, profiles, names, isOpen, isNarrow } = props;
  const { number, audio, other_languages } = episode;
  const its = filesOf(episode, files);
  const isKnown = episode.id !== null;
  const name = isKnown ? episode.name : parted(its[0]?.path ?? "")[1];
  const problems = fileProblems(its);
  const isKept = its.some((file) => !isAway(file));
  const languages = isKept ? episode.languages.map((state) => withReason(state, its)) : [];
  const tags = (
    <LanguageTags
      languages={languages}
      names={names}
      others={isKept ? other_languages : []}
      empty={whyNoLanguagesOf(its, profiles)}
      focusable
    />
  );
  return (
    <tr className="episode" data-key={id}>
      <th scope="row">
        <button
          type="button"
          aria-expanded={isOpen}
          aria-label={isKnown ? `Episode ${number ?? "without a number"}` : name || "Video"}
        >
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
    </tr>
  );
});

/** With why it is not there, from the first file that says so. */
function withReason(state: Episode["languages"][number], files: VideoFile[]): LanguageState {
  const { language, required, status } = state;
  for (const file of files) {
    const its = file.languages.find(
      (each) => each.language === language && each.required === required && each.status === status,
    );
    const why = its && whyNot(its, file);
    if (why) return { ...state, why, isUnread: its.reason === "not_read" && file.state === "pending" };
  }
  return state;
}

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
