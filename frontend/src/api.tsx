import { type DataTag, QueryClient, queryOptions } from "@tanstack/react-query";
import createClient, { type Middleware } from "openapi-fetch";
import { useEffect, useRef, useState } from "react";
import type { components, paths } from "./api-types";

type Schemas = components["schemas"];
export type Session =
  { state: Schemas["SessionState"]["state"] | "starting" } | { state: "failed"; problem: ApiProblem };
export type Server = Schemas["ServerItem"];
export type ServerKind = Schemas["ServerKind"];
export type Library = Schemas["LibraryItem"];
export type LibraryFolder = Schemas["LibraryFolder"];
export type FolderCheck = Schemas["FolderCheck"];
export type Root = Schemas["RootItem"];
export type Settings = Schemas["SettingsItem"];
export type Progress = Schemas["ProgressItem"];
export type Profile = Schemas["ProfileItem"];
export type Rule = Schemas["RuleItem"];
export type Language = Schemas["LanguageItem"];
export type ListedTitle = Schemas["ListedTitle"];
export type Title = Schemas["TitleDetail"];
export type VideoFile = Schemas["FileItem"];
export type Track = Schemas["TrackItem"];
export type SubtitleFile = Schemas["SubtitleItem"];
export type ServerSubtitle = Schemas["ServerSubtitleItem"];
export type FileLanguage = Schemas["FileLanguage"];
export type Lane = Schemas["LaneItem"];
export type Season = Schemas["SeasonItem"];
export type Episode = Schemas["EpisodeItem"];
export type ReviewItem = Schemas["ReviewItem"];
export type ReviewTab = keyof Schemas["ReviewCounts"];
export type Place = Schemas["Place"];
export type MediaKind = Schemas["MediaKind"];
export type Scan = Schemas["ScanItem"];
export type ListedScan = Schemas["ListedScan"];
export type Overview = Schemas["OverviewItem"];
export type CoveredLanguage = Overview["languages"][number];
export type Attention = Overview["attention"][number];
export type CoverageHistory = Schemas["HistoryItem"];
export type HistoryEvent = Schemas["EventItem"];
export type EventKind = Schemas["EventKind"];
export type AtlasList = Schemas["AtlasPage"] & { asked: AtlasFilters; askedAt: number };
export type AtlasItem = AtlasList["items"][number];
export type Policy = Omit<Schemas["NewProfile"], "name">;
export type ProfileFolder = Schemas["ProfileFolder"];
export type Preview = Schemas["PreviewItem"];
export type PickPreview = Schemas["PickPreview"];
type PickQuestion = Schemas["PickPreviewBody"];
export type TitleSelection = PickQuestion["titles"];
type Asked<Query> = Omit<Query, "skip" | "limit" | "at" | "before">;
type QueryOf<Path extends keyof paths> = paths[Path] extends { get: { parameters: { query?: infer Query } } }
  ? NonNullable<Query>
  : never;
export type Scope = QueryOf<"/api/v1/overview">;
export type AtlasFilters = Asked<QueryOf<"/api/v1/atlas">> & { kind: MediaKind };
export type EventFilters = Asked<QueryOf<"/api/v1/activity">>;
export type TitleFilters = Asked<QueryOf<"/api/v1/titles">> & { kind: MediaKind };
/** Which rows of a long list. `at` is the id of one, which is found again where others came or went: the part then
 * begins `before` rows above it, or at `skip` when it is gone. */
