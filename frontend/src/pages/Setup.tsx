import { useQueries, useQuery } from "@tanstack/react-query";
import { type FormEvent, type ReactNode, useEffect, useState } from "react";
import { Link, Navigate, useNavigate, useParams } from "react-router";
import {
  api,
  forget,
  isReading,
  languagesQuery,
  ok,
  type Profile,
  type Progress,
  profilesQuery,
  progressQuery,
  queryClient,
  type Root,
  rootsQuery,
  type Server,
  serversQuery,
  sessionQuery,
  useAction,
} from "../api";
import { Button } from "../components/Button";
import { ConnectServer, KINDS } from "../components/ConnectServer";
import { Failure } from "../components/Failure";
import { Field } from "../components/Field";
import { Folders } from "../components/Folders";
import { Heading } from "../components/Heading";
import { Languages } from "../components/Languages";
import { Path } from "../components/Path";
import { count, plural } from "../components/text";
import { HOME } from "../shell";

type Step = "server" | "libraries" | "languages";
const STEPS: readonly Step[] = ["server", "libraries", "languages"];
const NAMES: Record<Step, string> = {
  server: "Media server",
  libraries: "Libraries",
  languages: "Wanted languages",
};

/** The step without which SubMon has nothing to show. */
export function missingStep(servers: Server[], roots: Root[]): Step | null {
  if (servers.length === 0) return "server";
  return roots.length === 0 ? "libraries" : null;
}

/** The first step that is not done, as far as the server knows. Null when all are. */
export function nextStep(servers: Server[], roots: Root[], profile: Profile | undefined): Step | null {
  const missing = missingStep(servers, roots);
  if (missing) return missing;
  // SubMon makes a first profile by itself. Every time somebody saves it, its version goes up.
  if (profile?.version === 1) return "languages";
  return null;
}

export default function Setup() {
  const { data: session } = useQuery(sessionQuery);
  if (session?.state !== "signed_in")
    return (
      <Frame current="password">
        <PasswordStep />
      </Frame>
    );
  return <Steps />;
}

function Steps() {
  const { step } = useParams();
  const [servers, roots, profiles, languages] = useQueries({
    queries: [serversQuery, rootsQuery, profilesQuery, languagesQuery],
  });
  const failed = [servers, roots, profiles].find(({ error, data }) => error && !data);
  if (failed?.error) return <Failure problem={failed.error} onRetry={failed.refetch} />;
  if (!servers.data || !roots.data || !profiles.data) return null;

  const [server] = servers.data;
  const [profile] = profiles.data;
  const next = nextStep(servers.data, roots.data, profile);
  if (step === "done") return <Done server={server} roots={roots.data} next={next} />;
  const current = STEPS.find((each) => each === step);
  if (!current || (current === "libraries" && !server))
    return <Navigate to={`/setup/${next ?? "done"}`} replace />;

  const names = profile?.rules.map(
    ({ language }) => languages.data?.find(({ code }) => code === language)?.name ?? language,
  );
  const done = {
    server: server?.name,
    libraries: roots.data.length > 0 ? plural(roots.data.length, "folder") : undefined,
    languages: profile && profile.version > 1 ? names?.join(", ") : undefined,
  };
  return (
    <Frame current={current} done={done}>
      {current === "server" && <ServerStep server={server} />}
      {current === "libraries" && server && (
        <LibrariesStep server={server} hasRoots={roots.data.length > 0} />
      )}
      {current === "languages" && <LanguagesStep />}
    </Frame>
  );
}

interface FrameProps {
  current: Step | "password";
  /** What each step came to. */
  done?: Record<Step, string | undefined>;
  children: ReactNode;
}

function Frame({ current, done, children }: FrameProps) {
  return (
    <>
      <div className="head">
        <h1>Set up SubMon</h1>
      </div>
      <div className="sided">
        <nav aria-label="Steps">
          <ol className="side steps">
            <li aria-current={current === "password" ? "step" : undefined}>
              <b>Password</b>
              {done && <span>Set</span>}
            </li>
            {STEPS.map((step) => {
              const text = (
                <>
                  <b>{NAMES[step]}</b>
                  {done?.[step] && (
                    <span>
                      <bdi>{done[step]}</bdi>
                    </span>
                  )}
                </>
              );
              const canOpen = done && (step !== "libraries" || done.server !== undefined);
              return (
                <li key={step} aria-current={current === step ? "step" : undefined}>
                  {canOpen ? <Link to={`/setup/${step}`}>{text}</Link> : text}
                </li>
              );
            })}
          </ol>
        </nav>
        <section>{children}</section>
      </div>
    </>
  );
}

function PasswordStep() {
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const [differs, setDiffers] = useState(false);
  const navigate = useNavigate();
  const { start, busy, problem } = useAction(async () => {
    const session = await ok(api.POST("/api/v1/setup", { body: { password } }));
    navigate("/setup/server", { replace: true });
    queryClient.setQueryData(sessionQuery.queryKey, session);
  });

  function submit(event: FormEvent) {
    event.preventDefault();
    setDiffers(password !== again);
    if (password === again) start();
  }

  return (
    <form className="form" onSubmit={submit}>
      <Heading level={2} title="Set up">
        Choose a password
      </Heading>
      <Field
        label="Password"
        type="password"
        autoComplete="new-password"
        value={password}
        onChange={setPassword}
        hint="At least 10 characters"
        focused
      />
      <Field
        label="The same password again"
        type="password"
        autoComplete="new-password"
        value={again}
        onChange={setAgain}
      />
      {differs && <Failure problem={new Error("The two passwords are not the same.")} />}
      {!differs && problem && (
        <Failure
          problem={problem}
          {...(problem.code === "already_set_up" && { onRetry: () => forget(sessionQuery) })}
        />
      )}
      <Button primary busy={busy} waiting="Setting…">
        Set password
      </Button>
    </form>
  );
}

