import { type ReactNode, useEffect, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";
import {
  ApiProblem,
  api,
  askAgain,
  forgetCoverage,
  type Language,
  ok,
  type Profile,
  profilesQuery,
  queryClient,
  type Root,
  useAction,
  useIsHere,
} from "../api";
import { Button } from "./Button";
import { Choice } from "./Choice";
import { Dialog } from "./Dialog";
import {
  changeDraft,
  draftOf,
  dropDraft,
  holdDraft,
  leaveRest,
  moveDraft,
  releaseDraft,
  takeRest,
  useDraft,
} from "./drafts";
import { Failure } from "./Failure";
import { Field } from "./Field";
import { Heading } from "./Heading";
import { useAboveKeyboard } from "./keyboard";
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
  placeOf,
  policyOf,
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
  const draft = useDraft(id);
  const found = profiles.find((each) => each.id === id);
  // Deleted somewhere else while it was changed here: what was typed is still there to be saved.
  const stored = found ?? draft?.base;
  const [params] = useSearchParams();
  const [isSaved, setIsSaved] = useState(false);
  const [discards, setDiscards] = useState(0);
  const isHere = useIsHere();
  const navigate = useNavigate();
  const isUnsaved = draft !== undefined;
  const bar = useRef<HTMLDivElement>(null);
  useAboveKeyboard(bar, isUnsaved);
  const leaving = useLeaving({
    isUnsaved,
    children: `Your changes to ${isolated(stored?.name ?? "")} are lost then.`,
    onLeave: () => dropDraft(id),
  });
  const saving = useAction(async (from: Profile, draft: Draft, isMade: boolean) => {
    let sent = withTyped(draft, roots).edited;
    // The folder leaves its field now, so that one typed during saving is told from it.
    holdDraft(id, draft);
    changeDraft(id, (now) => now && withTyped(now, roots));
    let latest = from;
    let isMadeNow = isMade;
    let isRestSaved = false;
    const keep = (saved: Profile) => {
      latest = saved;
      queryClient.setQueryData(profilesQuery.queryKey, (now) =>
        now?.map((each) => (each.id === saved.id ? saved : each)),
      );
      changeDraft(saved.id, (now) => now && afterSaving(now, sent, saved));
    };
    try {
      if (!found && !isMade) {
        const body = { ...policyOf(sent), name: sent.name };
        const made = await ok(api.POST("/api/v1/profiles", { body }));
        queryClient.setQueryData(profilesQuery.queryKey, (now) => now && [...now, made]);
        moveDraft(id, made, sent);
        // Nobody was asked yet to make it the default, so that this can still be taken back.
        const makes_default = sent.makes_default && draftOf(id)?.edited.makes_default !== false;
        sent = { ...sent, name: made.name, makes_default };
        if (isHere.current) {
          leaveRest(id, made.id, sent);
          leaving.letGo();
          navigate(`/profiles/${made.id}`, { replace: true });
          return;
        }
        dropDraft(id);
        latest = made;
        isMadeNow = true;
      }
      if (!hasSameRest(sent, editedOf(latest))) {
        const params = { path: { id: latest.id } };
        const { version } = latest;
        const body = { ...policyOf(sent), name: sent.name, version, make_default: sent.makes_default };
        keep(await ok(api.PUT("/api/v1/profiles/{id}", { params, body })));
        isRestSaved = true;
      }
      if (!hasSameFolders(sent, latest)) {
        isRestSaved ||= isMadeNow;
        const params = { path: { id: latest.id } };
        const body = { version: latest.version, folders: sent.folders };
        keep(await ok(api.PUT("/api/v1/profiles/{id}/folders", { params, body })));
      }
    } catch (error) {
      if (!(error instanceof ApiProblem)) throw error;
      const { code, message } = error;
      const isChanged = code === "profile_changed";
      if (isChanged || code === "not_found") await askAgain(profilesQuery).catch(() => {});
      const why = isChanged ? "The profile was changed somewhere else meanwhile." : message;
      if (isRestSaved) throw new ApiProblem(code, `Everything but the folders was saved. ${why}`);
      if (isMadeNow) throw new ApiProblem(code, `The profile is there again, but not all was saved. ${why}`);
      if (isChanged)
        throw new ApiProblem(code, "This was not saved, because the profile was changed somewhere else.");
      throw error;
    } finally {
      releaseDraft(id);
      releaseDraft(latest.id);
      forgetCoverage();
    }
    setIsSaved(true);
  });
  // biome-ignore lint/correctness/useExhaustiveDependencies: Something is left only when the page opens.
  useEffect(() => {
    const sent = found && takeRest(id);
    if (sent) saving.start(found, { base: found, edited: sent, typed: null }, true);
  }, []);

  if (!stored) return children;
  const { base, edited, typed }: Draft = draft ?? { base: stored, edited: editedOf(stored), typed: null };
  const edit = (to: (now: Draft) => Draft) => {
    setIsSaved(false);
    changeDraft(id, (now) => to(now ?? { base: stored, edited: editedOf(stored), typed: null }));
  };
  const set = (some: Partial<Edited>) => edit((now) => ({ ...now, edited: { ...now.edited, ...some } }));
  const elsewhere =
    draft && found && found.version !== base.version ? changesBetween(base, found, names) : [];
  const tab = TABS.find(([key]) => key === params.get("tab"))?.[0] ?? "";
  const policyIsSame = isSame({ ...edited, ...policyOf(stored) }, edited);
  const isNowhere = typed !== null && !placeOf(typed, roots);
  const isNamed = edited.name.trim() !== "";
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
            {profiles.length > 1 && (
              <p className="onward">
                <Link to="/library">Choose it for single titles</Link>
              </p>
            )}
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
              <Removing profile={found} onRemoved={leaving.letGo} forgetDraft={() => dropDraft(id)} />
            )}
          </div>
        )}
      </section>
      <aside>
        <div className={isUnsaved ? "saving is-unsaved" : "saving"} ref={bar}>
          {saving.problem && <Failure problem={saving.problem} />}
          {!canCount && <p className="need">Let text or pictures count, or both.</p>}
          {!isNamed && <p className="need">Give the profile a name.</p>}
          {isNowhere && tab !== "use" && (
            <p className="need">The folder under Name and use is in no library yet.</p>
          )}
          <div className="buttons">
            <Button
              primary
              busy={saving.busy}
              waiting="Saving…"
              disabled={!isUnsaved || !canCount || isNowhere || !isNamed}
              onClick={() => draft && saving.start(stored, draft, false)}
            >
              Save changes
            </Button>
            {isUnsaved && (
              <Button
                busy={saving.busy}
                onClick={() => {
                  dropDraft(id);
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
    forgetCoverage();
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
