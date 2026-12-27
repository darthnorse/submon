import { useRef } from "react";
import type { Profile, ProfileFolder, Root } from "../api";
import { Button } from "./Button";
import { Field } from "./Field";
import { Path } from "./Path";
import { belowRoot, type Draft, hasFolder, withTyped } from "./profile";
import { plural } from "./text";

interface Props {
  profile: Profile;
  others: readonly Profile[];
  roots: Root[];
  draft: Draft;
  onChange: (to: (now: Draft) => Draft) => void;
}

/** Where a profile is used: whole library folders, or folders in them. */
export function ProfileFolders({ profile, others, roots, draft, onChange }: Props) {
  const { edited, typed } = draft;
  const part = useRef<HTMLDivElement>(null);
  const root = roots.find(({ id }) => id === typed?.root_id) ?? roots[0];
  const place = root && { root_id: root.id, folder: belowRoot(typed?.folder ?? "", root.path) };
  const owner = place && others.find(({ folders }) => hasFolder(folders, place));
  const isListed = place !== undefined && hasFolder(edited.folders, place);
  const say = (change: Partial<ProfileFolder>) =>
    root &&
    onChange((now) => {
      const next = { root_id: root.id, folder: "", ...now.typed, ...change };
      return { ...now, typed: next.folder || next.root_id !== roots[0]?.id ? next : null };
    });

  if (!root) return <p>No library was added yet.</p>;
  return (
    <div ref={part}>
      {edited.folders.length > 0 && (
        <ul className="rows">
          {edited.folders.map((each) => (
            <Folder
              key={`${each.root_id} ${each.folder}`}
              place={each}
              root={roots.find(({ id }) => id === each.root_id)}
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
          if (!place || owner || isListed) return;
          onChange((now) =>
            place.folder
              ? withTyped(now, roots)
              : {
                  ...now,
                  typed: null,
                  edited: { ...now.edited, folders: [...now.edited.folders, place] },
                },
          );
        }}
      >
        <label className="input">
          <b>Library folder</b>
          <select value={root.id} onChange={({ target }) => say({ root_id: Number(target.value) })}>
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
        <Button disabled={owner !== undefined || isListed}>Add folder</Button>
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
    </div>
  );
}

interface FolderProps {
  place: ProfileFolder;
  root: Root | undefined;
  /** Undefined for one that is not saved yet. */
  videos: number | undefined;
  onRemove: () => void;
}

function Folder({ place, root, videos, onRemove }: FolderProps) {
  const path = [root?.path, place.folder].filter(Boolean).join("/");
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
