import type { ReactNode } from "react";
import { count, plural } from "./text";

interface Props {
  page: number;
  pages: number;
  total: number;
  /** What is counted, such as "title". */
  of: string;
  many?: string;
  /** More about the numbers, such as how many videos these have. */
  children?: ReactNode;
  onTurn: (page: number) => void;
}

export function Pager({ page, pages, total, of, many, children, onTurn }: Props) {
  return (
    <nav className="pager" aria-label="Pages">
      <span>
        {plural(total, of, many)}
        {children}
      </span>
      {pages > 1 && (
        <span className="turn">
          {/* Not `disabled`, which would take the focus from who has just arrived at the end. */}
          <button type="button" aria-disabled={page <= 1} onClick={() => page > 1 && onTurn(page - 1)}>
            Previous
          </button>
          <span>
            {count(page)} of {count(pages)}
          </span>
          <button
            type="button"
            aria-disabled={page >= pages}
            onClick={() => page < pages && onTurn(page + 1)}
          >
            Next
          </button>
        </span>
      )}
    </nav>
  );
}
