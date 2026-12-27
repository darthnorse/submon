import { useQuery } from "@tanstack/react-query";
import { type FormEvent, useEffect, useState } from "react";
import { Link, Navigate, NavLink, Route, Routes, useNavigate, useParams } from "react-router";
import {
  api,
  forget,
  isReading,
  languagesQuery,
  ok,
  type Policy,
  type Profile,
  profilesQuery,
  progressQuery,
  queryClient,
  rootsQuery,
  useAction,
  useIsHere,
} from "../api";
import { Button } from "../components/Button";
import { type Fresh, keepFresh, keptFresh } from "../components/drafts";
import { Empty } from "../components/Empty";
import { Failure } from "../components/Failure";
import { Field } from "../components/Field";
import { Heading } from "../components/Heading";
import { useLanguageNames } from "../components/LanguageTag";
import { useLeaving } from "../components/Leaving";
import { ProfileEditor } from "../components/ProfileEditor";
import { policyOf } from "../components/profile";
import { numberIn } from "../components/scope";
import { isolated, plural } from "../components/text";

export default function Profiles() {
  const { data: progress } = useQuery(progressQuery);
  const profiles = useQuery(profilesQuery);
  const endedAt = progress?.endedAt ?? 0;
  useEffect(() => {
    if (endedAt) forget({ queryKey: ["preview"] }, profilesQuery, rootsQuery);
  }, [endedAt]);
  return (
    <>
      <div className="head">
        <h1>Profiles</h1>
        <Link className="button" to="/profiles/new">
          New profile
        </Link>
      </div>
      {profiles.error && !profiles.data && <Failure problem={profiles.error} onRetry={profiles.refetch} />}
      {profiles.data && (
        <div className="profiles">
          <nav aria-label="Profiles">
            <ul className="side">
              {profiles.data.map((profile) => (
                <li key={profile.id}>
                  <NavLink to={`/profiles/${profile.id}`}>
                    <b>
                      <bdi>{profile.name}</bdi>
                    </b>{" "}
                    <span>{usedBy(profile)}</span>
                  </NavLink>
                </li>
              ))}
            </ul>
          </nav>
          <Routes>
            <Route index element={<Navigate to={`/profiles/${profiles.data[0]?.id ?? "new"}`} replace />} />
            <Route path="new" element={<NewProfile profiles={profiles.data} />} />
            <Route path=":id" element={<Chosen />} />
          </Routes>
        </div>
      )}
    </>
  );
}

const usedBy = ({ is_default, movies, series }: Profile) =>
  [
    is_default && "Default",
    movies > 0 && plural(movies, "movie"),
    series > 0 && plural(series, "series", "series"),
    movies + series === 0 && "Not used",
  ]
    .filter(Boolean)
    .join(", ");

function Chosen() {
  // Read here, because a page that was just opened can be drawn before the one around it is.
  const { data: profiles = [] } = useQuery(profilesQuery);
  const id = numberIn(useParams().id ?? "") ?? 0;
  const { data: progress } = useQuery(progressQuery);
  const languages = useQuery({
    ...languagesQuery,
    refetchInterval: progress && isReading(progress) ? 15_000 : false,
  });
  const roots = useQuery(rootsQuery);
  const names = useLanguageNames();
  const failed = [languages, roots].find(({ data, error }) => error && !data);
  if (failed?.error)
    return (
      <section className="editor">
        <Failure problem={failed.error} onRetry={failed.refetch} />
      </section>
    );
  if (!languages.data || !roots.data || !names) return null;
  return (
    <ProfileEditor
      key={id}
      id={id}
      profiles={profiles}
      languages={languages.data}
      names={names}
      roots={roots.data}
    >
      <section className="editor">
        <Empty title="There is no such profile.">
          <p>
            <Link to="/profiles">Open the default one</Link>
          </p>
        </Empty>
      </section>
    </ProfileEditor>
  );
}

const PLAIN: Policy = { rules: [], count_text: true, count_picture: true, hearing_impaired: "accept" };

function NewProfile({ profiles }: { profiles: Profile[] }) {
  const [{ name, from }, setFresh] = useState(() => keptFresh() ?? { name: "", from: "" });
  const say = (some: Partial<Fresh>) => {
    const next = { name, from, ...some };
    setFresh(next);
    keepFresh(next.name.trim() ? next : null);
  };
  const isHere = useIsHere();
  const navigate = useNavigate();
  const { letGo, question } = useLeaving({
    isUnsaved: name.trim() !== "",
    children: "The new profile is not made then.",
    onLeave: () => keepFresh(null),
  });
  const making = useAction(async () => {
    const policy = policyOf(profiles.find(({ id }) => `${id}` === from) ?? PLAIN);
    const made = await ok(api.POST("/api/v1/profiles", { body: { ...policy, name } }));
    queryClient.setQueryData(profilesQuery.queryKey, (now) => now && [...now, made]);
    forget(profilesQuery);
    if (keptFresh()?.name === name) keepFresh(null);
    if (!isHere.current) return;
    letGo();
    navigate(`/profiles/${made.id}`, { replace: true });
  });
  return (
    <section className="editor">
      <Heading level={2} title="New profile">
        New profile
      </Heading>
      <form
        className="form"
        onSubmit={(event: FormEvent) => {
          event.preventDefault();
          making.start();
        }}
      >
        <Field label="Name" value={name} onChange={(name) => say({ name })} />
        <label className="input">
          <b>Languages</b>
          <select value={from} onChange={({ target }) => say({ from: target.value })}>
            <option value="">None yet</option>
            {profiles.map((profile) => (
              <option key={profile.id} value={profile.id}>
                As in {isolated(profile.name)}
              </option>
            ))}
          </select>
        </label>
        {making.problem && <Failure problem={making.problem} />}
        <Button primary busy={making.busy} waiting="Creating…" disabled={!name.trim()}>
          Create profile
        </Button>
      </form>
      {question}
    </section>
  );
}
