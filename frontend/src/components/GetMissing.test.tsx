import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { expect, test } from "vitest";
import type { Batch, Gaps } from "../api";
import { type Answers, idle, page, refusal, serve, show } from "../test-api";
import { GetMissing } from "./GetMissing";

const batch: Batch = {
  id: 7,
  title_id: 4,
  name: "Show",
  season: null,
  titles: 1,
  asked_at: "2026-12-28T01:00:00Z",
  counts: { waiting: 12, working: 0, for_you: 0, saved: 0, not_saved: 0 },
  held_by: null,
  retry_at: null,
};
const gaps = (values: Partial<Gaps> = {}): [number, Gaps] => [
  200,
  {
    languages: [
      { language: "sv", missing: 12, required: true },
      { language: "da", missing: 30, required: false },
    ],
    not_allowed: 0,
    under_way: 0,
    ...values,
  },
];
const language = (code: string, name: string) => ({ code, name, variants: [], files: 1 });

async function ask(more: Answers = {}) {
  const sent = serve({
    "GET /languages": () => page(language("sv", "Swedish"), language("da", "Danish")),
    "GET /progress": () => [200, idle],
    "GET /providers/opensubtitles": () => [200, { problem: null, user_name: "ann", vip: false }],
    "GET /providers/opensubtitles/allowance": () => [200, { left: 978, limit: 1000, resets_at: null }],
    "POST /batches/preview": () => gaps(),
    "POST /batches": () => [202, batch],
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
  expect(text()).toContain("This uses at most 12 downloads.");
  await dialog.findByText(/978 of 1,000 downloads left/);
  fireEvent.click(dialog.getByRole("checkbox", { name: /Danish/ }));
  expect(text()).toContain("at most 42 downloads");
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

test("when all are optional they are all ticked", async () => {
  const { text } = await ask({
    "POST /batches/preview": () => gaps({ languages: [{ language: "da", missing: 1, required: false }] }),
  });
  expect(text()).toContain("This uses at most 1 download.");
});

test("when too few are left it says that it waits and goes on", async () => {
  const tomorrow = new Date(Date.now() + 86_400_000).toISOString();
  const { dialog } = await ask({
    "GET /providers/opensubtitles/allowance": () => [200, { left: 5, limit: 20, resets_at: tomorrow }],
  });
  const said = await dialog.findByText(/When they are used up SubMon waits for new ones, .* and goes on/);
  expect(said.textContent).toMatch(/at \d\d:\d\d, and goes on by itself\.$/);
});

test("an allowance that cannot be read is said to be unknown, and keeps nobody from beginning", async () => {
  const { dialog } = await ask({
    "GET /providers/opensubtitles/allowance": () => refusal(503, "transient", "No answer."),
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

test("without an account the dialog leads to where it is entered", async () => {
  const { dialog } = await ask({
    "GET /providers/opensubtitles": () => [200, { problem: null, user_name: null, vip: false }],
  });
  expect(dialog.getByRole("link", { name: "Add your account" }).getAttribute("href")).toBe(
    "/settings/providers",
  );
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
  await waitFor(() => expect(text()).toContain("at most 13 downloads"));
});
