"""Tests for Microsoft sign-in. Run: python tests/test_auth.py  (no pytest needed; Microsoft itself is mocked)."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import sys
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app  # noqa: E402
from agent import auth  # noqa: E402

TENANT = "11111111-2222-3333-4444-555555555555"
CLIENT = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
NOWHERE = Path("/does/not/exist.json")


def cfg(**kw) -> auth.Config:
    return auth.Config(tenant_id=TENANT, client_id=CLIENT, **kw)


def jwt(claims: dict) -> str:
    enc = lambda d: auth.b64url(json.dumps(d).encode())
    return f"{enc({'alg': 'RS256'})}.{enc(claims)}.sig"


def good_claims(nonce="n1", **over) -> dict:
    c = {"tid": TENANT, "iss": f"{auth.AUTHORITY}/{TENANT}/v2.0", "aud": CLIENT, "exp": time.time() + 3600, "nbf": time.time() - 10,
         "nonce": nonce, "name": "Asha Rao", "preferred_username": "asha.rao@laerdal.com"}
    c.update(over)
    return c


def raises(code: str, fn, *a):
    try:
        fn(*a)
    except auth.AuthError as exc:
        assert exc.code == code, f"expected {code}, got {exc.code} ({exc})"
        return
    raise AssertionError(f"expected AuthError {code}")


# ---------------- settings ----------------
def test_config():
    assert auth.load_config({}, NOWHERE) is None
    c = auth.load_config({"AZURE_TENANT_ID": TENANT.upper(), "AZURE_CLIENT_ID": CLIENT, "AZURE_ALLOWED_DOMAINS": " Laerdal.com, ,x.org "}, NOWHERE)
    assert c.tenant_id == TENANT and c.allowed_domains == ("laerdal.com", "x.org") and c.client_secret == ""
    for bad in ({"AZURE_TENANT_ID": "common", "AZURE_CLIENT_ID": CLIENT}, {"AZURE_TENANT_ID": TENANT, "AZURE_CLIENT_ID": "nope"},
                {"AZURE_TENANT_ID": TENANT, "AZURE_CLIENT_ID": CLIENT, "APP_BASE_URL": "https://x.com/path"}):
        try:
            auth.load_config(bad, NOWHERE)
        except ValueError:
            continue
        raise AssertionError(f"accepted {bad}")


def test_config_file(tmp=Path(__file__).parent / "_tmp_azure.json"):
    tmp.write_text(json.dumps({"tenant_id": TENANT, "client_id": CLIENT, "client_secret": "s3", "allowed_emails": ["A@b.com"]}), encoding="utf-8")
    try:
        c = auth.load_config({}, tmp)
        assert c.client_secret == "s3" and c.allowed_emails == ("a@b.com",)
        assert auth.load_config({"AZURE_CLIENT_SECRET": "env"}, tmp).client_secret == "env"
    finally:
        tmp.unlink()


# ---------------- tokens ----------------
def test_pkce():
    v, ch = auth.pkce_pair()
    assert ch == base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode() and len(v) >= 43


def test_claims_ok():
    u = auth.check_claims(auth.decode_jwt_claims(jwt(good_claims())), cfg(), "n1")
    assert u == {"name": "Asha Rao", "email": "asha.rao@laerdal.com"}


def test_claims_rejected():
    C = cfg()
    raises("notallowed", auth.check_claims, good_claims(tid="99999999-2222-3333-4444-555555555555"), C, "n1")
    raises("failed", auth.check_claims, good_claims(iss="https://evil.example/v2.0"), C, "n1")
    raises("failed", auth.check_claims, good_claims(aud="someone-else"), C, "n1")
    raises("expired", auth.check_claims, good_claims(exp=time.time() - 3600), C, "n1")
    raises("failed", auth.check_claims, good_claims(nbf=time.time() + 3600), C, "n1")
    raises("failed", auth.check_claims, good_claims(nonce="other"), C, "n1")
    raises("failed", auth.decode_jwt_claims, "not-a-token")
    raises("failed", auth.decode_jwt_claims, "a.%%%.c")


def test_allow_list():
    assert auth.check_claims(good_claims(), cfg(allowed_domains=("laerdal.com",)), "n1")
    assert auth.check_claims(good_claims(), cfg(allowed_emails=("asha.rao@laerdal.com",)), "n1")
    raises("notallowed", auth.check_claims, good_claims(), cfg(allowed_domains=("other.com",)), "n1")
    raises("notallowed", auth.check_claims, good_claims(preferred_username="x@laerdal.com.evil.com"), cfg(allowed_domains=("laerdal.com",)), "n1")


def test_public_paths():
    for p in ("/login.html", "/assets/style.css", "/auth/login"):
        assert auth.is_public(p), p
    for p in ("/", "/portal.html", "/api/gst/captcha", "/login.html/../portal.html", "/data/x", "/loginXhtml"):
        assert not auth.is_public(p), p


# ---------------- login flow ----------------
class FakeAuth(auth.Auth):
    def __init__(self, c, port=8000, claims=None):
        super().__init__(c, port)
        self.sent: list[dict] = []
        self.claims = claims

    def _post_form(self, url, data):
        self.sent.append({"url": url, **data})
        return {"id_token": jwt(self.claims(data))}


def login(a: FakeAuth):
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(a.start_login()).query))
    return q


def test_start_login_url():
    a = FakeAuth(cfg(), claims=lambda d: good_claims())
    url = a.start_login()
    assert url.startswith(f"{auth.AUTHORITY}/{TENANT}/oauth2/v2.0/authorize?")
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
    assert q["client_id"] == CLIENT and q["response_type"] == "code" and q["code_challenge_method"] == "S256"
    assert q["redirect_uri"] == "http://localhost:8000/auth/callback" and q["scope"] == "openid profile email"
    assert len(q["state"]) > 20 and len(q["nonce"]) > 20 and q["code_challenge"]
    assert FakeAuth(cfg(base_url="https://tools.example.com"), 8000).redirect_uri == "https://tools.example.com/auth/callback"


def test_full_login_and_logout():
    holder = {}
    a = FakeAuth(cfg(client_secret="sec"), claims=lambda d: good_claims(nonce=holder["nonce"]))
    q = login(a); holder["nonce"] = q["nonce"]
    sid, user = a.finish_login({"code": "abc", "state": q["state"]})
    sent = a.sent[0]
    assert sent["url"].endswith(f"/{TENANT}/oauth2/v2.0/token") and sent["code"] == "abc" and sent["client_secret"] == "sec" and sent["code_verifier"]
    assert sent["redirect_uri"] == a.redirect_uri
    cookie = f"other=1; {auth.COOKIE}={sid}"
    assert a.user(cookie)["email"] == "asha.rao@laerdal.com"
    assert a.user("") is None and a.user(f"{auth.COOKIE}=forged") is None and a.user(None) is None
    a.logout(cookie)
    assert a.user(cookie) is None


def test_state_is_single_use_and_checked():
    holder = {}
    a = FakeAuth(cfg(), claims=lambda d: good_claims(nonce=holder["nonce"]))
    q = login(a); holder["nonce"] = q["nonce"]
    raises("expired", a.finish_login, {"code": "x", "state": "forged"})
    a.finish_login({"code": "x", "state": q["state"]})
    raises("expired", a.finish_login, {"code": "x", "state": q["state"]})          # replay
    assert "client_secret" not in a.sent[0]


def test_microsoft_errors():
    a = FakeAuth(cfg(), claims=lambda d: good_claims())
    raises("cancelled", a.finish_login, {"error": "access_denied"})
    raises("failed", a.finish_login, {"error": "server_error"})
    q = login(a)
    raises("failed", a.finish_login, {"state": q["state"], "code": ""})            # no code
    q = login(a)
    raises("failed", a.finish_login, {"state": q["state"], "code": "c"})           # nonce in the token does not match


def test_session_expiry():
    holder = {}
    a = FakeAuth(cfg(), claims=lambda d: good_claims(nonce=holder["nonce"]))
    q = login(a); holder["nonce"] = q["nonce"]
    sid, _ = a.finish_login({"code": "x", "state": q["state"]})
    a._sessions[sid]["exp"] = time.time() - 1
    assert a.user(f"{auth.COOKIE}={sid}") is None


def test_cookie_flags():
    assert "HttpOnly" in FakeAuth(cfg()).set_cookie("s") and "SameSite=Lax" in FakeAuth(cfg()).set_cookie("s")
    assert "Secure" not in FakeAuth(cfg()).set_cookie("s")
    assert "Secure" in FakeAuth(cfg(base_url="https://t.example.com")).set_cookie("s")
    assert "Max-Age=0" in FakeAuth(cfg()).clear_cookie()


# ---------------- the server's gate ----------------
class Rec:
    def __init__(self):
        self.status, self.headers, self.body = None, {}, b""


def handler(path: str, cookie: str | None = None):
    h = object.__new__(app.Handler)
    rec = Rec()
    h.path = path
    h.headers = {"Cookie": cookie} if cookie else {}
    h.wfile = io.BytesIO()
    h.send_response = lambda code, msg=None: setattr(rec, "status", code)
    h.send_header = lambda k, v: rec.headers.__setitem__(k, v)
    h.end_headers = lambda: None
    h.log_error = lambda *a, **k: None
    return h, rec


def with_auth(a):
    app.AUTH = a
    return a


def test_gate_blocks_everything_but_login():
    a = with_auth(FakeAuth(cfg(), claims=lambda d: good_claims()))
    try:
        for p in ("/", "/portal.html", "/validate-ifs.html", "/dashboard.html", "/assets/../portal.html", "/login.html/../portal.html", "/%61pp.py"):
            h, rec = handler(p)
            h.do_GET()
            assert rec.status == 302 and rec.headers["Location"] == "/login.html", (p, rec.status)
        for p in ("/login.html", "/assets/style.css"):
            h, rec = handler(p)
            assert h._signed_in(p), p
        h, rec = handler("/api/watchlist/list")
        h.do_POST()
        assert rec.status == 401, rec.status
        h, rec = handler("/api/gst/captcha")
        h.do_GET()
        assert rec.status == 401
        h, rec = handler("/")
        h.do_HEAD = app.Handler.do_HEAD.__get__(h)
        h.send_error = lambda code, *a: setattr(rec, "status", code)
        h.do_HEAD()
        assert rec.status == 405
    finally:
        app.AUTH = None


def test_gate_lets_signed_in_users_through():
    holder = {}
    a = with_auth(FakeAuth(cfg(), claims=lambda d: good_claims(nonce=holder["nonce"])))
    try:
        q = login(a); holder["nonce"] = q["nonce"]
        sid, _ = a.finish_login({"code": "x", "state": q["state"]})
        h, rec = handler("/portal.html", f"{auth.COOKIE}={sid}")
        assert h._signed_in("/portal.html") and h._signed_in("/api/watchlist/list")
        h, rec = handler("/portal.html", f"{auth.COOKIE}=bad")
        assert not h._signed_in("/portal.html")
    finally:
        app.AUTH = None


def test_routes():
    holder = {}
    a = with_auth(FakeAuth(cfg(), claims=lambda d: good_claims(nonce=holder["nonce"])))
    try:
        h, rec = handler("/auth/login"); h.do_GET()
        assert rec.status == 302 and rec.headers["Location"].startswith(auth.AUTHORITY)
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(rec.headers["Location"]).query)); holder["nonce"] = q["nonce"]
        h, rec = handler(f"/auth/callback?code=abc&state={q['state']}"); h.do_GET()
        assert rec.status == 302 and rec.headers["Location"] == "/" and "HttpOnly" in rec.headers["Set-Cookie"], rec.headers
        sid = rec.headers["Set-Cookie"].split(";")[0].split("=", 1)[1]
        h, rec = handler("/auth/me", f"{auth.COOKIE}={sid}"); h.do_GET()
        me = json.loads(h.wfile.getvalue())
        assert me == {"configured": True, "authenticated": True, "name": "Asha Rao", "email": "asha.rao@laerdal.com"}, me
        h, rec = handler("/auth/me"); h.do_GET()
        assert json.loads(h.wfile.getvalue()) == {"configured": True, "authenticated": False}
        h, rec = handler("/auth/callback?code=abc&state=forged"); h.do_GET()
        assert rec.headers["Location"] == "/login.html?error=expired" and "Set-Cookie" not in rec.headers
        h, rec = handler("/auth/callback?error=access_denied"); h.do_GET()
        assert rec.headers["Location"] == "/login.html?error=cancelled"
        h, rec = handler("/auth/logout", f"{auth.COOKIE}={sid}"); h.do_GET()
        assert rec.headers["Location"] == "/login.html?signedout=1" and "Max-Age=0" in rec.headers["Set-Cookie"]
        assert a.user(f"{auth.COOKIE}={sid}") is None
    finally:
        app.AUTH = None


def test_local_mode_unchanged():
    app.AUTH = None
    h, rec = handler("/portal.html")
    assert h._signed_in("/portal.html") and h._signed_in("/api/x")
    h, rec = handler("/auth/me"); h.do_GET()
    assert json.loads(h.wfile.getvalue()) == {"configured": False, "authenticated": False}
    h, rec = handler("/auth/login"); h.do_GET()
    assert rec.headers["Location"] == "/login.html"


def test_config_file_never_served():
    h, rec = handler("/azure_config.json"); h.do_GET()
    assert rec.status == 404
    h, rec = handler("/agent/auth.py"); h.do_GET()
    assert rec.status == 404


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print("ok   ", name)
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print("FAIL ", name, "->", repr(exc))
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
