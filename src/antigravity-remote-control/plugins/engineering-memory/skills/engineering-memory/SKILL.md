---
name: engineering-memory
description: >-
  Zero-daemon stdlib engineering memory (`agy-memory`) for bounded `DOMAIN.md` (<=4096 bytes),
  SIM/GUARD self-improvement tracking (`sim.json`), and evidence-gated Builder Sleep-Time
  (activity cursor, friction mining, Tier A/Tier B routing, and template graduation).
---

# AGY Engineering Memory & Builder Sleep-Time

Use the **`agy-memory`** CLI for all persistent engineering memory under `/workspaces/.persistent/engineering-memory/`. Never read or write `/workspaces/.persistent/` files directly — `agy-memory` is the sole Sentinel-granted interface.

## 1. Preflight & Harness Self-Improvement (SIM + GUARD)
- **Read full history on preflight**: Run `agy-memory status` and `agy-memory sim-show` (reads the complete `sim.json` ledger with zero lossy retrieval so rejected/reverted tweaks are never repeated).
- **Inspect domain memory**: Run `agy-memory domain-show` to view `DOMAIN.md` and remaining byte budget (`<= 4096` bytes). On builders (`MESH_PROFILE != vault`), `DOMAIN.md` is auto-loaded into every conversation via `plugins/engineering-memory/rules/AGENTS.md`, while `agy-memory domain-show` and `agy-memory sim-show` remain available for explicit inspection and sleep-time updates.
- **Record attempts before/after harness edits**:
  ```bash
  agy-memory sim-record --problem "Short root-cause hypothesis" --scope repo \
    --what "Concise edit summary + rationale" --file AGENTS.md --predicted "Falsifiable check"
  ```
- **Verify with GUARD (`sim-verify`)**:
  - Run Layer-1 deterministic checks first (`--check-cmd "..."`, `--retries-before`, `--retries-after`).
  - Separate newly **regressed** behaviors (`--regressed`, Priority 1) from unsolved gaps (`--missed`).
  - **Proposition 1**: Regressive attempts never pin invariants (and unpin any regressed item). Never delete failed or reverted attempts.
- **Prevent context rot**: Use narrow `[iff <condition>]` triggers (`--iff "..."`) and replace superseded sections/clauses **in place** (`agy-memory domain-set --section "..." --content "..."`).

## 2. Builder Sleep-Time (3 Anti-Bloat Gates)

When running a Builder Sleep-Time pass (interactive or scheduled with `[Builder Sleep-Time]`):

### Gate 1 — Activity Cursor (`$0` / `0` PRs when idle)
Run without advancing the cursor first:
```bash
agy-memory sleep-brief --json --check-prs
```
- If `should_run` is `false`, **stop immediately** (`$0` follow-up cost, `0` edits, `0` PRs).
- Only call `agy-memory sleep-commit --check-prs` **after** the sleep-time pass succeeds so failed runs never lose unreviewed activity.

### Gate 2 — Observed-Friction Mining (`<12 KB` bounded brief)
Act only on concrete evidence surfaced in `sleep-brief`:
- `repeated_failures` (`>=2` failed tool/command attempts),
- `search_detours` (`>=5`-step search/list detours),
- `user_corrections` (explicit follow-up corrections),
- `active_regressions` (Priority 1) and `pending_verifications`.

### Gate 3 — 2-Tier Routing & Template Graduation
- **Tier A — Silent Local (`DOMAIN.md` + `sim.json`)**:
  - Cross-repo invariants, maintainer taste, and narrow `[iff <condition>]` tool rules go into `DOMAIN.md` via `agy-memory domain-set` (enforces `<= 4096` byte cap by replacing sections in place).
  - Track harness/skill changes in `sim.json` via `sim-record` / `sim-verify`.
- **Tier B — Batched Draft PR (`AGENTS.md` / `.agents/skills/`)**:
  - Permanent, non-obvious repo-specific context goes into `AGENTS.md` or `.agents/skills/` on a Draft PR.
  - **At most 1 open `docs(agent):` Draft PR per repo**: always run `gh pr list --state open --json number,headRefName,title,isDraft` first. If an open `docs(agent):` Draft PR already exists, check out and update that branch instead of creating a duplicate PR.
- **Template Graduation**:
  - When a lesson belongs in shared templates (`--scope template`) or repeats across 2+ builders, mark `--graduation-candidate` in `sim.json` so `ws-personal` / `ws-devtools` can graduate it once into `cookiecutter-python` or `repo-conformance`.
