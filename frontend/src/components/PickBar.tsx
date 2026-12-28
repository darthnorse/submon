import { useQuery } from "@tanstack/react-query";
import { Fragment, type ReactNode, useRef, useState } from "react";
import {
  ApiProblem,
  api,
  askAgain,
  forget,
  forgetCoverage,
  ok,
  type PickPreview,
  type Profile,
  pickPreviewQuery,
  profilesQuery,
  progressQuery,
  type TitleSelection,
  useAction,
} from "../api";
import { Button } from "./Button";
import { Dialog } from "./Dialog";
import { Failure } from "./Failure";
import { Begun, MissingQuestion } from "./GetMissing";
import { useAboveKeyboard } from "./keyboard";
import type { Names } from "./LanguageTag";
import { MissingChange } from "./MissingChange";
import { AS_ITS_FOLDER } from "./reasons";
import { count, isolated, plural } from "./text";

interface Props {
  selected: number;
  titles: TitleSelection;
  profiles: readonly Profile[];
  names: Names;
  /** How many were ticked with other filters, and are not among all that these find. */
  others: number;
  onClear: () => void;
  /** Tells what was done. */
  onSet: (said: ReactNode) => void;
}

interface Asked {
  titles: TitleSelection;
  number: number;
  /** Null leaves them to their folders. */
  profile: Profile | null;
}

/** For the titles that are ticked: how many there are, what to get for them, and the profile to give them. */
export function PickBar({ selected, titles, profiles, names, others, onClear, onSet }: Props) {
  const bar = useRef<HTMLElement>(null);
  const [chosen, setChosen] = useState("");
  const [asked, setAsked] = useState<Asked | null>(null);
  // The last title can go from the library while the dialog is open.
  const [lacking, setLacking] = useState<Omit<Asked, "profile"> | null>(null);
  const isShown = selected > 0 || asked !== null || lacking !== null;
  useAboveKeyboard(bar, isShown);
  const profile = profiles.find(({ id }) => `${id}` === chosen) ?? null;
  if (!isShown) return null;
  return (
    <section className="picks" id="picks" aria-label="Selected titles" ref={bar} tabIndex={-1}>
      <p>
        {count(selected)} selected
        {others > 0 && <span className="quiet block">Without {count(others)} from other filters</span>}
      </p>
      <Button onClick={onClear}>Clear</Button>
      <Button onClick={() => setLacking({ titles, number: selected })}>Get missing subtitles</Button>
      {profiles.length > 1 && (
        <span className="set">
          <select
            aria-label="Profile to set"
            value={profile ? chosen : ""}
            onChange={({ target }) => setChosen(target.value)}
          >
            <option value="">{AS_ITS_FOLDER}</option>
            {profiles.map(({ id, name }) => (
              <option key={id} value={id}>
                {name}
              </option>
            ))}
          </select>
          <Button primary onClick={() => setAsked({ titles, number: selected, profile })}>
            Set profile
          </Button>
        </span>
      )}
      {lacking && (
        <MissingQuestion
          titles={lacking.titles}
          of={plural(lacking.number, "title")}
          onClose={() => setLacking(null)}
          onBegun={(batch) => {
            setLacking(null);
            onSet(<Begun batch={batch} />);
          }}
        />
      )}
      {asked && (
        <Question
          asked={asked}
          names={names}
          onClose={() => setAsked(null)}
          onDone={(number) => {
            setAsked(null);
            onSet(
              asked.profile
                ? `${isolated(asked.profile.name)} is set for ${plural(number, "title")}.`
                : number === 1
                  ? "1 title follows its folder now."
                  : `${count(number)} titles follow their folders now.`,
            );
          }}
        />
      )}
    </section>
  );
}

interface QuestionProps {
  asked: Asked;
  names: Names;
  onClose: () => void;
  onDone: (titles: number) => void;
}

