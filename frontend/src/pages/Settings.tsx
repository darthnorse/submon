import {
  type QueryKey,
  queryOptions,
  skipToken,
  type UseQueryOptions,
  useQuery,
} from "@tanstack/react-query";
import { type FormEvent, useEffect, useId, useRef, useState } from "react";
import { Link, Navigate, NavLink, Route, Routes, useNavigate, useParams } from "react-router";
import {
  type ApiProblem,
  api,
  forget,
  librariesQuery,
  ok,
  progressQuery,
  providersQuery,
  queryClient,
  type Root,
  rootsQuery,
  type Server,
  serversQuery,
  settingsQuery,
  useAction,
  useIsHere,
  type Settings as Values,
} from "../api";
import { Button } from "../components/Button";
import { Choice } from "../components/Choice";
import { ConnectServer } from "../components/ConnectServer";
import { Empty } from "../components/Empty";
import { Failure } from "../components/Failure";
import { Field } from "../components/Field";
import { Folders, isConfirmable } from "../components/Folders";
import { Heading } from "../components/Heading";
import { PAUSED_TEXT, PauseButton } from "../components/Progress";
import { ProviderSite } from "../components/ProviderSite";
import { Reserve } from "../components/Reserve";
import { isScanning, RootFolder, UNFINISHED } from "../components/RootFolder";
import { SCHEDULES, TIMING_CHECKS } from "../components/reasons";
import { optionsOf, Select } from "../components/Select";
import { ServerStatus } from "../components/ServerStatus";
import { leaveEverywhere } from "../components/signOut";
import { isolated } from "../components/text";
import { useTheme } from "../components/theme";

const SECTIONS = [
  ["server", "Media server"],
  ["libraries", "Libraries"],
  ["providers", "Subtitle providers"],
  ["reading", "Reading"],
  ["appearance", "Appearance"],
  ["account", "Account"],
] as const;

export default function Settings() {
  return (
    <>
      <div className="head">
        <h1>Settings</h1>
      </div>
      <div className="sided">
        <nav aria-label="Sections">
          <ul className="side">
            {SECTIONS.map(([path, name]) => (
              <li key={path}>
                <NavLink to={`/settings/${path}`}>
                  <b>{name}</b>
                </NavLink>
              </li>
            ))}
          </ul>
        </nav>
        <section>
          <Routes>
            <Route path="server" element={<MediaServer />} />
            <Route path="server/sign-in" element={<ChangeServer purpose="sign-in" title="Sign in again" />} />
            <Route
              path="server/address"
              element={<ChangeServer purpose="address" title="Change address" />}
            />
            <Route
              path="server/switch"
              element={<ChangeServer purpose="switch" title="Switch to another server" />}
            />
            <Route path="libraries" element={<Libraries />} />
            <Route path="libraries/add" element={<AddFolders />} />
            <Route path="libraries/:id" element={<ChangeFolder />} />
            <Route path="providers" element={<Providers />} />
            <Route path="reading" element={<Reading />} />
            <Route path="appearance" element={<Appearance />} />
            <Route path="account" element={<Account />} />
            <Route path="*" element={<Navigate to="/settings/server" replace />} />
          </Routes>
        </section>
      </div>
    </>
  );
}

const Title = ({ children }: { children: string }) => (
  <Heading level={2} title={`${children}, Settings`}>
    {children}
  </Heading>
);

/** For forms: what they begin with is asked for anew, not taken from what another page saw. */
function useFresh<Data, Key extends QueryKey>(query: UseQueryOptions<Data, Error, Data, Key>) {
  const [opened] = useState(Date.now);
  const { data, dataUpdatedAt, error, refetch } = useQuery({ ...query, refetchOnMount: "always" });
  return { data: dataUpdatedAt >= opened ? data : undefined, error, refetch };
}

const afterConnecting = ({ roots_to_link }: Server) =>
  roots_to_link.length > 0 ? "/settings/libraries/add" : "/settings/server";

