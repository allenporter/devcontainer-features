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
VALID_PROBLEM_STATUSES: tuple[str, ...] = (
    "probation",
    "active",
    "monitoring",
    "resolved",
    "retired",
)
VALID_OBSERVED_STATUSES: tuple[str, ...] = (
    "pending",
    "verified",
    "partial",
    "missed",
    "reverted",
)
VALID_REALIZATION_KINDS: tuple[str, ...] = ("guidance", "structural", "both")
DEFAULT_RECURRENCE_THRESHOLD = 2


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


def _merge_rubric(
    existing: dict[str, Any] | None,
    *,
    behavior: str | None = None,
    context: str | None = None,
    boundaries: str | None = None,
    evidence: list[str] | None = None,
) -> dict[str, Any] | None:
    """Build or update an implementation-agnostic RHE behavioral rubric."""
    base = dict(existing or {})
    merged_evidence = _dedupe_strs([*(base.get("evidence") or []), *(evidence or [])])
    clean_behavior = (behavior if behavior is not None else str(base.get("behavior") or "")).strip()
    clean_context = (context if context is not None else str(base.get("context") or "")).strip()
    clean_boundaries = (
        boundaries if boundaries is not None else str(base.get("boundaries") or "")
    ).strip()
    if not (clean_behavior or clean_context or clean_boundaries or merged_evidence):
        return None
    return {
        "behavior": clean_behavior,
        "context": clean_context,
        "boundaries": clean_boundaries,
        "evidence": merged_evidence,
    }


def _problem_recurrence_count(problem: dict[str, Any]) -> int:
    """Return explicit recurrence_count or infer from distinct attempt dates."""
    explicit = problem.get("recurrence_count")
    if isinstance(explicit, int) and explicit > 0:
        return explicit
    dates = {
        str(att.get("date") or "").strip()
        for att in (problem.get("attempts") or [])
        if str(att.get("date") or "").strip()
    }
    return max(1, len(dates))


