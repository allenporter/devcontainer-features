#!/usr/bin/env python3
"""Zero-dependency MCP stdio server (`mesh_peers`) for inter-container devcontainer delegation."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
from typing import Any, Mapping
import uuid

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from lib.auth import (  # noqa: E402
    ensure_mesh_secret,
    load_secrets,
    read_k8s_bearer_token,
    resolve_auth_mode,
)
from lib.discovery import (  # noqa: E402
    DEFAULT_MESH_PORT,
    PeerEndpoint,
    build_self_callback_url,
    detect_self_peer_name,
    discover_peers,
    normalize_peer_name,
)
from lib.runtime import validate_model_name, validate_task_id  # noqa: E402
from lib.store import MeshStore  # noqa: E402
from lib.transport import handle_mcp_jsonrpc, mesh_http_json, run_mcp_stdio_loop  # noqa: E402

SERVER_NAME = "mesh_peers"
SERVER_VERSION = "0.2.1"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "peer_list",
        "description": (
            "Discover sibling Antigravity devcontainer peers (from Kubernetes WS_* Services "
            "and optional MESH_PEERS overrides) and probe their /.well-known/agent.json cards "
            "at zero LLM cost."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "probe": {
                    "type": "boolean",
                    "description": "Probe each peer's Agent Card over HTTP (default true).",
                },
                "timeout_s": {
                    "type": "number",
                    "description": "Per-peer HTTP probe timeout in seconds (default 2.0).",
                },
            },
        },
    },
    {
        "name": "peer_delegate",
        "description": (
            "Delegate a goal or question to a sibling devcontainer's Antigravity agent. "
            "Waits briefly (`wait_seconds`, default 15s) for fast inline replies; for long-running "
            "tasks returns status='running' immediately and wakes `caller_conversation_id` reactively "
            "via callback when finished."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "peer": {
                    "type": "string",
                    "description": "Target peer name (e.g. 'ws-home-assistant' or 'home-assistant').",
                },
                "prompt": {
                    "type": "string",
                    "description": "Goal, query, or task instructions for the sibling agent.",
                },
                "title": {
                    "type": "string",
                    "description": "Optional short title for the remote Hub conversation.",
                },
                "model": {
                    "type": "string",
                    "description": "Optional model tier ('flash_lite', 'flash', 'pro') or model ID.",
                },
                "wait_seconds": {
                    "type": "number",
                    "description": "Seconds to wait inline before returning async status='running' (0-60, default 15).",
                },
                "caller_conversation_id": {
                    "type": "string",
                    "description": "Current conversation UUID so async completion callbacks wake this turn reactively.",
                },
                "parent_task_id": {
                    "type": "string",
                    "description": "If delegating while handling an inbound mesh task, pass its task_id so hop_count propagates.",
                },
                "hop_count": {
                    "type": "integer",
                    "description": "Optional explicit starting hop_count (auto-inherited when parent_task_id is set).",
                },
                "max_hops": {
                    "type": "integer",
                    "description": "Maximum peer delegation hops (default 3, max 6).",
                },
                "cc_discord_channel": {
                    "type": "string",
                    "description": "Optional numeric Discord channel ID to cc a 1-line completion notice.",
                },
            },
            "required": ["peer", "prompt"],
        },
    },
    {
        "name": "peer_send",
        "description": (
            "Send a follow-up turn into an existing delegated remote conversation by task_id."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {
                    "type": "string",
                    "description": "Existing task_id returned by peer_delegate.",
                },
                "prompt": {
                    "type": "string",
                    "description": "Follow-up message or steering prompt.",
                },
                "wait_seconds": {
                    "type": "number",
                    "description": "Seconds to wait inline for reply (0-60, default 15).",
                },
            },
            "required": ["task_id", "prompt"],
        },
    },
    {
        "name": "peer_status",
        "description": (
            "Check status and reply of a mesh task by task_id (reconciling with the remote peer "
            "if still running), or list recent inbound/outbound mesh tasks."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {
                    "type": "string",
                    "description": "Specific task_id to inspect (omit to list recent tasks).",
                },
                "refresh": {
                    "type": "boolean",
                    "description": "Query the remote peer's /tasks/<task_id> if locally running (default true).",
                },
                "direction": {
                    "type": "string",
                    "enum": ["outbound", "inbound"],
                    "description": "Optional direction filter when listing tasks.",
                },
                "status": {
                    "type": "string",
                    "enum": ["running", "completed", "failed"],
                    "description": "Optional status filter when listing tasks.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Max tasks to list (default 20).",
                },
            },
        },
    },
    {
        "name": "peer_reply",
        "description": (
            "Explicitly complete an inbound delegated mesh task and immediately deliver the "
            "structured summary/artifacts back to the calling peer."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {
                    "type": "string",
                    "description": "The task_id from the [Mesh Peer Delegated Task] header.",
                },
                "summary": {
                    "type": "string",
                    "description": "Concise answer or result summary to return to the calling peer.",
                },
                "status": {
                    "type": "string",
                    "enum": ["completed", "failed"],
                    "description": "Terminal status (default 'completed').",
                },
                "artifacts": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional list of relevant file paths, commit SHAs, or artifact labels.",
                },
                "error": {
                    "type": "string",
                    "description": "Optional error details if status='failed'.",
                },
            },
            "required": ["task_id", "summary"],
        },
    },
]


def _resolve_peer(
    target: str,
    peers: list[PeerEndpoint],
) -> PeerEndpoint:
    norm = normalize_peer_name(target)
    by_name = {p.name: p for p in peers}
    if norm in by_name:
        return by_name[norm]
    if f"ws-{norm}" in by_name:
        return by_name[f"ws-{norm}"]
    available = sorted(by_name)
    raise ValueError(
        f"Unknown peer {target!r}. Discovered peers: {available}. "
        "Check `peer_list` or configure MESH_PEERS / mesh_peers.json."
    )


def _probe_peer_card(
    ep: PeerEndpoint,
    *,
    secret: str,
    self_peer: str,
    timeout_s: float,
    bearer_token: str | None = None,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "name": ep.name,
        "url": ep.url,
        "source": ep.source,
        "ip": ep.ip,
        "online": False,
    }
    try:
        code, body = mesh_http_json(
            "GET",
            f"{ep.url}/.well-known/agent.json",
            secret=secret,
            bearer_token=bearer_token,
            peer=self_peer,
            timeout_s=timeout_s,
        )
        if code == 200:
            entry["online"] = True
            entry["card"] = body
        else:
            entry["http_status"] = code
            entry["error"] = body.get("error") or f"HTTP {code}"
    except Exception as exc:
        entry["error"] = str(exc)
    return entry


def dispatch_tool(
    name: str,
    args: dict[str, Any],
    *,
    store: MeshStore | None = None,
    env: Mapping[str, str] | None = None,
    secrets_path: str | Path | None = None,
    peers_file: Path | None = None,
) -> dict[str, Any]:
    """Execute a `mesh_peers` MCP tool call."""
    cfg = load_secrets(secrets_path, env=env)
    db = store if store is not None else MeshStore()
    auth_mode = resolve_auth_mode(cfg)
    bearer_token: str | None = None
    if auth_mode == "k8s_token":
        bearer_token = read_k8s_bearer_token(cfg)
        secret = ""
    else:
        secret = cfg.get("MESH_SHARED_SECRET", "").strip() or ensure_mesh_secret(secrets_path, env=env)
    self_peer = detect_self_peer_name(cfg)
    local_port = int(str(cfg.get("MESH_PORT") or DEFAULT_MESH_PORT))
    peers = discover_peers(cfg, default_port=local_port, peers_file=peers_file)

    if name == "peer_list":
        probe = bool(args.get("probe", True))
        timeout_s = max(0.3, min(float(args.get("timeout_s", 2.0) or 2.0), 15.0))
        results: list[dict[str, Any]] = []
        if probe and peers:
            with ThreadPoolExecutor(max_workers=min(8, len(peers))) as pool:
                futs = [
                    pool.submit(
                        _probe_peer_card,
                        ep,
                        secret=secret,
                        bearer_token=bearer_token,
                        self_peer=self_peer,
                        timeout_s=timeout_s,
                    )
                    for ep in peers
                ]
                results = [f.result() for f in futs]
        else:
            results = [
                {
                    "name": ep.name,
                    "url": ep.url,
                    "source": ep.source,
                    "ip": ep.ip,
                    "online": None,
                }
                for ep in peers
            ]
        return {
            "self": {
                "name": self_peer,
                "callback_url": build_self_callback_url(cfg, port=local_port),
                "port": local_port,
            },
            "peers": results,
            "online_count": sum(1 for r in results if r.get("online") is True),
            "total_count": len(results),
        }

    if name == "peer_delegate":
        ep = _resolve_peer(str(args["peer"]), peers)
        prompt = str(args["prompt"]).strip()
        if not prompt:
            raise ValueError("prompt must not be empty")
        title = str(args.get("title") or "").strip()
        model = validate_model_name(str(args.get("model") or ""))
        wait_seconds = max(0.0, min(float(args.get("wait_seconds", 15.0) or 0.0), 60.0))
        caller_conv_id = str(
            args.get("caller_conversation_id") or cfg.get("ANTIGRAVITY_CONVERSATION_ID") or ""
        ).strip()
        max_hops = max(1, min(int(args.get("max_hops", 3) or 3), 6))
        hop_count = max(0, int(args.get("hop_count", 0) or 0))

        # Propagate hop budget monotonically when chaining from an inbound mesh task.
        # Auto-lookup by `caller_conversation_id` ensures hop budgets propagate even if the LLM omits `parent_task_id`.
        parent_task_id = str(args.get("parent_task_id") or "").strip()
        parent = None
        if parent_task_id:
            parent_task_id = validate_task_id(parent_task_id)
            parent = db.get_task(parent_task_id)
        if parent is None and caller_conv_id:
            parent = db.find_inbound_by_conversation(caller_conv_id)
        if parent is not None:
            hop_count = max(hop_count, int(parent.get("hop_count", 0)))
            max_hops = min(max_hops, int(parent.get("max_hops", max_hops)))

        if hop_count >= max_hops:
            raise ValueError(
                f"Hop budget exhausted (hop_count={hop_count} >= max_hops={max_hops}); "
                "refusing chained delegation."
            )

        cc_channel = str(args.get("cc_discord_channel") or "").strip()
        if cc_channel and (not cc_channel.isdigit() or len(cc_channel) < 15 or len(cc_channel) > 22):
            raise ValueError("cc_discord_channel must be a valid numeric Discord snowflake ID")

        task_id = uuid.uuid4().hex
        callback_url = build_self_callback_url(cfg, port=local_port)

        db.upsert_task(
            task_id=task_id,
            direction="outbound",
            peer_name=ep.name,
            peer_url=ep.url,
            title=title,
            prompt=prompt,
            status="running",
            turn_count=1,
            hop_count=hop_count,
            max_hops=max_hops,
            caller_conversation_id=caller_conv_id,
            callback_url=callback_url,
            cc_discord_channel=cc_channel,
        )

        payload = {
            "task_id": task_id,
            "from_peer": self_peer,
            "title": title,
            "prompt": prompt,
            "model": model,
            "wait_seconds": wait_seconds,
            "hop_count": hop_count,
            "max_hops": max_hops,
            "caller_conversation_id": caller_conv_id,
            "follow_up": False,
        }
        try:
            code, resp = mesh_http_json(
                "POST",
                f"{ep.url}/tasks/send",
                secret=secret,
                bearer_token=bearer_token,
                peer=self_peer,
                payload=payload,
                timeout_s=wait_seconds + 15.0,
            )
        except Exception as exc:
            db.complete_task(task_id, status="failed", error_text=str(exc))
            raise RuntimeError(f"Failed reaching peer {ep.name} at {ep.url}: {exc}") from exc

        if code not in (200, 202):
            err_msg = str(resp.get("error") or resp)
            db.complete_task(task_id, status="failed", error_text=f"HTTP {code}: {err_msg}")
            raise RuntimeError(f"Peer {ep.name} rejected delegation (HTTP {code}): {err_msg}")

        remote_conv_id = str(resp.get("remote_conversation_id") or "")
        status = str(resp.get("status") or ("completed" if code == 200 else "running"))
        if status in ("completed", "failed"):
            db.complete_task(
                task_id,
                status=status,
                reply_text=str(resp.get("reply") or ""),
                artifacts=resp.get("artifacts") if isinstance(resp.get("artifacts"), list) else [],
                error_text=str(resp.get("error") or ""),
                remote_conversation_id=remote_conv_id,
                callback_sent=True,
            )
            return {
                "task_id": task_id,
                "peer": ep.name,
                "status": status,
                "remote_conversation_id": remote_conv_id,
                "reply": resp.get("reply", ""),
                "artifacts": resp.get("artifacts", []),
                "error": resp.get("error", ""),
            }

        # Never clobber `status` here: an ultra-fast callback may already have marked it completed
        db.set_remote_conversation_id(task_id, remote_conv_id)
        latest = db.get_task(task_id)
        if latest and latest.get("status") in ("completed", "failed"):
            return {
                "task_id": task_id,
                "peer": ep.name,
                "status": latest["status"],
                "remote_conversation_id": remote_conv_id,
                "reply": latest.get("reply_text", ""),
                "artifacts": latest.get("artifacts", []),
                "error": latest.get("error_text", ""),
            }

        return {
            "task_id": task_id,
            "peer": ep.name,
            "status": "running",
            "remote_conversation_id": remote_conv_id,
            "reactive_callback_registered": bool(caller_conv_id),
            "note": (
                "Task is running asynchronously on the sibling devcontainer. "
                + (
                    "You may end your turn; completion will wake this conversation reactively."
                    if caller_conv_id
                    else "Pass caller_conversation_id for automatic reactive wakeup, or check with peer_status(task_id=...)."
                )
            ),
        }

    if name == "peer_send":
        task_id = validate_task_id(str(args["task_id"]))
        prompt = str(args["prompt"]).strip()
        if not prompt:
            raise ValueError("prompt is required")
        existing = db.get_task(task_id)
        if existing is None or existing.get("direction") != "outbound":
            raise ValueError(f"Unknown outbound task_id: {task_id}")
        if existing.get("status") == "running":
            raise RuntimeError(
                f"Task {task_id} is still running on {existing['peer_name']}; wait for completion before sending a follow-up."
            )
        peer_url = str(existing.get("peer_url") or "").strip()
        if not peer_url:
            ep = _resolve_peer(str(existing["peer_name"]), peers)
            peer_url = ep.url
        wait_seconds = max(0.0, min(float(args.get("wait_seconds", 15.0) or 0.0), 60.0))

        updated = db.record_followup(task_id, prompt=prompt, status="running")
        payload = {
            "task_id": task_id,
            "from_peer": self_peer,
            "prompt": prompt,
            "wait_seconds": wait_seconds,
            "hop_count": int(existing.get("hop_count", 0)),
            "max_hops": int(existing.get("max_hops", 3)),
            "caller_conversation_id": existing.get("caller_conversation_id", ""),
            "follow_up": True,
        }
        try:
            code, resp = mesh_http_json(
                "POST",
                f"{peer_url}/tasks/send",
                secret=secret,
                bearer_token=bearer_token,
                peer=self_peer,
                payload=payload,
                timeout_s=wait_seconds + 15.0,
            )
        except Exception as exc:
            db.complete_task(
                task_id,
                status="failed",
                error_text=str(exc),
                expected_turn=int(updated["turn_count"]),
            )
            raise RuntimeError(f"Peer follow-up network error to {peer_url}: {exc}") from exc

        if code not in (200, 202):
            err_msg = str(resp.get("error") or resp)
            db.complete_task(
                task_id,
                status="failed",
                error_text=f"HTTP {code}: {err_msg}",
                expected_turn=int(updated["turn_count"]),
            )
            raise RuntimeError(f"Peer follow-up failed (HTTP {code}): {err_msg}")

        status = str(resp.get("status") or ("completed" if code == 200 else "running"))
        if status in ("completed", "failed"):
            db.complete_task(
                task_id,
                status=status,
                reply_text=str(resp.get("reply") or ""),
                artifacts=resp.get("artifacts") if isinstance(resp.get("artifacts"), list) else [],
                error_text=str(resp.get("error") or ""),
                callback_sent=True,
                expected_turn=int(updated["turn_count"]),
            )
            return {
                "task_id": task_id,
                "peer": existing["peer_name"],
                "turn_count": updated["turn_count"],
                "status": status,
                "reply": resp.get("reply", ""),
                "artifacts": resp.get("artifacts", []),
                "error": resp.get("error", ""),
            }

        return {
            "task_id": task_id,
            "peer": existing["peer_name"],
            "turn_count": updated["turn_count"],
            "status": "running",
            "remote_conversation_id": existing.get("remote_conversation_id", ""),
        }

    if name == "peer_status":
        task_id = str(args.get("task_id") or "").strip()
        if not task_id:
            tasks = db.list_tasks(
                direction=args.get("direction"),
                status=args.get("status"),
                limit=int(args.get("limit", 20) or 20),
            )
            return {"self": self_peer, "tasks": tasks, "count": len(tasks)}

        task_id = validate_task_id(task_id)
        task = db.get_task(task_id)
        if task is None:
            raise ValueError(f"Unknown task_id: {task_id}")

        refresh = bool(args.get("refresh", True))
        if (
            refresh
            and task["direction"] == "outbound"
            and task["status"] == "running"
            and task.get("peer_url")
        ):
            try:
                code, resp = mesh_http_json(
                    "GET",
                    f"{task['peer_url']}/tasks/{task_id}",
                    secret=secret,
                    bearer_token=bearer_token,
                    peer=self_peer,
                    timeout_s=5.0,
                )
                if code == 200 and isinstance(resp.get("task"), dict):
                    rt = resp["task"]
                    if rt.get("status") in ("completed", "failed"):
                        task = (
                            db.complete_task(
                                task_id,
                                status=str(rt["status"]),
                                reply_text=str(rt.get("reply_text") or ""),
                                artifacts=(
                                    rt.get("artifacts")
                                    if isinstance(rt.get("artifacts"), list)
                                    else []
                                ),
                                error_text=str(rt.get("error_text") or ""),
                                remote_conversation_id=str(
                                    rt.get("local_conversation_id") or ""
                                ),
                            )
                            or task
                        )
            except Exception as exc:
                task = dict(task)
                task["refresh_warning"] = str(exc)

        return {"task": task}

    if name == "peer_reply":
        task_id = validate_task_id(str(args["task_id"]))
        summary = str(args["summary"]).strip()
        status = str(args.get("status") or "completed").strip().lower()
        artifacts = args.get("artifacts") or []
        error_text = str(args.get("error") or "").strip()
        if not summary:
            raise ValueError("summary is required")

        local_daemon_url = f"http://127.0.0.1:{local_port}/tasks/reply"
        payload = {
            "task_id": task_id,
            "summary": summary,
            "status": status,
            "artifacts": artifacts,
            "error": error_text,
        }
        try:
            code, resp = mesh_http_json(
                "POST",
                local_daemon_url,
                secret=secret,
                bearer_token=bearer_token,
                peer=self_peer,
                payload=payload,
                timeout_s=10.0,
            )
            if code == 200:
                return resp
            raise RuntimeError(f"Local mesh daemon returned HTTP {code}: {resp}")
        except Exception as exc:
            existing = db.get_task(task_id)
            if existing is None or existing.get("direction") != "inbound":
                raise RuntimeError(f"Could not deliver peer_reply for {task_id}: {exc}") from exc
            updated = db.complete_task(
                task_id,
                status=status if status in ("completed", "failed") else "completed",
                reply_text=summary,
                artifacts=artifacts if isinstance(artifacts, list) else [],
                error_text=error_text,
            )
            if updated is None:
                raise RuntimeError(f"Could not deliver peer_reply for {task_id}: {exc}") from exc
            return {
                "task_id": task_id,
                "status": updated["status"],
                "callback_sent": False,
                "warning": f"Stored locally (daemon unreachable: {exc})",
            }

    raise ValueError(f"Unknown tool: {name}")


def handle_rpc(
    msg: Any,
    *,
    store: MeshStore | None = None,
    env: Mapping[str, str] | None = None,
    secrets_path: str | Path | None = None,
    peers_file: Path | None = None,
) -> dict[str, Any] | None:
    """Process a single JSON-RPC 2.0 request or notification."""
    return handle_mcp_jsonrpc(
        msg,
        server_name=SERVER_NAME,
        server_version=SERVER_VERSION,
        tools=TOOLS,
        dispatch_fn=lambda tool_name, tool_args: dispatch_tool(
            tool_name,
            tool_args,
            store=store,
            env=env,
            secrets_path=secrets_path,
            peers_file=peers_file,
        ),
    )


def main() -> None:
    run_mcp_stdio_loop(handle_rpc)


if __name__ == "__main__":
    main()
