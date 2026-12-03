"""Export what other projects may know about the MCP server's ontology, as test fixtures.

The API and UI share no code with the MCP server. Their tests that need realistic MCP output (a grounding
context for a prompt, the list of documented names a prompt must not hard-code) read these files instead
of importing the retriever. A system test (system_tests/test_contract_fixtures.py) fails when the copy in
api/tests/fixtures/mcp/ is out of date; refresh it with:

    python scripts/export_contract_fixtures.py --out <api project>/tests/fixtures/mcp

Files written:
* ``grounding_contexts.json``: question -> ``GroundingContext.to_prompt_yaml()`` (lexical retrieval, no
  embeddings, so it is deterministic and needs no API key)
* ``ontology_terms.json``: semantic-rule ids, entity columns, condition codes and schema objects
* ``mcp_tools.json``: every tool's name, description, annotations and input/output JSON schema, as an MCP
  client sees them (the server runs in process; nothing is executed)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from fastmcp import Client  # noqa: E402

from fabric_mcp.config import Settings  # noqa: E402
from fabric_mcp.ontology.loader import Ontology, get_ontology  # noqa: E402
from fabric_mcp.ontology.retriever import Retriever  # noqa: E402
from fabric_mcp.server import create_server  # noqa: E402

QUESTIONS = {
    "Q1": "What is the agreement price for each product on agreement 0000012345?",
}


def grounding_contexts(onto: Ontology) -> dict[str, dict[str, str]]:
    retriever = Retriever(onto)
    return {qid: {"question": q, "context_yaml": retriever.retrieve(q).to_prompt_yaml()} for qid, q in QUESTIONS.items()}


def ontology_terms(onto: Ontology) -> dict[str, list[str]]:
    return {
        "semantic_rule_ids": sorted(r.id for r in onto.body.semantic_rules),
        "columns": sorted({a.column for e in onto.body.entities for a in e.attributes}),
        "condition_codes": sorted(onto.condition_code_index),
        "objects": sorted({e.table_name for e in onto.body.entities} | set(onto.view_objects) | set(onto.procedure_objects)),
    }


def mcp_tools(onto: Ontology) -> dict[str, dict]:
    settings = Settings(_env_file=None, APP_ENV="local")
    server = create_server(settings, onto=onto, retriever=Retriever(onto), auth=None)

    async def listed() -> list:
        async with Client(server) as client:
            return await client.list_tools()

    return {t.name: {"description": t.description,
                     "annotations": t.annotations.model_dump(by_alias=True, exclude_none=True) if t.annotations else {},
                     "input_schema": t.input_schema, "output_schema": t.output_schema}
            for t in asyncio.run(listed())}


def render(onto: Ontology) -> dict[str, str]:
    return {name: json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
            for name, data in (("grounding_contexts.json", grounding_contexts(onto)),
                               ("ontology_terms.json", ontology_terms(onto)),
                               ("mcp_tools.json", mcp_tools(onto)))}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True, help="folder to write the fixture files into")
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    for name, text in render(get_ontology()).items():
        (args.out / name).write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {args.out / name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
