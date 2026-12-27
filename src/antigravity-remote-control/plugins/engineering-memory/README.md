# AGY Engineering Memory (`agy-memory`)

Zero-daemon, stdlib-only engineering memory (`DOMAIN.md`, `sim.json`, `sleep-cursor.json`) and evidence-gated Builder Sleep-Time for Antigravity devcontainers.

`engineering-memory` is designed as a portable, file-backed self-improvement substrate: `$0` LLM cost when idle, no background daemon or vector database, strict budget and isolation bounds, and deterministic verification before rules or template changes are promoted.

---

## 1. Ecosystem & Fleet Context

Within the 7-container **"Using vs. Building" Antigravity Peer Mesh**, containers are partitioned by `MESH_PROFILE`:

| Profile | Peers | Role & Memory Ownership | `agy-memory` Access |
| :--- | :--- | :--- | :--- |
| **Vault** (`MESH_PROFILE=vault`) | `ws-personal`, `ws-platform` | `ws-personal` owns Allen's personal/household memory (`claw.db`, `MEMORY.md`) and central `Claw Pulse` scheduling; `ws-platform` owns `k8s-gitops` (`clusterAdmin: true`). | Denied (`command(agy-memory)` omitted) |
| **Builder** (`MESH_PROFILE=builder`) | `ws-devtools`, `ws-supernote`, `ws-home-assistant`, `ws-calendar`, `ws-ai` | `1 repo = 1 home` build/maintenance workspaces strictly isolated from personal memory. | Granted (`command(agy-memory)`) |

### 2-Tier Routing & Fleet Integration

```mermaid
flowchart LR
  B["Builder Workspace (1 repo = 1 home)"] -->|"Gate 1: sleep-brief ($0 when idle)"| G2["Gate 2: Friction Mining (<12 KB, Anti-Echo)"]
  G2 -->|"Tier A: Local Invariants & Probation"| TA["DOMAIN.md (<=4096B) + sim.json"]
  G2 -->|"Tier B: Probation-Cleared Repo Rules"| TB["<=1 Open docs(agent): Draft PR / repo"]
  TA -->|"Agent Card (/.well-known/agent.json)"| AC["mesh/lib/discovery.py Telemetry"]
  AC -->|"sim-graduate + sim-aggregate"| UP["ws-devtools / ws-personal -> cookiecutter-python / repo-conformance"]
```

- **Tier A — Silent Local (`DOMAIN.md` + `sim.json`)**: Cross-repo invariants, maintainer preferences, narrow `[iff <condition>]` tool triggers, and unverified/single-shot lessons in PAWL probation stay local to the builder container.
- **Tier B — Batched Draft PR (`AGENTS.md` / `.agents/skills/` / structural checks)**: Permanent, probation-cleared repo conventions are batched into **at most 1 open `docs(agent):` Draft PR per repository**.
- **Fleet Telemetry & Template Graduation**: `src/antigravity-remote-control/plugins/mesh/lib/discovery.py` (`_read_engineering_memory_summary`) reads local state with zero LLM cost and publishes compact `engineering_memory` telemetry (`domain_md_bytes`, `domain_md_budget`, `sim_problems`, `pending_verifications`, `graduation_candidates`, `last_sleep_at`) on each builder's A2A Agent Card (`/.well-known/agent.json`). Screened `graduation_candidates` flow up to `ws-devtools` / `ws-personal` for upstream graduation into `cookiecutter-python` or `repo-conformance`.

---

## 2. Architecture, Design Principles & Research Foundations

Every invariant in `agy-memory` maps directly to empirical findings in agent self-improvement and multi-agent engineering literature.

### A. Core Foundations

