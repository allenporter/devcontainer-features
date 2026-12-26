"""Secrets, atomic `secrets.env` locking, and mandatory HMAC-SHA256 + replay-protected auth."""

from __future__ import annotations

import base64
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import tempfile
import threading
import time
from typing import Any, Callable, Mapping
import urllib.error
import urllib.request

DEFAULT_SECRETS_FILE = "/workspaces/.persistent/secrets.env"
SECRET_ENV_KEY = "MESH_SHARED_SECRET"
SECRET_FILE_ENV_KEY = "MESH_SECRET_FILE"
AUTH_MODE_ENV_KEY = "MESH_AUTH_MODE"
K8S_TOKEN_FILE_ENV_KEY = "MESH_K8S_TOKEN_FILE"
K8S_AUDIENCE_ENV_KEY = "MESH_K8S_AUDIENCE"
ALLOWED_NAMESPACE_ENV_KEY = "MESH_ALLOWED_NAMESPACE"
SA_PREFIX_ENV_KEY = "MESH_SA_PREFIX"
PEER_PREFIX_ENV_KEY = "MESH_PEER_PREFIX"
DEFAULT_K8S_TOKEN_FILE = "/var/run/secrets/agy-mesh/token"
DEFAULT_K8S_AUDIENCE = "agy-mesh"
DEFAULT_K8S_CA_FILE = "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"
DEFAULT_K8S_SA_TOKEN_FILE = "/var/run/secrets/kubernetes.io/serviceaccount/token"
DEFAULT_ALLOWED_NAMESPACE = "devcontainers"
DEFAULT_SA_PREFIX = "sa-"
DEFAULT_PEER_PREFIX = ""
MAX_TIMESTAMP_SKEW_SECONDS = 300
DEFAULT_MAX_NONCES = 4096
DEFAULT_TOKEN_CACHE_TTL_S = 60.0
DEFAULT_TOKEN_NEGATIVE_TTL_S = 10.0
DEFAULT_TOKEN_CACHE_MAX_ENTRIES = 256
DEFAULT_TOKENREVIEW_MAX_PER_S = 10.0
_SA_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,59}$")
_JWT_SEG_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def resolve_secrets_path(
    secrets_path: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Resolve `secrets.env` from explicit arg, `MESH_SECRETS_FILE`, or default path."""
    src = env if env is not None else os.environ
    raw = (
        secrets_path
        or str(src.get("MESH_SECRETS_FILE") or "").strip()
        or DEFAULT_SECRETS_FILE
    )
    return Path(raw)


def _parse_env_lines(text: str) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            parsed[key] = val
    return parsed


def read_secret_file(secret_file: str | Path) -> str:
    """Read a dedicated secret file (raw single-token Kubernetes Secret mount or `KEY=VALUE`)."""
    path = Path(secret_file)
    if not path.is_file():
        return ""
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return ""
    kv = _parse_env_lines(raw)
    if SECRET_ENV_KEY in kv and kv[SECRET_ENV_KEY].strip():
        return kv[SECRET_ENV_KEY].strip()
    # Raw single-line mounted Kubernetes Secret token
    first_non_comment = next(
        (ln.strip() for ln in raw.splitlines() if ln.strip() and not ln.strip().startswith("#")),
        "",
    )
    return first_non_comment


def load_secrets(
    secrets_path: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Load fallback `secrets.env` values while preserving explicit container `os.environ` precedence."""
    base_env = dict(env if env is not None else os.environ)
    merged: dict[str, str] = {}
    path = resolve_secrets_path(secrets_path, env=base_env)
    if path.is_file():
        merged.update(_parse_env_lines(path.read_text(encoding="utf-8")))

    # Explicit non-empty environment variables (e.g. Kubernetes Secret env injection) always win
    for key, val in base_env.items():
        if val != "" or key not in merged:
            merged[key] = val

    # Dedicated MESH_SECRET_FILE overrides fallback secrets.env when MESH_SHARED_SECRET isn't in env
    if not str(base_env.get(SECRET_ENV_KEY) or "").strip():
        secret_file = str(merged.get(SECRET_FILE_ENV_KEY) or "").strip()
        if secret_file:
            file_token = read_secret_file(secret_file)
            if file_token:
                merged[SECRET_ENV_KEY] = file_token
    return merged


def ensure_mesh_secret(
    secrets_path: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve `MESH_SHARED_SECRET` (K8s env > `MESH_SECRET_FILE` > `secrets.env`), provisioning if needed."""
    # When running against container/injected env (not a bare file-only test), check env & MESH_SECRET_FILE first
    if env is not None or secrets_path is None:
        src = env if env is not None else os.environ
        direct = str(src.get(SECRET_ENV_KEY) or "").strip()
        if direct:
            return direct
        sec_file_raw = str(src.get(SECRET_FILE_ENV_KEY) or "").strip()
        if sec_file_raw:
            from_file = read_secret_file(sec_file_raw)
            if from_file:
                return from_file

    target = resolve_secrets_path(secrets_path, env=env)
    # Fast lock-free read path when already provisioned in target file
    file_kv = _parse_env_lines(target.read_text(encoding="utf-8")) if target.is_file() else {}
    existing = file_kv.get(SECRET_ENV_KEY, "").strip()
    if existing:
        if target.is_file():
            try:
                if (target.stat().st_mode & 0o777) != 0o600:
                    os.chmod(target, 0o600)
            except OSError:
                pass
        return existing

    target.parent.mkdir(parents=True, exist_ok=True)
    lock_path = target.parent / f".{target.name}.lock"
    lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        # Re-read under exclusive lock to avoid concurrent double-provisioning
        locked_kv = _parse_env_lines(target.read_text(encoding="utf-8")) if target.is_file() else {}
        existing_locked = locked_kv.get(SECRET_ENV_KEY, "").strip()
        if existing_locked:
            return existing_locked

        token = secrets.token_urlsafe(32)
        existing_text = target.read_text(encoding="utf-8") if target.is_file() else ""
        prefix = ""
        if existing_text:
            prefix = existing_text if existing_text.endswith("\n") else f"{existing_text}\n"
            prefix += "\n"

        new_text = (
            f"{prefix}# Shared inter-container authentication secret for agy-mesh\n"
            f"{SECRET_ENV_KEY}={token}\n"
        )

        tmp_fd, tmp_name = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
        )
        try:
            os.chmod(tmp_name, 0o600)
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as handle:
                handle.write(new_text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, str(target))
            os.chmod(target, 0o600)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        return token
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally:
            os.close(lock_fd)


class NonceReplayCache:
    """Thread-safe bounded replay cache rejecting duplicate `(peer, nonce)` within TTL."""

    def __init__(
        self,
        *,
        ttl_s: int = MAX_TIMESTAMP_SKEW_SECONDS,
        max_entries: int = DEFAULT_MAX_NONCES,
    ) -> None:
        self.ttl_s = ttl_s
        self.max_entries = max_entries
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()

    def check_and_record(self, key: str, *, now: float | None = None) -> bool:
        """Return True if `key` is fresh and recorded; False if already seen within TTL."""
        cur = time.time() if now is None else now
        cutoff = cur - self.ttl_s
        with self._lock:
            # Prune expired entries lazily
            if len(self._seen) >= self.max_entries or len(self._seen) % 64 == 0:
                expired = [k for k, ts in self._seen.items() if ts < cutoff]
                for k in expired:
                    self._seen.pop(k, None)
            if key in self._seen and self._seen[key] >= cutoff:
                return False
            if len(self._seen) >= self.max_entries:
                # Evict oldest entry to keep memory strictly bounded
                oldest = min(self._seen.items(), key=lambda kv: kv[1])[0]
                self._seen.pop(oldest, None)
            self._seen[key] = cur
            return True


def compute_signature(
    secret: str,
    *,
    peer: str,
    timestamp: str,
    nonce: str,
    method: str,
    path: str,
    body: bytes,
) -> str:
    """Compute hex HMAC-SHA256 binding peer, timestamp, nonce, HTTP method, path, and body hash."""
    body_sha = hashlib.sha256(body).hexdigest()
    canonical = f"{peer}\n{timestamp}\n{nonce}\n{method.upper()}\n{path}\n{body_sha}".encode(
        "utf-8"
    )
    return hmac.new(secret.encode("utf-8"), canonical, hashlib.sha256).hexdigest()


def build_auth_headers(
    secret: str,
    *,
    peer: str,
    method: str,
    path: str,
    body: bytes = b"",
    now: float | None = None,
    nonce: str | None = None,
) -> dict[str, str]:
    """Build mandatory HMAC-SHA256 mesh headers (never transmits raw shared secret on the wire)."""
    ts = str(int(time.time() if now is None else now))
    req_nonce = nonce or secrets.token_hex(16)
    sig = compute_signature(
        secret,
        peer=peer,
        timestamp=ts,
        nonce=req_nonce,
        method=method,
        path=path,
        body=body,
    )
    return {
        "X-Mesh-Peer": peer,
        "X-Mesh-Timestamp": ts,
        "X-Mesh-Nonce": req_nonce,
        "X-Mesh-Signature": sig,
    }


def verify_auth_headers(
    headers: Mapping[str, str],
    *,
    method: str,
    path: str,
    body: bytes,
    expected_secret: str,
    replay_cache: NonceReplayCache | None = None,
    now: float | None = None,
    max_skew_s: int = MAX_TIMESTAMP_SKEW_SECONDS,
) -> tuple[bool, str, str]:
    """Verify mandatory HMAC-SHA256 signature, clock skew, method/path binding, and nonce freshness.

    Returns `(ok, reason, authenticated_peer)`.
    """
    if not expected_secret:
        return False, "missing_server_secret", ""

    lowered = {k.lower(): v for k, v in headers.items()}
    peer = lowered.get("x-mesh-peer", "").strip().lower()
    ts_raw = lowered.get("x-mesh-timestamp", "").strip()
    nonce = lowered.get("x-mesh-nonce", "").strip()
    sig_raw = lowered.get("x-mesh-signature", "").strip()

    if not peer or not ts_raw or not nonce or not sig_raw:
        return False, "missing_hmac_headers", ""
    if len(peer) > 64 or any(c in peer for c in ("\r", "\n", " ", "\t", "/")):
        return False, "invalid_peer_header", ""
    if len(nonce) < 8 or len(nonce) > 128:
        return False, "invalid_nonce", ""

    try:
        ts_int = int(ts_raw)
    except ValueError:
        return False, "invalid_timestamp", ""

    current = int(time.time() if now is None else now)
    if abs(current - ts_int) > max_skew_s:
        return False, "timestamp_out_of_window", ""

    expected_sig = compute_signature(
        expected_secret,
        peer=peer,
        timestamp=ts_raw,
        nonce=nonce,
        method=method,
        path=path,
        body=body,
    )
    if not hmac.compare_digest(sig_raw.lower(), expected_sig.lower()):
        return False, "invalid_signature", ""

    if replay_cache is not None:
        if not replay_cache.check_and_record(f"{peer}:{nonce}", now=float(current)):
            return False, "replayed_nonce", ""

    return True, "ok", peer


def resolve_auth_mode(env: Mapping[str, str] | None = None) -> str:
    """Resolve mesh auth mode: explicit `MESH_AUTH_MODE`, auto `k8s_token` if mounted, else `hmac`."""
    src = env if env is not None else os.environ
    explicit = str(src.get(AUTH_MODE_ENV_KEY) or "").strip().lower()
    if explicit in ("k8s_token", "k8s", "tokenreview"):
        return "k8s_token"
    if explicit in ("hmac", "shared_secret"):
        return "hmac"
    token_file = Path(str(src.get(K8S_TOKEN_FILE_ENV_KEY) or DEFAULT_K8S_TOKEN_FILE))
    if token_file.is_file():
        return "k8s_token"
    return "hmac"


def read_k8s_bearer_token(env: Mapping[str, str] | None = None) -> str:
    """Read the kubelet-projected ServiceAccount JWT from `MESH_K8S_TOKEN_FILE`."""
    src = env if env is not None else os.environ
    token_path = Path(str(src.get(K8S_TOKEN_FILE_ENV_KEY) or DEFAULT_K8S_TOKEN_FILE))
    if not token_path.is_file():
        return ""
    return token_path.read_text(encoding="utf-8").strip()


def service_account_to_peer_name(
    username: str,
    *,
    allowed_namespace: str = DEFAULT_ALLOWED_NAMESPACE,
    sa_prefix: str = DEFAULT_SA_PREFIX,
    peer_prefix: str = DEFAULT_PEER_PREFIX,
) -> str | None:
    """Map `system:serviceaccount:<ns>:<sa_prefix><name>` to `<peer_prefix><name>`.

    Strict prefix check prevents `default`, controller SAs, or colliding prefixes from gaining identity.
    """
    parts = str(username or "").strip().split(":")
    if len(parts) != 4 or parts[0] != "system" or parts[1] != "serviceaccount":
        return None
    ns, sa_name = parts[2].strip().lower(), parts[3].strip().lower()
    if not ns or not sa_name or ns != allowed_namespace.strip().lower():
        return None
    norm_sa_prefix = sa_prefix.strip().lower()
    norm_peer_prefix = peer_prefix.strip().lower()
    if not norm_sa_prefix:
        if not _SA_NAME_RE.fullmatch(sa_name) or sa_name == "default":
            return None
        suffix = sa_name
    else:
        if not sa_name.startswith(norm_sa_prefix):
            return None
        suffix = sa_name[len(norm_sa_prefix) :]
        if not _SA_NAME_RE.fullmatch(suffix):
            return None
    if norm_peer_prefix and suffix.startswith(norm_peer_prefix):
        return None
    return f"{norm_peer_prefix}{suffix}"


def _jwt_precheck(token: str, *, now_epoch: float | None = None) -> tuple[bool, float | None]:
    """Untrusted structural + `exp` pre-check before hitting the K8s `TokenReview` API.

    Returns `(looks_valid, remaining_ttl_seconds_or_none)`. Never replaces server verification.
    """
    if not token or len(token) > 4096:
        return False, None
    segments = token.split(".")
    if len(segments) != 3 or not all(_JWT_SEG_RE.fullmatch(s) for s in segments):
        return False, None
    try:
        payload_b64 = segments[1] + "=" * (-len(segments[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64.encode("ascii")).decode("utf-8"))
    except Exception:
        return False, None
    if not isinstance(payload, dict):
        return False, None
    exp = payload.get("exp")
    if exp is not None:
        if not isinstance(exp, (int, float)):
            return False, None
        cur_epoch = time.time() if now_epoch is None else now_epoch
        remaining = float(exp) - cur_epoch
        if remaining <= 0:
            return False, None
        return True, remaining
    return True, None


class TokenReviewCache:
    """Bounded positive/negative cache and rate limiter for `TokenReview` API calls."""

    def __init__(
        self,
        *,
        ttl_s: float = DEFAULT_TOKEN_CACHE_TTL_S,
        negative_ttl_s: float = DEFAULT_TOKEN_NEGATIVE_TTL_S,
        max_entries: int = DEFAULT_TOKEN_CACHE_MAX_ENTRIES,
        max_reviews_per_s: float = DEFAULT_TOKENREVIEW_MAX_PER_S,
    ) -> None:
        self.ttl_s = ttl_s
        self.negative_ttl_s = negative_ttl_s
        self.max_entries = max_entries
        self.max_reviews_per_s = max(1.0, float(max_reviews_per_s))
        self._entries: dict[str, tuple[str | None, float]] = {}
        self._review_timestamps: list[float] = []
        self._lock = threading.Lock()

    @staticmethod
    def _digest(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def lookup(self, token: str, *, now: float | None = None) -> tuple[bool, str | None]:
        """Return `(hit, peer_name_or_none)` where `hit=True, peer_name=None` is a negative hit."""
        cur = time.monotonic() if now is None else now
        key = self._digest(token)
        with self._lock:
            item = self._entries.get(key)
            if item is None:
                return False, None
            peer_name, expires_at = item
            if cur >= expires_at:
                self._entries.pop(key, None)
                return False, None
            return True, peer_name

    def get(self, token: str, *, now: float | None = None) -> str | None:
        hit, peer = self.lookup(token, now=now)
        return peer if hit else None

    def put(
        self,
        token: str,
        peer_name: str,
        *,
        ttl_cap_s: float | None = None,
        now: float | None = None,
    ) -> None:
        cur = time.monotonic() if now is None else now
        effective_ttl = self.ttl_s if ttl_cap_s is None else min(self.ttl_s, max(1.0, ttl_cap_s))
        self._store(self._digest(token), peer_name, cur + effective_ttl, cur)

    def put_negative(self, token: str, *, now: float | None = None) -> None:
        cur = time.monotonic() if now is None else now
        self._store(self._digest(token), None, cur + self.negative_ttl_s, cur)

    def allow_review(self, *, now: float | None = None) -> bool:
        cur = time.monotonic() if now is None else now
        cutoff = cur - 1.0
        with self._lock:
            self._review_timestamps = [t for t in self._review_timestamps if t > cutoff]
            if len(self._review_timestamps) >= self.max_reviews_per_s:
                return False
            self._review_timestamps.append(cur)
            return True

    def _store(self, key: str, value: str | None, expires_at: float, cur: float) -> None:
        with self._lock:
            if len(self._entries) >= self.max_entries:
                expired = [k for k, (_p, exp) in self._entries.items() if cur >= exp]
                for k in expired:
                    self._entries.pop(k, None)
            if len(self._entries) >= self.max_entries:
                oldest = min(self._entries.items(), key=lambda kv: kv[1][1])[0]
                self._entries.pop(oldest, None)
            self._entries[key] = (value, expires_at)


def call_k8s_tokenreview(
    token: str,
    *,
    audience: str = DEFAULT_K8S_AUDIENCE,
    timeout_s: float = 5.0,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Validate a projected SA token via the in-cluster Kubernetes `TokenReview` API."""
    src = env if env is not None else os.environ
    host = str(src.get("KUBERNETES_SERVICE_HOST") or "").strip()
    port = str(src.get("KUBERNETES_SERVICE_PORT_HTTPS") or src.get("KUBERNETES_SERVICE_PORT") or "443").strip()
    if not host:
        raise RuntimeError("KUBERNETES_SERVICE_HOST is not set")
    netloc_host = f"[{host}]" if ":" in host else host
    url = f"https://{netloc_host}:{port}/apis/authentication.k8s.io/v1/tokenreviews"

    reviewer_token_path = Path(DEFAULT_K8S_SA_TOKEN_FILE)
    if not reviewer_token_path.is_file():
        raise RuntimeError(f"ServiceAccount token not found at {reviewer_token_path}")
    reviewer_token = reviewer_token_path.read_text(encoding="utf-8").strip()

    ca_path = Path(DEFAULT_K8S_CA_FILE)
    ssl_ctx = ssl.create_default_context(cafile=str(ca_path)) if ca_path.is_file() else ssl.create_default_context()

    body = json.dumps(
        {
            "apiVersion": "authentication.k8s.io/v1",
            "kind": "TokenReview",
            "spec": {"token": token, "audiences": [audience]},
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Authorization": f"Bearer {reviewer_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, context=ssl_ctx, timeout=timeout_s) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    return data if isinstance(data, dict) else {}


def verify_k8s_auth_headers(
    headers: Mapping[str, str],
    *,
    expected_audience: str = DEFAULT_K8S_AUDIENCE,
    allowed_namespace: str = DEFAULT_ALLOWED_NAMESPACE,
    sa_prefix: str = DEFAULT_SA_PREFIX,
    peer_prefix: str = DEFAULT_PEER_PREFIX,
    token_cache: TokenReviewCache | None = None,
    tokenreview_fn: Callable[..., dict[str, Any]] | None = None,
    env: Mapping[str, str] | None = None,
    skip_jwt_precheck: bool = False,
) -> tuple[bool, str, str]:
    """Authenticate an inbound request via kubelet-projected ServiceAccount JWT + `TokenReview`.

    Returns `(ok, reason, verified_peer_name)`.
    """
    lowered = {k.lower(): v for k, v in headers.items()}
    authz = lowered.get("authorization", "").strip()
    if not authz.lower().startswith("bearer "):
        return False, "missing_bearer_token", ""
    token = authz[7:].strip()
    if not token or len(token) > 4096:
        return False, "invalid_bearer_token", ""

    remaining_ttl: float | None = None
    if not skip_jwt_precheck:
        looks_valid, remaining_ttl = _jwt_precheck(token)
        if not looks_valid:
            return False, "invalid_jwt_format_or_expired", ""

    verified_peer: str | None = None
    if token_cache is not None:
        hit, cached_peer = token_cache.lookup(token)
        if hit:
            if cached_peer is None:
                return False, "token_not_authenticated", ""
            verified_peer = cached_peer

    if verified_peer is None:
        if token_cache is not None and not token_cache.allow_review():
            return False, "tokenreview_rate_limited", ""
        reviewer = tokenreview_fn or call_k8s_tokenreview
        try:
            review = reviewer(token, audience=expected_audience, env=env)
        except Exception:
            if token_cache is not None:
                token_cache.put_negative(token)
            return False, "tokenreview_error", ""
        status = review.get("status") if isinstance(review, dict) else None
        if not isinstance(status, dict) or status.get("authenticated") is not True:
            if token_cache is not None:
                token_cache.put_negative(token)
            return False, "token_not_authenticated", ""
        audiences = status.get("audiences") or []
        if expected_audience and expected_audience not in audiences:
            if token_cache is not None:
                token_cache.put_negative(token)
            return False, "invalid_token_audience", ""
        user = status.get("user") if isinstance(status.get("user"), dict) else {}
        username = str(user.get("username") or "")
        verified_peer = service_account_to_peer_name(
            username,
            allowed_namespace=allowed_namespace,
            sa_prefix=sa_prefix,
            peer_prefix=peer_prefix,
        )
        if not verified_peer:
            if token_cache is not None:
                token_cache.put_negative(token)
            return False, "unauthorized_service_account", ""
        if token_cache is not None:
            token_cache.put(token, verified_peer, ttl_cap_s=remaining_ttl)

    claimed_peer = lowered.get("x-mesh-peer", "").strip().lower()
    if claimed_peer and claimed_peer != verified_peer:
        return False, "peer_identity_mismatch", ""

    return True, "ok", verified_peer
