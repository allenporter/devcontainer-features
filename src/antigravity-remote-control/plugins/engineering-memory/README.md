# AGY Engineering Memory Plugin

Zero-daemon, stdlib-only engineering memory (`DOMAIN.md`, `sim.json`, `sleep-cursor.json`) and evidence-gated Builder Sleep-Time for Antigravity devcontainers.

## Components

- `bin/agy-memory`: CLI installed to `/usr/local/bin/agy-memory`.
- `lib/domain.py`: Bounded `DOMAIN.md` manager (`<= 4096` bytes hard cap, in-place section replacement, `[iff]` trigger helper).
- `lib/sim.py`: SIM ledger (`sim.json`) + GUARD verification (Layer-1 `--check-cmd`, Priority-1 `--regressed`, Proposition 1 pinning guard, deterministic alias merging, `--graduation-candidate` flag).
- `lib/sleep.py`: Activity cursor (`sleep-cursor.json`), observed-friction mining (`repeated_failures`, `search_detours`, `user_corrections`), defensive secret redaction, and `<12 KB` bounded `sleep-brief`.
- `skills/engineering-memory/SKILL.md`: Agent skill covering SIM/GUARD preflight and 3-gate Builder Sleep-Time routing.

## Sentinel Boundary

All persistent state lives under `/workspaces/.persistent/engineering-memory/` and is accessed exclusively via `command(agy-memory)` (granted only on `builder` mesh profiles, never `vault`). Raw `read_file`/`write_file` access to `/workspaces/.persistent/` remains sealed.