#### 1. SIM — Self-Improvement Memory
> **Citation:** Yu et al., *Self-Improvement Memory* (https://arxiv.org/abs/2611.18856)

- **Design principle:** Strictly decouple **meta-learning / harness evolution history** (`sim.json`) from **task-solving domain memory** (`DOMAIN.md`).
- **Why:** Storing trial-and-error fix history inside task instructions bloats context and causes agents to forget why earlier patches failed. `sim.json` preserves `(problem, scope, status, attempt rationale, predicted, observed, provenance)` and **never deletes failed or reverted attempts** (even across `sim-alias --merge-from` merges or `sim-retire` retirements). Reading the full `sim.json` ledger on preflight (with zero lossy vector retrieval) prevents agents from re-emitting previously rejected fixes.

#### 2. GUARD — Regret Guidance
> **Citation:** Zhang et al., *GUARD: Regret Guidance* (https://arxiv.org/abs/2611.23476)

- **Design principle:** Deterministic verification first, **Priority 1** on regressions, invariant pinning protection (**Proposition 1**), and narrow conditional scoping.
- **Why:** Self-edits often fix a symptom while silently breaking a working invariant. `sim-verify` executes Layer-1 deterministic checks (`--check-cmd`, `--retries-before`, `--retries-after`) *before* semantic judgment, blocks `status="verified"` or `problem_status="resolved"` when regressions or Layer-1 failures occur, never pins invariants from regressive attempts (and unpins any regressed invariant), and encourages narrow `[iff <condition>]` triggers in `DOMAIN.md` so rules only activate in their valid regime.

#### 3. Anti-Context-Rot & Activity-Cursor Gating
- **Design principle:** Hard `4096`-byte UTF-8 cap on `DOMAIN.md` with in-place section replacement, plus two-gate incremental sleep scanning (`sleep-cursor.json`).
- **Why:** Unbounded append-only rule files degrade instruction following ("context rot"), while periodic reflection prompts burn tokens on idle containers.
  - `lib/domain.py` rejects any update exceeding `DOMAIN_MAX_BYTES = 4096` (`DomainBudgetError`, exit code `2`) without modifying `DOMAIN.md`, forcing agents to replace superseded rules in place or prune dead sections.
  - **Gate 1** (`sleep-brief`) checks non-automated transcript step indices and optional `gh pr list` timestamps (`--check-prs`). Automated `[Builder Sleep-Time]` / `AUTOMATED` runs are skipped, and when idle (`should_run=false`), the pass exits immediately at **$0 LLM cost and 0 PRs**.
  - **Gate 2** extracts only concrete observed friction (`repeated_failures` >= 2, `search_detours` >= 5 steps, `user_corrections`, `active_regressions`, `pending_verifications`, `probation_items`) into a `< 12 KB` (`MAX_BRIEF_BYTES = 11800`) secret-redacted brief—never speculative essays.

#### 4. Lean, Artifact-First Topology
> **Citation:** Shi et al., *Decentralized Agent Swarms* (https://arxiv.org/abs/2612.31265)

- **Design principle:** Zero-daemon CLI, single-owner (`1 repo = 1 home`), PR/artifact-first coordination.
- **Why:** Heavy orchestration daemons and chatty sidecars add operational failure modes without improving outcomes. In Shi et al., lean `SimSwarm` matched or beat heavy router-sidecar harnesses (`Agensh`) in **10/12 settings**; PR-only communication stayed within **`<= 3.1 pp`** of Full Board + DMs on frontier models; and `DOV+PS` (standup planning + single-writer ownership + standby + test-gated stop) cut tokens by **`62%`** and reduced duplicate PRs from **`9% -> 0%`**. Keeping `agy-memory` a stdlib CLI with `1 repo = 1 home` ownership and at most `1` open `docs(agent):` Draft PR per repo directly operationalizes these results.

---

### B. Dec 2026 Research Evolutions

#### 5. RHE — Rubric-Guided Harness Evolution
> **Citation:** Fang et al., *Rubric-Guided Harness Evolution* (https://arxiv.org/abs/2612.33053)

- **Research insight:**
  - Jumping directly from a raw failure trace to a prompt/instruction edit overfits the fix to one file or workaround. Separating an implementation-agnostic **behavioral rubric** `(desired behavior, applicable context, boundary constraints, supporting evidence)` from concrete realizations lets a single requirement drive *both* **guidance** (`DOMAIN.md`, `SKILL.md`, `AGENTS.md`) and **structural** (`tests/`, `repo-conformance`, CI/lint hooks, CLI guards) changes.
  - Combined **structural + guidance** realizations outperformed guidance-only edits (**`+1.35 pp`**), and rubric-guided evolution outperformed trajectory-only edits (**`75.8%` vs `73.9%`**).
  - Blind cross-domain transfer hurts: importing all 40 SWE-bench rubrics into AppWorld degraded performance (**`61.8%` vs `63.6%`**), whereas **applicability screening** down to 6–8 relevant rubrics improved it (**`64.4%`**).
- **How `agy-memory` integrates RHE:**
  - Optional backward-compatible `rubric` object on `sim.json` problems (`{"behavior", "context", "boundaries", "evidence"}`) and `realization_kind` (`"guidance" | "structural" | "both"`) on attempts (`--rubric-*`, `--realization-kind` in `sim-record` / `sim-verify`).
  - `agy-memory sim-graduate` requires explicit **applicability screening** (`rubric.context` and `rubric.boundaries` both populated) before confirming a `graduation_candidate`.
  - `SKILL.md` directs builders to ask *"structural hook vs. guidance rule vs. both?"* before every harness change.

#### 6. Skill Lock-In & PAWL — Probation + Zero-Anchored Retirement
> **Citation:** Zhang et al., *Skill Lock-In / PAWL* (https://arxiv.org/abs/2612.38463)

- **Research insight:**
  - Append-only skill accumulation degraded accuracy on `BIRD-SQLite`.
  - Optimistic LLM self-judging systematically blocks retirement: even Opus 4.7 judging itself scored **`0.87` judged vs `0.59` true pass**, retiring only **`2/18`** bad skills compared to **`16/18`** when using paired counterfactuals and anytime-valid statistical bounds.
  - `PAWL` prevents lock-in via **shadow probation** before admitting new rules (point estimates at first crossing still had a **`-0.584` median lower bound**) and **zero-anchored retirement/pruning** of stale or net-negative rules.
- **How `agy-memory` integrates PAWL:**
  - Layer-1 deterministic `--check-cmd` verification is preferred over LLM-only judgment (`has_layer1_pass`).
  - Problems support `status="probation"` (`--probation` in `sim-record`) and `recurrence_count` tracking (`--recurred`, `--recurrence-count`). Promotion readiness (`evaluate_problem_readiness`) requires clearing probation via a passing Layer-1 `--check-cmd` **or** `>= 2` confirmed recurrences with zero active regressions before Tier-B PRs or template graduation (`sim-graduate`).
  - `agy-memory sim-retire --problem <ID> --reason "..." [--prune-domain-section "..."]` implements zero-anchored retirement: sets `status="retired"`, clears `graduation_candidate`, optionally deletes the corresponding `DOMAIN.md` section, and **preserves all attempt history** in `sim.json` (and `discovery.py` excludes retired items from `graduation_candidates` telemetry).

#### 7. Multi-Agent Echo — Holdings Lists & Distinct-Origin Weighting
> **Citation:** Huang et al., *Multi-Agent Echo* (https://arxiv.org/abs/2612.24280)

- **Research insight:**
  - In orchestrator–worker sweeps and multi-agent aggregation, agents repeatedly surface shared baseline facts (`S`), drowning out unique high-value findings held by only a single peer (`H`)—causing accuracy to collapse (**`20–35%` vs `97%`**).
  - Passing a compact **holdings list** (`already known`) to workers and weighting signals by **distinct origin** (rather than raw mention counts) eliminates echo.
- **How `agy-memory` integrates Multi-Agent Echo:**
  - `sleep-brief` includes a compact `known_holdings` summary (`DOMAIN.md` section headings + existing `sim.json` problem IDs/names) so Builder Sleep-Time passes skip already-known baseline rules (`S`) and focus on novel friction (`H`).
  - `sleep-brief` clusters `repeated_failures` by signature across conversations (`distinct_conversations`) so one noisy baseline failure across multiple transcripts cannot crowd out unique failures in other conversations.
  - `sim-aggregate` (`aggregate_candidates`) clusters cross-builder `graduation_candidates` by `root_cause_key` (distinct origins, not raw mention counts across repos sharing `cookiecutter` templates), suppresses entries matching `--known` holdings, and separates `unique_origin_findings` (`H`) from `cross_builder_findings`.

---

## 3. Components & On-Disk State

All persistent state lives under `/workspaces/.persistent/engineering-memory/` (overridable via `$AGY_MEMORY_DIR` or `--dir`) and is written atomically (`tempfile.mkstemp` + `fsync` + `os.replace`):

- `bin/agy-memory`: CLI installed to `/usr/local/bin/agy-memory`.
- `lib/storage.py`: Path resolution, atomic UTF-8/JSON writes, and idempotent initialization (`init_memory_dir`).
- `lib/domain.py`: Bounded `DOMAIN.md` manager (`<= 4096` bytes hard cap, fence-aware `## Section` parsing, in-place replacement, `[iff]` trigger formatting).
- `lib/sim.py`: Full-ledger `sim.json` manager, deterministic alias merging (`sim-alias`), GUARD verification (`sim-verify`), RHE readiness & `sim-graduate`, PAWL `sim-retire`, and Multi-Agent Echo `aggregate_candidates`.
- `lib/sleep.py`: `sleep-cursor.json` activity cursor, friction mining (`repeated_failures`, `search_detours`, `user_corrections`), `known_holdings` anti-echo brief, defensive secret redaction, and `< 12 KB` (`11800` bytes) progressive budget enforcement.
- `skills/engineering-memory/SKILL.md`: Agent skill covering SIM/GUARD/RHE/PAWL preflight and 3-gate Builder Sleep-Time routing.

### Sentinel Security Boundary

In `src/antigravity-remote-control/plugins/mesh/scripts/render_sidecar.py`:
- `BUILDER_COMMAND_GRANTS` grants `command(agy-memory)` **only** when `MESH_PROFILE=builder` (never `vault`).
- `_validate_extra_grant` explicitly rejects any `read_file(...)` or `write_file(...)` grant targeting `/workspaces/.persistent`, `/run/secrets`, or the mesh plugin directory.
- Consequently, agents interact with engineering memory strictly through `agy-memory` subcommands and never read or write `/workspaces/.persistent/` directly.

---

## 4. `sim.json` Schema (Backward-Compatible v1)

Existing v1 ledgers continue to load without migration. All RHE, PAWL, and Echo fields are optional:

```json
{
  "version": 1,
  "next_id": 2,
  "aliases": {
    "cold boot keyring race": "P1"
  },
  "problems": [
    {
      "id": "P1",
      "name": "Keyring sync race on cold boot",
      "scope": "repo",
      "status": "probation | active | monitoring | resolved | retired",
      "graduation_candidate": false,
      "opened": "2026-12-27",
      "recurrence_count": 2,
      "root_cause_key": "keyring sync race on cold boot",
      "screened_at": "2026-12-27",
      "retired_at": "",
      "retired_reason": "",
      "rubric": {
        "behavior": "Ensure HasAuthToken converges before onboarding sync",
        "context": "Builder/Web Hub containers using gnome-keyring on fresh PVCs",
        "boundaries": "Exclude CLI-only containers without gnome-keyring",
        "evidence": ["test_fresh_pvc_keyring_login_syncs_onboarding_and_creates_config"]
      },
      "pinned_invariants": ["Fresh PVC onboarding completes"],
      "attempts": [
        {
          "seq": 1,
          "date": "2026-12-27",
          "what": "Poll HasAuthToken 6 times before onboarding sync",
          "realization_kind": "both",
          "files": ["src/antigravity-remote-control/install.sh"],
          "commit": "",
          "provenance": {"model": "gemini-4", "integrations": ["gnome-keyring"]},
          "predicted": ["Fresh PVC onboarding completes on cold boot"],
          "observed": {
            "status": "verified",
            "verified": ["Fresh PVC onboarding completes"],
            "missed": [],
            "regressed": [],
            "notes": "",
            "date": "2026-12-27",
            "layer1_check": {
              "cmd": "python3 -m unittest discover -s test/antigravity-remote-control",
              "exit_code": 0,
              "passed": true,
              "retries_before": 3,
              "retries_after": 1,
              "retry_drop": 2
            }
          }
        }
      ]
    }
  ]
}
```

---

## 5. CLI Reference (`agy-memory`)

Global flags supported on all subcommands: `--dir <path>` (overrides `$AGY_MEMORY_DIR` / default `/workspaces/.persistent/engineering-memory`) and `--json`.

| Command | Purpose |
| :--- | :--- |
| `agy-memory init` | Idempotently create `DOMAIN.md` and `sim.json` without clobbering existing files. |
| `agy-memory status` | Show `DOMAIN.md` byte usage, SIM status counts (`probation`, `active`, `monitoring`, `resolved`, `retired`), regressions, and screened graduation candidates. |
| `agy-memory domain-show` | Print `DOMAIN.md` and per-section byte breakdown (`<= 4096` bytes). |
| `agy-memory domain-set --section S (--content ... \| --content-file ... \| --stdin \| --delete) [--iff "..."]` | Replace, add, or delete a `## Section` in place; fails with exit code `2` (`DomainBudgetError`) if `> 4096` bytes. |
| `agy-memory sim-show [--problem P] [--status S] [--graduation-candidates]` | Read the complete `sim.json` ledger (zero lossy retrieval). |
| `agy-memory sim-record --problem P --what W [--scope ...] [--probation] [--recurred] [--rubric-behavior ...] [--rubric-context ...] [--rubric-boundaries ...] [--rubric-evidence ...] [--realization-kind guidance\|structural\|both] [--root-cause ...]` | Open or append a SIM attempt with optional RHE rubric, realization kind, and PAWL probation/recurrence tracking. |
| `agy-memory sim-verify --problem P [--seq N] [--check-cmd "..."] [--retries-before N] [--retries-after N] [--verified ...] [--missed ...] [--regressed ...] [--realization-kind ...]` | Run GUARD Layer-1 check before semantic review; enforce Proposition 1 pinning/unpinning. |
| `agy-memory sim-alias --alias A --problem P [--merge-from P_OLD]` | Deterministically map an alias and optionally merge duplicate problems while preserving all failed/reverted attempts. |
| `agy-memory sim-graduate --problem P [--behavior ...] [--context ...] [--boundaries ...] [--evidence ...] [--check \| --withdraw]` | Screen against RHE applicability (`context` + `boundaries`) and PAWL probation (`has_layer1_pass` or `recurrence_count >= 2`, no active regressions) before flagging `graduation_candidate`. |
| `agy-memory sim-retire --problem P --reason "..." [--prune-domain-section S]` | PAWL zero-anchored retirement: mark `status="retired"`, clear `graduation_candidate`, optionally prune `DOMAIN.md` section, and preserve all SIM attempt history. |
| `agy-memory sim-aggregate [--file ledger.json ...] [--stdin] [--known "..."]` | Cluster cross-builder graduation candidates by `root_cause_key` / `distinct_origins` while suppressing `--known` baseline holdings (Multi-Agent Echo guard). |
| `agy-memory sleep-brief [--brain-dir ...] [--check-prs] [--repo OWNER/REPO] [--advance-cursor]` | Run Gate 1 activity cursor + Gate 2 friction mining + `known_holdings` brief (`< 12 KB`). |
| `agy-memory sleep-commit [--brain-dir ...] [--check-prs] [--repo OWNER/REPO]` | Advance `sleep-cursor.json` only after a successful sleep-time pass. |
