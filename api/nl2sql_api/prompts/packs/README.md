# External prompt packs

Each `*.md` file (except `_shared/`) is one versioned prompt.

## Edit a prompt

1. Open the matching `NAME.md` (for example `INTENT_ROUTER_PROMPT.md`).
2. Change text under `## system` and/or `## user` (Jinja2).
3. Bump `version` in the YAML front matter (required when the text or inputs change).
4. Record fingerprints:

```bash
python -m nl2sql_api.prompts.prompt_registry --write
```

Shared fragments live in `_shared/` and are pulled in with:

```jinja
{% include "_shared/data_notice.md" %}
```

## Front matter

| Field | Meaning |
|---|---|
| `name` | Registry key (`INTENT_ROUTER_PROMPT`, …) |
| `version` | Semver-like string; bump on content change |
| `purpose` | Short description |
| `output_model` | Pydantic class name in `prompts.models` |
| `inputs` | Required payload keys (StrictUndefined) |

Runtime loads these via LangChain `ChatPromptTemplate` (`template_format="jinja2"`).
