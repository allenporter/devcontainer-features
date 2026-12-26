# AGY Peer Mesh — Threat Model & Security Assumptions

This document captures the security assumptions, trust boundaries, and accepted risks for `plugins/mesh`. Evaluate future PRs, hardening changes, and per-container `mesh-grants.json` policies against this model.

## 1. Environment & Assets

- **Operator model**: Single-operator homelab Kubernetes cluster (`namespace: devcontainers`).
- **Participating pods**: `ws-personal`, `ws-platform`, `ws-home-assistant`, `ws-home-assistant-llm`, `ws-home-assistant-llm-gpu`, `ws-home-automation`, `ws-calendar`.
- **Asymmetric blast radius**:

| Asset / Pod | Sensitivity | Impact if Compromised |
|---|---|---|
| `ws-platform` (`serviceAccount.clusterAdmin: true`) | **Critical** | Full Kubernetes cluster takeover & Secret extraction |
| `ws-personal` (`/workspaces/.persistent`, assistant memory, restic backups) | **High** | Personal data exposure or backup loss |
| Domain pods (`ws-home-assistant*`, `ws-home-automation`, `ws-calendar`) | **Medium** | Repo/domain API abuse, lateral pivot attempts |
| Mesh daemon (`:52432`) | **Medium** | Unauthorized agent invocations, API-server DoS, loop burn |

## 2. Trust Boundaries

1. **LAN / External Network → Cluster (Hard Boundary)**
   - Port `52432` **must never** be exposed on a `type: LoadBalancer` Service.
   - Cluster routing uses dedicated `ClusterIP` Services (`ws-<name>-mesh.devcontainers.svc.cluster.local:52432`).
   - Existing `LoadBalancer` Services remain limited to SSH (`:22`), Hub (`:52425`), and OAuth (`:41031`).

2. **Untrusted Content → Agent (Primary Realistic Attack Path)**
   - Agents ingest GitHub PRs/issues, web pages, emails, calendar events, and third-party repos.
   - Indirect prompt injection may try to:
     - Call `peer_delegate` to pivot laterally into `ws-platform` or `ws-personal`.
     - Omit `parent_task_id` to reset hop budgets and amplify loops.
     - Inject malicious instructions back into a higher-trust caller via completion callbacks (reverse prompt injection).

3. **Pod-to-Pod (`ws-*` → `ws-*`)**
   - In Kubernetes, identity uses kubelet-projected ServiceAccount JWTs (`audience: agy-mesh`, 1h TTL) validated via `TokenReview`, restricted to `^sa-[a-z0-9-]+$` inside `MESH_ALLOWED_NAMESPACE` (default `devcontainers`).
   - Use `MESH_ALLOWED_PEERS` (comma-separated allowlist) on high-trust pods like `ws-platform` to restrict which sibling peers may delegate tasks to it.
   - Inbound delegations are further bounded by each pod's local `sidecars/daemon/sidecar.json` Sentinel permissions (strictly read-only by default, one-time UI approval).

4. **Local Subprocesses / Build Scripts → Pod Credentials**
   - Untrusted build/test scripts (`npm install`, `pytest`, etc.) run as UID `1000` (`vscode`).
   - `k8s_token` mode avoids injecting any shared secret into pod `env`.
   - `mesh_peers.json` / `MESH_PEERS` static overrides are disabled in `k8s_token` mode unless `MESH_ALLOW_STATIC_PEERS=1` is explicitly set, preventing a local write from redirecting outbound `Authorization: Bearer` tokens to an attacker host.

> **Important `ws-platform` rule**: Any `command(...)` grant in `/workspaces/.persistent/mesh-grants.json` that allows arbitrary file reads (e.g., `python3`, `cat`, `sh`) can read the pod's default `cluster-admin` ServiceAccount token at `/var/run/secrets/kubernetes.io/serviceaccount/token` — not just the `agy-mesh` token. Keep `ws-platform`'s `mesh-grants.json` strictly read-only.

## 3. Built-In Defensive Controls

- **Auth & Identity**:
  - `k8s_token` mode: `TokenReview` verification, strict `^sa-[a-z0-9-]+$` mapping (no `default`, `ws-*`, or `sa-ws-*` collisions), `audience: agy-mesh`, `X-Mesh-Peer` spoof rejection, JWT shape/`exp` pre-check, bounded positive (max 60s, capped at `exp`) & negative (10s) caches, and outbound `TokenReview` rate limiting.
  - `hmac` mode (local dev / non-K8s fallback): HMAC-SHA256 bound to `peer + timestamp + nonce + method + path[?query] + sha256(body)`, 300s skew check, bounded nonce replay cache.
- **Authorization & Blast-Radius Limits**:
  - Optional `MESH_ALLOWED_PEERS` allowlist per receiver.
  - Atomic in-memory inbound admission counter covering **both** new tasks and `follow_up=true`.
  - Automatic hop-budget inheritance by `local_conversation_id` (independent of LLM-supplied `parent_task_id`) plus receiver-side `MESH_MAX_HOPS` cap.
  - Callback `reply_text` truncation (32 KiB) inside nonce-delimited `<peer_reply>` envelopes.
  - `_post_discord_cc` disabled by default (`MESH_ENABLE_DISCORD_CC=1` required).
- **Availability**:
  - Dedicated loopback bypass on connection semaphore so local `peer_reply` cannot be starved.
  - Cached `/healthz` counters (5s TTL), 10s Slowloris deadline, 512 KiB body cap.

## 4. Accepted Risks & Non-Goals

- **Plaintext HTTP on internal cluster network**: Accepted for the single-operator homelab once `:52432` is strictly `ClusterIP`-only. Adding Cilium WireGuard or TLS is recommended if moving to multi-tenant/shared clusters.
- **Malicious Kubernetes control plane / cluster-admin**: Out of scope (already owns all pods and secrets).
- **Hostile sibling human users**: Out of scope (single-operator environment).
- **`NonceReplayCache` eviction under extreme burst (`hmac` mode)**: Low priority because Kubernetes deployments use `k8s_token` mode.
