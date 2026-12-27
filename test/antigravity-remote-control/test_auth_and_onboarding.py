"""Hermetic tests for fresh-PVC RemoteControl/onboarding sync, xdg-open, and bin/agy-auth."""

from __future__ import annotations

import http.server
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
INSTALL_SH = REPO_ROOT / "src" / "antigravity-remote-control" / "install.sh"
FEATURE_JSON = REPO_ROOT / "src" / "antigravity-remote-control" / "devcontainer-feature.json"
AGY_AUTH_PATH = REPO_ROOT / "bin" / "agy-auth"


def _extract_heredoc(target_path: str) -> str:
    text = INSTALL_SH.read_text(encoding="utf-8")
    pattern = re.compile(
        rf"cat << 'EOF' > {re.escape(target_path)}\n(.*?)\nEOF",
        re.DOTALL,
    )
    match = pattern.search(text)
    if not match:
        raise AssertionError(f"Could not find heredoc for {target_path} in {INSTALL_SH}")
    return match.group(1) + "\n"


def _load_agy_auth():
    loader = importlib.machinery.SourceFileLoader("agy_auth_mod", str(AGY_AUTH_PATH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _FakeLanguageServer:
    """Loopback LanguageServerService stub for testing start-antigravity and agy-auth."""

    def __init__(self, *, has_token: bool = False, has_token_status: int = 200, login_session=None):
        self.has_token = has_token
        self.has_token_status = has_token_status
        self.has_token_calls = 0
        self.login_session = login_session or {}
        self.jetbox_writes: list[dict] = []
        self.switch_calls: list[dict] = []
        self.submit_calls: list[dict] = []
        self.submit_handler = lambda code: {"accepted": True}
        self.port = _free_port()
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ok")

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode() or "{}") if length else {}
                assert self.headers.get("x-codeium-csrf-token") == "devcontainer-secret"
                rpc = self.path.rsplit("/", 1)[-1]
                if rpc == "HasAuthToken":
                    outer.has_token_calls += 1
                    status = outer.has_token_status
                    payload = {"hasToken": outer.has_token} if status == 200 else {"error": "not found"}
                elif rpc == "JetboxWriteState":
                    outer.jetbox_writes.append(body)
                    status, payload = 200, {}
                elif rpc == "GetLoginSession":
                    status, payload = 200, outer.login_session
                elif rpc == "SwitchLoginToAuthCode":
                    outer.switch_calls.append(body)
                    outer.login_session = {
                        "active": True,
                        "mode": "LOGIN_SESSION_MODE_AUTH_CODE",
                        "authUrl": "https://accounts.google.com/o/oauth2/auth?mode=code",
                    }
                    status, payload = 200, outer.login_session
                elif rpc == "SubmitLoginAuthCode":
                    outer.submit_calls.append(body)
                    status, payload = 200, outer.submit_handler(body.get("code", ""))
                    if payload.get("accepted"):
                        outer.has_token = True
                else:
                    status, payload = 404, {}
                raw = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, fmt, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_exc):
        self.server.shutdown()
        self.server.server_close()


