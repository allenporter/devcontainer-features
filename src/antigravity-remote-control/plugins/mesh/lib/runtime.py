"""Self-contained async `agentapi` wrapper and incremental `transcript.jsonl` completion watcher."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import time
from typing import Any

UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
TASK_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{8,64}$")
MODEL_NAME_RE = re.compile(r"^[a-zA-Z0-9._:/-]{1,64}$")
DEFAULT_BRAIN_DIR = Path("/home/vscode/.gemini/antigravity/brain")

TERMINAL_ERROR_STATUSES = frozenset({"ERROR", "FAILED", "CANCELLED", "CANCELED"})
NON_BLOCKING_METADATA_TYPES = frozenset(
    {"CHECKPOINT", "TITLE_UPDATE", "SUMMARY_UPDATE", "METADATA", "SYSTEM_INFO"}
)


@dataclass(frozen=True)
class TurnOutcome:
    """Observed terminal outcome for a watched Antigravity conversation turn."""

    status: str  # "completed" | "failed"
    step_index: int
    content: str = ""
    error: str = ""


def sanitize_single_line(raw: str, *, max_len: int = 120) -> str:
    """Strip CR/LF and control chars from header/title fields to prevent envelope spoofing."""
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", str(raw or "")).strip()
    return cleaned[:max_len]


def validate_task_id(raw: str) -> str:
    """Validate task_id format (`^[a-zA-Z0-9_-]{8,64}$`)."""
    val = str(raw or "").strip()
    if not TASK_ID_RE.fullmatch(val):
        raise ValueError("Invalid task_id: must be 8-64 chars of [a-zA-Z0-9_-]")
    return val


def validate_model_name(raw: str, *, allowed_models: set[str] | None = None) -> str:
    """Validate optional model parameter against charset regex and optional receiver allowlist."""
    val = str(raw or "").strip()
    if not val:
        return ""
    if not MODEL_NAME_RE.fullmatch(val):
        raise ValueError(f"Invalid model identifier: {raw!r}")
    if allowed_models is not None and val not in allowed_models:
        raise ValueError(
            f"Model {val!r} is not in this container's MESH_ALLOWED_MODELS policy"
        )
    return val


_CONVERSATION_ENVELOPE_KEYS = (
    "response",
    "newConversation",
    "conversation",
    "result",
    "data",
)
_CONVERSATION_ID_KEYS = ("conversationId", "conversation_id", "cascadeId")
_NON_OUTPUT_KEYS = frozenset(
    {"request", "prompt", "input", "error", "metadata", "parent", "debug", "args", "params"}
)
_MAX_EXTRACT_NODES = 256
DEFAULT_ERROR_SETTLE_SECONDS = 10.0


def extract_conversation_id(stdout: str) -> str | None:
    """Extract a conversation UUID from `agentapi` JSON or plain-text stdout."""
    text = stdout.strip()
    if not text:
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        match = UUID_RE.search(text)
        return match.group(0) if match else None
    except RecursionError:
        return None

    # Iteratively collect candidate dicts, prioritizing known output envelope keys
    # and skipping non-output keys (e.g., request/prompt/metadata/debug) to avoid
    # matching unrelated UUIDs or hitting RecursionError on deeply nested JSON.
    stack: list[tuple[Any, bool]] = [(data, True)]
    envelope_candidates: list[dict[str, Any]] = []
    other_candidates: list[dict[str, Any]] = []
    seen_nodes = 0

    while stack and seen_nodes < _MAX_EXTRACT_NODES:
        obj, in_env = stack.pop()
        seen_nodes += 1
        if isinstance(obj, dict):
            if in_env:
                envelope_candidates.append(obj)
            else:
                other_candidates.append(obj)
            for k, v in obj.items():
                if (
                    k not in _CONVERSATION_ENVELOPE_KEYS
                    and k.lower() not in _NON_OUTPUT_KEYS
                    and isinstance(v, (dict, list))
                ):
                    stack.append((v, False))
            for env_key in reversed(_CONVERSATION_ENVELOPE_KEYS):
                if env_key in obj and isinstance(obj[env_key], (dict, list)):
                    stack.append((obj[env_key], True))
        elif isinstance(obj, list):
            for item in reversed(obj):
                if isinstance(item, (dict, list)):
                    stack.append((item, in_env))

    # Pass 1: explicit conversation ID keys (strict UUID validation)
    for obj in (*envelope_candidates, *other_candidates):
        for key in _CONVERSATION_ID_KEYS:
            val = obj.get(key)
            if isinstance(val, str):
                stripped = val.strip()
                if UUID_RE.fullmatch(stripped):
                    return stripped

    # Pass 2: UUID-shaped "id" field (prefer deeper nested envelope objects over root)
    for obj in reversed(envelope_candidates):
        raw_id = obj.get("id")
        if isinstance(raw_id, str):
            stripped = raw_id.strip()
            if UUID_RE.fullmatch(stripped):
                return stripped
    for obj in reversed(other_candidates):
        raw_id = obj.get("id")
        if isinstance(raw_id, str):
            stripped = raw_id.strip()
            if UUID_RE.fullmatch(stripped):
                return stripped

    # Valid JSON without a recognized conversation UUID must not fall back to regex
    # scanning arbitrary prompt/metadata strings.
    return None


class AgentApiRunner:
    """Invokes `agentapi new-conversation` and `agentapi send-message` safely."""

    def __init__(self, *, timeout_s: float = 30.0) -> None:
        self.timeout_s = timeout_s

    def _build_cmd(self, subargs: list[str]) -> list[str]:
        exe = os.environ.get("ANTIGRAVITY_AGENTAPI_EXE", "").strip()
        if exe:
            return [exe, "agentapi", *subargs]
        return ["agentapi", *subargs]

    async def _run(self, subargs: list[str]) -> tuple[int, str, str]:
        cmd = self._build_cmd(subargs)
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout_b, stderr_b = await asyncio.wait_for(
                proc.communicate(), timeout=self.timeout_s
            )
        except BaseException:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()
            raise

        return (
            proc.returncode or 0,
            stdout_b.decode("utf-8", errors="replace"),
            stderr_b.decode("utf-8", errors="replace"),
        )

    async def new_conversation(
        self, title: str, prompt: str, *, model: str = ""
    ) -> str:
        subargs = ["new-conversation"]
        clean_model = validate_model_name(model)
        if clean_model:
            subargs.append(f"--model={clean_model}")
        clean_title = sanitize_single_line(title, max_len=80)
        if clean_title:
            subargs.append(f"--title={clean_title}")
        subargs.extend(["--", prompt])
        code, out, err = await self._run(subargs)
        if code != 0:
            raise RuntimeError(
                f"agentapi new-conversation exited {code}: {err.strip() or out.strip()}"
            )
        conv_id = extract_conversation_id(out)
        if not conv_id:
            raise RuntimeError(
                f"Could not parse conversation ID from agentapi output: {out!r}"
            )
        return conv_id

    async def send_message(
        self, conversation_id: str, prompt: str, *, title: str = ""
    ) -> None:
        subargs = ["send-message"]
        clean_title = sanitize_single_line(title, max_len=80)
        if clean_title:
            subargs.append(f"--title={clean_title}")
        subargs.extend(["--", conversation_id, prompt])
        code, out, err = await self._run(subargs)
        if code != 0:
            raise RuntimeError(
                f"agentapi send-message exited {code}: {err.strip() or out.strip()}"
            )


def resolve_brain_dir(brain_dir: str | Path | None = None) -> Path:
    """Resolve the Antigravity `brain/` directory containing per-conversation transcripts."""
    if brain_dir is not None:
        return Path(brain_dir)
    app_data = os.environ.get("ANTIGRAVITY_APP_DATA_DIR", "").strip()
    if app_data:
        cand = Path(app_data) / "brain"
        if cand.is_dir():
            return cand
    return DEFAULT_BRAIN_DIR


def transcript_paths(
    conversation_id: str, *, brain_dir: str | Path | None = None
) -> tuple[Path, Path]:
    """Return `(compact_transcript, full_transcript)` paths for a conversation."""
    logs_dir = resolve_brain_dir(brain_dir) / conversation_id / ".system_generated" / "logs"
    return logs_dir / "transcript.jsonl", logs_dir / "transcript_full.jsonl"


def read_max_step_index(
    conversation_id: str, *, brain_dir: str | Path | None = None
) -> int:
    """Return the highest `step_index` currently recorded in `transcript.jsonl`, or `-1`."""
    compact, _ = transcript_paths(conversation_id, brain_dir=brain_dir)
    if not compact.is_file():
        return -1
    max_step = -1
    try:
        with compact.open("r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                idx = entry.get("step_index")
                if isinstance(idx, int) and idx > max_step:
                    max_step = idx
    except OSError:
        return -1
    return max_step


def _read_full_step_content(full_path: Path, step_index: int) -> str | None:
    """Read untruncated `content` for `step_index` from `transcript_full.jsonl`."""
    if not full_path.is_file():
        return None
    try:
        with full_path.open("r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if entry.get("step_index") == step_index:
                    content = entry.get("content")
                    if isinstance(content, str) and content.strip():
                        return content.strip()
    except OSError:
        return None
    return None


def _evaluate_entries(
    entries: list[dict[str, Any]],
    *,
    after_step_index: int,
    full_path: Path,
) -> TurnOutcome | None:
    """Inspect parsed transcript entries after `after_step_index` for terminal completion or failure."""
    recent = [
        e
        for e in entries
        if isinstance(e.get("step_index"), int) and int(e["step_index"]) > after_step_index
    ]
    if not recent:
        return None

    # Walk backwards skipping benign trailing metadata steps (e.g., CHECKPOINT/TITLE_UPDATE)
    for entry in reversed(recent):
        step_idx = int(entry["step_index"])
        step_type = str(entry.get("type") or "").upper()
        step_status = str(entry.get("status") or "").upper()

        if step_type in NON_BLOCKING_METADATA_TYPES:
            continue

        # Only fail on terminal system/planner errors; GENERIC/tool errors are recoverable by the model
        if step_type == "ERROR_MESSAGE":
            err_msg = str(entry.get("error") or entry.get("content") or step_type).strip()
            return TurnOutcome(
                status="failed",
                step_index=step_idx,
                error=f"Remote turn ended with ERROR_MESSAGE ({step_status or 'UNKNOWN'}): {err_msg[:300]}",
            )

        if step_type == "PLANNER_RESPONSE":
            if step_status in TERMINAL_ERROR_STATUSES:
                err_msg = str(entry.get("error") or entry.get("content") or step_status).strip()
                return TurnOutcome(
                    status="failed",
                    step_index=step_idx,
                    error=f"Remote turn ended with status {step_status}: {err_msg[:300]}",
                )
            if step_status == "DONE" and not entry.get("tool_calls"):
                content = str(entry.get("content") or "").strip()
                if not content:
                    return None
                truncated = entry.get("truncated_fields") or []
                if isinstance(truncated, list) and "content" in truncated:
                    full_content = _read_full_step_content(full_path, step_idx)
                    if full_content:
                        content = full_content
                return TurnOutcome(status="completed", step_index=step_idx, content=content)

        # Any other recent step (USER_INPUT, GENERIC tool output/error, in-progress step) means turn is still active
        return None

    return None


class IncrementalTranscriptReader:
    """Incrementally tails `transcript.jsonl` by byte offset instead of reparsing from byte 0."""

    def __init__(
        self,
        conversation_id: str,
        *,
        after_step_index: int = -1,
        brain_dir: str | Path | None = None,
    ) -> None:
        self.compact, self.full_path = transcript_paths(conversation_id, brain_dir=brain_dir)
        self.after_step_index = after_step_index
        self._offset = 0
        self._inode: int | None = None
        self._entries: list[dict[str, Any]] = []

    def poll(self) -> TurnOutcome | None:
        """Read only newly appended complete lines and evaluate turn outcome."""
        if not self.compact.is_file():
            return None
        try:
            st = self.compact.stat()
            if self._inode is not None and (st.st_ino != self._inode or st.st_size < self._offset):
                # File rotated or truncated; reset cleanly
                self._offset = 0
                self._entries.clear()
            self._inode = st.st_ino

            if st.st_size > self._offset:
                with self.compact.open("rb") as fh:
                    fh.seek(self._offset)
                    chunk = fh.read()
                last_nl = chunk.rfind(b"\n")
                if last_nl >= 0:
                    complete = chunk[: last_nl + 1]
                    self._offset += len(complete)
                    for raw_line in complete.decode("utf-8", errors="ignore").splitlines():
                        line = raw_line.strip()
                        if not line:
                            continue
                        try:
                            obj = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(obj, dict):
                            self._entries.append(obj)
                            # Keep bounded tail of entries to prevent unbounded memory growth
                            if len(self._entries) > 64:
                                self._entries = self._entries[-32:]
        except OSError:
            return None

        return _evaluate_entries(
            self._entries,
            after_step_index=self.after_step_index,
            full_path=self.full_path,
        )


def extract_final_response(
    conversation_id: str,
    *,
    after_step_index: int = -1,
    brain_dir: str | Path | None = None,
) -> tuple[int, str] | None:
    """One-shot helper returning `(step_index, content)` if a completed terminal reply exists."""
    reader = IncrementalTranscriptReader(
        conversation_id, after_step_index=after_step_index, brain_dir=brain_dir
    )
    outcome = reader.poll()
    if outcome is not None and outcome.status == "completed":
        return outcome.step_index, outcome.content
    return None


async def wait_for_transcript_completion(
    conversation_id: str,
    *,
    after_step_index: int = -1,
    timeout_s: float = 1800.0,
    poll_interval_s: float = 0.5,
    settle_s: float = 0.35,
    error_settle_s: float | None = None,
    brain_dir: str | Path | None = None,
    stop_event: asyncio.Event | None = None,
) -> TurnOutcome | None:
    """Watch `transcript.jsonl` incrementally off-loop until terminal outcome stabilizes or timeout."""
    reader = IncrementalTranscriptReader(
        conversation_id, after_step_index=after_step_index, brain_dir=brain_dir
    )
    deadline = time.monotonic() + timeout_s
    effective_settle_s = max(0.0, settle_s)
    effective_error_settle_s = max(
        0.0,
        error_settle_s
        if error_settle_s is not None
        else max(effective_settle_s, DEFAULT_ERROR_SETTLE_SECONDS),
    )
    seen_outcome: TurnOutcome | None = None
    seen_at: float = 0.0

    while time.monotonic() < deadline:
        if stop_event is not None and stop_event.is_set():
            return None
        outcome = await asyncio.to_thread(reader.poll)
        if outcome is not None:
            required_settle = (
                effective_error_settle_s
                if outcome.status == "failed"
                else effective_settle_s
            )
            if seen_outcome == outcome:
                if time.monotonic() - seen_at >= required_settle:
                    return outcome
            else:
                seen_outcome = outcome
                seen_at = time.monotonic()
        else:
            seen_outcome = None

        sleep_for = min(poll_interval_s, max(0.05, deadline - time.monotonic()))
        if stop_event is not None:
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=sleep_for)
                return None
            except asyncio.TimeoutError:
                pass
        else:
            await asyncio.sleep(sleep_for)

    if (
        (stop_event is None or not stop_event.is_set())
        and seen_outcome is not None
        and seen_outcome.status == "failed"
    ):
        return seen_outcome

    return None
