import { useRef } from "react";
import type { Profile, ProfileFolder, Root } from "../api";
import { Button } from "./Button";
import { Field } from "./Field";
import { Path } from "./Path";
import { type Draft, hasFolder, placeOf, type Typed, withTyped } from "./profile";
import { plural } from "./text";

interface Props {
  profile: Profile;
  others: readonly Profile[];
  roots: Root[];
  draft: Draft;
  onChange: (to: (now: Draft) => Draft) => void;
}

const pathOf = ({ root_id, folder }: ProfileFolder, roots: readonly Root[]) =>
  [roots.find(({ id }) => id === root_id)?.path, folder].filter(Boolean).join("/");

/** Where a profile is used: whole library folders, or folders in them. */
export function ProfileFolders({ profile, others, roots, draft, onChange }: Props) {
  const { edited, typed } = draft;
  const part = useRef<HTMLDivElement>(null);
  if (roots.length === 0)
    return (
      <>
        <p>No library was added yet.</p>
        {typed && (
          <p className="need">
            The library of the folder that you chose is gone.{" "}
            <button type="button" onClick={() => onChange((now) => ({ ...now, typed: null }))}>
              Leave the folder out
            </button>
          </p>
        )}
      </>
    );
  const { root_id, folder } = typed ?? { root_id: null, folder: "" };
  const isWhole = folder.trim().startsWith("/");
  const place = placeOf({ root_id, folder }, roots);
  const owner = place && others.find(({ folders }) => hasFolder(folders, place));
  const isListed = place !== null && hasFolder(edited.folders, place);
  const say = (next: Typed) =>
    onChange((now) => ({ ...now, typed: next.root_id !== null || next.folder.trim() ? next : null }));
  const goBack = () => part.current?.querySelector("select")?.focus();

  return (
    <div ref={part}>
      {edited.folders.length > 0 && (
        <ul className="rows">
          {edited.folders.map((each) => (
            <Folder
              key={`${each.root_id} ${each.folder}`}
              path={pathOf(each, roots)}
              videos={
                profile.folders.find((one) => one.root_id === each.root_id && one.folder === each.folder)
                  ?.videos
              }
              onRemove={() => {
                onChange((now) => ({
                  ...now,
                  edited: {
                    ...now.edited,
                    folders: now.edited.folders.filter((one) => !hasFolder([each], one)),
                  },
                }));
                goBack();
              }}
            />
          ))}
        </ul>
      )}
      <form
        className="add-folder"
        onSubmit={(event) => {
          event.preventDefault();
          if (!place || owner || isListed) return;
          onChange((now) => withTyped(now, roots));
          goBack();
        }}
      >
        <label className="input">
          <b>Library folder</b>
          <select
            value={place?.root_id ?? root_id ?? ""}
            onChange={({ target }) =>
              // Of a whole path that was pasted, the part below its library stays.
              say({
                root_id: target.value ? Number(target.value) : null,
                folder: isWhole && place ? place.folder : folder,
              })
            }
          >
            <option value="">Choose a library</option>
            {roots.map(({ id, name }) => (
              <option key={id} value={id}>
                {name}
              </option>
            ))}
          </select>
        </label>
        <Field
          label="Folder in it"
          value={folder}
          onChange={(folder) => say({ root_id, folder })}
          hint="Such as Kids. Empty for all of it."
          optional
        />
        <Button disabled={!place || owner !== undefined || isListed}>Add folder</Button>
      </form>
      <p role="status">
        {owner ? (
          <span className="need">
            <bdi>{owner.name}</bdi> has this folder already.
          </span>
        ) : (
          isListed && "It is in the list already."
        )}
      </p>
      {typed && !place && (
        <p className="need">
          {isWhole ? (
            <>
              <bdi>{folder.trim()}</bdi> is in no library folder.
            </>
          ) : (
            "Choose the library that it is in."
          )}
        </p>
      )}
      {place && !owner && !isListed && (
        <p className="quiet">
          <bdi>{pathOf(place, roots)}</bdi> is saved too.
        </p>
      )}
    </div>
  );
}

interface FolderProps {
  /** The whole one. */
  path: string;
  /** Undefined for one that is not saved yet. */
  videos: number | undefined;
  onRemove: () => void;
}

function Folder({ path, videos, onRemove }: FolderProps) {
  return (
    <li className="place">
      <Path>{path}</Path>
      <span className={videos === 0 ? "need" : "quiet"}>
        {videos === undefined ? "Not saved yet" : videos === 0 ? "No videos there" : plural(videos, "video")}
      </span>
      <span className="order">
        <button type="button" aria-label={`Remove ${path}`} onClick={onRemove}>
          Remove
        </button>
      </span>
    </li>
  );
}
