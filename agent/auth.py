"""Sign in with Microsoft (Azure AD / Entra ID) for the local server. Standard library only.

Flow: OpenID Connect authorization-code flow with PKCE.
  1. /auth/login      -> browser is sent to Microsoft with a one-time state, nonce and PKCE challenge
  2. /auth/callback   -> Microsoft sends the browser back with a code; this server exchanges it for an
                         ID token over TLS, checks the claims, and starts a session cookie
  3. every other page and /api/* call needs that session

The ID token is received straight from Microsoft's token endpoint over a verified TLS connection, which
OpenID Connect Core (section 3.1.3.7) allows to be trusted without checking its signature. Its claims
(issuer, audience, tenant, expiry, nonce) are still checked here.

Settings come from environment variables or azure_config.json (never from code):
  AZURE_TENANT_ID, AZURE_CLIENT_ID          required (GUIDs from the Azure app registration)
  AZURE_CLIENT_SECRET                       optional; needed when the app is registered as a "Web" app
  APP_BASE_URL                              optional; default http://localhost:<port>
  AZURE_ALLOWED_DOMAINS, AZURE_ALLOWED_EMAILS   optional, comma separated; limit who may use the app
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from http.cookies import SimpleCookie
from pathlib import Path

CONFIG_PATH = Path(__file__).resolve().parent.parent / "azure_config.json"
AUTHORITY = "https://login.microsoftonline.com"
COOKIE = "vt_session"
SESSION_TTL_S = 8 * 3600
PENDING_TTL_S = 600
MAX_PENDING = 200
MAX_SESSIONS = 500
CLOCK_SKEW_S = 120
GUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")

# Reachable without signing in: the login page, its assets and the /auth routes themselves.
PUBLIC_PREFIXES = ("/assets/", "/auth/")


class AuthError(Exception):
    """A sign-in attempt that must be refused. `code` is a short, safe token shown on the login page."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(detail or code)
        self.code = code


@dataclass(frozen=True)
class Config:
    tenant_id: str
    client_id: str
    client_secret: str = ""
    base_url: str = ""
    allowed_domains: tuple[str, ...] = ()
    allowed_emails: tuple[str, ...] = ()


def _split(value) -> tuple[str, ...]:
    if isinstance(value, str):
        value = value.split(",")
    return tuple(sorted({str(v).strip().lower() for v in (value or []) if str(v).strip()}))


def load_config(env=None, path: Path = CONFIG_PATH) -> Config | None:
    """Returns the settings, None when sign-in is not set up, or raises ValueError when they are wrong."""
    env = os.environ if env is None else env
    data: dict = {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            data = loaded
    except (OSError, ValueError):
        pass

    def pick(env_key: str, key: str) -> str:
        return str(env.get(env_key) or data.get(key) or "").strip()

    tenant, client = pick("AZURE_TENANT_ID", "tenant_id"), pick("AZURE_CLIENT_ID", "client_id")
    if not tenant and not client:
        return None
    if not GUID.match(tenant):
        raise ValueError("AZURE_TENANT_ID must be the tenant's Directory (tenant) ID, a GUID like 11111111-2222-3333-4444-555555555555.")
    if not GUID.match(client):
        raise ValueError("AZURE_CLIENT_ID must be the app's Application (client) ID, a GUID.")
    base = pick("APP_BASE_URL", "base_url").rstrip("/")
    if base and not re.match(r"^https?://[A-Za-z0-9.\-]+(:\d+)?$", base):
        raise ValueError("APP_BASE_URL must look like https://vendor-tools.example.com (no path).")
    return Config(
        tenant_id=tenant.lower(), client_id=client.lower(), client_secret=pick("AZURE_CLIENT_SECRET", "client_secret"),
        base_url=base,
        allowed_domains=_split(env.get("AZURE_ALLOWED_DOMAINS") or data.get("allowed_domains")),
        allowed_emails=_split(env.get("AZURE_ALLOWED_EMAILS") or data.get("allowed_emails")),
    )


# ---------------- pure helpers (unit tested) ----------------
def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    return verifier, b64url(hashlib.sha256(verifier.encode()).digest())


def decode_jwt_claims(token: str) -> dict:
    parts = str(token).split(".")
    if len(parts) != 3:
        raise AuthError("failed", "malformed ID token")
    try:
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload.encode()))
    except (ValueError, json.JSONDecodeError) as exc:
        raise AuthError("failed", "unreadable ID token") from exc
    if not isinstance(claims, dict):
        raise AuthError("failed", "unreadable ID token")
    return claims


def check_claims(claims: dict, cfg: Config, nonce: str, now: float | None = None) -> dict:
    """Validates an ID token's claims and returns {'name','email'}. Raises AuthError when anything is off."""
    now = time.time() if now is None else now
    if str(claims.get("tid", "")).lower() != cfg.tenant_id:
        raise AuthError("notallowed", "token is for a different tenant")
    if claims.get("iss") != f"{AUTHORITY}/{cfg.tenant_id}/v2.0":
        raise AuthError("failed", "wrong issuer")
    aud = claims.get("aud")
    if aud != cfg.client_id and not (isinstance(aud, list) and cfg.client_id in aud):
        raise AuthError("failed", "wrong audience")
    try:
        exp = float(claims.get("exp", 0))
    except (TypeError, ValueError):
        exp = 0
    if exp + CLOCK_SKEW_S < now:
        raise AuthError("expired", "token expired")
    try:
        nbf = float(claims.get("nbf", 0))
    except (TypeError, ValueError):
        nbf = 0
    if nbf - CLOCK_SKEW_S > now:
        raise AuthError("failed", "token not yet valid")
    if not secrets.compare_digest(str(claims.get("nonce", "")), str(nonce)):
        raise AuthError("failed", "nonce mismatch")
    email = str(claims.get("preferred_username") or claims.get("email") or claims.get("upn") or "").strip()
    name = str(claims.get("name") or email or "Signed-in user").strip()
    if cfg.allowed_domains or cfg.allowed_emails:
        domain = email.rsplit("@", 1)[-1].lower() if "@" in email else ""
        if email.lower() not in cfg.allowed_emails and domain not in cfg.allowed_domains:
            raise AuthError("notallowed", "user is not on the allowed list")
    return {"name": name[:120], "email": email[:160]}


