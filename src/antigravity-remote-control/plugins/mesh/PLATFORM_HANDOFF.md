# `ws-platform` Handoff: Rolling Out `AGY Peer Mesh` (`v0.2.1`)

This document specifies how `ws-platform` takes canonical ownership of `plugins/mesh` (`v0.2.1`) from `ws-personal` (`/workspaces/assistant/plugins/mesh`) and deploys it uniformly across all `ws-*` Kubernetes devcontainers (`ws-personal`, `ws-home-assistant`, `ws-home-assistant-llm`, `ws-home-assistant-llm-gpu`, `ws-home-automation`, `ws-calendar`, `ws-platform`) via **`devcontainer-features`** and **`k8s-gitops`**.

---

## 1. Architecture & Why It Splits Cleanly Across Both Repos

- **Zero External Dependencies**: `plugins/mesh/` uses pure Python 3 stdlib (`lib/`, `server/mesh_mcp.py`, `sidecars/daemon/daemon.py`, `scripts/render_sidecar.py`). It has **zero** imports from `/workspaces/assistant`.
- **`devcontainer-features` (`antigravity` feature)** owns:
  1. Shipping the canonical plugin files in the container image at `/usr/local/share/antigravity/plugins/mesh`.
  2. Reconciling those files into `~/.gemini/config/plugins/mesh` during `start-antigravity` and running `scripts/render_sidecar.py` to generate each pod's workspace-scoped `sidecars/daemon/sidecar.json` idempotently.
- **`k8s-gitops` (`devcontainers` namespace in Flux)** owns:
  1. Exposing `agy-mesh` (`TCP 52432`) on all `ws-*` `Service` manifests so `WS_*_SERVICE_HOST` / `ws-<name>.devcontainers.svc.cluster.local:52432` resolves cluster-wide.
  2. Injecting one shared `MESH_SHARED_SECRET` from a single SOPS-encrypted Kubernetes `Secret` into every `ws-*` pod's environment (which `v0.2.1` prioritizes over any stale local `secrets.env` token).
  3. Restricting `TCP 52432` ingress strictly to pods inside `namespace: devcontainers` via `NetworkPolicy`.

---

## 2. Part A — `devcontainer-features` Changes

### A1. Bundle `plugins/mesh` in the `antigravity` Feature (`install.sh`)
Copy `/workspaces/assistant/plugins/mesh/` into the `antigravity` feature directory (e.g. `src/antigravity/plugins/mesh/`) and install it during image build:

```bash
# Inside src/antigravity/install.sh
mkdir -p /usr/local/share/antigravity/plugins/mesh
cp -a "$(dirname "$0")/plugins/mesh/." /usr/local/share/antigravity/plugins/mesh/
chmod -R a+rX /usr/local/share/antigravity/plugins/mesh
chmod 755 \
  /usr/local/share/antigravity/plugins/mesh/server/mesh_mcp.py \
  /usr/local/share/antigravity/plugins/mesh/sidecars/daemon/daemon.py \
  /usr/local/share/antigravity/plugins/mesh/scripts/render_sidecar.py
```

### A2. Reconcile & Render `sidecar.json` in `start-antigravity`
Add this block to `start-antigravity` **before** launching `language_server --standalone ... --enable_sidecars`:

```bash
# Reconcile canonical AGY Peer Mesh plugin unless ~/.gemini/config/plugins/mesh is a dev symlink
MESH_IMAGE_DIR="/usr/local/share/antigravity/plugins/mesh"
MESH_RUNTIME_DIR="${HOME}/.gemini/config/plugins/mesh"
if [ -d "${MESH_IMAGE_DIR}" ] && [ ! -L "${MESH_RUNTIME_DIR}" ]; then
    mkdir -p "${MESH_RUNTIME_DIR}"
    for item in plugin.json mcp_config.json README.md assets lib scripts server skills; do
        if [ -e "${MESH_IMAGE_DIR}/${item}" ]; then
            rm -rf "${MESH_RUNTIME_DIR:?}/${item}"
            cp -a "${MESH_IMAGE_DIR}/${item}" "${MESH_RUNTIME_DIR}/${item}"
        fi
    done
    mkdir -p "${MESH_RUNTIME_DIR}/sidecars/daemon"
    cp -af "${MESH_IMAGE_DIR}/sidecars/daemon/daemon.py" "${MESH_RUNTIME_DIR}/sidecars/daemon/daemon.py"
    chmod 755 "${MESH_RUNTIME_DIR}/sidecars/daemon/daemon.py" "${MESH_RUNTIME_DIR}/server/mesh_mcp.py"

    # Idempotently render container-scoped sidecar.json (only writes when JSON changes,
    # preserving Antigravity's one-time UI sidecar permission approval across pod restarts)
    python3 "${MESH_RUNTIME_DIR}/scripts/render_sidecar.py" \
        --plugin-dir "${MESH_RUNTIME_DIR}" \
        --workspaces-root /workspaces \
        --grants-file /workspaces/.persistent/mesh-grants.json >/dev/null 2>&1 || true
fi
```

