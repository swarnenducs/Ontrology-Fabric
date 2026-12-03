"""LangGraph checkpointers (plan.md §9.2).

``get_checkpointer(settings)``:
  local : ``SqliteSaver`` (langgraph-checkpoint-sqlite) on ``CHECKPOINT_DB_PATH``. It creates and owns its
          own tables, so it lives in a separate file from the Alembic-managed context store (CM-07).
  azure : ``MSSQLCheckpointSaver`` on the context-store engine (Azure SQL Database). LangGraph ships no SQL
          Server saver, so this one is written here, modelled on ``SqliteSaver``.

``MSSQLCheckpointSaver`` is written with SQLAlchemy Core and portable statements only (an upsert is a
delete + insert in one transaction; "insert or ignore" is insert-if-absent), so the same class also runs on
SQLite. The contract suite (CM-05) runs it against SQLite in every PR; against SQL Server it runs only
with ``APP_ENV=azure`` resources (marker ``env_azure``). Its tables are created by Alembic, never at runtime.

Behaviour copied from ``SqliteSaver`` so both backends answer identically:
* string channel versions ``"<032d counter>.<random>"`` (``get_next_version``);
* metadata = ``json.dumps(get_checkpoint_metadata(config, metadata))``; list filters compare JSON values
  key by key (dotted keys reach nested values), ``None`` matches a missing key;
* writes to the special channels (``__error__``, ``__interrupt__``…) replace; other writes are kept only
  the first time (``INSERT OR IGNORE`` semantics); pending writes are returned in ``writes_sort_key`` order.
"""
from __future__ import annotations

import asyncio
import json
import random
import re
import sqlite3
import threading
from collections.abc import AsyncIterator, Iterator, Sequence
from typing import TYPE_CHECKING, Any, cast

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    WRITES_IDX_MAP,
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    SerializerProtocol,
    get_checkpoint_id,
    get_checkpoint_metadata,
    writes_sort_key,
)
from sqlalchemy import and_, delete, insert, select, true
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError

from nl2sql_api.db.context_engine import get_context_engine, with_retry
from nl2sql_api.db.session_models import LgCheckpoint, LgCheckpointWrite, utcnow

if TYPE_CHECKING:
    from nl2sql_api.config import Settings

CP = LgCheckpoint.__table__
WR = LgCheckpointWrite.__table__
_FILTER_KEY = re.compile(r"^[a-zA-Z0-9_.-]+$")  # same rule as SqliteSaver
_MISSING = object()


def _next_version(current: str | int | None) -> str:
    if current is None:
        v = 0
    elif isinstance(current, int):
        v = current
    else:
        v = int(current.split(".")[0])
    return f"{v + 1:032}.{random.random():016}"


def _meta_value(meta: dict[str, Any], dotted: str) -> Any:
    cur: Any = meta
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return _MISSING
        cur = cur[part]
    return cur


def metadata_matches(meta: dict[str, Any], filt: dict[str, Any] | None) -> bool:
    """``SqliteSaver`` filter semantics (``json_extract(metadata, '$.key') = value``) evaluated in Python."""
    for key, want in (filt or {}).items():
        if not _FILTER_KEY.match(key):
            raise ValueError(f"Invalid filter key: '{key}'. Filter keys must contain only alphanumeric characters, "
                             "underscores, dots, and hyphens.")
        got = _meta_value(meta, key)
        if want is None:
            if got is not _MISSING and got is not None:
                return False
        elif got is _MISSING or got is None:
            return False
        elif isinstance(want, (dict, list)):
            if json.dumps(got, separators=(",", ":")) != json.dumps(want, separators=(",", ":")):
                return False
        elif isinstance(want, (str, int, float, bool)):
            if isinstance(got, (dict, list)) or got != want or isinstance(got, str) != isinstance(want, str):
                return False
        elif str(got) != str(want):
            return False
    return True


