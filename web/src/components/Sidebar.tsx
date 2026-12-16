import { sessionLabel } from "../format";
import type { SessionOut } from "../types";

const STATUS: Record<SessionOut["summary_label"], string> = {
  final: "Summary ready",
  provisional: "Summary in progress",
  pending: "Summary pending",
  none: "",
};

interface Props {
  sessions: SessionOut[];
  activeId: string | null;
  query: string;
  onQuery: (q: string) => void;
  onNew: () => void;
  onOpen: (id: string) => void;
}

export function Sidebar({ sessions, activeId, query, onQuery, onNew, onOpen }: Props) {
  return (
    <aside className="sidebar">
      <button className="btn primary wide" onClick={onNew}>New chat</button>
      <input
        className="search"
        placeholder="Search past conversations"
        value={query}
        onChange={(e) => onQuery(e.target.value)}
        aria-label="Search past conversations"
      />
      <div className="side-title">Recent</div>
      <nav className="history">
        {sessions.length === 0 && <div className="muted small pad">No conversations yet.</div>}
        {sessions.map((s) => (
          <button
            key={s.session_id}
            className={"history-item" + (s.session_id === activeId ? " active" : "")}
            onClick={() => onOpen(s.session_id)}
            title={s.summary_text ?? undefined}
          >
            <span className="history-text">{sessionLabel(s)}</span>
            {STATUS[s.summary_label] && <span className="history-meta">{STATUS[s.summary_label]}</span>}
          </button>
        ))}
      </nav>
    </aside>
  );
}
