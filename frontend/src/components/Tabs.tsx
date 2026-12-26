import { Link } from "react-router";
import { count } from "./text";

interface Tab {
  to: string;
  text: string;
  count?: number;
  current: boolean;
}

export function Tabs({ label, tabs }: { label: string; tabs: readonly Tab[] }) {
  return (
    <nav className="tabs" aria-label={label}>
      {tabs.map((tab) => (
        <Link key={tab.to} to={tab.to} aria-current={tab.current ? "page" : undefined}>
          {tab.text}
          {tab.count !== undefined && <span className="count"> {count(tab.count)}</span>}
        </Link>
      ))}
    </nav>
  );
}
