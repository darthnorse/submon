import { type FormEvent, useRef, useState } from "react";
import {
  ApiProblem,
  api,
  forget,
  librariesQuery,
  ok,
  progressQuery,
  queryClient,
  type Server,
  type ServerKind,
  serversQuery,
  useAction,
  useIsHere,
} from "../api";
import { Button } from "./Button";
import { Choice } from "./Choice";
import { Dialog } from "./Dialog";
import { Failure } from "./Failure";
import { Field } from "./Field";
import { PlexSignIn } from "./PlexSignIn";

export const KINDS: Record<ServerKind, string> = { plex: "Plex", jellyfin: "Jellyfin", emby: "Emby" };

/** The server that a new connection takes the place of, and that the owner wants that. */
interface Replaces {
  id?: number;
  confirm: boolean;
}
type Send = (replaces: Replaces) => Promise<Server>;

/** What every way to connect gets. */
export interface Connecting {
  connect: (send: Send) => Promise<void>;
  busy: boolean;
  problem: ApiProblem | null;
  /** Begins another form: what was asked by this one is no longer told. */
  leave: () => void;
}

type Way = "window" | "code" | "password" | "token";
const WAYS: Record<ServerKind, readonly (readonly [Way, string])[]> = {
  plex: [
    ["window", "Sign in with Plex"],
    ["code", "Code for plex.tv/link"],
    ["token", "Address and token"],
  ],
  jellyfin: [
    ["password", "User name and password"],
    ["token", "API key"],
  ],
  emby: [
    ["password", "User name and password"],
    ["token", "API key"],
  ],
};

/** The whole form can do each of these. With one named, it asks only for what that needs. */
type Purpose = "sign-in" | "address" | "switch";

interface Props {
  /** The connected one, to sign in again, change its address or put another in its place. */
  server?: Server | undefined;
  purpose?: Purpose;
  onConnected: (server: Server) => void;
}

const firstWay = (kind: ServerKind): Way => WAYS[kind][0]?.[0] ?? "token";

export function ConnectServer({ server, purpose: first, onConnected }: Props) {
  const [purpose, setPurpose] = useState(first);
  /** What the forms begin with. */
  const [known, setKnown] = useState(first === "switch" ? undefined : server);
  const [kind, setKind] = useState<ServerKind | null>(known?.kind ?? null);
  const [way, setWay] = useState<Way>(known ? firstWay(known.kind) : "token");
  /** Typed for the address alone, before signing in turned out to be needed. */
  const [typed, setTyped] = useState("");
  const [question, setQuestion] = useState<{ send: Send } | null>(null);

  const isHere = useIsHere();
  const form = useRef(0);

  const action = useAction(async (send: Send, confirm: boolean) => {
    const sentFrom = form.current;
    try {
      const connected = await send({ ...(server && { id: server.id }), confirm });
      const goesOn = isHere.current;
      queryClient.setQueryData(serversQuery.queryKey, [connected]);
      queryClient.removeQueries(librariesQuery(connected.id));
      forget(serversQuery, progressQuery);
      setQuestion(null);
      if (goesOn) onConnected(connected);
    } catch (error) {
      const { code } = error as ApiProblem;
      if (code === "one_server") forget(serversQuery);
      // The owner went on to another form, which this is not about.
      if (sentFrom !== form.current) return;
      if (code === "another_server" && !confirm) {
        setQuestion({ send });
        return;
      }
      setQuestion(null);
      throw error;
    }
  });
  const connecting: Connecting = {
    connect: (send) => action.start(send, false),
    busy: action.busy,
    problem: action.problem,
    leave,
  };

  function leave() {
    form.current += 1;
    action.forgive();
  }

  function change(to: ServerKind, by: Way) {
    setKind(to);
    setWay(by);
    leave();
  }

  return (
    <div className="connect">
      {(!purpose || purpose === "switch") && (
        <Choice
          label="Kind"
          value={kind}
          options={Object.entries(KINDS) as [ServerKind, string][]}
          onChange={(chosen) => change(chosen, firstWay(chosen))}
        />
      )}
      {purpose === "address" && known && (
        <WithToken
          kind={known.kind}
          server={known}
          onSignIn={(address) => {
            setKnown({ ...known, address });
            setTyped(address.trim());
            setPurpose("sign-in");
            leave();
          }}
          {...connecting}
        />
      )}
      {purpose !== "address" && kind && (
        <Choice
          label="How to connect"
          value={way}
          options={WAYS[kind]}
          onChange={(chosen) => change(kind, chosen)}
        />
      )}
      {purpose !== "address" && kind && (way === "window" || way === "code") && (
        <PlexSignIn way={way} address={typed} onBlocked={() => setWay("code")} {...connecting} />
      )}
      {purpose !== "address" && way === "password" && kind && kind !== "plex" && (
        <WithPassword key={kind} kind={kind} server={known} {...connecting} />
      )}
      {purpose !== "address" && kind && way === "token" && (
        <WithToken key={kind} kind={kind} server={known} {...connecting} />
      )}
      {question && server && (
        <Dialog
          title="This is another media server"
          action={
            <Button
              primary
              busy={action.busy}
              waiting="Connecting…"
              onClick={() => action.start(question.send, true)}
            >
              Use this server instead
            </Button>
          }
          busy={action.busy}
          onClose={() => setQuestion(null)}
        >
          <p>
            It takes the place of <bdi>{server.name}</bdi>.{" "}
            {server.roots > 0
              ? "What SubMon knows of your files stays and no file is touched, but it forgets which library each folder belongs to. You choose them on the new server next."
              : "No folder was added yet, so nothing is lost."}
          </p>
        </Dialog>
      )}
    </div>
  );
}

