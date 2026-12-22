import type { ChatItem } from "../types";

/** The data team's view of one answer: data sources, rules, the SQL and the calls behind it. */
export function Details({ item, onClose }: { item: ChatItem; onClose: () => void }) {
  const p = item.payload;
  const categories = [
    ["ontology_mapping", "Data source matches", 30],
    ["intent_understanding", "Question and term matches", 20],
    ["sql_validation", "SQL validation", 20],
    ["business_rules", "Business rule references", 15],
    ["result_validation", "Result review", 15],
  ] as const;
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
      {typeof p?.confidence_score === "number" && p.confidence_breakdown && (
        <section>
          <h4>Confidence {p.confidence_score}% · {p.confidence_level}</h4>
          <p className="muted small">Points reflect recorded checks and model assessments. They do not measure the probability that the answer is correct.</p>
          <dl className="score-breakdown">
            {categories.map(([key, label, maximum]) => (
              <div key={key}><dt>{label}</dt><dd>{p.confidence_breakdown?.[key] ?? 0} / {maximum}</dd></div>
            ))}
          </dl>
          {!!p.confidence_notes?.length && <ul>{p.confidence_notes.map(note => <li key={note}>{note}</li>)}</ul>}
        </section>
      )}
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
