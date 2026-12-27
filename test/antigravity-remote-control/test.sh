#!/bin/bash
set -e

# Import devcontainer features test library
source dev-container-features-test-lib

check "language_server binary is installed" which language_server
check "agy CLI is installed" which agy
check "agy-upgrade helper is installed" which agy-upgrade
check "antigravity-host-bridge helper is installed" which antigravity-host-bridge
check "start-antigravity launcher is installed" which start-antigravity
check "start-antigravity syntax is valid" bash -n /usr/local/bin/start-antigravity
check "headless xdg-open handler is installed" which xdg-open
check "xdg-open syntax is valid" bash -n /usr/local/bin/xdg-open
check "feature options persisted to /etc/antigravity/options.env" test -f /etc/antigravity/options.env
check "AGY Peer Mesh plugin is installed" test -f /usr/local/share/antigravity/plugins/mesh/plugin.json
check "AGY Peer Mesh executables are executable" bash -c 'test -x /usr/local/share/antigravity/plugins/mesh/server/mesh_mcp.py && test -x /usr/local/share/antigravity/plugins/mesh/sidecars/daemon/daemon.py && test -x /usr/local/share/antigravity/plugins/mesh/scripts/render_sidecar.py'
check "AGY Engineering Memory plugin is installed" test -f /usr/local/share/antigravity/plugins/engineering-memory/plugin.json
check "agy-memory CLI is installed" which agy-memory
check "agy-memory CLI is executable" test -x /usr/local/share/antigravity/plugins/engineering-memory/bin/agy-memory

reportResults
