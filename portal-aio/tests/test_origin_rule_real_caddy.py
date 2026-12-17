"""ADRs 0075 and 0077, proved against a real Caddy. 0075: the generated config refuses
WebSockets and state-changing requests that ride on the cookie or a cached Basic login
unless they come from the instance's own origin. 0077: the cookie holds a key of its
own, never the instance token.

String checks on the generated Caddyfile cannot show this: a matcher that never
matches, a refusal sorted after the proxy, or a CEL expression that fails to evaluate
all look fine as text. So each case here is a real request through a real Caddy to a
small backend, and the assertion is on what came back.

Needs a caddy binary (PATH, or the in-image path). CI installs one and sets
CI_REQUIRE_CADDY, so a missing binary fails there instead of skipping.
"""

import base64
import http.client
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "caddy_manager"))

import caddy_config_manager as ccm  # noqa: E402

TOKEN = "t0ken-for-tests-0123456789abcdef"
LABEL = "ci"
KEY = "ab" * 32  # the cookie key, seeded so the tests can name it
COOKIE = f"{LABEL}_auth_token={KEY}"
BASIC = "Basic " + base64.b64encode(f"vastai:{TOKEN}".encode()).decode()


def _caddy():
    caddy = shutil.which("caddy") or (ccm.CADDY_BIN if os.path.exists(ccm.CADDY_BIN) else None)
    if not caddy:
        if os.environ.get("CI_REQUIRE_CADDY"):
            pytest.fail("CI_REQUIRE_CADDY set but no caddy binary on PATH")
        pytest.skip("needs a real caddy binary")
    return caddy


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _Backend(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _answer(self):
        if self.headers.get("Upgrade", "").lower() == "websocket":
            self.send_response(101)
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", "x")
            self.end_headers()
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    do_GET = do_POST = do_HEAD = do_OPTIONS = do_PUT = do_DELETE = _answer


@pytest.fixture
def edge(monkeypatch):
    """Start Caddy with the generated config in front of the backend. Returns a
    callable that starts it with the given environment, and the edge's port."""
    caddy = _caddy()
    procs, servers = [], []

    def start(**env):
        backend = ThreadingHTTPServer(("127.0.0.1", 0), _Backend)
        servers.append(backend)
        threading.Thread(target=backend.serve_forever, daemon=True).start()
        ext = _free_port()
        for k in ("WEB_PASSWORD", "CADDY_CORS_ALLOWED_ORIGINS", "AUTH_EXCLUDE"):
            monkeypatch.delenv(k, raising=False)
        monkeypatch.setattr(ccm, "CADDY_BIN", caddy)
        monkeypatch.setenv("VAST_CONTAINERLABEL", LABEL)
        monkeypatch.setenv(f"VAST_TCP_PORT_{ext}", "1")
        monkeypatch.setenv("ENABLE_HTTPS", "false")
        monkeypatch.setenv("ENABLE_AUTH", "true")
        monkeypatch.setenv("OPEN_BUTTON_TOKEN", TOKEN)
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        # Seed the key for the credentials this edge runs with, as the writer binds it.
        pw = os.environ.get("WEB_PASSWORD") or os.environ.get("OPEN_BUTTON_TOKEN")
        tok = os.environ.get("OPEN_BUTTON_TOKEN") or pw
        bound = "\0".join((os.environ.get("WEB_USERNAME", "vastai"), pw, tok))
        ccm._write_private(f"{ccm.KEY_DIR}/{ccm.COOKIE_KEY_FILE}",
                           f"{LABEL}\n{KEY}\n{ccm._binding(KEY, bound)}\n")
        cfg = {"App": {"external_port": ext, "internal_port": backend.server_port,
                       "hostname": "127.0.0.1", "open_path": "/", "name": "App"}}
        caddyfile, auth, *_ = ccm.generate_caddyfile(cfg)
        ccm._write_private(ccm.AUTH_SNIPPETS_FILE, auth)
        # No not-ready root in a test: the placeholder page lives in the image.
        caddyfile = caddyfile.replace("root * /opt/portal-aio/caddy_manager/public", "")
        path = tempfile.NamedTemporaryFile("w", suffix=".caddy", delete=False)
        path.write(caddyfile)
        path.close()
        proc = subprocess.Popen([caddy, "run", "--adapter", "caddyfile", "--config", path.name],
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        procs.append((proc, path.name))
        deadline = time.time() + 20
        while time.time() < deadline:
            if proc.poll() is not None:
                pytest.fail("caddy exited: " + proc.stderr.read().decode()[-2000:])
            try:
                socket.create_connection(("127.0.0.1", ext), timeout=0.5).close()
                return ext
            except OSError:
                time.sleep(0.1)
        pytest.fail("caddy did not start listening")

    yield start
    for proc, path in procs:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        os.unlink(path)
    for s in servers:
        s.shutdown()


def _req(port, method="GET", path="/", headers=None, body=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request(method, path, body=body, headers=headers or {})
    r = c.getresponse()
    r.read()
    c.close()
    return r.status, {k.lower(): v for k, v in r.getheaders()}


def _ws(port, **headers):
    h = {"Upgrade": "websocket", "Connection": "Upgrade",
         "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==", "Sec-WebSocket-Version": "13"}
    h.update(headers)
    return _req(port, "GET", "/ws-logs", h)


def own(port, scheme="http"):
    return f"{scheme}://127.0.0.1:{port}"


def other(port):
    return f"http://127.0.0.1:{port + 1}"


def _refused(result):
    status, headers = result
    return status == 403 and headers.get("x-vast-refused") == "origin"


def test_websocket_with_cookie(edge):
    p = edge()
    assert _ws(p, Cookie=COOKIE, Origin=own(p))[0] == 101
    assert _refused(_ws(p, Cookie=COOKIE, Origin=other(p)))
    # Firefox sends `Connection: keep-alive, Upgrade`; the rule keys on Upgrade.
    assert _refused(_ws(p, Cookie=COOKIE, Origin=other(p), Connection="keep-alive, Upgrade"))
    assert _refused(_ws(p, Cookie=COOKIE, Origin="null"))
    assert _ws(p, Cookie=COOKIE)[0] == 101  # no Origin: not a browser page


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE"])
def test_state_changing_with_cookie(edge, method):
    p = edge()
    assert _req(p, method, "/x", {"Cookie": COOKIE, "Origin": own(p)})[0] == 200
    assert _refused(_req(p, method, "/x", {"Cookie": COOKIE, "Origin": other(p)}))
    assert _refused(_req(p, method, "/x", {"Cookie": COOKIE, "Origin": "null"}))
    assert _req(p, method, "/x", {"Cookie": COOKIE})[0] == 200


def test_reads_with_cookie_are_not_checked(edge):
    p = edge()
    assert _req(p, "GET", "/", {"Cookie": COOKIE, "Origin": other(p)})[0] == 200
    assert _req(p, "HEAD", "/", {"Cookie": COOKIE, "Origin": other(p)})[0] == 200


def test_basic_is_checked_like_the_cookie(edge):
    p = edge()
    assert _refused(_req(p, "POST", "/x", {"Authorization": BASIC, "Origin": other(p)}))
    assert _refused(_ws(p, Authorization=BASIC, Origin=other(p)))
    status, headers = _req(p, "POST", "/x", {"Authorization": BASIC})
    assert status == 200 and "set-cookie" in headers
    # A refused Basic request does not hand out the cookie.
    assert "set-cookie" not in _req(p, "POST", "/x", {"Authorization": BASIC, "Origin": other(p)})[1]


def test_bearer_and_token_pass_before_the_rule(edge):
    p = edge()
    assert _req(p, "POST", "/x", {"Authorization": f"Bearer {TOKEN}", "Origin": other(p)})[0] == 200
    assert _ws(p, Authorization=f"Bearer {TOKEN}", Origin=other(p))[0] == 101
    assert _req(p, "POST", f"/x?token={TOKEN}", {"Origin": other(p)})[0] == 200


def test_open_button_and_readiness_check(edge):
    p = edge()
    status, headers = _req(p, "GET", f"/?token={TOKEN}", {"Accept": "text/html"})
    assert status == 302 and COOKIE in headers.get("set-cookie", "")
    assert _req(p, "GET", f"/?token={TOKEN}", {"Accept": "application/json"})[0] == 200


@pytest.mark.parametrize("password", ["pa`ss{a.b}1234", 'q"u\\o{te}9876', "a-b_c.d~e!f@g#h$i%j^k&l*m(n)o+p=q[r]s|t,u:v'w,x<y>z?/ 1"])
def test_a_password_with_caddyfile_and_cel_characters_still_works(edge, password):
    # A backtick ends the Caddyfile token the CEL sits in, and {a.b} is a Caddy
    # placeholder even inside a CEL string: either one stopped Caddy starting.
    p = edge(WEB_PASSWORD=password)
    basic = "Basic " + base64.b64encode(f"vastai:{password}".encode()).decode()
    assert _req(p, "GET", "/x", {"Authorization": f"Bearer {password}"})[0] == 200
    assert _req(p, "GET", "/x?token=" + quote(password, safe=""), {"Accept": "application/json"})[0] == 200
    assert _req(p, "GET", "/x", {"Authorization": basic})[0] == 200
    assert _req(p, "GET", "/x", {"Authorization": "Bearer pa"})[0] == 401


def test_no_credential_is_still_refused(edge):
    p = edge()
    assert _req(p, "POST", "/x", {"Origin": own(p)})[0] == 401
    assert _req(p, "POST", "/x", {"Cookie": f"{LABEL}_auth_token=wrong", "Origin": own(p)})[0] == 401


def test_tunnel_scheme_comes_from_cf_visitor(edge):
    p = edge()
    tunnel = {"Cookie": COOKIE, "Cf-Visitor": '{"scheme":"https"}'}
    assert _req(p, "POST", "/x", {**tunnel, "Origin": own(p, "https")})[0] == 200
    assert _refused(_req(p, "POST", "/x", {**tunnel, "Origin": own(p, "http")}))


def test_listed_cors_origin_passes(edge):
    p = edge(CADDY_CORS_ALLOWED_ORIGINS="https://tool.example, https://other.example")
    assert _req(p, "POST", "/x", {"Cookie": COOKIE, "Origin": "https://tool.example"})[0] == 200
    assert _req(p, "POST", "/x", {"Cookie": COOKIE, "Origin": "https://other.example"})[0] == 200
    assert _refused(_req(p, "POST", "/x", {"Cookie": COOKIE, "Origin": other(p)}))


def test_star_turns_the_rule_off(edge):
    p = edge(CADDY_CORS_ALLOWED_ORIGINS="*")
    assert _req(p, "POST", "/x", {"Cookie": COOKIE, "Origin": other(p)})[0] == 200


def test_sites_without_sign_in_are_unchanged(edge):
    p = edge(ENABLE_AUTH="false")
    assert _req(p, "POST", "/x", {"Origin": other(p)})[0] == 200


# --- the checks bite, and the rule fails closed ------------------------------ #

def test_mutation_without_the_rule_cross_origin_gets_through(edge, monkeypatch):
    """With the expression forced to true (the rule removed), the requests the tests
    above expect refused are served. So those refusals come from the rule."""
    monkeypatch.setattr(ccm, "same_origin_expression", lambda *a: "true")
    p = edge()
    assert _ws(p, Cookie=COOKIE, Origin=other(p))[0] == 101
    assert _req(p, "POST", "/x", {"Cookie": COOKIE, "Origin": other(p)})[0] == 200


def test_an_expression_that_errors_refuses(edge, monkeypatch):
    """An expression that fails to evaluate must never let a request through.

    Measured on Caddy 2.8.4 and 2.11.7: the matcher's error ends the request with
    500 before any handler runs. An older build that counts the error as "no match"
    falls through to the refusal instead (403). Either way the backend is not
    reached, because the rule is written as an allow-match."""
    monkeypatch.setattr(ccm, "same_origin_expression",
                        lambda *a: 'int({http.request.header.Origin}) == 1')
    p = edge()
    for origin in (own(p), other(p)):
        result = _req(p, "POST", "/x", {"Cookie": COOKIE, "Origin": origin})
        assert result[0] == 500 or _refused(result), result


# --- ADR 0077: the cookie holds its own key ---------------------------------- #

def test_sign_in_sets_the_key_never_the_token(edge):
    p = edge(WEB_PASSWORD="web-pass-for-tests")
    basic = "Basic " + base64.b64encode(b"vastai:web-pass-for-tests").decode()
    for result in (_req(p, "GET", f"/?token={TOKEN}", {"Accept": "text/html"}),
                   _req(p, "GET", "/?token=web-pass-for-tests", {"Accept": "text/html"}),
                   _req(p, "GET", "/", {"Authorization": basic})):
        cookie = result[1].get("set-cookie", "")
        assert COOKIE in cookie, result
        assert TOKEN not in cookie and "web-pass-for-tests" not in cookie


def test_a_cookie_holding_the_token_opens_nothing(edge):
    p = edge()
    assert _req(p, "GET", "/", {"Cookie": f"{LABEL}_auth_token={TOKEN}"})[0] == 401
    assert _req(p, "GET", "/", {"Cookie": COOKIE})[0] == 200


def test_the_key_works_as_token_for_tunnel_links_but_not_as_bearer(edge):
    p = edge()
    status, headers = _req(p, "GET", f"/?token={KEY}", {"Accept": "text/html"})
    assert status == 302 and COOKIE in headers.get("set-cookie", "")
    assert _req(p, "GET", "/", {"Authorization": f"Bearer {KEY}"})[0] == 401


def test_the_caddyfile_carries_no_credential(monkeypatch):
    """Non-root programs read /etc/Caddyfile (Selkies), so every credential lives in
    the root-only snippets file it imports."""
    monkeypatch.setenv("VAST_CONTAINERLABEL", LABEL)
    monkeypatch.setenv("VAST_TCP_PORT_1111", "1")
    monkeypatch.setenv("ENABLE_HTTPS", "false")
    monkeypatch.setenv("ENABLE_AUTH", "true")
    monkeypatch.setenv("OPEN_BUTTON_TOKEN", TOKEN)
    monkeypatch.setenv("WEB_PASSWORD", "web-pass-for-tests")
    monkeypatch.setattr(ccm, "CADDY_BIN", _caddy())
    cfg = {"Instance Portal": {"external_port": 1111, "internal_port": 11111,
           "hostname": "localhost", "open_path": "/", "name": "Instance Portal"}}
    caddyfile, auth, *_ = ccm.generate_caddyfile(cfg)
    key = ccm.read_instance_key(ccm.COOKIE_KEY_FILE, LABEL)
    for secret in (TOKEN, "web-pass-for-tests", key, "$2a$"):
        assert secret not in caddyfile
        assert secret in auth
    assert f"import {ccm.AUTH_SNIPPETS_FILE}" in caddyfile
    ccm._write_private(ccm.AUTH_SNIPPETS_FILE, auth)
    assert os.stat(ccm.AUTH_SNIPPETS_FILE).st_mode & 0o077 == 0
    assert os.stat(ccm.KEY_DIR).st_mode & 0o077 == 0


def test_the_key_is_tied_to_the_container_label():
    first = ccm.instance_key(ccm.COOKIE_KEY_FILE, "C.1")
    assert ccm.instance_key(ccm.COOKIE_KEY_FILE, "C.1") == first
    # A snapshot or committed image started as another instance gets a new key.
    assert ccm.instance_key(ccm.COOKIE_KEY_FILE, "C.2") != first
    assert ccm.read_instance_key(ccm.COOKIE_KEY_FILE, "C.1") is None


def test_changing_the_credentials_replaces_the_key():
    # Changing the web password signs every browser out.
    first = ccm.instance_key(ccm.COOKIE_KEY_FILE, "C.1", "vastai\0old-password\0tok")
    assert ccm.instance_key(ccm.COOKIE_KEY_FILE, "C.1", "vastai\0old-password\0tok") == first
    second = ccm.instance_key(ccm.COOKIE_KEY_FILE, "C.1", "vastai\0new-password\0tok")
    assert second != first
    with open(os.path.join(ccm.KEY_DIR, ccm.COOKIE_KEY_FILE)) as f:
        assert f.read().split("\n")[:2] == ["C.1", second]  # what the portal reads
