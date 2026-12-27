import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Fragment, useEffect, useState } from "react";
import {
  type ListedTitle,
  type Policy,
  type Preview,
  type Profile,
  previewQuery,
  type TitleFilters,
  titlesQuery,
} from "../api";
import { Failure } from "./Failure";
import { LanguageMark, type Names } from "./LanguageTag";
import { policyOf } from "./profile";
import { whyGap } from "./reasons";
import { Search } from "./Search";
import { count, isolated } from "./text";

/** What was typed or ticked last, once nothing more came for a moment. */
function useSettled(value: string) {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), 250);
    return () => clearTimeout(timer);
  }, [value]);
  return settled;
}

interface Props {
  /** As it is stored. */
  profile: Profile;
  /** As it is on the screen. */
  policy: Policy;
  isChanged: boolean;
  /** Something was changed that the numbers do not tell. */
  hasOthers: boolean;
  names: Names;
}

/** What the rules on the screen would change, before they are saved. */
export function ProfilePreview({ profile, policy, isChanged, hasOthers, names }: Props) {
  const { id, version, rules, movies, series } = profile;
  const [title, setTitle] = useState<ListedTitle | null>(null);
  const wanted = JSON.stringify(policyOf(policy));
  const settled = useSettled(wanted);
  const { data, error, isPlaceholderData, refetch } = useQuery({
    ...previewQuery(id, version, settled, title?.id),
    placeholderData: keepPreviousData,
  });
  // Numbers of other rules than those on the screen are not shown.
  const isCurrent = data !== undefined && !isPlaceholderData && settled === wanted;
  const now = data?.asked.version === version ? data.now : undefined;
  const after = isCurrent ? data.after : undefined;
  const codes = [
    ...new Set([...policy.rules.map(({ language }) => language), ...rules.map(({ language }) => language)]),
  ];
  const isUsed = movies + series > 0;
  return (
    <>
      <section>
        <h2>{isChanged ? "Missing if you save" : "Missing now"}</h2>
        {error && settled === wanted && <Failure problem={error} onRetry={refetch} />}
        {isUsed && !(error && settled === wanted) && (
          <dl className="facts numbers-of" aria-busy={!isCurrent}>
            {codes.map((code) => (
              <Fragment key={code}>
                <dt>
                  <bdi>{names.of(code)}</bdi>
                </dt>
                <dd>
                  <Change
                    now={now?.find(({ language }) => language === code)}
                    after={after?.find(({ language }) => language === code)}
                    isWanted={policy.rules.some(({ language }) => language === code)}
                    isOptional={policy.rules.some(({ language, required }) => language === code && !required)}
                    isKnown={now !== undefined && isCurrent}
                  />
                </dd>
              </Fragment>
            ))}
          </dl>
        )}
        {!isUsed && <p>No video has this profile yet.</p>}
        {hasOthers && <p className="quiet">These are the videos that have it now.</p>}
      </section>
      <section>
        <h2>Try it on a title</h2>
        <TryOn title={title} onChoose={setTitle} />
        {title && isCurrent && data.title && <OfTitle found={data.title} names={names} />}
        {title && !isCurrent && !error && <p className="quiet">Working it out…</p>}
      </section>
    </>
  );
}

type Counts = Preview["now"][number];

interface ChangeProps {
  now: Counts | undefined;
  after: Counts | undefined;
  isWanted: boolean;
  isOptional: boolean;
  isKnown: boolean;
}

/** "120 becomes 80". */
function Change({ now, after, isWanted, isOptional, isKnown }: ChangeProps) {
  if (!isKnown) return "…";
  if (!isWanted) return `${count(now?.missing ?? 0)}, no longer wanted`;
  if (!now) {
    const { missing = 0, unknown = 0 } = after ?? {};
    return (
      <>
        <b>{count(missing)}</b>, new{isOptional && <span className="quiet">, optional</span>}
        {unknown > 0 && <span className="quiet block">Unknown: {count(unknown)}</span>}
      </>
    );
  }
  const said = (key: "missing" | "unknown") => {
    const [before, then] = [now[key], after?.[key] ?? 0];
    return before === then ? (
      count(then)
    ) : (
      <>
        {count(before)} becomes <b>{count(then)}</b>
      </>
    );
  };
  return (
    <>
      {said("missing")}
      {isOptional && <span className="quiet">, optional</span>}
      {(now.unknown > 0 || (after?.unknown ?? 0) > 0) && (
        <span className="quiet block">Unknown: {said("unknown")}</span>
      )}
    </>
  );
}

const MOST_FOUND = 6;

function TryOn({
  title,
  onChoose,
}: {
  title: ListedTitle | null;
  onChoose: (title: ListedTitle | null) => void;
}) {
  const [text, setText] = useState("");
  const q = text.trim().slice(0, 200);
  const asked = (kind: TitleFilters["kind"]) => ({
    ...titlesQuery({ kind, q }),
    enabled: q !== "" && title === null,
  });
  const movies = useQuery(asked("movie"));
  const series = useQuery(asked("series"));
  if (title)
    return (
      <p className="tried">
        <b>
          <bdi>{title.name}</bdi>
          {title.year && ` (${title.year})`}
        </b>
        <button type="button" onClick={() => onChoose(null)}>
          Another title
        </button>
      </p>
    );
  const found = [...(movies.data?.items ?? []), ...(series.data?.items ?? [])]
    .sort((a, b) => a.name.localeCompare(b.name, "en"))
    .slice(0, MOST_FOUND);
  const problem = movies.error ?? series.error;
  return (
    <>
      <Search value={text} onChange={setText} hint="Name" />
      {q && (
        <ul className="offered">
          {found.map((each) => (
            <li key={each.id}>
              <button type="button" onClick={() => onChoose(each)}>
                <bdi>{each.name}</bdi> {each.year && <span className="quiet">{each.year}</span>}
              </button>
            </li>
          ))}
        </ul>
      )}
      {q && movies.data && series.data && found.length === 0 && <p>No title has this name.</p>}
      {q && problem && <Failure problem={problem} />}
    </>
  );
}

function OfTitle({ found, names }: { found: NonNullable<Preview["title"]>; names: Names }) {
  const all = (each: (typeof found)[number]) =>
    each.embedded + each.external + each.missing + each.unknown + each.not_needed;
  if (found.length === 0) return <p>It needs nothing.</p>;
  if (found.every((each) => all(each) === 0)) return <p>Nothing is known of its videos now.</p>;
  return (
    <dl className="facts">
      {found.map((state) => {
        const why = whyGap(state);
        const variant = state.choice && names.exact(state.choice);
        return (
          <Fragment key={state.language}>
            <dt>
              <bdi>{names.of(state.language)}</bdi>
            </dt>
            <dd>
              <LanguageMark state={state} />
              {why && <span className="quiet block">{why}</span>}
              {variant && variant !== names.of(state.language) && (
                <span className="quiet block">{isolated(variant)}</span>
              )}
            </dd>
          </Fragment>
        );
      })}
    </dl>
  );
}
