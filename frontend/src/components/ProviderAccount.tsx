import { type FormEvent, useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { api, ok, type Provider, providerQuery, queryClient, useAction } from "../api";
import { Button } from "./Button";
import { Failure } from "./Failure";
import { Field } from "./Field";

const PROBLEMS: Record<NonNullable<Provider["problem"]>, string> = {
  no_app_key:
    "This SubMon has no key for OpenSubtitles.com, so it cannot search there. Set SUBMON_OPENSUBTITLES_KEY where you start SubMon, as its install guide shows, and start it again.",
  auth: "OpenSubtitles.com refused this account. Enter it again.",
  password_lost: "SubMon can no longer read the stored password. Enter it again.",
};

const keep = (provider: Provider) => queryClient.setQueryData(providerQuery.queryKey, provider);

/** The account at OpenSubtitles.com: stored, refused, lost, or still to be entered. */
export function ProviderAccount({ provider }: { provider: Provider }) {
  const { problem, user_name, vip } = provider;
  const [isChanging, setIsChanging] = useState(false);
  const [said, setSaid] = useState("");
  const status = useRef<HTMLParagraphElement>(null);
  const removing = useAction(async () => {
    await ok(api.DELETE("/api/v1/providers/opensubtitles"));
    keep({ ...provider, problem: problem === "no_app_key" ? problem : null, user_name: null, vip: false });
    setSaid("The account was removed.");
  });
  const isStored = user_name !== null;
  const needsForm = problem !== "no_app_key" && (!isStored || problem !== null || isChanging);
  // The button or form that was used is gone, which can be a moment after the words are there.
  // biome-ignore lint/correctness/useExhaustiveDependencies: It is about another account.
  useEffect(() => {
    if (said && document.activeElement === document.body) status.current?.focus();
  }, [said, isStored, needsForm]);

  return (
    <section className="library" aria-label="OpenSubtitles.com">
      <h3>OpenSubtitles.com</h3>
      <div className="provider">
        {problem && <p className="need">{PROBLEMS[problem]}</p>}
        <p role="status" ref={status} tabIndex={-1}>
          {said}
        </p>
        {isStored && (
          <dl className="facts">
            <dt>User name</dt>
            <dd>
              <bdi>{user_name}</bdi>
              {vip && ", VIP"}
            </dd>
          </dl>
        )}
        {!isStored && problem === null && (
          <p>
            SubMon searches there for the subtitles that you lack. It needs your account, and a free one is
            enough. You can make one on{" "}
            <a href="https://www.opensubtitles.com" target="_blank" rel="noopener noreferrer">
              OpenSubtitles.com
              <span className="hidden"> (new tab)</span>
            </a>
            .
          </p>
        )}
        {needsForm && (
          <AccountForm
            provider={provider}
            {...(isChanging && { onCancel: () => setIsChanging(false) })}
            onStored={(stored) => {
              keep(stored);
              setIsChanging(false);
              setSaid("The account works, and is stored.");
            }}
          />
        )}
        {removing.problem && <Failure problem={removing.problem} />}
        {isStored && !isChanging && (
          <div className="buttons">
            {problem === null && (
              <Button
                onClick={() => {
                  setSaid("");
                  setIsChanging(true);
                }}
              >
                Change
              </Button>
            )}
            <Button busy={removing.busy} waiting="Removing…" onClick={removing.start}>
              Remove
            </Button>
          </div>
        )}
        <p className="quiet">
          SubMon only saves subtitles in the library folders where you allow it.{" "}
          <Link to="/settings/libraries">Libraries</Link>
        </p>
      </div>
    </section>
  );
}

interface FormProps {
  provider: Provider;
  onStored: (stored: Provider) => void;
  onCancel?: () => void;
}

function AccountForm({ provider, onStored, onCancel }: FormProps) {
  const [user_name, setUserName] = useState(provider.user_name ?? "");
  const [password, setPassword] = useState("");
  const [vip, setVip] = useState(provider.vip);
  const storing = useAction(async () => {
    const body = { user_name, password, vip };
    onStored(await ok(api.PUT("/api/v1/providers/opensubtitles", { body })));
  });
  return (
    <form
      className="form"
      onSubmit={(event: FormEvent) => {
        event.preventDefault();
        storing.start();
      }}
    >
      <Field
        label="User name"
        value={user_name}
        onChange={setUserName}
        hint="The name, not the e-mail address"
      />
      <Field
        label="Password"
        type="password"
        value={password}
        onChange={setPassword}
        // Otherwise the browser fills in the password of SubMon itself.
        autoComplete="new-password"
        hint="Stored encrypted, as SubMon has to sign in again each day"
      />
      <label className="tick">
        <input type="checkbox" checked={vip} onChange={({ target }) => setVip(target.checked)} />
        This is a VIP account
      </label>
      {storing.problem && <Failure problem={storing.problem} />}
      <div className="buttons">
        <Button primary busy={storing.busy} waiting="Signing in…">
          Save
        </Button>
        {onCancel && (
          <Button held={storing.busy} onClick={onCancel}>
            Cancel
          </Button>
        )}
      </div>
    </form>
  );
}