class MSSQLCheckpointSaver(BaseCheckpointSaver[str]):
    """Checkpoint saver for Azure SQL Database (tables ``lg_checkpoints`` / ``lg_checkpoint_writes``)."""

    def __init__(self, engine: Engine, *, serde: SerializerProtocol | None = None, retry_attempts: int = 3) -> None:
        super().__init__(serde=serde)
        self.engine = engine
        self.retry_attempts = retry_attempts

    # ------------------------------------------------------------------ helpers

    def _tx(self, fn):
        def run():
            with self.engine.begin() as conn:
                return fn(conn)

        return with_retry(run, attempts=self.retry_attempts)

    def _pending_writes(self, conn: Connection, thread_id: str, ns: str, checkpoint_id: str):
        rows = conn.execute(
            select(WR.c.task_id, WR.c.channel, WR.c.type, WR.c.value, WR.c.task_path, WR.c.idx).where(
                WR.c.thread_id == thread_id, WR.c.checkpoint_ns == ns, WR.c.checkpoint_id == checkpoint_id)
        ).all()
        rows = sorted(rows, key=lambda r: writes_sort_key(r.task_path, r.task_id, r.idx))
        return [(r.task_id, r.channel, self.serde.loads_typed((r.type, r.value))) for r in rows]

    def _tuple(self, conn: Connection, row) -> CheckpointTuple:
        cfg = {"configurable": {"thread_id": row.thread_id, "checkpoint_ns": row.checkpoint_ns,
                                "checkpoint_id": row.checkpoint_id}}
        parent = ({"configurable": {"thread_id": row.thread_id, "checkpoint_ns": row.checkpoint_ns,
                                    "checkpoint_id": row.parent_checkpoint_id}}
                  if row.parent_checkpoint_id else None)
        return CheckpointTuple(
            cast(RunnableConfig, cfg),
            self.serde.loads_typed((row.type, bytes(row.checkpoint))),
            cast(CheckpointMetadata, json.loads(row.metadata) if row.metadata else {}),
            cast(RunnableConfig | None, parent),
            self._pending_writes(conn, row.thread_id, row.checkpoint_ns, row.checkpoint_id),
        )

    _COLS = (CP.c.thread_id, CP.c.checkpoint_ns, CP.c.checkpoint_id, CP.c.parent_checkpoint_id, CP.c.type,
             CP.c.checkpoint, CP.c.metadata)

    # ------------------------------------------------------------------ BaseCheckpointSaver API

    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        thread_id = str(config["configurable"]["thread_id"])
        ns = config["configurable"].get("checkpoint_ns", "")
        cid = get_checkpoint_id(config)

        def run(conn: Connection):
            q = select(*self._COLS).where(CP.c.thread_id == thread_id, CP.c.checkpoint_ns == ns)
            q = q.where(CP.c.checkpoint_id == cid) if cid else q.order_by(CP.c.checkpoint_id.desc()).limit(1)
            row = conn.execute(q).first()
            return self._tuple(conn, row) if row else None

        return self._tx(run)

    def list(self, config: RunnableConfig | None, *, filter: dict[str, Any] | None = None,
             before: RunnableConfig | None = None, limit: int | None = None) -> Iterator[CheckpointTuple]:
        metadata_matches({}, {k: None for k in (filter or {})})  # validate keys up front, like SqliteSaver
        conds = []
        if config is not None:
            conds.append(CP.c.thread_id == str(config["configurable"]["thread_id"]))
            if (ns := config["configurable"].get("checkpoint_ns")) is not None:
                conds.append(CP.c.checkpoint_ns == ns)
            if cid := get_checkpoint_id(config):
                conds.append(CP.c.checkpoint_id == cid)
        if before is not None:
            conds.append(CP.c.checkpoint_id < get_checkpoint_id(before))
        q = select(*self._COLS).where(and_(true(), *conds)).order_by(CP.c.checkpoint_id.desc())
        if limit is not None and not filter:
            q = q.limit(limit)

        def run(conn: Connection):
            out = []
            for row in conn.execute(q):
                meta = json.loads(row.metadata) if row.metadata else {}
                if filter and not metadata_matches(meta, filter):
                    continue
                out.append(self._tuple(conn, row))
                if limit is not None and len(out) >= limit:
                    break
            return out

        yield from self._tx(run)

    def put(self, config: RunnableConfig, checkpoint: Checkpoint, metadata: CheckpointMetadata,
            new_versions: ChannelVersions) -> RunnableConfig:
        thread_id = str(config["configurable"]["thread_id"])
        ns = config["configurable"]["checkpoint_ns"]
        type_, blob = self.serde.dumps_typed(checkpoint)
        meta = json.dumps(get_checkpoint_metadata(config, metadata), ensure_ascii=False)
        key = (CP.c.thread_id == thread_id, CP.c.checkpoint_ns == ns, CP.c.checkpoint_id == checkpoint["id"])

        def run(conn: Connection):
            conn.execute(delete(CP).where(*key))
            conn.execute(insert(CP).values(thread_id=thread_id, checkpoint_ns=ns, checkpoint_id=checkpoint["id"],
                                           parent_checkpoint_id=config["configurable"].get("checkpoint_id"),
                                           type=type_, checkpoint=blob, metadata=meta, created_at=utcnow()))

        self._tx(run)
        return {"configurable": {"thread_id": thread_id, "checkpoint_ns": ns, "checkpoint_id": checkpoint["id"]}}

    def put_writes(self, config: RunnableConfig, writes: Sequence[tuple[str, Any]], task_id: str,
                   task_path: str = "") -> None:
        thread_id = str(config["configurable"]["thread_id"])
        ns = str(config["configurable"]["checkpoint_ns"])
        cid = str(config["configurable"]["checkpoint_id"])
        replace = all(w[0] in WRITES_IDX_MAP for w in writes)
        rows = []
        for idx, (channel, value) in enumerate(writes):
            type_, blob = self.serde.dumps_typed(value)
            rows.append({"thread_id": thread_id, "checkpoint_ns": ns, "checkpoint_id": cid, "task_id": task_id,
                         "task_path": task_path, "idx": WRITES_IDX_MAP.get(channel, idx), "channel": channel,
                         "type": type_, "value": blob})
        if not rows:
            return

        def run(conn: Connection):
            for r in rows:
                key = (WR.c.thread_id == thread_id, WR.c.checkpoint_ns == ns, WR.c.checkpoint_id == cid,
                       WR.c.task_id == task_id, WR.c.idx == r["idx"])
                if replace:
                    conn.execute(delete(WR).where(*key))
                elif conn.execute(select(WR.c.idx).where(*key)).first() is not None:
                    continue  # INSERT OR IGNORE
                try:
                    with conn.begin_nested():
                        conn.execute(insert(WR).values(**r))
                except IntegrityError:
                    if replace:
                        raise
                    # a concurrent writer inserted the same key first: ignoring matches INSERT OR IGNORE

        self._tx(run)

    def delete_thread(self, thread_id: str) -> None:
        def run(conn: Connection):
            conn.execute(delete(CP).where(CP.c.thread_id == str(thread_id)))
            conn.execute(delete(WR).where(WR.c.thread_id == str(thread_id)))

        self._tx(run)

    def get_next_version(self, current: str | None, channel: None) -> str:  # noqa: ARG002
        return _next_version(current)

    # ------------------------------------------------------------------ async (run the sync code in a thread)

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        return await asyncio.to_thread(self.get_tuple, config)

    async def alist(self, config: RunnableConfig | None, *, filter: dict[str, Any] | None = None,
                    before: RunnableConfig | None = None, limit: int | None = None) -> AsyncIterator[CheckpointTuple]:
        items = await asyncio.to_thread(lambda: list(self.list(config, filter=filter, before=before, limit=limit)))
        for item in items:
            yield item

    async def aput(self, config: RunnableConfig, checkpoint: Checkpoint, metadata: CheckpointMetadata,
                   new_versions: ChannelVersions) -> RunnableConfig:
        return await asyncio.to_thread(self.put, config, checkpoint, metadata, new_versions)

    async def aput_writes(self, config: RunnableConfig, writes: Sequence[tuple[str, Any]], task_id: str,
                          task_path: str = "") -> None:
        await asyncio.to_thread(self.put_writes, config, writes, task_id, task_path)

    async def adelete_thread(self, thread_id: str) -> None:
        await asyncio.to_thread(self.delete_thread, thread_id)


