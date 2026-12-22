"""Run the Azure ZIP on loopback with isolated local data and full YAML retrieval by default."""
import argparse
import os
from pathlib import Path
import secrets
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import uvicorn


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-embeddings", action="store_true",
                        help="Send ontology and query text to the embedding provider in mcp_server/.env.")
    parser.add_argument("--intent-ontology", type=Path,
                        help="Supplement local retrieval with analytical intents from a YAML file.")
    args = parser.parse_args()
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


        secret = secrets.token_hex(32)
        api = EmbeddedAPI(_env_file=root / "api/.env", APP_ENV="local", MCP_UPLOAD_SECRET=secret,
                          CONTEXT_DB_PATH=data / "context.sqlite",
                          CHECKPOINT_DB_PATH=data / "checkpoints.sqlite", RESULTS_DIR=data / "results")
        if not api.single_user or not all(
            value and value.get_secret_value().strip() for value in (api.ADMIN_API_KEY, api.ADMIN_JWT_SECRET)
        ):
            raise SystemExit("Set AUTH_MODE=single_user, ADMIN_API_KEY and ADMIN_JWT_SECRET in api/.env.")
        upgrade(get_context_engine(api))
        if api.LLM_CHAT_MODEL == "<chat-model-name>" or (
            api.LLM_API_KEY and api.LLM_API_KEY.get_secret_value() == "<your-provider-api-key>"
        ):
            print("Chat configuration contains placeholders. Set LLM_CHAT_MODEL and LLM_API_KEY in api/.env.",
                  file=sys.stderr)
        common = dict(APP_ENV="local", MCP_UPLOAD_SECRET=secret,
                      GOLD_DB_PATH=root / "mcp_server/data/gold_dbo.sqlite", CHROMA_PATH=work / "index")
        source = data / "active.yml"
        if not (args.live_embeddings or args.intent_ontology):
            mcp = EmbeddedMCP(_env_file=None, RETRIEVAL_MODE="full", **common)
            store = OntologyStore(mcp, persistent_source=source)
        elif args.live_embeddings:
            mcp = EmbeddedMCP(_env_file=root / "mcp_server/.env", RETRIEVAL_MODE="hybrid", **common)
            store = OntologyStore(mcp, persistent_source=source)
        else:
            from fake_embeddings import HashEmbeddings

            print("Using test embeddings. For semantic retrieval, configure mcp_server/.env and "
                  "run with --live-embeddings.", file=sys.stderr)
            mcp = EmbeddedMCP(_env_file=None, RETRIEVAL_MODE="hybrid", EMBED_MODEL="hash-512", EMBED_PROVIDER="offline", **common)
            store = OntologyStore(mcp, HashEmbeddings(), persistent_source=source)
        if args.intent_ontology and not store.current.intent_index:
            from fabric_mcp.ontology.intents import IntentIndex

            store.current.intent_index = IntentIndex(args.intent_ontology, store.client, store.embedder)
            print("Business intents enabled until the next ontology replacement.", file=sys.stderr)
        uvicorn.run(assemble(api, mcp, store), host="127.0.0.1", port=8080, access_log=False)


if __name__ == "__main__":
    main()