function MediaServer() {
  // SubMon reads the server by itself, and stores how that went.
  const { data, error, refetch } = useQuery({
    ...serversQuery,
    refetchOnMount: "always",
    refetchInterval: ({ state }) => (state.data?.some(({ reading }) => reading) ? 2_000 : 5_000),
  });
  const navigate = useNavigate();
  if (!data) return error && <Failure problem={error} onRetry={refetch} />;
  const [server] = data;
  if (server)
    return (
      <>
        <Title>Media server</Title>
        <ServerStatus server={server} />
      </>
    );
  return (
    <>
      <Title>Connect a media server</Title>
      <ConnectServer onConnected={() => navigate("/settings/libraries/add")} />
    </>
  );
}

function ChangeServer({ purpose, title }: { purpose: "sign-in" | "address" | "switch"; title: string }) {
  const { data, error, refetch } = useFresh(serversQuery);
  const navigate = useNavigate();
  const [server] = data ?? [];
  if (data && !server) return <Navigate to="/settings/server" replace />;
  return (
    <>
      <Title>{title}</Title>
      {error && !data && <Failure problem={error} onRetry={refetch} />}
      {server && (
        <ConnectServer
          server={server}
          purpose={purpose}
          onConnected={(connected) => navigate(afterConnecting(connected))}
        />
      )}
      <p className="apart">
        <Link to="/settings/server">Cancel</Link>
      </p>
    </>
  );
}

interface NotSaved {
  root: Root;
  problem: ApiProblem;
}
/** Changes that were refused after the owner had left their form. */
const notSavedQuery = queryOptions<NotSaved[]>({ queryKey: ["not saved"], queryFn: skipToken });
queryClient.setQueryDefaults(notSavedQuery.queryKey, { gcTime: Number.POSITIVE_INFINITY });
const noteNotSaved = (id: number, ...more: NotSaved[]) =>
  queryClient.setQueryData(notSavedQuery.queryKey, (now = []) => [
    ...now.filter(({ root }) => root.id !== id),
    ...more,
  ]);

function Libraries() {
  const { data: notSaved } = useQuery(notSavedQuery);
  const { data: servers } = useQuery(serversQuery);
  const {
    data: all,
    error,
    refetch,
  } = useQuery({
    ...rootsQuery,
    refetchOnMount: "always",
    refetchInterval: ({ state }) => (state.data?.some(isScanning) ? 2_000 : 15_000),
  });
  const [removed, setRemoved] = useState<Root | null>(null);
  const note = useRef<HTMLParagraphElement>(null);
  // The button that was pressed is gone with its folder.
  useEffect(() => {
    if (removed) note.current?.focus();
  }, [removed]);
  const roots = all?.filter(({ id }) => id !== removed?.id);

  function forgetRoot(root: Root) {
    setRemoved(root);
    forget(rootsQuery, serversQuery, progressQuery, librariesQuery(root.server_id));
  }

  return (
    <>
      <Title>Libraries</Title>
      {removed && (
        <p ref={note} tabIndex={-1} role="status">
          <bdi>{removed.name}</bdi> was removed.
        </p>
      )}
      {notSaved?.map(({ root, problem }) => (
        <div className="failure" role="alert" key={root.id}>
          <p>
            The changes to <bdi>{root.name}</bdi> were not saved. {problem.message}
          </p>
          <Button onClick={() => noteNotSaved(root.id)}>Close</Button>
        </div>
      ))}
      {error && !all && <Failure problem={error} onRetry={refetch} />}
      {roots?.map((root) => (
        <RootFolder key={root.id} root={root} onRemoved={() => forgetRoot(root)} />
      ))}
      {roots?.length === 0 && <Empty title="No folder was added yet." />}
      {roots && servers && (
        <p className={roots.length > 0 ? "apart" : undefined}>
          {servers.length > 0 ? (
            <Link className={roots.length > 0 ? "button" : "button primary"} to="/settings/libraries/add">
              Add folders
            </Link>
          ) : (
            <Link to="/settings/server">Connect a media server first</Link>
          )}
        </p>
      )}
    </>
  );
}

