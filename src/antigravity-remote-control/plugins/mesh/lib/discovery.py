"""Zero-config Kubernetes `agy-mesh` peer discovery, SSRF-safe callback resolution, and A2A Agent Card."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import logging
import os
from pathlib import Path
import re
import socket
from typing import Any, Mapping
from urllib.parse import urlsplit

log = logging.getLogger("agy-mesh-discovery")

DEFAULT_MESH_PORT = 52432
DEFAULT_NAMESPACE_SUFFIX = "devcontainers.svc.cluster.local"
DEFAULT_PEERS_FILE = "/workspaces/.persistent/mesh_peers.json"

_K8S_DEPLOY_SUFFIX_RE = re.compile(r"-[a-f0-9]{8,10}-[a-z0-9]{5}$")
_K8S_STATEFUL_SUFFIX_RE = re.compile(r"-\d+$")
_MESH_PORT_KEY_RE = re.compile(r"^([A-Z0-9_]+)_SERVICE_PORT_(?:AGY_MESH|MESH)$")
_PEER_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


@dataclass(frozen=True)
class PeerEndpoint:
    """Resolved mesh endpoint for a sibling Antigravity devcontainer."""

    name: str
    url: str
    host: str
    port: int
    source: str
    ip: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def normalize_peer_name(raw: str) -> str:
    """Normalize a hostname or service token into a clean kebab-case peer name."""
    name = (raw or "").strip().lower()
    if not name:
        return "local"
    name = name.split(".", 1)[0]
    name = name.replace("_", "-")
    name = _K8S_DEPLOY_SUFFIX_RE.sub("", name)
    name = _K8S_STATEFUL_SUFFIX_RE.sub("", name)
    name = re.sub(r"[^a-z0-9._-]+", "-", name).strip("-")
    return name or "local"


def detect_self_peer_name(env: Mapping[str, str] | None = None) -> str:
    """Detect this devcontainer's canonical peer name (e.g. `app`)."""
    src = env if env is not None else os.environ
    explicit = str(src.get("MESH_PEER_NAME") or "").strip()
    if explicit:
        return normalize_peer_name(explicit)
    hostname = str(src.get("HOSTNAME") or "").strip() or socket.gethostname()
    return normalize_peer_name(hostname)


def detect_namespace_suffix(
    env: Mapping[str, str] | None = None,
    resolv_conf_path: Path | None = None,
) -> str:
    """Determine the Kubernetes Service DNS suffix from env or `/etc/resolv.conf`."""
    src = env if env is not None else os.environ
    explicit = str(src.get("MESH_DNS_SUFFIX") or "").strip()
    if explicit:
        return explicit.strip(".")

    resolv = resolv_conf_path or Path("/etc/resolv.conf")
    if resolv.is_file():
        try:
            for line in resolv.read_text(encoding="utf-8", errors="ignore").splitlines():
                stripped = line.strip()
                if stripped.startswith("search "):
                    parts = stripped.split()[1:]
                    for part in parts:
                        if ".svc." in part:
                            return part.strip(".")
        except OSError:
            pass
    return DEFAULT_NAMESPACE_SUFFIX


def _parse_endpoint_url(url_raw: str) -> tuple[str, str, int] | None:
    """Parse an http/https endpoint URL safely, supporting IPv4, hostnames, and bracketed IPv6."""
    raw = str(url_raw or "").strip().rstrip("/")
    if not raw:
        return None
    if "://" not in raw:
        raw = f"http://{raw}"
    try:
        parsed = urlsplit(raw)
        scheme = parsed.scheme.lower()
        if scheme not in ("http", "https"):
            log.warning("Ignoring mesh peer URL with unsupported scheme: %r", url_raw)
            return None
        hostname = parsed.hostname
        if not hostname:
            log.warning("Ignoring mesh peer URL with missing host: %r", url_raw)
            return None
        port = parsed.port if parsed.port is not None else DEFAULT_MESH_PORT
    except ValueError as exc:
        log.warning("Ignoring malformed mesh peer URL %r: %s", url_raw, exc)
        return None

    # Format IPv6 literals with brackets cleanly
    netloc_host = f"[{hostname}]" if ":" in hostname else hostname
    canonical = f"{scheme}://{netloc_host}:{port}"
    return canonical, hostname, port


