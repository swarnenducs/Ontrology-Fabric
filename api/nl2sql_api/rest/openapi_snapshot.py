"""The committed OpenAPI snapshot (API-10): ``api/openapi.json``.

    python -m nl2sql_api.rest.openapi_snapshot          # rewrite the snapshot after an intended API change
    python -m nl2sql_api.rest.openapi_snapshot --check  # exit 1 when the app and the snapshot differ

The snapshot is generated from a local-mode app (it includes ``/auth/dev-token``) with stand-in services;
no database, model or MCP server is touched.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from nl2sql_api.config import PROJECT_ROOT, Settings

SNAPSHOT = PROJECT_ROOT / "openapi.json"


def current_spec() -> dict[str, Any]:
    from nl2sql_api.rest.app import create_app

    settings = Settings(_env_file=None, APP_ENV="local", JWT_DEV_SECRET="x" * 32)
    app = create_app(settings, services=object(), start_background=False)  # type: ignore[arg-type]
    return app.openapi()


def render(spec: dict[str, Any]) -> str:
    return json.dumps(spec, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    text = render(current_spec())
    if args.check:
        same = SNAPSHOT.is_file() and SNAPSHOT.read_text("utf-8") == text
        print("openapi.json is current" if same else "openapi.json is out of date")
        return 0 if same else 1
    SNAPSHOT.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {SNAPSHOT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
