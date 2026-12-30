import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useRef, useState } from "react";
import { api, ok, type Profile, profilesQuery, queryClient, type Title, titleQuery, useAction } from "../api";
import { Failure } from "./Failure";
import { GetMissing } from "./GetMissing";
import { Heading } from "./Heading";
import { NameList } from "./Inspector";
import type { Names } from "./LanguageTag";
import { Mark } from "./Mark";
import { Path } from "./Path";
import { AS_ITS_FOLDER, PROFILE_FROM } from "./reasons";
import { ScanTitle } from "./ScanTitle";
import { count, isolated, plural, runningTime } from "./text";
import { WatchButton } from "./WatchButton";

interface Props {
  title: Title;
  names: Names;
  /** Loads the title anew after a change, until SubMon has worked it out. */
  onAsked: () => Promise<unknown>;
}

/** What a movie or show is, over its pictures. */
export function TitleHeader({ title, names, onAsked }: Props) {
  const { name, year, poster, background, summary, folders, audio, languages, kind } = title;
  const isGone = title.files.length > 0 && title.files.every(({ missing_since }) => missing_since);
  const gaps = (what: "missing" | "unknown") => languages.filter((each) => each.required && each[what] > 0);
  return (
    <header className={background ? "title-head pictured" : "title-head"}>
      {background && <img className="background" src={background} alt="" />}
      <div className="over">
        {poster && <img className="poster" src={poster} alt="" width="180" height="270" />}
        <div className="named">
          <Heading title={year ? `${name} (${year})` : name}>{isolated(name)}</Heading>
          <p>{isGone ? year : lengthOf(title)}</p>
        </div>
        <div className="about">
          {isGone && <p>{title.files.length === 1 ? "Its file is gone." : "All its files are gone."}</p>}
          {summary && <p className="summary">{summary}</p>}
          <dl className="facts">
            {kind === "series" &&
              (["missing", "unknown"] as const).map(
                (what) =>
                  gaps(what).length > 0 && (
                    <div key={what}>
                      <dt>
                        <Mark status={what} />
                      </dt>
                      <dd>
                        <Listed>
                          {gaps(what).map((each) => (
                            <bdi key={each.language}>{`${count(each[what])} ${names.of(each.language)}`}</bdi>
                          ))}
                        </Listed>
                      </dd>
                    </div>
                  ),
              )}
            {audio.length > 0 && (
              <div>
                <dt>Audio</dt>
                <dd>
                  <NameList codes={audio} names={names} />
                </dd>
              </div>
            )}
            {kind === "series" && folders.length > 0 && (
              <div>
                <dt>{folders.length === 1 ? "Folder" : "Folders"}</dt>
                <dd>
                  {folders.map((folder) => (
                    <span className="block" key={folder}>
                      <Path>{folder}</Path>
                    </span>
                  ))}
                </dd>
              </div>
            )}
            {!isGone && <PickedProfile title={title} names={names} onAsked={onAsked} />}
            <Ids title={title} />
          </dl>
          <div className="title-actions">
            {kind === "movie" && (
              <WatchButton subject={{ kind, titleId: title.id, name }} title={title} names={names} />
            )}
            {!isGone && languages.some(({ missing }) => missing > 0) && (
              <GetMissing titles={[title.id]} of={isolated(name)} />
            )}
            <ScanTitle key={title.id} id={title.id} of={isolated(name)} onEnded={onAsked} />
          </div>
        </div>
      </div>
    </header>
  );
}

function Listed({ children }: { children: ReactNode[] }) {
  return children.map((child, place) => [place > 0 && ", ", child]);
}

function lengthOf({ kind, year, duration, videos, seasons, unnumbered }: Title) {
  const facts = [year];
  const said: string[] = [];
  if (kind === "movie") {
    if (duration) said.push(runningTime(duration));
  } else {
    const numbered = seasons.filter(({ season }) => season > 0).length;
    const hasSpecials = numbered < seasons.length;
    const named = [numbered > 0 && plural(numbered, "season"), hasSpecials && "specials"].filter(Boolean);
    if (named.length > 0) said.push(named.join(" and "));
    const others = unnumbered.length;
    const episodes = videos - others;
    if (others === 0) said.push(plural(episodes, "episode"));
    else if (episodes === 0) said.push(plural(others, "video"));
    else said.push(`${plural(episodes, "episode")} and ${plural(others, "other video")}`);
  }
  return [...facts, ...said].filter(Boolean).join(", ");
}

