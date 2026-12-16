# Ontrology-Fabric — Architecture & Flow (PPT brief)

Concise notes for building a presentation. Local delivery is three processes; Azure packaging is documented in `DEPLOY_AZURE.md`.

---

## 1. What it is

NL → SQL assistant for **pricing & contracts** over a **documented Gold Layer ontology**.

Answers only from documented tables, metrics, and codes — no guessing.

---

## 2. Three processes

| Process | Port | Role |
|--------|------|------|
| **UI** | 7860 | Gradio chat, Details tabs, example queries |
| **API** | 8000 | Auth, sessions, LangGraph, prompts, SSE |
| **MCP** | 8001 | Ontology, retrieval, SQL, reports |

**Ownership rule:** UI = presentation · API = conversation · MCP = data / ontology.

---

## 3. High-level architecture

```text
User → Gradio UI (:7860)
     → API REST + SSE (:8000)
        → LangGraph workflow + LLM prompts
        → Context DB (sessions / turns / backlog)
        → Results + exports (PPTX / PDF)
     → MCP tools (:8001)
        → Ontology YAML + Chroma embeddings
        → Gold data (SQLite mirror local / Fabric Azure)
```

---

## 4. Request flow (happy path)

1. User asks a business question.
2. **Intent router** → data / follow-up / export / help.
3. **Ground** via ontology (retrieve + clarify if needed).
4. **Generate SQL** → validate → execute (retry / correct).
5. **Synthesize answer** + grounding trace.
6. Stream progress + final answer to the UI.
7. Log the turn (SQL, results, request log).

---

## 5. Follow-ups (limited — not open chat)

| Intent | Meaning |
|--------|---------|
| `explain_previous` | Why / how / confidence / SQL of a prior answer |
| `result_followup` | Top-N, counts, ops on the prior result table |
| `refine_previous` | Same question with a change |
| `help` | What the assistant can do + example queries |

If a new metric is **not** in the prior result columns → escalate to a **new SQL / data_query** path.

---

## 6. API components

| Component | Notes |
|-----------|--------|
| Prompt packs | Versioned `.md` + LangChain `ChatPromptTemplate` |
| LangGraph | Intent → ground → SQL → answer (+ follow-ups) |
| Chat model | OpenAI / Azure OpenAI |
| Context store | SQLite (local) / Azure SQL (azure) |
| Checkpointer | LangGraph turn state |
| Results store | Per-turn result files |
| Exports | PPTX / PDF via MCP reports |

---

## 7. MCP components

| Component | Notes |
|-----------|--------|
| Ontology YAML | + overlays / waivers |
| Chroma | Ontology vector index |
| Embeddings | `text-embedding-3-small` |
| Gold data | SQLite mirror (local) / Fabric MSSQL (azure) |
| Tools | resolve, validate, execute, describe, procedure, reports |

---

## 8. Azure target (deploy view)

| Piece | Role |
|-------|------|
| 3 Container Apps | UI (public), API, MCP (private) |
| Entra Easy Auth | UI sign-in |
| Managed identity | API → MCP / SQL / OpenAI; MCP → Fabric |
| Azure OpenAI | Chat + embeddings |
| Azure SQL | Sessions, turns, backlog, checkpointer |
| Fabric Gold | Read-only warehouse / lakehouse |
| Key Vault | Secrets / admin key hashes |
| Optional later | Azure AI Search instead of Chroma |

See `docs/DEPLOY_AZURE.md` for the runbook.

---

## 9. Safety & trust

- Read-only SQL, allow-listed objects, row cap.
- `NOT_DOCUMENTED` + ontology backlog when a concept is missing.
- Typed answer payload + grounding trace in the UI.
- Session ownership (users cannot open another user’s session).
- `IPP_ONTO_GAP_SHOW` (old name `ONTOLOGY_GAP_SHOW` still accepted) controls whether gap detail appears in chat.

---

## 10. Suggested PPT slide order

1. Title / problem  
2. Solution overview (three processes)  
3. Architecture layers (Client → API → MCP)  
4. Turn flow (7 steps)  
5. Follow-ups  
6. Ontology + retrieval  
7. Azure deployment  
8. Demo / next steps (admin YAML upload, AI Search, prompt cache)  

---

## 11. Diagram reference

Layered flowchart (same style as the Agentic AI Platform reference):

`C:\Users\swarn\.cursor\projects\e-WorkingDir-Ontrology-Fabric\assets\ontrology-fabric-architecture-2.jpg`

---

## 12. Related docs

| Doc | Purpose |
|-----|---------|
| `docs/PROGRESS.md` | Phase status |
| `docs/IMPLEMENTATION_NOTES.md` | Decisions |
| `docs/DEPLOY_AZURE.md` | Azure runbook |
| `docs/typed_answer_payload_contract.md` | Answer payload contract |
| `Plan/feat_conversation_followups_changes.md` | Follow-ups design |
| `eval/example_queries.json` | 22 example queries |
