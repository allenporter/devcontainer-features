#!/bin/bash
set -e

# Import devcontainer features test library
source dev-container-features-test-lib

check "language_server binary is installed" which language_server
check "agy CLI is installed" which agy
check "agy-upgrade helper is installed" which agy-upgrade
check "antigravity-host-bridge helper is installed" which antigravity-host-bridge
check "start-antigravity launcher is installed" which start-antigravity
check "AGY Peer Mesh plugin is installed" test -f /usr/local/share/antigravity/plugins/mesh/plugin.json
check "AGY Peer Mesh executables are executable" bash -c 'test -x /usr/local/share/antigravity/plugins/mesh/server/mesh_mcp.py && test -x /usr/local/share/antigravity/plugins/mesh/sidecars/daemon/daemon.py && test -x /usr/local/share/antigravity/plugins/mesh/scripts/render_sidecar.py'

reportResults
