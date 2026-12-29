import { QueryClientProvider, useQuery } from "@tanstack/react-query";
import { Component, type ComponentType, lazy, type ReactNode, Suspense, useEffect, useRef } from "react";
import { createBrowserRouter, Link, NavLink, Route, RouterProvider, Routes, useLocation } from "react-router";
import {
  forget,
  isReading,
  languagesQuery,
  type Progress,
  progressQuery,
  queryClient,
  rootsQuery,
  sessionQuery,
} from "./api";
import { Failure } from "./components/Failure";
import { Finder } from "./components/Finder";
import { Heading } from "./components/Heading";
import { RowMenuProvider } from "./components/RowMenu";
import "./components/signOut";
import { isolated, plural } from "./components/text";
import { useTheme } from "./components/theme";
import { WatchProvider } from "./components/Watch";

interface Page {
  path: string;
  name: string;
  Content: ComponentType;
  /** Beside the menu, at the end of the bar. */
  atEnd?: boolean;
}

/** The menu, in its order. A page of its own has `/*` after its path here, and so gets all addresses below. */
const PAGES: Page[] = [
  { path: "/overview", name: "Overview", Content: lazy(() => import("./pages/Overview")) },
  { path: "/library", name: "Library", Content: lazy(() => import("./pages/Library")) },
  { path: "/coverage", name: "Coverage", Content: lazy(() => import("./pages/Coverage")) },
  { path: "/profiles", name: "Profiles", Content: lazy(() => import("./pages/Profiles")) },
  { path: "/activity", name: "Activity", Content: lazy(() => import("./pages/Activity")) },
  { path: "/settings", name: "Settings", Content: lazy(() => import("./pages/Settings")), atEnd: true },
];
/** Where SubMon opens once it is set up. */
export const HOME = "/overview";

const Start = lazy(() => import("./pages/Start"));
const Setup = lazy(() => import("./pages/Setup"));
const Review = lazy(() => import("./pages/Review"));
const SignIn = lazy(() => import("./pages/SignIn"));

// Only this kind of router lets a page ask before it is left.
const router = createBrowserRouter([{ path: "*", element: <Shell /> }]);

export function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  );
}

function Shell() {
  const { data: session, error, refetch } = useQuery(sessionQuery);
  const { pathname } = useLocation();
  const isSignedIn = session?.state === "signed_in";

  function content() {
    if (!session) return error && <Failure problem={error} onRetry={refetch} />;
    if (session.state === "starting")
      return (
        <>
          <Heading>SubMon is starting</Heading>
          <p role="status">This can take a few minutes after an update. The page opens by itself.</p>
        </>
      );
    if (session.state === "failed")
      return (
        <>
          <Heading>SubMon cannot start</Heading>
          <Failure problem={session.problem} onRetry={refetch} />
        </>
      );
    if (session.state === "setup") return <Setup />;
    // The address stays, so that signing in leads back to the page.
    if (session.state === "signed_out") return <SignIn />;
    return (
      <WatchProvider>
        <RowMenuProvider>
          <Routes>
            <Route path="/" element={<Start />} />
            <Route path="/setup/:step?" element={<Setup />} />
            <Route path="/review" element={<Review />} />
            {PAGES.map(({ path, Content }) => (
              <Route key={path} path={`${path}/*`} element={<Content />} />
            ))}
            <Route path="*" element={<NotFound />} />
          </Routes>
        </RowMenuProvider>
      </WatchProvider>
    );
  }

  return (
    <>
      <a className="skip" href="#main">
        Skip to content
      </a>
      <Bar pages={isSignedIn ? PAGES : []} />
      <main id="main" tabIndex={-1}>
        <Boundary key={pathname}>
          <Suspense>{content()}</Suspense>
        </Boundary>
      </main>
      {isSignedIn && <Working />}
    </>
  );
}

