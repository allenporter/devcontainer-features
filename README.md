# Custom DevContainer Features

Repository for custom DevContainer Features published to the internal Zot OCI registry (`registry.k8s.mrv.thebends.org`).

---

## 🚀 Available Features

### 1. `antigravity-remote-control` (`v1.10.1`)
Installs the Google Antigravity `language_server` (extracted from the upstream `.deb`), native `agy` CLI, local `HostBridgeService` (`127.0.0.1:52423`) for UI-triggered updates, `agy-upgrade` for persistent in-place upgrades stored in `/workspaces/.persistent/bin`, headless `xdg-open` OAuth URL capture, and automatic Web Hub onboarding, Remote Control reconciliation, and token synchronization via `start-antigravity`.

It also bundles two zero-daemon peer-mesh & self-improvement plugins:
- **[`engineering-memory`](src/antigravity-remote-control/plugins/engineering-memory/README.md)** (`agy-memory`): Builder-side bounded domain memory (`DOMAIN.md` <= 4096B), SIM/GUARD/RHE/PAWL self-improvement ledger (`sim.json`), and evidence-gated Builder Sleep-Time (`sleep-brief`), exposed solely via Sentinel `command(agy-memory)` on `MESH_PROFILE=builder`.
- **[`mesh`](src/antigravity-remote-control/plugins/mesh/README.md)**: Authenticated peer discovery, Agent Card telemetry (`/.well-known/agent.json`), and `MESH_PROFILE` (`vault` vs. `builder`) sidecar sandboxing.

#### Usage in `.devcontainer/devcontainer.json`:

```json
{
  "name": "My Workspace",
  "image": "mcr.microsoft.com/devcontainers/python:3.14-bookworm",
  "features": {
    "registry.k8s.mrv.thebends.org/devcontainers/antigravity-remote-control:1": {
      "enableRemoteControl": true,
      "enableLocalInterface": true,
      "hostname": "my-workspace"
    }
  },
  "postStartCommand": "/usr/local/bin/start-antigravity"
}
```

#### Feature Options & Runtime Overrides:

| Option | Default | Runtime Env Override | Description |
| :--- | :--- | :--- | :--- |
| `version` | `"latest"` | — | Target `language_server` engine version installed at image build time |
| `enableRemoteControl` | `true` | `ANTIGRAVITY_ENABLE_REMOTE_CONTROL` | Reconciles `userSettings.remoteControlEnabled` in `~/.gemini/config/config.json` (including post-start on fresh PVCs) |
| `enableLocalInterface` | `true` | `ANTIGRAVITY_ENABLE_LOCAL_INTERFACE` | Binds the local Web Hub server to ports `52424` (HTTP) / `52425` (HTTPS); when `false`, uses ephemeral loopback ports |
| `hostname` | `""` | `ANTIGRAVITY_HOSTNAME` | Sets `userSettings.remoteControlHostname` and `cliRemoteControlHostname` in `~/.gemini/config/config.json` |
| `gitUserName` | `""` | `ANTIGRAVITY_GIT_USER_NAME` (or `GIT_USER_NAME` / `GIT_AUTHOR_NAME`) | Optional default git `user.name` persisted to `~/.config/git/config` when unset |
| `gitUserEmail` | `""` | `ANTIGRAVITY_GIT_USER_EMAIL` (or `GIT_USER_EMAIL` / `GIT_AUTHOR_EMAIL`) | Optional default git `user.email` persisted to `~/.config/git/config` when unset |

#### In-Place Persistent Upgrades (`agy-upgrade`):
```bash
agy-upgrade --check    # Compare running, staged, and upstream versions
agy-upgrade --stage    # Download & stage latest binaries to /workspaces/.persistent/bin without restarting
agy-upgrade --restart  # Stage latest binaries and gracefully restart language_server
```

---

## 🔑 Authentication & Remote Control Workflow

### Option A: Web Hub browser OAuth via `bin/agy-auth` (recommended for remote pods)
Because `language_server` (`v2.43.1`) binds an ephemeral `127.0.0.1:0` callback port with no CLI flag to pin a static port, click **Sign In** in your remote Web Hub UI and then run:
```bash
./bin/agy-auth <workspace-or-deployment>
```
`bin/agy-auth` queries `LanguageServerService/GetLoginSession` inside the pod via `kubectl exec`, automatically port-forwards the ephemeral loopback callback port until `HasAuthToken` reports authenticated, tears down the port-forward, and syncs Web Hub onboarding state via `JetboxWriteState`.

If the callback port is already in use locally (or you prefer no port-forwarding), use auth-code mode:
```bash
./bin/agy-auth <workspace-or-deployment> --mode auth-code
```
Auth-code mode calls `SwitchLoginToAuthCode` (`{"openBrowser": false}`), prints the sign-in URL, submits your pasted code (or full redirect URL) via `SubmitLoginAuthCode`, and syncs onboarding state.

### Option B: CLI authentication (`agy` + `start-antigravity`)
1. **Authenticate via the CLI inside the container**:
   Launch `agy` interactively, open the printed Google OAuth URL in your browser, paste the verification code back, and exit (`Ctrl+D` twice or `/exit`):
   ```bash
   kubectl exec -it -n devcontainers deployment/<workspace> -c workspace -- agy
   ```
2. **Sync Token, Complete Onboarding & Reconcile Remote Control (`start-antigravity`)**:
   `start-antigravity` detects both `~/.gemini/antigravity/antigravity-oauth-token` and Web Hub `gnome-keyring` logins (via `LanguageServerService/HasAuthToken`), marks Web Hub onboarding complete with container-incompatible terminal sandbox disabled on fresh setups, and reconciles `remoteControlEnabled` / `remoteControlHostname` into `~/.gemini/config/config.json` post-start even on brand-new PVCs:
   ```bash
   kubectl exec -n devcontainers deployment/<workspace> -c workspace -- start-antigravity
   ```

> **Important — Do NOT run `agy remote-control start` on Web Hub containers:**
> Running `agy remote-control start` launches a separate server (`agy remote-control serve`) backed by `~/.gemini/antigravity-cli/` instead of the Web Hub `language_server` backed by `~/.gemini/antigravity/`. `start-antigravity` stops any duplicate `agy remote-control serve` daemon automatically when Web Hub Remote Control is enabled.

---

## 📦 Publishing Updates to Zot Registry

To publish feature updates to the Zot OCI registry:

```bash
npx @devcontainers/cli features publish ./src/antigravity-remote-control \
  --registry registry.k8s.mrv.thebends.org \
  --namespace devcontainers
```
