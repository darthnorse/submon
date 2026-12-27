import { QueryClientProvider } from "@tanstack/react-query";
import { act, render } from "@testing-library/react";
import type { ReactNode } from "react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { vi } from "vitest";
import { queryClient } from "./api";

/** `query` is only for the one who answers. */
export type Asked = Sent & { query: Record<string, string> };
export interface Sent {
  method: string;
  path: string;
  body: Record<string, unknown>;
}
export type Answer = [status: number, body: unknown];
export type Answers = Record<string, (asked: Asked) => Answer | Promise<Answer>>;

export const page = (...items: unknown[]): Answer => [200, { items, total: items.length, page: 1, pages: 1 }];
export const refusal = (status: number, code: string, message: string): Answer => [
  status,
  { error: { code, message, retryable: false, correlation_id: "c" } },
];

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
    return Response.json(body, { status });
  });
  return changes;
}

export const show = (content: ReactNode, address = "/") => {
  const router = createMemoryRouter([{ path: "*", element: content }], { initialEntries: [address] });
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