export type Range = Pick<QueryOf<"/api/v1/titles">, "skip" | "limit" | "at" | "before"> & {
  skip: number;
  limit: number;
};
export interface Part<Item extends { id: number } = { id: number }> {
  items: Item[];
  /** Of the whole list. */
  total: number;
  /** How many rows are before these. */
  skip: number;
  askedAt: number;
}
export interface ListQuery<Answer extends Part> {
  queryKey: readonly unknown[];
  ask: (range: Range, signal: AbortSignal) => Promise<Answer>;
}
export type TitleList = Schemas["TitlePage"] & { asked: TitleFilters; askedAt: number };
export type Provider = Schemas["ProviderItem"];
export type SiteAnswer = Schemas["SiteAnswer"];
export type ProviderBody = Schemas["ProviderBody"];
export type Search = Schemas["SearchItem"];
export type FoundSubtitle = Schemas["FoundItem"];
export type Download = Schemas["DownloadItem"];
export type TimingCheck = Schemas["TimingCheckItem"];
export type WatchedText = Schemas["WatchedText"];
export type WatchedLine = Schemas["TextLine"];
export type ClipItem = Schemas["ClipItem"];
export type Gaps = Schemas["GapsItem"];
export type Batch = Schemas["BatchDetail"];
export type BatchItem = Schemas["BatchItemDetail"];
export type Doubt = Schemas["Doubt"];
export type BatchShow = NonNullable<QueryOf<"/api/v1/batches/{id}/items">["show"]>;
export type PlexSignInState = Schemas["PlexSignInState"];

/** What went wrong, in words for the owner. */
export class ApiProblem extends Error {
  readonly code: string;
  readonly retryable: boolean;
  /** Seconds until it makes sense to try again. */
  readonly wait: number;
  /** When a provider allows the next try. */
  readonly retryAt: string | null;
  /** SubMon said no, so nothing was begun. After any other problem, what was asked for can have happened. */
  readonly isRefusal: boolean;

  constructor(
    code: string,
    message: string,
    { retryable = false, wait = 0, retryAt = null as string | null, isRefusal = false } = {},
  ) {
    super(message);
    this.code = code;
    this.retryable = retryable;
    this.wait = wait;
    this.retryAt = retryAt;
    this.isRefusal = isRefusal;
  }
}

/** While SubMon starts, or when it cannot, every request gets one of these. */
const NOT_READY = ["starting", "migration_failed", "key_unusable", "start_failed"];

const notAsExpected = () =>
  new ApiProblem("not_as_expected", "SubMon did not answer as expected. Try again in a moment.", {
    retryable: true,
  });

async function problemIn(response: Response): Promise<ApiProblem> {
  const body: unknown = await response.json().catch(() => null);
  const error = (body as Partial<Schemas["ErrorBody"]> | null)?.error;
  if (typeof error?.code !== "string" || typeof error.message !== "string") return notAsExpected();
  const wait = Number(response.headers.get("Retry-After")) || 0;
  const { retryable, retry_at: retryAt = null } = error;
  // 424: something that SubMon waited for, such as a disk.
  const isRefusal = response.status < 500 && response.status !== 424;
  return new ApiProblem(error.code, error.message, { retryable, wait, retryAt, isRefusal });
}

const notReady = (problem: ApiProblem): Session =>
  problem.code === "starting" ? { state: "starting" } : { state: "failed", problem };

/** Counts the sessions. A refusal of an earlier one can come late, and says nothing of the one there is now. */
let sessions = 0;
const askedIn = new WeakMap<Request | Response, number>();

const refusals: Middleware = {
  onRequest({ request }) {
    askedIn.set(request, sessions);
  },
  async onResponse({ request, response }) {
    if (response.ok) {
      askedIn.set(response, askedIn.get(request) ?? sessions);
      return;
    }
    const problem = await problemIn(response);
    if (problem.code === "signed_out") {
      if (askedIn.get(request) === sessions)
        queryClient.setQueryData<Session>(sessionQuery.queryKey, { state: "signed_out" });
    } else if (NOT_READY.includes(problem.code)) {
      queryClient.setQueryData(sessionQuery.queryKey, notReady(problem));
    }
    throw problem;
  },
  onError() {
    return new ApiProblem("offline", "SubMon cannot be reached. Is it running?", { retryable: true });
  },
};

