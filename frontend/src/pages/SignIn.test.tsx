import { fireEvent, screen, waitFor } from "@testing-library/react";
import { expect, test } from "vitest";
import { queryClient, sessionQuery } from "../api";
import { address, serve, show } from "../test-api";
import SignIn from "./SignIn";

test("signing in leads to the same place on the same page", async () => {
  serve({ "POST /login": () => [200, { state: "signed_in" }] });
  show(<SignIn />, "/library/7?season=2#episode-3");
  fireEvent.change(await screen.findByLabelText("Password"), { target: { value: "secret" } });
  fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
  await waitFor(() => expect(queryClient.getQueryData(sessionQuery.queryKey)?.state).toBe("signed_in"));
  expect(address.all).toBe("/library/7?season=2#episode-3");
});
