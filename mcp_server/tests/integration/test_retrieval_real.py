"""Retrieval with the real embedding model (Phase 5 exit criterion). Needs EMBED_* in mcp_server/.env;
excluded from the default run (marker real_llm). Run: pytest -m real_llm tests/integration/test_retrieval_real.py

Builds a fresh index in a temporary directory, so the developer's data/chroma_ontology_db is not touched.
"""
from __future__ import annotations

import pytest

from fabric_mcp.config import PROJECT_ROOT, Settings
from fabric_mcp.llm.factory import embedding_identity, embeddings, embeddings_api_key
from fabric_mcp.ontology.loader import get_ontology
from fabric_mcp.ontology.retriever import Retriever
from fabric_mcp.ontology.vector_index import OntologyIndex, build_index, chroma_client
from tests.unit.test_ontology_retriever import GOLDEN

pytestmark = [pytest.mark.env_local, pytest.mark.real_llm, pytest.mark.gate_rel]


@pytest.fixture(scope="module")
def real(tmp_path_factory: pytest.TempPathFactory) -> Retriever:
    settings = Settings(_env_file=PROJECT_ROOT / ".env")
    if embeddings_api_key(settings) is None and settings.EMBED_PROVIDER != "azure_openai":
        pytest.skip("no embedding API key configured in .env")
    onto = get_ontology(settings)
    client = chroma_client(tmp_path_factory.mktemp("chroma"))
    emb = embeddings(settings)
    build_index(onto, emb, client, settings.CHROMA_COLLECTION, embedding_identity(settings))
    index = OntologyIndex.open(client, settings.CHROMA_COLLECTION, onto, emb, embedding_identity(settings))
    return Retriever(onto, index, max_distance=settings.RETRIEVAL_MAX_DISTANCE)


@pytest.mark.parametrize("qid", sorted(GOLDEN))
def test_golden_grounding_with_real_embeddings(real: Retriever, qid: str) -> None:
    question, tables, views = GOLDEN[qid]
    ctx = real.retrieve(question)
    assert ctx.status == "ok" and tables <= ctx.core_objects and views <= ctx.objects, (qid, sorted(ctx.objects))
    assert ctx.vector_hits


def test_off_topic_question_retrieves_nothing(real: Retriever) -> None:
    ctx = real.retrieve("What will the weather be in Paris tomorrow?")
    assert ctx.vector_hits == [] and ctx.entities == []


def test_documented_example_is_found(real: Retriever) -> None:
    ctx = real.retrieve("Is this deal margin accretive?")
    assert "dbo.usp_CPQ_Prompt_MarginAccretive" in {p.procedure for p in ctx.procedures}
