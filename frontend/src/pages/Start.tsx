import { useQueries } from "@tanstack/react-query";
import { Navigate } from "react-router";
import { rootsQuery, serversQuery } from "../api";
import { Failure } from "../components/Failure";
import { HOME } from "../shell";
import { missingStep } from "./Setup";

/** Opens SubMon, or its setup while there is no server or no library to show. */
export default function Start() {
  const [servers, roots] = useQueries({ queries: [serversQuery, rootsQuery] });
  if (servers.data && roots.data) {
    const step = missingStep(servers.data, roots.data);
    return <Navigate to={step ? `/setup/${step}` : HOME} replace />;
  }
  const failed = [servers, roots].find(({ error }) => error);
  return failed?.error && <Failure problem={failed.error} onRetry={failed.refetch} />;
}