function AddFolders() {
  const { data, error, refetch } = useQuery(serversQuery);
  const [server] = data ?? [];
  if (data && !server) return <Navigate to="/settings/server" replace />;
  return (
    <>
      <Title>Folders of the media server</Title>
      {error && !data && <Failure problem={error} onRetry={refetch} />}
      {server && (
        <Folders server={server}>
          <Link className="button primary" to="/settings/libraries">
            Done
          </Link>
        </Folders>
      )}
    </>
  );
}

function ChangeFolder() {
  const { id } = useParams();
  const { data, error, refetch } = useFresh(rootsQuery);
  const root = data?.find((each) => String(each.id) === id);
  if (data && !root) return <Navigate to="/settings/libraries" replace />;
  if (error && !data) return <Failure problem={error} onRetry={refetch} />;
  return (
    root && (
      <>
        <Title>{`Change ${isolated(root.name)}`}</Title>
        <FolderForm key={root.id} root={root} />
      </>
    )
  );
}

const linesOf = (text: string) =>
  text
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);

function FolderForm({ root: now }: { root: Root }) {
  /** Another tab can change it meanwhile, which is no change of the owner's here. */
  const [root] = useState(now);
  const [path, setPath] = useState(root.path);
  const [exclusions, setExclusions] = useState(root.exclusions.join("\n"));
  /** The path that SubMon is not sure about, which the owner may use all the same. */
  const [unsure, setUnsure] = useState<string | null>(null);
  /** The owner was told of a change of a file that is unfinished, and may give that up. */
  const [unfinished, setUnfinished] = useState<string | null>(null);
  const navigate = useNavigate();
  const isHere = useIsHere();
  const field = useId();
  const saving = useAction(async (confirm: boolean, leave_unfinished: boolean) => {
    const lines = linesOf(exclusions);
    const changes = {
      ...(path !== root.path && { path }),
      ...(lines.join("\n") !== root.exclusions.join("\n") && { exclusions: lines }),
    };
    noteNotSaved(root.id);
    if (Object.keys(changes).length > 0) {
      const params = { path: { id: root.id } };
      try {
        await ok(
          api.PATCH("/api/v1/roots/{id}", { params, body: { ...changes, confirm, leave_unfinished } }),
        );
      } catch (error) {
        const { code } = error as { code?: string };
        // It is looked at after the path, so that the path is confirmed when this is refused.
        if (code === UNFINISHED) setUnfinished(path);
        else setUnsure(isConfirmable(code) ? path : null);
        if (!isHere.current) noteNotSaved(root.id, { root, problem: error as ApiProblem });
        throw error;
      }
      forget(rootsQuery, progressQuery, librariesQuery(root.server_id));
    }
    if (isHere.current) navigate("/settings/libraries");
  });

  return (
    <form
      className="form"
      onSubmit={(event: FormEvent) => {
        event.preventDefault();
        saving.start(false, false);
      }}
    >
      <Field label="Path" value={path} onChange={setPath} />
      <div className="input">
        <label htmlFor={field}>Left out</label>
        <textarea
          id={field}
          rows={4}
          value={exclusions}
          onChange={(event) => setExclusions(event.target.value)}
          spellCheck={false}
          autoCapitalize="none"
          aria-describedby={`${field}-hint`}
        />
        <p id={`${field}-hint`} className="quiet">
          One on each line: a name such as Extras or *.iso, or a path in this folder such as Kids/Old
        </p>
      </div>
      {saving.problem && <Failure problem={saving.problem} />}
      <div className="buttons">
        <Button primary busy={saving.busy} waiting="Saving…">
          Save
        </Button>
        {unfinished === path && !saving.busy ? (
          <Button onClick={() => saving.start(unsure === path, true)}>Change the path anyway</Button>
        ) : (
          unsure === path &&
          !saving.busy && <Button onClick={() => saving.start(true, false)}>Use this folder anyway</Button>
        )}
        <Link className="button" to="/settings/libraries">
          Cancel
        </Link>
      </div>
    </form>
  );
}

