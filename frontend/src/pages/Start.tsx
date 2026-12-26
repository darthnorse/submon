import { useQueries } from "@tanstack/react-query";
import { Navigate } from "react-router";
import { profilesQuery, rootsQuery, serversQuery } from "../api";
import { Failure } from "../components/Failure";
import { HOME } from "../shell";
import { nextStep } from "./Setup";

/** Goes on with the setup where it was left, or opens SubMon. */
export default function Start() {
  const [servers, roots, profiles] = useQueries({ queries: [serversQuery, rootsQuery, profilesQuery] });
  if (servers.data && roots.data && profiles.data) {
    const step = nextStep(servers.data, roots.data, profiles.data[0]);
    return <Navigate to={step ? `/setup/${step}` : HOME} replace />;
  }
  const failed = [servers, roots, profiles].find(({ error }) => error);
  return failed?.error && <Failure problem={failed.error} onRetry={failed.refetch} />;
}
