import { act, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { api, ok, queryClient, sessionQuery, titleQuery } from "../api";
import { later, refusal, serve } from "../test-api";
import { forgetDrafts, keepFresh, keptFresh } from "./drafts";

const signedIn = () => {
  queryClient.setQueryData(sessionQuery.queryKey, { state: "signed_in" });
  queryClient.setQueryData(["profiles"], []);
  keepFresh({ name: "Guests", from: "" });
};
const session = () => queryClient.getQueryData(sessionQuery.queryKey)?.state;
afterEach(forgetDrafts);

test("signing out in another tab ends this one at once, and a late answer is not kept", async () => {
  const { answer, give } = later();
  const wanted = vi.fn(() => answer);
  serve({ "GET /titles/1": wanted });
  signedIn();
  const asking = queryClient.fetchQuery(titleQuery(1)).catch(() => null);
  await waitFor(() => expect(wanted).toHaveBeenCalled());
  dispatchEvent(new StorageEvent("storage", { key: "signed-out", newValue: "1" }));
  expect(session()).toBe("signed_out");
  await act(async () => give([200, { id: 1 }]));
  await asking;
  const left = queryClient.getQueryCache().getAll();
  expect(left.map(({ queryKey }) => queryKey)).toEqual([sessionQuery.queryKey]);
  expect(keptFresh()).toBeNull();
});

test("a session that ran out takes nothing with it", async () => {
  serve({ "GET /titles/1": () => refusal(401, "signed_out", "Sign in first.") });
  signedIn();
  await expect(ok(api.GET("/api/v1/titles/{id}", { params: { path: { id: 1 } } }))).rejects.toThrow();
  expect(session()).toBe("signed_out");
  expect(queryClient.getQueryData(["profiles"])).toEqual([]);
  expect(keptFresh()).toEqual({ name: "Guests", from: "" });
});

test("a session that was asked for before signing out does not bring it back", async () => {
  const { answer, give } = later();
  const wanted = vi.fn(() => answer);
  serve({ "GET /session": wanted });
  signedIn();
  const asking = queryClient.fetchQuery({ ...sessionQuery, staleTime: 0 }).catch(() => null);
  await waitFor(() => expect(wanted).toHaveBeenCalled());
  dispatchEvent(new StorageEvent("storage", { key: "signed-out", newValue: "1" }));
  await act(async () => give([200, { state: "signed_in" }]));
  await asking;
  expect(session()).toBe("signed_out");
});
