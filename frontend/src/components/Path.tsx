import { Fragment } from "react";

/** Each name has its own direction. Otherwise Hebrew or Arabic ones beside each other would change places. */
export function Path({ children }: { children: string }) {
  return (
    <span className="path">
      {[...children.matchAll(/([^/\\]*)([/\\]*)/g)].map(({ index, 1: name, 2: slash }) => (
        <Fragment key={index}>
          {name && <bdi>{name}</bdi>}
          {slash}
        </Fragment>
      ))}
    </span>
  );
}
