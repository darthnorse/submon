import { useEffect, useRef } from "react";
import { useLocation } from "react-router";

interface Props {
  children: string;
  level?: 1 | 2;
  /** For the tab, when the heading alone does not say enough. */
  title?: string;
}

/** The heading that a page or step is about. It names the tab and has the focus after a navigation. */
export function Heading({ children, level = 1, title = children }: Props) {
  const heading = useRef<HTMLHeadingElement>(null);
  const isFirstPage = useLocation().key === "default";
  // biome-ignore lint/correctness/useExhaustiveDependencies: Only another heading is another page. A filter in the address must not move the focus.
  useEffect(() => {
    if (!isFirstPage) heading.current?.focus();
  }, [children]);
  useEffect(() => {
    document.title = `${title}, SubMon`;
  }, [title]);
  const Tag = `h${level}` as const;
  return (
    <Tag ref={heading} tabIndex={-1}>
      {children}
    </Tag>
  );
}
