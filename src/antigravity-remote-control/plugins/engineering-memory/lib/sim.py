"""SIM (Self-Improvement Memory) + GUARD verification ledger (`sim.json`)."""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
from typing import Any

from .storage import (
    SIM_FILENAME,
    atomic_write_json,
    empty_sim_data,
    init_memory_dir,
    resolve_memory_dir,
    today_iso,
)

VALID_SCOPES: tuple[str, ...] = (
    "repo",
    "domain",
    "template",
    "interface",
    "integration",
    "model",
)
VALID_PROBLEM_STATUSES: tuple[str, ...] = ("active", "monitoring", "resolved")
VALID_OBSERVED_STATUSES: tuple[str, ...] = (
    "pending",
    "verified",
    "partial",
    "missed",
    "reverted",
)


def normalize_problem_key(raw: str) -> str:
    """Deterministically normalize a problem name or alias for lookup."""
    return re.sub(r"[^a-z0-9]+", " ", (raw or "").strip().lower()).strip()


def _dedupe_strs(items: list[str] | tuple[str, ...] | None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in items or ():
        val = str(raw or "").strip()
        if val and val not in seen:
            seen.add(val)
            out.append(val)
    return out


def load_sim(memory_dir: str | Path | None = None) -> tuple[Path, dict[str, Any]]:
    """Load the full `sim.json` ledger (never lossy/vector-filtered)."""
    root = resolve_memory_dir(memory_dir)
    path = root / SIM_FILENAME
    if not path.is_file():
        return path, empty_sim_data()
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Expected JSON object in {path}")
    data = empty_sim_data()
    data["version"] = int(raw.get("version", 1))
    data["next_id"] = int(raw.get("next_id", 1))
    data["aliases"] = dict(raw.get("aliases") or {})
    data["problems"] = list(raw.get("problems") or [])
    return path, data


def _find_problem(data: dict[str, Any], problem_ref: str) -> dict[str, Any] | None:
    ref = (problem_ref or "").strip()
    if not ref:
        return None
    problems: list[dict[str, Any]] = data.get("problems") or []
    by_id = {str(p.get("id", "")).upper(): p for p in problems}
    if ref.upper() in by_id:
        return by_id[ref.upper()]

    aliases: dict[str, str] = data.get("aliases") or {}
    ref_norm = normalize_problem_key(ref)
    for key in (ref, ref.lower(), ref_norm):
        target_id = aliases.get(key)
        if target_id and target_id.upper() in by_id:
            return by_id[target_id.upper()]

    for p in problems:
        if normalize_problem_key(str(p.get("name", ""))) == ref_norm and ref_norm:
            return p
    return None


def _next_problem_id(data: dict[str, Any]) -> str:
    existing = {str(p.get("id", "")).upper() for p in data.get("problems") or []}
    nxt = max(1, int(data.get("next_id", 1)))
    while f"P{nxt}" in existing:
        nxt += 1
    data["next_id"] = nxt + 1
    return f"P{nxt}"


def sim_record(
    *,
    problem: str,
    what: str,
    scope: str = "repo",
    files: list[str] | None = None,
    commit: str = "",
    model: str = "",
    integrations: list[str] | None = None,
    predicted: list[str] | None = None,
    aliases: list[str] | None = None,
    graduation_candidate: bool | None = None,
    status: str | None = None,
    memory_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Record a new improvement attempt under an existing or newly opened SIM problem."""
    clean_problem = (problem or "").strip()
    if not clean_problem:
        raise ValueError("--problem must not be empty")
    clean_what = (what or "").strip()
    if not clean_what:
        raise ValueError("--what must not be empty")
    clean_scope = (scope or "repo").strip().lower()
    if clean_scope not in VALID_SCOPES:
        raise ValueError(f"Invalid scope {scope!r}; expected one of {VALID_SCOPES}")
    if status is not None and status.strip().lower() not in VALID_PROBLEM_STATUSES:
        raise ValueError(
            f"Invalid problem status {status!r}; expected one of {VALID_PROBLEM_STATUSES}"
        )

    init_info = init_memory_dir(memory_dir)
    sim_path = Path(init_info["sim_path"])
    _, data = load_sim(memory_dir)

    target = _find_problem(data, clean_problem)
    created_problem = False
    if target is None:
        pid = _next_problem_id(data)
        target = {
            "id": pid,
            "name": clean_problem,
            "scope": clean_scope,
            "status": status.strip().lower() if status else "active",
            "graduation_candidate": bool(graduation_candidate) if graduation_candidate is not None else False,
            "opened": today_iso(),
            "pinned_invariants": [],
            "attempts": [],
        }
        data["problems"].append(target)
        created_problem = True
    else:
        if status is not None:
            target["status"] = status.strip().lower()
        if graduation_candidate is not None:
            target["graduation_candidate"] = bool(graduation_candidate)
        if scope and not target.get("scope"):
            target["scope"] = clean_scope

    pid = str(target["id"])
    alias_map: dict[str, str] = data.setdefault("aliases", {})
    norm_name = normalize_problem_key(str(target.get("name", "")))
    if norm_name and norm_name not in alias_map:
        alias_map[norm_name] = pid
    for raw_alias in aliases or ():
        norm_a = normalize_problem_key(raw_alias)
        if not norm_a:
            continue
        existing_target = alias_map.get(norm_a)
        if existing_target and existing_target != pid:
            raise ValueError(
                f"Alias {raw_alias!r} already points to {existing_target}; use sim-alias to merge"
            )
        alias_map[norm_a] = pid

    attempts: list[dict[str, Any]] = target.setdefault("attempts", [])
    next_seq = max((int(a.get("seq", 0)) for a in attempts), default=0) + 1
    attempt = {
        "seq": next_seq,
        "date": today_iso(),
        "what": clean_what,
        "files": _dedupe_strs(files),
        "commit": (commit or "").strip(),
        "provenance": {
            "model": (model or "").strip(),
            "integrations": _dedupe_strs(integrations),
        },
        "predicted": _dedupe_strs(predicted),
        "observed": {
            "status": "pending",
            "verified": [],
            "missed": [],
            "regressed": [],
            "notes": "",
            "date": "",
        },
    }
    attempts.append(attempt)

    atomic_write_json(sim_path, data)
    return {
        "path": str(sim_path),
        "created_problem": created_problem,
        "problem_id": pid,
        "problem_name": target["name"],
        "attempt_seq": next_seq,
        "attempt": attempt,
    }


def sim_verify(
    *,
    problem: str,
    seq: int | None = None,
    status: str | None = None,
    check_cmd: str | None = None,
    retries_before: int | None = None,
    retries_after: int | None = None,
    verified: list[str] | None = None,
    missed: list[str] | None = None,
    regressed: list[str] | None = None,
    notes: str = "",
    problem_status: str | None = None,
    graduation_candidate: bool | None = None,
    memory_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Verify an attempt using GUARD Layer-1 deterministic checks + Proposition 1 pinning."""
    init_info = init_memory_dir(memory_dir)
    sim_path = Path(init_info["sim_path"])
    _, data = load_sim(memory_dir)

    target = _find_problem(data, problem)
    if target is None:
        raise ValueError(f"Problem {problem!r} not found in sim.json")
    attempts: list[dict[str, Any]] = target.get("attempts") or []
    if not attempts:
        raise ValueError(f"Problem {target['id']} has no attempts to verify")

    if seq is None:
        pending = [a for a in attempts if (a.get("observed") or {}).get("status") == "pending"]
        attempt = pending[-1] if pending else attempts[-1]
    else:
        matched = [a for a in attempts if int(a.get("seq", -1)) == seq]
        if not matched:
            raise ValueError(f"Attempt seq={seq} not found under problem {target['id']}")
        attempt = matched[0]

    verified_list = _dedupe_strs(verified)
    missed_list = _dedupe_strs(missed)
    regressed_list = _dedupe_strs(regressed)

    # Layer-1 deterministic verification runs BEFORE semantic review.
    layer1_result: dict[str, Any] | None = None
    layer1_failed = False
    if check_cmd and check_cmd.strip():
        proc = subprocess.run(
            check_cmd,
            shell=True,
            capture_output=True,
            text=True,
            timeout=120,
        )
        passed = proc.returncode == 0
        layer1_result = {
            "cmd": check_cmd.strip(),
            "exit_code": proc.returncode,
            "passed": passed,
        }
        if not passed:
            layer1_failed = True
            missed_list = _dedupe_strs(
                [*missed_list, f"Layer-1 check failed (exit {proc.returncode}): {check_cmd.strip()}"]
            )
        elif f"Layer-1 check passed: {check_cmd.strip()}" not in verified_list and not verified_list:
            verified_list = [f"Layer-1 check passed: {check_cmd.strip()}"]

    if retries_before is not None or retries_after is not None:
        if layer1_result is None:
            layer1_result = {}
        if retries_before is not None:
            layer1_result["retries_before"] = retries_before
        if retries_after is not None:
            layer1_result["retries_after"] = retries_after
        if retries_before is not None and retries_after is not None:
            layer1_result["retry_drop"] = retries_before - retries_after
            if retries_after > retries_before:
                layer1_failed = True
                regressed_list = _dedupe_strs(
                    [*regressed_list, f"Retry count increased: {retries_before} -> {retries_after}"]
                )

    clean_status = status.strip().lower() if status is not None else None
    if clean_status is not None and clean_status not in VALID_OBSERVED_STATUSES:
        raise ValueError(
            f"Invalid observed status {status!r}; expected one of {VALID_OBSERVED_STATUSES}"
        )

    # GUARD Proposition 1: regressions take Priority 1 and prevent pinning.
    has_regressions = len(regressed_list) > 0
    if has_regressions and clean_status == "verified":
        raise ValueError(
            "GUARD Proposition 1 violation: cannot mark attempt 'verified' when --regressed items exist"
        )
    if layer1_failed and clean_status == "verified":
        raise ValueError(
            "GUARD Layer-1 failure: cannot mark attempt 'verified' when deterministic check failed"
        )

    if clean_status is None:
        if has_regressions:
            clean_status = "partial" if (verified_list and not layer1_failed) else "reverted"
        elif layer1_failed:
            clean_status = "missed"
        elif verified_list and missed_list:
            clean_status = "partial"
        elif missed_list:
            clean_status = "missed"
        else:
            clean_status = "verified"

    if problem_status is not None:
        clean_prob_status = problem_status.strip().lower()
        if clean_prob_status not in VALID_PROBLEM_STATUSES:
            raise ValueError(
                f"Invalid problem status {problem_status!r}; expected one of {VALID_PROBLEM_STATUSES}"
            )
        if has_regressions and clean_prob_status == "resolved":
            raise ValueError(
                "GUARD Proposition 1 violation: cannot resolve problem while regressions are present"
            )
        target["status"] = clean_prob_status

    if graduation_candidate is not None:
        target["graduation_candidate"] = bool(graduation_candidate)

    pinned: list[str] = _dedupe_strs(target.get("pinned_invariants") or [])
    newly_pinned: list[str] = []
    unpinned: list[str] = []
    pinning_blocked_reason = ""

    if has_regressions:
        # Proposition 1: never pin a regressed item, and block pinning on regressive attempts.
        regressed_norm = {r.lower() for r in regressed_list}
        kept: list[str] = []
        for item in pinned:
            if item.lower() in regressed_norm:
                unpinned.append(item)
            else:
                kept.append(item)
        pinned = kept
        if verified_list:
            pinning_blocked_reason = "GUARD Proposition 1: pinning blocked because regressions were observed"
    elif not layer1_failed and clean_status in ("verified", "partial") and verified_list:
        existing_lower = {p.lower() for p in pinned}
        for item in verified_list:
            if item.lower() not in existing_lower:
                pinned.append(item)
                existing_lower.add(item.lower())
                newly_pinned.append(item)

    target["pinned_invariants"] = pinned

    observed: dict[str, Any] = {
        "status": clean_status,
        "verified": verified_list,
        "missed": missed_list,
        "regressed": regressed_list,
        "notes": (notes or "").strip(),
        "date": today_iso(),
    }
    if layer1_result is not None:
        observed["layer1_check"] = layer1_result

    attempt["observed"] = observed
    atomic_write_json(sim_path, data)

    return {
        "path": str(sim_path),
        "problem_id": target["id"],
        "attempt_seq": attempt["seq"],
        "observed": observed,
        "pinned_invariants": pinned,
        "newly_pinned": newly_pinned,
        "unpinned": unpinned,
        "pinning_blocked_reason": pinning_blocked_reason,
    }


def sim_alias(
    *,
    alias: str,
    problem: str,
    merge_from: str | None = None,
    memory_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Deterministically map `alias` -> canonical `problem` ID, optionally merging another problem."""
    init_info = init_memory_dir(memory_dir)
    sim_path = Path(init_info["sim_path"])
    _, data = load_sim(memory_dir)

    target = _find_problem(data, problem)
    if target is None:
        raise ValueError(f"Canonical problem {problem!r} not found in sim.json")
    pid = str(target["id"])
    alias_map: dict[str, str] = data.setdefault("aliases", {})

    norm_alias = normalize_problem_key(alias)
    if not norm_alias:
        raise ValueError("Alias must contain at least one alphanumeric character")
    alias_map[norm_alias] = pid

    merged_attempts = 0
    if merge_from:
        src = _find_problem(data, merge_from)
        if src is None:
            raise ValueError(f"Source problem {merge_from!r} not found in sim.json")
        if src["id"] == pid:
            raise ValueError("Cannot merge a problem into itself")

        # Preserve EVERY attempt (including failed/reverted) — never delete history!
        target_attempts: list[dict[str, Any]] = target.setdefault("attempts", [])
        next_seq = max((int(a.get("seq", 0)) for a in target_attempts), default=0) + 1
        for att in src.get("attempts") or []:
            cloned = dict(att)
            cloned["seq"] = next_seq
            next_seq += 1
            target_attempts.append(cloned)
            merged_attempts += 1

        target["graduation_candidate"] = bool(target.get("graduation_candidate")) or bool(
            src.get("graduation_candidate")
        )
        src_norm = normalize_problem_key(str(src.get("name", "")))
        if src_norm:
            alias_map[src_norm] = pid
        alias_map[normalize_problem_key(str(src["id"]))] = pid
        for k, v in list(alias_map.items()):
            if v == src["id"]:
                alias_map[k] = pid
        data["problems"] = [p for p in data["problems"] if p["id"] != src["id"]]

    atomic_write_json(sim_path, data)
    return {
        "path": str(sim_path),
        "alias": norm_alias,
        "problem_id": pid,
        "merged_attempts": merged_attempts,
    }


def sim_show(
    *,
    problem: str | None = None,
    status: str | None = None,
    graduation_candidates_only: bool = False,
    memory_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Return the full `sim.json` ledger (with optional display filters)."""
    path, data = load_sim(memory_dir)
    problems = list(data.get("problems") or [])

    if problem:
        found = _find_problem(data, problem)
        problems = [found] if found is not None else []
    if status:
        want = status.strip().lower()
        problems = [p for p in problems if str(p.get("status", "")).lower() == want]
    if graduation_candidates_only:
        problems = [
            p
            for p in problems
            if bool(p.get("graduation_candidate")) or p.get("scope") == "template"
        ]

    return {
        "path": str(path),
        "version": data.get("version", 1),
        "next_id": data.get("next_id", 1),
        "aliases": data.get("aliases", {}),
        "problems": problems,
    }


def summarize_sim(data: dict[str, Any]) -> dict[str, Any]:
    """Compute compact zero-LLM-cost SIM summary counts."""
    problems = list(data.get("problems") or [])
    pending_verifications = 0
    regressed_items = 0
    graduation_candidate_ids: list[str] = []
    status_counts = {"active": 0, "monitoring": 0, "resolved": 0}

    for p in problems:
        st = str(p.get("status", "active")).lower()
        if st in status_counts:
            status_counts[st] += 1
        if bool(p.get("graduation_candidate")) or p.get("scope") == "template":
            graduation_candidate_ids.append(str(p.get("id", "")))
        for att in p.get("attempts") or []:
            obs = att.get("observed") or {}
            if obs.get("status") == "pending":
                pending_verifications += 1
            regressed_items += len(obs.get("regressed") or [])

    return {
        "sim_problems": len(problems),
        "status_counts": status_counts,
        "pending_verifications": pending_verifications,
        "regressed_items": regressed_items,
        "graduation_candidates": len(graduation_candidate_ids),
        "graduation_candidate_ids": graduation_candidate_ids,
    }
