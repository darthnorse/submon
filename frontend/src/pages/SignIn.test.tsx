import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import { queryClient, sessionQuery, titleQuery } from "../api";
import { type Answer, address, later, refusal, serve, show } from "../test-api";
import SignIn from "./SignIn";

test("signing in leads to the same place on the same page", async () => {
  serve({ "POST /login": () => [200, { state: "signed_in" }] });
  show(<SignIn />, "/library/7?season=2#episode-3");
  fireEvent.change(await screen.findByLabelText("Password"), { target: { value: "secret" } });
  fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
  await waitFor(() => expect(queryClient.getQueryData(sessionQuery.queryKey)?.state).toBe("signed_in"));
  expect(address.all).toBe("/library/7?season=2#episode-3");
});

test.each([
  [
    "a page",
    "GET /titles/1",
    () => queryClient.fetchQuery(titleQuery(1)),
    refusal(401, "signed_out", "Sign in."),
  ],
  ["the session", "GET /session", () => queryClient.fetchQuery(sessionQuery), [200, { state: "signed_out" }]],
] as const)("a late answer to %s from before does not end the new session", async (_, path, ask, late) => {
  const { answer, give } = later();
  const wanted = vi.fn(() => answer);
  serve({ [path]: wanted, "POST /login": () => [200, { state: "signed_in" }] });
  const asking = ask().catch(() => null);
  await waitFor(() => expect(wanted).toHaveBeenCalled());
  show(<SignIn />);
  fireEvent.change(await screen.findByLabelText("Password"), { target: { value: "secret" } });
  fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
  const session = () => queryClient.getQueryData(sessionQuery.queryKey)?.state;
  await waitFor(() => expect(session()).toBe("signed_in"));
  await act(async () => give(late as Answer));
  await asking;
  expect(session()).toBe("signed_in");
});
