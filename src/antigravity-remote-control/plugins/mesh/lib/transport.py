"""Zero-dependency redirect-safe HTTP client and MCP stdio JSON-RPC helper for `agy-mesh`."""

from __future__ import annotations

import json
import sys
from typing import Any, Callable, TextIO
import urllib.error
from urllib.parse import urlsplit
import urllib.request

from .auth import build_auth_headers

MAX_RESPONSE_BYTES = 2_097_152  # 2 MiB response ceiling


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject HTTP 3xx redirects so signed mesh headers can never be redirected to another host."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        raise urllib.error.HTTPError(
            req.full_url,
            code,
            f"HTTP redirect ({code}) refused for mesh security",
            headers,
            fp,
        )


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler())


def mesh_http_json(
    method: str,
    url: str,
    *,
    secret: str = "",
    peer: str,
    payload: dict[str, Any] | None = None,
    timeout_s: float = 10.0,
    bearer_token: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Perform an authenticated, redirect-disabled JSON HTTP request against a sibling `mesh/daemon`."""
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Unsupported mesh URL: {url!r}")
    req_path = parsed.path or "/"
    req_target = f"{req_path}?{parsed.query}" if parsed.query else req_path
    method_upper = method.upper()
    body = json.dumps(payload).encode("utf-8") if payload is not None else b""
    if bearer_token:
        headers = {
            "Authorization": f"Bearer {bearer_token}",
            "X-Mesh-Peer": peer,
        }
    else:
        headers = build_auth_headers(
            secret,
            peer=peer,
            method=method_upper,
            path=req_target,
            body=body,
        )
    headers["Accept"] = "application/json"
    if payload is not None:
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(
        url,
        data=body if method_upper in ("POST", "PUT", "PATCH") else None,
        headers=headers,
        method=method_upper,
    )
    try:
        with _NO_REDIRECT_OPENER.open(req, timeout=timeout_s) as resp:
            raw_bytes = resp.read(MAX_RESPONSE_BYTES + 1)
            if len(raw_bytes) > MAX_RESPONSE_BYTES:
                raise ValueError("Peer response exceeded 2 MiB safety limit")
            raw = raw_bytes.decode("utf-8", errors="replace")
            data = json.loads(raw) if raw.strip() else {}
            return int(resp.status), data if isinstance(data, dict) else {"data": data}
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(MAX_RESPONSE_BYTES).decode("utf-8", errors="replace")
            data = json.loads(raw) if raw.strip() else {"error": str(exc)}
        except Exception:
            data = {"error": str(exc)}
        finally:
            try:
                exc.close()
            except Exception:
                pass
        return int(exc.code), data if isinstance(data, dict) else {"error": str(data)}


def handle_mcp_jsonrpc(
    msg: Any,
    *,
    server_name: str,
    server_version: str,
    tools: list[dict[str, Any]],
    dispatch_fn: Callable[[str, dict[str, Any]], Any],
) -> dict[str, Any] | None:
    """Process a parsed JSON-RPC 2.0 message and return a response dict (or `None` for notifications)."""
    if not isinstance(msg, dict):
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32600, "message": "Invalid Request: expected JSON object"},
        }

    method = msg.get("method")
    if not isinstance(method, str) or not method:
        return {
            "jsonrpc": "2.0",
            "id": msg.get("id"),
            "error": {"code": -32600, "message": "Invalid Request: missing method"},
        }

    msg_id = msg.get("id")
    if msg_id is None and "id" not in msg:
        return None

    params = msg.get("params")
    if params is None:
        params = {}
    elif not isinstance(params, dict):
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32602, "message": "Invalid params: expected object"},
        }

    if method == "initialize":
        client_ver = str(params.get("protocolVersion") or "2024-11-05")
        protocol_ver = client_ver if client_ver.startswith("202") else "2024-11-05"
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": protocol_ver,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": server_name, "version": server_version},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": tools}}

    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"resources": []}}

    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"prompts": []}}

    if method == "tools/call":
        tool_name = params.get("name")
        tool_args = params.get("arguments") or {}
        if not isinstance(tool_name, str) or not tool_name:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32602, "message": "Invalid params: missing tool name"},
            }
        if not isinstance(tool_args, dict):
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": "Error: tool arguments must be an object"}],
                    "isError": True,
                },
            }
        try:
            output = dispatch_fn(tool_name, tool_args)
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(output, indent=2)}],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": f"Error: {exc}"}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def run_mcp_stdio_loop(
    handler_fn: Callable[[Any], dict[str, Any] | None],
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> None:
    """Read newline-delimited JSON-RPC messages from `stdin` and write responses to `stdout`."""
    in_stream = stdin if stdin is not None else sys.stdin
    out_stream = stdout if stdout is not None else sys.stdout

    for raw_line in in_stream:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            out_stream.write(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32700, "message": f"Parse error: {exc}"},
                    }
                )
                + "\n"
            )
            out_stream.flush()
            continue

        resp = handler_fn(req)
        if resp is not None:
            out_stream.write(json.dumps(resp) + "\n")
            out_stream.flush()
