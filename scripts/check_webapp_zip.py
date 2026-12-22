"""Isolated offline smoke test of the combined app using the ZIP's own modules."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

root = Path(__file__).resolve().parents[1]
with TemporaryDirectory() as tmp:
    work = Path(tmp)
    with ZipFile(root / "Fabric-WebApp.zip") as archive:
        assert archive.testzip() is None
        assert not any(".env" in p or ".sqlite" in p or "__pycache__" in p for p in archive.namelist())
        archive.extractall(work)
    subprocess.run(["bash", "-n", "startup.sh"], cwd=work, check=True)
    shutil.copy(root / "mcp_server/tests/support/fake_embeddings.py", work / "offline_embeddings.py")
    shutil.copy(root / "mcp_server/data/gold_dbo.sqlite", work / "gold.sqlite")
    os.environ["PYTHONPATH"] = os.pathsep.join([str(work / "api"), str(work / "mcp_server")])
    subprocess.run([sys.executable, "-c", """
from pathlib import Path
import hashlib
from fastapi.testclient import TestClient
from combined import EmbeddedAPI, EmbeddedMCP, OntologyStore, assemble, get_context_engine, upgrade
from offline_embeddings import HashEmbeddings

secret = "s" * 32
key = "offline-only"
api = EmbeddedAPI(_env_file=None, AUTH_MODE="single_user", ADMIN_JWT_SECRET="x"*32, MCP_UPLOAD_SECRET=secret,
                  ADMIN_API_KEY=key)
upgrade(get_context_engine(api))
def boot(n):
    mcp = EmbeddedMCP(_env_file=None, MCP_UPLOAD_SECRET=secret, GOLD_DB_PATH=Path("gold.sqlite").absolute(),
                      CHROMA_PATH=Path("cache"+str(n)).absolute(), EMBED_MODEL="hash", EMBED_PROVIDER="offline")
    store = OntologyStore(mcp, HashEmbeddings(), persistent_source=Path("live/active.yml"))
    return TestClient(assemble(api, mcp, store, llm=object()))
with boot(1) as c:
    assert c.get("/").status_code == 200 and c.get("/mcp").status_code == 404
    assert c.get("/health").is_success and c.get("/ready").is_success
    assert c.post("/auth/dev-token").status_code in (404, 405)
    assert c.post("/api/v1/admin/token").status_code == 401
    token = c.post("/api/v1/admin/token", json={"user_id":"EMP001", "secret":key}).json()["access_token"]
    headers = {"Authorization": "Bearer "+token}
    me = c.get("/api/v1/me", headers=headers).json()
    assert me["user_id"] == hashlib.sha256(b"EMP001").hexdigest() and me["roles"] == ["Admin"]
    assert c.get("/admin/ontology/integrity", headers=headers).json()["index_documents"] == 1
    md = c.get("/admin/ontology/versions", headers=headers).json()
    source = c.get("/admin/ontology/versions/1", headers=headers).text
    response = c.post("/admin/ontology/upload", headers={**headers, "Accept":"text/event-stream"},
                      json={"filename":"test.md","markdown":source})
    assert "document" in response.text and "event: complete" in response.text, response.text
with boot(2) as c:
    history = c.get("/admin/ontology/versions", headers=headers).json()
    assert history[0]["active"] and history[0]["id"] == 2 and len(history)==2
print("ZIP smoke test passed")
"""], cwd=work, check=True)
