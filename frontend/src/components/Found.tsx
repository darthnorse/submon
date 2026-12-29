import { useEffect, useRef, useState } from "react";
import type { FoundSubtitle, Search, SiteAnswer } from "../api";
import { Button } from "./Button";
import { isRarelyKnown, RARELY_KNOWN } from "./downloads";
import { Repair } from "./Repair";
import { APART, FITS, repairOf, whyNotSaved } from "./reasons";
import { allowance } from "./sites";
import { count, isolated, plural } from "./text";

/** So many are shown before the owner asks for the rest. */
const FIRST = 10;
const GROUPS = [null, ...(Object.keys(APART) as (keyof typeof APART)[])];

interface Props {
  search: Search;
  /** What was searched for. */
  language: string;
  name: string;
  /** The result that was tapped and is being asked for. */
  taken: string | null;
  /** None can be taken for now. */
  held: boolean;
  onGet: (id: string) => void;
}

/** What a search found, the best first. What the profile would not count comes last, under a heading. */
export function Found({ search, language, name, taken, held, onGet }: Props) {
  const { items, sites } = search;
  const left = sites.flatMap(({ name, left, limit }) => (left === null ? [] : [{ name, left, limit }]));
  // When it is so for all of them, that need not stand at each.
  const isByTitle = items.length > 0 && items.every(({ title_only }) => title_only);
  const isMixed = new Set(items.map((item) => item.language)).size > 1;
  return (
    <>
      <NotAnswered sites={sites} hasOthers={items.length > 0} />
      <p role="status">
        {items.length === 0 ? nothingSaid(sites, name) : `${plural(items.length, "subtitle")} found.`}
        {left.length > 0 && items.length > 0 && ` ${allowance(left)}`}
      </p>
      {isByTitle && <p>They were found by the title alone. Compare the names before you take one.</p>}
      {items.length > 0 && isRarelyKnown(language) && <p>{RARELY_KNOWN}</p>}
      {GROUPS.map((group) => {
        const its = items.filter(({ apart }) => apart === group);
        if (its.length === 0) return null;
        const results = (
          <Results
            items={its}
            language={language}
            isByTitle={isByTitle}
            isMixed={isMixed}
            taken={taken}
            held={held}
            onGet={onGet}
          />
        );
        if (group === null) return <div key="wanted">{results}</div>;
        const [heading, why] = APART[group];
        return (
          <section key={group}>
            <h3>{heading}</h3>
            <p>
              {why} If you take one, your profile still counts <bdi>{name}</bdi> as missing.
            </p>
            {results}
          </section>
        );
      })}
    </>
  );
}

function nothingSaid(sites: SiteAnswer[], language: string): string {
  const answered = sites.filter(({ problem }) => problem === null);
  const [only] = answered;
  const none =
    answered.length < sites.length
      ? `The others have no ${isolated(language)} subtitle for this video.`
      : only && answered.length === 1
        ? `${only.name} has no ${isolated(language)} subtitle for this video.`
        : `None of the sites has a subtitle in ${isolated(language)} for this video.`;
  return `${none} New ones are added every day, so try again another time.`;
}

/** The sites whose results are not among these. */
function NotAnswered({ sites, hasOthers }: { sites: SiteAnswer[]; hasOthers: boolean }) {
  const missing = sites.filter(({ problem }) => problem !== null);
  if (missing.length === 0) return null;
  const said = missing.map(({ name, problem, retry_at }) =>
    problem === null || problem === "transient"
      ? `${name} did not answer.`
      : whyNotSaved(problem, retry_at, name),
  );
  const toRepair = missing.find(({ problem }) => problem !== null && repairOf(problem));
  return (
    <>
      <p className="need">
        {said.join(" ")}
        {hasOthers && " These are from the others."}
      </p>
      {toRepair && <Repair code={toRepair.problem} />}
    </>
  );
}

interface ResultsProps extends Pick<Props, "language" | "taken" | "held" | "onGet"> {
  items: FoundSubtitle[];
  isByTitle: boolean;
  /** Uploads in several variants of a language often share one release name. */
  isMixed: boolean;
}

function Results({ items, language, isByTitle, isMixed, taken, held, onGet }: ResultsProps) {
  const [isWhole, setIsWhole] = useState(false);
  const list = useRef<HTMLUListElement>(null);
  // The button for the rest goes, and the focus with it.
  useEffect(() => {
    if (isWhole) list.current?.querySelectorAll("button")[FIRST]?.focus();
  }, [isWhole]);
  return (
    <>
      <ul className="results" ref={list}>
        {(isWhole ? items : items.slice(0, FIRST)).map((item) => {
          return (
            <li key={item.id}>
              <div>
                <bdi>{item.release ?? "Without a release name"}</bdi>
                <span className="quiet block">{about(item, language, isByTitle, isMixed)}</span>
                <span className="quiet block">{standing(item)}</span>
              </div>
              <Button busy={taken === item.id} held={held} onClick={() => onGet(item.id)}>
                Get
              </Button>
            </li>
          );
        })}
      </ul>
      {!isWhole && items.length > FIRST && (
        <button type="button" onClick={() => setIsWhole(true)}>
          Show all {count(items.length)}
        </button>
      )}
    </>
  );
}

function about(item: FoundSubtitle, language: string, isByTitle: boolean, isMixed: boolean): string {
  const fit = FITS[item.fit];
  // A heading says it of those without a region.
  const isNamed = (isMixed || item.language !== language) && item.apart !== "region_not_stated";
  const facts = [
    ...(isNamed ? [isolated(item.language_name), fit.charAt(0).toLowerCase() + fit.slice(1)] : [fit]),
    item.hearing_impaired && "for the hearing impaired",
    item.machine_translated && "machine translated",
    item.forced && item.apart !== "forced_only" && "forced",
    item.title_only && !isByTitle && "found by the title alone",
  ];
  return facts.filter(Boolean).join(", ");
}

/** Which site has it, and what others made of it as far as the site says. */
function standing({ site, trusted, downloads }: FoundSubtitle): string {
  const facts = [
    site,
    trusted && "trusted uploader",
    downloads !== null && `downloaded ${plural(downloads, "time")}`,
  ];
  return facts.filter(Boolean).join(", ");
}
