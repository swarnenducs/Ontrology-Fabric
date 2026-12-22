import { OntologyUpload } from "./components/OntologyUpload";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiClient, ApiError } from "./api";
import { Composer } from "./components/Composer";
import { Details } from "./components/Details";
import { Message } from "./components/Message";
import { Sidebar } from "./components/Sidebar";
import { quickReplies } from "./format";
import type { Block, CallEntry, ChatItem, ContextOut, MeOut, Payload, PendingQuestion, SessionOut, StreamEvent } from "./types";

export const STARTERS = [
  { label: "Agreement prices", text: "What is the agreement price for each product on agreement 0000012345?" },
  { label: "Customers on an agreement", text: "Which end customers are covered by agreement 0000012345?" },
  { label: "Margin by franchise", text: "Gross margin % by franchise for the last 12 months" },
  { label: "What a code means", text: "What does ZBGP mean?" },
];

let seq = 0;
const key = () => `m${++seq}`;

/** The payload the API sent with an event, or one built from the older flat fields. */
export function payloadOf(event: string, data: Record<string, unknown>): Payload {
  const p = data.payload as Payload | undefined;
  if (p?.blocks?.length) return p;
  let blocks: Block[];
  if (event === "clarification") {
    const q = (data.question ?? {}) as PendingQuestion;
    blocks = [{ type: "clarification", question: q.question ?? "Could you clarify?", options: q.options ?? [] }];
  } else if (event === "not_documented") {
    blocks = [{ type: "notice", level: "warning", code: "NOT_DOCUMENTED", title: "Not documented", message: String(data.message ?? "") }];
  } else if (event === "error") {
    blocks = [{ type: "notice", level: "error", code: String(data.code ?? "error"), title: "Could not answer", message: String(data.message ?? "") }];
  } else {
    blocks = [{ type: "text", markdown: String(data.answer ?? "") }];
  }
  return { blocks, grounding_trace: (data.trace as Payload["grounding_trace"]) ?? null };
}

const defaultApi = new ApiClient();

