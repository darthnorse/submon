import { Link } from "react-router";
import { Empty } from "./Empty";

export const NoLanguages = () => (
  <Empty title="No languages are wanted yet.">
    <p>
      <Link to="/profiles">Choose languages</Link>
    </p>
  </Empty>
);

/** `of` is for who has other folders. */
export const NothingAdded = ({ of }: { of?: string }) => (
  <Empty title={of ? `No library of ${of} was added yet.` : "No library was added yet."}>
    <p>
      <Link to="/settings/libraries/add">Add folders</Link>
    </p>
  </Empty>
);
