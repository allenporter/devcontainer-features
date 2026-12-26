# AGY Peer Mesh — Threat Model & Security Assumptions

This document captures the security assumptions, trust boundaries, and accepted risks for `plugins/mesh`. Evaluate future PRs, hardening changes, and per-container `mesh-grants.json` policies against this model.

## 1. Environment & Assets

- **Operator model**: Single-operator Kubernetes devcontainer environment (e.g., `namespace: devcontainers`).
- **Asymmetric blast radius**:

| Role | Sensitivity | Impact if Compromised |
|---|---|---|
| Admin / control-plane pod (`cluster-admin` SA) | **Critical** | Full Kubernetes cluster takeover & Secret extraction |
| Hub / orchestrator pod (personal data, backups) | **High** | Personal data exposure or backup loss |
| Domain worker pods (individual repos/APIs) | **Medium** | Repo/domain API abuse, lateral pivot attempts |
| Mesh daemon (`:52432`) | **Medium** | Unauthorized agent invocations, API-server DoS, loop burn |

## 2. Trust Boundaries

1. **External / LAN → Cluster (Hard Boundary)**
   - Port `52432` **must never** be exposed on a `type: LoadBalancer` Service.
   - Cluster routing uses dedicated `ClusterIP` Services (`<name>-mesh.<namespace>.svc.cluster.local:52432`).

2. **Untrusted Content → Agent (Primary Realistic Attack Path)**
   - Agents ingest PRs/issues, web pages, emails, and third-party repos.
   - Indirect prompt injection may try to:
     - Call `peer_delegate` to pivot laterally into higher-trust pods.
     - Omit `parent_task_id` to reset hop budgets and amplify loops.
     - Inject malicious instructions back into a caller via completion callbacks (reverse prompt injection).

3. **Pod-to-Pod (peer → peer)**
   - In Kubernetes, identity uses kubelet-projected ServiceAccount JWTs (`audience: agy-mesh`, 1h TTL) validated via `TokenReview`, restricted by `MESH_SA_PREFIX` (default `sa-`) / `MESH_PEER_PREFIX` (default empty) inside `MESH_ALLOWED_NAMESPACE`.
   - Use `MESH_ALLOWED_PEERS` (comma-separated allowlist) to enforce a least-privilege topology (e.g., hub-and-spoke so worker pods and admin pods accept inbound traffic only from designated orchestrators).
   - Inbound delegations are further bounded by each pod's local `sidecars/daemon/sidecar.json` Sentinel permissions rendered from `MESH_PROFILE` (`vault` strictly read-only by default, or `builder` for unprivileged coding pods) and `MESH_ALLOW_USER_INTERACTIONS` (default `false`), requiring one-time UI approval.

4. **Local Subprocesses / Build Scripts → Pod Credentials**
   - Untrusted build/test scripts (`npm install`, `pytest`, etc.) run as UID `1000` (`vscode`).
   - `k8s_token` mode avoids injecting any shared secret into pod `env`.
   - `mesh_peers.json` / `MESH_PEERS` static overrides are disabled in `k8s_token` mode unless `MESH_ALLOW_STATIC_PEERS=1` is explicitly set, preventing a local write from redirecting outbound `Authorization: Bearer` tokens to an attacker host.

> **Important admin-pod rule**: Any `command(...)` grant in `/workspaces/.persistent/mesh-grants.json` (or `MESH_PROFILE=builder`) that allows arbitrary file reads or code execution (e.g., `python3`, `pytest`, `cat`, `sh`) on a privileged pod can read its default ServiceAccount token at `/var/run/secrets/kubernetes.io/serviceaccount/token` — not just the `agy-mesh` token. Keep privileged/vault pods (`ws-personal`, `ws-platform`) strictly on `MESH_PROFILE=vault` (optionally with `MESH_ALLOW_USER_INTERACTIONS=true` when interactive human approval clicks are desired). Reserve `MESH_PROFILE=builder` strictly for unprivileged coding pods with no `cluster-admin` or personal secrets; it grants `write_file` only on discovered non-hidden `/workspaces/<repo>` directories and allowlisted `git`/`gh`/test commands (explicitly excluding `gh pr merge`, bare `gh`, `/workspaces/.persistent`, `/run/secrets`, `/var/run/secrets`, and `plugin_dir`).

## 3. Built-In Defensive Controls

- **Auth & Identity**:
  - `k8s_token` mode: `TokenReview` verification, strict `MESH_SA_PREFIX` / `MESH_PEER_PREFIX` mapping (rejects `default` and colliding prefixes), `audience: agy-mesh`, `X-Mesh-Peer` spoof rejection, JWT shape/`exp` pre-check, bounded positive (max 60s, capped at `exp`) & negative (10s) caches, and outbound `TokenReview` rate limiting.
  - `hmac` mode (local dev / non-K8s fallback): HMAC-SHA256 bound to `peer + timestamp + nonce + method + path[?query] + sha256(body)`, 300s skew check, bounded nonce replay cache.
- **Authorization & Blast-Radius Limits**:
  - Optional `MESH_ALLOWED_PEERS` allowlist per receiver.
  - Atomic in-memory inbound admission counter covering **both** new tasks and `follow_up=true`.
  - Automatic hop-budget inheritance by `local_conversation_id` (independent of LLM-supplied `parent_task_id`) plus receiver-side `MESH_MAX_HOPS` cap.
  - Callback `reply_text` truncation (32 KiB) inside nonce-delimited `<peer_reply>` envelopes.
- **Availability**:
  - Dedicated loopback bypass on connection semaphore so local `peer_reply` cannot be starved.
  - Cached `/healthz` counters (5s TTL), 10s Slowloris deadline, 512 KiB body cap.

## 4. Accepted Risks & Non-Goals

- **Plaintext HTTP on internal cluster network**: Accepted for single-operator clusters once `:52432` is strictly `ClusterIP`-only. Adding Cilium WireGuard or TLS is recommended for multi-tenant/shared clusters.
- **Malicious Kubernetes control plane / cluster-admin**: Out of scope (already owns all pods and secrets).
- **Hostile sibling human users**: Out of scope (single-operator environment).
- **`NonceReplayCache` eviction under extreme burst (`hmac` mode)**: Low priority because Kubernetes deployments use `k8s_token` mode.
