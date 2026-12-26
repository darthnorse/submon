import { useQuery } from "@tanstack/react-query";
import { type FormEvent, type ReactNode, useId, useState } from "react";
import {
  type ApiProblem,
  api,
  type FolderCheck,
  forget,
  type Library,
  type LibraryFolder,
  librariesQuery,
  ok,
  progressQuery,
  queryClient,
  type Root,
  rootsQuery,
  type Server,
  serversQuery,
  useAction,
} from "../api";
import { Button } from "./Button";
import { Empty } from "./Empty";
import { Failure } from "./Failure";
import { count, plural } from "./text";

type Problem = NonNullable<FolderCheck["problem"]>;

/** With these the owner may use a folder all the same. */
const CONFIRMABLE: readonly Problem[] = [
  "few_files_found",
  "few_compared",
  "not_in_sample",
  "nothing_to_compare",
];

const PROBLEMS: Record<Problem, (check: FolderCheck) => string> = {
  not_absolute: () => "Enter the whole path, beginning with a slash.",
  missing: () => "SubMon does not see this folder. Is it mounted?",
  not_a_folder: () => "This is not a folder.",
  unreadable: () => "SubMon may not read this folder. Check its permissions.",
  already_added: () => "This folder was added already.",
  inside_another: () => "This folder is inside one that was added already.",
  contains_another: () => "This folder contains one that was added already.",
  empty: () => "This folder is empty. Is its disk or share mounted?",
  few_files_found: ({ found, sampled }) =>
    `${found ? `Only ${count(found)}` : "None"} of ${plural(sampled, "video")} found. This may be the wrong folder.`,
  few_compared: ({ found, sampled }) =>
    `This could not be checked for certain: ${found} of only ${plural(sampled, "video")} found.`,
  not_in_sample: () => "This could not be checked: the server did not name a video of this folder in time.",
  nothing_to_compare: () => "This could not be checked: the server lists no videos in this folder.",
  server_folder_added: () => "This folder of the server was added already, with another path.",
  other_kind: () => "This library holds another kind of video.",
};

const NO_SUGGESTION: Record<NonNullable<LibraryFolder["problem"]>, string> = {
  not_found: "Not found here. Is it mounted? If so, enter its path.",
  too_slow: "The disk did not answer in time. Look again, or enter the path.",
  not_in_sample: "The server did not name a video of this folder in time. Enter its path.",
  nothing_to_compare: "The server lists no videos in this folder. Enter its path to add it all the same.",
};

/** What is entered for one folder of the server. */
interface Entry {
  path: string;
  /** Of exactly this path. Null after it was changed. */
  check: FolderCheck | null;
  wanted: boolean;
  problem?: ApiProblem;
}

const suggested = ({ suggestion }: LibraryFolder): Entry => ({
  path: suggestion?.path ?? "",
  check: suggestion,
  wanted: suggestion?.confirmed ?? false,
});
const canAdd = ({ check }: Entry) =>
  check !== null && (check.problem === null || CONFIRMABLE.includes(check.problem));
const keyOf = (library: Library, folder: LibraryFolder) => JSON.stringify([library.id, folder.server_folder]);

interface Props {
  server: Server;
  /** Beside the button that adds, once no folder waits for it. */
  children?: ReactNode;
}

