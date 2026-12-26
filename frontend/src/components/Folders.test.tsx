import { QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import {
  type FolderCheck,
  type Library,
  type LibraryFolder,
  librariesQuery,
  queryClient,
  type Root,
  rootsQuery,
  type Server,
} from "../api";
import { Folders } from "./Folders";

const server = { id: 1, name: "Living room", roots_to_link: [] } as unknown as Server;
const check = (path: string, values: Partial<FolderCheck> = {}): FolderCheck => ({
  path,
  confirmed: true,
  problem: null,
  sampled: 40,
  found: 40,
  examples: [],
  ...values,
});
const folder = (name: string, values: Partial<LibraryFolder> = {}): LibraryFolder => ({
  server_folder: `/data/${name}`,
  root_id: null,
  sampled: 40,
  problem: null,
  suggestion: check(`/media/${name}`),
  ...values,
});
const library = (name: string, folders: LibraryFolder[], values: Partial<Library> = {}): Library => ({
  id: name,
  name,
  kind: "movie",
  problem: null,
  folders,
  ...values,
});

type Sent = { method: string; path: string; body: Record<string, unknown> };

function show(libraries: Library[], answer: (sent: Sent) => [number, unknown], connected = server) {
  const sent: Sent[] = [];
  vi.stubGlobal("fetch", async (request: Request) => {
    const path = new URL(request.url).pathname.replace("/api/v1", "");
    if (request.method === "GET") return Response.json({ items: [], total: 0, page: 1, pages: 1 });
    const asked = { method: request.method, path, body: await request.json() };
    sent.push(asked);
    const [status, body] = answer(asked);
    return Response.json(body, { status });
  });
  queryClient.clear();
  queryClient.setQueryData(librariesQuery(1).queryKey, libraries);
  queryClient.setQueryData(rootsQuery.queryKey, []);
  render(
    <QueryClientProvider client={queryClient}>
      <Folders server={connected} />
    </QueryClientProvider>,
  );
  return sent;
}

const refusal = (code: string, message: string) => ({
  error: { code, message, retryable: false, correlation_id: "c" },
});
let id = 0;
const added = ({ body }: Sent): [number, Partial<Root>] => {
  id += 1;
  return [201, { id, path: body.path as string }];
};
const row = (name: string) => within(screen.getByRole("group", { name: `/data/${name}` }));

test("folders are added one after another, and one that fails stops no other", async () => {
  const sent = show([library("Films", [folder("a"), folder("b"), folder("c")])], (asked) =>
    asked.body.path === "/media/b" ? [409, refusal("empty", "This folder is empty.")] : added(asked),
  );
  fireEvent.click(screen.getByRole("button", { name: "Add 3 folders" }));
  await waitFor(() =>
    expect(sent.map(({ body }) => body.path)).toEqual(["/media/a", "/media/b", "/media/c"]),
  );
  expect(await row("a").findByText(/^Added/)).toBeTruthy();
  expect(await row("c").findByText(/^Added/)).toBeTruthy();
  expect((await row("b").findByRole("alert")).textContent).toContain("This folder is empty.");
  expect(sent.every(({ body }) => body.confirm === false)).toBe(true);
  expect(await screen.findByRole("button", { name: "Add 1 folder" })).toBeTruthy();
});

test("a folder that could not be checked needs an explicit yes", async () => {
  const unsure = check("/media/a", { confirmed: false, problem: "few_compared", sampled: 3, found: 3 });
  const sent = show([library("Films", [folder("a", { suggestion: unsure })])], added);
  expect(row("a").getByText(/could not be checked/)).toBeTruthy();
  const box = row("a").getByRole<HTMLInputElement>("checkbox", { name: "Add it anyway" });
  expect(box.checked).toBe(false);
  expect(screen.queryByRole("button", { name: /^Add \d/ })).toBeNull();
  fireEvent.click(box);
  fireEvent.click(screen.getByRole("button", { name: "Add 1 folder" }));
  await waitFor(() => expect(sent[0]?.body).toMatchObject({ path: "/media/a", confirm: true }));
});

test("a changed path is checked before it can be added", async () => {
  const lost = folder("a", { problem: "not_found", suggestion: null });
  const sent = show([library("Films", [lost, folder("b")])], (asked) =>
    asked.path === "/roots/check"
      ? [200, check("/films", { found: 38, examples: ["Heat/Heat.mkv"] })]
      : added(asked),
  );
  expect(row("a").getByRole<HTMLInputElement>("checkbox").disabled).toBe(true);
  fireEvent.change(row("a").getByLabelText("In SubMon"), { target: { value: "/films" } });
  fireEvent.click(row("a").getByRole("button", { name: "Check" }));
  expect(await row("a").findByText("38 of 40 videos found")).toBeTruthy();
  expect(row("a").getByText(/Heat\/Heat\.mkv/)).toBeTruthy();
  expect(row("a").getByRole<HTMLInputElement>("checkbox").checked).toBe(true);
  fireEvent.change(row("a").getByLabelText("In SubMon"), { target: { value: "/other" } });
  expect(row("a").getByRole<HTMLInputElement>("checkbox").disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Add 1 folder" }));
  await waitFor(() => expect(sent.at(-1)?.body.path).toBe("/media/b"));
});

test("a root that needs its library again is linked, not added a second time", async () => {
  const roots_to_link = [{ id: 7, name: "Films", path: "/media/a", kind: "movie" as const }];
  const sent = show([library("Films", [folder("a")])], () => [200, { id: 7, path: "/media/a" }], {
    ...server,
    roots_to_link,
  });
  fireEvent.click(screen.getByRole("button", { name: "Add 1 folder" }));
  await waitFor(() =>
    expect(sent).toEqual([
      {
        method: "PATCH",
        path: "/roots/7",
        body: { link: { library_id: "Films", server_folder: "/data/a" }, confirm: false },
      },
    ]),
  );
});

test("libraries that SubMon does not read are named with the reason", () => {
  show(
    [
      library("Everything", [], { id: null, kind: null, problem: "mixed" }),
      library("Music", [], { id: null, kind: null, problem: "other_kind" }),
    ],
    added,
  );
  expect(screen.getByText("Everything").closest("li")?.textContent).toMatch(
    /movies and series in one library/i,
  );
  expect(screen.getByText("Music").closest("li")?.textContent).toMatch(/neither movies nor series/i);
});

test("when nothing was found, it says how folders get into SubMon", () => {
  show([library("Films", [folder("a", { problem: "not_found", suggestion: null })])], added);
  expect(screen.getByText(/have to be mounted/).textContent).toContain("/data/a");
});
