import { useQuery } from "@tanstack/react-query";
import { type FormEvent, useEffect, useRef, useState } from "react";
import { type ApiProblem, api, ok, useAction } from "../api";
import type { components } from "../api-types";
import { Button } from "./Button";
import type { Connecting } from "./ConnectServer";
import { copy } from "./copy";
import { Failure } from "./Failure";
import { Field } from "./Field";

type SignIn = components["schemas"]["PlexSignIn"];

interface Props extends Connecting {
  way: "window" | "code";
  /** Entered before signing in, or empty. */
  address: string;
  onBlocked: () => void;
}

const OVER = ["expired", "not_found"];
/** With these, another address may help, and the same sign-in still works. */
const ABOUT_THE_ADDRESS = ["unreachable", "encryption_required", "wrong_server"];

export function PlexSignIn({ way, address, onBlocked, ...connecting }: Props) {
  const [started, setStarted] = useState<{ signIn: SignIn; way: Props["way"] } | null>(null);
  const [asked, setAsked] = useState(way);
  const [blocked, setBlocked] = useState(false);
  const opened = useRef<Window | null>(null);

  const begin = useAction(async (withCode: boolean) => {
    opened.current?.close();
    // Browsers only allow a window that opens in the click itself, before SubMon has its address.
    const popup = withCode ? null : window.open("", "_blank", "popup,width=820,height=720");
    const isBlocked = !withCode && !popup;
    setBlocked(isBlocked);
    if (isBlocked) onBlocked();
    opened.current = popup;
    const link = withCode || isBlocked;
    setAsked(link ? "code" : "window");
    try {
      const signIn = await ok(api.POST("/api/v1/servers/plex/sign-in", { body: { link } }));
      if (popup && !popup.closed && signIn.window) popup.location.href = signIn.window;
      setStarted({ signIn, way: link ? "code" : "window" });
    } catch (error) {
      popup?.close();
      throw error;
    }
  });

  const signIn = started?.way === way ? started.signIn : null;
  const { data, error } = useQuery({
    queryKey: ["plex", signIn?.id],
    queryFn: () =>
      ok(api.GET("/api/v1/servers/plex/sign-in/{id}", { params: { path: { id: signIn?.id ?? "" } } })),
    enabled: signIn !== null,
    retry: false,
    gcTime: 0,
    staleTime: Number.POSITIVE_INFINITY,
    refetchInterval: ({ state }) =>
      state.data?.state === "ready" || OVER.includes((state.error as ApiProblem | null)?.code ?? "")
        ? false
        : 2_000,
    // The owner is in Plex's window meanwhile.
    refetchIntervalInBackground: true,
  });
  const isReady = data?.state === "ready";
  useEffect(() => {
    if (isReady) opened.current?.close();
  }, [isReady]);

  // biome-ignore lint/correctness/useExhaustiveDependencies: Another way leaves the window behind as well.
  useEffect(() => () => opened.current?.close(), [way]);

  const again = () => {
    connecting.leave();
    setStarted(null);
    begin.start(way === "code");
  };
  const problem = error as ApiProblem | null;
  const isOver =
    OVER.includes(problem?.code ?? "") || (signIn && OVER.includes(connecting.problem?.code ?? ""));

  if (!signIn)
    return (
      <div className="form">
        {blocked && <Blocked />}
        {begin.problem && asked === way && <Failure problem={begin.problem} />}
        <Button primary busy={begin.busy} waiting="Asking Plex…" onClick={() => begin.start(way === "code")}>
          {way === "code" ? "Get a code" : "Sign in with Plex"}
        </Button>
      </div>
    );
  if (isOver)
    return (
      <div className="form">
        <Failure problem={problem ?? (connecting.problem as ApiProblem)} />
        <Button primary busy={begin.busy} waiting="Asking Plex…" onClick={again}>
          Start again
        </Button>
      </div>
    );
  if (data && isReady)
    return (
      <ChooseServer
        key={signIn.id}
        signIn={signIn.id}
        address={address}
        servers={data.servers}
        onAgain={again}
        {...connecting}
      />
    );
  return (
    <div className="form">
      {blocked && <Blocked />}
      {signIn.code ? <Code code={signIn.code} /> : <WindowLink address={signIn.window} />}
      <p className="quiet" role="status">
        {problem ? `${problem.message} SubMon keeps trying.` : "Waiting for you to sign in at Plex…"}
      </p>
    </div>
  );
}

const Blocked = () => <p>Your browser did not open the window of Plex. A code works as well.</p>;

function WindowLink({ address }: { address: string | null }) {
  return (
    <p>
      Sign in at Plex in the window that opened.{" "}
      {address && (
        <a href={address} target="_blank" rel="noreferrer">
          Open it again
        </a>
      )}
    </p>
  );
}

function Code({ code }: { code: string }) {
  const [copied, setCopied] = useState<boolean | null>(null);
  return (
    <>
      <p>
        Open{" "}
        <a href="https://plex.tv/link" target="_blank" rel="noreferrer">
          plex.tv/link
        </a>{" "}
        and type this code.
      </p>
      <div className="code">
        <output aria-label="Code">{code}</output>
        <button type="button" onClick={async () => setCopied(await copy(code))}>
          {copied === null ? "Copy" : copied ? "Copied" : "Not copied"}
        </button>
      </div>
    </>
  );
}

interface ChooseProps extends Connecting {
  signIn: string;
  address: string;
  servers: components["schemas"]["PlexServer"][];
  onAgain: () => void;
}

function ChooseServer({ signIn, address: typed, servers, onAgain, connect, busy, problem }: ChooseProps) {
  const [chosen, setChosen] = useState(servers.find(({ owned }) => owned)?.server_id);
  const [address, setAddress] = useState(typed);
  const [asksAddress, setAsksAddress] = useState(typed !== "");
  if (!asksAddress && ABOUT_THE_ADDRESS.includes(problem?.code ?? "")) setAsksAddress(true);

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!chosen) return;
    const body = { sign_in: signIn, server_id: chosen, address: address.trim() };
    connect((replaces) => ok(api.POST("/api/v1/servers/plex/choose", { body: { ...body, ...replaces } })));
  }

  if (servers.length === 0)
    return (
      <div className="form">
        <p>This Plex account has no media server. Sign in with the account that owns yours.</p>
        <Button onClick={onAgain}>Start again</Button>
      </div>
    );
  return (
    <form className="form" onSubmit={submit}>
      <fieldset className="options">
        <legend>Servers of this account</legend>
        {servers.map((server) => (
          <label key={server.server_id}>
            <input
              type="radio"
              name="server"
              checked={server.server_id === chosen}
              disabled={!server.owned}
              onChange={() => setChosen(server.server_id)}
            />
            <span>
              <b>
                <bdi>{server.name}</bdi>
              </b>
              {!server.owned && (
                <span className="quiet block">Shared with you. Only its owner can connect it.</span>
              )}
            </span>
          </label>
        ))}
      </fieldset>
      {problem && <Failure problem={problem} />}
      {asksAddress && (
        <Field
          label="Address of the server"
          value={address}
          onChange={setAddress}
          hint="Such as 192.168.1.10:32400"
          optional
        />
      )}
      <div className="buttons">
        <Button primary busy={busy} waiting="Connecting…" disabled={!chosen}>
          Connect
        </Button>
        <Button onClick={onAgain}>Start again</Button>
      </div>
    </form>
  );
}
