import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, ok, queryClient, settingsQuery, useAction } from "../api";
import { Failure } from "./Failure";
import { Select } from "./Select";
import { count } from "./text";

const OFFERED = [0, 5, 10, 20, 50, 100, 200, 500];

/** How many downloads of each day SubMon leaves when it gets subtitles by itself. */
export function Reserve() {
  const { data, error, refetch } = useQuery(settingsQuery);
  const [chosen, setChosen] = useState<number | null>(null);
  const saving = useAction(async (reserve: number) => {
    setChosen(reserve);
    try {
      const answer = await ok(api.PATCH("/api/v1/settings", { body: { reserve } }));
      queryClient.setQueryData(settingsQuery.queryKey, answer);
    } catch (problem) {
      setChosen(null);
      throw problem;
    }
  });
  if (!data) return error && <Failure problem={error} onRetry={refetch} />;
  const value = saving.busy && chosen !== null ? chosen : data.reserve;
  const numbers = [...new Set([...OFFERED, value])].sort((one, other) => one - other);
  return (
    <div className="reserve apart">
      <Select
        label="Downloads to keep for yourself each day"
        value={`${value}`}
        options={numbers.map((number) => [`${number}`, number === 0 ? "None" : count(number)] as const)}
        onChange={(number) => saving.start(Number(number))}
        hint="What SubMon gets by itself for new videos stops when so many are left. On an account with few downloads it leaves a quarter of them at most."
      />
      {saving.problem && <Failure problem={saving.problem} />}
      <p role="status">{chosen !== null && !saving.busy && "Saved"}</p>
    </div>
  );
}
