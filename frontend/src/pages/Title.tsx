import { useQuery } from "@tanstack/react-query";
import { useRef } from "react";
import { Link, useParams } from "react-router";
import { ApiProblem, askAgain, lanesQuery, profilesQuery, type Title, titleQuery } from "../api";
import { Failure } from "../components/Failure";
import { FileState } from "../components/FileState";
import { Heading } from "../components/Heading";
import { LanguageTags, type Names, useLanguageNames } from "../components/LanguageTag";
import { Legend } from "../components/Legend";
import { STATUSES } from "../components/Mark";
import { Path } from "../components/Path";
import { whyNoLanguages } from "../components/reasons";
import { TitleHeader } from "../components/TitleHeader";
import { size } from "../components/text";
import { VideoDetails } from "../components/VideoDetails";

/** How long the page goes on asking after a video was read, and at least once, until its coverage is worked
 * out too. */
const SETTLING = 5_000;
/** After this long without any news it asks less often. */
const PATIENCE = 30_000;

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
      return askAgain(query);
    },
  };
}

export default function TitlePage() {
  const { id = "" } = useParams();
  return /^[1-9]\d{0,14}$/.test(id) ? <Known id={Number(id)} /> : <NotThere />;
}

function Known({ id }: { id: number }) {
  const { data: title, error, refetch, followOn } = useTitle(id);
  const names = useLanguageNames();
  if (error instanceof ApiProblem && error.code === "not_found") return <NotThere />;
  if (error && !title) return <Failure problem={error} onRetry={refetch} />;
  if (!title || !names) return null;
  return (
    <>
      <TitleHeader title={title} names={names} onAsked={followOn} />
      {title.kind === "movie" ? (
        <Movie title={title} names={names} onAsked={followOn} />
      ) : (
        <Files title={title} names={names} onAsked={followOn} />
      )}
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
  const texts = files
    .filter(({ missing_since, root_health }) => !missing_since && root_health === "ok")
    .flatMap(({ subtitles }) => subtitles.filter(({ is_text, match }) => is_text && match === "exact"));
  const lanes = useQuery({
    ...lanesQuery(id, texts.map((each) => `${each.id} ${each.state}`).join()),
    enabled: texts.length > 0,
  });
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

function Files({ title, names, onAsked }: Props) {
  const { data: profiles = [] } = useQuery(profilesQuery);
  return (
    <section className="video">
      <Legend statuses={STATUSES.filter((status) => status !== "not_needed")} />
      <table aria-label="Files">
        <thead>
          <tr>
            <th scope="col">File</th>
            <th scope="col">Subtitles</th>
            <th scope="col" className="num">
              Size
            </th>
          </tr>
        </thead>
        <tbody>
          {title.files.map((file) => (
            <tr key={file.id}>
              <th scope="row">
                <Path>{file.path}</Path>
                <FileState file={file} onAsked={onAsked} />
              </th>
              <td>
                <LanguageTags
                  languages={file.languages}
                  names={names}
                  empty={whyNoLanguages(
                    file.root_health !== "ok",
                    file.profile ? [file.profile.id] : [],
                    profiles,
                  )}
                  focusable
                />
              </td>
              <td className="num">{size(file.size)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
