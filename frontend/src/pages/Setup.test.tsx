import { fireEvent, screen, within } from "@testing-library/react";
import { Route, Routes } from "react-router";
import { expect, test } from "vitest";
import { type Profile, type Progress, queryClient, type Root, type Server, sessionQuery } from "../api";
import { type Answers, later, page, refusal, serve, show } from "../test-api";
import Setup, { missingStep, nextStep, readingState } from "./Setup";

const server = { id: 1 } as Server;
const root = { id: 1 } as Root;
const untouched = { version: 1 } as Profile;
const saved = { version: 2 } as Profile;

test.each([
  ["nothing is there", [], [], untouched, "server"],
  ["a server is connected", [server], [], untouched, "libraries"],
  ["languages were saved without a server", [], [], saved, "server"],
  ["a folder was added", [server], [root], untouched, "languages"],
  ["everything is there", [server], [root], saved, null],
] as const)("when %s", (_, servers, roots, profile, step) => {
  expect(nextStep([...servers], [...roots], profile)).toBe(step);
});

test("only a missing server or library keeps SubMon from opening", () => {
  expect(missingStep([], [])).toBe("server");
  expect(missingStep([server], [])).toBe("libraries");
  expect(missingStep([server], [root])).toBeNull();
});

const idle: Progress = {
  scans: 0,
  waiting: 0,
  probes: 0,
  checks: 0,
  evaluations: 0,
  paused: false,
  running: null,
};
const running = { id: 1, root_id: 1, root_name: "Films", files_seen: 5 };
const scanned = (state: string) => ({ ...root, scan: { state } }) as Root;
const read = scanned("done");

test.each([
  ["all is read", {}, [read], /^Everything is read/],
  ["there are videos to read", { probes: 3 }, [read], /is reading your files/],
  ["it is paused", { probes: 3, paused: true }, [read], /^SubMon is paused/],
  ["a scan ends while it is paused", { scans: 1, paused: true, running }, [read], /is reading your files/],
  ["it is paused with nothing to do", { paused: true }, [read], /^Everything is read/],
  ["a scan failed", {}, [read, scanned("failed")], /^Not every folder/],
  ["a scan waits for the owner", {}, [scanned("needs_confirmation")], /^Not every folder/],
  ["a folder was never scanned", {}, [root], /^Not every folder/],
  ["the disk of a folder is away", {}, [{ ...read, health_message: "Not mounted." }], /^Not every folder/],
  ["the media server is away", { waiting: 3 }, [read], /media server/],
  ["the scan has just begun", {}, [scanned("queued")], /is reading your files/],
])("when %s, the last page says so", (_, values, roots, text) => {
  expect(readingState({ ...idle, ...values }, roots as Root[])).toMatch(text);
});

test("the last page tells when the progress cannot be asked for", async () => {
  let works = false;
  const answers: Answers = {
    "GET /servers": () => page(server),
    "GET /roots": () => page({ ...read, name: "Films", path: "/media/films", videos: 3 }),
    "GET /profiles": () => page({ ...saved, rules: [] }),
    "GET /languages": () => page(),
    "GET /progress": () => (works ? [200, idle] : refusal(500, "internal_error", "Something went wrong.")),
  };
  serve(answers);
  queryClient.setQueryData(sessionQuery.queryKey, { state: "signed_in" });
  show(
    <Routes>
      <Route path="/setup/:step?" element={<Setup />} />
    </Routes>,
    "/setup/done",
  );
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toContain("Something went wrong.");
  works = true;
  fireEvent.click(within(alert).getByRole("button", { name: "Try again" }));
  expect(await screen.findByText("Everything is read.")).toBeTruthy();
});

test("the button that changes the server says that it waits", async () => {
  const { answer, give } = later();
  const connected = { ...server, kind: "jellyfin", name: "Living room", address: "http://nas:8096" };
  let asked = 0;
  serve({
    "GET /servers": () => {
      asked += 1;
      return asked === 1 ? page(connected) : answer;
    },
    "GET /roots": () => page(),
    "GET /profiles": () => page({ ...saved, rules: [] }),
    "GET /languages": () => page(),
  });
  queryClient.setQueryData(sessionQuery.queryKey, { state: "signed_in" });
  show(
    <Routes>
      <Route path="/setup/:step?" element={<Setup />} />
    </Routes>,
    "/setup/server",
  );
  fireEvent.click(await screen.findByRole("button", { name: "Connect again or change it" }));
  expect((await screen.findByRole("button", { name: "Opening…" })).getAttribute("aria-disabled")).toBe(
    "true",
  );
  give(page(connected));
  expect(await screen.findByRole("button", { name: "Connect" })).toBeTruthy();
});
