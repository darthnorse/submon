import { Link } from "react-router";
import { repairOf } from "./reasons";

/** The way to the settings where a problem can be put right, if there is one. */
export function Repair({ code }: { code: string | null }) {
  const repair = code === null ? undefined : repairOf(code);
  return (
    repair && (
      <p>
        <Link to={repair[0]}>{repair[1]}</Link>
      </p>
    )
  );
}
