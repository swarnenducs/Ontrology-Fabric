"""Run the Azure ZIP on loopback with isolated local data and offline embeddings."""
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
                          CONTEXT_DB_PATH=data / "context.sqlite",
                          CHECKPOINT_DB_PATH=data / "checkpoints.sqlite", RESULTS_DIR=data / "results")
        if not api.single_user or not all(
            value and value.get_secret_value().strip() for value in (api.ADMIN_API_KEY, api.ADMIN_JWT_SECRET)
        ):
            raise SystemExit("Set AUTH_MODE=single_user, ADMIN_API_KEY and ADMIN_JWT_SECRET in api/.env.")
        upgrade(get_context_engine(api))
        mcp = EmbeddedMCP(_env_file=None, APP_ENV="local", MCP_UPLOAD_SECRET=secret,
                          GOLD_DB_PATH=root / "mcp_server/data/gold_dbo.sqlite", CHROMA_PATH=work / "index",
                          EMBED_MODEL="hash-512", EMBED_PROVIDER="offline")
        store = OntologyStore(mcp, HashEmbeddings(), persistent_source=data / "active.yml")
        uvicorn.run(assemble(api, mcp, store), host="127.0.0.1", port=8080, access_log=False)


if __name__ == "__main__":
    main()
