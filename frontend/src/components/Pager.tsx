import { count, plural } from "./text";

interface Props {
  page: number;
  pages: number;
  total: number;
  /** What is counted, such as "title". */
  of: string;
  many?: string;
  onTurn: (page: number) => void;
}

export function Pager({ page, pages, total, of, many, onTurn }: Props) {
  return (
    <nav className="pager" aria-label="Pages">
      <span>{plural(total, of, many)}</span>
      {pages > 1 && (
        <span className="turn">
          <button type="button" disabled={page <= 1} onClick={() => onTurn(page - 1)}>
            Previous
          </button>
          <span>
            {count(page)} of {count(pages)}
          </span>
          <button type="button" disabled={page >= pages} onClick={() => onTurn(page + 1)}>
            Next
          </button>
        </span>
      )}
    </nav>
  );
}