export default function App({ api = defaultApi }: { api?: ApiClient }) {
  const [locked, setLocked] = useState<"key" | "id" | null>(null);
  const [me, setMe] = useState<MeOut | null>(null);
  const [sessions, setSessions] = useState<SessionOut[]>([]);
  const [query, setQuery] = useState("");
  const [sid, setSid] = useState<string | null>(null);
  const [items, setItems] = useState<ChatItem[]>([]);
  const [pending, setPending] = useState<PendingQuestion | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [context, setContext] = useState<ContextOut | null>(null);
  const [detailsKey, setDetailsKey] = useState<string | null>(null);
  const [sideOpen, setSideOpen] = useState(true);
  const [running, setRunning] = useState(false);
  const [draft, setDraft] = useState("");
  const [note, setNote] = useState<string | null>(null);
  const [focusKey, setFocusKey] = useState(0);
  const endRef = useRef<HTMLDivElement>(null);
  /** The answer in progress: aborting it ends the request; `stopping` is the server-side stop. */
  const live = useRef<{ abort: AbortController; userKey: string; replyKey: string; text: string; stopped: boolean } | null>(null);
  const stopping = useRef<Promise<unknown> | null>(null);

  const report = useCallback((e: unknown) => {
    if (e instanceof ApiError && ["admin_key_required", "user_id_required"].includes(e.code)) {
      setLocked(previous => {
        return e.code === "admin_key_required" ? "key" : previous ?? "id";
      });
      return;
    }
    setProblem(e instanceof ApiError ? e.message : "Something went wrong in the app. Please try again.");
  }, []);

  const refreshSessions = useCallback(
    (q = query) => api.sessions(q).then((p) => setSessions(p.items)).catch(report),
    [api, query, report],
  );

  useEffect(() => {
    api.me().then(setMe).catch(report);
  }, [api, report]);

  useEffect(() => {
    if (!me || locked) return;
    const t = setTimeout(() => void refreshSessions(query), 250);
    return () => clearTimeout(t);
  }, [query, refreshSessions, me, locked]);

  useEffect(() => {
    // Braces matter: newer browsers return a Promise from scrollIntoView, and an effect may only return a clean-up.
    endRef.current?.scrollIntoView?.({ behavior: "smooth", block: "end" });
  }, [items]);

  const update = (k: string, change: (i: ChatItem) => ChatItem) =>
    setItems((all) => all.map((i) => (i.key === k ? change(i) : i)));

  const open = async (id: string) => {
    setProblem(null);
    setDetailsKey(null);
    try {
      const m = await api.messages(id);
      setSid(id);
      setItems(
        m.messages.map((x) => ({ key: key(), role: x.role, text: x.text, requestId: x.request_id, payload: x.payload ?? null })),
      );
      setPending(m.pending?.question ? m.pending : null);
      api.context(id).then(setContext).catch(() => setContext(null));
    } catch (e) {
      report(e);
    }
  };

  const newChat = () => {
    setSid(null);
    setItems([]);
    setPending(null);
    setContext(null);
    setDetailsKey(null);
    setProblem(null);
  };

  const send = async (text: string) => {
    if (busy) return;
    setProblem(null);
    setNote(null);
    setBusy(true);
    setRunning(true);
    setDraft("");
    const replyKey = key();
    const userKey = key();
    const resuming = pending !== null;
    const abort = new AbortController();
    live.current = { abort, userKey, replyKey, text, stopped: false };
    setPending(null);
    setItems((all) => [...all, { key: userKey, role: "user", text }, { key: replyKey, role: "assistant", text: "", running: true, progress: [] }]);
    try {
      // A stop just pressed must finish on the server first, or the new message would be refused as busy.
      await stopping.current?.catch(() => undefined);
      let id = sid;
      if (!id) {
        id = (await api.createSession()).session_id;
        setSid(id);
      }
      const onEvent = ({ event, data }: StreamEvent) => {
        if (event === "progress") {
          update(replyKey, (i) => ({ ...i, progress: [...(i.progress ?? []), String(data.label ?? data.step ?? "")] }));
        } else if (["answer", "clarification", "not_documented", "error"].includes(event)) {
          const payload = payloadOf(event, data);
          update(replyKey, (i) => ({
            ...i,
            text: String(data.answer ?? data.message ?? ""),
            payload,
            requestId: (data.request_id as string | undefined) ?? i.requestId,
            calls: (data.calls as CallEntry[] | undefined) ?? [],
          }));
          if (event === "clarification") setPending((data.question as PendingQuestion) ?? { question: "" });
        } else if (event === "done") {
          update(replyKey, (i) => ({ ...i, running: false, requestId: i.requestId ?? (data.request_id as string | null) }));
        }
      };
      await (resuming ? api.resume(id, text, onEvent, abort.signal) : api.ask(id, text, onEvent, abort.signal));
      api.context(id).then(setContext).catch(() => undefined);
      void refreshSessions();
    } catch (e) {
      if (!live.current?.stopped) {
        report(e);
        setItems((all) => all.filter((i) => i.key !== replyKey || (i.payload?.blocks?.length ?? 0) > 0));
      }
    } finally {
      update(replyKey, (i) => ({ ...i, running: false }));
      if (live.current?.abort === abort) live.current = null;
      setRunning(false);
      setBusy(false);
    }
  };

  /** Stop the running answer: drop it from the chat and put the question back in the box to edit. */
  const stop = () => {
    const run = live.current;
    if (!run || run.stopped) return;
    run.stopped = true;
    if (sid) stopping.current = api.stop(sid).catch(() => undefined);
    run.abort.abort();
    setItems((all) => all.filter((i) => i.key !== run.userKey && i.key !== run.replyKey));
    setDraft(run.text);
    setNote("Stopped. Edit your question and send it again.");
    setFocusKey((n) => n + 1);
  };

  const edit = (text: string) => {
    setDraft(text);
    setNote(null);
    setFocusKey((n) => n + 1);
  };

  const download = (url: string, name: string) => void api.download(url, name).catch(report);

  const rate = (item: ChatItem, rating: 1 | -1) => {
    if (!sid || !item.requestId) return;
    update(item.key, (i) => ({ ...i, rating }));
    api.feedback(sid, item.requestId, rating).catch(report);
  };

  const exportReport = async (format: "pdf" | "pptx") => {
    if (!sid || busy) return;
    setBusy(true);
    setProblem(null);
    try {
      const out = await api.exportReport(sid, format);
      const blocks: Block[] = [
        { type: "text", markdown: out.message },
        ...out.files.map((f) => ({ type: "file", file_id: f.file_id, format: f.format, file_name: f.file_name, download_url: f.download_url }) as Block),
      ];
      setItems((all) => [...all, { key: key(), role: "assistant", text: out.message, payload: { blocks } }]);
    } catch (e) {
      report(e);
    } finally {
      setBusy(false);
    }
  };

  const endSession = async () => {
    if (!sid || busy) return;
    try {
      const out = await api.endSession(sid);
      const text = out.summary_text ? `**Session summary**\n\n${out.summary_text}` : "This conversation is closed. Start a new chat any time.";
      setItems((all) => [...all, { key: key(), role: "assistant", text }]);
      void refreshSessions();
    } catch (e) {
      report(e);
    }
  };

  const lastAssistant = [...items].reverse().find((i) => i.role === "assistant" && !i.running);
  const chips = pending
    ? (pending.options ?? []).map((o) => ({ label: o, text: o }))
    : quickReplies(lastAssistant?.payload?.blocks);
  const detailsItem = items.find((i) => i.key === detailsKey) ?? null;
  const asOf = useMemo(() => [...items].reverse().find((i) => i.payload?.grounding_trace?.as_of)?.payload?.grounding_trace?.as_of, [items]);
  const usage = context ? Math.min(100, Math.round((100 * context.context_tokens) / Math.max(1, context.budget_tokens))) : 0;

  if (locked) return (
    <div className="access-backdrop">
    <section className="access-panel" role="dialog" aria-modal="true" aria-labelledby="session-title">
      <span className="badge"><img className="agent-logo" src="/agent.svg" alt="" />IPP Insight AI</span>
      <h1 id="session-title">Start your session</h1>
      <p>Use the same ID each time to find your previous conversations.</p>
      <form onSubmit={async e => {
        e.preventDefault();
        const fields = new FormData(e.currentTarget);
        const userId = String(fields.get("userId") ?? "").trim();
        if (!/^[A-Za-z0-9_.@-]{1,128}$/.test(userId)) {
          setProblem("Enter a user ID using letters, numbers, dots, hyphens, @ or underscores.");
          return;
        }
        const input = e.currentTarget.elements.namedItem("apiKey") as HTMLInputElement | null;
        const key = input?.value.trim() ?? "";
        if (input) input.value = "";
        setBusy(true);
        setProblem(null);
        try {
          await api.unlock(key, userId);
          const identity = await api.me();
          const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(userId));
          const expected = Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, "0")).join("");
          if (identity.user_id !== expected) {
            setProblem("The server could not confirm your user ID. Please refresh and try again.");
            return;
          }
          setMe(identity);
          setLocked(null);
        } catch (err) {
          if (err instanceof ApiError && err.code === "admin_key_required") setProblem(err.message);
          else report(err);
        } finally {
          setBusy(false);
        }
      }}>
        <label>User ID<input className="search" name="userId" autoFocus required maxLength={128}
          defaultValue={api.sessionOwner} readOnly={!!api.sessionOwner} placeholder="e.g. EMP001" /></label>
        {locked === "key" && <label>API key<input className="search" type="password" name="apiKey" required autoComplete="off" /></label>}
        {problem && <p role="alert">{problem}</p>}
        <button className="btn primary" disabled={busy}>Continue</button>
      </form>
    </section>
    </div>
  );

  return (
    <div className={"app" + (sideOpen ? "" : " side-closed")}>
      {sideOpen && (
        <Sidebar sessions={sessions} activeId={sid} query={query} onQuery={setQuery} onNew={newChat} onOpen={(id) => void open(id)} />
      )}
      <main className="main">
        <header className="topbar">
          <button className="link" onClick={() => setSideOpen((v) => !v)} aria-label="Toggle history">
            {sideOpen ? "Hide history" : "Show history"}
          </button>
          <div className="brand"><img className="agent-logo" src="/agent.svg" alt="" />IPP Insight AI</div>
          {api.singleUser && me && <button className="link" disabled={busy} onClick={() => window.location.reload()}>
            {api.sessionOwner} · Switch user
          </button>}
          {me && <span className="badge">{me.environment === "azure" ? "Fabric" : "Local test data"}</span>}
          {asOf && <span className="muted small">data as of {asOf}</span>}
          <div className="grow" />
          {me?.features.ontology_upload && (api.singleUser || me.environment === "local" || me.roles.includes("Admin")) && (
            <OntologyUpload api={api} onAuthError={report} local={me.environment === "local"} disabled={busy} />
          )}
          {context && (
            <div className="meter" title={`${context.context_tokens.toLocaleString("en-US")} of ${context.budget_tokens.toLocaleString("en-US")} tokens`}>
              <div className="meter-bar"><div style={{ width: `${usage}%` }} /></div>
              <span className="muted small">memory {usage}%</span>
            </div>
          )}
          {sid && (
            <div className="top-actions">
              <button className="btn" disabled={busy} onClick={() => void exportReport("pptx")}>Export PPT</button>
              <button className="btn" disabled={busy} onClick={() => void exportReport("pdf")}>Export PDF</button>
              <button className="btn" disabled={busy} onClick={() => void endSession()}>End session</button>
            </div>
          )}
        </header>

        <section className="chat" aria-live="polite">
          {items.length === 0 ? (
            <div className="empty">
              <h1>What would you like to know about pricing?</h1>
              <p className="muted">Ask about agreement prices, customers, products and margins. I answer from the documented data and show the numbers underneath.</p>
              <div className="starters">
                {STARTERS.map((s) => (
                  <button key={s.label} className="starter" disabled={busy} onClick={() => void send(s.text)}>
                    <b>{s.label}</b>
                    <span>{s.text}</span>
                  </button>
                ))}
              </div>
            </div>
          ) : (
            <div className="thread">
              {items.map((i) => (
                <Message
                  key={i.key}
                  item={i}
                  actions={{ download }}
                  onRate={(r) => rate(i, r)}
                  onDetails={() => setDetailsKey(i.key)}
                  onEdit={i.role === "user" && !busy ? () => edit(i.text) : undefined}
                />
              ))}
              <div ref={endRef} />
            </div>
          )}
        </section>

        {problem && (
          <div className="problem" role="alert">
            <b>Problem:</b> {problem}
            <button className="link" onClick={() => setProblem(null)}>Dismiss</button>
          </div>
        )}
        {note && (
          <div className="note" role="status">
            {note}
            <button className="link" onClick={() => setNote(null)}>Dismiss</button>
          </div>
        )}
        <Composer
          running={running}
          disabled={busy && !running}
          value={draft}
          onChange={setDraft}
          chips={chips}
          onSend={(t) => void send(t)}
          onStop={stop}
          focusKey={focusKey}
        />
      </main>
      {detailsItem && <Details item={detailsItem} onClose={() => setDetailsKey(null)} />}
    </div>
  );
}
