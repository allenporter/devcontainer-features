---
name: engineering-memory
description: >-
  Zero-daemon stdlib engineering memory (`agy-memory`) for bounded `DOMAIN.md` (<=4096 bytes),
  SIM/GUARD/RHE/PAWL self-improvement tracking (`sim.json`), and evidence-gated Builder Sleep-Time
  (activity cursor, friction mining, Tier A/Tier B routing, and screened template graduation).
---

# AGY Engineering Memory & Builder Sleep-Time

Use the **`agy-memory`** CLI for all persistent engineering memory under `/workspaces/.persistent/engineering-memory/`. Never read or write `/workspaces/.persistent/` files directly — `agy-memory` is the sole Sentinel-granted interface.

## 1. Preflight & Harness Self-Improvement (SIM + GUARD + RHE + PAWL)
- **Read full history on preflight**: Run `agy-memory status` and `agy-memory sim-show` (reads the complete `sim.json` ledger with zero lossy retrieval so rejected/reverted tweaks are never repeated).
- **Inspect domain memory**: Run `agy-memory domain-show` to view `DOMAIN.md` and remaining byte budget (`<= 4096` bytes). On builders (`MESH_PROFILE != vault`), `DOMAIN.md` is auto-loaded into every conversation via `plugins/engineering-memory/rules/AGENTS.md`, while `agy-memory domain-show` and `agy-memory sim-show` remain available for explicit inspection and sleep-time updates.
- **Formulate an RHE Behavioral Rubric & Realization Strategy before editing**:
  - Separate the implementation-agnostic requirement (`--rubric-behavior`, `--rubric-context`, `--rubric-boundaries`, `--rubric-evidence`) from the concrete fix so one rubric isn't overfit to a single file/hack.
  - Explicitly ask **"structural hook vs. guidance rule vs. both?"** (`--realization-kind structural|guidance|both`). Prefer structural enforcement (`tests/`, lint/CI hooks, `repo-conformance`, CLI guards) paired with concise guidance (`DOMAIN.md`, `SKILL.md`, `AGENTS.md`) over guidance-only prose.
  - Keep unverified or single-shot observations in **PAWL probation** (`--probation`) until verified by a deterministic check or >=2 recurrences:
  ```bash
  agy-memory sim-record --problem "Short root-cause hypothesis" --scope repo \
    --probation --realization-kind both \
    --rubric-behavior "Desired invariant" \
    --rubric-context "Where this applies" \
    --rubric-boundaries "Where this must NOT apply" \
    --what "Concise edit summary + rationale" --file AGENTS.md --predicted "Falsifiable check"
  ```
- **Verify deterministically with GUARD (`sim-verify`)**:
  - Run Layer-1 deterministic checks first (`--check-cmd "..."`, `--retries-before`, `--retries-after`)—never rely solely on optimistic LLM self-judging.
  - Separate newly **regressed** behaviors (`--regressed`, Priority 1) from unsolved gaps (`--missed`).
  - **Proposition 1**: Regressive attempts never pin invariants (and unpin any regressed item). Never delete failed or reverted attempts.
- **Anti-Context-Rot & PAWL Rule Retirement / Pruning Hygiene**:
  - Scope rules narrowly with `[iff <condition>]` triggers (`--iff "..."`) and replace superseded sections **in place** (`agy-memory domain-set --section "..." --content "..."`).
  - Actively prune stale, superseded, or net-negative rules instead of accumulating append-only bloat: delete dead `DOMAIN.md` sections (`agy-memory domain-set --section "..." --delete`) and retire obsolete SIM problems (`agy-memory sim-retire --problem P1 --reason "..." --prune-domain-section "..."`), which preserves attempt history while clearing active/graduation status.

## 2. Builder Sleep-Time (3 Anti-Bloat Gates + Echo Guard)

When running a Builder Sleep-Time pass (interactive or scheduled with `[Builder Sleep-Time]`):

### Gate 1 — Activity Cursor (`$0` / `0` PRs when idle)
Run without advancing the cursor first:
```bash
agy-memory sleep-brief --json --check-prs
```
- If `should_run` is `false`, **stop immediately** (`$0` follow-up cost, `0` edits, `0` PRs).
- Only call `agy-memory sleep-commit --check-prs` **after** the sleep-time pass succeeds so failed runs never lose unreviewed activity.

### Gate 2 — Observed-Friction Mining (`<12 KB` bounded brief, Anti-Echo)
Act only on concrete evidence surfaced in `sleep-brief`:
- `repeated_failures` (`>=2` failed tool/command attempts, clustered by signature across conversations),
- `search_detours` (`>=5`-step search/list detours),
- `user_corrections` (explicit follow-up corrections),
- `active_regressions` (Priority 1), `pending_verifications`, and `probation_items`.
- **Anti-Echo check**: Review `known_holdings` in `sleep-brief` first; do **not** echo or re-propose already-known baseline rules (`S`)—focus on novel, uncaptured friction (`H`).

### Gate 3 — 2-Tier Routing, Screened Graduation & Fleet Aggregation
- **Tier A — Silent Local (`DOMAIN.md` + `sim.json`)**:
  - Cross-repo invariants, maintainer taste, and narrow `[iff <condition>]` tool rules go into `DOMAIN.md` via `agy-memory domain-set` (enforces `<= 4096` byte cap by replacing or pruning sections in place).
  - Keep single-shot or unverified lessons in `DOMAIN.md` / `sim.json` (`--probation`) rather than opening premature PRs.
- **Tier B — Batched Draft PR (`AGENTS.md` / `.agents/skills/` / structural checks)**:
  - Promote only probation-cleared, non-regressed, permanent repo-specific conventions (and pair guidance with structural tests/hooks where feasible) into a Draft PR.
  - **At most 1 open `docs(agent):` Draft PR per repo**: always run `gh pr list --state open --json number,headRefName,title,isDraft` first. If an open `docs(agent):` Draft PR already exists, check out and update that branch instead of creating a duplicate PR.
- **Screened Template Graduation (`sim-graduate`)**:
  - Before flagging a rule for upstream `cookiecutter-python` or `repo-conformance` graduation, run explicit RHE applicability screening (`--context` + `--boundaries`) and confirm PAWL probation is cleared (passing Layer-1 `--check-cmd` or >=2 recurrences):
  ```bash
  agy-memory sim-graduate --problem P1 \
    --context "Python cookiecutter builders using unittest" \
    --boundaries "Exclude JS-only repos and vault containers"
  ```
- **Cross-Builder Fleet Aggregation (`sim-aggregate`)**:
  - When sweeping `graduation_candidates` across builders, prevent Multi-Agent Echo by passing a known-baseline holdings list (`--known ...`) and clustering by **distinct root cause** (`root_cause_key` / `distinct_origins`), never raw mention count across repos sharing `cookiecutter` templates:
  ```bash
  agy-memory sim-aggregate --file builder-a.json --file builder-b.json --known "baseline-rule" --json
  ```
