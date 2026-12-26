import { expect, test } from "vitest";
import type { Profile, Root, Server } from "../api";
import { nextStep } from "./Setup";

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
