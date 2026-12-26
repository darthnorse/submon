import { expect, test } from "vitest";
import type { Progress } from "./api";
import { workingOn } from "./shell";

const idle: Progress = {
  scans: 0,
  waiting: 0,
  probes: 0,
  checks: 0,
  evaluations: 0,
  paused: false,
  running: null,
};
const running = { id: 1, root_id: 1, root_name: "Films", files_seen: 3420 };

test.each<[Partial<Progress>, string | undefined]>([
  [{}, undefined],
  [{ paused: true }, undefined],
  [{ scans: 1, running, probes: 9 }, "Scanning \u2068Films\u2069: 3,420 files"],
  [{ scans: 2 }, "Waiting to scan 2 folders"],
  [{ scans: 1 }, "Waiting to scan 1 folder"],
  [{ probes: 1204, checks: 3 }, "Reading 1,204 videos"],
  [{ waiting: 1 }, "Asking the media server about 1 video"],
  [{ checks: 1 }, "Checking the language of 1 subtitle"],
  [{ evaluations: 12 }, "Updating the coverage of 12 videos"],
  [{ probes: 7, paused: true }, "Paused with 7 videos to read"],
  [{ checks: 7, paused: true }, "Paused with 7 subtitles to check"],
  [{ scans: 1, paused: true }, "Paused with 1 folder to scan"],
  [{ scans: 1, running, paused: true }, "Scanning \u2068Films\u2069: 3,420 files"],
])("%o is told as %s", (values, text) => {
  expect(workingOn({ ...idle, ...values })?.text).toBe(text);
});

test("what screen readers hear does not change with every number", () => {
  const heard = [3420, 3421].map(
    (files_seen) => workingOn({ ...idle, scans: 1, running: { ...running, files_seen } })?.kind,
  );
  expect(heard[0]).toBe("Scanning \u2068Films\u2069");
  expect(heard[1]).toBe(heard[0]);
});