function Question({ asked: { titles, number, profile }, names, onClose, onDone }: QuestionProps) {
  const profile_id = profile?.id ?? null;
  const query = pickPreviewQuery({ titles, profile_id });
  const { data, error, isFetching, refetch } = useQuery(query);
  const setting = useAction(async ({ seen, titles: number }: PickPreview) => {
    try {
      await ok(api.POST("/api/v1/titles/profile", { body: { titles, profile_id, seen } }));
    } catch (error) {
      if (error instanceof ApiProblem && error.code === "titles_changed")
        await askAgain(query).catch(() => {});
      if (error instanceof ApiProblem && error.code === "not_found") forget(profilesQuery);
      throw error;
    }
    // First, so that the list is loaded again after the work that is seen here, or after it has ended unseen.
    await askAgain(progressQuery).catch(() => {});
    forgetCoverage();
    onDone(number);
  });
  const shown = data?.titles ?? number;
  return (
    <Dialog
      title={
        profile
          ? `Set ${isolated(profile.name)} for ${plural(shown, "title")}?`
          : shown === 1
            ? "Let 1 title follow its folder?"
            : `Let ${count(shown)} titles follow their folders?`
      }
      busy={setting.busy}
      action={
        data?.picks !== 0 && (
          <Button
            primary
            busy={setting.busy}
            waiting="Setting…"
            held={!data || isFetching}
            onClick={() => data && setting.start(data)}
          >
            Set profile
          </Button>
        )
      }
      onClose={onClose}
    >
      {setting.problem && <Failure problem={setting.problem} />}
      {error && !data && <Failure problem={error} onRetry={refetch} />}
      {!data && !error && <p className="quiet">Working it out…</p>}
      {data && (
        <div className="impact" aria-busy={isFetching}>
          <Impact
            preview={data}
            number={Array.isArray(titles) ? number : null}
            isForFolder={profile === null}
            names={names}
          />
        </div>
      )}
    </Dialog>
  );
}

interface ImpactProps {
  preview: PickPreview;
  /** How many were ticked. Null for all that match, of which some can match no longer and still be there. */
  number: number | null;
  isForFolder: boolean;
  names: Names;
}

function Impact({ preview, number, isForFolder, names }: ImpactProps) {
  const { titles, titles_changed, picks, now, after } = preview;
  if (titles === 0)
    return (
      <p>
        {number === null
          ? "Nothing matches these filters now."
          : "None of these titles is in the library now."}
      </p>
    );
  const gone = number === null ? 0 : number - titles;
  const languages = [...new Set([...after, ...now].map(({ language }) => language))];
  return (
    <>
      {gone > 0 && (
        <p>
          {count(gone)} of them {gone === 1 ? "is" : "are"} no longer in the library.
        </p>
      )}
      <p>{whatChanges(titles_changed, picks, isForFolder)}</p>
      {titles_changed > 0 && languages.length > 0 && (
        <>
          <h3>Missing if you set it</h3>
          <dl className="facts numbers-of">
            {languages.map((code) => {
              const [before, then] = [of(now, code), of(after, code)];
              return (
                <Fragment key={code}>
                  <dt>
                    <bdi>{names.of(code)}</bdi>
                  </dt>
                  <dd>
                    <MissingChange
                      now={together(before)}
                      after={together(then)}
                      isWanted={then.length > 0}
                      note={howWanted(before, then)}
                    />
                  </dd>
                </Fragment>
              );
            })}
          </dl>
        </>
      )}
    </>
  );
}

type Wanted = PickPreview["now"];

const of = (all: Wanted, code: string) => all.filter(({ language }) => language === code);

/** Some titles can require a language that is optional for others. */
const together = (rows: Wanted) =>
  rows.length === 0
    ? undefined
    : {
        missing: rows.reduce((sum, { missing }) => sum + missing, 0),
        unknown: rows.reduce((sum, { unknown }) => sum + unknown, 0),
      };

function howWanted(before: Wanted, then: Wanted) {
  const [was, is] = [before, then].map((rows) => new Set(rows.map(({ required }) => required)));
  if (!was || !is) return false;
  if (is.size === 2) return "optional for some";
  if (is.has(false)) return was.has(true) ? "now optional" : "optional";
  if (was.size === 2) return "now required for all";
  return was.has(false) && "now required";
}

function whatChanges(titles: number, picks: number, isForFolder: boolean) {
  if (titles > 0) return `${plural(titles, "title")} ${titles === 1 ? "gets" : "get"} another profile.`;
  if (picks === 0)
    return `Nothing would change. ${isForFolder ? "They follow their folders already." : "They have this profile already."}`;
  return `They keep the profile that they have. ${isForFolder ? "They would follow their folders from now on." : "They would no longer follow their folders."}`;
}
