import { useQuery } from "@tanstack/react-query";
import { type FormEvent, type ReactNode, useId, useState } from "react";
import { Link } from "react-router";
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
import { Path } from "./Path";
import { KIND_NAMES } from "./scope";
import { count, plural } from "./text";

type Problem = NonNullable<FolderCheck["problem"]>;

/** With these the owner may use a folder all the same. */
const CONFIRMABLE: readonly Problem[] = [
  "few_files_found",
  "few_compared",
  "not_in_sample",
  "nothing_to_compare",
];

/** A sample, and never to be read as the size of the library. */
function tried(found: number, sampled: number) {
  if (sampled === 1) return "The one video that was tried is not here.";
  const some = found ? `Only ${count(found)}` : "None";
  return `${some} of the ${count(sampled)} videos that were tried ${found > 1 ? "are" : "is"} here.`;
}

const PROBLEMS: Record<Problem, (check: FolderCheck) => string> = {
  not_absolute: () => "Enter the whole path, beginning with a slash.",
  missing: () => "SubMon does not see this folder. Is it mounted?",
  not_a_folder: () => "This is not a folder.",
  unreadable: () => "SubMon may not read this folder. Check its permissions.",
  already_added: () => "This folder was added already.",
  inside_another: () => "This folder is inside one that was added already.",
  contains_another: () => "This folder contains one that was added already.",
  empty: () => "This folder is empty. Is its disk or share mounted?",
  few_files_found: ({ found, sampled }) => `${tried(found, sampled)} This may be the wrong folder.`,
  few_compared: ({ found, sampled }) =>
    `This could not be checked for certain: only ${plural(sampled, "video")} could be tried, and ${count(found)} ${found === 1 ? "is" : "are"} here.`,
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
  /** Entered by the owner, not suggested. */
  typed: boolean;
  /** Of exactly this path. Null after it was changed. */
  check: FolderCheck | null;
  /** It could not be found for certain that this is the folder. The owner has to say so. */
  unsure: boolean;
  wanted: boolean;
  /** The owner does not want it, whatever is suggested. */
  declined?: boolean;
  problem?: ApiProblem;
}
/** `declined` alone is what stays of an entry when its folder is looked for again. */
type Kept = Entry | "declined";

type ToLink = Pick<Root, "id" | "name" | "kind" | "path"> & { server_folder?: string };

export const isConfirmable = (code: string | null | undefined) => CONFIRMABLE.some((each) => each === code);
const checked = (check: FolderCheck, typed: boolean): Entry => ({
  path: check.path,
  typed,
  check,
  unsure: isConfirmable(check.problem),
  wanted: check.confirmed,
});
const unchecked = (path: string, typed: boolean): Entry => ({
  path,
  typed,
  check: null,
  unsure: false,
  wanted: false,
});
/** A library that was made anew on the server has the folder that the one before it had. */
function suggested({ suggestion, server_folder }: LibraryFolder, toLink: ToLink[]): Entry {
  if (suggestion) return checked(suggestion, false);
  const before = toLink.find((root) => root.server_folder === server_folder)?.path;
  return unchecked(before ?? "", false);
}
const entryOf = (folder: LibraryFolder, kept: Kept | undefined, toLink: ToLink[]): Entry =>
  kept === "declined"
    ? { ...suggested(folder, toLink), wanted: false, declined: true }
    : (kept ?? suggested(folder, toLink));
const canAdd = ({ check }: Entry) =>
  check !== null && (check.problem === null || isConfirmable(check.problem));
/** Those that are here already and only need a library: the server is another one, or no longer has theirs.
 * It may list one again before SubMon has read it anew. */
const rootsToLink = ({ roots_to_link }: Server, roots: Root[] = [], libraries: Library[] = []): ToLink[] => {
  const listed = new Set(libraries.flatMap(({ folders }) => folders.map(({ root_id }) => root_id)));
  return [
    ...roots_to_link,
    ...roots.filter(({ id, library_state }) => library_state === "gone" && !listed.has(id)),
  ];
};
const rootAt = (toLink: ToLink[], path: string) => {
  const plain = path
    .trim()
    .replace(/\/+/g, "/")
    .replace(/(.)\/$/, "$1");
  return toLink.find((root) => root.path === plain);
};
/** Whether a new folder of this library may be the one that is not where it was. After a switch the names of
 * the libraries can be others, and then any of the same kind may be meant. */