export const api = createClient<paths>({
  baseUrl: location.origin,
  // Looked up for every request, so that tests can put their own in its place.
  fetch: (request) => fetch(request),
});
api.use(refusals);

/** The answer itself, or an ApiProblem is thrown. */
export async function ok<Data>(asked: Promise<{ data?: Data; response: Response }>): Promise<Data> {
  const { data, response } = await asked.catch((error) => {
    throw error instanceof SyntaxError ? notAsExpected() : error;
  });
  // What was for somebody who has signed out is not to be kept for whoever signs in next. Its body can come long
  // after its beginning.
  if (askedIn.get(response) !== sessions)
    throw new ApiProblem("signed_out", "You signed out before SubMon answered.", { isRefusal: true });
  return data as Data;
}

export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: (failures, error) => error instanceof ApiProblem && error.retryable && failures < 2,
      staleTime: 5_000,
    },
  },
});

export const sessionQuery = queryOptions({
  queryKey: ["session"],
  queryFn: (): Promise<Session> =>
    ok(api.GET("/api/v1/session")).catch((error) => {
      if (NOT_READY.includes(error.code)) return notReady(error);
      throw error;
    }),
  refetchInterval: ({ state }) => (state.data?.state === "starting" ? 2_000 : false),
});

export const serversQuery = queryOptions({
  queryKey: ["servers"],
  queryFn: async () => (await ok(api.GET("/api/v1/servers"))).items,
});

/** Slow: the media server is asked, and folders are looked at. */
export const librariesQuery = (server: number) =>
  queryOptions({
    queryKey: ["libraries", server],
    queryFn: async () =>
      (await ok(api.GET("/api/v1/servers/{id}/libraries", { params: { path: { id: server } } }))).items,
    staleTime: Number.POSITIVE_INFINITY,
    retry: false,
  });

export const rootsQuery = queryOptions({
  queryKey: ["roots"],
  queryFn: async () => (await ok(api.GET("/api/v1/roots"))).items,
});

export const settingsQuery = queryOptions({
  queryKey: ["settings"],
  queryFn: () => ok(api.GET("/api/v1/settings")),
});

/** All subtitle sites that SubMon knows, also those that are off. */
export const providersQuery = queryOptions({
  queryKey: ["providers"],
  queryFn: async ({ signal }) => (await ok(api.GET("/api/v1/providers", { signal }))).items,
});

/** Keeps what a change answered, whatever is still on its way, unless the session ends meanwhile. */
async function note<Data>(
  queryKey: DataTag<readonly unknown[], Data, Error>,
  change: (before: Data | undefined) => Data,
) {
  const asked = sessions;
  await queryClient.cancelQueries({ queryKey });
  if (asked === sessions) queryClient.setQueryData<Data>(queryKey, change);
}

/** Puts it in the place of what was known of it, or in front. */
const noteRow = <Row extends { id: number }>(queryKey: DataTag<readonly unknown[], Row[], Error>, row: Row) =>
  note(queryKey, (before = []) =>
    [row, ...before.filter(({ id }) => id !== row.id)].sort((one, other) => other.id - one.id),
  );

export const noteProvider = (provider: Provider) =>
  note(providersQuery.queryKey, (before = [provider]) =>
    before.map((each) => (each.id === provider.id ? provider : each)),
  );

/** The last ones for one video, the newest first. */
export const downloadsQuery = (file: number) =>
  queryOptions({
    queryKey: ["downloads", file],
    queryFn: async ({ signal }) =>
      (await ok(api.GET("/api/v1/downloads", { params: { query: { file } }, signal }))).items,
  });

export const noteDownload = (download: Download) =>
  noteRow(downloadsQuery(download.file_id).queryKey, download);

/** Of the subtitles beside one video, the newest first. */
export const timingChecksQuery = (file: number) =>
  queryOptions({
    queryKey: ["timing checks", file],
    queryFn: async ({ signal }) =>
      (await ok(api.GET("/api/v1/timing-checks", { params: { query: { file } }, signal }))).items,
  });

