import { useRef } from "react";
import type { Profile, ProfileFolder, Root } from "../api";
import { Button } from "./Button";
import { Field } from "./Field";
import { Path } from "./Path";
import { type Draft, hasFolder, placeOf, withTyped } from "./profile";
import { plural } from "./text";

interface Props {
  profile: Profile;
  others: readonly Profile[];
  roots: Root[];
  draft: Draft;
  onChange: (to: (now: Draft) => Draft) => void;
}

function pathOf({ root_id, folder }: ProfileFolder, roots: readonly Root[]) {
  if (folder.startsWith("/")) return folder;
  return [roots.find(({ id }) => id === root_id)?.path, folder].filter(Boolean).join("/");
}

/** Where a profile is used: whole library folders, or folders in them. */
export function ProfileFolders({ profile, others, roots, draft, onChange }: Props) {
  const { edited, typed } = draft;
  const part = useRef<HTMLDivElement>(null);
  const first = roots[0];
  if (!first) return <p>No library was added yet.</p>;
  const meant = typed ?? { root_id: first.id, folder: "" };
  const place = placeOf(meant, roots);
  const isNowhere = place.folder.startsWith("/");
  const owner = others.find(({ folders }) => hasFolder(folders, place));
  const isListed = hasFolder(edited.folders, place);
  const say = (change: Partial<ProfileFolder>) =>
    onChange((now) => {
      const next = { ...meant, ...now.typed, ...change };
      // The first library is there before anybody has chosen one.
      return { ...now, typed: next.folder.trim() || next.root_id !== first.id ? next : null };
    });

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
                part.current?.querySelector("select")?.focus();
              }}
            />
          ))}
        </ul>
      )}
      <form
        className="add-folder"
        onSubmit={(event) => {
          event.preventDefault();
          if (!owner && !isListed && !isNowhere)
            onChange((now) => withTyped({ ...now, typed: now.typed ?? meant }, roots));
        }}
      >
        <label className="input">
          <b>Library folder</b>
          <select value={place.root_id} onChange={({ target }) => say({ root_id: Number(target.value) })}>
            {roots.map(({ id, name }) => (
              <option key={id} value={id}>
                {name}
              </option>
            ))}
          </select>
        </label>
        <Field
          label="Folder in it"
          value={typed?.folder ?? ""}
          onChange={(folder) => say({ folder })}
          hint="Such as Kids. Empty for all of it."
          optional
        />
        <Button disabled={owner !== undefined || isListed || isNowhere}>Add folder</Button>
      </form>
      <p role="status">
        {owner ? (
          <span className="need">
            <bdi>{owner.name}</bdi> has this folder already.
          </span>
        ) : (
          isListed && typed && "It is in the list already."
        )}
      </p>
      {typed && !owner && !isListed && (
        <p className={isNowhere ? "need" : "quiet"}>
          <bdi>{pathOf(place, roots)}</bdi> {isNowhere ? "is in no library folder." : "is saved too."}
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
