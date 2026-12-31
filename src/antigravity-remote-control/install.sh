#!/bin/bash
set -e

# Capture feature directory BEFORE any `cd` calls (devcontainer CLI invokes `./install.sh`)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FEATURE_VERSION=$(sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "${SCRIPT_DIR}/devcontainer-feature.json" | head -n 1)
FEATURE_VERSION="${FEATURE_VERSION:-0.0.0}"

echo "======================================================="
echo " Installing Antigravity Remote Control & Hub (v${FEATURE_VERSION})"
echo "  (Language Server + Native agy CLI + Self-Updater)"
echo "======================================================="

export DEBIAN_FRONTEND=noninteractive
apt-get update && apt-get install -y --no-install-recommends \
    dbus-x11 gnome-keyring libsecret-1-0 curl ca-certificates jq git psmisc python3
rm -rf /var/lib/apt/lists/*

git config --system --add safe.directory "*" || true

# Disable Microsoft's dummy systemctl shim if present so agy remote-control uses its native container fallback
if [ -f /usr/local/bin/systemctl ] && grep -q "is not running in this container" /usr/local/bin/systemctl 2>/dev/null; then
    mv /usr/local/bin/systemctl /usr/local/bin/systemctl.devcontainer-shim.bak || true
fi

# 1. Fetch latest Linux x86_64 package URL and extract language_server
MANIFEST_URL="https://antigravity-hub-auto-updater-974169037036.us-central1.run.app/manifest/latest-x64-linux.yml"
MANIFEST_CONTENT=$(curl -sSL "$MANIFEST_URL")
DEB_URL=$(echo "$MANIFEST_CONTENT" | grep -oE 'https://[^[:space:]]+Antigravity\.deb' | head -n 1 || true)
APPIMAGE_URL=$(echo "$MANIFEST_CONTENT" | grep -oE 'https://[^[:space:]]+Antigravity\.AppImage' | head -n 1 || true)
STABLE_VERSION=$(echo "$MANIFEST_CONTENT" | grep -i '^version:' | head -n 1 | awk '{print $2}' | tr -d '"' | tr -d "'")

REQUESTED_VERSION="${VERSION:-${version:-"latest"}}"
if [ "$REQUESTED_VERSION" = "latest" ] || [ -z "$REQUESTED_VERSION" ]; then
    TARGET_VERSION="$STABLE_VERSION"
else
    TARGET_VERSION="$REQUESTED_VERSION"
fi

if [ -z "$TARGET_VERSION" ]; then
    TARGET_VERSION="2.24.0"
fi

mkdir -p /etc/antigravity
echo "$TARGET_VERSION" > /etc/antigravity/version
echo "$FEATURE_VERSION" > /etc/antigravity/feature-version

# Persist DevContainer feature options for start-antigravity.
# Guard against bash's built-in $HOSTNAME (container build ID) when hostname option is omitted.
ENABLE_REMOTE_CONTROL="${ENABLEREMOTECONTROL:-${enableremotecontrol:-"true"}}"
ENABLE_LOCAL_INTERFACE="${ENABLELOCALINTERFACE:-${enablelocalinterface:-"true"}}"
GIT_USER_NAME_OPT="${GITUSERNAME:-${gitusername:-""}}"
GIT_USER_EMAIL_OPT="${GITUSEREMAIL:-${gituseremail:-""}}"
CUSTOM_HOSTNAME=""
if [ -f "${SCRIPT_DIR}/devcontainer-features.env" ] && grep -q '^HOSTNAME=' "${SCRIPT_DIR}/devcontainer-features.env" 2>/dev/null; then
    CUSTOM_HOSTNAME="${HOSTNAME:-}"
elif [ -f ./devcontainer-features.env ] && grep -q '^HOSTNAME=' ./devcontainer-features.env 2>/dev/null; then
    CUSTOM_HOSTNAME="${HOSTNAME:-}"
elif [ -n "${hostname:-}" ]; then
    CUSTOM_HOSTNAME="${hostname}"
elif [ -n "${HOSTNAME:-}" ] && [ "${HOSTNAME}" != "$(uname -n)" ]; then
    CUSTOM_HOSTNAME="${HOSTNAME}"
fi

cat << EOF > /etc/antigravity/options.env
ENABLE_REMOTE_CONTROL=$(printf '%q' "${ENABLE_REMOTE_CONTROL}")
ENABLE_LOCAL_INTERFACE=$(printf '%q' "${ENABLE_LOCAL_INTERFACE}")
CUSTOM_HOSTNAME=$(printf '%q' "${CUSTOM_HOSTNAME}")
ANTIGRAVITY_GIT_USER_NAME=$(printf '%q' "${GIT_USER_NAME_OPT}")
ANTIGRAVITY_GIT_USER_EMAIL=$(printf '%q' "${GIT_USER_EMAIL_OPT}")
EOF
chmod 644 /etc/antigravity/options.env

TMP_DIR=$(mktemp -d)
cd "$TMP_DIR"
if [ -n "$DEB_URL" ]; then
    echo "Downloading Antigravity language_server (v${TARGET_VERSION}) from: ${DEB_URL}"
    curl -sSL -o antigravity.deb "$DEB_URL"
    dpkg-deb -x antigravity.deb extract
    cp extract/opt/Antigravity/resources/bin/language_server /usr/local/bin/language_server
else
    echo "Downloading Antigravity language_server (v${TARGET_VERSION}) from: ${APPIMAGE_URL}"
    curl -sSL -o Antigravity.AppImage "$APPIMAGE_URL"
    chmod +x Antigravity.AppImage
    ./Antigravity.AppImage --appimage-extract >/dev/null 2>&1
    cp squashfs-root/resources/bin/language_server /usr/local/bin/language_server
fi
chmod 755 /usr/local/bin/language_server
cd / && rm -rf "$TMP_DIR"

# 2. Install official Google Antigravity CLI (agy)
echo "Installing official Google Antigravity CLI (agy)..."
curl -fsSL https://antigravity.google/cli/install.sh | bash -s -- --dir /usr/local/bin
ln -sf /usr/local/bin/agy /usr/local/bin/antigravity || true
chmod 775 /usr/local/bin/agy || true
chgrp vscode /usr/local/bin 2>/dev/null || true
chmod 775 /usr/local/bin 2>/dev/null || true

# 3. Install agy-upgrade CLI tool for on-demand staging & persistent upgrades
cat << 'EOF' > /usr/local/bin/agy-upgrade
#!/bin/bash
set -euo pipefail

PERSISTENT_BIN="/workspaces/.persistent/bin"
VERSION_FILE="${PERSISTENT_BIN}/version"
ETC_VERSION_FILE="/etc/antigravity/version"
MANIFEST_URL="https://antigravity-hub-auto-updater-974169037036.us-central1.run.app/manifest/latest-x64-linux.yml"

MODE="restart"
FORCE=0
TARGET_VERSION=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --check|-c)
            MODE="check"
            shift
            ;;
        --stage|-s)
            MODE="stage"
            shift
            ;;
        --restart|-r)
            MODE="restart"
            shift
            ;;
        --force|-f)
            FORCE=1
            shift
            ;;
        --version|-v)
            TARGET_VERSION="$2"
            shift 2
            ;;
        --help|-h)
            echo "Usage: agy-upgrade [--check | --stage | --restart] [--force]"
            echo "  --check    Check current vs upstream versions without modifying anything"
            echo "  --stage    Download and stage latest binaries in ${PERSISTENT_BIN} without restarting"
            echo "  --restart  Stage latest binaries and gracefully restart language_server (default)"
            echo "  --force    Re-download even if version matches"
            exit 0
            ;;
        *)
            echo "Unknown option: $1" >&2
            exit 1
            ;;
    esac
done

mkdir -p "${PERSISTENT_BIN}"

CURRENT_VERSION="unknown"
if [[ -f "${VERSION_FILE}" ]]; then
    CURRENT_VERSION=$(tr -d '[:space:]' < "${VERSION_FILE}")
elif [[ -f "${ETC_VERSION_FILE}" ]]; then
    CURRENT_VERSION=$(tr -d '[:space:]' < "${ETC_VERSION_FILE}")
fi

RUNNING_VERSION=$(ps -eo args | grep -oE 'language_server.*--override_ide_version [^ ]+' | awk '{print $NF}' | head -n 1 || true)
if [[ -z "${RUNNING_VERSION}" ]]; then
    RUNNING_VERSION="${CURRENT_VERSION}"
fi

CURRENT_CLI_VERSION=$("${PERSISTENT_BIN}/agy" --version 2>/dev/null || /usr/local/bin/agy --version 2>/dev/null || echo "unknown")

MANIFEST_CONTENT=$(curl -fsSL "${MANIFEST_URL}")
LATEST_VERSION=$(echo "${MANIFEST_CONTENT}" | grep -i '^version:' | head -n 1 | awk '{print $2}' | tr -d '"' | tr -d "'" | tr -d '[:space:]')
DEB_URL=$(echo "${MANIFEST_CONTENT}" | grep -oE 'https://[^[:space:]]+Antigravity\.deb' | head -n 1 || true)
APPIMAGE_URL=$(echo "${MANIFEST_CONTENT}" | grep -oE 'https://[^[:space:]]+Antigravity\.AppImage' | head -n 1 || true)

if [[ -n "${TARGET_VERSION}" && "${TARGET_VERSION}" != "latest" ]]; then
    LATEST_VERSION="${TARGET_VERSION}"
fi

echo "Antigravity Engine : running=${RUNNING_VERSION}, staged=${CURRENT_VERSION}, upstream=${LATEST_VERSION}"
echo "Antigravity CLI    : installed=${CURRENT_CLI_VERSION}"

if [[ "${MODE}" == "check" ]]; then
    if [[ "${RUNNING_VERSION}" != "${LATEST_VERSION}" ]]; then
        echo "Update available: ${RUNNING_VERSION} -> ${LATEST_VERSION}"
    else
        echo "Antigravity Engine is up to date (${RUNNING_VERSION})."
    fi
    exit 0
fi

# 1. Update language_server if needed or forced
if [[ "${CURRENT_VERSION}" != "${LATEST_VERSION}" || "${FORCE}" -eq 1 || ! -x "${PERSISTENT_BIN}/language_server" ]]; then
    echo "⟳ Downloading Antigravity Engine v${LATEST_VERSION}..."
    TMP_DIR=$(mktemp -d)
    trap 'rm -rf "${TMP_DIR}"' EXIT

    if [[ -n "${DEB_URL}" ]]; then
        curl -fsSL -o "${TMP_DIR}/antigravity.deb" "${DEB_URL}"
        dpkg-deb -x "${TMP_DIR}/antigravity.deb" "${TMP_DIR}/extract"
        EXTRACTED_BIN="${TMP_DIR}/extract/opt/Antigravity/resources/bin/language_server"
    elif [[ -n "${APPIMAGE_URL}" ]]; then
        curl -fsSL -o "${TMP_DIR}/Antigravity.AppImage" "${APPIMAGE_URL}"
        chmod +x "${TMP_DIR}/Antigravity.AppImage"
        (cd "${TMP_DIR}" && ./Antigravity.AppImage --appimage-extract >/dev/null 2>&1)
        EXTRACTED_BIN="${TMP_DIR}/squashfs-root/resources/bin/language_server"
    else
        echo "Error: Could not find package URL in manifest" >&2
        exit 1
    fi

    if [[ ! -f "${EXTRACTED_BIN}" ]]; then
        echo "Error: Extracted language_server binary not found" >&2
        exit 1
    fi

    install -m 755 "${EXTRACTED_BIN}" "${PERSISTENT_BIN}/language_server.new"
    mv -f "${PERSISTENT_BIN}/language_server.new" "${PERSISTENT_BIN}/language_server"
    echo "${LATEST_VERSION}" > "${VERSION_FILE}"
    sudo mkdir -p /etc/antigravity 2>/dev/null || true
    echo "${LATEST_VERSION}" | sudo tee "${ETC_VERSION_FILE}" >/dev/null 2>&1 || true
    echo "✓ Staged Antigravity Engine v${LATEST_VERSION} in ${PERSISTENT_BIN}/language_server"
else
    echo "✓ Antigravity Engine v${LATEST_VERSION} already staged in ${PERSISTENT_BIN}/language_server"
fi

# 2. Update agy CLI in persistent bin
if [[ ! -x "${PERSISTENT_BIN}/agy" ]]; then
    if [[ -x /usr/local/bin/agy ]]; then
        cp -f /usr/local/bin/agy "${PERSISTENT_BIN}/agy.new" && mv -f "${PERSISTENT_BIN}/agy.new" "${PERSISTENT_BIN}/agy"
        chmod 755 "${PERSISTENT_BIN}/agy"
    else
        curl -fsSL https://antigravity.google/cli/install.sh | bash -s -- --dir "${PERSISTENT_BIN}"
    fi
fi

echo "⟳ Checking agy CLI for updates..."
"${PERSISTENT_BIN}/agy" update || true

# Ensure symlinks in /usr/local/bin point to persistent binaries
sudo ln -sfn "${PERSISTENT_BIN}/language_server" /usr/local/bin/language_server 2>/dev/null || ln -sfn "${PERSISTENT_BIN}/language_server" /usr/local/bin/language_server || true
sudo ln -sfn "${PERSISTENT_BIN}/agy" /usr/local/bin/agy 2>/dev/null || ln -sfn "${PERSISTENT_BIN}/agy" /usr/local/bin/agy || true
sudo ln -sfn /usr/local/bin/agy /usr/local/bin/antigravity 2>/dev/null || ln -sfn /usr/local/bin/agy /usr/local/bin/antigravity || true
sudo ln -sfn "${PERSISTENT_BIN}/agy-upgrade" /usr/local/bin/agy-upgrade 2>/dev/null || ln -sfn "${PERSISTENT_BIN}/agy-upgrade" /usr/local/bin/agy-upgrade || true

if [[ "${MODE}" == "stage" ]]; then
    echo "✓ Binaries staged. Run 'start-antigravity' or 'agy-upgrade --restart' when ready to switch."
    exit 0
fi

echo "⟳ Restarting Antigravity daemon..."
exec /usr/local/bin/start-antigravity
EOF
chmod 755 /usr/local/bin/agy-upgrade

# 4. Install antigravity-host-bridge daemon for native HostBridgeService (GetUpdateStatus / ApplyUpdate)
cat << 'EOF' > /usr/local/bin/antigravity-host-bridge
#!/usr/bin/env python3
"""Local HostBridgeService daemon for Antigravity in Kubernetes DevContainers."""

import http.server
import os
import re
import subprocess
import time
import urllib.request

PORT = int(os.environ.get("HOST_BRIDGE_PORT", "52423"))
TOKEN = os.environ.get("HOST_BRIDGE_TOKEN", "devcontainer-host-bridge-secret")
MANIFEST_URL = "https://antigravity-hub-auto-updater-974169037036.us-central1.run.app/manifest/latest-x64-linux.yml"
VERSION_PATHS = ["/workspaces/.persistent/bin/version", "/etc/antigravity/version"]
CACHE_TTL_SECONDS = 900

_cache = {"latest_version": "", "fetched_at": 0.0}


def parse_version(v: str) -> tuple[int, ...]:
    parts = re.findall(r"\d+", v or "")
    return tuple(int(x) for x in parts) if parts else (0,)


def get_current_version() -> str:
    for p in VERSION_PATHS:
        try:
            with open(p, "r", encoding="utf-8") as f:
                val = f.read().strip()
                if val:
                    return val
        except OSError:
            pass
    return "0.0.0"


def get_latest_version() -> str:
    now = time.time()
    if _cache["latest_version"] and (now - _cache["fetched_at"] < CACHE_TTL_SECONDS):
        return _cache["latest_version"]
    try:
        req = urllib.request.Request(MANIFEST_URL, headers={"User-Agent": "antigravity-host-bridge/1.0"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            body = resp.read().decode("utf-8", "ignore")
        for line in body.splitlines():
            if line.lower().startswith("version:"):
                ver = line.split(":", 1)[1].strip().strip("'\"")
                if ver:
                    _cache["latest_version"] = ver
                    _cache["fetched_at"] = now
                    return ver
    except Exception:
        pass
    return _cache["latest_version"] or get_current_version()


def encode_varint(val: int) -> bytes:
    out = bytearray()
    while val > 0x7F:
        out.append((val & 0x7F) | 0x80)
        val >>= 7
    out.append(val & 0x7F)
    return bytes(out)


def encode_str(field_num: int, s: str) -> bytes:
    b = s.encode("utf-8")
    return encode_varint((field_num << 3) | 2) + encode_varint(len(b)) + b


def encode_bool(field_num: int, val: bool) -> bytes:
    return encode_varint((field_num << 3) | 0) + (b"\x01" if val else b"\x00")


class HostBridgeHandler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        auth = self.headers.get("Authorization", "")
        if TOKEN and auth != f"Bearer {TOKEN}":
            self.send_response(401)
            self.end_headers()
            return

        length = int(self.headers.get("Content-Length", "0"))
        if length > 0:
            self.rfile.read(length)

        if self.path.endswith("/GetUpdateStatus"):
            curr = get_current_version()
            latest = get_latest_version()
            avail = parse_version(latest) > parse_version(curr)
            inner = encode_str(1, curr) + encode_str(2, latest) + encode_bool(3, avail)
            payload = encode_varint((1 << 3) | 2) + encode_varint(len(inner)) + inner
        elif self.path.endswith("/ApplyUpdate"):
            _cache["fetched_at"] = 0.0
            upgrade_bin = "/workspaces/.persistent/bin/agy-upgrade"
            if not os.path.exists(upgrade_bin):
                upgrade_bin = "/usr/local/bin/agy-upgrade"
            with open("/tmp/agy-upgrade.log", "ab") as logf:
                subprocess.Popen(
                    [upgrade_bin, "--restart"],
                    stdout=logf,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            payload = encode_bool(1, True)
        else:
            payload = b""

        self.send_response(200)
        self.send_header("Content-Type", "application/proto")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    server = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), HostBridgeHandler)
    server.serve_forever()
EOF
chmod 755 /usr/local/bin/antigravity-host-bridge

# 4b. Install canonical AGY Peer Mesh plugin (fail closed if missing)
if [ ! -d "${SCRIPT_DIR}/plugins/mesh" ]; then
    echo "Error: vendored AGY Peer Mesh plugin not found at ${SCRIPT_DIR}/plugins/mesh" >&2
    exit 1
fi
echo "Installing AGY Peer Mesh plugin from ${SCRIPT_DIR}/plugins/mesh to /usr/local/share/antigravity/plugins/mesh..."
mkdir -p /usr/local/share/antigravity/plugins/mesh
cp -a "${SCRIPT_DIR}/plugins/mesh/." /usr/local/share/antigravity/plugins/mesh/
chmod -R a+rX /usr/local/share/antigravity/plugins/mesh
chmod 755 \
  /usr/local/share/antigravity/plugins/mesh/server/mesh_mcp.py \
  /usr/local/share/antigravity/plugins/mesh/sidecars/daemon/daemon.py \
  /usr/local/share/antigravity/plugins/mesh/scripts/render_sidecar.py

# 4b2. Install canonical AGY Engineering Memory plugin & agy-memory CLI (fail closed if missing)
if [ ! -d "${SCRIPT_DIR}/plugins/engineering-memory" ]; then
    echo "Error: vendored AGY Engineering Memory plugin not found at ${SCRIPT_DIR}/plugins/engineering-memory" >&2
    exit 1
fi
echo "Installing AGY Engineering Memory plugin from ${SCRIPT_DIR}/plugins/engineering-memory to /usr/local/share/antigravity/plugins/engineering-memory..."
mkdir -p /usr/local/share/antigravity/plugins/engineering-memory
cp -a "${SCRIPT_DIR}/plugins/engineering-memory/." /usr/local/share/antigravity/plugins/engineering-memory/
chmod -R a+rX /usr/local/share/antigravity/plugins/engineering-memory
chmod 755 /usr/local/share/antigravity/plugins/engineering-memory/bin/agy-memory
ln -sfn /usr/local/share/antigravity/plugins/engineering-memory/bin/agy-memory /usr/local/bin/agy-memory

# 4c. Install headless xdg-open OAuth URL capture handler
cat << 'EOF' > /usr/local/bin/xdg-open
#!/bin/bash
set -euo pipefail

# Delegate to the system xdg-open when a GUI display is available.
if [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] && [ -x /usr/bin/xdg-open ]; then
    exec /usr/bin/xdg-open "$@"
fi

URL="${1:-}"
case "${URL}" in
    https://*)
        ;;
    *)
        exit 0
        ;;
esac

# Strip any CR/LF control characters before logging.
URL=$(printf '%s' "${URL}" | tr -d '\r\n')

AGY_DATA_DIR="${HOME}/.gemini/antigravity"
mkdir -p "${AGY_DATA_DIR}"
umask 077
printf '%s\n' "${URL}" > "${AGY_DATA_DIR}/auth.url.tmp"
mv -f "${AGY_DATA_DIR}/auth.url.tmp" "${AGY_DATA_DIR}/auth.url"
printf 'AUTH_URL: %s\n' "${URL}" >> "${AGY_DATA_DIR}/auth_urls.log"

CALLBACK_PORT=$(printf '%s' "${URL}" | python3 -c '
import sys, urllib.parse
raw = sys.stdin.read().strip()
try:
    q = urllib.parse.parse_qs(urllib.parse.urlparse(raw).query)
    redir = (q.get("redirect_uri") or [""])[0]
    rp = urllib.parse.urlparse(redir)
    if rp.scheme == "http" and rp.hostname in ("localhost", "127.0.0.1", "::1") and rp.port:
        print(rp.port)
except Exception:
    pass
' 2>/dev/null || true)

echo "" >&2
echo "==========================================================================" >&2
if [ -n "${CALLBACK_PORT}" ]; then
    echo "ANTIGRAVITY OAUTH URL DETECTED (Callback Port: ${CALLBACK_PORT}):" >&2
else
    echo "ANTIGRAVITY OAUTH URL DETECTED:" >&2
fi
echo "${URL}" >&2
echo "Run 'bin/agy-auth <workspace>' (or '--mode auth-code') from your client." >&2
echo "==========================================================================" >&2
echo "" >&2
EOF
chmod 755 /usr/local/bin/xdg-open

# 5. Create start-antigravity Launcher
cat << 'EOF' > /usr/local/bin/start-antigravity
#!/bin/bash
set -e

PERSISTENT_BIN="/workspaces/.persistent/bin"
sudo chown vscode:vscode ~/.local ~/.local/share 2>/dev/null || true
mkdir -p ~/.local/share/keyrings ~/.gemini/antigravity ~/.gemini/antigravity-cli ~/.gemini/config ~/.local/bin "${PERSISTENT_BIN}"

# Disable inactive systemctl binaries in non-systemd containers so agy remote-control uses its native container fallback
if [ -f /usr/local/bin/systemctl ] && grep -q "is not running in this container" /usr/local/bin/systemctl 2>/dev/null; then
    sudo mv /usr/local/bin/systemctl /usr/local/bin/systemctl.devcontainer-shim.bak 2>/dev/null || true
fi
if [ ! -d /run/systemd/system ] && [ -f /usr/bin/systemctl ] && [ ! -L /usr/bin/systemctl ]; then
    sudo mv /usr/bin/systemctl /usr/bin/systemctl.systemd-inactive.bak 2>/dev/null || true
fi

# Make /usr/local/bin group-writable by vscode so agy update works without sudo
sudo chgrp vscode /usr/local/bin 2>/dev/null || true
sudo chmod 775 /usr/local/bin 2>/dev/null || true

# Reconcile feature helper scripts when container image feature-version advances
IMAGE_FEATURE_VER=$(cat /etc/antigravity/feature-version 2>/dev/null | tr -d '[:space:]' || echo "0.0.0")
PERSIST_FEATURE_VER=$(cat "${PERSISTENT_BIN}/feature-version" 2>/dev/null | tr -d '[:space:]' || echo "0.0.0")
HELPERS_UPDATED=0
if [ -n "${IMAGE_FEATURE_VER}" ] && [ "${IMAGE_FEATURE_VER}" != "0.0.0" ]; then
    HIGHEST_FEATURE_VER=$(printf '%s\n%s\n' "${IMAGE_FEATURE_VER}" "${PERSIST_FEATURE_VER}" | sort -V | tail -n 1)
    if [ "${HIGHEST_FEATURE_VER}" = "${IMAGE_FEATURE_VER}" ] && [ "${IMAGE_FEATURE_VER}" != "${PERSIST_FEATURE_VER}" ]; then
        for helper in agy-upgrade antigravity-host-bridge start-antigravity xdg-open; do
            if [ -f "/usr/local/bin/${helper}" ] && [ ! -L "/usr/local/bin/${helper}" ]; then
                cp -f "/usr/local/bin/${helper}" "${PERSISTENT_BIN}/${helper}.tmp" && mv -f "${PERSISTENT_BIN}/${helper}.tmp" "${PERSISTENT_BIN}/${helper}"
                chmod 755 "${PERSISTENT_BIN}/${helper}"
                HELPERS_UPDATED=1
            fi
        done
        echo "${IMAGE_FEATURE_VER}" > "${PERSISTENT_BIN}/feature-version"
        if [ "${HELPERS_UPDATED}" = "1" ] && [ -x "${PERSISTENT_BIN}/start-antigravity" ]; then
            pkill -f "antigravity-host-bridge" 2>/dev/null || true
            exec "${PERSISTENT_BIN}/start-antigravity" "$@"
        fi
    fi
fi

# Reconcile image binaries vs persistent binaries (newest version wins)
IMAGE_VER=$(cat /etc/antigravity/version 2>/dev/null | tr -d '[:space:]' || echo "0.0.0")
PERSIST_VER=$(cat "${PERSISTENT_BIN}/version" 2>/dev/null | tr -d '[:space:]' || echo "0.0.0")

if [ ! -x "${PERSISTENT_BIN}/language_server" ]; then
    if [ -f /usr/local/bin/language_server ]; then
        cp -f /usr/local/bin/language_server "${PERSISTENT_BIN}/language_server.tmp" && mv -f "${PERSISTENT_BIN}/language_server.tmp" "${PERSISTENT_BIN}/language_server"
        chmod 755 "${PERSISTENT_BIN}/language_server"
        echo "${IMAGE_VER}" > "${PERSISTENT_BIN}/version"
        PERSIST_VER="${IMAGE_VER}"
    fi
elif [ -f /usr/local/bin/language_server ] && [ ! -L /usr/local/bin/language_server ]; then
    HIGHEST_VER=$(printf '%s\n%s\n' "${IMAGE_VER}" "${PERSIST_VER}" | sort -V | tail -n 1)
    if [ "${HIGHEST_VER}" = "${IMAGE_VER}" ] && [ "${IMAGE_VER}" != "${PERSIST_VER}" ]; then
        cp -f /usr/local/bin/language_server "${PERSISTENT_BIN}/language_server.tmp" && mv -f "${PERSISTENT_BIN}/language_server.tmp" "${PERSISTENT_BIN}/language_server"
        chmod 755 "${PERSISTENT_BIN}/language_server"
        if [ -f /usr/local/bin/agy ] && [ ! -L /usr/local/bin/agy ]; then
            cp -f /usr/local/bin/agy "${PERSISTENT_BIN}/agy.tmp" && mv -f "${PERSISTENT_BIN}/agy.tmp" "${PERSISTENT_BIN}/agy"
            chmod 755 "${PERSISTENT_BIN}/agy"
        fi
        echo "${IMAGE_VER}" > "${PERSISTENT_BIN}/version"
        PERSIST_VER="${IMAGE_VER}"
    fi
fi

if [ ! -x "${PERSISTENT_BIN}/agy" ] && [ -f /usr/local/bin/agy ]; then
    cp -f /usr/local/bin/agy "${PERSISTENT_BIN}/agy.tmp" && mv -f "${PERSISTENT_BIN}/agy.tmp" "${PERSISTENT_BIN}/agy"
    chmod 755 "${PERSISTENT_BIN}/agy"
fi

for helper in agy-upgrade antigravity-host-bridge start-antigravity xdg-open; do
    if [ ! -x "${PERSISTENT_BIN}/${helper}" ] && [ -f "/usr/local/bin/${helper}" ]; then
        cp -f "/usr/local/bin/${helper}" "${PERSISTENT_BIN}/${helper}.tmp" && mv -f "${PERSISTENT_BIN}/${helper}.tmp" "${PERSISTENT_BIN}/${helper}"
        chmod 755 "${PERSISTENT_BIN}/${helper}"
    fi
done

# Ensure /etc/antigravity/version matches persistent version
if [ -n "${PERSIST_VER}" ] && [ "${PERSIST_VER}" != "0.0.0" ]; then
    sudo mkdir -p /etc/antigravity 2>/dev/null || true
    echo "${PERSIST_VER}" | sudo tee /etc/antigravity/version >/dev/null 2>&1 || true
fi

# Point /usr/local/bin symlinks at persistent binaries
for bin_name in language_server agy agy-upgrade antigravity-host-bridge start-antigravity xdg-open; do
    if [ -x "${PERSISTENT_BIN}/${bin_name}" ]; then
        ln -sfn "${PERSISTENT_BIN}/${bin_name}" "/usr/local/bin/${bin_name}" 2>/dev/null || sudo ln -sfn "${PERSISTENT_BIN}/${bin_name}" "/usr/local/bin/${bin_name}" || true
    fi
done
ln -sfn /usr/local/bin/agy /usr/local/bin/antigravity 2>/dev/null || sudo ln -sfn /usr/local/bin/agy /usr/local/bin/antigravity || true

# Sync tokens across components so CLI and Language Server share authentication
if [ -f ~/.gemini/antigravity-cli/antigravity-oauth-token ]; then
    ln -sf ~/.gemini/antigravity-cli/antigravity-oauth-token ~/.gemini/jetski-standalone-oauth-token
    ln -sf ~/.gemini/antigravity-cli/antigravity-oauth-token ~/.gemini/antigravity/antigravity-oauth-token
    ln -sf ~/.gemini/antigravity-cli/antigravity-oauth-token ~/.gemini/antigravity/jetski-standalone-oauth-token
elif [ -f ~/.gemini/jetski-standalone-oauth-token ]; then
    ln -sf ~/.gemini/jetski-standalone-oauth-token ~/.gemini/antigravity-cli/antigravity-oauth-token
    ln -sf ~/.gemini/jetski-standalone-oauth-token ~/.gemini/antigravity/antigravity-oauth-token
fi

if [ -z "$DBUS_SESSION_BUS_ADDRESS" ]; then
    eval $(dbus-launch --sh-syntax)
    export DBUS_SESSION_BUS_ADDRESS
fi

if ! pgrep -f gnome-keyring-daemon >/dev/null 2>&1; then
    eval $(echo "" | gnome-keyring-daemon --unlock --components=secrets 2>/dev/null || true)
    export GNOME_KEYRING_CONTROL
fi

# Ensure local HostBridgeService daemon is running on 127.0.0.1:52423
HOST_BRIDGE_BIN="${PERSISTENT_BIN}/antigravity-host-bridge"
if [ ! -x "${HOST_BRIDGE_BIN}" ]; then
    HOST_BRIDGE_BIN="/usr/local/bin/antigravity-host-bridge"
fi
if [ -x "${HOST_BRIDGE_BIN}" ] && ! (fuser 52423/tcp >/dev/null 2>&1 || ss -tln 2>/dev/null | grep -q ':52423 '); then
    nohup "${HOST_BRIDGE_BIN}" >/tmp/antigravity-host-bridge.log 2>&1 &
fi

# Reconcile canonical AGY Peer Mesh plugin unless ~/.gemini/config/plugins/mesh is a dev symlink
MESH_IMAGE_DIR="/usr/local/share/antigravity/plugins/mesh"
MESH_RUNTIME_DIR="${HOME}/.gemini/config/plugins/mesh"
if [ -d "${MESH_IMAGE_DIR}" ] && [ ! -L "${MESH_RUNTIME_DIR}" ]; then
    mkdir -p "${MESH_RUNTIME_DIR}"
    for item in plugin.json mcp_config.json README.md assets lib scripts server skills; do
        if [ -e "${MESH_IMAGE_DIR}/${item}" ] && [ ! -L "${MESH_RUNTIME_DIR}/${item}" ]; then
            rm -rf "${MESH_RUNTIME_DIR:?}/${item}"
            cp -a "${MESH_IMAGE_DIR}/${item}" "${MESH_RUNTIME_DIR}/${item}"
        fi
    done
    mkdir -p "${MESH_RUNTIME_DIR}/sidecars/daemon"
    cp -af "${MESH_IMAGE_DIR}/sidecars/daemon/daemon.py" "${MESH_RUNTIME_DIR}/sidecars/daemon/daemon.py"
    chmod 755 \
      "${MESH_RUNTIME_DIR}/sidecars/daemon/daemon.py" \
      "${MESH_RUNTIME_DIR}/server/mesh_mcp.py" \
      "${MESH_RUNTIME_DIR}/scripts/render_sidecar.py"

    # Idempotently render container-scoped sidecar.json (only writes when JSON changes,
    # preserving Antigravity's one-time UI sidecar permission approval across pod restarts)
    python3 "${MESH_RUNTIME_DIR}/scripts/render_sidecar.py" \
        --plugin-dir "${MESH_RUNTIME_DIR}" \
        --workspaces-root /workspaces \
        --grants-file /workspaces/.persistent/mesh-grants.json >/dev/null 2>&1 || true
fi

# Reconcile canonical AGY Engineering Memory plugin unless ~/.gemini/config/plugins/engineering-memory is a dev symlink
ENGMEM_IMAGE_DIR="${AGY_ENGMEM_IMAGE_DIR:-/usr/local/share/antigravity/plugins/engineering-memory}"
ENGMEM_RUNTIME_DIR="${HOME}/.gemini/config/plugins/engineering-memory"
if [ -d "${ENGMEM_IMAGE_DIR}" ] && [ ! -L "${ENGMEM_RUNTIME_DIR}" ]; then
    mkdir -p "${ENGMEM_RUNTIME_DIR}"
    for item in plugin.json README.md assets bin lib skills; do
        if [ -e "${ENGMEM_IMAGE_DIR}/${item}" ] && [ ! -L "${ENGMEM_RUNTIME_DIR}/${item}" ]; then
            rm -rf "${ENGMEM_RUNTIME_DIR:?}/${item}"
            cp -a "${ENGMEM_IMAGE_DIR}/${item}" "${ENGMEM_RUNTIME_DIR}/${item}"
        fi
    done
    chmod 755 "${ENGMEM_RUNTIME_DIR}/bin/agy-memory" 2>/dev/null || true
fi

# Idempotently initialize /workspaces/.persistent/engineering-memory (DOMAIN.md, sim.json) without clobbering
ENGMEM_STATE_DIR="${AGY_MEMORY_DIR:-/workspaces/.persistent/engineering-memory}"
if [ -n "${AGY_MEMORY_DIR:-}" ] || [ -d "/workspaces/.persistent" ] || [ -w "/workspaces" ]; then
    if [ -x "${ENGMEM_RUNTIME_DIR}/bin/agy-memory" ]; then
        python3 "${ENGMEM_RUNTIME_DIR}/bin/agy-memory" init --dir "${ENGMEM_STATE_DIR}" >/dev/null 2>&1 || true
    elif [ -x /usr/local/bin/agy-memory ]; then
        /usr/local/bin/agy-memory init --dir "${ENGMEM_STATE_DIR}" >/dev/null 2>&1 || true
    fi
fi

# Auto-load DOMAIN.md on builder containers via rules/AGENTS.md; keep vault containers clean
if [ "${MESH_PROFILE:-}" = "vault" ]; then
    rm -f "${ENGMEM_RUNTIME_DIR}/rules/AGENTS.md" && rmdir "${ENGMEM_RUNTIME_DIR}/rules" 2>/dev/null || true
elif [ -f "${ENGMEM_STATE_DIR}/DOMAIN.md" ]; then
    mkdir -p "${ENGMEM_RUNTIME_DIR}/rules"
    ln -sfn "${ENGMEM_STATE_DIR}/DOMAIN.md" "${ENGMEM_RUNTIME_DIR}/rules/AGENTS.md"
fi

# Graceful termination of old language_server to cleanly flush SQLite databases
OLD_PIDS=$(pgrep -f "language_server.*--standalone" || true)
if [ -n "$OLD_PIDS" ]; then
    echo "Stopping existing language_server (PID: $OLD_PIDS)..."
    kill -15 $OLD_PIDS 2>/dev/null || true
    for i in {1..10}; do
        if ! kill -0 $OLD_PIDS 2>/dev/null; then
            break
        fi
        sleep 0.5
    done
    if kill -0 $OLD_PIDS 2>/dev/null; then
        kill -9 $OLD_PIDS 2>/dev/null || true
        sleep 0.5
    fi
fi

# Load build-time feature options with optional runtime environment overrides
ENABLE_REMOTE_CONTROL="true"
ENABLE_LOCAL_INTERFACE="true"
CUSTOM_HOSTNAME=""
_RUNTIME_ANTIGRAVITY_GIT_USER_NAME="${ANTIGRAVITY_GIT_USER_NAME:-}"
_RUNTIME_ANTIGRAVITY_GIT_USER_EMAIL="${ANTIGRAVITY_GIT_USER_EMAIL:-}"
OPTIONS_ENV_FILE="${ANTIGRAVITY_OPTIONS_ENV:-/etc/antigravity/options.env}"
if [ -r "${OPTIONS_ENV_FILE}" ]; then
    # shellcheck disable=SC1090
    source "${OPTIONS_ENV_FILE}"
fi
if [ -n "${ANTIGRAVITY_ENABLE_REMOTE_CONTROL:-}" ]; then
    ENABLE_REMOTE_CONTROL="${ANTIGRAVITY_ENABLE_REMOTE_CONTROL}"
fi
if [ -n "${ANTIGRAVITY_ENABLE_LOCAL_INTERFACE:-}" ]; then
    ENABLE_LOCAL_INTERFACE="${ANTIGRAVITY_ENABLE_LOCAL_INTERFACE}"
fi
if [ -n "${ANTIGRAVITY_HOSTNAME:-}" ]; then
    CUSTOM_HOSTNAME="${ANTIGRAVITY_HOSTNAME}"
fi
if [ -n "${_RUNTIME_ANTIGRAVITY_GIT_USER_NAME}" ]; then
    ANTIGRAVITY_GIT_USER_NAME="${_RUNTIME_ANTIGRAVITY_GIT_USER_NAME}"
fi
if [ -n "${_RUNTIME_ANTIGRAVITY_GIT_USER_EMAIL}" ]; then
    ANTIGRAVITY_GIT_USER_EMAIL="${_RUNTIME_ANTIGRAVITY_GIT_USER_EMAIL}"
fi

# Persist XDG git identity (~/.config/git/config) when unset without clobbering existing config
EFFECTIVE_GIT_USER_NAME="${GIT_USER_NAME:-${GIT_AUTHOR_NAME:-${ANTIGRAVITY_GIT_USER_NAME:-}}}"
EFFECTIVE_GIT_USER_EMAIL="${GIT_USER_EMAIL:-${GIT_AUTHOR_EMAIL:-${ANTIGRAVITY_GIT_USER_EMAIL:-}}}"
if [ -n "${EFFECTIVE_GIT_USER_NAME}" ] && [ -z "$(git config --get user.name 2>/dev/null || true)" ]; then
    mkdir -p "${HOME}/.config/git"
    git config --file "${HOME}/.config/git/config" user.name "${EFFECTIVE_GIT_USER_NAME}"
fi
if [ -n "${EFFECTIVE_GIT_USER_EMAIL}" ] && [ -z "$(git config --get user.email 2>/dev/null || true)" ]; then
    mkdir -p "${HOME}/.config/git"
    git config --file "${HOME}/.config/git/config" user.email "${EFFECTIVE_GIT_USER_EMAIL}"
fi

RC_ENABLED_JSON="true"
case "$(printf '%s' "${ENABLE_REMOTE_CONTROL}" | tr '[:upper:]' '[:lower:]')" in
    false|0|no|off) RC_ENABLED_JSON="false" ;;
esac

HTTPS_PORT=52425
HTTP_PORT=52424
case "$(printf '%s' "${ENABLE_LOCAL_INTERFACE}" | tr '[:upper:]' '[:lower:]')" in
    false|0|no|off)
        HTTPS_PORT=0
        HTTP_PORT=0
        ;;
esac

# Stop standalone CLI remote-control daemon if Web Hub Remote Control is enabled
# so antigravity.google.com never routes to a split-brain ~/.gemini/antigravity-cli store.
if [ "${RC_ENABLED_JSON}" = "true" ] && pgrep -f "[a]gy remote-control serve" >/dev/null 2>&1; then
    echo "Stopping duplicate agy remote-control daemon to prevent split-brain routing..."
    "${PERSISTENT_BIN}/agy" remote-control stop >/dev/null 2>&1 || pkill -15 -f "[a]gy remote-control serve" 2>/dev/null || true
fi

reconcile_user_config() {
    local cfg_dir="${HOME}/.gemini/config"
    local cfg_file="${cfg_dir}/config.json"
    mkdir -p "${cfg_dir}"

    local base_json="{}"
    local base_canonical=""
    if [ -s "${cfg_file}" ]; then
        if ! jq empty "${cfg_file}" >/dev/null 2>&1; then
            echo "Warning: ${cfg_file} is not valid JSON; skipping config reconciliation" >&2
            return 0
        fi
        base_json=$(cat "${cfg_file}")
        base_canonical=$(jq -S . "${cfg_file}")
    fi

    local updated_json
    updated_json=$(printf '%s\n' "${base_json}" | jq \
        --argjson rc_enabled "${RC_ENABLED_JSON}" \
        --arg rc_host "${CUSTOM_HOSTNAME}" \
        '
        .userSettings = (.userSettings // {}) |
        .userSettings.remoteControlEnabled = $rc_enabled |
        if ($rc_host | length) > 0 then
            .userSettings.remoteControlHostname = $rc_host |
            .userSettings.cliRemoteControlHostname = $rc_host
        else
            .
        end
        ')

    local updated_canonical
    updated_canonical=$(printf '%s\n' "${updated_json}" | jq -S .)

    if [ ! -f "${cfg_file}" ] || [ "${updated_canonical}" != "${base_canonical}" ]; then
        local tmp_file
        tmp_file=$(mktemp "${cfg_dir}/.config.json.XXXXXX")
        chmod 600 "${tmp_file}"
        printf '%s\n' "${updated_json}" > "${tmp_file}"
        mv -f "${tmp_file}" "${cfg_file}"
    fi
}

# Reconcile existing config.json while language_server is stopped so restarts boot
# immediately with the configured Remote Control settings.
if [ -f "${HOME}/.gemini/config/config.json" ]; then
    reconcile_user_config
fi

# Ensure ports are released when local Web Hub interface is enabled
if [ "${HTTP_PORT}" != "0" ]; then
    while fuser "${HTTP_PORT}/tcp" >/dev/null 2>&1 || fuser "${HTTPS_PORT}/tcp" >/dev/null 2>&1; do
        sleep 0.5
    done
fi

AGY_VERSION=$(cat "${PERSISTENT_BIN}/version" 2>/dev/null || cat /etc/antigravity/version 2>/dev/null || echo "2.24.0")
LS_BIN="${PERSISTENT_BIN}/language_server"
if [ ! -x "${LS_BIN}" ]; then
    LS_BIN="/usr/local/bin/language_server"
fi
LS_CSRF_TOKEN="devcontainer-secret"

nohup "${LS_BIN}" \
  --standalone \
  --override_ide_name antigravity \
  --subclient_type hub \
  --override_ide_version "${AGY_VERSION}" \
  --override_user_agent_name antigravity \
  --https_server_port "${HTTPS_PORT}" \
  --http_server_port "${HTTP_PORT}" \
  --csrf_token "${LS_CSRF_TOKEN}" \
  --host_bridge_url http://127.0.0.1:52423 \
  --host_bridge_token devcontainer-host-bridge-secret \
  --app_data_dir antigravity \
  --api_server_url https://generativelanguage.googleapis.com \
  --cloud_code_endpoint https://daily-cloudcode-pa.googleapis.com \
  --enable_sidecars > ~/.gemini/antigravity/language_server.log 2>&1 &

sleep 2
NEW_PID=$(pgrep -f "language_server.*--standalone" || true)
if [ -n "$NEW_PID" ] && kill -0 $NEW_PID 2>/dev/null; then
    echo "Antigravity Hub daemon v${AGY_VERSION} successfully started (PID: ${NEW_PID}) on port ${HTTP_PORT} (HTTPS ${HTTPS_PORT})"
else
    echo "Error: language_server failed to start! Check ~/.gemini/antigravity/language_server.log"
    exit 1
fi

query_has_auth_token() {
    local resp code body
    resp=$(curl -sS -m 2 -w '\n%{http_code}' -X POST \
        "http://127.0.0.1:${HTTP_PORT}/exa.language_server_pb.LanguageServerService/HasAuthToken" \
        -H "Content-Type: application/json" \
        -H "Connect-Protocol-Version: 1" \
        -H "x-codeium-csrf-token: ${LS_CSRF_TOKEN}" \
        -d '{}' 2>/dev/null || true)
    code="${resp##*$'\n'}"
    body="${resp%$'\n'*}"
    if [ "${code}" = "200" ]; then
        if printf '%s\n' "${body}" | jq -e '.hasToken == true' >/dev/null 2>&1; then
            echo "true"
        else
            echo "false"
        fi
        return 0
    elif [ "${code}" = "404" ] || [ "${code}" = "405" ] || [ "${code}" = "501" ]; then
        echo "unsupported"
        return 0
    fi
    return 1
}

# Wait for HTTP readiness, detect auth via both token file and live HasAuthToken RPC
# (Antigravity v2.43.1 stores Web Hub OAuth credentials in gnome-keyring rather than
# antigravity-oauth-token), and complete Web Hub onboarding on fresh setups so '/'
# does not redirect back to '/onboarding'.
if [ "${HTTP_PORT}" != "0" ]; then
    SERVER_READY=0
    AUTH_STATE="unknown"
    for i in {1..20}; do
        if AUTH_STATE=$(query_has_auth_token); then
            SERVER_READY=1
            break
        fi
        if curl -fsS -m 1 "http://127.0.0.1:${HTTP_PORT}/" >/dev/null 2>&1; then
            SERVER_READY=1
            AUTH_STATE="unsupported"
            break
        fi
        sleep 0.5
    done

    HAS_AUTH=0
    if [ -f "${HOME}/.gemini/antigravity/antigravity-oauth-token" ] || [ "${AUTH_STATE}" = "true" ]; then
        HAS_AUTH=1
    elif [ "${SERVER_READY}" = "1" ] && [ "${AUTH_STATE}" = "false" ] && [ -s "${HOME}/.local/share/keyrings/login.keyring" ]; then
        # Allow keyring credential hydration to settle on cold boots.
        for i in {1..6}; do
            sleep 0.5
            if AUTH_STATE=$(query_has_auth_token) && [ "${AUTH_STATE}" = "true" ]; then
                HAS_AUTH=1
                break
            fi
        done
    fi

    if [ "${HAS_AUTH}" = "1" ]; then
        NEED_ONBOARDING_SYNC=0
        if ! grep -q "AGENT_ONBOARDING_STATE_COMPLETED" "${HOME}/.gemini/antigravity/antigravity_state.pbtxt" 2>/dev/null; then
            NEED_ONBOARDING_SYNC=1
        fi
        NEED_SANDBOX_DISABLE=0
        if ! jq -e '(.userSettings.permissionPreset? != null) or (.userSettings.enableTerminalSandbox? != null)' "${HOME}/.gemini/config/config.json" >/dev/null 2>&1; then
            NEED_SANDBOX_DISABLE=1
        fi
        if [ "${NEED_ONBOARDING_SYNC}" = "1" ] || [ "${NEED_SANDBOX_DISABLE}" = "1" ]; then
            if [ "${NEED_SANDBOX_DISABLE}" = "1" ]; then
                WRITE_PAYLOAD='{"appState":{"agentOnboardingCompleted":"AGENT_ONBOARDING_STATE_COMPLETED"},"userConfig":{"userSettings":{"enableTerminalSandbox":false,"permissionPreset":"AGENT_PERMISSION_PRESET_REQUEST_REVIEW","autoExecutionPolicy":"CASCADE_COMMANDS_AUTO_EXECUTION_OFF"}}}'
            else
                WRITE_PAYLOAD='{"appState":{"agentOnboardingCompleted":"AGENT_ONBOARDING_STATE_COMPLETED"}}'
            fi
            if curl -fsS -m 5 -X POST "http://127.0.0.1:${HTTP_PORT}/exa.language_server_pb.LanguageServerService/JetboxWriteState" \
                -H "Content-Type: application/json" \
                -H "Connect-Protocol-Version: 1" \
                -H "x-codeium-csrf-token: ${LS_CSRF_TOKEN}" \
                -d "${WRITE_PAYLOAD}" >/dev/null 2>&1; then
                echo "Synced Web Hub onboarding state (sandbox_disabled=${NEED_SANDBOX_DISABLE})"
            else
                echo "Warning: JetboxWriteState onboarding sync failed on port ${HTTP_PORT}" >&2
            fi
        fi
    fi
fi

# Always reconcile remoteControlEnabled and remoteControlHostname post-start so fresh
# PVCs (where config.json does not exist before language_server starts or after
# JetboxWriteState initializes it) pick up ANTIGRAVITY_ENABLE_REMOTE_CONTROL and
# ANTIGRAVITY_HOSTNAME immediately via fsnotify.
reconcile_user_config
EOF
chmod 755 /usr/local/bin/start-antigravity

echo "Antigravity Remote Control & Hub Feature v${FEATURE_VERSION} installed successfully!"
