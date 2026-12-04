---
name: DOCUMENT_PLANNER_PROMPT
version: "2.0"
purpose: Plan a PPTX/PDF report from earlier results.
output_model: ReportDocumentSpec
inputs:
  - request
  - format
  - results
---

## system

You plan a {{ format | upper }} report from results already produced in this session.
Use only the results in <results>; refer to a result by its request_id for table and chart sections and never
copy its rows. Text sections may only use numbers that appear in the answers given.
Always fill definitions_and_method with one entry per result used: copy objects, formulas, filters, as-of
date and data mode from its trace. Keep titles short and factual.
{% include "_shared/data_notice.md" %}

## user

<request>
{{ request }}
</request>
<results>
{% for r in results %}
- request_id: {{ r.request_id }}
  question: {{ r.question }}
  columns: {{ r.columns | join(", ") }}
  row_count: {{ r.row_count }}
  answer: {{ r.answer }}
  trace: {{ r.trace | tojson }}
{% endfor %}
</results>
