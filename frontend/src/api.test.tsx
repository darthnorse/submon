import { QueryClientProvider, useQuery } from "@tanstack/react-query";
import { act, fireEvent, render, renderHook, screen } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import {
  ApiProblem,
  api,
  changeSession,
  type Download,
  noteDownload,
  ok,
  progressQuery,
  queryClient,
  sessionQuery,
  useAction,
} from "./api";
import { Failure } from "./components/Failure";

function answers(...given: (Response | Error)[]) {
  const asked = vi.fn<typeof fetch>(async () => {
    const next = given.length > 1 ? given.shift() : given[0];
    if (next instanceof Error) throw next;
    return (next as Response).clone();
  });
  vi.stubGlobal("fetch", asked);
  queryClient.clear();
  return asked;
}

const json = (body: unknown, status = 200, headers = {}) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
const refusal = (status: number, code: string, message: string, headers = {}) =>
  json({ error: { code, message, retryable: false, correlation_id: "c" } }, status, headers);

const problemOf = async (asked: Promise<unknown>) => {
  const problem = await asked.then(
    () => null,
    (error: unknown) => error,
  );
  expect(problem).toBeInstanceOf(ApiProblem);
  return problem as ApiProblem;
};

function Servers() {
  const { error, data, refetch } = useQuery({
    queryKey: ["test"],
    queryFn: () => ok(api.GET("/api/v1/servers")),
  });
  if (error) return <Failure problem={error} onRetry={refetch} />;
  return data ? <p>{data.items.length} servers</p> : null;
}

test("an error of the API shows its message and a button that tries again", async () => {
  const asked = answers(refusal(500, "internal_error", "Something went wrong."), json({ items: [] }));
  render(
    <QueryClientProvider client={queryClient}>
      <Servers />
    </QueryClientProvider>,
  );
  expect((await screen.findByRole("alert")).textContent).toContain("Something went wrong.");
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await screen.findByText("0 servers");
  expect(asked).toHaveBeenCalledTimes(2);
});

test("a refusal keeps its code, and how long to wait", async () => {
  answers(refusal(429, "too_many_attempts", "Wait half a minute.", { "Retry-After": "17" }));
  const problem = await problemOf(ok(api.POST("/api/v1/login", { body: { password: "x" } })));
  expect(problem).toMatchObject({ code: "too_many_attempts", message: "Wait half a minute.", wait: 17 });
});

test.each([
  ["no connection", new TypeError("Failed to fetch")],
  ["the page of a proxy", new Response("<h1>Bad gateway</h1>", { status: 502 })],
  ["a page where data was expected", new Response("<h1>Hello</h1>")],
  ["an error of another shape", json({ detail: "no" }, 500)],
])("%s is told in words", async (_, answer) => {
  answers(answer);
  const problem = await problemOf(ok(api.GET("/api/v1/servers")));
  expect(problem.message).toMatch(/^SubMon (cannot be reached|did not answer as expected)\. /);
});

test("an answer without content is one", async () => {
  answers(new Response(null, { status: 204 }));
  await expect(
    ok(api.DELETE("/api/v1/servers/{id}", { params: { path: { id: 1 } } })),
  ).resolves.toBeUndefined();
});

test("signed out during any request leads to the sign-in, a wrong password does not", async () => {
  answers(refusal(401, "wrong_password", "The password is not right."));
  queryClient.setQueryData(sessionQuery.queryKey, { state: "signed_in" });
  await problemOf(ok(api.POST("/api/v1/login", { body: { password: "x" } })));
  expect(queryClient.getQueryData(sessionQuery.queryKey)).toEqual({ state: "signed_in" });

  answers(refusal(401, "signed_out", "Sign in first."));
  queryClient.setQueryData(sessionQuery.queryKey, { state: "signed_in" });
  await problemOf(ok(api.GET("/api/v1/servers")));
  expect(queryClient.getQueryData(sessionQuery.queryKey)).toEqual({ state: "signed_out" });
});

test("a double click sends one request", async () => {
  let finish = (_: string) => {};
  const run = vi.fn(
    () =>
      new Promise<string>((resolve) => {
        finish = resolve;
      }),
  );
  const { result } = renderHook(() => useAction(run));
  const { start } = result.current;
  let results: Promise<unknown[]> | undefined;
  act(() => {
    results = Promise.all([start(), start()]);
  });
  expect(run).toHaveBeenCalledTimes(1);
  expect(result.current.busy).toBe(true);
  await act(async () => finish("done"));
  await expect(results).resolves.toEqual(["done", undefined]);
  expect(result.current.busy).toBe(false);
});

test("an action that fails can be tried again", async () => {
  const run = vi.fn<() => Promise<string>>().mockRejectedValueOnce(new ApiProblem("busy", "Busy."));
  run.mockResolvedValueOnce("done");
  const { result } = renderHook(() => useAction(run));
  await act(() => result.current.start());
  expect(result.current.problem?.message).toBe("Busy.");
  await act(() => result.current.start());
  expect(result.current.problem).toBeNull();
});

test("progress is asked for often only while it moves, and not at all without work", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const progress = {
    scans: 0,
    waiting: 9,
    probes: 5,
    checks: 0,
    evaluations: 0,
    on_server: 0,
    subtitles: 0,
    paused: false,
    running: null,
  };
  const asked = vi.fn(async () => json(progress));
  vi.stubGlobal("fetch", asked);
  queryClient.clear();
  const asksWithin = async (seconds: number) => {
    asked.mockClear();
    for (let second = 0; second < seconds; second++) {
      if (progress.probes > 0) progress.probes -= 1;
      await act(() => vi.advanceTimersByTimeAsync(1_000));
    }
    return asked.mock.calls.length;
  };
  const { unmount } = renderHook(() => useQuery(progressQuery), {
    wrapper: ({ children }) => <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>,
  });
  progress.probes = 60;
  expect(await asksWithin(60)).toBeGreaterThanOrEqual(28);
  await asksWithin(20);
  const slow = await asksWithin(60);
  expect(slow).toBeGreaterThanOrEqual(3);
  expect(slow).toBeLessThanOrEqual(5);
  progress.probes = 60;
  await asksWithin(16);
  expect(await asksWithin(20)).toBeGreaterThanOrEqual(9);
  progress.probes = 0;
  progress.waiting = 0;
  await asksWithin(16);
  expect(await asksWithin(60)).toBe(0);
  unmount();
  vi.useRealTimers();
});

test("an answer whose body ends after the session is not kept", async () => {
  let end = () => {};
  const body = new ReadableStream({
    start(stream) {
      stream.enqueue(new TextEncoder().encode('{"items": ['));
      end = () => {
        stream.enqueue(new TextEncoder().encode("]}"));
        stream.close();
      };
    },
  });
  vi.stubGlobal("fetch", async () => new Response(body));
  const problem = problemOf(ok(api.GET("/api/v1/servers")));
  await act(() => new Promise((resolve) => setTimeout(resolve)));
  changeSession({ state: "signed_out" });
  end();
  expect((await problem).code).toBe("signed_out");
});

test("a session that ends right before an answer is kept, keeps it out", async () => {
  queryClient.clear();
  const noted = noteDownload({ id: 1, file_id: 5 } as Download);
  changeSession({ state: "signed_out" });
  await noted;
  expect(queryClient.getQueryData(["downloads", 5])).toBeUndefined();
});