/** Has a subtitle beside this video checked, corrected or put back, and notes what came of it. */
export async function changeTiming(file: number, send: () => Promise<TimingCheck>) {
  const query = timingChecksQuery(file);
  try {
    await noteRow(query.queryKey, await send());
  } catch (error) {
    // It can have gone on meanwhile, here or from another device, also when no answer came.
    await askAgain(query).catch(() => {});
    throw error;
  }
  // The next look says what else the change ended.
  forget(query);
}

/** The text of a subtitle as it is when the window opens. It stays the same there, as its shift is judged by it. */
export const watchedTextQuery = (of: { download: number } | { file: number; subtitle: number }) =>
  queryOptions({
    queryKey: ["watched text", of],
    queryFn: ({ signal }): Promise<WatchedText> =>
      "download" in of
        ? ok(api.GET("/api/v1/downloads/{id}/text", { params: { path: { id: of.download } }, signal }))
        : ok(
            api.GET("/api/v1/files/{id}/subtitles/{subtitle_id}/text", {
              params: { path: { id: of.file, subtitle_id: of.subtitle } },
              signal,
            }),
          ),
    staleTime: Number.POSITIVE_INFINITY,
    gcTime: 0,
  });

/** One clip, until it is ready. The server forgets it after a while, and then makes it again. `time` tells one
 * wish for a clip from the next, as each is asked for anew. */
export function clipQuery(file: number, place: ClipItem["place"], number: number, time: number) {
  const queryKey = ["clip", file, place, number, time];
  return queryOptions({
    queryKey,
    queryFn: async ({ signal }): Promise<ClipItem> => {
      const known = queryClient.getQueryData<ClipItem>(queryKey);
      if (known) {
        const params = { path: { id: known.id } };
        try {
          return await ok(api.GET("/api/v1/clips/{id}", { params, signal }));
        } catch (error) {
          if (!(error instanceof ApiProblem && error.code === "not_found")) throw error;
        }
      }
      const params = { path: { id: file } };
      return ok(api.POST("/api/v1/files/{id}/clips", { params, body: { place, number } }));
    },
    refetchInterval: ({ state }) => (state.data?.is_active ? 500 : false),
    gcTime: 0,
  });
}

/** The default one first. */
export const profilesQuery = queryOptions({
  queryKey: ["profiles"],
  queryFn: async () => (await ok(api.GET("/api/v1/profiles"))).items,
});

export const languagesQuery = queryOptions({
  queryKey: ["languages"],
  queryFn: async () => (await ok(api.GET("/api/v1/languages"))).items,
});

/** An old answer stays on the page while a new one is awaited, so each says what it answers. */
function listQuery<Asked, Answer extends Omit<Part, "askedAt">>(
  name: string,
  asked: Asked,
  ask: (range: Range, signal: AbortSignal) => Promise<Answer>,
) {
  return {
    queryKey: [name, asked],
    ask: async (range: Range, signal: AbortSignal) => {
      const askedAt = Date.now();
      return { ...(await ask(range, signal)), asked, askedAt };
    },
  };
}

/** The first few of a list, for a page that shows no more. */
export const firstOf = <Answer extends Part>({ queryKey, ask }: ListQuery<Answer>) =>
  queryOptions({
    queryKey: [...queryKey, "first"],
    queryFn: ({ signal }) => ask({ skip: 0, limit: 25 }, signal),
  });

export const titlesQuery = (asked: TitleFilters) =>
  listQuery("titles", asked, (range, signal) =>
    ok(api.GET("/api/v1/titles", { params: { query: { ...asked, ...range } }, signal })),
  );

/** The ids of the titles of a list from one to another. */
export const idsBetween = async (asked: TitleFilters, first: number, last: number) =>
  (await ok(api.GET("/api/v1/titles/between", { params: { query: { ...asked, first, last } } }))).items;