interface FormProps extends Connecting {
  kind: ServerKind;
  server?: Server | undefined;
}

const PORTS: Record<ServerKind, number> = { plex: 32400, jellyfin: 8096, emby: 8096 };
const addressHint = (kind: ServerKind) => `Such as 192.168.1.10:${PORTS[kind]}`;
const addressOf = (server: Server | undefined, kind: ServerKind) =>
  server?.kind === kind ? server.address : "";

function WithPassword({ kind, server, connect, busy, problem }: FormProps & { kind: "jellyfin" | "emby" }) {
  const [address, setAddress] = useState(addressOf(server, kind));
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");

  async function submit(event: FormEvent) {
    event.preventDefault();
    const body = { kind, address, username, password };
    await connect((replaces) => ok(api.POST("/api/v1/servers/sign-in", { body: { ...body, ...replaces } })));
    setPassword("");
  }

  return (
    <form className="form" onSubmit={submit}>
      <Field label="Address" value={address} onChange={setAddress} hint={addressHint(kind)} />
      <Field
        label="User name"
        value={username}
        onChange={setUsername}
        hint={`An administrator of ${KINDS[kind]}`}
      />
      <Field
        label="Password"
        type="password"
        value={password}
        onChange={setPassword}
        hint="Used once to sign in, and not stored"
        optional
      />
      {problem && <Failure problem={problem} />}
      <Button primary busy={busy} waiting="Connecting…">
        Connect
      </Button>
    </form>
  );
}

const TOKEN_HINTS: Record<ServerKind, string> = {
  plex: "The X-Plex-Token of the account that owns the server",
  jellyfin: "Made in the dashboard of Jellyfin, under API Keys",
  emby: "Made in the settings of the Emby server, under API Keys",
};

const tokenName = (kind: ServerKind) => (kind === "plex" ? "Token" : "API key");
/** SubMon calls it a token, whatever its field is called. */
export const inWordsOf = (kind: ServerKind, problem: ApiProblem) =>
  problem.code === "token_needed" && kind !== "plex"
    ? new ApiProblem(problem.code, problem.message.replace(/\btoken\b/g, tokenName(kind)))
    : problem;

interface TokenProps extends FormProps {
  /** For the address alone: the token that is stored may do, and whoever has none can sign in. */
  onSignIn?: (address: string) => void;
}

function WithToken({ kind, server, connect, busy, problem, onSignIn }: TokenProps) {
  const [address, setAddress] = useState(addressOf(server, kind));
  const [token, setToken] = useState("");
  const [asksToken, setAsksToken] = useState(!onSignIn);
  if (!asksToken && problem?.code === "token_needed") setAsksToken(true);

  function submit(event: FormEvent) {
    event.preventDefault();
    const body = { kind, address, token };
    connect(({ id, confirm }) =>
      ok(
        id === undefined
          ? api.POST("/api/v1/servers", { body })
          : api.PUT("/api/v1/servers/{id}", { params: { path: { id } }, body: { ...body, confirm } }),
      ),
    );
  }

  return (
    <form className="form" onSubmit={submit}>
      <Field label="Address" value={address} onChange={setAddress} hint={addressHint(kind)} />
      {asksToken && (
        <Field
          label={tokenName(kind)}
          type="password"
          value={token}
          onChange={setToken}
          hint={TOKEN_HINTS[kind]}
          optional={onSignIn !== undefined}
        />
      )}
      {problem && <Failure problem={inWordsOf(kind, problem)} />}
      <div className="buttons">
        <Button primary busy={busy} waiting="Connecting…">
          {onSignIn ? "Save" : "Connect"}
        </Button>
        {onSignIn && asksToken && (
          <Button disabled={busy} onClick={() => onSignIn(address)}>
            Sign in instead
          </Button>
        )}
      </div>
    </form>
  );
}