def _parse_static_peers(
    env: Mapping[str, str],
    peers_file: Path | None = None,
) -> dict[str, PeerEndpoint]:
    """Parse optional `MESH_PEERS` env var or `mesh_peers.json` overrides."""
    found: dict[str, PeerEndpoint] = {}

    def _add(name_raw: str, url_raw: str, source: str) -> None:
        name = normalize_peer_name(name_raw)
        parsed = _parse_endpoint_url(url_raw)
        if not name or parsed is None:
            return
        canonical_url, host, port = parsed
        found[name] = PeerEndpoint(
            name=name,
            url=canonical_url,
            host=host,
            port=port,
            source=source,
        )

    file_path = peers_file or Path(str(env.get("MESH_PEERS_FILE") or DEFAULT_PEERS_FILE))
    if file_path.is_file():
        try:
            data = json.loads(file_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for k, v in data.items():
                    if isinstance(v, str):
                        _add(k, v, f"file:{file_path.name}")
                    elif isinstance(v, dict) and v.get("url"):
                        _add(k, str(v["url"]), f"file:{file_path.name}")
            else:
                log.warning("Expected JSON object in %s, got %s", file_path, type(data).__name__)
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("Failed to parse mesh peers file %s: %s", file_path, exc)

    raw_env = str(env.get("MESH_PEERS") or "").strip()
    if raw_env:
        if raw_env.startswith("{"):
            try:
                data = json.loads(raw_env)
                if isinstance(data, dict):
                    for k, v in data.items():
                        if isinstance(v, str):
                            _add(k, v, "env:MESH_PEERS")
                        elif isinstance(v, dict) and v.get("url"):
                            _add(k, str(v["url"]), "env:MESH_PEERS")
                else:
                    log.warning("Expected JSON object in MESH_PEERS env var")
            except json.JSONDecodeError as exc:
                log.warning("Malformed JSON in MESH_PEERS env var: %s", exc)
        else:
            for item in raw_env.split(","):
                item = item.strip()
                if "=" in item:
                    k, v = item.split("=", 1)
                    _add(k, v, "env:MESH_PEERS")

    return found


def discover_peers(
    env: Mapping[str, str] | None = None,
    *,
    default_port: int | None = None,
    include_self: bool = False,
    peers_file: Path | None = None,
    resolv_conf_path: Path | None = None,
) -> list[PeerEndpoint]:
    """Discover sibling peers from K8s `*_SERVICE_PORT_AGY_MESH` env vars + static overrides."""
    src = env if env is not None else os.environ
    self_name = detect_self_peer_name(src)
    port_default = default_port or int(str(src.get("MESH_PORT") or DEFAULT_MESH_PORT))
    dns_suffix = detect_namespace_suffix(src, resolv_conf_path=resolv_conf_path)
    use_cluster_ip = str(src.get("MESH_USE_CLUSTER_IP") or "").strip().lower() in (
        "1",
        "true",
        "yes",
    )

    peers: dict[str, PeerEndpoint] = {}

    for key, raw_port in sorted(src.items()):
        match = _MESH_PORT_KEY_RE.match(key)
        if not match:
            continue
        prefix = match.group(1)
        ip = str(src.get(f"{prefix}_SERVICE_HOST") or "").strip()
        if not ip:
            continue
        svc_name = normalize_peer_name(prefix)
        if not svc_name:
            continue
        # Dedicated ClusterIP mesh services (`<name>-mesh`) map to canonical peer `<name>`
        # while routing DNS traffic strictly to the ClusterIP service hostname.
        name = svc_name[:-5] if svc_name.endswith("-mesh") else svc_name
        port = int(raw_port) if str(raw_port or "").strip().isdigit() else port_default

        host = ip if use_cluster_ip else f"{svc_name}.{dns_suffix}"
        netloc_host = f"[{host}]" if ":" in host else host
        # Prefer `-mesh` ClusterIP service over any generic service entry
        if name in peers and not svc_name.endswith("-mesh"):
            continue
        peers[name] = PeerEndpoint(
            name=name,
            url=f"http://{netloc_host}:{port}",
            host=host,
            port=port,
            source="k8s_env",
            ip=ip,
        )

    auth_mode = str(src.get("MESH_AUTH_MODE") or "").strip().lower()
    allow_static = str(src.get("MESH_ALLOW_STATIC_PEERS") or "").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    if peers_file is not None or auth_mode != "k8s_token" or allow_static:
        for name, ep in _parse_static_peers(src, peers_file=peers_file).items():
            peers[name] = ep

    if not include_self:
        peers.pop(self_name, None)

    return [peers[k] for k in sorted(peers)]


def resolve_peer_callback_endpoint(
    peer_name: str,
    *,
    env: Mapping[str, str] | None = None,
    default_port: int | None = None,
    peers_file: Path | None = None,
    resolv_conf_path: Path | None = None,
) -> str | None:
    """Resolve an SSRF-safe `/tasks/callback` URL strictly from local peer discovery.

    Never trusts arbitrary caller-supplied callback URLs; returns `None` if `peer_name`
    is not present in locally discovered Kubernetes services or local `MESH_PEERS` overrides.
    """
    norm = normalize_peer_name(peer_name)
    peers = discover_peers(
        env,
        default_port=default_port,
        include_self=False,
        peers_file=peers_file,
        resolv_conf_path=resolv_conf_path,
    )
    for ep in peers:
        if ep.name == norm:
            return f"{ep.url.rstrip('/')}/tasks/callback"
    return None


def build_self_callback_url(
    env: Mapping[str, str] | None = None,
    *,
    port: int | None = None,
    resolv_conf_path: Path | None = None,
) -> str:
    """Build the nominal callback base URL for diagnostics/Agent Card metadata."""
    src = env if env is not None else os.environ
    explicit = str(src.get("MESH_SELF_URL") or "").strip().rstrip("/")
    if explicit:
        return explicit

    resolved_port = port or int(str(src.get("MESH_PORT") or DEFAULT_MESH_PORT))
    self_name = detect_self_peer_name(src)
    dns_suffix = detect_namespace_suffix(src, resolv_conf_path=resolv_conf_path)
    return f"http://{self_name}.{dns_suffix}:{resolved_port}"


def _read_engineering_memory_summary(memory_dir: Path) -> dict[str, Any] | None:
    """Read compact zero-LLM-cost engineering-memory telemetry when `memory_dir` exists."""
    if not memory_dir.is_dir():
        return None

    domain_md_bytes = 0
    domain_path = memory_dir / "DOMAIN.md"
    if domain_path.is_file():
        try:
            domain_md_bytes = len(domain_path.read_text(encoding="utf-8").encode("utf-8"))
        except OSError:
            domain_md_bytes = 0

    sim_problems = 0
    pending_verifications = 0
    graduation_candidates = 0
    sim_path = memory_dir / "sim.json"
    if sim_path.is_file():
        try:
            sim_data = json.loads(sim_path.read_text(encoding="utf-8"))
            if isinstance(sim_data, dict):
                problems = sim_data.get("problems") or []
                if isinstance(problems, list):
                    sim_problems = len(problems)
                    for prob in problems:
                        if not isinstance(prob, dict):
                            continue
                        if str(prob.get("status") or "").lower() != "retired" and (
                            bool(prob.get("graduation_candidate")) or prob.get("scope") == "template"
                        ):
                            graduation_candidates += 1
                        for att in prob.get("attempts") or []:
                            if (
                                isinstance(att, dict)
                                and isinstance(att.get("observed"), dict)
                                and att["observed"].get("status") == "pending"
                            ):
                                pending_verifications += 1
        except (OSError, json.JSONDecodeError):
            pass

    last_sleep_at = ""
    cursor_path = memory_dir / "sleep-cursor.json"
    if cursor_path.is_file():
        try:
            cursor_data = json.loads(cursor_path.read_text(encoding="utf-8"))
            if isinstance(cursor_data, dict):
                last_sleep_at = str(cursor_data.get("last_sleep_at") or "")
        except (OSError, json.JSONDecodeError):
            pass

    return {
        "domain_md_bytes": domain_md_bytes,
        "domain_md_budget": 4096,
        "sim_problems": sim_problems,
        "pending_verifications": pending_verifications,
        "graduation_candidates": graduation_candidates,
        "last_sleep_at": last_sleep_at,
    }


def build_agent_card(
    *,
    peer_name: str,
    version: str = "0.1.0",
    port: int = DEFAULT_MESH_PORT,
    workspaces_root: Path | None = None,
    skills_roots: list[Path] | None = None,
    memory_dir: Path | None = None,
    active_tasks: int = 0,
    total_tasks: int = 0,
    description: str = "",
) -> dict[str, Any]:
    """Build a lightweight A2A-compatible Agent Card (`/.well-known/agent.json`) with zero LLM cost."""
    ws_root = workspaces_root or Path("/workspaces")
    workspaces: list[str] = []
    if ws_root.is_dir():
        try:
            for child in sorted(ws_root.iterdir()):
                if child.name.startswith("."):
                    continue
                if child.is_dir():
                    workspaces.append(child.name)
        except OSError:
            pass

    discovered_skills: set[str] = set()
    roots = (
        skills_roots
        if skills_roots is not None
        else [
            Path("/home/vscode/.gemini/config/plugins"),
            Path("/home/vscode/.gemini/config/skills"),
            *(ws_root / w / ".agents" / "skills" for w in workspaces),
        ]
    )
    for root in roots:
        if not root.is_dir():
            continue
        try:
            for skill_md in root.rglob("SKILL.md"):
                if any(
                    part in (".git", "node_modules", "__pycache__", ".venv")
                    for part in skill_md.parts
                ):
                    continue
                discovered_skills.add(skill_md.parent.name)
        except OSError:
            continue

    card: dict[str, Any] = {
        "schema": "agy-mesh/v1",
        "name": peer_name,
        "version": version,
        "description": description or f"Antigravity devcontainer agent ({peer_name})",
        "protocol": "a2a-lite/http-json",
        "port": port,
        "workspaces": workspaces,
        "skills": sorted(discovered_skills),
        "capabilities": {
            "syncWait": True,
            "asyncCallback": True,
            "multiTurn": True,
            "peerReplyTool": True,
        },
        "status": "busy" if active_tasks > 0 else "idle",
        "active_tasks": active_tasks,
        "total_tasks": total_tasks,
    }
    resolved_mem_dir = (
        memory_dir
        if memory_dir is not None
        else (ws_root / ".persistent" / "engineering-memory")
    )
    eng_mem = _read_engineering_memory_summary(resolved_mem_dir)
    if eng_mem is not None:
        card["engineering_memory"] = eng_mem
    return card


def validate_peer_name(name: str) -> str:
    """Validate a peer identifier and return normalized form."""
    norm = normalize_peer_name(name)
    if not _PEER_NAME_RE.fullmatch(norm):
        raise ValueError(f"Invalid peer name: {name!r}")
    return norm