def evaluate_problem_readiness(problem: dict[str, Any]) -> dict[str, Any]:
    """Evaluate RHE applicability screening and PAWL probation/retirement gates."""
    status = str(problem.get("status") or "active").lower()
    attempts = list(problem.get("attempts") or [])
    recurrence_count = _problem_recurrence_count(problem)

    has_layer1_pass = False
    has_active_regressions = False
    realization_kinds: set[str] = set()
    for att in attempts:
        rk = str(att.get("realization_kind") or "").strip().lower()
        if rk in VALID_REALIZATION_KINDS:
            realization_kinds.add(rk)
        obs = att.get("observed") or {}
        if obs.get("regressed"):
            has_active_regressions = True
        l1 = obs.get("layer1_check") or {}
        if l1.get("passed") is True and not obs.get("regressed"):
            has_layer1_pass = True

    rubric = problem.get("rubric") if isinstance(problem.get("rubric"), dict) else {}
    has_behavior = bool(str(rubric.get("behavior") or "").strip())
    has_context = bool(str(rubric.get("context") or "").strip())
    has_boundaries = bool(str(rubric.get("boundaries") or "").strip())
    applicability_screened = has_context and has_boundaries
    rubric_complete = (has_behavior or bool(str(problem.get("name") or "").strip())) and applicability_screened

    probation_cleared = (
        status != "retired"
        and not has_active_regressions
        and (has_layer1_pass or recurrence_count >= DEFAULT_RECURRENCE_THRESHOLD)
    )
    graduation_ready = probation_cleared and applicability_screened

    missing_gates: list[str] = []
    if status == "retired":
        missing_gates.append("problem is retired")
    if has_active_regressions:
        missing_gates.append("GUARD P1: active regressions must be resolved")
    if not probation_cleared and status != "retired":
        missing_gates.append(
            "PAWL probation: requires passing Layer-1 --check-cmd or >=2 confirmed recurrences"
        )
    if not has_context:
        missing_gates.append("RHE screening: missing rubric.context (applicable environments/repos)")
    if not has_boundaries:
        missing_gates.append("RHE screening: missing rubric.boundaries (exclusion constraints)")

    return {
        "problem_id": str(problem.get("id") or ""),
        "status": status,
        "recurrence_count": recurrence_count,
        "has_layer1_pass": has_layer1_pass,
        "has_active_regressions": has_active_regressions,
        "realization_kinds": sorted(realization_kinds),
        "rubric_complete": rubric_complete,
        "applicability_screened": applicability_screened,
        "probation_cleared": probation_cleared,
        "graduation_ready": graduation_ready,
        "missing_gates": missing_gates,
    }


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
    rubric_behavior: str | None = None,
    rubric_context: str | None = None,
    rubric_boundaries: str | None = None,
    rubric_evidence: list[str] | None = None,
    realization_kind: str | None = None,
    root_cause: str | None = None,
    recurred: bool = False,
    recurrence_count: int | None = None,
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
    clean_realization: str | None = None
    if realization_kind is not None and str(realization_kind).strip():
        clean_realization = str(realization_kind).strip().lower()
        if clean_realization not in VALID_REALIZATION_KINDS:
            raise ValueError(
                f"Invalid realization_kind {realization_kind!r}; expected one of {VALID_REALIZATION_KINDS}"
            )
    if recurrence_count is not None and recurrence_count < 1:
        raise ValueError("--recurrence-count must be >= 1")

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
        if recurrence_count is not None:
            target["recurrence_count"] = int(recurrence_count)
        elif recurred:
            target["recurrence_count"] = 2
        data["problems"].append(target)
        created_problem = True
    else:
        if status is not None:
            target["status"] = status.strip().lower()
        if graduation_candidate is not None:
            target["graduation_candidate"] = bool(graduation_candidate)
        if scope and not target.get("scope"):
            target["scope"] = clean_scope
        if recurrence_count is not None:
            target["recurrence_count"] = int(recurrence_count)
        elif recurred:
            target["recurrence_count"] = _problem_recurrence_count(target) + 1

    merged_rubric = _merge_rubric(
        target.get("rubric") if isinstance(target.get("rubric"), dict) else None,
        behavior=rubric_behavior,
        context=rubric_context,
        boundaries=rubric_boundaries,
        evidence=rubric_evidence,
    )
    if merged_rubric is not None:
        target["rubric"] = merged_rubric
    if root_cause is not None and root_cause.strip():
        target["root_cause_key"] = normalize_problem_key(root_cause)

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
    attempt: dict[str, Any] = {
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
    if clean_realization is not None:
        attempt["realization_kind"] = clean_realization
    attempts.append(attempt)

    atomic_write_json(sim_path, data)
    return {
        "path": str(sim_path),
        "created_problem": created_problem,
        "problem_id": pid,
        "problem_name": target["name"],
        "attempt_seq": next_seq,
        "attempt": attempt,
        "readiness": evaluate_problem_readiness(target),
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
    realization_kind: str | None = None,
    memory_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Verify an attempt using GUARD Layer-1 deterministic checks + Proposition 1 pinning."""
    clean_realization: str | None = None
    if realization_kind is not None and str(realization_kind).strip():
        clean_realization = str(realization_kind).strip().lower()
        if clean_realization not in VALID_REALIZATION_KINDS:
            raise ValueError(
                f"Invalid realization_kind {realization_kind!r}; expected one of {VALID_REALIZATION_KINDS}"
            )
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

    if clean_realization is not None:
        attempt["realization_kind"] = clean_realization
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
        "readiness": evaluate_problem_readiness(target),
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
        if isinstance(src.get("rubric"), dict):
            src_rub = src["rubric"]
            merged_rub = _merge_rubric(
                target.get("rubric") if isinstance(target.get("rubric"), dict) else None,
                behavior=src_rub.get("behavior") or None,
                context=src_rub.get("context") or None,
                boundaries=src_rub.get("boundaries") or None,
                evidence=src_rub.get("evidence") or [],
            )
            if merged_rub is not None:
                target["rubric"] = merged_rub
        if "recurrence_count" in src or "recurrence_count" in target:
            target["recurrence_count"] = _problem_recurrence_count(target) + _problem_recurrence_count(src)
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


def sim_graduate(
    *,
    problem: str,
    behavior: str | None = None,
    context: str | None = None,
    boundaries: str | None = None,
    evidence: list[str] | None = None,
    root_cause: str | None = None,
    check_only: bool = False,
    withdraw: bool = False,
    memory_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Screen a problem via RHE applicability + PAWL probation before flagging for graduation."""
    init_info = init_memory_dir(memory_dir)
    sim_path = Path(init_info["sim_path"])
    _, data = load_sim(memory_dir)

    target = _find_problem(data, problem)
    if target is None:
        raise ValueError(f"Problem {problem!r} not found in sim.json")
    pid = str(target["id"])

    if withdraw:
        target["graduation_candidate"] = False
        atomic_write_json(sim_path, data)
        return {
            "path": str(sim_path),
            "problem_id": pid,
            "graduated": False,
            "withdrawn": True,
            "graduation_candidate": False,
            "readiness": evaluate_problem_readiness(target),
        }

    merged_rubric = _merge_rubric(
        target.get("rubric") if isinstance(target.get("rubric"), dict) else None,
        behavior=behavior,
        context=context,
        boundaries=boundaries,
        evidence=evidence,
    )
    if merged_rubric is not None:
        target["rubric"] = merged_rubric
    if root_cause is not None and root_cause.strip():
        target["root_cause_key"] = normalize_problem_key(root_cause)
    elif not target.get("root_cause_key"):
        rk_source = (merged_rubric or {}).get("behavior") or target.get("name") or ""
        norm_rk = normalize_problem_key(str(rk_source))
        if norm_rk:
            target["root_cause_key"] = norm_rk

    readiness = evaluate_problem_readiness(target)
    if check_only:
        if any(x is not None for x in (behavior, context, boundaries, evidence, root_cause)):
            atomic_write_json(sim_path, data)
        return {
            "path": str(sim_path),
            "problem_id": pid,
            "graduated": bool(target.get("graduation_candidate")) and readiness["graduation_ready"],
            "graduation_candidate": bool(target.get("graduation_candidate")),
            "readiness": readiness,
        }

    if not readiness["graduation_ready"]:
        raise ValueError(
            f"Cannot graduate {pid}: " + "; ".join(readiness["missing_gates"])
        )

    target["graduation_candidate"] = True
    if str(target.get("status") or "").lower() == "probation":
        target["status"] = "active"
    target["screened_at"] = today_iso()
    atomic_write_json(sim_path, data)
    return {
        "path": str(sim_path),
        "problem_id": pid,
        "graduated": True,
        "graduation_candidate": True,
        "readiness": evaluate_problem_readiness(target),
    }


def sim_retire(
    *,
    problem: str,
    reason: str,
    prune_domain_section: str | None = None,
    memory_dir: str | Path | None = None,
) -> dict[str, Any]:
    """PAWL zero-anchored retirement of a stale/net-negative rule while preserving SIM history."""
    clean_reason = (reason or "").strip()
    if not clean_reason:
        raise ValueError("--reason must not be empty when retiring a problem")

    init_info = init_memory_dir(memory_dir)
    sim_path = Path(init_info["sim_path"])
    _, data = load_sim(memory_dir)

    target = _find_problem(data, problem)
    if target is None:
        raise ValueError(f"Problem {problem!r} not found in sim.json")

    target["status"] = "retired"
    target["graduation_candidate"] = False
    target["retired_at"] = today_iso()
    target["retired_reason"] = clean_reason
    atomic_write_json(sim_path, data)

    domain_pruned: dict[str, Any] | None = None
    if prune_domain_section and prune_domain_section.strip():
        from .domain import domain_set

        domain_pruned = domain_set(
            section=prune_domain_section.strip(),
            delete=True,
            memory_dir=memory_dir,
        )

    return {
        "path": str(sim_path),
        "problem_id": str(target["id"]),
        "status": "retired",
        "retired_at": target["retired_at"],
        "retired_reason": clean_reason,
        "attempts_preserved": len(target.get("attempts") or []),
        "domain_pruned": domain_pruned,
    }


def aggregate_candidates(
    ledgers: list[dict[str, Any]],
    *,
    known_holdings: list[str] | None = None,
) -> dict[str, Any]:
    """Cluster cross-builder graduation candidates by distinct root cause (Multi-Agent Echo guard)."""
    known_keys = {
        normalize_problem_key(k) for k in (known_holdings or []) if normalize_problem_key(k)
    }
    clusters: dict[str, dict[str, Any]] = {}
    suppressed_known: list[dict[str, str]] = []

    for idx, ledger in enumerate(ledgers):
        if not isinstance(ledger, dict):
            continue
        origin = str(
            ledger.get("origin") or ledger.get("peer") or ledger.get("repo") or f"origin-{idx + 1}"
        ).strip()
        problems = ledger.get("problems") or []
        if not isinstance(problems, list):
            continue
        for prob in problems:
            if not isinstance(prob, dict):
                continue
            status = str(prob.get("status") or "active").lower()
            if status == "retired":
                continue
            if not (bool(prob.get("graduation_candidate")) or prob.get("scope") == "template"):
                continue

            rubric = prob.get("rubric") if isinstance(prob.get("rubric"), dict) else {}
            rk_raw = (
                str(prob.get("root_cause_key") or "").strip()
                or str(rubric.get("behavior") or "").strip()
                or str(prob.get("name") or "").strip()
            )
            rk = normalize_problem_key(rk_raw) or normalize_problem_key(str(prob.get("id") or "unknown"))
            name_key = normalize_problem_key(str(prob.get("name") or ""))

            if rk in known_keys or (name_key and name_key in known_keys):
                suppressed_known.append(
                    {
                        "origin": origin,
                        "problem_id": str(prob.get("id") or ""),
                        "root_cause_key": rk,
                    }
                )
                continue

            readiness = evaluate_problem_readiness(prob)
            entry = clusters.setdefault(
                rk,
                {
                    "root_cause_key": rk,
                    "representative_name": str(prob.get("name") or rk_raw),
                    "distinct_origins": [],
                    "origin_problems": [],
                    "raw_mentions": 0,
                    "screened_origins": 0,
                    "layer1_verified_origins": 0,
                    "rubric": rubric if rubric else None,
                    "_seen_origins": set(),
                },
            )
            entry["raw_mentions"] += 1
            entry["origin_problems"].append(
                {
                    "origin": origin,
                    "problem_id": str(prob.get("id") or ""),
                    "graduation_ready": readiness["graduation_ready"],
                    "has_layer1_pass": readiness["has_layer1_pass"],
                }
            )
            if origin not in entry["_seen_origins"]:
                entry["_seen_origins"].add(origin)
                entry["distinct_origins"].append(origin)
                if readiness["applicability_screened"]:
                    entry["screened_origins"] += 1
                if readiness["has_layer1_pass"]:
                    entry["layer1_verified_origins"] += 1
            if entry["rubric"] is None and rubric:
                entry["rubric"] = rubric

    rendered_clusters: list[dict[str, Any]] = []
    for item in clusters.values():
        origins = sorted(item.pop("_seen_origins"))
        item["distinct_origins"] = origins
        item["origin_count"] = len(origins)
        rendered_clusters.append(item)

    rendered_clusters.sort(
        key=lambda c: (-c["origin_count"], -c["layer1_verified_origins"], c["root_cause_key"])
    )
    unique_findings = [c for c in rendered_clusters if c["origin_count"] == 1]
    shared_findings = [c for c in rendered_clusters if c["origin_count"] >= 2]

    return {
        "total_clusters": len(rendered_clusters),
        "unique_origin_findings": unique_findings,
        "cross_builder_findings": shared_findings,
        "clusters": rendered_clusters,
        "suppressed_known_count": len(suppressed_known),
        "suppressed_known": suppressed_known,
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
            if str(p.get("status", "")).lower() != "retired"
            and (bool(p.get("graduation_candidate")) or p.get("scope") == "template")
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
    screened_graduation_candidate_ids: list[str] = []
    status_counts = {
        "probation": 0,
        "active": 0,
        "monitoring": 0,
        "resolved": 0,
        "retired": 0,
    }

    for p in problems:
        st = str(p.get("status", "active")).lower()
        if st in status_counts:
            status_counts[st] += 1
        is_grad = st != "retired" and (
            bool(p.get("graduation_candidate")) or p.get("scope") == "template"
        )
        if is_grad:
            pid = str(p.get("id", ""))
            graduation_candidate_ids.append(pid)
            if evaluate_problem_readiness(p)["graduation_ready"]:
                screened_graduation_candidate_ids.append(pid)
        for att in p.get("attempts") or []:
            obs = att.get("observed") or {}
            if obs.get("status") == "pending":
                pending_verifications += 1
            regressed_items += len(obs.get("regressed") or [])

    return {
        "sim_problems": len(problems),
        "status_counts": status_counts,
        "probation_problems": status_counts["probation"],
        "retired_problems": status_counts["retired"],
        "pending_verifications": pending_verifications,
        "regressed_items": regressed_items,
        "graduation_candidates": len(graduation_candidate_ids),
        "graduation_candidate_ids": graduation_candidate_ids,
        "screened_graduation_candidates": len(screened_graduation_candidate_ids),
        "screened_graduation_candidate_ids": screened_graduation_candidate_ids,
    }
