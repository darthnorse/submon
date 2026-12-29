import { type FormEvent, type ReactNode, useEffect, useRef, useState } from "react";
import { api, noteProvider, ok, type Provider, type ProviderBody, useAction } from "../api";
import { Button } from "./Button";
import { Failure } from "./Failure";
import { Field } from "./Field";
import { siteProblem } from "./reasons";

type Needs = Provider["needs"];

const STORED: Record<Needs, (name: string) => string> = {
  account: () => "The account works, and is stored.",
  key: () => "The key works, and is stored.",
  nothing: (name) => `${name} is on.`,
};

/** A subtitle site: what it has, whether it is on, and the form for what it needs. */
export function ProviderSite({ provider }: { provider: Provider }) {
  const { id, name, needs, is_on, is_stored, problem, user_name, vip } = provider;
  const [isOpen, setIsOpen] = useState(false);
  const [said, setSaid] = useState("");
  const status = useRef<HTMLParagraphElement>(null);
  const params = { path: { id } };
  const removing = useAction(async () => {
    await ok(api.DELETE("/api/v1/providers/{id}", { params }));
    const left = problem === "no_app_key" ? problem : null;
    await noteProvider({
      ...provider,
      is_on: false,
      is_stored: false,
      problem: left,
      user_name: null,
      vip: false,
    });
    setIsOpen(false);
    setSaid(`The ${needs} was removed.`);
  });
  const storing = useAction(async (body: ProviderBody) => {
    await noteProvider(await ok(api.PUT("/api/v1/providers/{id}", { params, body })));
    setIsOpen(false);
    setSaid(STORED[needs](name));
  });
  const switching = useAction(async (to: "on" | "off") => {
    const change =
      to === "on"
        ? api.POST("/api/v1/providers/{id}/on", { params })
        : api.POST("/api/v1/providers/{id}/off", { params });
    await noteProvider(await ok(change));
    setIsOpen(false);
    setSaid(`${name} is ${to}.`);
  });
  const isBusy = storing.busy || switching.busy || removing.busy;
  const canStore = problem !== "no_app_key";
  const needsForm = canStore && needs !== "nothing" && (isOpen || (is_on && problem !== null));
  // The button or form that was used is gone, which can be a moment after the words are there.
  // biome-ignore lint/correctness/useExhaustiveDependencies: It is about another state of the site.
  useEffect(() => {
    if (said && document.activeElement === document.body) status.current?.focus();
  }, [said, is_on, needsForm]);
  const its = <span className="hidden">{name}</span>;
  const begin = () => {
    setSaid("");
    storing.forgive();
    switching.forgive();
    if (needs === "nothing") storing.start({});
    else if (is_stored && !is_on) switching.start("on");
    else setIsOpen(true);
  };

  return (
    <section className="library" aria-label={name}>
      <h3>
        {name} <span className="quiet">{!is_on ? "Off" : problem ? "Not used now" : "On"}</span>
      </h3>
      <div className="provider">
        {problem && <p className="need">{siteProblem(problem, provider)}</p>}
        <p role="status" ref={status} tabIndex={-1}>
          {said}
        </p>
        <p>{about(provider)}</p>
        {user_name !== null && (
          <dl className="facts">
            <dt>User name</dt>
            <dd>
              <bdi>{user_name}</bdi>
              {vip && ", VIP"}
            </dd>
          </dl>
        )}
        {needsForm && (
          <SiteForm
            // What was typed goes with the account that was removed.
            key={`${is_stored} ${user_name}`}
            provider={provider}
            storing={storing}
            held={removing.busy || switching.busy}
            {...(isOpen && { onCancel: () => setIsOpen(false) })}
          />
        )}
        {needs === "nothing" && storing.problem && <Failure problem={storing.problem} />}
        {switching.problem && <Failure problem={switching.problem} />}
        {removing.problem && <Failure problem={removing.problem} />}
        {!isOpen && (
          <div className="buttons">
            {!is_on && canStore && (
              <Button
                busy={storing.busy || switching.busy}
                held={removing.busy}
                waiting="One moment…"
                onClick={begin}
              >
                Turn on {its}
              </Button>
            )}
            {is_on && needs === "nothing" && problem !== null && (
              <Button busy={storing.busy} held={isBusy} waiting="One moment…" onClick={begin}>
                Try again {its}
              </Button>
            )}
            {is_on && needs !== "nothing" && problem === null && (
              <Button held={isBusy} onClick={begin}>
                Change {its}
              </Button>
            )}
            {is_on && (
              <Button
                busy={switching.busy}
                held={isBusy}
                waiting="One moment…"
                onClick={() => switching.start("off")}
              >
                Turn off {its}
              </Button>
            )}
            {is_stored && (
              <Button busy={removing.busy} held={isBusy} waiting="One moment…" onClick={removing.start}>
                Remove {needs} {its}
              </Button>
            )}
          </div>
        )}
      </div>
    </section>
  );
}

function about({ name, address, media, needs, is_on, is_stored, problem, limit }: Provider): ReactNode {
  const isNew = !is_stored && problem === null;
  const site = (
    <a href={address} target="_blank" rel="noopener noreferrer">
      {name}
      <span className="hidden"> (new tab)</span>
    </a>
  );
  return (
    <>
      {!media.includes("movie") && "Series only. "}
      {needs === "nothing" && "No account needed."}
      {needs === "key" && isNew && <>Needs a free key. You can make one on {site}.</>}
      {needs === "account" && isNew && (
        <>Needs your account, and a free one is enough. You can make one on {site}.</>
      )}
      {!is_on && is_stored && `Its ${needs} is stored.`}
      {is_on &&
        limit === "untold" &&
        `${name} does not say how many downloads are left, so nothing is kept back for you there.`}
    </>
  );
}

interface FormProps {
  provider: Provider;
  storing: { busy: boolean; problem: Error | null; start: (body: ProviderBody) => void };
  held: boolean;
  /** Only for a form that the owner opened. */
  onCancel?: () => void;
}

function SiteForm({ provider, storing, held, onCancel }: FormProps) {
  const [user_name, setUserName] = useState(provider.user_name ?? "");
  const [secret, setSecret] = useState("");
  const [vip, setVip] = useState(provider.vip);
  const hasName = provider.needs === "account";
  return (
    <form
      className="form"
      onSubmit={(event: FormEvent) => {
        event.preventDefault();
        storing.start(hasName ? { user_name, secret, vip } : { secret });
      }}
    >
      {hasName && (
        <Field
          label="User name"
          value={user_name}
          onChange={setUserName}
          hint="The name, not the e-mail address"
          focused={onCancel !== undefined}
        />
      )}
      <Field
        label={hasName ? "Password" : "Key"}
        type="password"
        value={secret}
        onChange={setSecret}
        // Otherwise the browser fills in the password of SubMon itself.
        autoComplete="new-password"
        hint={hasName ? "Stored encrypted, as SubMon has to sign in again each day" : "Stored encrypted"}
        focused={!hasName && onCancel !== undefined}
      />
      {hasName && (
        <label className="tick">
          <input type="checkbox" checked={vip} onChange={({ target }) => setVip(target.checked)} />
          This is a VIP account
        </label>
      )}
      {storing.problem && <Failure problem={storing.problem} />}
      <div className="buttons">
        <Button primary busy={storing.busy} held={held} waiting={hasName ? "Signing in…" : "Trying it…"}>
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
