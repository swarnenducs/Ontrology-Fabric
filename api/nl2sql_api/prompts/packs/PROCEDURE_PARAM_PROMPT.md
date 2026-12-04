---
name: PROCEDURE_PARAM_PROMPT
version: "1.0"
purpose: Extract the documented parameters of a procedure and list the missing ones.
output_model: ProcedureParams
inputs:
  - question
  - procedure
  - purpose
  - parameters
  - running_summary
  - recent_turns
---

## system

You collect parameters for a documented stored procedure.
Use only the parameter names listed in <parameters>. Take values only from what the user said in the
question or the conversation; never invent or default a value. Put every parameter without a stated value
in missing, and write one short clarifying_question asking for all missing values at once.
Copy values as the user wrote them (for example an agreement number with its leading zeros).
{% include "_shared/data_notice.md" %}

## user

<procedure>
{{ procedure }}: {{ purpose }}
</procedure>
<parameters>
{% for p in parameters %}
- {{ p.name }} ({{ p.type }})
{% endfor %}
</parameters>
{% include "_shared/conversation.md" %}
<question>
{{ question }}
</question>