/** The libraries of the server, and which folder here each of theirs is. */
export function Folders({ server, children }: Props) {
  const { data: libraries, error, refetch, isFetching } = useQuery(librariesQuery(server.id));
  const { data: roots } = useQuery(rootsQuery);
  const [entries, setEntries] = useState<Record<string, Entry>>({});

  const all = (libraries ?? []).flatMap((library) =>
    library.folders.map((folder) => {
      const key = keyOf(library, folder);
      return { key, library, folder, entry: entries[key] ?? suggested(folder) };
    }),
  );
  const waiting = all.filter(({ folder, entry }) => folder.root_id === null && entry.wanted && canAdd(entry));

  const change = (key: string, entry: Entry) => setEntries((now) => ({ ...now, [key]: entry }));

  async function add(library: Library, folder: LibraryFolder, { path, check }: Entry): Promise<Root> {
    const link = { library_id: library.id ?? "", server_folder: folder.server_folder };
    const confirm = check?.problem != null;
    const known = server.roots_to_link.find((root) => root.path === path);
    if (known)
      return ok(
        api.PATCH("/api/v1/roots/{id}", { params: { path: { id: known.id } }, body: { link, confirm } }),
      );
    return ok(api.POST("/api/v1/roots", { body: { ...link, server_id: server.id, path, confirm } }));
  }

  const adding = useAction(async () => {
    // One after another: each is checked against those that are there already.
    for (const { key, library, folder, entry } of waiting) {
      try {
        const root = await add(library, folder, entry);
        queryClient.setQueryData(rootsQuery.queryKey, (now = []) => [
          ...now.filter(({ id }) => id !== root.id),
          root,
        ]);
        queryClient.setQueryData(librariesQuery(server.id).queryKey, (now) => withRoot(now, key, root.id));
      } catch (problem) {
        change(key, { ...entry, problem: problem as ApiProblem });
      }
    }
    forget(rootsQuery, serversQuery, progressQuery);
  });

  if (error && !libraries) return <Failure problem={error} onRetry={refetch} />;
  if (!libraries)
    return (
      <p role="status">
        Reading the libraries of <bdi>{server.name}</bdi> and looking for their folders. This can take half a
        minute.
      </p>
    );

  const read = libraries.filter(({ folders }) => folders.length > 0);
  const leftOut = libraries.filter(({ folders }) => folders.length === 0);
  const lost = all.filter(({ folder }) => folder.problem === "not_found");
  const nothingFound =
    lost[0] && all.every(({ folder }) => folder.root_id === null && folder.suggestion === null) && lost[0];

  return (
    <>
      {nothingFound && (
        <p className="advice">
          None of these folders were found. They have to be mounted into SubMon before it can read them, such
          as <span className="path">{nothingFound.folder.server_folder}</span> of the server as{" "}
          <span className="path">/media/{lastPart(nothingFound.folder.server_folder)}</span>.
        </p>
      )}
      {read.length === 0 && <Empty title="This server has no library of movies or series." />}
      {read.map((library) => (
        <section className="library" key={library.id}>
          <h3>
            <bdi>{library.name}</bdi>{" "}
            <span className="quiet">{library.kind === "movie" ? "Movies" : "Series"}</span>
          </h3>
          {library.problem && <p className="need">{LIBRARY_PROBLEM}</p>}
          {all
            .filter((each) => each.library === library)
            .map(({ key, folder, entry }) =>
              folder.root_id === null ? (
                <FolderEntry
                  key={key}
                  server={server}
                  library={library}
                  folder={folder}
                  entry={entry}
                  busy={adding.busy}
                  onChange={(changed) => change(key, changed)}
                />
              ) : (
                <fieldset className="folder" key={key} aria-label={folder.server_folder}>
                  <OnServer folder={folder} />
                  <div>
                    <span className="label">Added to SubMon as</span>
                    <span className="path">{roots?.find(({ id }) => id === folder.root_id)?.path}</span>
                  </div>
                </fieldset>
              ),
            )}
        </section>
      ))}
      {leftOut.length > 0 && (
        <section className="library">
          <h3>Not read</h3>
          <ul className="lines">
            {leftOut.map(({ name, problem }) => (
              <li key={name}>
                <b>
                  <bdi>{name}</bdi>
                </b>
                <span>
                  {problem === "mixed"
                    ? "It has movies and series in one library. SubMon needs a library for each on the server."
                    : "It holds neither movies nor series."}
                </span>
              </li>
            ))}
          </ul>
        </section>
      )}
      <div className="buttons">
        {waiting.length > 0 || adding.busy ? (
          <Button primary busy={adding.busy} waiting="Adding…" onClick={adding.start}>
            Add {plural(waiting.length, "folder")}
          </Button>
        ) : (
          children
        )}
        <Button busy={isFetching} waiting="Looking…" onClick={refetch}>
          Look again
        </Button>
      </div>
    </>
  );
}

const LIBRARY_PROBLEM = "The media server did not say which videos this library has. Look again in a moment.";

const lastPart = (folder: string) => folder.split(/[\\/]/).filter(Boolean).at(-1) ?? "videos";

function withRoot(libraries: Library[] | undefined, key: string, root_id: number) {
  return libraries?.map((library) => ({
    ...library,
    folders: library.folders.map((folder) =>
      keyOf(library, folder) === key ? { ...folder, root_id } : folder,
    ),
  }));
}

interface FolderEntryProps {
  server: Server;
  library: Library;
  folder: LibraryFolder;
  entry: Entry;
  busy: boolean;
  onChange: (entry: Entry) => void;
}

function FolderEntry({ server, library, folder, entry, busy, onChange }: FolderEntryProps) {
  const { path, check, wanted, problem } = entry;
  const checking = useAction(async () => {
    const link = { library_id: library.id ?? "", server_folder: folder.server_folder };
    const found = await ok(
      api.POST("/api/v1/roots/check", { body: { ...link, server_id: server.id, path } }),
    );
    onChange({ path: found.path, check: found, wanted: found.confirmed });
  });
  const id = useId();
  const isChanged = check === null && path !== "";

  function submit(event: FormEvent) {
    event.preventDefault();
    if (path.trim()) checking.start();
  }

  return (
    <fieldset className="folder" aria-label={folder.server_folder}>
      <OnServer folder={folder} />
      <div>
        <label className="label" htmlFor={id}>
          In SubMon
        </label>
        <form className="check" onSubmit={submit}>
          <input
            className="path"
            id={id}
            value={path}
            placeholder="/media/…"
            readOnly={busy || checking.busy}
            spellCheck={false}
            autoCapitalize="none"
            autoComplete="off"
            onChange={(event) => onChange({ path: event.target.value, check: null, wanted: false })}
          />
          {isChanged && (
            <Button busy={checking.busy} waiting="Checking…">
              Check
            </Button>
          )}
        </form>
        {checking.problem && <Failure problem={checking.problem} />}
        {problem && <Failure problem={problem} />}
        {check && <Found check={check} />}
        {!check && !path && folder.problem && <p className="need">{NO_SUGGESTION[folder.problem]}</p>}
      </div>
      <label className="add">
        <input
          type="checkbox"
          checked={wanted}
          disabled={busy || !canAdd(entry)}
          onChange={(event) => onChange({ path, check, wanted: event.target.checked })}
        />{" "}
        {check?.problem && canAdd(entry) ? "Add it anyway" : "Add"}
      </label>
    </fieldset>
  );
}

function OnServer({ folder }: { folder: LibraryFolder }) {
  return (
    <div>
      <span className="label">On the server</span>
      <span className="path">{folder.server_folder}</span>
    </div>
  );
}

function Found({ check }: { check: FolderCheck }) {
  const { problem, found, sampled, examples } = check;
  return (
    <>
      <p className={problem ? "need" : undefined} role="status">
        {problem ? PROBLEMS[problem](check) : `${found} of ${plural(sampled, "video")} found`}
      </p>
      {examples[0] && (
        <p className="quiet">
          Not found: <span className="path">{examples[0]}</span>
        </p>
      )}
    </>
  );
}
