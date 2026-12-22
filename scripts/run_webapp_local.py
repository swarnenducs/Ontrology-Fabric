"""Run the Azure ZIP on loopback with isolated local data and offline embeddings."""
import hashlib
import os
from pathlib import Path
import secrets
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import uvicorn


def main():
    root = Path(__file__).resolve().parents[1]
    data = root / ".local-webapp"
    data.mkdir(mode=0o700, exist_ok=True)
    key = data / "admin-key.txt"
    if not key.exists():
        with key.open("x") as f:
            f.write(secrets.token_urlsafe(32))
    key.chmod(0o600)
    os.environ["ANONYMIZED_TELEMETRY"] = "False"
    with TemporaryDirectory(prefix="fabric-local-") as tmp:
        work = Path(tmp)
        with ZipFile(root / "Fabric-WebApp.zip") as archive:
            archive.extractall(work)
        sys.path[:0] = [str(work), str(work / "api"), str(work / "mcp_server"),
                        str(root / "mcp_server/tests/support")]
        from combined import EmbeddedAPI, EmbeddedMCP, OntologyStore, assemble, get_context_engine, upgrade
        from fake_embeddings import HashEmbeddings

        secret = secrets.token_hex(32)
        api = EmbeddedAPI(_env_file=root / "api/.env", APP_ENV="local", MCP_UPLOAD_SECRET=secret,
                          JWT_DEV_SECRET=secrets.token_hex(32), CONTEXT_DB_PATH=data / "context.sqlite",
                          CHECKPOINT_DB_PATH=data / "checkpoints.sqlite", RESULTS_DIR=data / "results",
                          ADMIN_API_KEY_HASHES="local:" + hashlib.sha256(key.read_bytes()).hexdigest())
        upgrade(get_context_engine(api))
        mcp = EmbeddedMCP(_env_file=None, APP_ENV="local", MCP_UPLOAD_SECRET=secret,
                          GOLD_DB_PATH=root / "mcp_server/data/gold_dbo.sqlite", CHROMA_PATH=work / "index",
                          EMBED_MODEL="hash-512", EMBED_PROVIDER="offline")
        store = OntologyStore(mcp, HashEmbeddings(), persistent_source=data / "active.yml")
        uvicorn.run(assemble(api, mcp, store), host="127.0.0.1", port=8080, access_log=False)


if __name__ == "__main__":
    main()
