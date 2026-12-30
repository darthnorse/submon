import { useId, useState } from "react";
import type { HistoryEvent, Part } from "../api";
import { explained, happened } from "./events";
import type { Names } from "./LanguageTag";
import { Gap } from "./LongList";
import { PlaceName } from "./PlaceName";
import { type LongList, rowOf } from "./parts";
import { dayName, parted, timeOn, when } from "./text";

/** What it is about, as it is called now. Null when what happened says it all. */
export function subjectOf({ place, detail }: HistoryEvent, isOnTitle = false) {
  if (place && isOnTitle) return place.season === null ? null : <PlaceName place={place} isEpisodeOnly />;
  if (place) return <PlaceName place={place} isLink />;
  if (typeof detail.path === "string") return <bdi>{parted(detail.path)[1]}</bdi>;
  return typeof detail.name === "string" ? <bdi>{detail.name}</bdi> : null;
}

interface Props {
  events: readonly HistoryEvent[];
  names: Names;
}

/** The few of one title, whose name need not be said again. */
export const TitleEvents = ({ events, names }: Props) => (
  <ul className="of-title">
    {events.map((event) => (
      <TitleRow key={event.id} event={event} names={names} />
    ))}
  </ul>
);

interface ListProps {
  list: LongList<Part<HistoryEvent>>;
  part: Part<HistoryEvent>;
  names: Names;
}

/** The newest first. The first of each day begins with the day, which is the one of the server. */
export function EventList({ list, part, names }: ListProps) {
  // Here, because a row that is far from the window is taken off the page.
  const [opened, setOpened] = useState<ReadonlySet<number>>(new Set());
  const { items, skip, total } = part;
  return (
    <ul className="events" aria-label="Entries" {...list.of<HTMLUListElement>()}>
      <Gap list={part} side="before" />
      {items.map((event, index) => (
        <Row
          key={event.id}
          event={event}
          names={names}
          isFirstOfDay={items[index - 1]?.day !== event.day}
          place={rowOf(event.id, skip + index, total)}
          isOpen={opened.has(event.id)}
          onToggle={() =>
            setOpened((now) => {
              const next = new Set(now);
              if (!next.delete(event.id)) next.add(event.id);
              return next;
            })
          }
        />
      ))}
      <Gap list={part} side="after" />
    </ul>
  );
}

function TitleRow(props: { event: HistoryEvent; names: Names }) {
  const [isOpen, setIsOpen] = useState(false);
  return <Row {...props} isOnTitle isOpen={isOpen} onToggle={() => setIsOpen(!isOpen)} />;
}

interface RowProps {
  event: HistoryEvent;
  names: Names;
  isOnTitle?: boolean;
  isFirstOfDay?: boolean;
  place?: object;
  isOpen: boolean;
  onToggle: () => void;
}

function Row({ event, names, isOnTitle = false, isFirstOfDay, place: inList, isOpen, onToggle }: RowProps) {
  const { at, day, place } = event;
  const subject = subjectOf(event, isOnTitle);
  const nameId = useId();
  // A button can hold no link.
  const isApart = place !== null && !isOnTitle;
  return (
    <li className="event" {...inList}>
      {isFirstOfDay && <h3>{dayName(day)}</h3>}
      <div className="event-row">
        {isApart && <b id={nameId}>{subject}</b>}
        <button
          type="button"
          aria-expanded={isOpen}
          aria-describedby={isApart ? nameId : undefined}
          onClick={onToggle}
        >
          <time dateTime={at}>{isOnTitle ? when(at) : timeOn(day, at)}</time>
          {subject && !isApart && <b>{subject}</b>}
          <span>{happened(event)}</span>
        </button>
      </div>
      {isOpen && (
        <dl className="facts">
          {explained(event, names).map(([label, value]) => (
            <div key={label}>
              <dt>{label}</dt>
              <dd>{value}</dd>
            </div>
          ))}
        </dl>
      )}
    </li>
  );
}
