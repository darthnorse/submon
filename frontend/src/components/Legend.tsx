import { Mark, type Status } from "./Mark";

export function Legend({ statuses }: { statuses: readonly Status[] }) {
  return (
    <ul className="legend" aria-label="Legend">
      {statuses.map((status) => (
        <li key={status}>
          <Mark status={status} />
        </li>
      ))}
    </ul>
  );
}
