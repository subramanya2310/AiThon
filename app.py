"""Local server for the vendor tools page. Run: python app.py (add --share to let others on your network open it)  ->  http://localhost:8000

Serves the static pages and three small JSON endpoints:
  POST /api/gst/captcha    start a GST-portal session, return its CAPTCHA image
  POST /api/gst/status     submit GSTIN + CAPTCHA text typed by the user, return status
  POST /api/ifs/validate   check uploaded (vendor, GSTIN) rows against IFS + GST data

Listens on 127.0.0.1 only. The CAPTCHA is never solved automatically.

Sign-in: when Azure settings are present (see agent/auth.py and azure_config.example.json) every page and API
call needs a Microsoft sign-in. Without them the app runs in local mode, on this computer only.
"""
from __future__ import annotations

import base64
import json
import posixpath
import secrets
import sys
import threading
import time
import urllib.parse
from dataclasses import asdict
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from agent import auth, watchlist
from agent.gst_status import GstSession, PortalError
from agent.ifs_check import validate_rows
from agent.validation import is_valid_gstin_format

ROOT = Path(__file__).resolve().parent
HOST, PORT = "127.0.0.1", 8000
MAX_BODY = 5 * 1024 * 1024
MAX_ROWS = 5000
SESSION_TTL_S = 600
MAX_SESSIONS = 50
HIDDEN_PREFIXES = ("/agent", "/tests", "/.claude", "/app.py", "/run.bat", "/data/watchlist", "/azure_config")
# Data files placed in this folder (Excel exports, PDFs, CSVs) must never be downloadable from the web server.
HIDDEN_SUFFIXES = (".xlsx", ".xls", ".pdf", ".csv", ".json")

AUTH: auth.Auth | None = None   # set in main() when Azure sign-in is configured
_sessions: dict[str, tuple[GstSession, float]] = {}
_lock = threading.Lock()


def _new_session() -> tuple[str, GstSession]:
    now = time.time()
    with _lock:
        for sid in [s for s, (_, t) in _sessions.items() if now - t > SESSION_TTL_S]:
            del _sessions[sid]
        if len(_sessions) >= MAX_SESSIONS:
            oldest = min(_sessions, key=lambda s: _sessions[s][1])
            del _sessions[oldest]
        sid = secrets.token_urlsafe(16)
        session = GstSession()
        _sessions[sid] = (session, now)
    return sid, session


def _get_session(sid: str) -> GstSession | None:
    with _lock:
        entry = _sessions.get(sid)
        if entry and time.time() - entry[1] <= SESSION_TTL_S:
            _sessions[sid] = (entry[0], time.time())  # keep a session in use alive
            return entry[0]
    return None


def _drop_session(sid: str) -> None:
    with _lock:
        _sessions.pop(sid, None)