def is_public(path: str) -> bool:
    return path == "/login.html" or path.startswith(PUBLIC_PREFIXES)


# ---------------- the login manager ----------------
class Auth:
    def __init__(self, cfg: Config, port: int):
        self.cfg = cfg
        self.base = (cfg.base_url or f"http://localhost:{port}").rstrip("/")
        self.redirect_uri = self.base + "/auth/callback"
        self.secure_cookie = self.base.startswith("https://")
        self._pending: dict[str, dict] = {}
        self._sessions: dict[str, dict] = {}
        self._lock = threading.Lock()

    # -- step 1 --
    def start_login(self) -> str:
        verifier, challenge = pkce_pair()
        state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        now = time.time()
        with self._lock:
            for k in [k for k, v in self._pending.items() if v["exp"] < now]:
                del self._pending[k]
            if len(self._pending) >= MAX_PENDING:
                del self._pending[min(self._pending, key=lambda k: self._pending[k]["exp"])]
            self._pending[state] = {"verifier": verifier, "nonce": nonce, "exp": now + PENDING_TTL_S}
        query = urllib.parse.urlencode({
            "client_id": self.cfg.client_id, "response_type": "code", "redirect_uri": self.redirect_uri,
            "response_mode": "query", "scope": "openid profile email", "state": state, "nonce": nonce,
            "code_challenge": challenge, "code_challenge_method": "S256",
        })
        return f"{AUTHORITY}/{self.cfg.tenant_id}/oauth2/v2.0/authorize?{query}"

    # -- step 2 --
    def _post_form(self, url: str, data: dict) -> dict:
        req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode(), method="POST",
                                     headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            try:
                err = json.loads(exc.read()).get("error", "")
            except (ValueError, OSError):
                err = ""
            raise AuthError("failed", f"token endpoint refused the code ({exc.code} {err})") from exc
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise AuthError("network", "could not reach Microsoft") from exc

    def finish_login(self, params: dict) -> tuple[str, dict]:
        """params: the callback's query values (first value of each). Returns (session id, user)."""
        if params.get("error"):
            raise AuthError("cancelled" if params["error"] in ("access_denied", "consent_required") else "failed", f"Microsoft returned {params['error']}")
        state, code = str(params.get("state") or ""), str(params.get("code") or "")
        with self._lock:
            pending = self._pending.pop(state, None)      # one use only
        if not pending or pending["exp"] < time.time():
            raise AuthError("expired", "unknown or expired state")
        if not code:
            raise AuthError("failed", "no code")
        form = {"client_id": self.cfg.client_id, "grant_type": "authorization_code", "code": code, "redirect_uri": self.redirect_uri,
                "code_verifier": pending["verifier"], "scope": "openid profile email"}
        if self.cfg.client_secret:
            form["client_secret"] = self.cfg.client_secret
        tokens = self._post_form(f"{AUTHORITY}/{self.cfg.tenant_id}/oauth2/v2.0/token", form)
        user = check_claims(decode_jwt_claims(tokens.get("id_token", "")), self.cfg, pending["nonce"])
        sid = secrets.token_urlsafe(32)
        now = time.time()
        with self._lock:
            for k in [k for k, v in self._sessions.items() if v["exp"] < now]:
                del self._sessions[k]
            if len(self._sessions) >= MAX_SESSIONS:
                del self._sessions[min(self._sessions, key=lambda k: self._sessions[k]["exp"])]
            self._sessions[sid] = {"user": user, "exp": now + SESSION_TTL_S}
        return sid, user

    # -- sessions --
    @staticmethod
    def session_id(cookie_header: str | None) -> str:
        if not cookie_header:
            return ""
        try:
            jar = SimpleCookie(cookie_header)
        except Exception:
            return ""
        morsel = jar.get(COOKIE)
        return morsel.value if morsel else ""

    def user(self, cookie_header: str | None) -> dict | None:
        sid = self.session_id(cookie_header)
        if not sid:
            return None
        with self._lock:
            entry = self._sessions.get(sid)
            if entry and entry["exp"] >= time.time():
                return entry["user"]
            self._sessions.pop(sid, None)
        return None

    def logout(self, cookie_header: str | None) -> None:
        with self._lock:
            self._sessions.pop(self.session_id(cookie_header), None)

    def set_cookie(self, sid: str) -> str:
        return f"{COOKIE}={sid}; Path=/; HttpOnly; SameSite=Lax; Max-Age={SESSION_TTL_S}" + ("; Secure" if self.secure_cookie else "")

    def clear_cookie(self) -> str:
        return f"{COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0" + ("; Secure" if self.secure_cookie else "")
