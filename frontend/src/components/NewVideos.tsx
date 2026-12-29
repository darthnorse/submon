import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { api, askAgain, forgetBatches, ok, type Root, rootsQuery, useAction } from "../api";
import { Button } from "./Button";
import { Failure } from "./Failure";
import { count, isolated, plural } from "./text";

/** The folders where so many new videos came at once that SubMon asks before it gets their subtitles. */
export function useNewVideos(): Root[] {
  const { data = [] } = useQuery(rootsQuery);
  return data.filter(({ new_videos_waiting }) => new_videos_waiting);
}

export function NewVideos() {
  const roots = useNewVideos();
  const [said, setSaid] = useState("");
  const status = useRef<HTMLParagraphElement>(null);
  const answering = useAction(async ({ id, name }: Root, get: boolean) => {
    setSaid("");
    try {
      await ok(api.POST("/api/v1/roots/{id}/new-videos", { params: { path: { id } }, body: { get } }));
      const of = isolated(name);
      setSaid(
        get
          ? `SubMon gets the subtitles for the new videos in ${of}.`
          : `The new videos in ${of} were left out.`,
      );
    } finally {
      // It can have been answered on another device.
      await askAgain(rootsQuery);
      forgetBatches();
    }
  });
  // The button that was pressed goes with its question, which can be a moment after the words are there.
  // biome-ignore lint/correctness/useExhaustiveDependencies: It is about another number of questions.
  useEffect(() => {
    if (said && document.activeElement === document.body) status.current?.focus();
  }, [said, roots.length]);
  return (
    <div className="new-videos">
      {roots.map((root) => (
        <section key={root.id} aria-label={`New videos in ${root.name}`}>
          <p>
            {plural(root.new_videos_waiting ?? 0, "new video")} in <bdi>{root.name}</bdi>. Get their
            subtitles?
          </p>
          <p className="quiet">SubMon asks first when more than {count(100)} come at once.</p>
          <div className="buttons">
            <Button held={answering.busy} onClick={() => answering.start(root, true)}>
              Get subtitles <span className="hidden">in {root.name}</span>
            </Button>
            <Button held={answering.busy} onClick={() => answering.start(root, false)}>
              Leave them out <span className="hidden">in {root.name}</span>
            </Button>
          </div>
        </section>
      ))}
      {answering.problem && <Failure problem={answering.problem} />}
      <p role="status" ref={status} tabIndex={-1}>
        {said}
      </p>
    </div>
  );
}
