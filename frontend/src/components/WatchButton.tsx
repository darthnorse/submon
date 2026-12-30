import { useQuery } from "@tanstack/react-query";
import { profilesQuery, type Title } from "../api";
import { Button } from "./Button";
import type { Names } from "./LanguageTag";
import { type RowSubject, watchableOf } from "./rowActions";
import { isolated } from "./text";
import { useWatch } from "./Watch";

interface Props {
  subject: RowSubject;
  title: Title;
  names: Names;
}

/** Opens a movie or an episode with a choice of its subtitles, if it has one that can be shown. */
export function WatchButton({ subject, title, names }: Props) {
  const { data: profiles } = useQuery(profilesQuery);
  const open = useWatch();
  if (!profiles) return null;
  const { watch, first } = watchableOf(subject, title, profiles, names);
  if (watch.length === 0) return null;
  const { name } = subject;
  return (
    <Button onClick={() => open({ kind: "choice", name, watchable: watch, first })}>
      Watch <span className="hidden">{isolated(name)}</span>
    </Button>
  );
}
