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
