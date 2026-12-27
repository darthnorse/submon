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