function Bar({ pages }: { pages: Page[] }) {
  const { isDark, choose } = useTheme();
  const links = (some: Page[]) =>
    some.map(({ path, name }) => (
      <NavLink key={path} to={path}>
        {name}
      </NavLink>
    ));
  const inMenu = pages.filter(({ atEnd }) => !atEnd);
  const theme = isDark ? "Switch to light" : "Switch to dark";
  return (
    <header className="bar">
      <Link className="brand" to="/">
        <svg viewBox="0 0 28 22" width="28" height="22" aria-hidden="true">
          <rect x="1" y="1" width="26" height="20" rx="3" fill="none" stroke="currentColor" strokeWidth="2" />
          <path d="M6 12h9M18 12h4M6 16.500h5M14 16.500h8" stroke="var(--gap)" strokeWidth="2.200" />
        </svg>
        SubMon
      </Link>
      {inMenu.length > 0 && <nav aria-label="Main">{links(inMenu)}</nav>}
      {pages.length > 0 && <Finder />}
      <button
        type="button"
        className="theme icon"
        aria-label={theme}
        title={theme}
        onClick={() => choose(isDark ? "light" : "dark")}
      >
        <svg viewBox="0 0 20 20" width="18" height="18" aria-hidden="true">
          <circle cx="10" cy="10" r="7.5" fill="none" stroke="currentColor" strokeWidth="1.5" />
          <path d="M10 2.5a7.5 7.5 0 0 1 0 15z" fill="currentColor" />
        </svg>
      </button>
      {pages.length > inMenu.length && (
        <nav aria-label="Settings">{links(pages.filter(({ atEnd }) => atEnd))}</nav>
      )}
    </header>
  );
}

/** One thing at a time, the one that others wait for first. `kind` stays while only its numbers change. */
export function workingOn(progress: Progress): { kind: string; text: string } | undefined {
  const { scans, waiting, probes, checks, evaluations, subtitles, paused, running } = progress;
  if (running) {
    const kind = `Scanning ${isolated(running.root_name)}`;
    return { kind, text: `${kind}: ${plural(running.files_seen, "file")}` };
  }
  const held = [
    { left: scans, kind: "Waiting to scan", of: "folder", todo: "scan" },
    { left: probes, kind: "Reading", of: "video", todo: "read" },
    { left: checks, kind: "Checking the language of", of: "subtitle", todo: "check" },
  ].find(({ left }) => left > 0);
  if (held && !paused) return { kind: held.kind, text: `${held.kind} ${plural(held.left, held.of)}` };
  const going = [
    { left: waiting, kind: "Asking the media server about", of: "video" },
    { left: evaluations, kind: "Updating the coverage of", of: "video" },
    { left: subtitles, kind: "Getting", of: "missing subtitle" },
  ].find(({ left }) => left > 0);
  if (going) return { kind: going.kind, text: `${going.kind} ${plural(going.left, going.of)}` };
  if (held) return { kind: "Paused", text: `Paused with ${plural(held.left, held.of)} to ${held.todo}` };
}

function Working() {
  const { pathname } = useLocation();
  const { data } = useQuery(progressQuery);
  const working = data && workingOn(data);
  const wasWorking = useRef(false);
  const isBusy = data !== undefined && isReading(data);

  // biome-ignore lint/correctness/useExhaustiveDependencies: The schedule can start work at any time, so another page looks again.
  useEffect(() => forget(progressQuery), [pathname]);

  useEffect(() => {
    if (wasWorking.current && !isBusy) forget(rootsQuery, languagesQuery);
    wasWorking.current = isBusy;
  }, [isBusy]);

  return (
    <>
      {working && <p className="working">{working.text}</p>}
      <p className="hidden" role="status">
        {working?.kind}
      </p>
    </>
  );
}

function NotFound() {
  return (
    <>
      <Heading>There is no page here</Heading>
      <p>
        <Link to="/">Open SubMon</Link>
      </p>
    </>
  );
}

/** Mostly for pages whose files are gone from the server after an update. */
class Boundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  override state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  override render() {
    if (!this.state.failed) return this.props.children;
    const problem = new Error("This page could not be shown. Load it again.");
    return <Failure problem={problem} onRetry={() => location.reload()} />;
  }
}
