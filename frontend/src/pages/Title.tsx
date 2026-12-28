import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { Link, useParams } from "react-router";
import {
  ApiProblem,
  activityQuery,
  askAgain,
  firstOf,
  forget,
  progressQuery,
  queryClient,
  type Title,
  titleQuery,
} from "../api";
import { TitleEvents } from "../components/EventList";
import { Failure } from "../components/Failure";
import { Heading } from "../components/Heading";
import { useLanes } from "../components/Lanes";
import { type Names, useLanguageNames } from "../components/LanguageTag";
import { Seasons } from "../components/Seasons";
import { numberIn } from "../components/scope";
import { TitleHeader } from "../components/TitleHeader";
import { count } from "../components/text";
import { VideoDetails } from "../components/VideoDetails";

/** How long the page goes on asking after a video was read, and at least once, until its coverage is worked
 * out too. */
const SETTLING = 5_000;
/** After this long without any news it asks less often. */
const PATIENCE = 30_000;
/** While several subtitles are fetched. */
const LEAST_BETWEEN = 10_000;

const isBeingRead = ({ files }: Title) =>
  files.some(
    ({ missing_since, state, subtitles }) =>
      !missing_since && (state === "pending" || subtitles.some((each) => each.state === "pending")),
  );

/** The title, asked for again only while something of it is read or worked out. */
function useTitle(id: number) {
  const readAt = useRef(0);
  const wasRead = useRef(false);
  const seen = useRef<{ data?: Title; since: number }>({ since: 0 });
  const query = titleQuery(id);
  const answer = useQuery({
    ...query,
    refetchInterval: ({ state: { data, dataUpdatedAt } }) => {
      if (!data) return false;
      // The page of a long show is over a megabyte.
      const often = data.kind === "series" ? 10_000 : 2_000;
      if (isBeingRead(data)) {
        wasRead.current = true;
        // The query keeps the same object for as long as nothing in it changes.
        if (data !== seen.current.data) seen.current = { data, since: dataUpdatedAt };
        return dataUpdatedAt - seen.current.since < PATIENCE ? often : 15_000;
      }
      if (wasRead.current) readAt.current = dataUpdatedAt;
      wasRead.current = false;
      return dataUpdatedAt - readAt.current < SETTLING ? often : false;
    },
  });
  return {
    ...answer,
    followOn: () => {
      readAt.current = Date.now();
      forget(progressQuery, { queryKey: ["activity"] });
      return askAgain(query);
    },
  };
}

export default function TitlePage() {
  const id = numberIn(useParams().id ?? "");
  return id ? <Known id={id} /> : <NotThere />;
}

function Known({ id }: { id: number }) {
  const { data: title, error, refetch, followOn } = useTitle(id);
  const names = useLanguageNames();
  const { data: progress } = useQuery(progressQuery);
  const endedAt = progress?.endedAt ?? 0;
  useEffect(() => {
    if (endedAt) forget(titleQuery(id));
  }, [endedAt, id]);
  const subtitles = progress?.subtitles ?? 0;
  const seen = useRef(subtitles);
  useEffect(() => {
    if (seen.current === subtitles) return;
    seen.current = subtitles;
    forget({ queryKey: ["downloads"] });
    // The page of a long show is over a megabyte.
    const { dataUpdatedAt = 0 } = queryClient.getQueryState(titleQuery(id).queryKey) ?? {};
    if (Date.now() - dataUpdatedAt > LEAST_BETWEEN) forget(titleQuery(id));
  }, [subtitles, id]);
  if (error instanceof ApiProblem && error.code === "not_found") return <NotThere />;
  if (error && !title) return <Failure problem={error} onRetry={refetch} />;
  if (!title || !names) return null;
  return (
    <>
      <TitleHeader title={title} names={names} onAsked={followOn} />
      {title.kind === "movie" ? (
        <Movie title={title} names={names} onAsked={followOn} />
      ) : (
        <Seasons title={title} names={names} onAsked={followOn} />
      )}
      <History id={id} names={names} />
    </>
  );
}

function NotThere() {
  return (
    <>
      <Heading>This title is not in the library</Heading>
      <p>
        <Link to="/library">Open the library</Link>
      </p>
    </>
  );
}

interface Props {
  title: Title;
  names: Names;
  onAsked: () => Promise<unknown>;
}

function Movie({ title, names, onAsked }: Props) {
  const { id, files } = title;
  const lanes = useLanes(id, files);
  return files.map((file) => (
    <VideoDetails
      key={file.id}
      file={file}
      names={names}
      lanes={lanes}
      isNamed={files.length > 1}
      onAsked={onAsked}
    />
  ));
}

const MOST_EVENTS = 5;

function History({ id, names }: { id: number; names: Names }) {
  const { data: progress } = useQuery(progressQuery);
  const { data, error, refetch } = useQuery(firstOf(activityQuery({ title: id })));
  const changedAt = progress?.changedAt ?? 0;
  useEffect(() => {
    if (changedAt) forget({ queryKey: ["activity"] });
  }, [changedAt]);
  return (
    <section className="past" aria-labelledby="history">
      <h2 id="history">History</h2>
      {error && !data && <Failure problem={error} onRetry={refetch} />}
      {data?.total === 0 && <p>Nothing has changed yet.</p>}
      {data && data.total > 0 && <TitleEvents events={data.items.slice(0, MOST_EVENTS)} names={names} />}
      {data && data.total > MOST_EVENTS && (
        <p>
          <Link to={`/activity?tab=history&title=${id}`}>All {count(data.total)}</Link>
        </p>
      )}
    </section>
  );
}
