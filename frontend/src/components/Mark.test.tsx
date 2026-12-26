import { readFileSync } from "node:fs";
import { render } from "@testing-library/react";
import { expect, test } from "vitest";
import { Mark, STATUSES } from "./Mark";

const styles = readFileSync("src/styles.css", "utf8");

test("every status has a text and a shape of its own", () => {
  const marks = STATUSES.map((status) => {
    const { container } = render(<Mark status={status} />);
    const shape = container.querySelector("i");
    expect(shape?.getAttribute("aria-hidden")).toBe("true");
    const look = new RegExp(`\\.${shape?.className} \\{([^}]*)\\}`).exec(styles)?.[1]?.trim();
    expect(look, status).toBeTruthy();
    return { text: container.textContent, look };
  });
  expect(marks).toHaveLength(6);
  expect(new Set(marks.map(({ text }) => text)).size).toBe(6);
  expect(new Set(marks.map(({ look }) => look)).size).toBe(6);
});

test("another text can stand beside the shape", () => {
  const { container } = render(<Mark status="missing" text="Spanish is missing" />);
  expect(container.textContent).toBe("Spanish is missing");
});