class FeatureScriptTests(unittest.TestCase):
    def test_feature_version_and_shell_syntax(self):
        meta = json.loads(FEATURE_JSON.read_text(encoding="utf-8"))
        self.assertEqual(meta["version"], "1.10.0")
        with tempfile.TemporaryDirectory() as tmp:
            for target in [
                "/usr/local/bin/agy-upgrade",
                "/usr/local/bin/xdg-open",
                "/usr/local/bin/start-antigravity",
            ]:
                script_path = Path(tmp) / Path(target).name
                script_path.write_text(_extract_heredoc(target), encoding="utf-8")
                res = subprocess.run(["bash", "-n", str(script_path)], capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, f"bash -n failed for {target}: {res.stderr}")
            res = subprocess.run(["bash", "-n", str(INSTALL_SH)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)

    def test_xdg_open_logs_https_oauth_url_with_0600_mode(self):
        script = _extract_heredoc("/usr/local/bin/xdg-open")
        with tempfile.TemporaryDirectory() as tmp:
            xdg = Path(tmp) / "xdg-open"
            xdg.write_text(script, encoding="utf-8")
            xdg.chmod(0o755)
            home = Path(tmp) / "home"
            home.mkdir()
            env = {**os.environ, "HOME": str(home), "DISPLAY": "", "WAYLAND_DISPLAY": ""}

            url = "https://accounts.google.com/o/oauth2/v2/auth?redirect_uri=http%3A%2F%2Flocalhost%3A43219%2Fauth%2Fcallback&state=abc"
            res = subprocess.run([str(xdg), url], env=env, capture_output=True, text=True)
            self.assertEqual(res.returncode, 0)
            self.assertIn("Callback Port: 43219", res.stderr)

            auth_url_file = home / ".gemini" / "antigravity" / "auth.url"
            auth_log_file = home / ".gemini" / "antigravity" / "auth_urls.log"
            self.assertEqual(auth_url_file.read_text(encoding="utf-8").strip(), url)
            self.assertIn(url, auth_log_file.read_text(encoding="utf-8"))
            self.assertEqual(stat.S_IMODE(auth_url_file.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(auth_log_file.stat().st_mode), 0o600)

            # Non-HTTPS URLs must be ignored cleanly.
            res2 = subprocess.run([str(xdg), "javascript:alert(1)"], env=env, capture_output=True, text=True)
            self.assertEqual(res2.returncode, 0)
            self.assertEqual(auth_url_file.read_text(encoding="utf-8").strip(), url)


class StartAntigravityReconciliationTests(unittest.TestCase):
    """Execute the exact reconciliation/onboarding tail extracted from start-antigravity."""

    def _run_start_tail(
        self,
        home: Path,
        *,
        http_port: int,
        env_overrides: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        script = _extract_heredoc("/usr/local/bin/start-antigravity")
        opts_start = script.index("# Load build-time feature options")
        opts_end = script.index("# Ensure ports are released")
        post_start = script.index("query_has_auth_token()")
        harness = (
            "#!/bin/bash\nset -e\n"
            'PERSISTENT_BIN="${HOME}/.persistent/bin"\n'
            'mkdir -p "${HOME}/.gemini/antigravity" "${HOME}/.gemini/config" "${HOME}/.local/share/keyrings" "${PERSISTENT_BIN}"\n'
            'LS_CSRF_TOKEN="devcontainer-secret"\n'
            + script[opts_start:opts_end]
            + f'\nHTTP_PORT={http_port}\n'
            + script[post_start:]
        )
        env = {**os.environ, "HOME": str(home), "ANTIGRAVITY_CSRF_TOKEN": "decoy-agent-token"}
        env.pop("ANTIGRAVITY_ENABLE_REMOTE_CONTROL", None)
        env.pop("ANTIGRAVITY_ENABLE_LOCAL_INTERFACE", None)
        env.pop("ANTIGRAVITY_HOSTNAME", None)
        if env_overrides:
            env.update(env_overrides)
        return subprocess.run(["bash", "-c", harness], env=env, capture_output=True, text=True, timeout=20)

    def test_fresh_pvc_keyring_login_syncs_onboarding_and_creates_config(self):
        with _FakeLanguageServer(has_token=True) as ls, tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            # No antigravity-oauth-token file and no config.json — only gnome-keyring!
            keyring = home / ".local" / "share" / "keyrings" / "login.keyring"
            keyring.parent.mkdir(parents=True)
            keyring.write_bytes(b"keyring-bytes")

            res = self._run_start_tail(
                home,
                http_port=ls.port,
                env_overrides={
                    "ANTIGRAVITY_ENABLE_REMOTE_CONTROL": "true",
                    "ANTIGRAVITY_HOSTNAME": "supernote",
                },
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(len(ls.jetbox_writes), 1)
            self.assertEqual(
                ls.jetbox_writes[0],
                {
                    "appState": {"agentOnboardingCompleted": "AGENT_ONBOARDING_STATE_COMPLETED"},
                    "userConfig": {
                        "userSettings": {
                            "enableTerminalSandbox": False,
                            "permissionPreset": "AGENT_PERMISSION_PRESET_REQUEST_REVIEW",
                            "autoExecutionPolicy": "CASCADE_COMMANDS_AUTO_EXECUTION_OFF",
                        }
                    },
                },
            )
            cfg_path = home / ".gemini" / "config" / "config.json"
            self.assertTrue(cfg_path.is_file())
            self.assertEqual(stat.S_IMODE(cfg_path.stat().st_mode), 0o600)
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertIs(cfg["userSettings"]["remoteControlEnabled"], True)
            self.assertEqual(cfg["userSettings"]["remoteControlHostname"], "supernote")
            self.assertEqual(cfg["userSettings"]["cliRemoteControlHostname"], "supernote")

    def test_fresh_pvc_unauthenticated_still_persists_remote_control_config(self):
        with _FakeLanguageServer(has_token=False) as ls, tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            res = self._run_start_tail(
                home,
                http_port=ls.port,
                env_overrides={
                    "ANTIGRAVITY_ENABLE_REMOTE_CONTROL": "true",
                    "ANTIGRAVITY_HOSTNAME": "ws-ai",
                },
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(ls.jetbox_writes, [])
            cfg = json.loads((home / ".gemini" / "config" / "config.json").read_text(encoding="utf-8"))
            self.assertIs(cfg["userSettings"]["remoteControlEnabled"], True)
            self.assertEqual(cfg["userSettings"]["remoteControlHostname"], "ws-ai")
            self.assertEqual(cfg["userSettings"]["cliRemoteControlHostname"], "ws-ai")

    def test_existing_config_preserved_and_idempotent_when_unchanged(self):
        with _FakeLanguageServer(has_token=True) as ls, tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / ".gemini" / "antigravity").mkdir(parents=True)
            (home / ".gemini" / "antigravity" / "antigravity_state.pbtxt").write_text(
                "agent_onboarding_completed: AGENT_ONBOARDING_STATE_COMPLETED\n",
                encoding="utf-8",
            )
            cfg_path = home / ".gemini" / "config" / "config.json"
            cfg_path.parent.mkdir(parents=True)
            original = {
                "plugins": {"mesh": {"enabled": True}},
                "userSettings": {
                    "permissionPreset": "AGENT_PERMISSION_PRESET_TURBO",
                    "enableTerminalSandbox": False,
                    "remoteControlEnabled": True,
                    "remoteControlHostname": "devtools",
                    "cliRemoteControlHostname": "devtools",
                },
            }
            cfg_path.write_text(json.dumps(original), encoding="utf-8")
            inode_before = cfg_path.stat().st_ino

            res = self._run_start_tail(
                home,
                http_port=ls.port,
                env_overrides={
                    "ANTIGRAVITY_ENABLE_REMOTE_CONTROL": "true",
                    "ANTIGRAVITY_HOSTNAME": "devtools",
                },
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(ls.jetbox_writes, [])
            # Compact JSON vs jq pretty JSON must not trigger a rewrite when semantically identical.
            self.assertEqual(cfg_path.stat().st_ino, inode_before)

            # Flipping ANTIGRAVITY_ENABLE_REMOTE_CONTROL=false updates only that field.
            res2 = self._run_start_tail(
                home,
                http_port=ls.port,
                env_overrides={"ANTIGRAVITY_ENABLE_REMOTE_CONTROL": "false"},
            )
            self.assertEqual(res2.returncode, 0, res2.stderr)
            updated = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertIs(updated["userSettings"]["remoteControlEnabled"], False)
            self.assertEqual(updated["userSettings"]["permissionPreset"], "AGENT_PERMISSION_PRESET_TURBO")
            self.assertEqual(updated["plugins"], {"mesh": {"enabled": True}})

    def test_legacy_server_without_has_auth_token_falls_back_to_token_file(self):
        with _FakeLanguageServer(has_token_status=404) as ls, tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            token_path = home / ".gemini" / "antigravity" / "antigravity-oauth-token"
            token_path.parent.mkdir(parents=True)
            token_path.write_text("dummy", encoding="utf-8")

            res = self._run_start_tail(home, http_port=ls.port)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(len(ls.jetbox_writes), 1)

    def test_invalid_port_option_sets_zero_ports_and_reconciles_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            script = _extract_heredoc("/usr/local/bin/start-antigravity")
            opts_start = script.index("# Load build-time feature options")
            opts_end = script.index("# Ensure ports are released")
            post_start = script.index("query_has_auth_token()")
            harness = (
                "#!/bin/bash\nset -e\n"
                'PERSISTENT_BIN="${HOME}/.persistent/bin"\n'
                'mkdir -p "${HOME}/.gemini/antigravity" "${HOME}/.gemini/config" "${PERSISTENT_BIN}"\n'
                'LS_CSRF_TOKEN="devcontainer-secret"\n'
                + script[opts_start:opts_end]
                + '\necho "PORTS=${HTTP_PORT}:${HTTPS_PORT}"\n'
                + script[post_start:]
            )
            env = {
                **os.environ,
                "HOME": str(home),
                "ANTIGRAVITY_ENABLE_LOCAL_INTERFACE": "false",
                "ANTIGRAVITY_HOSTNAME": "headless-box",
            }
            res = subprocess.run(["bash", "-c", harness], env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("PORTS=0:0", res.stdout)
            cfg = json.loads((home / ".gemini" / "config" / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["userSettings"]["remoteControlHostname"], "headless-box")


class AgyAuthTests(unittest.TestCase):
    def setUp(self):
        self.mod = _load_agy_auth()

    def test_extract_callback_port_and_auth_code(self):
        encoded = "https://accounts.google.com/o/oauth2/auth?redirect_uri=http%3A%2F%2Flocalhost%3A45678%2Fauth%2Fcallback"
        self.assertEqual(self.mod.extract_callback_port(encoded), 45678)
        raw = "https://accounts.google.com/o/oauth2/auth?redirect_uri=http://127.0.0.1:51234/auth/callback"
        self.assertEqual(self.mod.extract_callback_port(raw), 51234)
        self.assertIsNone(self.mod.extract_callback_port("https://accounts.google.com/o/oauth2/auth?redirect_uri=https://evil.example:443/cb"))
        self.assertIsNone(self.mod.extract_callback_port("http://accounts.google.com/o/oauth2/auth?redirect_uri=http://localhost:9999/cb"))
        self.assertEqual(self.mod.extract_auth_code("http://localhost:45678/auth/callback?code=4/abc123&state=xyz"), "4/abc123")
        self.assertEqual(self.mod.extract_auth_code("  4/rawcode  "), "4/rawcode")

    def test_resolve_target_handles_plain_and_ws_prefix_and_pins_ready_pod(self):
        def fake_kubectl(args, **_kwargs):
            if args[:3] == ["get", "deployment/demo", "-n"]:
                return subprocess.CompletedProcess(args, 1, "", "not found")
            if args[:3] == ["get", "deployment/ws-demo", "-n"]:
                return subprocess.CompletedProcess(
                    args,
                    0,
                    json.dumps({"spec": {"selector": {"matchLabels": {"app": "ws-demo"}}}}),
                    "",
                )
            if args[:2] == ["get", "pods"]:
                return subprocess.CompletedProcess(
                    args,
                    0,
                    json.dumps(
                        {
                            "items": [
                                {
                                    "metadata": {"name": "ws-demo-old", "deletionTimestamp": "2026-12-27T00:00:00Z"},
                                    "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}]},
                                },
                                {
                                    "metadata": {"name": "ws-demo-abc123"},
                                    "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}]},
                                },
                            ]
                        }
                    ),
                    "",
                )
            raise AssertionError(f"Unexpected kubectl call: {args}")

        with mock.patch.object(self.mod, "run_kubectl", side_effect=fake_kubectl):
            name, target = self.mod.resolve_target("demo", "devcontainers")
        self.assertEqual(name, "ws-demo")
        self.assertEqual(target, "pod/ws-demo-abc123")

    def _wire_fake_ls_to_agy_auth(self, ls: _FakeLanguageServer, home: Path):
        """Route agy-auth's `run_kubectl` exec calls straight to the local loopback stub."""

        def fake_kubectl(args, input_text=None, **_kwargs):
            if args[:2] == ["get", "pod/ws-demo-1"]:
                return subprocess.CompletedProcess(args, 0, "{}", "")
            if args[0] == "exec":
                script = args[-1]
                env = {**os.environ, "HOME": str(home)}
                return subprocess.run(
                    ["python3", "-c", script],
                    input=input_text,
                    env=env,
                    text=True,
                    capture_output=True,
                    timeout=10,
                )
            raise AssertionError(f"Unexpected kubectl args: {args}")

        return fake_kubectl

    def test_loopback_flow_forwards_ephemeral_port_and_syncs_onboarding(self):
        cb_port = _free_port()
        session = {
            "active": True,
            "mode": "LOGIN_SESSION_MODE_LOOPBACK",
            "authUrl": f"https://accounts.google.com/o/oauth2/auth?redirect_uri=http%3A%2F%2Flocalhost%3A{cb_port}%2Fauth%2Fcallback",
        }
        with _FakeLanguageServer(has_token=False, login_session=session) as ls, tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            forwarded_cmds = []

            class FakePopen:
                def __init__(self, cmd, **_kwargs):
                    forwarded_cmds.append(cmd)
                    self.stderr = io.StringIO("")
                    self._terminated = False
                    # Simulate kubectl port-forward binding and browser completing OAuth.
                    threading.Timer(0.1, lambda: setattr(ls, "has_token", True)).start()

                def poll(self):
                    return 0 if self._terminated else None

                def terminate(self):
                    self._terminated = True

                def kill(self):
                    self._terminated = True

                def wait(self, timeout=None):
                    return 0

            real_popen = subprocess.Popen

            def fake_popen(cmd, **kwargs):
                if cmd[:2] == ["kubectl", "port-forward"]:
                    return FakePopen(cmd, **kwargs)
                return real_popen(cmd, **kwargs)

            with (
                mock.patch.object(self.mod, "run_kubectl", side_effect=self._wire_fake_ls_to_agy_auth(ls, home)),
                mock.patch.object(self.mod.subprocess, "Popen", side_effect=fake_popen),
                mock.patch.object(self.mod, "wait_for_local_port", return_value=True),
                mock.patch.object(self.mod, "local_port_in_use", return_value=False),
                mock.patch.object(self.mod.time, "sleep", return_value=None),
            ):
                rc = self.mod.main(["pod/ws-demo-1", "--port", str(ls.port), "--no-open"])

            self.assertEqual(rc, 0)
            self.assertEqual(
                forwarded_cmds[0],
                ["kubectl", "port-forward", "-n", "devcontainers", "pod/ws-demo-1", f"{cb_port}:{cb_port}"],
            )
            self.assertEqual(len(ls.jetbox_writes), 1)

    def test_auth_code_flow_switches_retries_and_syncs_onboarding(self):
        session = {
            "active": True,
            "mode": "LOGIN_SESSION_MODE_LOOPBACK",
            "authUrl": "https://accounts.google.com/o/oauth2/auth?redirect_uri=http%3A%2F%2Flocalhost%3A49999%2Fauth%2Fcallback",
        }
        with _FakeLanguageServer(has_token=False, login_session=session) as ls, tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            attempts = {"n": 0}

            def submit_handler(code):
                attempts["n"] += 1
                if code == "bad":
                    return {"accepted": False, "retryError": "invalid code"}
                return {"accepted": True}

            ls.submit_handler = submit_handler
            inputs = iter(["bad", "http://localhost:49999/auth/callback?code=good-code"])

            with (
                mock.patch.object(self.mod, "run_kubectl", side_effect=self._wire_fake_ls_to_agy_auth(ls, home)),
                mock.patch("builtins.input", side_effect=lambda _prompt: next(inputs)),
            ):
                rc = self.mod.main(["pod/ws-demo-1", "--port", str(ls.port), "--mode", "auth-code", "--no-open"])

            self.assertEqual(rc, 0)
            self.assertEqual(ls.switch_calls, [{"openBrowser": False}])
            self.assertEqual(ls.submit_calls, [{"code": "bad"}, {"code": "good-code"}])
            self.assertEqual(len(ls.jetbox_writes), 1)

    def test_check_and_stale_fallback_suppression(self):
        with _FakeLanguageServer(has_token=False, login_session={"active": False}) as ls, tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            auth_file = home / ".gemini" / "antigravity" / "auth.url"
            auth_file.parent.mkdir(parents=True)
            auth_file.write_text(
                "https://accounts.google.com/o/oauth2/auth?redirect_uri=http%3A%2F%2Flocalhost%3A41111%2Fauth%2Fcallback\n",
                encoding="utf-8",
            )
            with mock.patch.object(self.mod, "run_kubectl", side_effect=self._wire_fake_ls_to_agy_auth(ls, home)):
                rc = self.mod.main(["pod/ws-demo-1", "--port", str(ls.port), "--no-open"])
                # Must NOT replay stale auth.url when GetLoginSession explicitly reports active=false.
                self.assertEqual(rc, 1)

                buf = io.StringIO()
                with mock.patch("sys.stdout", buf):
                    rc_check = self.mod.main(["pod/ws-demo-1", "--port", str(ls.port), "--check"])
                self.assertEqual(rc_check, 0)
                self.assertIn('"loginActive": false', buf.getvalue())


if __name__ == "__main__":
    unittest.main()