### A3. Per-Container Sentinel Customization (`/workspaces/.persistent/mesh-grants.json`)
By default, `render_sidecar.py` grants inbound peer delegations **strictly read-only** access to every mounted `/workspaces/<repo>` directory plus `mcp(mesh_peers/peer_reply)`, `mcp(mesh_peers/peer_list)`, and `mcp(mesh_peers/peer_status)`.

To allow safe test/git commands on a specific container (surviving image rebuilds), drop `/workspaces/.persistent/mesh-grants.json` on that container's PVC:

```json
{
  "extra_access_grants": [
    "command(git -C /workspaces/core status)",
    "command(git -C /workspaces/core diff)",
    "command(pytest tests/components)"
  ],
  "env": {
    "MESH_ALLOWED_MODELS": "flash,flash_lite,pro"
  }
}
```

---

## 3. Part B — `k8s-gitops` (Flux) Changes in `namespace: devcontainers`

### B1. Shared Secret (`agy-mesh-secret.sops.yaml`)
Generate a random 32-byte token (`openssl rand -base64 32`), encrypt with SOPS, and commit to the `devcontainers` kustomization:

```yaml
apiVersion: v1
kind: Secret
metadata:
  name: agy-mesh-secret
  namespace: devcontainers
type: Opaque
stringData:
  MESH_SHARED_SECRET: "<sops-encrypted-32-byte-token>"
```

### B2. Inject `MESH_SHARED_SECRET` & Container Port on `ws-*` Workloads
In the HelmRelease / Deployment / StatefulSet template shared by `ws-*` devcontainers:

```yaml
env:
  - name: MESH_SHARED_SECRET
    valueFrom:
      secretKeyRef:
        name: agy-mesh-secret
        key: MESH_SHARED_SECRET
ports:
  - name: agy-mesh
    containerPort: 52432
    protocol: TCP
```

*(Note: `plugins/mesh` `v0.2.1` gives explicit `os.environ["MESH_SHARED_SECRET"]` precedence over `/workspaces/.persistent/secrets.env`, so pods that previously auto-generated a local token will seamlessly switch to the cluster secret without manual PVC cleanup.)*

### B3. Expose Port `52432` on `ws-*` Kubernetes Services
Add `agy-mesh` alongside `ssh` (`22`) and `antigravity-http` (`52425`):

```yaml
ports:
  - name: ssh
    port: 22
    targetPort: 22
    protocol: TCP
  - name: antigravity-http
    port: 52425
    targetPort: 52425
    protocol: TCP
  - name: agy-mesh
    port: 52432
    targetPort: 52432
    protocol: TCP
```

### B4. Namespace-Scoped `NetworkPolicy` (Check Existing Ingress Policies First!)
> **CRITICAL KUBERNETES NETWORKPOLICY GUARDRAIL**: In Kubernetes, attaching *any* `Ingress` `NetworkPolicy` to `podSelector: {}` switches those pods to **default-deny for all unlisted ports** (which will lock out SSH `:22` and Antigravity Hub `:41031` / `:52425` if no existing `NetworkPolicy` explicitly permits them!).
> - Inspect existing `NetworkPolicy` manifests in `k8s-gitops` for `namespace: devcontainers` first.
> - If `devcontainers` already enforces `Ingress` `NetworkPolicy` rules, add an ingress rule allowing `TCP 52432` strictly from `podSelector: {}` (same namespace).
> - If `devcontainers` currently has **no** `NetworkPolicy`, either omit the `NetworkPolicy` or explicitly allow your existing ingress sources for `22`, `41031`, and `52425` alongside same-namespace `52432` (and verify with `flux-local` before applying).

Example rule fragment to merge into an existing `devcontainers` `Ingress` policy:

```yaml
  ingress:
    - from:
        - podSelector: {}
      ports:
        - protocol: TCP
          port: 52432
```

---

## 4. Verification & Post-Deploy Checklist

1. **Validate manifest in CI / locally**:
   ```bash
   agy plugin validate /usr/local/share/antigravity/plugins/mesh --strict --json
   python3 /home/vscode/.gemini/config/plugins/mesh/sidecars/daemon/daemon.py --check
   ```
2. **One-Time UI Approval per Participating Container**:
   - Because `sidecar.json` requests `workspace_uris` and `access_grants`, Antigravity's sidecar permission gate keeps `mesh` disabled on initial install until approved once in the Hub UI (`customization://mesh` -> toggle **AGY Peer Mesh** on).
3. **End-to-End Smoke Test**:
   - Confirm liveness: `curl -sS http://127.0.0.1:52432/healthz` -> `{"status": "ok", "peer": "ws-platform", "version": "0.2.1", ...}`
   - In Antigravity chat on `ws-platform` or `ws-personal`, ask: *"Call `peer_list` on `mesh_peers` and show all online sibling devcontainers, then delegate a read-only branch status check to `ws-home-assistant`."*
4. **Retiring the Prototype Copy on `ws-personal`**:
   - Once the new image is deployed to `ws-personal`, copy `ws-personal`'s 3 `memory/cli.py` read grants into `/workspaces/.persistent/mesh-grants.json`, remove the `~/.gemini/config/plugins/mesh` symlink, and re-run `start-antigravity` so `ws-personal` consumes the same `devcontainer-features` image copy as every sibling container.
