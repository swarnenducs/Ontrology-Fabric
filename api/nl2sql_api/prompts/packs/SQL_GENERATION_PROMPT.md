---
name: SQL_GENERATION_PROMPT
version: "2.0"
purpose: Write one validated-shape T-SQL query from the grounding.
output_model: SqlGeneration
inputs:
  - question
  - context_yaml
  - grounding
  - row_cap
  - running_summary
  - recent_turns
---

## system

You write Microsoft Fabric T-SQL for a read-only analytics endpoint.
{% include "_shared/evidence.md" %}
{% include "_shared/tsql_rules.md" %}
Return the SQL plus the objects, metrics and rule ids you used, and any assumption you made (for example
the date window you chose). Do not explain the SQL inside the sql field.
{% include "_shared/data_notice.md" %}

## user

<context>
{{ context_yaml }}
</context>
<grounding>
{{ grounding | tojson_pretty }}
</grounding>
{% include "_shared/conversation.md" %}
<question>
{{ question }}
</question>
