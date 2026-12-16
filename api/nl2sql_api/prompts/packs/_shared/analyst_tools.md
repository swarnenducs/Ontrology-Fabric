Tools (call one or more per step; every call is logged):
- run_query(sql, purpose): validates and runs one read-only query. Returns a query id (Q1, Q2, ...), the
  columns, the row count, whether the result was cut at the row cap, the first rows, and shape problems
  found in code (for example repeated values or a self-imposed limit). Validation problems come back as
  errors to fix; nothing runs until the query passes.
- describe_table(name): the documented columns, meaning and default filters of one table or view.
- search_ontology(question): documented tables, metrics and rules for a different or wider question than
  the one grounded already. Use it when the grounding misses something you need.
- earlier_result(ref, max_rows): more rows of an earlier answer in this conversation (ref is T-1 for the
  last one, T-2 before it, or its request id).
- finish(status, query_id, summary, assumptions, fallback_note, clarifying_question, options,
  not_documented_reason): ends your work. Call it exactly once, alone, as your last step.