const SITES = [
  {
    site: "IMDb",
    key: "imdb_id",
    form: /^tt\d+$/,
    link: (id: string) => `https://www.imdb.com/title/${id}/`,
  },
  {
    site: "TMDB",
    key: "tmdb_id",
    form: /^\d+$/,
    link: (id: string, kind: Title["kind"]) =>
      `https://www.themoviedb.org/${kind === "movie" ? "movie" : "tv"}/${id}`,
  },
  {
    site: "TVDB",
    key: "tvdb_id",
    form: /^\d+$/,
    link: (id: string, kind: Title["kind"]) => `https://www.thetvdb.com/dereferrer/${kind}/${id}`,
  },
] as const;

function Ids({ title }: { title: Title }) {
  const known = SITES.filter(({ key }) => title[key]);
  if (known.length === 0) return null;
  return (
    <div>
      <dt>Known as</dt>
      <dd className="ids">
        {known.map(({ site, key, form, link }) => {
          const id = title[key] ?? "";
          return form.test(id) ? (
            <a key={site} href={link(id, title.kind)} target="_blank" rel="noopener noreferrer">
              {site} {id}
              <span className="hidden"> (new tab)</span>
            </a>
          ) : (
            <span key={site}>
              {site} <bdi>{id}</bdi>
            </span>
          );
        })}
      </dd>
    </div>
  );
}

const DIFFERS = "differs";

function PickedProfile({ title, names, onAsked }: Props) {
  const { id, pick: stored, files } = title;
  const { data: profiles } = useQuery(profilesQuery);
  const [chosen, setChosen] = useState<string | null>(null);
  /** Chosen while the one before is still being saved. */
  const next = useRef<string | null>(null);
  const picking = useAction(async () => {
    try {
      while (next.current !== null) {
        const value = next.current;
        next.current = null;
        const body = { profile_id: value ? Number(value) : null };
        try {
          const now = await ok(api.PATCH("/api/v1/titles/{id}", { params: { path: { id } }, body }));
          queryClient.setQueryData(titleQuery(id).queryKey, (before) => before && { ...before, pick: now });
          if (next.current === null) await onAsked();
        } catch (error) {
          if (next.current === null) throw error;
        }
      }
    } finally {
      setChosen(null);
    }
  });
  function pick(value: string) {
    next.current = value;
    setChosen(value);
    picking.start();
  }
  if (!profiles) return null;
  const picked = stored.differs ? DIFFERS : `${stored.profile_id ?? ""}`;
  const options = [
    ...(stored.differs ? [[DIFFERS, "Not the same for all files"] as const] : []),
    ["", AS_ITS_FOLDER] as const,
    ...profiles.map((profile) => [`${profile.id}`, profile.name] as const),
  ];
  const sources = [...new Set(files.map(({ profile_source }) => profile_source))];
  const source = sources.length === 1 && sources[0] ? PROFILE_FROM[sources[0]] : null;

  return (
    <div>
      <dt>Profile</dt>
      <dd>
        {(profiles.length > 1 || picked) && (
          <select
            aria-label="Profile"
            value={chosen ?? picked}
            onChange={({ target }) => target.value !== DIFFERS && pick(target.value)}
          >
            {options.map(([value, text]) => (
              <option key={value} value={value}>
                {text}
              </option>
            ))}
          </select>
        )}
        {picking.problem && <Failure problem={picking.problem} />}
        {title.profiles.map((profile) => (
          <span className="block" key={profile.id}>
            <bdi>{profile.name}</bdi>
            {title.profiles.length === 1 && source && `, ${source}`}
            {languagesOf(profile.id, profiles, names)}
          </span>
        ))}
        {title.profiles.length === 0 && <span className="block">Not worked out yet</span>}
      </dd>
    </div>
  );
}

function languagesOf(id: number, profiles: Profile[], names: Names) {
  const rules = profiles.find((profile) => profile.id === id)?.rules ?? [];
  return rules.length > 0 && `, with ${rules.map(({ language }) => names.of(language)).join(", ")}`;
}