const MOST_FOUND = 8;
/** For the search in the bar: what the library finds, of both kinds, with the closest names first. */
export const findQuery = (q: string) =>
  queryOptions({
    queryKey: ["titles", "find", q],
    queryFn: async ({ signal }) => {
      const query = { q, sort: "closest", limit: MOST_FOUND } as const;
      return { ...(await ok(api.GET("/api/v1/titles", { params: { query }, signal }))), asked: q };
    },
  });

export const titleQuery = (id: number) =>
  queryOptions({
    queryKey: ["title", id],
    queryFn: () => ok(api.GET("/api/v1/titles/{id}", { params: { path: { id } } })),
  });

/** Slow: every subtitle is read, of the title or of one file. `files` only tells one state from another. */
export const lanesQuery = (id: number, files: string, file?: number) =>
  queryOptions({
    queryKey: ["lanes", id, file, files],
    queryFn: async ({ signal }) => {
      const params = { path: { id }, query: file === undefined ? {} : { file } };
      const page = await ok(api.GET("/api/v1/titles/{id}/lanes", { params, signal }));
      // The client makes lists of any length of the pairs.
      return { ...page, items: page.items as Lane[] };
    },
    retry: false,
  });

export const reviewQuery = (tab: ReviewTab) =>
  listQuery("review", tab, (range, signal) =>
    ok(api.GET("/api/v1/review", { params: { query: { tab, ...range } }, signal })),
  );

export const overviewQuery = (query: Scope) =>
  queryOptions({
    queryKey: ["overview", query],
    // As for the titles: its numbers and their lists must be of the same scope.
    queryFn: async ({ signal }) => {
      const askedAt = Date.now();
      const numbers = await ok(api.GET("/api/v1/overview", { params: { query }, signal }));
      return { ...numbers, asked: query, askedAt };
    },
  });

export const coverageHistoryQuery = (query: Scope & { days: number }) =>
  queryOptions({
    queryKey: ["coverage history", query],
    queryFn: ({ signal }) => ok(api.GET("/api/v1/coverage/history", { params: { query }, signal })),
  });

export const atlasQuery = (query: AtlasFilters) =>
  listQuery("atlas", query, (range, signal) =>
    ok(api.GET("/api/v1/atlas", { params: { query: { ...query, ...range } }, signal })),
  );

/** `policy` is JSON, so that the same rules are the same question. `version` tells one stored state from another. */
export const previewQuery = (id: number, version: number, policy: string, title: number | undefined) =>
  queryOptions({
    queryKey: ["preview", id, version, policy, title],
    queryFn: async ({ signal }) => {
      const body = { ...(JSON.parse(policy) as Policy), ...(title !== undefined && { title_id: title }) };
      const params = { path: { id } };
      const found = await ok(api.POST("/api/v1/profiles/{id}/preview", { params, body, signal }));
      return { ...found, asked: { version } };
    },
  });

/** What another profile would change for some titles. Always asked anew, because it is about to be done. */
export const pickPreviewQuery = (body: PickQuestion) =>
  queryOptions({
    queryKey: ["pick preview", body],
    queryFn: ({ signal }) => ok(api.POST("/api/v1/titles/profile/preview", { body, signal })),
    staleTime: 0,
    gcTime: 0,
  });

/** What several downloads at once could get. Always asked anew, because it is about to be done. */
export const gapsQuery = (body: { titles: TitleSelection; season: number | null; episode?: number }) =>
  queryOptions({
    queryKey: ["gaps", body],
    queryFn: ({ signal }) => ok(api.POST("/api/v1/batches/preview", { body, signal })),
    staleTime: 0,
    gcTime: 0,
  });

/** How many downloads a site still allows. It is asked, so this can take a moment. */
export const allowanceQuery = (id: string) =>
  queryOptions({
    queryKey: ["allowance", id],
    queryFn: ({ signal }) =>
      ok(api.GET("/api/v1/providers/{id}/allowance", { params: { path: { id } }, signal })),
    staleTime: 0,
    gcTime: 0,
    retry: false,
  });

