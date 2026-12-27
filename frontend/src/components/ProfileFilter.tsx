import type { Profile } from "../api";
import { Select } from "./Select";

interface Props {
  profiles: readonly Profile[];
  chosen: number | undefined;
  onChange: (profile: string) => void;
}

/** Left out where there is nothing to choose. */
export function ProfileFilter({ profiles, chosen, onChange }: Props) {
  if (profiles.length < 2 && !chosen) return null;
  return (
    <Select
      label="Profile"
      value={`${chosen ?? ""}`}
      options={[["", "All"], ...profiles.map(({ id, name }) => [`${id}`, name] as const)]}
      onChange={onChange}
    />
  );
}
