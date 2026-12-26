"""SQLite WAL state store for `agy-mesh` outbound and inbound peer tasks."""

from __future__ import annotations

from contextlib import contextmanager
import functools
import json
import os
from pathlib import Path
import random
import sqlite3
import time
from typing import Any, Callable, Iterator, TypeVar

DEFAULT_MESH_DB_PATH = "/workspaces/.persistent/mesh.db"

F = TypeVar("F", bound=Callable[..., Any])


def with_sqlite_retry(
    max_retries: int = 5,
    base_delay: float = 0.05,
    max_delay: float = 1.0,
) -> Callable[[F], F]:
    """Retry SQLite operations on transient `busy` / `locked` errors with jitter."""

    def decorator(func: F) -> F:
        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            delay = base_delay
            for attempt in range(max_retries):
                try:
                    return func(*args, **kwargs)
                except sqlite3.OperationalError as exc:
                    msg = str(exc).lower()
                    if ("locked" in msg or "busy" in msg) and attempt < max_retries - 1:
                        time.sleep(min(delay * random.uniform(0.5, 1.5), max_delay))
                        delay *= 2.0
                        continue
                    raise
            raise RuntimeError("Unreachable SQLite retry loop exit")

        return wrapper  # type: ignore[return-value]

    return decorator


@contextmanager
def connect_sqlite(db_path: str | Path, *, write: bool = False) -> Iterator[sqlite3.Connection]:
    """Open a process-safe SQLite WAL connection."""
    conn = sqlite3.connect(
        str(db_path),
        timeout=30.0,
        isolation_level=None if write else "DEFERRED",
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=30000;")
    try:
        if write:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                yield conn
                if conn.in_transaction:
                    conn.execute("COMMIT;")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK;")
                raise
        else:
            yield conn
    finally:
        conn.close()


def resolve_mesh_db_path(db_path: str | Path | None = None) -> Path:
    """Resolve `mesh.db` path from explicit arg, `MESH_DB_PATH`, or persistent default."""
    if db_path is not None:
        return Path(db_path)
    env_path = os.environ.get("MESH_DB_PATH", "").strip()
    if env_path:
        return Path(env_path)
    return Path(DEFAULT_MESH_DB_PATH)


class MeshStore:
    """SQLite WAL task registry for outbound delegations and inbound peer requests."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = resolve_mesh_db_path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @with_sqlite_retry()
    def _init_schema(self) -> None:
        with connect_sqlite(self.db_path, write=True) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS mesh_tasks (
                    task_id TEXT PRIMARY KEY,
                    direction TEXT NOT NULL,           -- 'outbound' | 'inbound'
                    peer_name TEXT NOT NULL,
                    peer_url TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL DEFAULT '',
                    prompt TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'running', -- 'running' | 'completed' | 'failed'
                    turn_count INTEGER NOT NULL DEFAULT 1,
                    hop_count INTEGER NOT NULL DEFAULT 0,
                    max_hops INTEGER NOT NULL DEFAULT 3,
                    local_conversation_id TEXT NOT NULL DEFAULT '',
                    remote_conversation_id TEXT NOT NULL DEFAULT '',
                    caller_conversation_id TEXT NOT NULL DEFAULT '',
                    callback_url TEXT NOT NULL DEFAULT '',
                    cc_discord_channel TEXT NOT NULL DEFAULT '',
                    reply_text TEXT NOT NULL DEFAULT '',
                    artifacts_json TEXT NOT NULL DEFAULT '[]',
                    error_text TEXT NOT NULL DEFAULT '',
                    wakeup_error TEXT NOT NULL DEFAULT '',
                    callback_sent INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    completed_at REAL
                );

                CREATE INDEX IF NOT EXISTS idx_mesh_tasks_updated
                    ON mesh_tasks(updated_at DESC);
                CREATE INDEX IF NOT EXISTS idx_mesh_tasks_dir_status
                    ON mesh_tasks(direction, status);
                CREATE INDEX IF NOT EXISTS idx_mesh_tasks_dir_peer
                    ON mesh_tasks(direction, peer_name);
                """
            )
            # Safe additive migration for existing DBs created before `wakeup_error` existed
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(mesh_tasks)").fetchall()}
            if "wakeup_error" not in cols:
                conn.execute(
                    "ALTER TABLE mesh_tasks ADD COLUMN wakeup_error TEXT NOT NULL DEFAULT ''"
                )

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        try:
            d["artifacts"] = json.loads(d.pop("artifacts_json", "[]") or "[]")
        except json.JSONDecodeError:
            d["artifacts"] = []
        d["callback_sent"] = bool(d.get("callback_sent", 0))
        return d

    @with_sqlite_retry()
    def upsert_task(
        self,
        *,
        task_id: str,
        direction: str,
        peer_name: str,
        peer_url: str = "",
        title: str = "",
        prompt: str = "",
        status: str = "running",
        turn_count: int = 1,
        hop_count: int = 0,
        max_hops: int = 3,
        local_conversation_id: str = "",
        remote_conversation_id: str = "",
        caller_conversation_id: str = "",
        callback_url: str = "",
        cc_discord_channel: str = "",
    ) -> dict[str, Any]:
        """Insert or update a task row without ever downgrading a terminal status to `running`."""
        now = time.time()
        with connect_sqlite(self.db_path, write=True) as conn:
            conn.execute(
                """
                INSERT INTO mesh_tasks (
                    task_id, direction, peer_name, peer_url, title, prompt, status,
                    turn_count, hop_count, max_hops,
                    local_conversation_id, remote_conversation_id, caller_conversation_id,
                    callback_url, cc_discord_channel, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    peer_url = CASE WHEN excluded.peer_url != '' THEN excluded.peer_url ELSE mesh_tasks.peer_url END,
                    title = CASE WHEN excluded.title != '' THEN excluded.title ELSE mesh_tasks.title END,
                    prompt = CASE WHEN excluded.prompt != '' THEN excluded.prompt ELSE mesh_tasks.prompt END,
                    status = CASE
                        WHEN mesh_tasks.status IN ('completed', 'failed') AND excluded.status = 'running'
                        THEN mesh_tasks.status
                        ELSE excluded.status
                    END,
                    turn_count = MAX(mesh_tasks.turn_count, excluded.turn_count),
                    local_conversation_id = CASE WHEN excluded.local_conversation_id != '' THEN excluded.local_conversation_id ELSE mesh_tasks.local_conversation_id END,
                    remote_conversation_id = CASE WHEN excluded.remote_conversation_id != '' THEN excluded.remote_conversation_id ELSE mesh_tasks.remote_conversation_id END,
                    caller_conversation_id = CASE WHEN excluded.caller_conversation_id != '' THEN excluded.caller_conversation_id ELSE mesh_tasks.caller_conversation_id END,
                    callback_url = CASE WHEN excluded.callback_url != '' THEN excluded.callback_url ELSE mesh_tasks.callback_url END,
                    cc_discord_channel = CASE WHEN excluded.cc_discord_channel != '' THEN excluded.cc_discord_channel ELSE mesh_tasks.cc_discord_channel END,
                    updated_at = excluded.updated_at
                """,
                (
                    task_id,
                    direction,
                    peer_name,
                    peer_url,
                    title,
                    prompt,
                    status,
                    turn_count,
                    hop_count,
                    max_hops,
                    local_conversation_id,
                    remote_conversation_id,
                    caller_conversation_id,
                    callback_url,
                    cc_discord_channel,
                    now,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM mesh_tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
            assert row is not None
            return self._row_to_dict(row)

    @with_sqlite_retry()
    def set_remote_conversation_id(self, task_id: str, remote_conversation_id: str) -> None:
        """Record `remote_conversation_id` on an outbound task without mutating `status`."""
        if not remote_conversation_id:
            return
        with connect_sqlite(self.db_path, write=True) as conn:
            conn.execute(
                """
                UPDATE mesh_tasks
                SET remote_conversation_id = ?, updated_at = ?
                WHERE task_id = ?
                """,
                (remote_conversation_id, time.time(), task_id),
            )

    @with_sqlite_retry()
    def record_followup(
        self,
        task_id: str,
        *,
        prompt: str,
        status: str = "running",
    ) -> dict[str, Any]:
        """Increment turn count and reset completion state for a multi-turn follow-up."""
        now = time.time()
        with connect_sqlite(self.db_path, write=True) as conn:
            row = conn.execute(
                "SELECT turn_count FROM mesh_tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown task_id: {task_id}")
            next_turn = int(row["turn_count"]) + 1
            conn.execute(
                """
                UPDATE mesh_tasks
                SET prompt = ?,
                    status = ?,
                    turn_count = ?,
                    reply_text = '',
                    error_text = '',
                    wakeup_error = '',
                    callback_sent = 0,
                    completed_at = NULL,
                    updated_at = ?
                WHERE task_id = ?
                """,
                (prompt, status, next_turn, now, task_id),
            )
            updated = conn.execute(
                "SELECT * FROM mesh_tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
            assert updated is not None
            return self._row_to_dict(updated)

    @with_sqlite_retry()
    def complete_task(
        self,
        task_id: str,
        *,
        status: str = "completed",
        reply_text: str = "",
        artifacts: list[Any] | None = None,
        error_text: str = "",
        remote_conversation_id: str = "",
        callback_sent: bool | None = None,
        expected_turn: int | None = None,
    ) -> dict[str, Any] | None:
        now = time.time()
        artifacts_json = json.dumps(artifacts if artifacts is not None else [])
        with connect_sqlite(self.db_path, write=True) as conn:
            row = conn.execute(
                "SELECT * FROM mesh_tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
            if row is None:
                return None
            if expected_turn is not None and int(row["turn_count"]) != expected_turn:
                return None
            cb_val = (
                int(callback_sent)
                if callback_sent is not None
                else int(row["callback_sent"])
            )
            conn.execute(
                """
                UPDATE mesh_tasks
                SET status = ?,
                    reply_text = CASE WHEN ? != '' THEN ? ELSE reply_text END,
                    artifacts_json = ?,
                    error_text = ?,
                    remote_conversation_id = CASE WHEN ? != '' THEN ? ELSE remote_conversation_id END,
                    callback_sent = ?,
                    completed_at = COALESCE(completed_at, ?),
                    updated_at = ?
                WHERE task_id = ?
                """,
                (
                    status,
                    reply_text,
                    reply_text,
                    artifacts_json,
                    error_text,
                    remote_conversation_id,
                    remote_conversation_id,
                    cb_val,
                    now,
                    now,
                    task_id,
                ),
            )
            updated = conn.execute(
                "SELECT * FROM mesh_tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
            assert updated is not None
            return self._row_to_dict(updated)

    @with_sqlite_retry()
    def record_wakeup_error(self, task_id: str, error_text: str) -> None:
        with connect_sqlite(self.db_path, write=True) as conn:
            conn.execute(
                "UPDATE mesh_tasks SET wakeup_error = ?, updated_at = ? WHERE task_id = ?",
                (error_text, time.time(), task_id),
            )

    @with_sqlite_retry()
    def mark_callback_sent(self, task_id: str) -> None:
        with connect_sqlite(self.db_path, write=True) as conn:
            conn.execute(
                "UPDATE mesh_tasks SET callback_sent = 1, updated_at = ? WHERE task_id = ?",
                (time.time(), task_id),
            )

    @with_sqlite_retry()
    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with connect_sqlite(self.db_path, write=False) as conn:
            row = conn.execute(
                "SELECT * FROM mesh_tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
            return self._row_to_dict(row) if row is not None else None

    @with_sqlite_retry()
    def find_inbound_by_conversation(self, conversation_id: str) -> dict[str, Any] | None:
        """Return the most recent inbound task bound to `local_conversation_id`, if any."""
        cid = str(conversation_id or "").strip()
        if not cid:
            return None
        with connect_sqlite(self.db_path, write=False) as conn:
            row = conn.execute(
                """
                SELECT * FROM mesh_tasks
                WHERE direction = 'inbound' AND local_conversation_id = ?
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (cid,),
            ).fetchone()
            return self._row_to_dict(row) if row is not None else None

    @with_sqlite_retry()
    def list_tasks(
        self,
        *,
        direction: str | None = None,
        status: str | None = None,
        peer_name: str | None = None,
        limit: int = 25,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if direction:
            clauses.append("direction = ?")
            params.append(direction)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if peer_name:
            clauses.append("peer_name = ?")
            params.append(peer_name)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(int(limit), 200)))
        with connect_sqlite(self.db_path, write=False) as conn:
            rows = conn.execute(
                f"SELECT * FROM mesh_tasks {where} ORDER BY updated_at DESC LIMIT ?",
                params,
            ).fetchall()
            return [self._row_to_dict(r) for r in rows]

    @with_sqlite_retry()
    def list_undelivered_callbacks(self, *, limit: int = 50) -> list[dict[str, Any]]:
        """List completed/failed inbound tasks whose callback was not yet delivered."""
        with connect_sqlite(self.db_path, write=False) as conn:
            rows = conn.execute(
                """
                SELECT * FROM mesh_tasks
                WHERE direction = 'inbound'
                  AND status IN ('completed', 'failed')
                  AND callback_sent = 0
                ORDER BY updated_at ASC
                LIMIT ?
                """,
                (max(1, min(int(limit), 200)),),
            ).fetchall()
            return [self._row_to_dict(r) for r in rows]

    @with_sqlite_retry()
    def count_tasks(
        self,
        *,
        direction: str | None = None,
        status: str | None = None,
        peer_name: str | None = None,
    ) -> int:
        clauses: list[str] = []
        params: list[Any] = []
        if direction:
            clauses.append("direction = ?")
            params.append(direction)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if peer_name:
            clauses.append("peer_name = ?")
            params.append(peer_name)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with connect_sqlite(self.db_path, write=False) as conn:
            row = conn.execute(
                f"SELECT COUNT(*) AS n FROM mesh_tasks {where}", params
            ).fetchone()
            return int(row["n"]) if row is not None else 0
