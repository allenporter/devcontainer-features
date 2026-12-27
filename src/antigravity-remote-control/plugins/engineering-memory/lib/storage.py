"""Atomic file helpers and state-path resolution for `engineering-memory`."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
from typing import Any

DEFAULT_MEMORY_DIR = Path("/workspaces/.persistent/engineering-memory")
DOMAIN_FILENAME = "DOMAIN.md"
SIM_FILENAME = "sim.json"
CURSOR_FILENAME = "sleep-cursor.json"

DEFAULT_DOMAIN_HEADER = (
    "# Engineering Domain Memory\n\n"
    "<!-- Bounded <= 4096 bytes. Use narrow [iff <condition>] rules and replace superseded clauses in place. -->\n"
)


def empty_sim_data() -> dict[str, Any]:
    """Return a fresh empty SIM v1 ledger."""
    return {
        "version": 1,
        "next_id": 1,
        "aliases": {},
        "problems": [],
    }


def empty_cursor_data() -> dict[str, Any]:
    """Return a fresh empty sleep-cursor structure."""
    return {
        "version": 1,
        "last_sleep_at": "",
        "transcripts": {},
        "prs": {"last_updated_at": ""},
    }


def utc_now_iso() -> str:
    """Return current UTC timestamp formatted as ISO-8601 Z."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def today_iso() -> str:
    """Return current UTC date formatted as YYYY-MM-DD."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def resolve_memory_dir(memory_dir: str | Path | None = None) -> Path:
    """Resolve the persistent engineering-memory state directory."""
    if memory_dir is not None and str(memory_dir).strip():
        return Path(memory_dir)
    env_dir = os.environ.get("AGY_MEMORY_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    return DEFAULT_MEMORY_DIR


def atomic_write_text(path: Path, content: str, *, mode: int = 0o644) -> None:
    """Atomically write UTF-8 text to `path` via temp file + fsync + replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        os.chmod(tmp_name, mode)
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, str(path))
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def atomic_write_json(path: Path, data: Any, *, mode: int = 0o644) -> None:
    """Atomically serialize `data` as pretty JSON to `path`."""
    atomic_write_text(path, json.dumps(data, indent=2) + "\n", mode=mode)


def init_memory_dir(memory_dir: str | Path | None = None) -> dict[str, Any]:
    """Idempotently initialize `DOMAIN.md` and `sim.json` without clobbering existing files."""
    root = resolve_memory_dir(memory_dir)
    root.mkdir(parents=True, exist_ok=True)

    domain_path = root / DOMAIN_FILENAME
    sim_path = root / SIM_FILENAME

    created: list[str] = []
    if not domain_path.exists():
        atomic_write_text(domain_path, DEFAULT_DOMAIN_HEADER)
        created.append(DOMAIN_FILENAME)
    if not sim_path.exists():
        atomic_write_json(sim_path, empty_sim_data())
        created.append(SIM_FILENAME)

    return {
        "memory_dir": str(root),
        "created": created,
        "domain_path": str(domain_path),
        "sim_path": str(sim_path),
    }
