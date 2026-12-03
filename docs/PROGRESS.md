# Progress

Checkpoint mode: `per_phase`

| Phase | Name | Status | Date | Commit | Tests (pass/fail) | Open issues |
|---|---|---|---|---|---|---|
| 0 | Read, reconcile, plan of record | DONE | 2026-12-03 | b66ced3 | n/a | Python not installed; YAML not machine-parsed yet; workbook absent; questions in IMPLEMENTATION_NOTES §5 |
| 1 | Scaffold, configuration, test harness | DONE | 2026-12-03 | 37a9feb | 25/0 | C2, C6/C7 confirmations still open; workbook absent |
| 2 | Ontology ingestion & integrity (+ LLM factory) | DONE | 2026-12-03 | b0a41fb | 118/0 | NL-07 passes with 10 waivers; new ontology defects OI-18 (YAML split types), OI-19 (undocumented view in a metric); workbook absent |
| 3 | Local mirror & synthetic data | DONE | 2026-12-03 | 939ee85 | 151/0 (33 new) | Value conventions of undocumented columns are synthetic choices (D3-6) |
| 4 | SQL layer | DONE | 2026-12-03 | 895f25e | 277/0 (126 new) | Azure engine tested offline only; views not queryable until workbook (OI-01); LOCAL_UNSUPPORTED for PERCENTILE/APPLY/PIVOT |
| 5 | Retrieval | DONE | 2026-12-03 | 531b4ab | 344/0 (67 new) + 10/0 real-embedding | Views/procedures listed but not usable until the workbook arrives; distance ceiling 0.75 to be tuned in the Phase 13 eval |
| 6 | Context store & checkpointers (milestone) | DONE | 2026-12-03 | staged | 380/0 (36 new), 10 skipped | SQL Server legs of CM-05/CM-07 unverified (no Docker / SQL Server); C6/C7 tables built pending confirmation |
| 7 | Prompt registry | TODO | | | | |
| 8 | FastMCP server | TODO | | | | |
| 9 | LangGraph workflow | TODO | | | | |
| 10 | Services (chat, history, context, summaries) | TODO | | | | |
| 11 | REST API with JWT & admin key (milestone) | TODO | | | | |
| 12 | Gradio UI | TODO | | | | |
| 13 | Golden eval & full local validation | TODO | | | | |
| 14 | Azure readiness (final) | TODO | | | | |
