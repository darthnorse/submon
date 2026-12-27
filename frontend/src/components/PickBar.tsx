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
  /** What else can be selected. */
  children: ReactNode;
  onClear: () => void;
}

interface Asked {
  titles: TitleSelection;
  number: number;
  /** Null leaves them to their folders. */
  profile: Profile | null;
}

/** For the titles that are ticked: how many there are, and the profile to give them. */
export function PickBar({ selected, titles, profiles, names, children, onClear }: Props) {
  const bar = useRef<HTMLElement>(null);
  useAboveKeyboard(bar, true);
  const [chosen, setChosen] = useState("");
  const [asked, setAsked] = useState<Asked | null>(null);
  const [said, setSaid] = useState("");
  if (selected > 0 && said) setSaid("");
  const profile = profiles.find(({ id }) => `${id}` === chosen) ?? null;
  return (
    <section className="picks" aria-label="Selected titles" ref={bar}>
      <p role="status">{selected > 0 ? `${count(selected)} selected` : said || "None selected"}</p>
      {selected > 0 && <Button onClick={onClear}>Clear</Button>}
      {children}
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
        <Button
          primary
          disabled={selected === 0}
          onClick={() => setAsked({ titles, number: selected, profile })}
        >
          Set profile
        </Button>
      </span>
      {asked && (
        <Question
          asked={asked}
          names={names}
          onClose={() => setAsked(null)}
          onDone={(number) => {
            setAsked(null);
            onClear();
            setSaid(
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
            disabled={!data || isFetching}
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
          <Impact preview={data} number={number} isForFolder={profile === null} names={names} />
        </div>
      )}
    </Dialog>
  );
}

interface ImpactProps {
  preview: PickPreview;
  /** How many were selected. */
  number: number;
  isForFolder: boolean;
  names: Names;
}

function Impact({ preview, number, isForFolder, names }: ImpactProps) {
  const { titles, titles_changed, picks, now, after } = preview;
  if (titles === 0) return <p>None of these titles is in the library now.</p>;
  const gone = number - titles;
  const isSame = (one: PickPreview["now"][number]) => (other: PickPreview["now"][number]) =>
    one.language === other.language && one.required === other.required;
  const rows = [...after, ...now.filter((each) => !after.some(isSame(each)))];
  return (
    <>
      {gone > 0 && (
        <p>
          {count(gone)} of them {gone === 1 ? "is" : "are"} no longer in the library.
        </p>
      )}
      <p>{whatChanges(titles_changed, picks, isForFolder)}</p>
      {titles_changed > 0 && rows.length > 0 && (
        <>
          <h3>Missing if you set it</h3>
          <dl className="facts numbers-of">
            {rows.map((each) => (
              <Fragment key={`${each.language} ${each.required}`}>
                <dt>
                  <bdi>{names.of(each.language)}</bdi>
                </dt>
                <dd>
                  <MissingChange
                    now={now.find(isSame(each))}
                    after={after.find(isSame(each))}
                    isWanted={after.includes(each)}
                    isOptional={!each.required}
                  />
                </dd>
              </Fragment>
            ))}
          </dl>
        </>
      )}
    </>
  );
}

function whatChanges(titles: number, picks: number, isForFolder: boolean) {
  if (titles > 0) return `${plural(titles, "title")} ${titles === 1 ? "gets" : "get"} another profile.`;
  if (picks === 0)
    return `Nothing would change. ${isForFolder ? "They follow their folders already." : "They have this profile already."}`;
  return `They keep the profile that they have. ${isForFolder ? "They would follow their folders from now on." : "They would no longer follow their folders."}`;
}
