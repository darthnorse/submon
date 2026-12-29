import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { expect, test } from "vitest";
import type { Gaps } from "../api";
import {
  type Answers,
  batch,
  idle,
  openSubtitles,
  page,
  refusal,
  serve,
  show,
  signedIn,
  subDl,
  subVault,
} from "../test-api";
import { GetMissing } from "./GetMissing";

const gaps = (values: Partial<Gaps> = {}): [number, Gaps] => [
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
const language = (code: string, name: string) => ({ code, name, variants: [], files: 1 });

async function ask(more: Answers = {}) {
  const sent = serve({
    "GET /languages": () => page(language("sv", "Swedish"), language("da", "Danish")),
    "GET /progress": () => [200, idle],
    "GET /providers": () => page(signedIn()),
    "GET /providers/opensubtitlescom/allowance": () => [200, { left: 978, limit: 1000, resets_at: null }],
    "POST /batches/preview": () => gaps(),
    "POST /batches": () => [202, batch({}, { waiting: 12 })],
    ...more,
  });
  show(<GetMissing titles={[4]} of="Show" />);
  fireEvent.click(screen.getByRole("button", { name: "Get missing subtitles of Show" }));
  const dialog = await screen.findByRole("dialog", { name: "Get missing subtitles of Show?" });
  await waitFor(() => expect(dialog.textContent).not.toContain("Working it out"));
  return { sent, dialog: within(dialog), text: () => dialog.textContent };
}
const start = () => screen.queryByRole("button", { name: /^Get subtitles/ });

test("it says how many downloads that is and how many are left, before anything begins", async () => {
  const { sent, dialog, text } = await ask();
  expect(dialog.getByRole<HTMLInputElement>("checkbox", { name: /Swedish/ }).checked).toBe(true);
  expect(dialog.getByRole<HTMLInputElement>("checkbox", { name: /Danish.*optional/ }).checked).toBe(false);
  expect(text()).toContain("This uses about 12 downloads, and at most 60:");
  await dialog.findByText(/978 of 1,000 downloads left/);
  fireEvent.click(dialog.getByRole("checkbox", { name: /Danish/ }));
  expect(text()).toContain("about 42 downloads, and at most 210:");
  expect(sent.map(({ path }) => path)).toEqual(["/batches/preview"]);
  fireEvent.click(start() as HTMLElement);
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(sent.at(-1)).toEqual({
    method: "POST",
    path: "/batches",
    body: { titles: [4], season: null, languages: ["sv", "da"], most: 42 },
  });
  const link = screen.getByRole("link", { name: "See how far it is" });
  expect(link.closest("[role=status]")?.textContent).toContain("looking for 12 missing subtitles");
});

test("without a language nothing can begin", async () => {
  const { sent, dialog, text } = await ask();
  fireEvent.click(dialog.getByRole("checkbox", { name: /Swedish/ }));
  expect(text()).toContain("Choose at least one language.");
  expect(start()?.getAttribute("aria-disabled")).toBe("true");
  fireEvent.click(start() as HTMLElement);
  expect(sent.map(({ path }) => path)).toEqual(["/batches/preview"]);
});

test("when all are optional none is ticked, and the owner chooses", async () => {
  const { text, dialog } = await ask({
    "POST /batches/preview": () => gaps({ languages: [{ language: "da", missing: 1, required: false }] }),
  });
  expect(text()).toContain("Choose at least one language.");
  fireEvent.click(dialog.getByRole("checkbox", { name: /Danish/ }));
  expect(text()).toContain("This uses about 1 download, and at most 5:");
});

test("when too few are left it says that it waits and goes on", async () => {
  const tomorrow = new Date(Date.now() + 86_400_000).toISOString();
  const { dialog } = await ask({
    "GET /providers/opensubtitlescom/allowance": () => [200, { left: 5, limit: 20, resets_at: tomorrow }],
  });
  const said = await dialog.findByText(/When they are used up SubMon waits for new ones, .* and goes on/);
  expect(said.textContent).toMatch(/at \d\d:\d\d, and goes on by itself\.$/);
});

test("an allowance that cannot be read is said to be unknown, and keeps nobody from beginning", async () => {
  const { dialog } = await ask({
    "GET /providers/opensubtitlescom/allowance": () => refusal(503, "transient", "No answer."),
  });
  await dialog.findByText(/could not find out how many you have left/);
  expect(start()?.getAttribute("aria-disabled")).toBeNull();
});

test("what is left out is told, with the way to change it", async () => {
  const { dialog, text } = await ask({
    "POST /batches/preview": () => gaps({ not_allowed: 8, under_way: 1 }),
  });
  expect(text()).toContain("8 more are missing in library folders where SubMon may not save.");
  expect(text()).toContain("1 more is being fetched already, or waits for your answer.");
  expect(dialog.getByRole("link", { name: "Allow it" }).getAttribute("href")).toBe("/settings/libraries");
});

test("when nothing can be fetched there is no button to begin", async () => {
  const { text } = await ask({ "POST /batches/preview": () => gaps({ languages: [], not_allowed: 8 }) });
  expect(text()).toContain("There is nothing that SubMon can get now.");
  expect(text()).toContain("8 are missing in library folders");
  expect(start()).toBeNull();
});

test("while no site is on the dialog leads to where one is turned on", async () => {
  const { dialog } = await ask({
    "GET /providers": () => page(openSubtitles(), subVault()),
  });
  expect(dialog.getByRole("link", { name: "Turn one on" }).getAttribute("href")).toBe("/settings/providers");
  expect(start()).toBeNull();
});

test("when more is missing by now nothing begins, and the new number is shown", async () => {
  let missing = 12;
  const { dialog, text } = await ask({
    "POST /batches/preview": () => gaps({ languages: [{ language: "sv", missing, required: true }] }),
    "POST /batches": () => {
      missing = 13;
      return refusal(409, "more_missing", "More is missing by now than was shown.");
    },
  });
  fireEvent.click(start() as HTMLElement);
  await dialog.findByText(/More is missing by now/);
  await waitFor(() => expect(text()).toContain("about 13 downloads"));
});

test("with several sites each says what is left, and SubMon goes on where there is more", async () => {
  const other = { id: "other", name: "Other" };
  const { dialog, text } = await ask({
    "GET /providers": () =>
      page(
        signedIn(),
        signedIn(other),
        subDl({ is_on: true }),
        subVault({ is_on: true }),
        signedIn({ ...other, id: "x", problem: "auth" }),
      ),
    "GET /providers/opensubtitlescom/allowance": () => [200, { left: 3, limit: 20, resets_at: null }],
    "GET /providers/other/allowance": () => [200, { left: 4, limit: null, resets_at: null }],
  });
  await dialog.findByText(/When they are used up SubMon goes on with the other sites/);
  expect(text()).toContain("OpenSubtitles.com says that you have 3 of 20 downloads left.");
  expect(text()).toContain("Other says that you have 4 downloads left.");
  expect(text()).toContain("SubDL does not say how many are left.");
  expect(text()).not.toContain("SubVault");
  expect(text()).not.toContain("could not find out");
});

test("a site without a limit needs no word about what is left", async () => {
  const { text } = await ask({ "GET /providers": () => page(subVault({ is_on: true })) });
  expect(text()).toContain("This uses about 12 downloads, and at most 60:");
  expect(text()).not.toMatch(/left|used up/);
});

test("a site that has only series is no help for films", async () => {
  const { dialog, text } = await ask({
    "GET /providers": () => page(signedIn(), subVault({ is_on: true })),
    "GET /providers/opensubtitlescom/allowance": () => [200, { left: 5, limit: 20, resets_at: null }],
    "POST /batches/preview": () => gaps({ media: ["movie"] }),
  });
  await dialog.findByText(/When they are used up SubMon waits until OpenSubtitles\.com allows more/);
  expect(text()).not.toContain("other sites");
});
