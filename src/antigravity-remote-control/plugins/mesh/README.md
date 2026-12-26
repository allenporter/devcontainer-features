# AGY Peer Mesh Plugin (`plugins/mesh`)

Self-contained, zero-dependency Antigravity plugin enabling authenticated agent-to-agent (A2A-lite) discovery and task delegation across sibling `ws-*` Kubernetes devcontainers (`devcontainers.svc.cluster.local`).

## Architecture

```text
  [ ws-personal Agent ]                           [ ws-home-assistant Agent ]
          │                                                    ▲
   mcp(mesh_peers/peer_delegate)                       agentapi new-conversation
          ▼                                            (local sidecar.json grants)
  [ mesh/daemon :52432 ] ── POST /tasks/send ────────► [ mesh/daemon :52432 ]
          │                 (Mandatory HMAC-SHA256 +           │
          │                  nonce replay cache)               │
   agentapi send-message                               peer_reply tool OR
   <caller_conv_id>      ◄─ POST /tasks/callback ────── incremental transcript watcher
   (Reactive Wakeup!)       (local peer discovery only)
```

### Security & Reliability Properties
- **Mandatory HMAC-SHA256**: Every request (except `/healthz`) signs `peer + timestamp + nonce + method + path[?query] + sha256(body)`; raw `MESH_SHARED_SECRET` is never transmitted on the wire, 300s replay cache blocks duplicate nonces, and HTTP 3xx redirects are refused.
- **GitOps-Native Secret Precedence (`v0.2.1`)**: Explicit `os.environ["MESH_SHARED_SECRET"]` (from a Kubernetes `Secret`) and `MESH_SECRET_FILE` take precedence over fallback `/workspaces/.persistent/secrets.env`, so cluster-wide GitOps secret rotation never collides with locally auto-provisioned tokens.
- **SSRF-Safe Callbacks**: Target daemons ignore arbitrary caller-supplied callback URLs and dial only locally discovered `WS_*` services or explicit `MESH_PEERS` / `mesh_peers.json` endpoints.
- **Strict Peer & Loopback Isolation**: `POST /tasks/reply` is restricted to loopback + self-peer; `GET /tasks` and `follow_up` requests are strictly scoped to the authenticated sender's own inbound tasks.
- **Resource & Loop Guards**: Bounded inbound concurrency (`MESH_MAX_CONCURRENT_INBOUND`, default `4`), optional `MESH_ALLOWED_MODELS` allowlist, single `10s` Slowloris request deadline, `parent_task_id` monotonic hop propagation, nonce-delimited prompt envelopes, `flock` atomic `secrets.env` writes, and startup recovery for in-flight tasks and unsent callbacks.

### Components (Zero External Dependencies)
- `lib/`: Standalone Python 3 stdlib library (`auth.py`, `discovery.py`, `store.py`, `runtime.py`, `transport.py`). No imports from `/workspaces/assistant/core/`, so the plugin directory can be packaged directly in `devcontainer-features`.
- `sidecars/daemon/daemon.py`: Async HTTP daemon (`0.0.0.0:52432`) serving `/healthz`, `/.well-known/agent.json`, `/tasks/send`, `/tasks/reply`, `/tasks/callback`, `/tasks`, and `/tasks/<task_id>`.
- `server/mesh_mcp.py`: Stdio MCP server (`mesh_peers`, invoked portably via `${PLUGIN_ROOT}`) exposing `peer_list`, `peer_delegate`, `peer_send`, `peer_status`, and `peer_reply`.
- `scripts/render_sidecar.py`: Idempotent boot-time `sidecar.json` generator discovering `/workspaces/*` repos and merging optional `/workspaces/.persistent/mesh-grants.json` overrides without clobbering UI approvals across restarts.
- `skills/mesh/SKILL.md`: Agent playbook for discovery, sync/async delegation, and callback handling.
- `SECURITY.md`: Threat model, trust boundaries, `ws-platform` (`cluster-admin`) assumptions, and `mesh-grants.json` policy guidance.
- `PLATFORM_HANDOFF.md`: Turnkey `ws-platform` (`devcontainer-features` + `k8s-gitops`) packaging and Flux manifest specification.

## Rolling Out to Sibling `ws-*` Devcontainers

### 1. Expose Port `52432` on `ws-*` Kubernetes Services (Flux Repo)
Add the `agy-mesh` port to your `ws-*` Service manifest template:

```yaml
ports:
  - name: ssh
    port: 22
    targetPort: 22
  - name: antigravity-https
    port: 52425
    targetPort: 52425
  - name: agy-mesh
    port: 52432
    targetPort: 52432
```

*(Before updating Flux, you can test direct pod-IP connectivity using `/workspaces/.persistent/mesh_peers.json`, e.g. `{"ws-home-assistant": "http://10.244.x.y:52432"}`.)*

### 2. Install `plugins/mesh` in Each Sibling Container
Copy `plugins/mesh/` to `~/.gemini/config/plugins/mesh` (or symlink it if the repo is mounted), then drop the same `MESH_SHARED_SECRET=<value>` into `/workspaces/.persistent/secrets.env` (mode `0600`) on each participating container.

### 3. Customize Local `sidecar.json` Sentinel Permissions per Container
Each container owns its own `sidecars/daemon/sidecar.json` `agent_permissions`.
- On `ws-personal`, inbound peer tasks default to **strictly read-only** access (`read_file(/workspaces/assistant)`, read-only `memory/cli.py`, and `mesh_peers/peer_reply`).
- On a coding container like `ws-home-assistant`, grant its own workspace URI and whatever read/test commands you want sibling agents to invoke (for example `read_file(/workspaces/core)`, `command(git -C /workspaces/core status)`, `command(pytest ...)`, `mcp(mesh_peers/peer_reply)`).

## Local Smoke Check

```bash
python3 /home/vscode/.gemini/config/plugins/mesh/sidecars/daemon/daemon.py --check
```
