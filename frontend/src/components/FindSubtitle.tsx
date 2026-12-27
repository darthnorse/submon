import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import {
  ApiProblem,
  api,
  type Download,
  downloadsQuery,
  forgetCoverage,
  noteDownload,
  ok,
  type Provider,
  providerQuery,
  type Root,
  rootsQuery,
  type Search,
  useAction,
  type VideoFile,
} from "../api";
import { Button } from "./Button";
import { DownloadState } from "./DownloadState";
import { isActive, lastOf, missingIn, paceOf } from "./downloads";
import { Failure } from "./Failure";
import { Found } from "./Found";
import type { Names } from "./LanguageTag";
import { repairOf, whyNotSaved } from "./reasons";

export type SubtitleFinder = ReturnType<typeof useSubtitleFinder>;

const NONE: Download[] = [];

/** The search for what a video lacks, and its downloads. `onChanged` is called when a subtitle was saved or
 * removed. */
export function useSubtitleFinder(file: VideoFile, onChanged: () => void) {
  const lacks = missingIn(file).length > 0;
  const provider = useQuery({ ...providerQuery, enabled: lacks });
  const roots = useQuery({ ...rootsQuery, enabled: lacks });
  const { data } = useQuery({
    ...downloadsQuery(file.id),
    refetchInterval: ({ state }) => paceOf(state.data),
  });
  const [opened, setOpened] = useState<{ language: string; found?: Search } | null>(null);
  const [own, setOwn] = useState<number | null>(null);
  const [taken, setTaken] = useState<string | null>(null);

  const searching = useAction(async (language: string) => {
    getting.forgive();
    setOpened({ language });
    const params = { path: { id: file.id } };
    const found = await ok(api.POST("/api/v1/files/{id}/searches", { params, body: { language } }));
    setOpened({ language, found });
  });
  const getting = useAction(async (search_id: string, result_id: string) => {
    setTaken(result_id);
    try {
      const download = await ok(api.POST("/api/v1/downloads", { body: { search_id, result_id } }));
      setOwn(download.id);
      await noteDownload(download);
    } finally {
      setTaken(null);
    }
  });

  const latest = useRef(onChanged);
  useEffect(() => {
    latest.current = onChanged;
  });
  const before = useRef<ReadonlyMap<number, Download["state"]> | null>(null);
  useEffect(() => {
    if (!data) return;
    const known = before.current;
    before.current = new Map(data.map(({ id, state }) => [id, state]));
    const changed = known ? data.filter(({ id, state }) => known.get(id) !== state) : [];
    if (changed.some(({ state }) => state === "saved")) setOpened(null);
    if (changed.some(({ state }) => state === "saved" || state === "undone")) {
      forgetCoverage();
      latest.current();
    }
  }, [data]);

  const root = roots.data?.find(({ id }) => id === file.root_id);
  return {
    last: lastOf(data ?? NONE, file),
    /** What was asked cannot be told, and the API refuses if it has to. */
    isKnown: !provider.isPending && !roots.isPending,
    lacks,
    obstacle: obstacleTo(provider.data, root),
    ...{ opened, own, taken, searching, getting },
    close: () => {
      setOpened(null);
      searching.forgive();
      getting.forgive();
    },
    touch: setOwn,
  };
}

interface Obstacle {
  text: string;
  to: string;
  link: string;
}

/** Why nothing can be searched for, with the setting that changes it. */
function obstacleTo(provider: Provider | undefined, root: Root | undefined): Obstacle | null {
  const to = "/settings/providers";
  if (provider?.problem === "no_app_key")
    return { text: "SubMon cannot search for subtitles yet.", to, link: "What it needs" };
  if (provider?.user_name === null)
    return { text: "SubMon can search OpenSubtitles.com for what is missing.", to, link: "Add your account" };
  if (provider?.problem) return { text: whyNotSaved(provider.problem, null), to, link: "Subtitle providers" };
  if (root && !root.may_write)
    return {
      text: "SubMon may not save subtitles in this library folder yet.",
      to: "/settings/libraries",
      link: "Allow it",
    };
  return null;
}

/** Once for a video, however many languages it lacks. */
export function SearchObstacle({ finder: { lacks, isKnown, obstacle } }: { finder: SubtitleFinder }) {
  if (!lacks || !isKnown || !obstacle) return null;
  return (
    <p className="obstacle">
      {obstacle.text} <Link to={obstacle.to}>{obstacle.link}</Link>
    </p>
  );
}

interface Props {
  finder: SubtitleFinder;
  /** Without its region. */
  language: string;
  names: Names;
}

/** For a language that is missing. It also closes what was found. */
export function SearchButton({ finder, language, names }: Props) {
  const { isKnown, obstacle, last, opened, searching } = finder;
  const download = last.get(language);
  if (!isKnown || obstacle || (download && isActive(download))) return null;
  const isIts = opened?.language === language;
  const isOpen = isIts && !searching.busy && opened.found !== undefined;
  return (
    <Button
      busy={isIts && searching.busy}
      held={searching.busy}
      waiting="Searching…"
      onClick={isOpen ? finder.close : () => searching.start(language)}
    >
      {isOpen ? "Close" : "Search"}{" "}
      <span className="hidden">
        {isOpen ? "what was found for " : "for "}
        {names.of(language)}
      </span>
    </Button>
  );
}

/** The languages with something to tell below them. */
export const newsOf = ({ last, opened }: SubtitleFinder): string[] => [
  ...new Set([...last.keys(), ...(opened ? [opened.language] : [])]),
];

/** What was found for a language, and what became of the one that was taken. */
export function FindSubtitle({ finder, language, names }: Props) {
  const { last, opened, own, taken, searching, getting, touch } = finder;
  const download = last.get(language);
  const isOpen = opened?.language === language && !(download && isActive(download));
  const again = () => searching.start(language);
  return (
    <>
      {download && (
        <DownloadState
          key={download.id}
          download={download}
          names={names}
          isOwn={own === download.id}
          onTouched={() => touch(download.id)}
        />
      )}
      {isOpen && searching.problem && <Refusal problem={searching.problem} />}
      {isOpen && getting.problem && (
        <Refusal
          problem={getting.problem}
          {...(getting.problem.code === "search_again" && { onRetry: again })}
        />
      )}
      {isOpen && opened.found && (
        <Found
          key={opened.found.id}
          search={opened.found}
          language={language}
          name={names.of(language)}
          taken={taken}
          onGet={(id) => opened.found && getting.start(opened.found.id, id)}
        />
      )}
    </>
  );
}

function Refusal({ problem, onRetry }: { problem: ApiProblem; onRetry?: () => void }) {
  const { code, message, retryAt } = problem;
  const repair = repairOf(code);
  return (
    <>
      <Failure
        problem={new ApiProblem(code, whyNotSaved(code, retryAt, message))}
        {...(onRetry && { onRetry })}
      />
      {repair && (
        <p>
          <Link to={repair[0]}>{repair[1]}</Link>
        </p>
      )}
    </>
  );
}
