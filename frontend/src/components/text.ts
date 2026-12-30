export const count = (value: number) => value.toLocaleString("en-US");

export const plural = (value: number, one: string, many = `${one}s`) =>
  `${count(value)} ${value === 1 ? one : many}`;

/** For searching: "Bokmål" is found by "bokmal". */
export const folded = (text: string) =>
  text
    .normalize("NFD")
    .replace(/\p{Mark}/gu, "")
    .toLowerCase()
    .trim();

/** Of a guess, so in whole weeks or months once there are some. */
export function roughly(days: number) {
  if (days <= 1) return "about a day";
  if (days < 14) return `about ${days} days`;
  return days < 60 ? `about ${Math.round(days / 7)} weeks` : `about ${count(Math.round(days / 30))} months`;
}

/** What `<bdi>` does, for plain text: a Hebrew or Arabic name would otherwise reorder what follows it. */
export const isolated = (name: string) => `\u2068${name}\u2069`;

const CLOCK = { hour: "2-digit", minute: "2-digit" } as const;
const DAY = { day: "numeric", month: "long", year: "numeric" } as const;

/** With 24 hours, as the nightly scan is named "04:00" too. */
export function when(time: string, now = new Date()) {
  const day = (date: Date) => date.toLocaleDateString("en-GB", DAY);
  const at = new Date(time);
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  const name = day(at) === day(now) ? "today" : day(at) === day(yesterday) ? "yesterday" : day(at);
  return `${name} at ${at.toLocaleTimeString("en-GB", CLOCK)}`;
}

/** The time of an event that stands under `day`. The day of the server can be another one than here. */
export function timeOn(day: string, time: string) {
  const at = new Date(time);
  const clock = at.toLocaleTimeString("en-GB", CLOCK);
  const here = at.toLocaleDateString("sv-SE");
  return here === day
    ? clock
    : `${at.toLocaleDateString("en-GB", { day: "numeric", month: "long" })}, ${clock}`;
}

/** Of a day as the API gives it, such as 2026-12-26, whatever the time zone. */
export const dayName = (day: string, options: Intl.DateTimeFormatOptions = { weekday: "long", ...DAY }) =>
  new Date(`${day}T00:00:00Z`).toLocaleDateString("en-GB", { ...options, timeZone: "UTC" });

/** As a file manager shows it. */
export function size(bytes: number) {
  const units = ["bytes", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let unit = 0;
  while (value >= 999.5 && unit < units.length - 1) {
    value /= 1000;
    unit += 1;
  }
  const digits = unit > 0 && value < 9.95 ? 1 : 0;
  return `${value.toFixed(digits)} ${units[unit]}`;
}

export function runningTime(seconds: number) {
  if (Math.round(seconds) < 60) return `${Math.round(seconds)} s`;
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min`;
  const rest = minutes % 60;
  return `${Math.floor(minutes / 60)} h${rest ? ` ${rest} min` : ""}`;
}

/** A place in a video, such as 1:02:09. */
export function clock(seconds: number) {
  const whole = Math.round(seconds);
  const [hours, minutes, rest] = [Math.floor(whole / 3600), Math.floor(whole / 60) % 60, whole % 60];
  const padded = (value: number) => String(value).padStart(2, "0");
  return hours ? `${hours}:${padded(minutes)}:${padded(rest)}` : `${minutes}:${padded(rest)}`;
}

/** The folder and the name of a path as the API gives it. */
export function parted(path: string): [folder: string, name: string] {
  const slash = path.lastIndexOf("/");
  return [path.slice(0, Math.max(slash, 0)), path.slice(slash + 1)];
}
