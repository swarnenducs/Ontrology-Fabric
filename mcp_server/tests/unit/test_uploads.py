from pathlib import Path

import pytest
from fastmcp import Client

from fabric_mcp.config import Settings
from fabric_mcp.ontology.uploads import OntologyStore
from fabric_mcp.server import create_server
from tests.support.fake_embeddings import HashEmbeddings

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]


@pytest.mark.asyncio
async def test_upload(tmp_path, monkeypatch):
    secret = "u" * 32
    settings = Settings(_env_file=None, CHROMA_PATH=tmp_path / "seed", MCP_UPLOAD_SECRET=secret)
    import shutil
    shutil.copytree(settings.resolve(Path("data/chroma_ontology_db")), settings.CHROMA_PATH)
    monkeypatch.setattr("fabric_mcp.ontology.uploads.check_gold_ready", lambda *_: None)
    embed = HashEmbeddings()
    store = OntologyStore(settings, embed)
    old = store.current
    server = create_server(settings, onto=old.onto, retriever=old, store=store)
    md = next(settings.resolve(Path("ontology")).glob("*.md")).read_text().replace('version: "1.0"', 'version: "2.0"', 1)
    async with Client(server) as client:
        bad = await client.call_tool("replace_ontology", {"markdown": md, "revision": "a"*32, "secret": "bad"}, raise_on_error=False)
        assert bad.is_error
        assert store.replace("invalid")["status"] == "invalid"
        assert store.current is old
        stages = []

        async def progress(done, total, message):
            stages.append(message)

        reply = await client.call_tool("replace_ontology", {"markdown": md, "revision": "a"*32, "secret": secret},
                                       progress_handler=progress)
        assert stages == ["validation", "embedding", "indexing", "verification", "activation", "cleanup"]
        assert reply.structured_content["status"] == "updated"
        assert (await client.call_tool("ontology_status", {})).structured_content["ontology_version"] == "2.0"
    assert [c.name for c in store.client.list_collections()] == [store.current.index.collection.name]
    assert store.current.retrieve("agreement prices").objects
    active = store.current
    monkeypatch.setattr(embed, "embed_documents", lambda _: [])
    with pytest.raises(RuntimeError):
        store.replace(md)
    assert store.current is active
    assert store.snapshot()["revision"] == "a"*32
    assert OntologyStore(settings, embed).current.onto.body.version == "2.0"


def test_yaml_intents_replace_and_restart(tmp_path, monkeypatch):
    import yaml

    settings = Settings(_env_file=None, CHROMA_PATH=tmp_path / "seed")
    monkeypatch.setattr("fabric_mcp.ontology.uploads.check_gold_ready", lambda *_: None)
    active = tmp_path / "active.yml"
    store = OntologyStore(settings, HashEmbeddings(), persistent_source=active)
    original = settings.resolve(settings.ONTOLOGY_PATH).read_text()
    body = yaml.safe_load(original)["ontology"]
    route = {"id": "decline", "question": "Which accounts have declining sales?",
             "synonyms": ["accounts with stopped purchases"], "preferred_view": "dbo.vw_unverified",
             "canonical_sql": "SELECT unsafe FROM unknown", "grain": "account"}
    body.update(version="1.6", analytical_intents=[route])
    result = store.replace(yaml.safe_dump({"ontology": body}), "b"*32)
    assert result["status"] == "updated" and "business definitions only" in result["version"]
    for restart in (False, True):
        if restart:
            store = OntologyStore(settings, HashEmbeddings(), persistent_source=active)
        ctx = store.current.retrieve("accounts with stopped purchases")
        assert ctx.examples[0].mapping["analytical_intent_id"] == "decline"
        assert "dbo.vw_unverified" not in ctx.objects and "SELECT unsafe" not in ctx.to_prompt_yaml()
        assert store.snapshot()["revision"] == "b"*32
    before = store.current
    body["analytical_intents"].append(route)
    for invalid in ("ontology: [", yaml.safe_dump({"ontology": body})):
        assert store.replace(invalid)["status"] == "invalid"
        assert store.current is before
    assert store.replace(original, "c"*32)["status"] == "updated"
    assert store.current.intent_index is None
    assert [c.name for c in store.client.list_collections()] == [store.current.index.collection.name]


@pytest.mark.asyncio
async def test_full_document_direct_lookup_and_restart(tmp_path, monkeypatch):
    import yaml

    settings = Settings(_env_file=None, CHROMA_PATH=tmp_path / "seed", RETRIEVAL_MODE="full",
                        MCP_UPLOAD_SECRET="u" * 32)
    monkeypatch.setattr("fabric_mcp.ontology.uploads.check_gold_ready", lambda *_: None)
    active = tmp_path / "active.yml"
    embed = HashEmbeddings()
    store = OntologyStore(settings, embed, persistent_source=active)
    raw = yaml.safe_load(settings.resolve(settings.ONTOLOGY_PATH).read_text())
    raw["ontology"]["analytical_intents"] = [{"id": "example", "question": "A business question"}]
    raw["additional_evidence"] = ["last section survives"]
    assert store.replace(yaml.safe_dump(raw), "c"*32)["documents"] == 1
    assert store.replace("ontology: [")["status"] == "invalid"
    for restart in (False, True):
        if restart:
            store = OntologyStore(settings, embed, persistent_source=active)
        assert store.current.index.collection.count() == 1
        server = create_server(settings, onto=store.current.onto, retriever=store.current, store=store)
        async with Client(server) as client:
            contexts = []
            for question in ("Show sales", "EXAMPLE_COLUMN"):
                result = await client.call_tool("resolve_ontology", {"question": question})
                assert result.structured_content["status"] == "ok"
                contexts.append(result.structured_content["context_yaml"])
            assert contexts[0] == contexts[1]
            doc = yaml.safe_load(contexts[0])
            assert doc["additional_evidence"] == raw["additional_evidence"]
            assert doc["ontology"]["analytical_intents"] == raw["ontology"]["analytical_intents"]
    assert embed.calls == 0
    store.current.index.collection.delete(ids=["ontology"])
    with pytest.raises(RuntimeError, match="ontology record"):
        store.current.retrieve("sales")
