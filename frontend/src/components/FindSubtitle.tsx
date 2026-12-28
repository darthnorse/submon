import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import {
  ApiProblem,
  api,
  askAgain,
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
import { baseOf, lackedBy, paceOf, toldOf } from "./downloads";
import { Failure } from "./Failure";
import { Found } from "./Found";
import type { Names } from "./LanguageTag";
import { Repair } from "./Repair";
import { whyNotSaved } from "./reasons";

export type SubtitleFinder = ReturnType<typeof useSubtitleFinder>;

const NONE: Download[] = [];

interface Taken {
  language: string;
  search: string;
  result: string;
}

/** The search for what a video lacks, and its downloads. `onChanged` is called when a subtitle was saved or
 * removed. */
export function useSubtitleFinder(file: VideoFile, onChanged: () => void) {
  const lacked = lackedBy(file);
  const lacks = lacked.length > 0;
  const provider = useQuery({ ...providerQuery, enabled: lacks });
  const roots = useQuery({ ...rootsQuery, enabled: lacks });
  const { data, error, refetch } = useQuery({
    ...downloadsQuery(file.id),
    refetchInterval: ({ state }) => paceOf(state.data),
  });
  const [opened, setOpened] = useState<{ language: string; found?: Search } | null>(null);
  const [own, setOwn] = useState<number | null>(null);
  const [taken, setTaken] = useState<Taken | null>(null);

  const searching = useAction(async (language: string) => {
    getting.forgive();
    setOpened({ language });
    const params = { path: { id: file.id } };
    const found = await ok(api.POST("/api/v1/files/{id}/searches", { params, body: { language } }));
    setOpened({ language, found });
  });
  const getting = useAction(async (language: string, search: string, result: string) => {
    setTaken({ language, search, result });
    const known = data?.map(({ id }) => id) ?? [];
    try {
      const body = { search_id: search, result_id: result };
      const download = await ok(api.POST("/api/v1/downloads", { body }));
      setOwn(download.id);
      await noteDownload(download);
    } catch (problem) {
      if (problem instanceof ApiProblem && problem.isRefusal) throw problem;
      // It can have begun although no answer came, and another try could use up one more of the allowance.
      const asked = opened?.found?.items.find(({ id }) => id === result);
      const now = await askAgain(downloadsQuery(file.id)).catch(() => []);
      const its = now.find(
        ({ id, language: its, release }) =>
          !known.includes(id) && baseOf(its) === language && release === asked?.release,
      );
      if (!its) throw problem;
      setOwn(its.id);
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
    const saved = changed.filter(({ state }) => state === "saved").map(({ language }) => baseOf(language));
    setOpened((now) => (now && saved.includes(now.language) ? null : now));
    if (changed.some(({ state }) => state === "saved" || state === "undone")) {
      forgetCoverage();
      latest.current();
    }
  }, [data]);

  const root = roots.data?.find(({ id }) => id === file.root_id);
  return {
    told: toldOf(data ?? NONE, lacked),
    /** What of the account and the folder cannot be read is not told, as the API refuses if it has to. */
    isKnown: data !== undefined && !provider.isPending && !roots.isPending,
    /** Why it is not known which downloads there are. Until it is, none is begun. */
    unread: error && { problem: error, retry: () => refetch() },
    lacked,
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

/** What of the account keeps SubMon from searching, with the setting that changes it. */
export function accountObstacle(provider: Provider | undefined): Obstacle | null {
  const to = "/settings/providers";
  if (provider?.problem === "no_app_key")
    return { text: "SubMon cannot search for subtitles yet.", to, link: "What it needs" };
  if (provider?.user_name === null)
    return { text: "SubMon can search OpenSubtitles.com for what is missing.", to, link: "Add your account" };
  if (provider?.problem) return { text: whyNotSaved(provider.problem, null), to, link: "Subtitle providers" };
  return null;
}

/** Why nothing can be searched for. */
function obstacleTo(provider: Provider | undefined, root: Root | undefined): Obstacle | null {
  const ofAccount = accountObstacle(provider);
  if (ofAccount) return ofAccount;
  if (root && !root.may_write)
    return {
      text: "SubMon may not save subtitles in this library folder yet.",
      to: "/settings/libraries",
      link: "Allow it",
    };
  return null;
}

/** Once for a video, however many languages it lacks. */
export function SearchObstacle({ finder: { lacked, isKnown, obstacle } }: { finder: SubtitleFinder }) {
  if (lacked.length === 0 || !isKnown || !obstacle) return null;
  return (
    <p className="obstacle">
      {obstacle.text} <Link to={obstacle.to}>{obstacle.link}</Link>
    </p>
  );
}

/** Once for a video, too. */
export function DownloadsUnread({ finder: { unread } }: { finder: SubtitleFinder }) {
  if (!unread) return null;
  const text = `SubMon could not tell which subtitles were downloaded for this video. ${unread.problem.message}`;
  return <Failure problem={new Error(text)} onRetry={unread.retry} />;
}

interface Props {
  finder: SubtitleFinder;
  /** Without its region. */
  language: string;
  names: Names;
}

/** For a language that is lacked. It also closes what was found. */
export function SearchButton({ finder, language, names }: Props) {
  const { isKnown, unread, obstacle, lacked, opened, searching } = finder;
  if (!lacked.includes(language) || !isKnown || unread || obstacle || isUnderWay(finder, language))
    return null;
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

const isUnderWay = ({ told }: SubtitleFinder, language: string) =>
  told.get(language)?.some(({ is_active }) => is_active) ?? false;

/** The languages with something to tell below them. */
export const newsOf = ({ told, opened, taken, getting }: SubtitleFinder): string[] => [
  ...new Set([
    ...told.keys(),
    ...(opened ? [opened.language] : []),
    ...(taken && getting.problem ? [taken.language] : []),
  ]),
];

/** What was found for a language, and what became of the one that was taken. */
export function FindSubtitle({ finder, language, names }: Props) {
  const { told, unread, opened, own, taken, searching, getting, touch } = finder;
  const isOpen = opened?.language === language && !isUnderWay(finder, language);
  const again = () => searching.start(language);
  return (
    <>
      {told.get(language)?.map((download) => (
        <DownloadState
          key={download.id}
          download={download}
          names={names}
          isOwn={own === download.id}
          onTouched={() => touch(download.id)}
        />
      ))}
      {isOpen && searching.problem && <Refusal problem={searching.problem} />}
      {getting.problem && taken?.language === language && (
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
          taken={getting.busy && taken?.search === opened.found.id ? taken.result : null}
          held={getting.busy || unread !== null}
          onGet={(id) => opened.found && getting.start(language, opened.found.id, id)}
        />
      )}
    </>
  );
}

function Refusal({ problem, onRetry }: { problem: ApiProblem; onRetry?: () => void }) {
  const { code, message, retryAt } = problem;
  return (
    <>
      <Failure
        problem={new ApiProblem(code, whyNotSaved(code, retryAt, message))}
        {...(onRetry && { onRetry })}
      />
      <Repair code={code} />
    </>
  );
}
