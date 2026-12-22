import { useRef, useState } from "react";
import { ApiClient, ApiError, type OntologyRevision } from "../api";

const stages = [
  ["upload", "Upload ontology file"],
  ["archive", "Stage revision in SQL"],
  ["validation", "Validate ontology"],
  ["document", "Prepare ontology"],
  ["indexing", "Build Chroma index"],
  ["verification", "Verify index"],
  ["activation", "Activate new ontology"],
  ["cleanup", "Remove previous index"],
  ["finalize", "Confirm SQL revision"],
] as const;

export function OntologyUpload({ api, local, disabled, onAuthError }: {
  api: ApiClient; local: boolean; disabled: boolean; onAuthError?: (error: ApiError) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [file, setFile] = useState<File>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState("");

  const [stage, setStage] = useState("");
  const [history, setHistory] = useState<OntologyRevision[]>([]);
  const adminKey = useRef<HTMLInputElement>(null);

  async function viewHistory(id?: number) {
    const key = adminKey.current?.value.trim() ?? "";
    if (!api.singleUser && !key) {
      adminKey.current?.reportValidity();
      return;
    }
    setStage("");
    setBusy(true);
    setError("");
    try {
      if (id) await api.downloadOntology(id, key, local);
      else setHistory(await api.ontologyVersions(key, local));
    } catch (err) {
      if (err instanceof ApiError && err.code === "admin_key_required") onAuthError?.(err);
      setError(err instanceof Error ? err.message : "Could not load revision history.");
    } finally {
      setBusy(false);
    }
  }

  const finished = stage === "updated" || stage === "cleanup_pending";
  const current = finished ? stages.length : stages.findIndex(([id]) => id === (stage === "embedding" ? "document" : stage));

  return <>
    <button className="btn" disabled={disabled} onClick={() => dialog.current?.showModal()}>Upload ontology</button>
    <dialog className="ontology" ref={dialog} aria-labelledby="ontology-title"
      onCancel={e => { if (busy) e.preventDefault(); }}
      onClose={() => {
        setHistory([]);
        setStage("");
        dialog.current?.querySelector("form")?.reset();
        setFile(undefined);
        setError("");
        setResult("");
      }}>
      <form onSubmit={async e => {
        e.preventDefault();
        if (!file || busy) return;
        const form = e.currentTarget;
        const credential = adminKey.current?.value.trim() ?? "";
        if (adminKey.current) adminKey.current.value = "";
        setHistory([]);
        setStage("upload");
        setResult("");
        setBusy(true);
        setError("");
        try {
          const r = await api.uploadOntology(file, credential, local, setStage);
          setStage(r.status);
          setHistory([]);
          setResult(`SQL revision #${r.id} · Ontology v${r.version} is active with ${r.documents} indexed document${r.documents === 1 ? "" : "s"}. ` +
            (r.status === "updated" ? "Previous index removed." : "Previous collection cleanup is pending. Contact the administrator."));
          form.reset();
          setFile(undefined);
        } catch (err) {
          if (err instanceof ApiError && err.code === "admin_key_required") onAuthError?.(err);
          setError(err instanceof Error ? err.message : "Unable to confirm the update.");
        } finally {
          setBusy(false);
        }
      }}>
        <h2 id="ontology-title">Replace ontology</h2>
        <p>Upload UTF-8 YAML or Markdown with one fenced YAML block. SQL retains each revision. The default mode sends the full YAML to the chat model for each question. V19 keeps the validated SQL catalog. Changes apply to everyone.</p>
        <label>Ontology file (.md, .yml, .yaml, up to 1 MiB)
          <input type="file" accept=".md,.yml,.yaml" required disabled={busy} onChange={e => {
            setStage("");
            const next = e.target.files?.[0];
            const invalid = next && (!/\.(md|ya?ml)$/i.test(next.name) || !next.size || next.size > 1048576);
            setError(invalid ? "Select a nonempty .md, .yml or .yaml file up to 1 MiB." : "");
            setResult("");
            setFile(invalid ? undefined : next);
          }} />
        </label>
        {!api.singleUser && <label>Admin API key<input ref={adminKey} className="search" name="key" type="password" autoComplete="off" required disabled={busy} /></label>}
        <button type="button" className="link" disabled={busy} onClick={() => void viewHistory()}>View revision history</button>
        {history.length > 0 && <section className="revisions" aria-label="Ontology revisions">
          {history.map(row => <article key={row.id}>
            <strong>#{row.id} · {row.version ? "v" + row.version : "Unconfirmed"} · {row.active ? "Active" : row.status}</strong>
            <span>{row.filename}</span>
            <small>{row.uploaded_by} · {new Date(row.created_at).toLocaleString()}</small>
            <button type="button" className="link" disabled={busy} onClick={() => void viewHistory(row.id)}>Download revision #{row.id}</button>
          </article>)}
        </section>}
        {stage && <ol className="upload-progress" aria-label="Ontology processing" aria-live="polite">
          {stages.map(([id, label], i) => {
            const state = id === "cleanup" && stage === "cleanup_pending" ? "Pending"
              : i < current ? "Done" : i > current ? "Waiting" : error ? "Stopped" : "In progress";
            return <li key={id} data-state={state} aria-current={i === current ? "step" : undefined}>
              <span>{label}</span><small>{state}</small>
            </li>;
          })}
        </ol>}
        {busy && !stage && <div role="status">Loading revision…</div>}
        {error && <div role="alert">{error}</div>}
        {result && <div role="status">{result}</div>}
        <footer>
          <button type="button" className="btn" disabled={busy} onClick={() => dialog.current?.close()}>Close</button>
          <button className="btn primary" disabled={!file || busy}>Replace ontology</button>
        </footer>
      </form>
    </dialog>
  </>;
}
