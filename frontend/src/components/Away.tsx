import { Link } from "react-router";
import type { MediaKind, Root } from "../api";
import { ROOT_PROBLEMS } from "./reasons";

/** The folders of these videos that are not there now. */
export function Away({ roots, kind }: { roots: Root[] | undefined; kind: MediaKind }) {
  const away = roots?.filter((root) => root.kind === kind && root.health !== "ok") ?? [];
  return away.map((root) => (
    <p className="notice" key={root.id}>
      <bdi>{root.name}</bdi> {root.health !== "ok" && ROOT_PROBLEMS[root.health]}, so SubMon cannot say which
      subtitles its videos have. <Link to={`/settings/libraries/${root.id}`}>Its settings</Link>
    </p>
  ));
}