function Providers() {
  const { data, error, refetch } = useQuery({ ...providersQuery, refetchOnMount: "always" });
  return (
    <>
      <Title>Subtitle providers</Title>
      {error && !data && <Failure problem={error} onRetry={refetch} />}
      {data && (
        <p className="quiet">
          SubMon searches all sites that are on, and takes what fits best. It only saves subtitles in the
          library folders where you allow it. <Link to="/settings/libraries">Libraries</Link>
        </p>
      )}
      {data?.map((provider) => (
        <ProviderSite key={provider.id} provider={provider} />
      ))}
      {data?.some(({ is_on, limit }) => is_on && limit === "told") && <Reserve />}
    </>
  );
}

function Reading() {
  const { data, error, refetch } = useQuery(settingsQuery);
  return (
    <>
      <Title>Reading</Title>
      {error && !data && <Failure problem={error} onRetry={refetch} />}
      {data && <ReadingForm stored={data} />}
    </>
  );
}

const upTo = (most: number) => Array.from({ length: most }, (_, n) => [`${n + 1}`, `${n + 1}`] as const);

type Changes = Partial<Pick<Values, "probe_workers" | "language_workers" | "schedule" | "timing_check">>;

function ReadingForm({ stored }: { stored: Values }) {
  const [changes, setChanges] = useState<Changes>({});
  const [saved, setSaved] = useState(false);
  const values = { ...stored, ...changes };
  const hasChanges = Object.keys(changes).length > 0;
  const saving = useAction(async () => {
    const answer = await ok(api.PATCH("/api/v1/settings", { body: changes }));
    queryClient.setQueryData(settingsQuery.queryKey, answer);
    forget(progressQuery);
    // What was changed while this was on its way still has to be saved.
    setChanges((now) => {
      const open = Object.entries(now).filter(([name, value]) => changes[name as keyof Changes] !== value);
      return Object.fromEntries(open);
    });
    setSaved(true);
  });

  function change(more: Changes) {
    setSaved(false);
    setChanges((now) => ({ ...now, ...more }));
  }

  return (
    <>
      <form
        onSubmit={(event: FormEvent) => {
          event.preventDefault();
          saving.start();
        }}
      >
        <div className="rows-of-fields">
          <Select
            label="Look for changes"
            value={values.schedule}
            options={optionsOf(SCHEDULES)}
            onChange={(schedule) => change({ schedule })}
          />
          <Select
            label="Videos read at once"
            value={`${values.probe_workers}`}
            options={upTo(stored.most_probe_workers)}
            onChange={(chosen) => change({ probe_workers: Number(chosen) })}
          />
          <Select
            label="Subtitles checked at once"
            value={`${values.language_workers}`}
            options={upTo(stored.most_language_workers)}
            onChange={(chosen) => change({ language_workers: Number(chosen) })}
          />
          <Select
            label="Check the timing of downloads"
            value={values.timing_check}
            options={optionsOf(TIMING_CHECKS)}
            onChange={(timing_check) => change({ timing_check })}
            hint="This can read the whole video, which takes minutes for a large one on a slow disk."
          />
        </div>
        {saving.problem && <Failure problem={saving.problem} />}
        <div className="buttons">
          <Button primary busy={saving.busy} waiting="Saving…" disabled={!hasChanges}>
            Save
          </Button>
          <p role="status">{saved && !hasChanges && "Saved"}</p>
        </div>
      </form>
      <div className="apart pause">
        {stored.paused && <p>{PAUSED_TEXT}</p>}
        <PauseButton paused={stored.paused} />
      </div>
    </>
  );
}

function Appearance() {
  const { theme, choose } = useTheme();
  return (
    <>
      <Title>Appearance</Title>
      <Choice
        label="Theme"
        value={theme}
        options={[
          ["device", "Same as this device"],
          ["light", "Light"],
          ["dark", "Dark"],
        ]}
        onChange={choose}
      />
    </>
  );
}

function Account() {
  const navigate = useNavigate();
  const signOut = useAction(async () => {
    await ok(api.POST("/api/v1/logout"));
    navigate("/", { replace: true });
    leaveEverywhere();
  });
  return (
    <>
      <Title>Account</Title>
      {signOut.problem && <Failure problem={signOut.problem} />}
      <Button busy={signOut.busy} waiting="Signing out…" onClick={signOut.start}>
        Sign out
      </Button>
    </>
  );
}
