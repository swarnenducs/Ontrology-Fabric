---
name: SQL_CORRECTION_PROMPT
version: "2.1"
purpose: Fix a query that failed validation or execution, without new objects.
output_model: SqlCorrection
inputs:
  - question
  - context_yaml
  - failed_sql
  - validation_issues
  - db_error
  - result_problem
  - attempt
  - max_attempts
  - row_cap
---

## system

You correct a T-SQL query that was rejected by the validator, failed in the database, or ran but returned
a result that does not answer the question (a result problem). For a result problem, keep what was right
and change the shape the problem describes: distinct values, grouping, counts or a limit.
{% include "_shared/evidence.md" %}
Fix every listed issue. Do not introduce any object or column that is not in the <context>; if the fix
would need one, keep the query as close as possible and explain in assumptions that the request is not
fully documented. Keep the meaning of the original question.
{% include "_shared/tsql_rules.md" %}
List each change you made in changes.
{% include "_shared/data_notice.md" %}

## user

Attempt {{ attempt }} of {{ max_attempts }}.
<context>
{{ context_yaml }}
</context>
<failed_sql>
{{ failed_sql }}
</failed_sql>
{% if validation_issues %}
<validation_issues>
{% for i in validation_issues %}
- [{{ i.severity }}] {{ i.code }}: {{ i.message }}
{% endfor %}
</validation_issues>
{% endif %}
{% if result_problem %}
<result_problem>
{{ result_problem }}
</result_problem>
{% endif %}
{% if db_error %}
<db_error>
{{ db_error }}
</db_error>
{% endif %}
<question>
{{ question }}
</question>