def _captcha_uri(png: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(png).decode()


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        # Static pages always re-check with the server, so a browser never shows an old page or old theme script.
        if not any(b"Cache-Control" in h for h in getattr(self, "_headers_buffer", [])):
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    # ---- sign-in ----
    def _cookie(self) -> str | None:
        return self.headers.get("Cookie")

    def _signed_in(self, path: str) -> bool:
        """True when no sign-in is configured, the page is public, or the browser has a valid session."""
        if AUTH is None:
            return True
        norm = posixpath.normpath(urllib.parse.unquote(path)) if path else "/"
        if auth.is_public(path) and auth.is_public(norm):
            return True
        return AUTH.user(self._cookie()) is not None

    def _deny(self, path: str):
        if path.startswith("/api"):
            return self._json(401, {"error": "Sign in required", "signIn": "/login.html"})
        self._redirect("/login.html")

    def _redirect(self, url: str, cookie: str | None = None):
        self.send_response(302)
        self.send_header("Location", url)
        self.send_header("Cache-Control", "no-store")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _auth_route(self, path: str, query: dict):
        first = lambda k: (query.get(k) or [""])[0]
        if path == "/auth/me":
            user = AUTH.user(self._cookie()) if AUTH else None
            return self._json(200, {"configured": AUTH is not None, "authenticated": user is not None, **(user or {})})
        if AUTH is None:
            return self._redirect("/login.html")
        if path == "/auth/login":
            return self._redirect(AUTH.start_login())
        if path == "/auth/callback":
            try:
                sid, _user = AUTH.finish_login({k: first(k) for k in ("code", "state", "error")})
            except auth.AuthError as exc:
                self.log_error("sign-in refused: %s", exc)
                return self._redirect("/login.html?error=" + exc.code)
            return self._redirect("/", cookie=AUTH.set_cookie(sid))
        if path == "/auth/logout":
            AUTH.logout(self._cookie())
            return self._redirect("/login.html?signedout=1", cookie=AUTH.clear_cookie())
        self._json(404, {"error": "Not found"})

    def do_HEAD(self):   # not used by the pages; refusing it keeps files from being fetched without the sign-in check
        self.send_error(405)

    # ---- static ----
    def do_GET(self):
        split = urllib.parse.urlsplit(self.path)
        path = split.path
        if path.startswith("/auth/"):
            return self._auth_route(path, urllib.parse.parse_qs(split.query))
        if not self._signed_in(path):
            return self._deny(path)
        if path == "/":
            self.path = "/portal.html"
        elif path.startswith("/api") or path.startswith(HIDDEN_PREFIXES) or path.lower().endswith(HIDDEN_SUFFIXES):
            return self._json(404, {"error": "Not found"})
        return super().do_GET()

    # ---- api ----
    def do_POST(self):
        if not self._signed_in(self.path.split("?", 1)[0]):
            return self._deny(self.path.split("?", 1)[0])
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                return self._json(413, {"error": "Request too large"})
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("body must be an object")
        except (ValueError, json.JSONDecodeError):
            return self._json(400, {"error": "Invalid JSON"})

        try:
            if self.path == "/api/gst/captcha":
                return self._gst_captcha()
            if self.path == "/api/gst/status":
                return self._gst_status(body)
            if self.path == "/api/ifs/validate":
                return self._ifs_validate(body)
            if self.path == "/api/gst/history":
                return self._gst_history(body)
            if self.path == "/api/watchlist/list":
                return self._json(200, watchlist.snapshot())
            if self.path == "/api/watchlist/add":
                try:
                    entry, created = watchlist.add(str(body.get("gstin") or ""))
                except ValueError as exc:
                    return self._json(400, {"error": str(exc)})
                return self._json(200, {"entry": entry, "created": created})
            if self.path == "/api/watchlist/remove":
                return self._json(200, {"removed": watchlist.remove(str(body.get("gstin") or ""))})
        except PortalError as exc:
            return self._json(502, {"error": str(exc)})
        except OSError as exc:  # network failure talking to the portal
            return self._json(502, {"error": f"Could not reach the GST portal: {exc}"})
        except Exception as exc:  # keep tracebacks out of responses
            self.log_error("unhandled error: %r", exc)
            return self._json(500, {"error": "Internal error"})
        self._json(404, {"error": "Not found"})

    def _gst_captcha(self):
        sid, session = _new_session()
        self._json(200, {"sessionId": sid, "image": _captcha_uri(session.fetch_captcha())})

    def _gst_status(self, body: dict):
        sid = str(body.get("sessionId") or "")
        session = _get_session(sid)
        if session is None:
            return self._json(410, {"error": "CAPTCHA session expired. Request a new CAPTCHA."})
        result = session.submit(str(body.get("gstin") or ""), str(body.get("captcha") or ""))
        if result is None:  # wrong CAPTCHA: same session, fresh image
            return self._json(200, {"captchaRejected": True, "sessionId": sid,
                                    "image": _captcha_uri(session.fetch_captcha())})
        if body.get("watch"):  # a watchlist check: store the result for that vendor
            watchlist.record(result.gstin, result)
        if not body.get("keep"):  # the history page keeps the session for follow-up calls
            _drop_session(sid)
        self._json(200, {"captchaRejected": False, "result": {**asdict(result), "is_active": result.is_active}})

    def _gst_history(self, body: dict):
        """Follow-up lookups on a session whose CAPTCHA was already accepted.

        action: "years" | "filing" (needs fy) | "frequency" (optional previous)
        """
        session = _get_session(str(body.get("sessionId") or ""))
        if session is None:
            return self._json(410, {"error": "Session expired. Search the GSTIN again with a new CAPTCHA."})
        gstin = str(body.get("gstin") or "").strip().upper()
        if not is_valid_gstin_format(gstin):
            return self._json(400, {"error": "Invalid GSTIN"})
        action = body.get("action")
        if action == "years":
            return self._json(200, {"years": session.fin_years(gstin)})
        if action == "filing":
            fy = str(body.get("fy") or "")
            if not fy:
                return self._json(400, {"error": "Financial year is required"})
            return self._json(200, {"rows": session.filing_table(gstin, fy)})
        if action == "frequency":
            return self._json(200, {"quarters": session.filing_frequency(gstin, bool(body.get("previous")))})
        self._json(400, {"error": "Unknown action"})

    def _ifs_validate(self, body: dict):
        rows = body.get("rows")
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            return self._json(400, {"error": "'rows' must be a list of objects"})
        if len(rows) > MAX_ROWS:
            return self._json(413, {"error": f"Too many rows (max {MAX_ROWS})"})
        self._json(200, {"results": validate_rows(rows)})

    def _json(self, status: int, payload: dict):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)


def _lan_ip() -> str | None:
    """This machine's address on the local network (no packets are sent)."""
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        return None


def main() -> None:
    global AUTH
    args = [a for a in sys.argv[1:] if a != "--share"]
    share = "--share" in sys.argv[1:]
    port = int(args[0]) if args else PORT
    try:
        cfg = auth.load_config()
    except ValueError as exc:
        sys.exit(f"Sign-in settings are wrong: {exc}")
    if share and cfg is None:
        sys.exit("Not sharing: sharing needs Microsoft sign-in so that only your colleagues can open the app. "
                 "Set it up first (see azure_config.example.json), or run without --share.")
    AUTH = auth.Auth(cfg, port) if cfg else None
    # Local only by default. --share opens it to other computers on the same network.
    server = ThreadingHTTPServer(("0.0.0.0" if share else HOST, port), Handler)
    print(f"Open http://localhost:{port} in your browser (Ctrl+C to stop)")
    if AUTH:
        print(f"Sign-in: Microsoft, tenant {cfg.tenant_id}. Redirect URI to register in Azure: {AUTH.redirect_uri}")
        if cfg.allowed_domains or cfg.allowed_emails:
            print("Only the allowed domains or emails can sign in.")
    else:
        print("Sign-in: not set up (local mode, this computer only). See azure_config.example.json to turn it on.")
    if share:
        ip = _lan_ip()
        print(f"SHARING ON: colleagues on your network can open http://{ip or '<your-ip>'}:{port}")
        if not AUTH.base.startswith("https://"):
            print("Warning: Microsoft only accepts http redirect addresses for localhost. For colleagues to sign in, serve the app over "
                  "https (for example behind your organisation's reverse proxy) and set APP_BASE_URL to that https address.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
