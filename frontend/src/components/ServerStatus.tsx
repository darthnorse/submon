import { useState } from "react";
import { Link, useNavigate } from "react-router";
import { ApiProblem, api, askAgain, ok, queryClient, type Server, serversQuery, useAction } from "../api";
import { Button } from "./Button";
import { inWordsOf, KINDS } from "./ConnectServer";
import { Dialog } from "./Dialog";
import { Failure } from "./Failure";
import { Path } from "./Path";
import { plural, when } from "./text";

const OTHER =
  "Another media server answers at this address. Change the address if yours has moved, or switch to the other one.";

/** The connected media server: how it is, and the ways to change it. */
export function ServerStatus({ server }: { server: Server }) {
  const { name, kind, problem, problem_message, token_stored, last_read, roots, roots_to_link } = server;
  /** The name it gave, and the problem that only the reading started by the test can take away. */
  const [answered, setAnswered] = useState<{ name: string; reading?: Server } | null>(null);
  const testing = useAction(async () => {
    setAnswered(null);
    // Its address may have changed by itself, and the stored token only goes to the one that is stored.
    const [now] = await askAgain(serversQuery);
    if (!now) return;
    const body = { kind: now.kind, address: now.address };
    if (!now.problem) {
      const found = await ok(api.POST("/api/v1/servers/test", { body }));
      if (found.same_as !== now.id) throw new ApiProblem("another_server", OTHER);
      setAnswered({ name: found.name });
      return;
    }
    // A test stores nothing. This does, so that SubMon reads the server again right away.
    const path = { id: now.id };
    const connected = await ok(api.PUT("/api/v1/servers/{id}", { params: { path }, body })).catch((error) => {
      throw error.code === "another_server" ? new ApiProblem(error.code, OTHER) : error;
    });
    queryClient.setQueryData(serversQuery.queryKey, [connected]);
    const isRead = connected.problem === "bad_answer";
    setAnswered({ name: connected.name, ...(isRead && { reading: connected }) });
  });
  const { reading } = answered ?? {};
  const isUnchanged =
    reading?.problem === problem &&
    reading?.problem_message === problem_message &&
    reading?.last_read === last_read;
  const needsSignIn = !token_stored || problem === "refused" || testing.problem?.code === "token_needed";

  return (
    <>
      <dl className="facts">
        <dt>Name</dt>
        <dd>
          <bdi>{name}</bdi>
        </dd>
        <dt>Kind</dt>
        <dd>{KINDS[kind]}</dd>
        <dt>Address</dt>
        <dd>
          <Path>{server.address}</Path>
        </dd>
        <dt>Last read</dt>
        <dd>{last_read ? when(last_read) : "not yet"}</dd>
      </dl>
      {problem_message && <p className="need">{problem_message}</p>}
      {!token_stored && !problem_message && (
        <p className="need">SubMon can no longer use its stored sign-in.</p>
      )}
      {roots_to_link.length > 0 && (
        <p className="need">
          {plural(roots_to_link.length, "folder needs its", "folders need their")} library on this server.{" "}
          <Link to="/settings/libraries/add">Choose {roots_to_link.length === 1 ? "it" : "them"}</Link>
        </p>
      )}
      {answered && (
        <p role="status">
          <bdi>{answered.name}</bdi> answered.
          {reading && isUnchanged && " SubMon has started to read its lists again."}
        </p>
      )}
      {testing.problem && <Failure problem={inWordsOf(kind, testing.problem)} />}
      <div className="buttons">
        <Button busy={testing.busy} waiting="Testing…" onClick={testing.start}>
          Test
        </Button>
        <Link className={needsSignIn ? "button primary" : "button"} to="/settings/server/sign-in">
          Sign in again
        </Link>
        <Link className="button" to="/settings/server/address">
          Change address
        </Link>
        <Link className="button" to="/settings/server/switch">
          Switch to another server
        </Link>
      </div>
      <Remove server={server} hasRoots={roots > 0} />
    </>
  );
}

function Remove({ server, hasRoots }: { server: Server; hasRoots: boolean }) {
  const [isAsked, setIsAsked] = useState(false);
  const navigate = useNavigate();
  const { start, busy, problem, forgive } = useAction(async () => {
    await ok(api.DELETE("/api/v1/servers/{id}", { params: { path: { id: server.id } } }));
    // The page begins anew, with the focus on its heading.
    navigate("/settings/server", { replace: true });
    queryClient.setQueryData(serversQuery.queryKey, []);
  });
  if (hasRoots)
    return (
      <p className="apart">
        To remove this server, remove its{" "}
        <Link to="/settings/libraries">{plural(server.roots, "folder")}</Link> first.
      </p>
    );
  return (
    <div className="apart">
      <Button onClick={() => setIsAsked(true)}>Remove</Button>
      {isAsked && (
        <Dialog
          title="Remove this media server from SubMon?"
          action={
            <Button primary busy={busy} waiting="Removing…" onClick={start}>
              Remove from SubMon
            </Button>
          }
          busy={busy}
          onClose={() => {
            setIsAsked(false);
            forgive();
          }}
        >
          <p>
            SubMon forgets <bdi>{server.name}</bdi> and its sign-in. Nothing changes on the server, and no
            file is touched.
          </p>
          {problem && <Failure problem={problem} />}
        </Dialog>
      )}
    </div>
  );
}
