#!/usr/bin/env python3
"""Idempotent per-container `sidecar.json` generator for `devcontainer-features` / `start-antigravity`.

Discovers mounted `/workspaces/*` repositories (excluding hidden `.persistent*` dirs), applies a
strictly read-only inbound Sentinel permission baseline, merges optional per-container grants from
`/workspaces/.persistent/mesh-grants.json`, and atomically writes `sidecars/daemon/sidecar.json`
only when the JSON structure changes (preserving Antigravity's UI sidecar approval across restarts).
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import tempfile
from typing import Any

DEFAULT_PLUGIN_DIR = Path("/home/vscode/.gemini/config/plugins/mesh")
DEFAULT_WORKSPACES_ROOT = Path("/workspaces")
DEFAULT_GRANTS_FILE = Path("/workspaces/.persistent/mesh-grants.json")
DEFAULT_MCP_SCHEMAS_DIR = Path("/home/vscode/.gemini/antigravity/mcp")


def discover_workspace_dirs(workspaces_root: Path = DEFAULT_WORKSPACES_ROOT) -> list[Path]:
    """Return sorted non-hidden workspace subdirectories under `workspaces_root`."""
    if not workspaces_root.is_dir():
        return []
    found: list[Path] = []
    for entry in sorted(workspaces_root.iterdir(), key=lambda p: p.name):
        if entry.name.startswith("."):
            continue
        if entry.is_dir():
            found.append(entry)
    return found


def _validate_extra_grant(grant: str, *, plugin_dir: Path, allow_unsafe: bool) -> bool:
    """Reject grants that expose secrets/persistent storage or parent plugin auth files."""
    g = grant.strip()
    if not g:
        return False
    if allow_unsafe:
        return True
    forbidden_roots = (
        Path("/workspaces/.persistent"),
        Path("/run/secrets"),
        Path("/var/run/secrets"),
        plugin_dir,
    )
    if g.startswith(("read_file(", "write_file(")) and g.endswith(")"):
        inner = g.split("(", 1)[1][:-1].strip()
        normalized = os.path.normpath(inner)
        try:
            resolved = Path(inner).resolve(strict=False)
        except OSError:
            resolved = Path(normalized)
        for root in forbidden_roots:
            root_norm = os.path.normpath(str(root))
            try:
                root_res = root.resolve(strict=False)
            except OSError:
                root_res = Path(root_norm)
            if (
                normalized == root_norm
                or normalized.startswith(root_norm + os.sep)
                or resolved == root_res
                or root_res in resolved.parents
            ):
                raise ValueError(f"Refusing unsafe mesh sidecar access_grant: {g!r}")
    return True


def build_sidecar_config(
    *,
    plugin_dir: Path = DEFAULT_PLUGIN_DIR,
    workspaces_root: Path = DEFAULT_WORKSPACES_ROOT,
    grants_file: Path | None = DEFAULT_GRANTS_FILE,
    mcp_schemas_dir: Path = DEFAULT_MCP_SCHEMAS_DIR,
    extra_grants: list[str] | None = None,
) -> dict[str, Any]:
    """Construct a container-scoped `sidecar.json` dictionary."""
    overrides: dict[str, Any] = {}
    if grants_file is not None and grants_file.is_file():
        loaded = json.loads(grants_file.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            overrides = loaded

    allow_unsafe = bool(overrides.get("allow_unsafe_grants", False))

    ws_dirs = discover_workspace_dirs(workspaces_root)
    override_uris = overrides.get("workspace_uris")
    if isinstance(override_uris, list) and override_uris:
        workspace_uris = [str(u).strip() for u in override_uris if str(u).strip()]
    elif ws_dirs:
        workspace_uris = [f"file://{d}" for d in ws_dirs]
    else:
        workspace_uris = [f"file://{workspaces_root}"]

    grants: list[str] = [
        f"read_file({mcp_schemas_dir})",
        f"read_file({plugin_dir}/skills)",
    ]
    if ws_dirs:
        for d in ws_dirs:
            grants.append(f"read_file({d})")
    else:
        grants.append(f"read_file({workspaces_root})")

    combined_extra: list[str] = []
    if isinstance(overrides.get("extra_access_grants"), list):
        combined_extra.extend(str(x) for x in overrides["extra_access_grants"])
    if extra_grants:
        combined_extra.extend(extra_grants)

    for raw_grant in combined_extra:
        g = raw_grant.strip()
        if _validate_extra_grant(g, plugin_dir=plugin_dir, allow_unsafe=allow_unsafe):
            if g not in grants:
                grants.append(g)

    for tool_grant in (
        "mcp(mesh_peers/peer_reply)",
        "mcp(mesh_peers/peer_list)",
        "mcp(mesh_peers/peer_status)",
    ):
        if tool_grant not in grants:
            grants.append(tool_grant)

    env_cfg: dict[str, str] = {
        "AGY_UNATTENDED": "1",
        "MESH_SECRETS_FILE": "/workspaces/.persistent/secrets.env",
        "MESH_DB_PATH": "/workspaces/.persistent/mesh.db",
        "MESH_PORT": "52432",
        "MESH_BIND_HOST": "0.0.0.0",
    }
    if isinstance(overrides.get("env"), dict):
        for k, v in overrides["env"].items():
            if str(k).strip():
                env_cfg[str(k).strip()] = str(v)

    return {
        "display_name": "AGY Mesh Daemon",
        "description": (
            "Authenticated inter-container peer mesh HTTP daemon for sibling ws-* Antigravity "
            "devcontainers (A2A Agent Card, agentapi dispatch, and reactive callbacks)."
        ),
        "command": "python3",
        "args": [
            "-u",
            f"{plugin_dir}/sidecars/daemon/daemon.py",
        ],
        "env": env_cfg,
        "restart_policy": "always",
        "agent_permissions": {
            "allows_user_interactions": False,
            "workspace_uris": workspace_uris,
            "access_grants": grants,
        },
    }


def render_sidecar_file(
    output_path: Path,
    *,
    plugin_dir: Path = DEFAULT_PLUGIN_DIR,
    workspaces_root: Path = DEFAULT_WORKSPACES_ROOT,
    grants_file: Path | None = DEFAULT_GRANTS_FILE,
    mcp_schemas_dir: Path = DEFAULT_MCP_SCHEMAS_DIR,
    extra_grants: list[str] | None = None,
) -> bool:
    """Render `sidecar.json` atomically; return True if updated, False if already identical."""
    desired = build_sidecar_config(
        plugin_dir=plugin_dir,
        workspaces_root=workspaces_root,
        grants_file=grants_file,
        mcp_schemas_dir=mcp_schemas_dir,
        extra_grants=extra_grants,
    )
    if output_path.is_file():
        try:
            current = json.loads(output_path.read_text(encoding="utf-8"))
            if current == desired:
                return False
        except (OSError, json.JSONDecodeError):
            pass

    output_path.parent.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(desired, indent=2) + "\n"
    tmp_fd, tmp_name = tempfile.mkstemp(
        prefix=f".{output_path.name}.", suffix=".tmp", dir=str(output_path.parent)
    )
    try:
        os.chmod(tmp_name, 0o644)
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as handle:
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, str(output_path))
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="Render container-scoped mesh sidecar.json")
    parser.add_argument(
        "--plugin-dir",
        type=Path,
        default=DEFAULT_PLUGIN_DIR,
        help="Runtime plugin path inside container (default ~/.gemini/config/plugins/mesh).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Target sidecar.json path (defaults to <plugin-dir>/sidecars/daemon/sidecar.json).",
    )
    parser.add_argument(
        "--workspaces-root",
        type=Path,
        default=DEFAULT_WORKSPACES_ROOT,
        help="Root directory containing mounted workspace repositories (default /workspaces).",
    )
    parser.add_argument(
        "--grants-file",
        type=Path,
        default=DEFAULT_GRANTS_FILE,
        help="Optional per-container JSON overrides (default /workspaces/.persistent/mesh-grants.json).",
    )
    parser.add_argument(
        "--extra-grant",
        action="append",
        default=[],
        help="Additional access_grant entry (repeatable).",
    )
    args = parser.parse_args()

    out = args.output or (args.plugin_dir / "sidecars" / "daemon" / "sidecar.json")
    changed = render_sidecar_file(
        out,
        plugin_dir=args.plugin_dir,
        workspaces_root=args.workspaces_root,
        grants_file=args.grants_file,
        extra_grants=args.extra_grant,
    )
    status = "updated" if changed else "unchanged"
    print(f"mesh sidecar.json {status}: {out}")


if __name__ == "__main__":
    main()
