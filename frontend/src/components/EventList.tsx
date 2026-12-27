import { useState } from "react";
import type { HistoryEvent } from "../api";
import { explained, happened } from "./events";
import type { Names } from "./LanguageTag";
import { PlaceName } from "./PlaceName";
import { dayName, parted, timeOn, when } from "./text";

/** What it is about, as it is called now. Null when what happened says it all. */
export function subjectOf({ place, detail }: HistoryEvent, isOnTitle = false) {
  if (place && isOnTitle) return place.season === null ? null : <PlaceName place={place} isEpisodeOnly />;
  if (place) return <PlaceName place={place} />;
  if (typeof detail.path === "string") return <bdi>{parted(detail.path)[1]}</bdi>;
  return typeof detail.name === "string" ? <bdi>{detail.name}</bdi> : null;
}

function byDay(events: readonly HistoryEvent[]) {
  const days: { day: string; events: HistoryEvent[] }[] = [];
  for (const event of events) {
    const last = days.at(-1);
    if (last?.day === event.day) last.events.push(event);
    else days.push({ day: event.day, events: [event] });
  }
  return days;
}

interface Props {
  events: readonly HistoryEvent[];
  names: Names;
}

/** The few of one title, whose name need not be said again. */
export const TitleEvents = ({ events, names }: Props) => (
  <ul className="of-title">
    {events.map((event) => (
      <Row key={event.id} event={event} names={names} isOnTitle />
    ))}
  </ul>
);

/** The newest first, under the days of the server. */
export function EventList({ events, names }: Props) {
  return byDay(events).map(({ day, events }) => (
    <section className="day" key={day} aria-label={dayName(day)}>
      <h3>{dayName(day)}</h3>
      <ul>
        {events.map((event) => (
          <Row key={event.id} event={event} names={names} />
        ))}
      </ul>
    </section>
  ));
}

function Row({
  event,
  names,
  isOnTitle = false,
}: {
  event: HistoryEvent;
  names: Names;
  isOnTitle?: boolean;
}) {
  const [isOpen, setIsOpen] = useState(false);
  const { at, day, place } = event;
  const subject = subjectOf(event, isOnTitle);
  return (
    <li className="event">
      <button type="button" aria-expanded={isOpen} onClick={() => setIsOpen(!isOpen)}>
        <time dateTime={at}>{isOnTitle ? when(at) : timeOn(day, at)}</time>
        {subject && <b>{subject}</b>}
        <span>{happened(event)}</span>
      </button>
      {isOpen && (
        <dl className="facts">
          {place && !isOnTitle && (
            <>
              <dt>Now</dt>
              <dd>
                <PlaceName place={place} isLink />
              </dd>
            </>
          )}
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