function mayBe(library: Library, folder: LibraryFolder, root: ToLink, libraries: Library[]) {
  const alike = (other: Library) =>
    other.name === root.name || other.folders.some((each) => each.server_folder === root.server_folder);
  if (library.kind !== root.kind) return false;
  if (libraries.some((other) => other.kind === root.kind && alike(other)))
    return library.name === root.name || folder.server_folder === root.server_folder;
  return true;
}
const keyOf = (library: Library, folder: LibraryFolder) => JSON.stringify([library.id, folder.server_folder]);

interface Props {
  server: Server;
  /** Beside the button that adds, once no folder waits for it. */
  children?: ReactNode;
}

/** The libraries of the server, and which folder here each of theirs is. */
export function Folders({ server, children }: Props) {
  const {
    data: libraries,
    dataUpdatedAt: librariesAt,
    error,
    refetch,
    isFetching,
  } = useQuery(librariesQuery(server.id));
  const { data: roots, dataUpdatedAt: rootsAt } = useQuery(rootsQuery);
  const toLink = rootsToLink(server, roots, libraries);
  const [entries, setEntries] = useState<Record<string, Kept>>({});

  const listed = (libraries ?? []).flatMap((library) =>
    library.folders.map((folder) => {
      const key = keyOf(library, folder);
      return { key, library, folder, entry: entryOf(folder, entries[key], toLink) };
    }),
  );
  const notOffered = toLink.filter((root) =>
    listed.every(({ entry }) => rootAt([root], entry.path) === undefined),
  );
  const all = listed.map((each) => {
    const { key, library, folder, entry } = each;
    const hasMoved = notOffered.some((root) => mayBe(library, folder, root, libraries ?? []));
    const isNew = !entries[key] && !rootAt(toLink, entry.path);
    return hasMoved && isNew ? { ...each, entry: { ...entry, wanted: false } } : each;
  });
  const rootOf = ({ root_id }: LibraryFolder) => roots?.find(({ id }) => id === root_id);
  /** The later of the two answers is right: a root can be new since, or gone. */
  const isAdded = (folder: LibraryFolder) =>
    folder.root_id !== null && (!roots || rootsAt < librariesAt || rootOf(folder) !== undefined);
  const waiting = all.filter(({ folder, entry }) => !isAdded(folder) && entry.wanted && canAdd(entry));
  const links = waiting.filter(({ entry }) => rootAt(toLink, entry.path)).length;

  const change = (key: string, entry: Entry) => setEntries((now) => ({ ...now, [key]: entry }));

  async function add(
    library: Library,
    folder: LibraryFolder,
    { path, unsure: confirm }: Entry,
  ): Promise<Root> {
    const link = { library_id: library.id ?? "", server_folder: folder.server_folder };
    const known = rootAt(toLink, path);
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
      } catch (error) {
        const problem = error as ApiProblem;
        const unsure = isConfirmable(problem.code);
        change(key, { ...entry, problem, ...(unsure && { unsure, wanted: false }) });
      }
    }
    forget(rootsQuery, serversQuery, progressQuery);
  });

  function lookAgain() {
    setEntries((now) => {
      const kept: Record<string, Kept> = {};
      for (const [key, entry] of Object.entries(now)) {
        if (entry === "declined") kept[key] = entry;
        else if (entry.typed && entry.path.trim()) kept[key] = unchecked(entry.path, true);
        else if (entry.declined) kept[key] = "declined";
      }
      return kept;
    });
    refetch();
    forget(rootsQuery, serversQuery);
  }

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
    lost[0] && all.every(({ folder }) => !isAdded(folder) && folder.suggestion === null) && lost[0];

  return (
    <>
      {toLink.length > 0 && (
        <div>
          <p className="need">
            {plural(toLink.length, "folder needs its", "folders need their")} library on{" "}
            <bdi>{server.name}</bdi>.
          </p>
          <ul className="lines">
            {toLink.map((root) => (
              <li key={root.id}>
                <Path>{root.path}</Path>
                {notOffered.includes(root) && (
                  <p>
                    SubMon did not find it by itself. If it was moved or renamed,{" "}
                    <Link to={`/settings/libraries/${root.id}`}>change its path</Link> instead of adding it
                    again.
                  </p>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
      {nothingFound && (
        <p className="advice">
          None of these folders were found. They have to be mounted into SubMon before it can read them, such
          as <Path>{nothingFound.folder.server_folder}</Path> of the server as{" "}
          <Path>{`/media/${lastPart(nothingFound.folder.server_folder)}`}</Path>.
        </p>
      )}
      {read.length === 0 && <Empty title="This server has no library of movies or series." />}
      {read.map((library) => (
        <section className="library" key={library.id}>
          <h3>
            <bdi>{library.name}</bdi>{" "}
            <span className="quiet">
              {library.size ? sizeOf(library.size) : library.kind && KIND_NAMES[library.kind]}
            </span>
          </h3>
          {library.problem && <p className="need">{LIBRARY_PROBLEM}</p>}
          {all
            .filter((each) => each.library === library)
            .map(({ key, folder, entry }) =>
              !isAdded(folder) ? (
                <FolderEntry
                  key={key}
                  server={server}
                  toLink={toLink}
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
                    <span className="label">Added to SubMon{rootOf(folder) && " as"}</span>
                    {rootOf(folder) && <Path>{rootOf(folder)?.path ?? ""}</Path>}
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
            {leftOut.map(({ name, problem }, place) => (
              // biome-ignore lint/suspicious/noArrayIndexKey: These have no id, and names may be the same.
              <li key={place}>
                <b>
                  <bdi>{name}</bdi>
                </b>
                <span>{LEFT_OUT[problem ?? ""] ?? "The server names no folder for it."}</span>
              </li>
            ))}
          </ul>
        </section>
      )}
      {error && !isFetching && <Failure problem={error} />}
      <div className="buttons">
        {waiting.length > 0 || adding.busy ? (
          <Button primary busy={adding.busy} waiting="Saving…" disabled={isFetching} onClick={adding.start}>
            {whatToDo(waiting.length - links, links)}
          </Button>
        ) : (
          children
        )}
        <Button busy={isFetching} waiting="Looking…" disabled={adding.busy} onClick={lookAgain}>
          Look again
        </Button>
      </div>
    </>
  );
}

/** Those that are here already are not added, they only get their library. */
function whatToDo(news: number, links: number) {
  if (links === 0) return `Add ${plural(news, "folder")}`;
  return news === 0 ? `Link ${plural(links, "folder")}` : `Add ${plural(news, "folder")} and link ${links}`;
}

const LEFT_OUT: Record<string, string> = {
  mixed: "It has movies and series in one library. SubMon needs a library for each on the server.",
  other_kind: "It holds neither movies nor series.",
};

const LIBRARY_PROBLEM = "The media server did not say which videos this library has. Look again in a moment.";

const sizeOf = ({ titles, episodes }: NonNullable<Library["size"]>) =>
  episodes === null ? plural(titles, "movie") : `${plural(titles, "show")}, ${plural(episodes, "episode")}`;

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
  toLink: ToLink[];
  library: Library;
  folder: LibraryFolder;
  entry: Entry;
  busy: boolean;
  onChange: (entry: Entry) => void;
}

function FolderEntry({ server, toLink, library, folder, entry, busy, onChange }: FolderEntryProps) {
  const { path, check, unsure, wanted, problem } = entry;
  const checking = useAction(async () => {
    const link = { library_id: library.id ?? "", server_folder: folder.server_folder };
    const root_id = rootAt(toLink, path)?.id ?? null;
    const body = { ...link, server_id: server.id, path, root_id };
    try {
      onChange(checked(await ok(api.POST("/api/v1/roots/check", { body })), true));
    } catch (error) {
      onChange({ ...unchecked(path, true), problem: error as ApiProblem });
    }
  });
  const verb = rootAt(toLink, path) ? "Link" : "Add";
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
            onChange={(event) => onChange(unchecked(event.target.value, true))}
          />
          {isChanged && (
            <Button busy={checking.busy} waiting="Checking…">
              Check
            </Button>
          )}
        </form>
        {problem ? <Failure problem={problem} /> : check && <Found check={check} />}
        {!check && !path && folder.problem && <p className="need">{NO_SUGGESTION[folder.problem]}</p>}
      </div>
      <label className="add">
        <input
          type="checkbox"
          checked={wanted}
          disabled={busy || !canAdd(entry)}
          onChange={({ target }) => onChange({ ...entry, wanted: target.checked, declined: !target.checked })}
        />{" "}
        {unsure ? `${verb} it anyway` : verb}
      </label>
    </fieldset>
  );
}

function OnServer({ folder }: { folder: LibraryFolder }) {
  return (
    <div>
      <span className="label">On the server</span>
      <Path>{folder.server_folder}</Path>
    </div>
  );
}

const ALL_HERE = "The right folder: its videos are here.";
const SOME_MISSING = "The right folder, but some videos that the server lists are not there.";

function Found({ check }: { check: FolderCheck }) {
  const { problem, found, sampled, examples } = check;
  return (
    <>
      <p className={problem ? "need" : undefined} role="status">
        {problem ? PROBLEMS[problem](check) : found < sampled ? SOME_MISSING : ALL_HERE}
      </p>
      {examples[0] && (
        <p className="quiet">
          Not found: <Path>{examples[0]}</Path>
        </p>
      )}
    </>
  );
}
