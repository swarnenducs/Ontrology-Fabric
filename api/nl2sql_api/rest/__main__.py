"""Run the API: ``python -m nl2sql_api.rest [--host 127.0.0.1] [--port 8000]``.

The context store must already be migrated (``alembic upgrade head``); the app refuses an old schema at
``/ready``. Locally it binds to loopback by default.
"""
from __future__ import annotations

import argparse


def main() -> None:  # pragma: no cover - starts a network server
    import uvicorn

    from nl2sql_api.config import get_settings
    from nl2sql_api.rest.app import create_app

    parser = argparse.ArgumentParser(description="Fabric Gold NL-to-SQL API")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    # uvicorn's access log prints query strings (a key or token put there by mistake would be logged); the
    # app's own request log records the path only (KEY-09).
    uvicorn.run(create_app(get_settings()), host=args.host, port=args.port, proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
