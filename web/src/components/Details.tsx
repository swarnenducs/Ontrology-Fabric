import type { ChatItem } from "../types";

/** The data team's view of one answer: data sources, rules, the SQL and the calls behind it. */
export function Details({ item, onClose }: { item: ChatItem; onClose: () => void }) {
  const t = item.payload?.grounding_trace ?? {};
  const list = (title: string, values?: string[] | null) =>
    values && values.length > 0 ? (
      <section>
        <h4>{title}</h4>
        <ul>{values.map((v, i) => <li key={i}><code>{v}</code></li>)}</ul>
      </section>
    ) : null;
  return (
    <aside className="details" aria-label="Answer details">
      <div className="details-head">
        <b>Details</b>
        <button className="link" onClick={onClose}>Close</button>
      </div>
      <p className="muted small">For the data team: how this answer was produced.</p>
      <section>
        <h4>Data</h4>
        <p>
          {t.data_mode === "fabric" ? "Production data (Fabric)" : t.data_mode ? "Test data (local copy)" : "Unknown source"}
          {t.as_of ? ` · as of ${t.as_of}` : ""}
          {typeof t.row_count === "number" ? ` · ${t.row_count.toLocaleString("en-US")} rows` : ""}
          {t.truncated ? " · row limit reached" : ""}
        </p>
      </section>
      {list("Tables and views", t.objects)}
      {list("Measures", t.metrics)}
      {list("Formulas", t.formulas)}
      {list("Filters and rules", t.filters)}
      {list("Joins", t.joins)}
      {list("Notes", t.caveats)}
      {t.sql && (
        <section>
          <h4>SQL</h4>
          <pre className="sql">{t.sql}</pre>
        </section>
      )}
      {item.calls && item.calls.length > 0 && (
        <section>
          <h4>Calls</h4>
          <table className="calls">
            <thead><tr><th>#</th><th>Kind</th><th>Name</th><th className="num">ms</th><th>Status</th></tr></thead>
            <tbody>
              {item.calls.map((c, i) => (
                <tr key={i}>
                  <td>{c.seq ?? i + 1}</td><td>{c.kind}</td><td><code>{c.name}</code></td>
                  <td className="num">{c.duration_ms ?? ""}</td><td>{c.status}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </aside>
  );
}
