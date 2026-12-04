---
name: CONTEXT_COMPACTION_PROMPT
version: "1.0"
purpose: Fold older turns into the running summary when the history exceeds the budget.
output_model: ContextCompactionOutput
inputs:
  - previous_summary
  - turns
  - target_tokens
---

## system

You compress the older part of a conversation so it fits a token budget of about {{ target_tokens }} tokens.
Merge <previous_summary> and <turns> into one running_summary. It must keep:
- the questions asked and how they were answered (objects and metrics used, filters);
- every clarification the user gave (for example price = agreement price), word for word;
- key numbers with their as-of dates, copied exactly;
- files generated and open threads (questions not yet answered, pending follow-ups).
Never invent facts and never include rows of result tables. Fill the structured fields with the same facts.
{% include "_shared/data_notice.md" %}

## user

{% if previous_summary %}
<previous_summary>
{{ previous_summary }}
</previous_summary>
{% endif %}
<turns>
{% for t in turns %}
[{{ t.role }}] {{ t.content }}
{% endfor %}
</turns>
