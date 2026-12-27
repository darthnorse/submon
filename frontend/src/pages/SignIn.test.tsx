import { fireEvent, screen, waitFor } from "@testing-library/react";
import { useLocation } from "react-router";
import { expect, test } from "vitest";
import { queryClient, sessionQuery } from "../api";
import { serve, show } from "../test-api";
import SignIn from "./SignIn";

let address = "";
function Address() {
  const { pathname, search, hash } = useLocation();
  address = pathname + search + hash;
  return null;
}

test("signing in leads to the same place on the same page", async () => {
  serve({ "POST /login": () => [200, { state: "signed_in" }] });
  show(
    <>
      <Address />
      <SignIn />
    </>,
    "/library/7?season=2#episode-3",
  );
  fireEvent.change(await screen.findByLabelText("Password"), { target: { value: "secret" } });
  fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
  await waitFor(() => expect(queryClient.getQueryData(sessionQuery.queryKey)?.state).toBe("signed_in"));
  expect(address).toBe("/library/7?season=2#episode-3");
});
