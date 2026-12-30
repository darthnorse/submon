import { QueryClientProvider } from "@tanstack/react-query";
import { act, render } from "@testing-library/react";
import type { ReactNode } from "react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { vi } from "vitest";
import { type Batch, type Download, type Gaps, type Progress, type Provider, queryClient } from "./api";
import { RowMenuProvider } from "./components/RowMenu";
import { WatchProvider } from "./components/Watch";

/** `query` is only for the one who answers. */
export type Asked = Sent & { query: Record<string, string> };
export interface Sent {
  method: string;
  path: string;
  body: Record<string, unknown>;
}
export type Answer = [status: number, body: unknown];
export type Answers = Record<string, (asked: Asked) => Answer | Promise<Answer>>;

export const page = (...items: unknown[]): Answer => [200, { items, total: items.length, skip: 0 }];
export const refusal = (status: number, code: string, message: string): Answer => [
  status,
  { error: { code, message, retryable: false, correlation_id: "c" } },
];

/** Nothing to do. */
export const idle: Progress = {
  scans: 0,
  waiting: 0,
  probes: 0,
  checks: 0,
  evaluations: 0,
  on_server: 0,
  subtitles: 0,
  paused: false,
  running: null,
};

export const batch = (
  values: Partial<Omit<Batch, "counts">> = {},
  counts: Partial<Batch["counts"]> = {},
): Batch => ({
  id: 7,
  title_id: 4,
  name: "Show",
  season: 2,
  titles: 1,
  root_id: null,
  goes_on: true,
  is_older: false,
  left: null,
  days_left: null,
  asked_at: "2026-12-28T01:00:00Z",
  held_by: null,
  retry_at: null,
  last_saved: [],
  ...values,
  counts: { waiting: 0, later: 0, working: 0, for_you: 0, saved: 0, not_saved: 0, ...counts },
});

export const gaps = (values: Partial<Gaps> = {}): [number, Gaps] => [
  200,
  {
    languages: [
      { language: "sv", missing: 12, required: true },
      { language: "da", missing: 30, required: false },
    ],
    most_each: 5,
    not_allowed: 0,
    under_way: 0,
    media: ["episode"],
    ...values,
  },
];

const SITE = { is_on: false, is_stored: false, problem: null, user_name: null, vip: false } as const;
export const openSubtitles = (values: Partial<Provider> = {}): Provider => ({
  ...SITE,
  id: "opensubtitlescom",
  name: "OpenSubtitles.com",
  address: "https://www.opensubtitles.com",
  media: ["movie", "episode"],
  needs: "account",
  limit: "told",
  ...values,
});
export const subVault = (values: Partial<Provider> = {}): Provider => ({
  ...SITE,
  id: "subvault",
  name: "SubVault",
  address: "https://www.subvault.tv",
  media: ["episode"],
  needs: "nothing",
  limit: "none",
  ...values,
});
export const subDl = (values: Partial<Provider> = {}): Provider => ({
  ...SITE,
  id: "subdl",
  name: "SubDL",
  address: "https://subdl.com",
  media: ["movie", "episode"],
  needs: "key",
  limit: "untold",
  ...values,
});
/** OpenSubtitles.com with an account. */
export const signedIn = (values: Partial<Provider> = {}) =>
  openSubtitles({ is_on: true, is_stored: true, user_name: "ann", ...values });

const GOES_ON = ["waiting", "fetching", "checking", "asking", "saving"];
export const download = (values: Partial<Download> = {}): Download => ({
  id: 3,
  file_id: 5,
  site: "OpenSubtitles.com",
  language: "es",
  language_name: "Spanish",
  form: "full",
  release: "Release.a",
  machine_translated: false,
  same_file: false,
  state: "waiting",
  question: null,
  detected: null,
  timing: null,
  path: null,
  replaced: false,
  error: null,
  retry_at: null,
  asked_at: "2026-12-27T12:00:00Z",
  ended_at: null,
  is_active: GOES_ON.includes(values.state ?? "waiting"),
  can_discard: ["waiting", "checking", "asking"].includes(values.state ?? "waiting"),
  can_undo: false,
  ...values,
});
/** An API that answers by "GET /servers" and the like. What was sent to change something is returned. */
export function serve(answers: Answers): Sent[] {
  const changes: Sent[] = [];
  queryClient.clear();
  vi.stubGlobal("fetch", async (request: Request) => {
    const url = new URL(request.url);
    const path = url.pathname.replace("/api/v1", "");
    const { method } = request;
    const text = await request.text();
    const sent = { method, path, body: text ? JSON.parse(text) : {} };
    if (method !== "GET") changes.push(sent);
    const answer = answers[`${method} ${path}`];
    const [status, body] = answer
      ? await answer({ ...sent, query: Object.fromEntries(url.searchParams) })
      : refusal(404, "not_found", `No ${method} ${path}`);
    return status === 204 ? new Response(null, { status }) : Response.json(body, { status });
  });
  return changes;
}

let router: ReturnType<typeof createMemoryRouter> | undefined;
/** Where the page that is shown is now. */
export const address = {
  get path() {
    return router?.state.location.pathname ?? "";
  },
  get query() {
    return router?.state.location.search ?? "";
  },
  get hash() {
    return router?.state.location.hash ?? "";
  },
  get all() {
    return this.path + this.query + this.hash;
  },
  back: () => router?.navigate(-1),
};

const Providers = ({ children }: { children: ReactNode }) => (
  <WatchProvider>
    <RowMenuProvider>{children}</RowMenuProvider>
  </WatchProvider>
);

export const show = (content: ReactNode, at = "/") => {
  router = createMemoryRouter([{ path: "*", element: <Providers>{content}</Providers> }], {
    initialEntries: [at],
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
};

/** An answer that waits until the test gives it. */
export function later() {
  let give = (_: Answer) => {};
  const answer = new Promise<Answer>((resolve) => {
    give = resolve;
  });
  return { answer, give };
}

/** In steps, because React only draws at the end of each. */
export async function pass(seconds: number) {
  for (let left = seconds; left > 0; left -= 1)
    await act(() => vi.advanceTimersByTimeAsync(Math.min(left, 1) * 1000));
}
