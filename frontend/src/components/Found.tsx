import { useEffect, useRef, useState } from "react";
import type { FoundSubtitle, Search } from "../api";
import { Button } from "./Button";
import { isRarelyKnown, RARELY_KNOWN } from "./downloads";
import { APART, FITS } from "./reasons";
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

export const allowance = (left: number, limit: number | null) => {
  const downloads =
    limit === null ? plural(left, "download") : `${count(left)} of ${plural(limit, "download")}`;
  const says = `OpenSubtitles.com says that you have ${downloads} left.`;
  return left > 0
    ? says
    : `${says} Other apps that use your account, such as Bazarr, count too. The number can be wrong, so you can still try.`;
};

/** What a search found, the best first. What the profile would not count comes last, under a heading. */
export function Found({ search, language, name, taken, held, onGet }: Props) {
  const { items, downloads_left, downloads_limit } = search;
  // When it is so for all of them, that need not stand at each.
  const isByTitle = items.length > 0 && items.every(({ title_only }) => title_only);
  const isMixed = new Set(items.map((item) => item.language)).size > 1;
  return (
    <>
      <p role="status">
        {items.length === 0
          ? `OpenSubtitles.com has no ${isolated(name)} subtitle for this video. New ones are added every day, so try again another time.`
          : `${plural(items.length, "subtitle")} found.`}
        {downloads_left !== null && items.length > 0 && ` ${allowance(downloads_left, downloads_limit)}`}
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
          const known = standing(item);
          return (
            <li key={item.id}>
              <div>
                <bdi>{item.release ?? "Without a release name"}</bdi>
                <span className="quiet block">{about(item, language, isByTitle, isMixed)}</span>
                {known && <span className="quiet block">{known}</span>}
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

/** What others made of it, as far as the site says. */
function standing({ trusted, downloads }: FoundSubtitle): string {
  const facts = [
    trusted && "Trusted uploader",
    downloads !== null && `${trusted ? "downloaded" : "Downloaded"} ${plural(downloads, "time")}`,
  ];
  return facts.filter(Boolean).join(", ");
}
