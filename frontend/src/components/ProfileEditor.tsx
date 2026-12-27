import { type ReactNode, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";
import {
  ApiProblem,
  api,
  askAgain,
  forget,
  type Language,
  ok,
  type Profile,
  profilesQuery,
  progressQuery,
  queryClient,
  type Root,
  useAction,
  useIsHere,
} from "../api";
import { Button } from "./Button";
import { Choice } from "./Choice";
import { Dialog } from "./Dialog";
import { Failure } from "./Failure";
import { Field } from "./Field";
import { Heading } from "./Heading";
import type { Names } from "./LanguageTag";
import { useLeaving } from "./Leaving";
import { ProfileFolders } from "./ProfileFolders";
import { ProfilePreview } from "./ProfilePreview";
import {
  afterSaving,
  changesBetween,
  type Draft,
  type Edited,
  editedOf,
  hasSameFolders,
  hasSameRest,
  isSame,
  policyOf,
  useDraft,
  withTyped,
} from "./profile";
import { Rules } from "./Rules";
import { HEARING_IMPAIRED_CHOICES, PROFILE_OPTIONS } from "./reasons";
import { optionsOf } from "./Select";
import { Tabs } from "./Tabs";
import { isolated, plural } from "./text";

const TABS = [
  ["", "Languages"],
  ["preferences", "Preferences"],
  ["use", "Name and use"],
] as const;

interface Props {
  id: number;
  profiles: Profile[];
  languages: Language[];
  names: Names;
  roots: Root[];
  /** For an id that no profile has, and none had while it was changed here. */
  children: ReactNode;
}

export function ProfileEditor({ id, profiles, languages, names, roots, children }: Props) {
  const { draft, change } = useDraft(id);
  const found = profiles.find((each) => each.id === id);
  // Deleted somewhere else while it was changed here: what was typed is still there to be saved.
  const stored = found ?? draft?.base;
  const [params] = useSearchParams();
  const [isSaved, setIsSaved] = useState(false);
  const [discards, setDiscards] = useState(0);
  const isHere = useIsHere();
  const navigate = useNavigate();
  const isUnsaved = draft !== undefined;
  const leaving = useLeaving({
    isUnsaved,
    children: `Your changes to ${isolated(stored?.name ?? "")} are lost then.`,
    onLeave: () => change(() => undefined),
  });
  const saving = useAction(async (stored: Profile, draft: Draft) => {
    const { edited } = withTyped(draft, roots);
    // The folder leaves its field now, so that one typed during saving is told from it.
    change((now) => now && withTyped(now, roots));
    let latest = stored;
    const keep = (saved: Profile) => {
      latest = saved;
      queryClient.setQueryData(profilesQuery.queryKey, (now) =>
        now?.map((each) => (each.id === saved.id ? saved : each)),
      );
      change((now) => now && afterSaving(now, edited, saved));
    };
    try {
      if (!found) {
        const body = { ...policyOf(edited), name: edited.name };
        latest = await ok(api.POST("/api/v1/profiles", { body }));
      } else if (!hasSameRest(edited, editedOf(stored))) {
        const body = {
          ...policyOf(edited),
          name: edited.name,
          version: stored.version,
          make_default: edited.makes_default,
        };
        keep(await ok(api.PUT("/api/v1/profiles/{id}", { params: { path: { id } }, body })));
      }
      if (!hasSameFolders(edited, latest)) {
        const params = { path: { id: latest.id } };
        const body = { version: latest.version, folders: edited.folders };
        try {
          const saved = await ok(api.PUT("/api/v1/profiles/{id}/folders", { params, body }));
          if (found) keep(saved);
          else latest = saved;
        } catch (error) {
          if (latest === stored || !(error instanceof ApiProblem)) throw error;
          throw new ApiProblem(error.code, `Everything but the folders was saved. ${error.message}`);
        }
      }
    } catch (error) {
      const { code } = error as ApiProblem;
      if (code === "profile_changed" || code === "not_found") {
        await askAgain(profilesQuery).catch(() => {});
        if (code === "profile_changed")
          throw new ApiProblem(code, "This was not saved, because the profile was changed somewhere else.");
      }
      throw error;
    } finally {
      forget(profilesQuery, progressQuery);
    }
    if (!isHere.current) return;
    if (found) setIsSaved(true);
    else {
      change(() => undefined);
      await askAgain(profilesQuery).catch(() => {});
      leaving.letGo();
      navigate(`/profiles/${latest.id}`, { replace: true });
    }
  });

  if (!stored) return children;
  const { base, edited, typed }: Draft = draft ?? { base: stored, edited: editedOf(stored), typed: null };
  const edit = (to: (now: Draft) => Draft) => {
    setIsSaved(false);
    change((now) => to(now ?? { base: stored, edited: editedOf(stored), typed: null }));
  };
  const set = (some: Partial<Edited>) => edit((now) => ({ ...now, edited: { ...now.edited, ...some } }));
  const elsewhere =
    draft && found && found.version !== base.version ? changesBetween(base, found, names) : [];
  const tab = TABS.find(([key]) => key === params.get("tab"))?.[0] ?? "";
  const policyIsSame = isSame({ ...edited, ...policyOf(stored) }, edited);
  const canCount = edited.count_text || edited.count_picture;

  return (
    <>
      <section className="editor" key={discards}>
        <Heading level={2} title={`${isolated(stored.name)}, Profiles`}>
          {stored.name}
        </Heading>
        <Use profile={stored} />
        {!found && (
          <p className="failure" role="alert">
            This profile was deleted somewhere else. Save it to have it again.
          </p>
        )}
        {elsewhere.length > 0 && (
          <div className="failure" role="alert">
            <div>
              <p>
                <b>This profile was changed somewhere else meanwhile.</b>
              </p>
              <ul>
                {elsewhere.map((line) => (
                  <li key={line}>{line}</li>
                ))}
              </ul>
              <p>Save to replace that with what you see here, or discard your changes to keep it.</p>
            </div>
          </div>
        )}
        <Tabs
          label="Parts of the profile"
          tabs={TABS.map(([key, text]) => ({ to: key ? `?tab=${key}` : "?", text, current: key === tab }))}
        />
        {tab === "" && (
          <Rules rules={edited.rules} languages={languages} onChange={(rules) => set({ rules })} />
        )}
        {tab === "preferences" && <Preferences edited={edited} onChange={set} />}
        {tab === "use" && (
          <div className="use">
            <div className="form">
              <Field label="Name" value={edited.name} onChange={(name) => set({ name })} />
            </div>
            <h3>Folders</h3>
            <ProfileFolders
              profile={stored}
              others={profiles.filter((each) => each.id !== id)}
              roots={roots}
              draft={{ base, edited, typed }}
              onChange={edit}
            />
            <h3>All other folders</h3>
            <label className="tick">
              <input
                type="checkbox"
                checked={stored.is_default || edited.makes_default}
                disabled={stored.is_default}
                onChange={({ target }) => set({ makes_default: target.checked })}
              />
              Use this profile where no other is set
            </label>
            {found && (
              <Removing
                profile={found}
                onRemoved={leaving.letGo}
                forgetDraft={() => change(() => undefined)}
              />
            )}
          </div>
        )}
      </section>
      <aside>
        <div className={isUnsaved ? "saving is-unsaved" : "saving"}>
          {saving.problem && <Failure problem={saving.problem} />}
          {!canCount && <p className="need">Let text or pictures count, or both.</p>}
          <div className="buttons">
            <Button
              primary
              busy={saving.busy}
              waiting="Saving…"
              disabled={!isUnsaved || !canCount || !edited.name.trim()}
              onClick={() => draft && saving.start(stored, draft)}
            >
              Save changes
            </Button>
            {isUnsaved && (
              <Button
                busy={saving.busy}
                onClick={() => {
                  change(() => undefined);
                  saving.forgive();
                  setDiscards((now) => now + 1);
                }}
              >
                Discard
              </Button>
            )}
            <span role="status">{isSaved && !isUnsaved && "Saved."}</span>
          </div>
        </div>
        {found && canCount && (
          <ProfilePreview
            profile={found}
            policy={edited}
            isChanged={!policyIsSame}
            hasOthers={!hasSameFolders(edited, found) || (edited.makes_default && !found.is_default)}
            names={names}
          />
        )}
      </aside>
      {leaving.question}
    </>
  );
}

function Use({ profile: { id, movies, series } }: { profile: Profile }) {
  if (movies + series === 0) return <p className="quiet">No video uses it.</p>;
  return (
    <p>
      {movies > 0 && <Link to={`/library?kind=movie&profile=${id}`}>{plural(movies, "movie")}</Link>}
      {movies > 0 && series > 0 && " and "}
      {series > 0 && (
        <Link to={`/library?kind=series&profile=${id}`}>{plural(series, "series", "series")}</Link>
      )}
    </p>
  );
}

function Preferences({ edited, onChange }: { edited: Edited; onChange: (some: Partial<Edited>) => void }) {
  return (
    <div className="preferences">
      <fieldset className="options">
        <legend>What counts</legend>
        {(["count_text", "count_picture"] as const).map((option) => (
          <label key={option}>
            <input
              type="checkbox"
              checked={edited[option]}
              onChange={({ target }) => onChange({ [option]: target.checked })}
            />
            {PROFILE_OPTIONS[option]}
          </label>
        ))}
      </fieldset>
      <Choice
        label={PROFILE_OPTIONS.hearing_impaired}
        value={edited.hearing_impaired}
        options={optionsOf(HEARING_IMPAIRED_CHOICES)}
        onChange={(hearing_impaired) => onChange({ hearing_impaired })}
      />
    </div>
  );
}

interface RemovingProps {
  profile: Profile;
  /** Before the page goes. */
  onRemoved: () => void;
  forgetDraft: () => void;
}

function Removing({ profile: { id, name, is_default }, onRemoved, forgetDraft }: RemovingProps) {
  const [isAsked, setIsAsked] = useState(false);
  const isHere = useIsHere();
  const navigate = useNavigate();
  const removing = useAction(async () => {
    await ok(api.DELETE("/api/v1/profiles/{id}", { params: { path: { id } } }));
    forgetDraft();
    onRemoved();
    if (isHere.current) navigate("/profiles", { replace: true });
    queryClient.setQueryData(profilesQuery.queryKey, (now) => now?.filter((each) => each.id !== id));
    forget(profilesQuery, progressQuery);
  });
  return (
    <div className="apart">
      {is_default ? (
        <p className="quiet">The default profile cannot be deleted. Make another one the default first.</p>
      ) : (
        <Button onClick={() => setIsAsked(true)}>Delete profile</Button>
      )}
      {isAsked && (
        <Dialog
          title={`Delete ${isolated(name)}?`}
          busy={removing.busy}
          action={
            <Button primary busy={removing.busy} waiting="Deleting…" onClick={removing.start}>
              Delete profile
            </Button>
          }
          onClose={() => {
            setIsAsked(false);
            removing.forgive();
          }}
        >
          <p>Its rules are gone then. No video and no subtitle is touched.</p>
          {removing.problem && <Failure problem={removing.problem} />}
        </Dialog>
      )}
    </div>
  );
}
