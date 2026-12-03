"""Alembic environment for the context store (plan.md §9.3).

The connection comes, in order of preference, from:
1. ``config.attributes["connection"]`` (tests and ``nl2sql_api.db.migrate.upgrade`` pass an open connection);
2. ``-x url=<sqlalchemy-url>`` on the command line;
3. ``Settings`` (``APP_ENV=local`` -> ``CONTEXT_DB_PATH``; ``azure`` -> Azure SQL Database with Entra ID).

``render_as_batch=True`` so ALTERs work on SQLite. Offline mode (``--sql``) needs ``-x url=`` to pick the
dialect, e.g. ``-x url=mssql+pyodbc://`` to review the T-SQL a migration will run.
"""
from __future__ import annotations

from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.engine import Connection

from nl2sql_api.db.session_models import Base

config = context.config
target_metadata = Base.metadata


def _configure(connection: Connection | None = None, url: str | None = None) -> None:
    context.configure(
        connection=connection,
        url=url,
        target_metadata=target_metadata,
        render_as_batch=True,
        compare_type=True,
        literal_binds=connection is None,
    )


def run_offline() -> None:
    url = context.get_x_argument(as_dictionary=True).get("url")
    if not url:
        raise SystemExit("offline mode needs -x url=<sqlalchemy-url> to choose the SQL dialect")
    _configure(url=url)
    with context.begin_transaction():
        context.run_migrations()


def _run(connection: Connection) -> None:
    _configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()


def run_online() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:
        _run(connection)
        return
    url = context.get_x_argument(as_dictionary=True).get("url")
    if url:
        engine = create_engine(url)
    else:
        from nl2sql_api.config import get_settings
        from nl2sql_api.db.context_engine import get_context_engine

        engine = get_context_engine(get_settings())
    with engine.connect() as conn:
        _run(conn)


if context.is_offline_mode():
    run_offline()
else:
    run_online()
