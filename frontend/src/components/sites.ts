import type { Provider } from "../api";
import { whyNotSaved } from "./reasons";
import { count, plural } from "./text";

export const isUsable = ({ is_on, problem }: Provider) => is_on && problem === null;

export interface Obstacle {
  text: string;
  to: string;
  link: string;
}

/** What keeps SubMon from searching at any site, with the setting that changes it. */
export function siteObstacle(sites: Provider[] | undefined): Obstacle | null {
  if (!sites || sites.some(isUsable)) return null;
  const to = "/settings/providers";
  const refused = sites.find(({ is_on }) => is_on);
  if (refused?.problem)
    return { text: whyNotSaved(refused.problem, null, refused.name), to, link: "Subtitle providers" };
  return { text: "SubMon can search subtitle sites for what is missing.", to, link: "Turn one on" };
}

export interface Left {
  name: string;
  left: number;
  limit: number | null;
}

export function allowance(sites: Left[]): string {
  const said = sites.map(({ name, left, limit }) => {
    const downloads =
      limit === null ? plural(left, "download") : `${count(left)} of ${plural(limit, "download")}`;
    return `${name} says that you have ${downloads} left.`;
  });
  if (sites.some(({ left }) => left === 0))
    said.push(
      "Other apps that use your account, such as Bazarr, count too. The number can be wrong, so you can still try.",
    );
  return said.join(" ");
}
