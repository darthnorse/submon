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
