# AGY Peer Mesh Plugin (`plugins/mesh`)

Self-contained, zero-dependency Antigravity plugin enabling authenticated agent-to-agent (A2A-lite) discovery and task delegation across sibling Kubernetes devcontainers (`ClusterIP` Services exposing the `agy-mesh` port `52432`).

## Architecture

```text
  [ Peer A Agent ]                                [ Peer B Agent ]
          │                                               ▲
   mcp(mesh_peers/peer_delegate)                  agentapi new-conversation
          ▼                                       (local sidecar.json grants)
  [ mesh/daemon :52432 ] ── POST /tasks/send ───► [ mesh/daemon :52432 ]
          │                 (K8s TokenReview or           │
          │                  HMAC-SHA256 + replay)        │
   agentapi send-message                          peer_reply tool OR
   <caller_conv_id>      ◄─ POST /tasks/callback ─ incremental transcript watcher
   (Reactive Wakeup!)       (local peer discovery only)
```

### Security & Reliability Properties
- **Per-Pod Identity (`k8s_token` mode)**: Auto-enabled when `/var/run/secrets/agy-mesh/token` (or `MESH_K8S_TOKEN_FILE`) is mounted. Validates kubelet-projected ServiceAccount JWTs (`audience: agy-mesh`) against the Kubernetes `TokenReview` API, enforces configurable `MESH_SA_PREFIX` / `MESH_PEER_PREFIX` naming inside `MESH_ALLOWED_NAMESPACE`, rejects spoofed `X-Mesh-Peer` headers, and caches verified tokens with JWT `exp` capping and negative caching.
- **HMAC-SHA256 Fallback (`hmac` mode)**: Used in local/non-Kubernetes environments. Signs `peer + timestamp + nonce + method + path[?query] + sha256(body)` with a 300s replay cache and refuses HTTP 3xx redirects.
- **Authorization & Loop Guards**: Optional `MESH_ALLOWED_PEERS` allowlist per receiver, atomic inbound concurrency admission (`MESH_MAX_CONCURRENT_INBOUND`, default `4`) covering both new tasks and `follow_up=true`, automatic hop-budget inheritance by `caller_conversation_id`, receiver-side `MESH_MAX_HOPS` cap, and 32 KiB callback truncation inside nonce-delimited envelopes.
- **SSRF-Safe Callbacks**: Target daemons ignore caller-supplied callback URLs and dial only locally discovered Kubernetes services exposing `agy-mesh` (`<name>-mesh` ClusterIP preferred). Static `MESH_PEERS` / `mesh_peers.json` overrides are disabled in `k8s_token` mode unless `MESH_ALLOW_STATIC_PEERS=1`.

### Components (Zero External Dependencies)
- `lib/`: Standalone Python 3 stdlib library (`auth.py`, `discovery.py`, `store.py`, `runtime.py`, `transport.py`).
- `sidecars/daemon/daemon.py`: Async HTTP daemon (`0.0.0.0:52432`) serving `/healthz`, `/.well-known/agent.json`, `/tasks/send`, `/tasks/reply`, `/tasks/callback`, `/tasks`, and `/tasks/<task_id>`.
- `server/mesh_mcp.py`: Stdio MCP server (`mesh_peers`, invoked portably via `${PLUGIN_ROOT}`) exposing `peer_list`, `peer_delegate`, `peer_send`, `peer_status`, and `peer_reply`.
- `scripts/render_sidecar.py`: Idempotent boot-time `sidecar.json` generator discovering `/workspaces/*` repos and merging optional `/workspaces/.persistent/mesh-grants.json` overrides without clobbering UI approvals across restarts.
- `skills/mesh/SKILL.md`: Agent playbook for discovery, sync/async delegation, and callback handling.
- `SECURITY.md`: Threat model, trust boundaries, and `mesh-grants.json` policy guidance.

## Per-Container Sentinel Permissions (`/workspaces/.persistent/mesh-grants.json`)
By default, `render_sidecar.py` grants inbound peer delegations **strictly read-only** access to every mounted `/workspaces/<repo>` directory plus `mcp(mesh_peers/peer_reply)`, `mcp(mesh_peers/peer_list)`, and `mcp(mesh_peers/peer_status)`.

To opt in to specific safe commands on a container (persisted across image rebuilds):

```json
{
  "extra_access_grants": [
    "command(git -C /workspaces/my-repo status)",
    "command(git -C /workspaces/my-repo diff)"
  ]
}
```

## Local Smoke Check

```bash
python3 /home/vscode/.gemini/config/plugins/mesh/sidecars/daemon/daemon.py --check
```