# --------------------------------------------------------------------------- size guard (CM-06)

MAX_CHECKPOINT_BYTES = 1_000_000  # validation_plan CM-06: checkpoints hold references, never result rows


def max_checkpoint_bytes(saver: BaseCheckpointSaver, thread_id: str) -> int:
    """Largest serialized checkpoint of a thread, measured with the saver's own serializer (any backend)."""
    sizes = [len(saver.serde.dumps_typed(t.checkpoint)[1]) for t in saver.list({"configurable": {"thread_id": thread_id}})]
    return max(sizes, default=0)


# --------------------------------------------------------------------------- factory

_savers: dict[tuple[str, str], BaseCheckpointSaver] = {}
_lock = threading.Lock()


def local_sqlite_saver(path) -> BaseCheckpointSaver:
    from langgraph.checkpoint.sqlite import SqliteSaver

    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)  # SqliteSaver serialises access with its lock
    saver = SqliteSaver(conn)
    saver.setup()
    return saver


def get_checkpointer(settings: Settings) -> BaseCheckpointSaver:
    """The process-wide checkpointer for ``settings``. ``thread_id`` is always the session id."""
    if settings.is_local:
        key = ("sqlite", str(settings.resolve(settings.CHECKPOINT_DB_PATH)))
    else:
        key = ("mssql", f"{settings.CONTEXT_SQL_SERVER}/{settings.CONTEXT_SQL_DATABASE}")
    with _lock:
        if key not in _savers:
            _savers[key] = (local_sqlite_saver(settings.resolve(settings.CHECKPOINT_DB_PATH)) if key[0] == "sqlite"
                            else MSSQLCheckpointSaver(get_context_engine(settings)))
        return _savers[key]


def close_checkpointers() -> None:
    with _lock:
        for saver in _savers.values():
            conn = getattr(saver, "conn", None)
            if conn is not None:
                conn.close()
        _savers.clear()
