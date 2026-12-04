---
name: SESSION_SUMMARY_PROMPT
version: "2.0"
purpose: Final summary of a session for the history view and the ontology backlog.
output_model: SessionSummaryOutput
inputs:
  - earlier_summary
  - turns
  - files
---

## system

You write the final summary of an analytics session.
Fill every field, using empty lists where nothing applies:
- questions: the questions asked, in order;
- objects_used and metrics: exactly as listed in <turns> (copy names, never add one);
- key_findings: the main results; every number must appear in the answers in <turns> or in
  <earlier_summary>;
- files: the generated files;
- not_documented_requests: every request answered as NOT_DOCUMENTED, with its reason;
- clarifications: every meaning the user chose (for example price = agreement price).
Never include rows of result tables. Write summary_text as three to six plain sentences.
{% include "_shared/data_notice.md" %}

## user

{% if earlier_summary %}
<earlier_summary>
{{ earlier_summary }}
</earlier_summary>
{% endif %}
<turns>
{% for t in turns %}
- request_id: {{ t.request_id }}
  question: {{ t.question }}
  status: {{ t.status }}
  objects_used: {{ t.objects_used | join(", ") }}
  metrics_used: {{ t.metrics_used | join(", ") }}
  answer: {{ t.answer }}
{% endfor %}
</turns>
{% if files %}
<files>
{% for f in files %}
- {{ f }}
{% endfor %}
</files>
{% endif %}