/** The last ones, the newest first. */
export const batchesQuery = queryOptions({
  queryKey: ["batches"],
  queryFn: async ({ signal }) => (await ok(api.GET("/api/v1/batches", { signal }))).items,
  staleTime: 1_000,
});

export const batchQuery = (id: number) =>
  queryOptions({
    queryKey: ["batch", id],
    queryFn: ({ signal }) => ok(api.GET("/api/v1/batches/{id}", { params: { path: { id } }, signal })),
  });

export const batchItemsQuery = (id: number, show: BatchShow) =>
  listQuery("batch items", { id, show }, (range, signal) =>
    ok(
      api.GET("/api/v1/batches/{id}/items", {
        params: { path: { id }, query: { show, ...range } },
        signal,
      }),
    ),
  );

export async function noteBatch(batch: Batch) {
  await note(batchQuery(batch.id).queryKey, () => batch);
  if (queryClient.getQueryData(batchesQuery.queryKey)) await noteRow(batchesQuery.queryKey, batch);
}

/** After one was begun, cancelled or answered. */
export const forgetBatches = () =>
  forget(
    progressQuery,
    batchesQuery,
    ...["batch", "batch items", "downloads"].map((key) => ({ queryKey: [key] })),
  );

export const activityQuery = (query: EventFilters) =>
  listQuery("activity", query, (range, signal) =>
    ok(api.GET("/api/v1/activity", { params: { query: { ...query, ...range } }, signal })),
  );

/** The scans that were begun for one title. */
export const begunScansQuery = (ids: number[]) =>
  queryOptions({
    queryKey: ["scans", "begun", ...ids],
    queryFn: ({ signal }) =>
      Promise.all(ids.map((id) => ok(api.GET("/api/v1/scans/{id}", { params: { path: { id } }, signal })))),
  });
export const scansQuery = listQuery("scans", null, (range, signal) =>
  ok(api.GET("/api/v1/scans", { params: { query: range }, signal })),
);

export const isWorking = (progress: Progress | undefined): boolean =>
  progress !== undefined &&
  progress.scans +
    progress.waiting +
    progress.probes +
    progress.checks +
    progress.evaluations +
    progress.on_server +
    progress.subtitles >
    0;

/** Whether files are being read. What only waits for the media server can wait for days. */
export const isReading = ({ scans, probes, checks, paused, running }: Progress): boolean =>
  running !== null || (!paused && scans + probes + checks > 0);

/** Whether something goes on that the titles show. */
export const isChanging = (progress: Progress): boolean => isReading(progress) || progress.evaluations > 0;

/** Whether nothing is left that could bring a title or change one. */
export const isAtRest = (progress: Progress): boolean =>
  !isChanging(progress) && progress.scans + progress.waiting === 0;

/** What was seen of the work, whatever page is open. A list that was asked for before is out of date. */
export interface Watched extends Progress {
  /** When the server had named videos, or work had ended. */
  changedAt: number;
  /** When work had ended, or the server had named them all. */
  endedAt: number;
}

function watched(now: Progress, before: Watched | undefined): Watched {
  if (!before) return { ...now, changedAt: 0, endedAt: 0 };
  const hasEnded =
    (isChanging(before) && !isChanging(now)) ||
    (!isAtRest(before) && isAtRest(now)) ||
    (before.waiting > 0 && now.waiting === 0) ||
    (before.subtitles > 0 && now.subtitles === 0);
  const hasChanged = hasEnded || now.waiting < before.waiting || now.on_server < before.on_server;
  return {
    ...now,
    changedAt: hasChanged ? Date.now() : before.changedAt,
    endedAt: hasEnded ? Date.now() : before.endedAt,
  };
}

const LEAST_WAIT = 10_000;

