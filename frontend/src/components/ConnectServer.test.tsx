import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import type { Server } from "../api";
import { type Answers, later, page, refusal, serve, show } from "../test-api";
import { ConnectServer } from "./ConnectServer";

const server = {
  id: 1,
  kind: "jellyfin",
  name: "Living room",
  address: "http://nas:8096",
  roots: 0,
  roots_to_link: [],
} as unknown as Server;

const choose = (name: string) => fireEvent.click(screen.getByRole("radio", { name }));
const type = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label, { selector: "input:not([type=radio])" }), {
    target: { value },
  });
const press = (name: string) => fireEvent.click(screen.getByRole("button", { name }));

function withToken(answers: Answers, onConnected = vi.fn(), connected?: Server) {
  serve({ "GET /servers": () => page(server), ...answers });
  const shown = show(<ConnectServer server={connected} onConnected={onConnected} />);
  choose("Jellyfin");
  choose("API key");
  type("Address", "nas");
  type("API key", "secret");
  press("Connect");
  return { ...shown, onConnected };
}

const ready = {
  state: "ready",
  servers: [{ server_id: "s1", name: "Living room", owned: true }],
};

test("a sign-in that is over for Connect starts anew with a new code", async () => {
  let started = 0;
  serve({
    "POST /servers/plex/sign-in": () => {
      started += 1;
      return [201, { id: `sign-in-${started}`, code: `AB0${started}`, window: null }];
    },
    "GET /servers/plex/sign-in/sign-in-1": () => [200, ready],
    "GET /servers/plex/sign-in/sign-in-2": () => [200, { state: "waiting", servers: [] }],
    "POST /servers/plex/choose": () => refusal(404, "not_found", "This sign-in is over."),
  });
  show(<ConnectServer onConnected={vi.fn()} />);
  choose("Plex");
  choose("Code for plex.tv/link");
  press("Get a code");
  fireEvent.click(await screen.findByRole("button", { name: "Connect" }));
  expect((await screen.findByRole("alert")).textContent).toContain("This sign-in is over.");
  press("Start again");
  expect((await screen.findByLabelText("Code")).textContent).toBe("AB02");
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a refused choice does not follow into the next sign-in", async () => {
  let started = 0;
  const signIn = () => [200, ready] as [number, unknown];
  serve({
    "POST /servers/plex/sign-in": () => {
      started += 1;
      return [201, { id: `sign-in-${started}`, code: `AB0${started}`, window: null }];
    },
    "GET /servers/plex/sign-in/sign-in-1": signIn,
    "GET /servers/plex/sign-in/sign-in-2": signIn,
    "POST /servers/plex/choose": () => refusal(424, "refused", "Plex did not accept this."),
  });
  show(<ConnectServer onConnected={vi.fn()} />);
  choose("Plex");
  choose("Code for plex.tv/link");
  press("Get a code");
  fireEvent.click(await screen.findByRole("button", { name: "Connect" }));
  await screen.findByRole("alert");
  press("Start again");
  await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  await screen.findByRole("button", { name: "Connect" });
  expect(started).toBe(2);
  expect(screen.queryByRole("alert")).toBeNull();
});

test.each(["leaving the step", "choosing another way"])("the window of Plex closes when %s", async (what) => {
  const popup = { closed: false, close: vi.fn(), location: { href: "" } };
  vi.stubGlobal("open", () => popup);
  serve({
    "POST /servers/plex/sign-in": () => [201, { id: "a", code: null, window: "https://app.plex.tv/x" }],
    "GET /servers/plex/sign-in/a": () => [200, { state: "waiting", servers: [] }],
  });
  const { unmount } = show(<ConnectServer onConnected={vi.fn()} />);
  choose("Plex");
  press("Sign in with Plex");
  await screen.findByText(/Waiting for you/);
  expect(popup.location.href).toBe("https://app.plex.tv/x");
  expect(popup.close).not.toHaveBeenCalled();
  if (what === "leaving the step") unmount();
  else choose("Address and token");
  expect(popup.close).toHaveBeenCalled();
});

test("a step that was left is not gone on from", async () => {
  const { answer, give } = later();
  const { onConnected, unmount } = withToken({ "POST /servers": () => answer });
  unmount();
  await act(async () => give([201, server]));
  await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
  expect(onConnected).not.toHaveBeenCalled();
});

test("a connection that works goes on", async () => {
  const { onConnected } = withToken({ "POST /servers": () => [201, server] });
  await waitFor(() => expect(onConnected).toHaveBeenCalledWith(server));
});

test.each([
  ["way", "User name and password"],
  ["kind", "Emby"],
])("a late refusal of another %s is not shown", async (_, other) => {
  const { answer, give } = later();
  withToken({ "POST /servers": () => answer });
  choose(other);
  await act(async () => give(refusal(424, "unreachable", "nas could not be reached.")));
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "Connect" }).getAttribute("aria-disabled")).toBeNull(),
  );
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a late question about another server is not asked either", async () => {
  const { answer, give } = later();
  withToken({ "PUT /servers/1": () => answer }, vi.fn(), server);
  choose("Emby");
  await act(async () => give(refusal(409, "another_server", "This is another server.")));
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "Connect" }).getAttribute("aria-disabled")).toBeNull(),
  );
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("a sign-in that starts again while Connect runs is not over when the late answer says so", async () => {
  const { answer, give } = later();
  let started = 0;
  serve({
    "POST /servers/plex/sign-in": () => {
      started += 1;
      return [201, { id: `sign-in-${started}`, code: `AB0${started}`, window: null }];
    },
    "GET /servers/plex/sign-in/sign-in-1": () => [200, ready],
    "GET /servers/plex/sign-in/sign-in-2": () => [200, { state: "waiting", servers: [] }],
    "POST /servers/plex/choose": () => answer,
  });
  show(<ConnectServer onConnected={vi.fn()} />);
  choose("Plex");
  choose("Code for plex.tv/link");
  press("Get a code");
  fireEvent.click(await screen.findByRole("button", { name: "Connect" }));
  press("Start again");
  await screen.findByLabelText("Code");
  await act(async () => give(refusal(404, "not_found", "This sign-in is over.")));
  await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
  expect(screen.getByLabelText("Code").textContent).toBe("AB02");
  expect(screen.queryByRole("alert")).toBeNull();
});

test("the window of a sign-in that is over closes when another one starts", async () => {
  const popups = [1, 2].map(() => ({ closed: false, close: vi.fn(), location: { href: "" } }));
  let opened = 0;
  vi.stubGlobal("open", () => popups[opened++]);
  let started = 0;
  serve({
    "POST /servers/plex/sign-in": () => {
      started += 1;
      return [201, { id: `sign-in-${started}`, code: null, window: "https://app.plex.tv/x" }];
    },
    "GET /servers/plex/sign-in/sign-in-1": () => refusal(410, "expired", "The time to sign in is over."),
    "GET /servers/plex/sign-in/sign-in-2": () => [200, { state: "waiting", servers: [] }],
  });
  show(<ConnectServer onConnected={vi.fn()} />);
  choose("Plex");
  press("Sign in with Plex");
  fireEvent.click(await screen.findByRole("button", { name: "Start again" }));
  await screen.findByText(/Waiting for you/);
  expect(popups[0]?.close).toHaveBeenCalled();
  expect(popups[1]?.close).not.toHaveBeenCalled();
});
