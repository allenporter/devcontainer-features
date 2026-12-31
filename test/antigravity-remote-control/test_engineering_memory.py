"""Hermetic tests for `engineering-memory` plugin, `agy-memory` CLI, Sentinel isolation, and Agent Card."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
FEATURE_ROOT = REPO_ROOT / "src" / "antigravity-remote-control"
ENGMEM_ROOT = FEATURE_ROOT / "plugins" / "engineering-memory"
MESH_ROOT = FEATURE_ROOT / "plugins" / "mesh"
AGY_MEMORY_CLI = ENGMEM_ROOT / "bin" / "agy-memory"
INSTALL_SH = FEATURE_ROOT / "install.sh"

def _load_module(name: str, path: Path, *, submodule_search_locations: list[str] | None = None):
    spec = importlib.util.spec_from_file_location(
        name,
        str(path),
        submodule_search_locations=submodule_search_locations,
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


_load_module(
    "engmem_lib",
    ENGMEM_ROOT / "lib" / "__init__.py",
    submodule_search_locations=[str(ENGMEM_ROOT / "lib")],
)
from engmem_lib.domain import DOMAIN_MAX_BYTES, DomainBudgetError, domain_set, domain_show  # noqa: E402
from engmem_lib.sim import (  # noqa: E402
    aggregate_candidates,
    evaluate_problem_readiness,
    load_sim,
    sim_alias,
    sim_graduate,
    sim_record,
    sim_retire,
    sim_show,
    sim_verify,
)
from engmem_lib.sleep import MAX_BRIEF_BYTES, redact_secrets, sleep_brief, sleep_commit  # noqa: E402
from engmem_lib.storage import init_memory_dir  # noqa: E402


render_sidecar_mod = _load_module(
    "agy_engmem_render_sidecar", MESH_ROOT / "scripts" / "render_sidecar.py"
)
discovery_mod = _load_module(
    "agy_engmem_discovery", MESH_ROOT / "lib" / "discovery.py"
)


def _write_transcript(brain_dir: Path, conv_id: str, entries: list[dict]) -> Path:
    tpath = brain_dir / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
    tpath.parent.mkdir(parents=True, exist_ok=True)
    with tpath.open("w", encoding="utf-8") as handle:
        for entry in entries:
            handle.write(json.dumps(entry) + "\n")
    return tpath


def _run_cli(*args: str, env_overrides: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = {**os.environ}
    if env_overrides:
        env.update(env_overrides)
    return subprocess.run(
        [sys.executable, str(AGY_MEMORY_CLI), *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )


class DomainMemoryTests(unittest.TestCase):
    def test_domain_4kb_cap_and_inplace_section_replacement(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem_dir = Path(td) / "engmem"
            init_memory_dir(mem_dir)

            res1 = domain_set(
                section="Shell Rules",
                iff="running pytest",
                content="Always run python3 -m unittest cleanly.",
                memory_dir=mem_dir,
            )
            self.assertEqual(res1["action"], "added")
            self.assertLessEqual(res1["bytes"], DOMAIN_MAX_BYTES)

            # In-place section replacement updates existing heading without duplicating
            res2 = domain_set(
                section="shell rules",
                iff="running tests",
                content="Use python3 -m unittest discover -s test/antigravity-remote-control.",
                memory_dir=mem_dir,
            )
            self.assertEqual(res2["action"], "replaced")
            shown = domain_show(mem_dir)
            self.assertEqual(shown["content"].count("## "), 1)
            self.assertIn("[iff running tests]", shown["content"])
            self.assertNotIn("Always run python3 -m unittest cleanly.", shown["content"])

            # Exceeding 4096 bytes must fail cleanly without modifying DOMAIN.md
            before_text = Path(shown["path"]).read_text(encoding="utf-8")
            with self.assertRaises(DomainBudgetError) as ctx:
                domain_set(
                    section="Oversized",
                    content="x" * 4100,
                    memory_dir=mem_dir,
                )
            self.assertGreater(ctx.exception.proposed_bytes, DOMAIN_MAX_BYTES)
            self.assertEqual(Path(shown["path"]).read_text(encoding="utf-8"), before_text)

            # CLI returns exit code 2 with JSON budget breakdown on overflow
            cli_err = _run_cli(
                "domain-set",
                "--dir",
                str(mem_dir),
                "--section",
                "Huge",
                "--content",
                "y" * 4100,
                "--json",
            )
            self.assertEqual(cli_err.returncode, 2)
            err_payload = json.loads(cli_err.stdout)
            self.assertGreater(err_payload["proposed_bytes"], DOMAIN_MAX_BYTES)

            # Section deletion reclaims space cleanly
            del_res = domain_set(section="Shell Rules", delete=True, memory_dir=mem_dir)
            self.assertEqual(del_res["action"], "deleted")
            self.assertEqual(domain_show(mem_dir)["sections"], [])


class SimAndGuardTests(unittest.TestCase):
    def test_sim_guard_lifecycle_regression_blocks_pinning_and_preserves_history(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem_dir = Path(td) / "engmem"
            init_memory_dir(mem_dir)

            # 1. Record initial attempt
            r1 = sim_record(
                problem="Keyring sync race on cold boot",
                scope="repo",
                what="Poll HasAuthToken 6 times before onboarding sync",
                files=["src/antigravity-remote-control/install.sh"],
                model="gemini-4",
                integrations=["gnome-keyring"],
                predicted=["Fresh PVC onboarding completes on cold boot"],
                aliases=["cold-boot keyring race"],
                memory_dir=mem_dir,
            )
            self.assertTrue(r1["created_problem"])
            self.assertEqual(r1["problem_id"], "P1")
            self.assertEqual(r1["attempt_seq"], 1)

            # 2. Verify with Layer-1 passing check -> pins verified invariant
            v1 = sim_verify(
                problem="cold-boot keyring race",
                check_cmd=f"{sys.executable} -c 'import sys; sys.exit(0)'",
                retries_before=3,
                retries_after=1,
                verified=["Fresh PVC onboarding completes"],
                notes="Layer-1 exited 0 and retries dropped 3->1",
                memory_dir=mem_dir,
            )
            self.assertEqual(v1["observed"]["status"], "verified")
            self.assertTrue(v1["observed"]["layer1_check"]["passed"])
            self.assertEqual(v1["observed"]["layer1_check"]["retry_drop"], 2)
            self.assertEqual(v1["pinned_invariants"], ["Fresh PVC onboarding completes"])

            # 3. Record second attempt & verify with --regressed -> Proposition 1 prevents pinning
            r2 = sim_record(
                problem="P1",
                what="Remove keyring wait loop to speed boot",
                files=["src/antigravity-remote-control/install.sh"],
                predicted=["Faster startup without losing auth"],
                memory_dir=mem_dir,
            )
            self.assertEqual(r2["attempt_seq"], 2)

            # Explicitly requesting status=verified alongside --regressed must be rejected
            with self.assertRaises(ValueError):
                sim_verify(
                    problem="P1",
                    seq=2,
                    status="verified",
                    verified=["Faster startup"],
                    regressed=["Fresh PVC onboarding completes"],
                    memory_dir=mem_dir,
                )

            # Recording regression prevents pinning new items and unpins the regressed invariant
            v2 = sim_verify(
                problem="P1",
                seq=2,
                verified=["Faster startup"],
                missed=["Auth token readiness"],
                regressed=["Fresh PVC onboarding completes"],
                notes="Regression observed on cold boot",
                memory_dir=mem_dir,
            )
            self.assertEqual(v2["observed"]["status"], "partial")
            self.assertEqual(v2["newly_pinned"], [])
            self.assertNotIn("Faster startup", v2["pinned_invariants"])
            self.assertNotIn("Fresh PVC onboarding completes", v2["pinned_invariants"])
            self.assertIn("Fresh PVC onboarding completes", v2["unpinned"])
            self.assertIn("Proposition 1", v2["pinning_blocked_reason"])

            # 4. Layer-1 failing command cannot mark verified
            r3 = sim_record(
                problem="Template Python test runner rule",
                scope="template",
                what="Document python3 -m unittest invariant",
                graduation_candidate=True,
                memory_dir=mem_dir,
            )
            self.assertEqual(r3["problem_id"], "P2")
            v3 = sim_verify(
                problem="P2",
                check_cmd=f"{sys.executable} -c 'import sys; sys.exit(2)'",
                memory_dir=mem_dir,
            )
            self.assertEqual(v3["observed"]["status"], "missed")
            self.assertFalse(v3["observed"]["layer1_check"]["passed"])
            self.assertEqual(v3["newly_pinned"], [])

            # 5. Alias merge preserves ALL failed/reverted attempts (never deleted!)
            r4 = sim_record(
                problem="Duplicate keyring startup timing issue",
                scope="repo",
                what="Failed workaround attempt",
                memory_dir=mem_dir,
            )
            sim_verify(
                problem=r4["problem_id"],
                status="reverted",
                missed=["Did not fix cold start"],
                memory_dir=mem_dir,
            )
            merged = sim_alias(
                alias="keyring timing",
                problem="P1",
                merge_from=r4["problem_id"],
                memory_dir=mem_dir,
            )
            self.assertEqual(merged["merged_attempts"], 1)

            full = sim_show(memory_dir=mem_dir)
            p1 = next(p for p in full["problems"] if p["id"] == "P1")
            self.assertEqual(len(p1["attempts"]), 3)
            self.assertEqual(p1["attempts"][2]["observed"]["status"], "reverted")

            grad = sim_show(graduation_candidates_only=True, memory_dir=mem_dir)
            self.assertEqual([p["id"] for p in grad["problems"]], ["P2"])

    def test_rhe_rubric_realization_and_applicability_screened_graduation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem_dir = Path(td) / "engmem"
            init_memory_dir(mem_dir)

            # Backward compatibility: legacy v1 sim.json without rubric/realization_kind loads cleanly
            legacy_sim = {
                "version": 1,
                "next_id": 2,
                "aliases": {},
                "problems": [
                    {
                        "id": "P1",
                        "name": "Legacy problem",
                        "scope": "repo",
                        "status": "active",
                        "graduation_candidate": False,
                        "opened": "2026-12-01",
                        "pinned_invariants": [],
                        "attempts": [
                            {
                                "seq": 1,
                                "date": "2026-12-01",
                                "what": "Legacy fix",
                                "files": [],
                                "commit": "",
                                "provenance": {"model": "", "integrations": []},
                                "predicted": [],
                                "observed": {
                                    "status": "verified",
                                    "verified": ["ok"],
                                    "missed": [],
                                    "regressed": [],
                                    "notes": "",
                                    "date": "2026-12-01",
                                },
                            }
                        ],
                    }
                ],
            }
            (mem_dir / "sim.json").write_text(json.dumps(legacy_sim), encoding="utf-8")
            _, loaded = load_sim(mem_dir)
            legacy_readiness = evaluate_problem_readiness(loaded["problems"][0])
            self.assertFalse(legacy_readiness["applicability_screened"])
            self.assertFalse(legacy_readiness["graduation_ready"])

            # Record new RHE-annotated problem via CLI
            cli_rec = _run_cli(
                "sim-record",
                "--dir",
                str(mem_dir),
                "--problem",
                "Enforce ruff check in CI and AGENTS.md",
                "--scope",
                "template",
                "--probation",
                "--realization-kind",
                "both",
                "--rubric-behavior",
                "Run ruff check before committing Python changes",
                "--rubric-context",
                "Python cookiecutter builder repositories",
                "--rubric-evidence",
                "PR #14 lint check",
                "--what",
                "Add ruff check to CI workflow and AGENTS.md",
                "--json",
            )
            self.assertEqual(cli_rec.returncode, 0, cli_rec.stderr)
            rec_payload = json.loads(cli_rec.stdout)
            self.assertEqual(rec_payload["problem_id"], "P2")
            self.assertEqual(rec_payload["attempt"]["realization_kind"], "both")
            self.assertFalse(rec_payload["readiness"]["probation_cleared"])
            self.assertFalse(rec_payload["readiness"]["applicability_screened"])

            # Cannot graduate while in probation and missing rubric.boundaries
            with self.assertRaises(ValueError):
                sim_graduate(problem="P2", memory_dir=mem_dir)

            # LLM-only verification without Layer-1 --check-cmd keeps single-shot in probation
            v_llm_only = sim_verify(
                problem="P2",
                verified=["Looks good"],
                memory_dir=mem_dir,
            )
            self.assertFalse(v_llm_only["readiness"]["probation_cleared"])

            # Layer-1 passing check clears PAWL probation, but missing boundaries still blocks graduation
            r_l1 = sim_record(
                problem="P2",
                what="Add structural unittest guard",
                realization_kind="structural",
                memory_dir=mem_dir,
            )
            v_l1 = sim_verify(
                problem="P2",
                seq=r_l1["attempt_seq"],
                check_cmd=f"{sys.executable} -c 'import sys; sys.exit(0)'",
                memory_dir=mem_dir,
            )
            self.assertTrue(v_l1["readiness"]["probation_cleared"])
            self.assertFalse(v_l1["readiness"]["graduation_ready"])

            # Supplying RHE boundaries via sim-graduate passes screening and promotes from probation -> active
            grad_cli = _run_cli(
                "sim-graduate",
                "--dir",
                str(mem_dir),
                "--problem",
                "P2",
                "--boundaries",
                "Exclude non-Python repositories and vault containers",
                "--json",
            )
            self.assertEqual(grad_cli.returncode, 0, grad_cli.stderr)
            grad_payload = json.loads(grad_cli.stdout)
            self.assertTrue(grad_payload["graduated"])
            self.assertTrue(grad_payload["readiness"]["graduation_ready"])
            self.assertEqual(grad_payload["readiness"]["realization_kinds"], ["both", "structural"])

            p2 = sim_show(problem="P2", memory_dir=mem_dir)["problems"][0]
            self.assertEqual(p2["status"], "active")
            self.assertTrue(p2["graduation_candidate"])

            # Withdraw clears graduation_candidate cleanly
            withdrawn = sim_graduate(problem="P2", withdraw=True, memory_dir=mem_dir)
            self.assertFalse(withdrawn["graduation_candidate"])

    def test_pawl_recurrence_and_zero_anchored_retirement_prunes_domain_and_telemetry(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws_root = root / "workspaces"
            (ws_root / "repo-a").mkdir(parents=True)
            mem_dir = ws_root / ".persistent" / "engineering-memory"
            brain_dir = root / "brain"
            brain_dir.mkdir(parents=True)
            init_memory_dir(mem_dir)

            domain_set(
                section="Stale Tool Hint",
                iff="running legacy tool",
                content="Use deprecated --old-flag.",
                memory_dir=mem_dir,
            )
            sim_record(
                problem="Stale tool flag workaround",
                scope="template",
                status="probation",
                what="Try --old-flag",
                graduation_candidate=True,
                memory_dir=mem_dir,
            )
            # Second recurrence clears PAWL probation even without Layer-1 cmd
            r2 = sim_record(
                problem="Stale tool flag workaround",
                recurred=True,
                what="Confirmed second occurrence",
                memory_dir=mem_dir,
            )
            self.assertTrue(r2["readiness"]["probation_cleared"])
            self.assertEqual(r2["readiness"]["recurrence_count"], 2)

            # Zero-anchored retirement marks retired, preserves attempts, prunes DOMAIN.md, and clears telemetry
            ret_cli = _run_cli(
                "sim-retire",
                "--dir",
                str(mem_dir),
                "--problem",
                "P1",
                "--reason",
                "Upstream removed --old-flag; rule is net-negative",
                "--prune-domain-section",
                "Stale Tool Hint",
                "--json",
            )
            self.assertEqual(ret_cli.returncode, 0, ret_cli.stderr)
            ret_payload = json.loads(ret_cli.stdout)
            self.assertEqual(ret_payload["status"], "retired")
            self.assertEqual(ret_payload["attempts_preserved"], 2)
            self.assertEqual(domain_show(mem_dir)["sections"], [])

            # Retired template problem must not surface in Agent Card graduation_candidates or pending brief
            card = discovery_mod.build_agent_card(
                peer_name="ws-devtools",
                workspaces_root=ws_root,
                skills_roots=[],
            )
            self.assertEqual(card["engineering_memory"]["graduation_candidates"], 0)

            brief = sleep_brief(memory_dir=mem_dir, brain_dir=brain_dir)
            self.assertEqual(brief["pending_verifications"], [])

    def test_multi_agent_echo_holdings_clustering_and_sim_aggregate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mem_dir = root / "engmem"
            brain_dir = root / "brain"
            init_memory_dir(mem_dir)

            domain_set(
                section="Baseline Python",
                content="- Always use python3 -m unittest.",
                memory_dir=mem_dir,
            )
            sim_record(
                problem="Known baseline issue",
                scope="repo",
                what="Tracked already",
                memory_dir=mem_dir,
            )

            # Two conversations hitting the exact same failure signature should cluster cleanly
            for idx, cid in enumerate(("aaaa1111", "bbbb2222")):
                _write_transcript(
                    brain_dir,
                    cid,
                    [
                        {"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Run checks"},
                        {"step_index": 1, "type": "PLANNER_RESPONSE", "tool_calls": [{"name": "run_command", "args": {"CommandLine": "ruff check ."}}]},
                        {"step_index": 2, "type": "GENERIC", "exit_code": 1, "content": f"ruff failed run 1 ({idx})"},
                        {"step_index": 3, "type": "PLANNER_RESPONSE", "tool_calls": [{"name": "run_command", "args": {"CommandLine": "ruff check ."}}]},
                        {"step_index": 4, "type": "GENERIC", "exit_code": 1, "content": f"ruff failed run 2 ({idx})"},
                    ],
                )

            brief = sleep_brief(memory_dir=mem_dir, brain_dir=brain_dir)
            self.assertTrue(brief["should_run"])
            self.assertEqual(len(brief["friction"]["repeated_failures"]), 1)
            self.assertEqual(brief["friction"]["repeated_failures"][0]["distinct_conversations"], 2)
            self.assertIn("Baseline Python", brief["known_holdings"]["domain_sections"])
            self.assertIn("Known Holdings", brief["brief"])

            # Cross-builder aggregation clusters by distinct root cause & suppresses known holdings
            ledger_a = root / "ws-devtools.json"
            ledger_b = root / "ws-calendar.json"
            ledger_a.write_text(
                json.dumps(
                    {
                        "origin": "ws-devtools",
                        "problems": [
                            {
                                "id": "P1",
                                "name": "Cookiecutter uv lock drift",
                                "scope": "template",
                                "status": "active",
                                "graduation_candidate": True,
                                "root_cause_key": "uv lock drift",
                                "rubric": {"behavior": "Pin uv lock", "context": "Python", "boundaries": "No JS"},
                                "attempts": [{"seq": 1, "observed": {"status": "verified", "layer1_check": {"passed": True}}}],
                            },
                            {
                                "id": "P2",
                                "name": "Known already in template",
                                "scope": "template",
                                "status": "active",
                                "graduation_candidate": True,
                                "attempts": [],
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            ledger_b.write_text(
                json.dumps(
                    {
                        "origin": "ws-calendar",
                        "problems": [
                            {
                                "id": "P4",
                                "name": "uv.lock mismatch on template sync",
                                "scope": "template",
                                "status": "active",
                                "graduation_candidate": True,
                                "root_cause_key": "uv lock drift",
                                "attempts": [],
                            },
                            {
                                "id": "P5",
                                "name": "CalDAV timezone DST edge case",
                                "scope": "template",
                                "status": "active",
                                "graduation_candidate": True,
                                "attempts": [],
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )

            agg_cli = _run_cli(
                "sim-aggregate",
                "--file",
                str(ledger_a),
                "--file",
                str(ledger_b),
                "--known",
                "Known already in template",
                "--json",
            )
            self.assertEqual(agg_cli.returncode, 0, agg_cli.stderr)
            agg = json.loads(agg_cli.stdout)
            self.assertEqual(agg["suppressed_known_count"], 1)
            self.assertEqual(agg["total_clusters"], 2)
            self.assertEqual(len(agg["cross_builder_findings"]), 1)
            self.assertEqual(agg["cross_builder_findings"][0]["distinct_origins"], ["ws-calendar", "ws-devtools"])
            self.assertEqual(len(agg["unique_origin_findings"]), 1)
            self.assertEqual(agg["unique_origin_findings"][0]["distinct_origins"], ["ws-calendar"])
            # Python API direct check
            direct = aggregate_candidates(
                [json.loads(ledger_a.read_text()), json.loads(ledger_b.read_text())],
                known_holdings=["Known already in template"],
            )
            self.assertEqual(direct["total_clusters"], 2)


class SleepBriefAndFrictionTests(unittest.TestCase):
    def test_idle_cursor_gating_and_explicit_commit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mem_dir = root / "engmem"
            brain_dir = root / "brain"
            brain_dir.mkdir(parents=True)
            init_memory_dir(mem_dir)

            # Empty brain -> should_run=False
            idle0 = sleep_brief(memory_dir=mem_dir, brain_dir=brain_dir)
            self.assertFalse(idle0["should_run"])
            self.assertLess(idle0["brief_bytes"], MAX_BRIEF_BYTES + 1)

            # Automated sleep-time conversation must NOT trigger sleep_brief
            _write_transcript(
                brain_dir,
                "00000000-0000-4000-8000-000000000001",
                [
                    {
                        "step_index": 0,
                        "type": "USER_INPUT",
                        "source": "AUTOMATED",
                        "content": "[Builder Sleep-Time] Run nightly review",
                    },
                    {"step_index": 1, "type": "PLANNER_RESPONSE", "content": "Done"},
                ],
            )
            idle_auto = sleep_brief(memory_dir=mem_dir, brain_dir=brain_dir)
            self.assertFalse(idle_auto["should_run"])

            # Real non-automated transcript triggers should_run=True, without advancing cursor
            conv_path = _write_transcript(
                brain_dir,
                "11111111-1111-4111-8111-111111111111",
                [
                    {
                        "step_index": 0,
                        "type": "USER_INPUT",
                        "source": "USER_EXPLICIT",
                        "content": "Fix failing test",
                    },
                    {
                        "step_index": 1,
                        "type": "PLANNER_RESPONSE",
                        "content": "Done",
                    },
                ],
            )
            active1 = sleep_brief(memory_dir=mem_dir, brain_dir=brain_dir, advance_cursor=False)
            self.assertTrue(active1["should_run"])
            self.assertFalse(active1["cursor_advanced"])

            # Re-running before commit still returns should_run=True (failed runs don't lose work)
            active2 = sleep_brief(memory_dir=mem_dir, brain_dir=brain_dir, advance_cursor=False)
            self.assertTrue(active2["should_run"])

            # Explicit commit advances cursor; subsequent run is idle ($0)
            committed = sleep_commit(memory_dir=mem_dir, brain_dir=brain_dir)
            self.assertTrue(committed["committed"])
            idle_after = sleep_brief(memory_dir=mem_dir, brain_dir=brain_dir)
            self.assertFalse(idle_after["should_run"])

            # Appending new non-automated turn triggers again
            with conv_path.open("a", encoding="utf-8") as handle:
                handle.write(
                    json.dumps(
                        {
                            "step_index": 2,
                            "type": "USER_INPUT",
                            "source": "USER_EXPLICIT",
                            "content": "No, use pytest -q instead of bare pytest.",
                        }
                    )
                    + "\n"
                )
            active3 = sleep_brief(memory_dir=mem_dir, brain_dir=brain_dir, advance_cursor=True)
            self.assertTrue(active3["should_run"])
            self.assertTrue(active3["cursor_advanced"])
            self.assertEqual(len(active3["friction"]["user_corrections"]), 1)

            idle_final = sleep_brief(memory_dir=mem_dir, brain_dir=brain_dir)
            self.assertFalse(idle_final["should_run"])

    def test_friction_extraction_secret_redaction_and_12kb_cap(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mem_dir = root / "engmem"
            brain_dir = root / "brain"
            init_memory_dir(mem_dir)
            sim_record(
                problem="Pending SIM item",
                what="Check pending surfacing",
                predicted=["Included in brief"],
                memory_dir=mem_dir,
            )

            secret_gh = "ghp_ABCDEF1234567890secretTokenXYZ"
            secret_google = "AIzaSyD1234567890abcdefGHIJKLMNO"
            secret_bearer = "Bearer super-secret-jwt-token-99999"
            secret_env = "MESH_SHARED_SECRET=deadbeefcafebabe12345678"

            entries = [
                {
                    "step_index": 0,
                    "type": "USER_INPUT",
                    "source": "USER_EXPLICIT",
                    "content": "<USER_REQUEST>\nRun tests and debug mesh\n</USER_REQUEST>",
                },
                # 5-step search/list detour
                {
                    "step_index": 1,
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [
                        {"name": "find_by_name", "args": {"Pattern": "*.py", "SearchDirectory": "/workspaces"}},
                        {"name": "grep_search", "args": {"Query": "foo"}},
                        {"name": "list_dir", "args": {"DirectoryPath": "/workspaces/repo"}},
                        {"name": "run_command", "args": {"CommandLine": "rg bar src/"}},
                        {"name": "grep_search", "args": {"Query": "baz"}},
                    ],
                },
                {"step_index": 2, "type": "GENERIC", "status": "DONE", "content": "ok"},
                {"step_index": 3, "type": "GENERIC", "status": "DONE", "content": "ok"},
                {"step_index": 4, "type": "GENERIC", "status": "DONE", "content": "ok"},
                {"step_index": 5, "type": "GENERIC", "status": "DONE", "content": "ok"},
                {"step_index": 6, "type": "GENERIC", "status": "DONE", "content": "ok"},
                # Repeated failed command attempts leaking secrets in output
                {
                    "step_index": 7,
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [
                        {"name": "run_command", "args": {"CommandLine": "pytest tests/"}},
                    ],
                },
                {
                    "step_index": 8,
                    "type": "GENERIC",
                    "status": "DONE",
                    "exit_code": 1,
                    "content": f"Command exited with code 1. Auth failed: {secret_bearer} {secret_gh}",
                },
                {
                    "step_index": 9,
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [
                        {"name": "run_command", "args": {"CommandLine": "pytest tests/"}},
                    ],
                },
                {
                    "step_index": 10,
                    "type": "GENERIC",
                    "status": "DONE",
                    "exit_code": 1,
                    "content": f"Command exited with code 1. Key={secret_google} {secret_env}",
                },
                # Explicit user correction with URL secret
                {
                    "step_index": 11,
                    "type": "USER_INPUT",
                    "source": "USER_EXPLICIT",
                    "content": (
                        "<USER_REQUEST>\nActually, don't pass https://example.com?token=mySecretTokenValue123; "
                        "use python3 -m unittest instead.\n</USER_REQUEST>\n"
                        "<ADDITIONAL_METADATA>ignored</ADDITIONAL_METADATA>"
                    ),
                },
            ]
            _write_transcript(brain_dir, "22222222-2222-4222-8222-222222222222", entries)

            brief = sleep_brief(memory_dir=mem_dir, brain_dir=brain_dir)
            self.assertTrue(brief["should_run"])
            self.assertLess(brief["brief_bytes"], 12288)
            self.assertEqual(len(brief["friction"]["search_detours"]), 1)
            self.assertEqual(brief["friction"]["search_detours"][0]["steps"], 5)
            self.assertGreaterEqual(len(brief["friction"]["repeated_failures"]), 1)
            self.assertEqual(len(brief["friction"]["user_corrections"]), 1)
            self.assertEqual(len(brief["pending_verifications"]), 1)

            serialized = json.dumps(brief)
            for leaked in (secret_gh, secret_google, "super-secret-jwt-token-99999", "deadbeefcafebabe12345678", "mySecretTokenValue123"):
                self.assertNotIn(leaked, serialized)
            self.assertIn("[REDACTED", serialized)

            # Verify redact_secrets handles PEM private keys too
            pem = "-----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEA\n-----END RSA PRIVATE KEY-----"
            self.assertEqual(redact_secrets(pem), "[REDACTED_PRIVATE_KEY]")

    def test_check_prs_triggers_when_pr_updated(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mem_dir = root / "engmem"
            brain_dir = root / "brain"
            brain_dir.mkdir(parents=True)
            init_memory_dir(mem_dir)

            fake_proc = subprocess.CompletedProcess(
                args=["gh"],
                returncode=0,
                stdout=json.dumps(
                    [
                        {
                            "number": 42,
                            "title": "docs(agent): sleep-time improvements",
                            "updatedAt": "2026-12-27T21:00:00Z",
                            "isDraft": True,
                            "url": "https://github.com/allenporter/devcontainer-features/pull/42",
                            "state": "OPEN",
                        }
                    ]
                ),
                stderr="",
            )
            with mock.patch("engmem_lib.sleep.subprocess.run", return_value=fake_proc):
                b1 = sleep_brief(
                    memory_dir=mem_dir,
                    brain_dir=brain_dir,
                    check_prs=True,
                    advance_cursor=True,
                )
                self.assertTrue(b1["should_run"])
                self.assertEqual(len(b1["pr_activity"]["updated_prs"]), 1)

                # Same PR timestamp -> idle ($0)
                b2 = sleep_brief(memory_dir=mem_dir, brain_dir=brain_dir, check_prs=True)
                self.assertFalse(b2["should_run"])


class SentinelAndTelemetryTests(unittest.TestCase):
    def test_render_sidecar_builder_only_agy_memory_and_persistent_sealed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws_root = root / "workspaces"
            (ws_root / "devcontainer-features").mkdir(parents=True)
            (ws_root / ".persistent").mkdir(parents=True)
            plugin_dir = root / "plugins" / "mesh"
            mcp_dir = root / "mcp"
            grants_file = ws_root / ".persistent" / "mesh-grants.json"

            vault_cfg = render_sidecar_mod.build_sidecar_config(
                plugin_dir=plugin_dir,
                workspaces_root=ws_root,
                grants_file=grants_file,
                mcp_schemas_dir=mcp_dir,
                env={"MESH_PROFILE": "vault"},
            )
            vault_grants = set(vault_cfg["agent_permissions"]["access_grants"])
            self.assertNotIn("command(agy-memory)", vault_grants)
            self.assertFalse(any(".persistent" in g for g in vault_grants))

            builder_cfg = render_sidecar_mod.build_sidecar_config(
                plugin_dir=plugin_dir,
                workspaces_root=ws_root,
                grants_file=grants_file,
                mcp_schemas_dir=mcp_dir,
                env={"MESH_PROFILE": "builder"},
            )
            builder_grants = set(builder_cfg["agent_permissions"]["access_grants"])
            self.assertIn("command(agy-memory)", builder_grants)
            self.assertFalse(any(".persistent" in g for g in builder_grants))

            # Raw read_file/write_file onto /workspaces/.persistent/engineering-memory must stay rejected
            for unsafe in (
                "read_file(/workspaces/.persistent/engineering-memory/DOMAIN.md)",
                "write_file(/workspaces/.persistent/engineering-memory/sim.json)",
            ):
                grants_file.write_text(json.dumps({"extra_access_grants": [unsafe]}), encoding="utf-8")
                with self.assertRaises(ValueError):
                    render_sidecar_mod.build_sidecar_config(
                        plugin_dir=plugin_dir,
                        workspaces_root=ws_root,
                        grants_file=grants_file,
                        mcp_schemas_dir=mcp_dir,
                        env={"MESH_PROFILE": "builder"},
                    )

    def test_build_agent_card_engineering_memory_telemetry_and_backward_compat(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws_root = root / "workspaces"
            (ws_root / "devcontainer-features").mkdir(parents=True)
            (ws_root / ".persistent").mkdir(parents=True)

            # Without engineering-memory dir -> omitted for backward compatibility
            card_without = discovery_mod.build_agent_card(
                peer_name="ws-devtools",
                workspaces_root=ws_root,
                skills_roots=[],
            )
            self.assertNotIn("engineering_memory", card_without)

            # With populated engineering-memory dir -> compact telemetry included
            mem_dir = ws_root / ".persistent" / "engineering-memory"
            init_memory_dir(mem_dir)
            domain_set(section="Invariants", content="- Always test hermetic", memory_dir=mem_dir)
            sim_record(
                problem="Template check",
                scope="template",
                what="Add test rule",
                graduation_candidate=True,
                memory_dir=mem_dir,
            )
            sleep_commit(memory_dir=mem_dir, brain_dir=root / "empty-brain")

            card_with = discovery_mod.build_agent_card(
                peer_name="ws-devtools",
                workspaces_root=ws_root,
                skills_roots=[ENGMEM_ROOT / "skills"],
            )
            self.assertIn("engineering-memory", card_with["skills"])
            telemetry = card_with.get("engineering_memory")
            self.assertIsInstance(telemetry, dict)
            self.assertEqual(telemetry["domain_md_budget"], 4096)
            self.assertGreater(telemetry["domain_md_bytes"], 0)
            self.assertEqual(telemetry["sim_problems"], 1)
            self.assertEqual(telemetry["pending_verifications"], 1)
            self.assertEqual(telemetry["graduation_candidates"], 1)
            self.assertTrue(telemetry["last_sleep_at"])

    @staticmethod
    def _extract_start_antigravity() -> str:
        install_text = INSTALL_SH.read_text(encoding="utf-8")
        match = re.search(
            r"cat << 'EOF' > /usr/local/bin/start-antigravity\n(.*?)\nEOF",
            install_text,
            re.DOTALL,
        )
        assert match is not None
        return match.group(1) + "\n"

    def _run_engmem_snippet(
        self,
        *,
        home: Path,
        mem_dir: Path,
        env_overrides: dict[str, str] | None = None,
        unset_vars: tuple[str, ...] = (),
    ) -> subprocess.CompletedProcess[str]:
        script = self._extract_start_antigravity()
        start_idx = script.index("# Reconcile canonical AGY Engineering Memory plugin")
        end_idx = script.index("# Graceful termination of old language_server")
        snippet = "#!/bin/bash\nset -e\n" + script[start_idx:end_idx]
        env = {
            **os.environ,
            "HOME": str(home),
            "AGY_ENGMEM_IMAGE_DIR": str(ENGMEM_ROOT),
            "AGY_MEMORY_DIR": str(mem_dir),
        }
        for key in unset_vars:
            env.pop(key, None)
        if env_overrides:
            env.update(env_overrides)
        return subprocess.run(["bash", "-c", snippet], env=env, capture_output=True, text=True, timeout=15)

    def test_start_antigravity_reconciles_plugin_and_inits_without_clobber(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home = root / "home"
            home.mkdir()
            mem_dir = root / "persistent" / "engineering-memory"
            mem_dir.mkdir(parents=True)
            custom_domain = "# Custom Existing Domain\n\nKeep me intact.\n"
            (mem_dir / "DOMAIN.md").write_text(custom_domain, encoding="utf-8")

            res = self._run_engmem_snippet(
                home=home,
                mem_dir=mem_dir,
                unset_vars=("MESH_PROFILE",),
            )
            self.assertEqual(res.returncode, 0, res.stderr)

            runtime_plugin = home / ".gemini" / "config" / "plugins" / "engineering-memory"
            self.assertTrue((runtime_plugin / "plugin.json").is_file())
            self.assertTrue((runtime_plugin / "skills" / "engineering-memory" / "SKILL.md").is_file())
            self.assertEqual((mem_dir / "DOMAIN.md").read_text(encoding="utf-8"), custom_domain)
            self.assertTrue((mem_dir / "sim.json").is_file())

    def test_start_antigravity_autoloads_domain_md_for_builder_and_unset_profile(self) -> None:
        for profile in (None, "builder"):
            with self.subTest(mesh_profile=profile), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                home = root / "home"
                home.mkdir()
                mem_dir = root / "persistent" / "engineering-memory"
                env_overrides = {"MESH_PROFILE": profile} if profile is not None else None
                unset_vars = ("MESH_PROFILE",) if profile is None else ()

                res = self._run_engmem_snippet(
                    home=home,
                    mem_dir=mem_dir,
                    env_overrides=env_overrides,
                    unset_vars=unset_vars,
                )
                self.assertEqual(res.returncode, 0, res.stderr)

                rules_dir = home / ".gemini" / "config" / "plugins" / "engineering-memory" / "rules"
                agents_md = rules_dir / "AGENTS.md"
                self.assertTrue(agents_md.is_symlink())
                self.assertEqual(agents_md.resolve(), (mem_dir / "DOMAIN.md").resolve())
                self.assertEqual([p.name for p in rules_dir.iterdir()], ["AGENTS.md"])

    def test_start_antigravity_vault_profile_skips_and_cleans_domain_autoload(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home = root / "home"
            home.mkdir()
            mem_dir = root / "persistent" / "engineering-memory"
            rules_dir = home / ".gemini" / "config" / "plugins" / "engineering-memory" / "rules"
            rules_dir.mkdir(parents=True)
            agents_md = rules_dir / "AGENTS.md"
            agents_md.symlink_to(mem_dir / "DOMAIN.md")

            res = self._run_engmem_snippet(
                home=home,
                mem_dir=mem_dir,
                env_overrides={"MESH_PROFILE": "vault"},
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertFalse(agents_md.exists() or agents_md.is_symlink())
            self.assertFalse(rules_dir.exists())
            self.assertTrue((mem_dir / "DOMAIN.md").is_file())

    def test_start_antigravity_seeds_git_identity_without_clobbering(self) -> None:
        script = self._extract_start_antigravity()
        start_idx = script.index("# Load build-time feature options")
        end_idx = script.index("# Stop standalone CLI remote-control daemon")
        snippet = "#!/bin/bash\nset -e\n" + script[start_idx:end_idx]

        base_unset = (
            "GIT_USER_NAME",
            "GIT_USER_EMAIL",
            "GIT_AUTHOR_NAME",
            "GIT_AUTHOR_EMAIL",
            "ANTIGRAVITY_GIT_USER_NAME",
            "ANTIGRAVITY_GIT_USER_EMAIL",
            "ANTIGRAVITY_OPTIONS_ENV",
            "GIT_CONFIG_GLOBAL",
        )

        # 1. Seed from GIT_USER_NAME / GIT_USER_EMAIL when unset
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home = root / "home"
            home.mkdir()
            options_env = root / "options.env"
            options_env.write_text(
                "ANTIGRAVITY_GIT_USER_NAME=''\nANTIGRAVITY_GIT_USER_EMAIL=''\n",
                encoding="utf-8",
            )
            env = {**os.environ, "HOME": str(home), "ANTIGRAVITY_OPTIONS_ENV": str(options_env)}
            for key in base_unset:
                if key != "ANTIGRAVITY_OPTIONS_ENV":
                    env.pop(key, None)
            env.update({"GIT_USER_NAME": "Test Builder", "GIT_USER_EMAIL": "builder@example.test"})

            res = subprocess.run(["bash", "-c", snippet], cwd=str(root), env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(res.returncode, 0, res.stderr)

            xdg_cfg = home / ".config" / "git" / "config"
            self.assertTrue(xdg_cfg.is_file())
            self.assertEqual(
                subprocess.check_output(["git", "config", "--file", str(xdg_cfg), "--get", "user.name"], text=True).strip(),
                "Test Builder",
            )
            self.assertEqual(
                subprocess.check_output(["git", "config", "--file", str(xdg_cfg), "--get", "user.email"], text=True).strip(),
                "builder@example.test",
            )

            # 2. Pre-existing user.name / user.email must NOT be clobbered
            env["GIT_USER_NAME"] = "Override Attempt"
            env["GIT_USER_EMAIL"] = "override@example.test"
            res2 = subprocess.run(["bash", "-c", snippet], cwd=str(root), env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(res2.returncode, 0, res2.stderr)
            self.assertEqual(
                subprocess.check_output(["git", "config", "--file", str(xdg_cfg), "--get", "user.name"], text=True).strip(),
                "Test Builder",
            )
            self.assertEqual(
                subprocess.check_output(["git", "config", "--file", str(xdg_cfg), "--get", "user.email"], text=True).strip(),
                "builder@example.test",
            )

        # 3. Seed from ANTIGRAVITY_GIT_USER_* in options.env and allow runtime env override
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home = root / "home"
            home.mkdir()
            options_env = root / "options.env"
            options_env.write_text(
                "ANTIGRAVITY_GIT_USER_NAME='Image Default'\nANTIGRAVITY_GIT_USER_EMAIL='image@example.test'\n",
                encoding="utf-8",
            )
            env = {**os.environ, "HOME": str(home), "ANTIGRAVITY_OPTIONS_ENV": str(options_env)}
            for key in base_unset:
                if key != "ANTIGRAVITY_OPTIONS_ENV":
                    env.pop(key, None)

            res = subprocess.run(["bash", "-c", snippet], cwd=str(root), env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(res.returncode, 0, res.stderr)
            xdg_cfg = home / ".config" / "git" / "config"
            self.assertEqual(
                subprocess.check_output(["git", "config", "--file", str(xdg_cfg), "--get", "user.name"], text=True).strip(),
                "Image Default",
            )
            self.assertEqual(
                subprocess.check_output(["git", "config", "--file", str(xdg_cfg), "--get", "user.email"], text=True).strip(),
                "image@example.test",
            )

            # Runtime ANTIGRAVITY_GIT_USER_* overrides empty options.env on a fresh home
            home2 = root / "home2"
            home2.mkdir()
            options_env.write_text(
                "ANTIGRAVITY_GIT_USER_NAME=''\nANTIGRAVITY_GIT_USER_EMAIL=''\n",
                encoding="utf-8",
            )
            env2 = {
                **env,
                "HOME": str(home2),
                "ANTIGRAVITY_GIT_USER_NAME": "Runtime Env User",
                "ANTIGRAVITY_GIT_USER_EMAIL": "runtime@example.test",
            }
            res2 = subprocess.run(["bash", "-c", snippet], cwd=str(root), env=env2, capture_output=True, text=True, timeout=15)
            self.assertEqual(res2.returncode, 0, res2.stderr)
            xdg_cfg2 = home2 / ".config" / "git" / "config"
            self.assertEqual(
                subprocess.check_output(["git", "config", "--file", str(xdg_cfg2), "--get", "user.name"], text=True).strip(),
                "Runtime Env User",
            )
            self.assertEqual(
                subprocess.check_output(["git", "config", "--file", str(xdg_cfg2), "--get", "user.email"], text=True).strip(),
                "runtime@example.test",
            )


if __name__ == "__main__":
    unittest.main()