export interface Answered {
  state: { data: { askedAt: number } | undefined; dataUpdatedAt: number; errorUpdatedAt: number };
}
/** When to ask again for what adds up the whole library, which can take a small machine seconds. */
export function pacedBy(progress: Watched | undefined) {
  return ({ state: { data, dataUpdatedAt, errorUpdatedAt } }: Answered) => {
    if (!data || !progress || !(isChanging(progress) || progress.changedAt > data.askedAt)) return false;
    const wait = Math.max(LEAST_WAIT, 10 * (dataUpdatedAt - data.askedAt));
    return Math.max(1_000, Math.max(dataUpdatedAt, errorUpdatedAt) + wait - Date.now());
  };
}

const PATIENCE = 10_000;
/** The numbers seen last, and since when they are the same. */
const seen: { progress?: Progress | undefined; since: number } = { since: 0 };

export const progressQuery = queryOptions({
  queryKey: ["progress"],
  queryFn: async () => {
    const now = await ok(api.GET("/api/v1/progress"));
    return watched(now, queryClient.getQueryData<Watched>(["progress"]));
  },
  staleTime: 1_000,
  refetchInterval: ({ state: { data, dataUpdatedAt } }) => {
    if (!isWorking(data)) return false;
    // The query keeps the same object for as long as nothing in it changes.
    if (data !== seen.progress) Object.assign(seen, { progress: data, since: dataUpdatedAt });
    return dataUpdatedAt - seen.since < PATIENCE ? 2_000 : 15_000;
  },
});

export function forget(...queries: { queryKey: readonly unknown[] }[]) {
  for (const { queryKey } of queries) queryClient.invalidateQueries({ queryKey });
}

/** After a change of a profile. Whatever is worked out from it may be so before anybody sees the work. */
export const forgetCoverage = () =>
  forget(
    profilesQuery,
    progressQuery,
    ...["titles", "title", "overview", "atlas", "coverage history", "activity", "review"].map((key) => ({
      queryKey: [key],
    })),
  );

/** After signing in or out. Whoever signs in next must not see what somebody else did, and no answer that is
 * still on its way may undo it. */
export function changeSession(session: Session) {
  sessions += 1;
  queryClient.cancelQueries();
  queryClient.setQueryData<Session>(sessionQuery.queryKey, session);
  queryClient.removeQueries({ predicate: ({ queryKey }) => queryKey[0] !== sessionQuery.queryKey[0] });
}

/** Asks for something that is on the page once more, whatever was asked before. */
export async function askAgain<Data>(query: {
  queryKey: DataTag<readonly unknown[], Data, Error>;
}): Promise<Data> {
  await queryClient.refetchQueries({ queryKey: query.queryKey }, { throwOnError: true });
  return queryClient.getQueryData(query.queryKey) as Data;
}

/** For what comes after an answer: whether the owner is still where it was asked for. */
export function useIsHere() {
  const isHere = useRef(false);
  useEffect(() => {
    isHere.current = true;
    return () => {
      isHere.current = false;
    };
  }, []);
  return isHere;
}

/** For what a button does: one at a time, however often it is clicked, with the problem of the last try. */
export function useAction<Args extends unknown[], Result>(run: (...args: Args) => Promise<Result>) {
  const running = useRef(false);
  const [state, setState] = useState<{ busy: boolean; problem: ApiProblem | null }>({
    busy: false,
    problem: null,
  });

  async function start(...args: Args): Promise<Result | undefined> {
    if (running.current) return;
    running.current = true;
    setState({ busy: true, problem: null });
    try {
      const result = await run(...args);
      setState({ busy: false, problem: null });
      return result;
    } catch (error) {
      if (!(error instanceof ApiProblem)) console.error(error);
      const problem = error instanceof ApiProblem ? error : notAsExpected();
      setState({ busy: false, problem });
    } finally {
      running.current = false;
    }
  }

  return { ...state, start, forgive: () => setState((now) => ({ ...now, problem: null })) };
}