function ServerStep({ server }: { server: Server | undefined }) {
  const [changes, setChanges] = useState(false);
  const navigate = useNavigate();
  const goOn = () => navigate("/setup/libraries");
  // Its address may have changed by itself, when the server began to use https.
  const { start: change, busy } = useAction(async () => {
    await queryClient.refetchQueries(serversQuery);
    setChanges(true);
  });
  return (
    <>
      <Heading level={2}>{NAMES.server}</Heading>
      {server && !changes ? (
        <>
          <dl className="facts">
            <dt>Connected to</dt>
            <dd>
              <bdi>{server.name}</bdi>
            </dd>
            <dt>Kind</dt>
            <dd>{KINDS[server.kind]}</dd>
            <dt>Address</dt>
            <dd>
              <Path>{server.address}</Path>
            </dd>
          </dl>
          {server.problem_message && <p className="need">{server.problem_message}</p>}
          <div className="buttons">
            <Button primary onClick={goOn}>
              Continue
            </Button>
            <Button busy={busy} waiting="Opening…" onClick={change}>
              Connect again or change it
            </Button>
          </div>
        </>
      ) : (
        <>
          <ConnectServer
            server={server}
            onConnected={() => {
              setChanges(false);
              goOn();
            }}
          />
          <p className="skip-step">
            {changes ? (
              <button type="button" onClick={() => setChanges(false)}>
                Cancel
              </button>
            ) : (
              <Link to="/setup/languages">Do this later in Settings</Link>
            )}
          </p>
        </>
      )}
    </>
  );
}

function LibrariesStep({ server, hasRoots }: { server: Server; hasRoots: boolean }) {
  const navigate = useNavigate();
  const goOn = () => navigate("/setup/languages");
  return (
    <>
      <Heading level={2}>{NAMES.libraries}</Heading>
      <Folders server={server}>
        {hasRoots && (
          <Button primary onClick={goOn}>
            Continue
          </Button>
        )}
      </Folders>
      {!hasRoots && (
        <p className="skip-step">
          <Link to="/setup/languages">Do this later in Settings</Link>
        </p>
      )}
    </>
  );
}

function LanguagesStep() {
  const navigate = useNavigate();
  return (
    <>
      <Heading level={2}>{NAMES.languages}</Heading>
      <Languages onSaved={() => navigate("/setup/done")} />
      <p className="skip-step">
        <Link to="/setup/done">Do this later</Link>
      </p>
    </>
  );
}

interface DoneProps {
  server: Server | undefined;
  roots: Root[];
  next: Step | null;
}

function Done({ server, roots, next }: DoneProps) {
  const { data: progress, dataUpdatedAt, error, refetch } = useQuery(progressQuery);
  // Together with the numbers about the work, so that the page does not show two different moments.
  useEffect(() => {
    if (dataUpdatedAt) forget(rootsQuery);
  }, [dataUpdatedAt]);
  const title = !server || roots.length === 0 ? "SubMon has no library yet" : "Your library";

  return (
    <>
      <div className="head">
        <Heading>{title}</Heading>
      </div>
      <section className="part">
        {error && !progress && <Failure problem={error} onRetry={refetch} />}
        {roots.length > 0 && progress && (
          <>
            <p role="status">{readingState(progress, roots)}</p>
            <table>
              <thead>
                <tr>
                  <th scope="col">Folder</th>
                  <th scope="col">State</th>
                  <th scope="col" className="num">
                    Videos
                  </th>
                </tr>
              </thead>
              <tbody>
                {roots.map((root) => (
                  <tr key={root.id}>
                    <th scope="row">
                      <bdi>{root.name}</bdi>{" "}
                      <span className="quiet block">
                        <Path>{root.path}</Path>
                      </span>
                    </th>
                    <td className={stateOf(root).isProblem ? "need" : undefined}>{stateOf(root).text}</td>
                    <td className="num">{count(root.videos)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <dl className="facts num-facts">
              <dt>Videos left to read</dt>
              <dd>{count(progress.probes)}</dd>
              <dt>Subtitles left to check</dt>
              <dd>{count(progress.checks)}</dd>
            </dl>
          </>
        )}
        {next && (
          <p>
            Still to do: <Link to={`/setup/${next}`}>{NAMES[next]}</Link>
          </p>
        )}
        <Link className="button primary" to={HOME}>
          Open SubMon
        </Link>
      </section>
    </>
  );
}

export function readingState(progress: Progress, roots: Root[]): string {
  const { scans, probes, checks, paused, running, waiting } = progress;
  if (paused && !running && scans + probes + checks > 0)
    return "SubMon is paused. It reads the rest when it goes on.";
  const isScanning = roots.some(({ scan }) => scan?.state === "queued" || scan?.state === "running");
  if (isReading(progress) || isScanning) return "SubMon is reading your files. You can use it meanwhile.";
  if (roots.some((root) => root.scan?.state !== "done" || stateOf(root).isProblem))
    return "Not every folder could be read. The list says why.";
  if (waiting > 0) return "The files are read. SubMon still has to ask the media server about some of them.";
  return "Everything is read.";
}

function stateOf({ scan, health_message }: Root): { text: string; isProblem: boolean } {
  switch (scan?.state) {
    case "queued":
      return { text: "Waiting", isProblem: false };
    case "running":
      return { text: `Scanning, ${plural(scan.files_seen, "file")} so far`, isProblem: false };
    case "done":
      return { text: health_message ?? "Scanned", isProblem: health_message != null };
    case undefined:
      return { text: "Not scanned yet", isProblem: false };
    default:
      return { text: scan?.error ?? health_message ?? "The scan did not finish.", isProblem: true };
  }
}
