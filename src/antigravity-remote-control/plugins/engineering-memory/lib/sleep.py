"""Evidence-gated Builder Sleep-Time cursor, friction mining, and secret redaction."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shlex
import subprocess
from typing import Any

from .domain import domain_show
from .sim import load_sim
from .storage import (
    CURSOR_FILENAME,
    atomic_write_json,
    empty_cursor_data,
    resolve_memory_dir,
    utc_now_iso,
)

DEFAULT_BRAIN_DIR = Path("/home/vscode/.gemini/antigravity/brain")
MAX_BRIEF_BYTES = 11800  # Strictly < 12 KB (12288 bytes)

_AUTOMATED_SOURCES = frozenset({"AUTOMATED", "CRON", "SCHEDULE"})
_AUTOMATED_MARKERS = (
    "[Builder Sleep-Time]",
    "[Automated Sleep-Time]",
    "<!-- agy-sleep-time -->",
)

_SEARCH_LIST_TOOLS = frozenset(
    {
        "grep_search",
        "find_by_name",
        "list_dir",
        "view_file_outline",
        "view_code_item",
    }
)
_SEARCH_LIST_CMDS = frozenset(
    {"ls", "find", "grep", "rg", "fd", "tree", "locate", "which", "whereis"}
)
_SEARCH_LIST_GIT_SUBCMDS = frozenset({"status", "log", "branch", "diff", "show"})

_CORRECTION_RE = re.compile(
    r"(?i)\b("
    r"no[,\s]|wrong|instead|don't|do not|never\s|always\s|actually|"
    r"stop\s|remember to|you forgot|why did you|not what i|please use|should have"
    r")"
)

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
        "[REDACTED_PRIVATE_KEY]",
    ),
    (re.compile(r"(?i)\b(Bearer|Basic|Token)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 [REDACTED]"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{12,}\b"), "[REDACTED_GH_TOKEN]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "[REDACTED_GH_PAT]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"), "[REDACTED_GOOGLE_KEY]"),
    (re.compile(r"\bya29\.[0-9A-Za-z_.-]{16,}\b"), "[REDACTED_OAUTH_TOKEN]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b"), "[REDACTED_SLACK_TOKEN]"),
    (
        re.compile(
            r"(?i)\b([A-Z0-9_]*(?:TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|PRIVATE_KEY|AUTH_HEADER|COOKIE|CREDENTIALS?)[A-Z0-9_]*)"
            r"(\s*[=:]\s*)(['\"]?)([^\s'\"\r\n]{4,})\3"
        ),
        r"\1\2\3[REDACTED]\3",
    ),
    (
        re.compile(
            r"(?i)([?&](?:token|access_token|refresh_token|key|api_key|secret|code|password|auth)=)([^&\s]+)"
        ),
        r"\1[REDACTED]",
    ),
    (
        re.compile(r"(?i)(x-(?:mesh-signature|codeium-csrf-token|api-key)\s*:\s*)([^\s\r\n]+)"),
        r"\1[REDACTED]",
    ),
)


def redact_secrets(text: str) -> str:
    """Defensively redact secret-like tokens, keys, and credential assignments."""
    out = str(text or "")
    for pattern, repl in _SECRET_PATTERNS:
        out = pattern.sub(repl, out)
    return out


def resolve_brain_dir(brain_dir: str | Path | None = None) -> Path:
    """Resolve the Antigravity `brain/` directory containing per-conversation transcripts."""
    if brain_dir is not None and str(brain_dir).strip():
        return Path(brain_dir)
    app_data = os.environ.get("ANTIGRAVITY_APP_DATA_DIR", "").strip()
    if app_data:
        cand = Path(app_data) / "brain"
        if cand.is_dir():
            return cand
    return DEFAULT_BRAIN_DIR


def load_cursor(memory_dir: str | Path | None = None) -> tuple[Path, dict[str, Any]]:
    """Load `sleep-cursor.json` or return an empty cursor structure."""
    root = resolve_memory_dir(memory_dir)
    path = root / CURSOR_FILENAME
    if not path.is_file():
        return path, empty_cursor_data()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return path, empty_cursor_data()
        cur = empty_cursor_data()
        cur["version"] = int(raw.get("version", 1))
        cur["last_sleep_at"] = str(raw.get("last_sleep_at") or "")
        cur["transcripts"] = dict(raw.get("transcripts") or {})
        prs = raw.get("prs")
        if isinstance(prs, dict):
            cur["prs"] = {"last_updated_at": str(prs.get("last_updated_at") or "")}
        return path, cur
    except (OSError, json.JSONDecodeError, ValueError):
        return path, empty_cursor_data()


def _unwrap_arg(val: Any) -> str:
    if isinstance(val, str):
        s = val.strip()
        if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
            try:
                decoded = json.loads(s)
                if isinstance(decoded, str):
                    return decoded
            except json.JSONDecodeError:
                pass
        return s
    return str(val or "")


def _command_signature(cmd_raw: str) -> str:
    cmd = redact_secrets(cmd_raw).strip()
    if not cmd:
        return "run_command"
    # Strip leading `cd ... && ` so retries in same directory cluster cleanly
    cmd = re.sub(r"^cd\s+[^&;]+\s*&&\s*", "", cmd)
    try:
        tokens = shlex.split(cmd)
    except ValueError:
        tokens = cmd.split()
    if not tokens:
        return "run_command"
    if tokens[0] in ("git", "gh", "python3", "python", "uv") and len(tokens) >= 2:
        return f"run_command:{tokens[0]} {tokens[1]}"
    return f"run_command:{tokens[0]}"


def _is_search_list_call(name: str, args: dict[str, Any]) -> tuple[bool, str]:
    if name in _SEARCH_LIST_TOOLS:
        target = _unwrap_arg(args.get("Query") or args.get("Pattern") or args.get("DirectoryPath") or args.get("SearchPath") or "")
        return True, f"{name}({target[:40]})" if target else name
    if name == "run_command":
        cmd = _unwrap_arg(args.get("CommandLine") or args.get("command") or "")
        stripped = re.sub(r"^cd\s+[^&;]+\s*&&\s*", "", cmd).strip()
        try:
            tokens = shlex.split(stripped)
        except ValueError:
            tokens = stripped.split()
        if tokens:
            head = Path(tokens[0]).name
            if head in _SEARCH_LIST_CMDS:
                return True, f"{head}"
            if head == "git" and len(tokens) >= 2 and tokens[1] in _SEARCH_LIST_GIT_SUBCMDS:
                return True, f"git {tokens[1]}"
    return False, name


def _tool_target_signature(tc: dict[str, Any]) -> str:
    name = str(tc.get("name") or "unknown")
    args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
    if name == "run_command":
        return _command_signature(_unwrap_arg(args.get("CommandLine") or args.get("command") or ""))
    for key in ("Path", "TargetFile", "File", "DirectoryPath", "SearchPath", "ToolName"):
        if key in args:
            val = _unwrap_arg(args[key])
            if val:
                return f"{name}:{Path(val).name}"
    return name


def _strip_user_wrappers(content: str) -> str:
    text = re.sub(r"<ADDITIONAL_METADATA>[\s\S]*?</ADDITIONAL_METADATA>", "", content)
    text = re.sub(r"</?USER_REQUEST>", "", text)
    return text.strip()


def _is_automated_transcript(entries: list[dict[str, Any]]) -> bool:
    for entry in entries:
        if entry.get("type") != "USER_INPUT":
            continue
        src = str(entry.get("source") or "").upper()
        if src in _AUTOMATED_SOURCES:
            return True
        content = str(entry.get("content") or "")
        if any(marker in content for marker in _AUTOMATED_MARKERS):
            return True
        break
    return False


def _entry_is_failure(entry: dict[str, Any]) -> tuple[bool, str]:
    exit_code = entry.get("exit_code")
    if isinstance(exit_code, int) and exit_code != 0:
        content = str(entry.get("content") or "")
        snippet = _compact_error_snippet(content, fallback=f"exit code {exit_code}")
        return True, snippet
    status = str(entry.get("status") or "").upper()
    err = str(entry.get("error") or "").strip()
    if status in ("ERROR", "FAILED", "INVALID") or err:
        content = err or str(entry.get("content") or "")
        return True, _compact_error_snippet(content, fallback=status or "tool error")
    content = str(entry.get("content") or "")
    if re.search(r"(?im)^(?:Error:|Command exited with code [1-9]\d*|Target not found|Permission denied)", content):
        return True, _compact_error_snippet(content, fallback="tool error")
    return False, ""


def _compact_error_snippet(raw: str, *, fallback: str, limit: int = 160) -> str:
    lines = [ln.strip() for ln in str(raw or "").splitlines() if ln.strip()]
    filtered = [
        ln
        for ln in lines
        if not ln.startswith("Created At:") and not ln.startswith("Completed At:")
    ]
    joined = " | ".join(filtered) if filtered else fallback
    redacted = redact_secrets(joined)
    if len(redacted) > limit:
        return redacted[: limit - 3] + "..."
    return redacted


def _analyze_transcript(
    path: Path,
    conv_id: str,
    prev_state: dict[str, Any] | None,
) -> dict[str, Any]:
    """Inspect one `transcript.jsonl` against cursor state and extract friction from new steps."""
    st = path.stat()
    size = st.st_size
    mtime_ns = st.st_mtime_ns
    prev_offset = int((prev_state or {}).get("offset", 0))
    prev_mtime_ns = int((prev_state or {}).get("mtime_ns", -1))
    prev_size = int((prev_state or {}).get("size", -1))
    prev_last_step = int((prev_state or {}).get("last_step_index", -1))

    if prev_state is not None and mtime_ns == prev_mtime_ns and size == prev_size and prev_offset >= size:
        return {
            "changed": False,
            "automated": False,
            "cursor_entry": {
                "mtime_ns": mtime_ns,
                "size": size,
                "offset": size,
                "last_step_index": prev_last_step,
            },
        }

    # If file shrank/rewrote, reset baseline step
    if size < prev_offset:
        prev_last_step = -1

    entries: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    obj = json.loads(stripped)
                    if isinstance(obj, dict):
                        entries.append(obj)
                except json.JSONDecodeError:
                    continue
    except OSError:
        return {
            "changed": False,
            "automated": False,
            "cursor_entry": prev_state or {"mtime_ns": mtime_ns, "size": size, "offset": size, "last_step_index": prev_last_step},
        }

    if _is_automated_transcript(entries):
        max_step = max((int(e.get("step_index", -1)) for e in entries), default=prev_last_step)
        return {
            "changed": False,
            "automated": True,
            "cursor_entry": {
                "mtime_ns": mtime_ns,
                "size": size,
                "offset": size,
                "last_step_index": max_step,
            },
        }

    new_entries = [e for e in entries if int(e.get("step_index", 0)) > prev_last_step]
    max_step = max((int(e.get("step_index", -1)) for e in entries), default=prev_last_step)
    meaningful_new = [
        e
        for e in new_entries
        if e.get("type") in ("USER_INPUT", "PLANNER_RESPONSE", "GENERIC", "TOOL_EXECUTION", "ERROR_MESSAGE")
    ]
    if not meaningful_new:
        return {
            "changed": False,
            "automated": False,
            "cursor_entry": {
                "mtime_ns": mtime_ns,
                "size": size,
                "offset": size,
                "last_step_index": max_step,
            },
        }

    # Walk entries to extract friction on new steps while pairing tool calls cleanly
    pending_calls: list[tuple[int, dict[str, Any]]] = []
    failure_by_sig: dict[str, list[str]] = {}
    consecutive_failures = 0
    consecutive_failure_samples: list[str] = []
    search_run: list[str] = []
    search_detours: list[dict[str, Any]] = []
    user_corrections: list[dict[str, Any]] = []

    def _flush_search_run() -> None:
        nonlocal search_run
        if len(search_run) >= 5:
            search_detours.append(
                {
                    "conversation": conv_id[:8],
                    "steps": len(search_run),
                    "tools": search_run[:5],
                }
            )
        search_run = []

    for entry in entries:
        step_idx = int(entry.get("step_index", 0))
        is_new = step_idx > prev_last_step
        etype = entry.get("type")

        if etype == "USER_INPUT":
            if is_new and step_idx > 0:
                cleaned = _strip_user_wrappers(str(entry.get("content") or ""))
                if cleaned and _CORRECTION_RE.search(cleaned):
                    snippet = redact_secrets(" ".join(cleaned.splitlines())[:180])
                    user_corrections.append(
                        {
                            "conversation": conv_id[:8],
                            "step": step_idx,
                            "snippet": snippet,
                        }
                    )
            _flush_search_run()
            continue

        if etype == "PLANNER_RESPONSE":
            calls = entry.get("tool_calls") or []
            if isinstance(calls, list) and calls:
                pending_calls = [(step_idx, tc) for tc in calls if isinstance(tc, dict)]
                if is_new:
                    for tc in calls:
                        if not isinstance(tc, dict):
                            continue
                        tname = str(tc.get("name") or "")
                        targs = tc.get("args") if isinstance(tc.get("args"), dict) else {}
                        is_search, label = _is_search_list_call(tname, targs)
                        if is_search:
                            search_run.append(label)
                        elif tname in (
                            "edit_file",
                            "write_file",
                            "replace_file_content",
                            "multi_replace_file_content",
                        ):
                            _flush_search_run()
            else:
                pending_calls = []
                if is_new:
                    _flush_search_run()
            continue

        if etype in ("GENERIC", "TOOL_EXECUTION", "ERROR_MESSAGE"):
            matched_tc: dict[str, Any] = {}
            if pending_calls:
                _, matched_tc = pending_calls.pop(0)
            if not is_new:
                continue
            failed, snippet = _entry_is_failure(entry)
            if failed:
                sig = _tool_target_signature(matched_tc) if matched_tc else "tool_error"
                failure_by_sig.setdefault(sig, []).append(snippet)
                consecutive_failures += 1
                consecutive_failure_samples.append(f"{sig}: {snippet}")
            else:
                if consecutive_failures >= 2:
                    failure_by_sig.setdefault("consecutive_failures", []).extend(
                        consecutive_failure_samples[:3]
                    )
                consecutive_failures = 0
                consecutive_failure_samples = []

    _flush_search_run()
    if consecutive_failures >= 2:
        failure_by_sig.setdefault("consecutive_failures", []).extend(
            consecutive_failure_samples[:3]
        )

    specific_repeated_sigs = {
        sig for sig, samples in failure_by_sig.items() if sig != "consecutive_failures" and len(samples) >= 2
    }
    repeated_failures: list[dict[str, Any]] = []
    for sig, samples in sorted(failure_by_sig.items()):
        if len(samples) >= 2:
            if sig == "consecutive_failures" and specific_repeated_sigs:
                # Skip generic consecutive_failures when already captured by a specific signature
                if all(any(sample.startswith(f"{s}:") for s in specific_repeated_sigs) for sample in samples):
                    continue
            repeated_failures.append(
                {
                    "conversation": conv_id[:8],
                    "signature": sig,
                    "count": len(samples),
                    "sample": samples[-1],
                }
            )

    return {
        "changed": True,
        "automated": False,
        "new_entries": len(meaningful_new),
        "repeated_failures": repeated_failures,
        "search_detours": search_detours,
        "user_corrections": user_corrections,
        "cursor_entry": {
            "mtime_ns": mtime_ns,
            "size": size,
            "offset": size,
            "last_step_index": max_step,
        },
    }


def _check_github_prs(
    *,
    prev_updated_at: str,
    repo: str | None = None,
) -> dict[str, Any]:
    """Query recent PR update timestamps via `gh pr list` without failing closed if unavailable."""
    cmd = [
        "gh",
        "pr",
        "list",
        "--state",
        "all",
        "--limit",
        "20",
        "--json",
        "number,title,updatedAt,isDraft,url,state",
    ]
    if repo:
        cmd.extend(["--repo", repo])
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"checked": False, "error": str(exc), "updated_prs": [], "max_updated_at": prev_updated_at}

    if proc.returncode != 0:
        err = redact_secrets((proc.stderr or proc.stdout or "").strip())[:160]
        return {"checked": False, "error": err, "updated_prs": [], "max_updated_at": prev_updated_at}

    try:
        prs = json.loads(proc.stdout or "[]")
    except json.JSONDecodeError:
        return {"checked": False, "error": "invalid gh json", "updated_prs": [], "max_updated_at": prev_updated_at}

    max_ts = prev_updated_at
    updated: list[dict[str, Any]] = []
    for pr in prs if isinstance(prs, list) else []:
        if not isinstance(pr, dict):
            continue
        ts = str(pr.get("updatedAt") or "")
        if ts and ts > max_ts:
            max_ts = ts
        if ts and (not prev_updated_at or ts > prev_updated_at):
            updated.append(
                {
                    "number": pr.get("number"),
                    "title": redact_secrets(str(pr.get("title") or ""))[:100],
                    "state": pr.get("state"),
                    "isDraft": bool(pr.get("isDraft")),
                    "updatedAt": ts,
                    "url": str(pr.get("url") or ""),
                }
            )

    return {
        "checked": True,
        "updated_prs": updated[:10],
        "max_updated_at": max_ts,
    }


def _collect_pending_sim(
    sim_data: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    pending: list[dict[str, Any]] = []
    regressions: list[dict[str, Any]] = []
    probation: list[dict[str, Any]] = []
    for p in sim_data.get("problems") or []:
        st = str(p.get("status") or "active").lower()
        if st == "retired":
            continue
        pid = str(p.get("id") or "")
        pname = redact_secrets(str(p.get("name") or ""))[:90]
        if st == "probation":
            probation.append(
                {
                    "problem_id": pid,
                    "problem": pname,
                    "recurrence_count": p.get("recurrence_count", 1),
                }
            )
        for att in p.get("attempts") or []:
            obs = att.get("observed") or {}
            if obs.get("status") == "pending":
                pending.append(
                    {
                        "problem_id": pid,
                        "problem": pname,
                        "seq": att.get("seq"),
                        "what": redact_secrets(str(att.get("what") or ""))[:120],
                        "predicted": [redact_secrets(str(x))[:100] for x in (att.get("predicted") or [])[:3]],
                    }
                )
            for reg in obs.get("regressed") or []:
                regressions.append(
                    {
                        "problem_id": pid,
                        "seq": att.get("seq"),
                        "regressed": redact_secrets(str(reg))[:120],
                    }
                )
    return pending, regressions, probation


def _build_known_holdings(dom: dict[str, Any], sim_data: dict[str, Any]) -> dict[str, Any]:
    """Build compact holdings summary of already-known domain sections and SIM problems."""
    domain_sections = [
        redact_secrets(str(sec.get("section") or ""))[:60]
        for sec in (dom.get("sections") or [])[:20]
        if str(sec.get("section") or "").strip()
    ]
    sim_problems: list[dict[str, str]] = []
    for p in (sim_data.get("problems") or [])[:25]:
        sim_problems.append(
            {
                "id": str(p.get("id") or ""),
                "name": redact_secrets(str(p.get("name") or ""))[:70],
                "status": str(p.get("status") or "active"),
            }
        )
    return {
        "domain_sections": domain_sections,
        "sim_problems": sim_problems,
    }


def _render_markdown_brief(payload: dict[str, Any]) -> str:
    if not payload.get("should_run"):
        return (
            "Builder Sleep-Time: IDLE (`should_run=false`). "
            "No new non-automated transcript or PR activity since last cursor."
        )
    lines: list[str] = [
        f"# Builder Sleep-Time Brief ({payload.get('generated_at', '')})",
        f"- Active conversations scanned: {payload['activity']['changed_conversations']} "
        f"(new entries: {payload['activity']['new_entries']})",
        f"- DOMAIN.md budget: {payload['domain_budget']['bytes']}/{payload['domain_budget']['budget']} bytes "
        f"({payload['domain_budget']['remaining_bytes']} remaining)",
    ]
    fr = payload.get("friction") or {}
    if fr.get("repeated_failures"):
        lines.append("\n## Repeated Tool/Command Failures")
        for item in fr["repeated_failures"]:
            convs = int(item.get("distinct_conversations", 1))
            conv_note = f" ({convs} convs)" if convs > 1 else ""
            lines.append(
                f"- [{item['conversation']}] `{item['signature']}` x{item['count']}{conv_note}: {item['sample']}"
            )
    if fr.get("search_detours"):
        lines.append("\n## Search/List Detours (>=5 steps)")
        for item in fr["search_detours"]:
            lines.append(
                f"- [{item['conversation']}] {item['steps']} steps ({', '.join(item['tools'])})"
            )
    if fr.get("user_corrections"):
        lines.append("\n## Explicit User Corrections")
        for item in fr["user_corrections"]:
            lines.append(f"- [{item['conversation']}#{item['step']}] {item['snippet']}")
    if payload.get("active_regressions"):
        lines.append("\n## Priority-1 Regressions (SIM)")
        for r in payload["active_regressions"]:
            lines.append(f"- {r['problem_id']}#{r['seq']}: {r['regressed']}")
    if payload.get("pending_verifications"):
        lines.append("\n## Pending SIM Verifications")
        for pv in payload["pending_verifications"]:
            lines.append(f"- {pv['problem_id']}#{pv['seq']} ({pv['problem']}): {pv['what']}")
    if payload.get("probation_items"):
        lines.append("\n## PAWL Probation Rules (Need Layer-1 Check or Recurrence)")
        for pb in payload["probation_items"]:
            lines.append(
                f"- {pb['problem_id']} ({pb['problem']}, recurrences={pb['recurrence_count']})"
            )
    holdings = payload.get("known_holdings") or {}
    if holdings.get("domain_sections") or holdings.get("sim_problems"):
        lines.append("\n## Known Holdings (Baseline — Do Not Echo)")
        if holdings.get("domain_sections"):
            lines.append(f"- DOMAIN.md sections: {', '.join(holdings['domain_sections'])}")
        if holdings.get("sim_problems"):
            prob_tags = [f"{p['id']}:{p['name']} [{p['status']}]" for p in holdings["sim_problems"]]
            lines.append(f"- SIM ledger: {'; '.join(prob_tags)}")
    pr_info = payload.get("pr_activity") or {}
    if pr_info.get("updated_prs"):
        lines.append("\n## Updated PRs")
        for pr in pr_info["updated_prs"]:
            lines.append(f"- #{pr['number']} ({pr['state']}): {pr['title']}")
    return "\n".join(lines)


def _enforce_brief_budget(payload: dict[str, Any], max_bytes: int) -> dict[str, Any]:
    """Ensure serialized JSON brief stays strictly under `max_bytes` (<12 KB)."""
    payload["brief"] = _render_markdown_brief(payload)
    encoded_len = len(json.dumps(payload).encode("utf-8"))
    if encoded_len <= max_bytes:
        payload["brief_bytes"] = encoded_len
        return payload

    # Progressively trim lower-priority slices while preserving headers & pending verifications
    holdings = payload.get("known_holdings", {})
    for hkey in ("sim_problems", "domain_sections"):
        hlist = holdings.get(hkey)
        if isinstance(hlist, list):
            while hlist and len(json.dumps(payload).encode("utf-8")) > max_bytes:
                hlist.pop()
                payload["truncated"] = True
                payload["brief"] = _render_markdown_brief(payload)

    probation_items = payload.get("probation_items")
    if isinstance(probation_items, list):
        while probation_items and len(json.dumps(payload).encode("utf-8")) > max_bytes:
            probation_items.pop()
            payload["truncated"] = True
            payload["brief"] = _render_markdown_brief(payload)

    fr = payload.get("friction", {})
    for key in ("search_detours", "user_corrections", "repeated_failures"):
        items = fr.get(key)
        if isinstance(items, list):
            while items and len(json.dumps(payload).encode("utf-8")) > max_bytes:
                items.pop()
                payload["truncated"] = True
                payload["brief"] = _render_markdown_brief(payload)

    for key in ("pending_verifications", "active_regressions"):
        items = payload.get(key)
        if isinstance(items, list):
            while len(items) > 3 and len(json.dumps(payload).encode("utf-8")) > max_bytes:
                items.pop()
                payload["truncated"] = True
                payload["brief"] = _render_markdown_brief(payload)

    if len(json.dumps(payload).encode("utf-8")) > max_bytes:
        payload["truncated"] = True
        overhead = len(json.dumps({**payload, "brief": ""}).encode("utf-8"))
        avail = max(128, max_bytes - overhead - 32)
        payload["brief"] = payload["brief"].encode("utf-8")[:avail].decode("utf-8", errors="ignore") + "..."

    payload["brief_bytes"] = len(json.dumps(payload).encode("utf-8"))
    return payload


def _scan_activity(
    *,
    brain_dir: Path,
    cursor: dict[str, Any],
    check_prs: bool,
    repo: str | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    transcript_cursor = dict(cursor.get("transcripts") or {})
    next_transcript_cursor = dict(transcript_cursor)

    changed_convs = 0
    total_new_entries = 0
    repeated_failures: list[dict[str, Any]] = []
    search_detours: list[dict[str, Any]] = []
    user_corrections: list[dict[str, Any]] = []

    if brain_dir.is_dir():
        for conv_entry in sorted(brain_dir.iterdir(), key=lambda p: p.name):
            if not conv_entry.is_dir():
                continue
            tpath = conv_entry / ".system_generated" / "logs" / "transcript.jsonl"
            if not tpath.is_file():
                continue
            conv_id = conv_entry.name
            res = _analyze_transcript(tpath, conv_id, transcript_cursor.get(conv_id))
            next_transcript_cursor[conv_id] = res["cursor_entry"]
            if res.get("changed"):
                changed_convs += 1
                total_new_entries += int(res.get("new_entries", 0))
                repeated_failures.extend(res.get("repeated_failures") or [])
                search_detours.extend(res.get("search_detours") or [])
                user_corrections.extend(res.get("user_corrections") or [])

    pr_info: dict[str, Any] = {"checked": False, "updated_prs": [], "max_updated_at": (cursor.get("prs") or {}).get("last_updated_at", "")}
    if check_prs:
        pr_info = _check_github_prs(
            prev_updated_at=str((cursor.get("prs") or {}).get("last_updated_at") or ""),
            repo=repo,
        )

    has_pr_activity = bool(pr_info.get("updated_prs"))
    has_transcript_activity = changed_convs > 0 and total_new_entries > 0
    should_run = has_transcript_activity or has_pr_activity

    # Cluster repeated_failures by signature across conversations to prevent echo flooding
    clustered_failures: dict[str, dict[str, Any]] = {}
    for rf in repeated_failures:
        sig = str(rf.get("signature") or "tool_error")
        conv = str(rf.get("conversation") or "")
        entry = clustered_failures.get(sig)
        if entry is None:
            clustered_failures[sig] = {
                "conversation": conv,
                "conversations": [conv] if conv else [],
                "distinct_conversations": 1 if conv else 0,
                "signature": sig,
                "count": int(rf.get("count", 1)),
                "sample": rf.get("sample", ""),
            }
        else:
            entry["count"] += int(rf.get("count", 1))
            if conv and conv not in entry["conversations"]:
                entry["conversations"].append(conv)
                entry["distinct_conversations"] = len(entry["conversations"])
            if rf.get("sample"):
                entry["sample"] = rf["sample"]

    deduped_failures = sorted(
        clustered_failures.values(),
        key=lambda x: (-int(x.get("distinct_conversations", 1)), -int(x.get("count", 1)), str(x.get("signature", ""))),
    )

    next_cursor = {
        "version": 1,
        "last_sleep_at": utc_now_iso(),
        "transcripts": next_transcript_cursor,
        "prs": {"last_updated_at": pr_info.get("max_updated_at", "")},
    }
    scan = {
        "should_run": should_run,
        "changed_conversations": changed_convs,
        "new_entries": total_new_entries,
        "repeated_failures": deduped_failures[:12],
        "search_detours": search_detours[:12],
        "user_corrections": user_corrections[:12],
        "pr_info": pr_info,
    }
    return scan, next_cursor


def sleep_brief(
    *,
    memory_dir: str | Path | None = None,
    brain_dir: str | Path | None = None,
    check_prs: bool = False,
    repo: str | None = None,
    advance_cursor: bool = False,
    max_bytes: int = MAX_BRIEF_BYTES,
) -> dict[str, Any]:
    """Run Gate 1 (activity cursor) + Gate 2 (observed-friction mining) and return a bounded brief."""
    mem_root = resolve_memory_dir(memory_dir)
    resolved_brain = resolve_brain_dir(brain_dir)
    cursor_path, cursor = load_cursor(mem_root)
    _, sim_data = load_sim(mem_root)
    dom = domain_show(mem_root)

    scan, next_cursor = _scan_activity(
        brain_dir=resolved_brain,
        cursor=cursor,
        check_prs=check_prs,
        repo=repo,
    )
    pending_verifications, active_regressions, probation_items = _collect_pending_sim(sim_data)
    known_holdings = _build_known_holdings(dom, sim_data)

    cursor_advanced = False
    if advance_cursor:
        mem_root.mkdir(parents=True, exist_ok=True)
        atomic_write_json(cursor_path, next_cursor)
        cursor_advanced = True

    reason = "new_activity_detected" if scan["should_run"] else "no_new_activity"
    payload: dict[str, Any] = {
        "should_run": scan["should_run"],
        "reason": reason,
        "generated_at": utc_now_iso(),
        "cursor_path": str(cursor_path),
        "cursor_advanced": cursor_advanced,
        "last_sleep_at": next_cursor["last_sleep_at"] if cursor_advanced else cursor.get("last_sleep_at", ""),
        "activity": {
            "brain_dir": str(resolved_brain),
            "changed_conversations": scan["changed_conversations"],
            "new_entries": scan["new_entries"],
        },
        "friction": {
            "repeated_failures": scan["repeated_failures"],
            "search_detours": scan["search_detours"],
            "user_corrections": scan["user_corrections"],
        },
        "pending_verifications": pending_verifications,
        "active_regressions": active_regressions,
        "probation_items": probation_items,
        "known_holdings": known_holdings,
        "domain_budget": {
            "bytes": dom["bytes"],
            "budget": dom["budget"],
            "remaining_bytes": dom["remaining_bytes"],
            "sections": dom["sections"],
        },
        "pr_activity": scan["pr_info"],
        "truncated": False,
    }
    return _enforce_brief_budget(payload, min(max_bytes, MAX_BRIEF_BYTES))


def sleep_commit(
    *,
    memory_dir: str | Path | None = None,
    brain_dir: str | Path | None = None,
    check_prs: bool = False,
    repo: str | None = None,
) -> dict[str, Any]:
    """Explicitly advance `sleep-cursor.json` after a successful Builder Sleep-Time pass."""
    mem_root = resolve_memory_dir(memory_dir)
    resolved_brain = resolve_brain_dir(brain_dir)
    cursor_path, cursor = load_cursor(mem_root)
    _, next_cursor = _scan_activity(
        brain_dir=resolved_brain,
        cursor=cursor,
        check_prs=check_prs,
        repo=repo,
    )
    mem_root.mkdir(parents=True, exist_ok=True)
    atomic_write_json(cursor_path, next_cursor)
    return {
        "committed": True,
        "cursor_path": str(cursor_path),
        "last_sleep_at": next_cursor["last_sleep_at"],
        "tracked_transcripts": len(next_cursor["transcripts"]),
    }
