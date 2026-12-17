"""The generated Caddyfile, served by a real Caddy, routes requests as ADR 0078 says.

* A well-known public path (manifest, security.txt, change-password) requested
  without credentials is answered by Caddy itself: 404, no sign-in challenge, and
  nothing reaches the app.
* The same path requested by a signed-in browser reaches the app.
* Requests Caddy forwards to the portal carry the edge key, set by Caddy whatever the
  client sent; no other app receives it.
"""
from __future__ import annotations

import http.server
import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

import pytest

_PORTAL_AIO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_PORTAL_AIO, "caddy_manager"))
import caddy_config_manager as ccm  # noqa: E402

TOKEN = "0123456789abcdef" * 4
LABEL = "C.test"
COOKIE_KEY = "ab" * 32
PUBLIC_PATHS = ["/manifest.json", "/manifest.webmanifest", "/site.webmanifest",
                "/security.txt", "/.well-known/security.txt", "/.well-known/change-password"]


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _Backend:
    """Records every request it receives, with its headers."""

    def __init__(self):
        self.seen = []
        backend = self

        class H(http.server.BaseHTTPRequestHandler):
            def _answer(self):
                backend.seen.append((self.command, self.path, dict(self.headers)))
                body = b"from-app"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = _answer

            def log_message(self, *a):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


def _caddy_binary():
    caddy = shutil.which("caddy") or (ccm.CADDY_BIN if os.path.exists(ccm.CADDY_BIN) else None)
    if not caddy:
        if os.environ.get("CI_REQUIRE_CADDY"):
            pytest.fail("CI_REQUIRE_CADDY set but no caddy binary on PATH")
        pytest.skip("needs a real caddy binary")
    return caddy


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    caddy = _caddy_binary()
    portal, app = _Backend(), _Backend()
    portal_ext, app_ext = _free_port(), _free_port()
    env = {"VAST_CONTAINERLABEL": LABEL, "OPEN_BUTTON_TOKEN": TOKEN, "ENABLE_AUTH": "true",
           "ENABLE_HTTPS": "false", f"VAST_TCP_PORT_{portal_ext}": "1",
           f"VAST_TCP_PORT_{app_ext}": "1"}
    saved = {k: os.environ.get(k) for k in env}
    saved = {**saved, "WEB_PASSWORD": os.environ.pop("WEB_PASSWORD", None)}
    saved_attrs = {a: getattr(ccm, a) for a in ("CADDY_BIN", "PORTAL_INTERNAL_PORT", "KEY_DIR",
                                                  "AUTH_SNIPPETS_FILE")}
    key_dir = str(tmp_path_factory.mktemp("vast-portal"))
    os.environ.update(env)
    ccm.CADDY_BIN, ccm.PORTAL_INTERNAL_PORT, ccm.KEY_DIR = caddy, portal.port, key_dir
    ccm.AUTH_SNIPPETS_FILE = os.path.join(key_dir, "auth.caddy")
    try:
        # Seed the cookie key for these credentials, as the writer binds it.
        bound = "\0".join(("vastai", TOKEN, TOKEN))
        ccm._write_private(os.path.join(key_dir, ccm.COOKIE_KEY_FILE),
                           f"{LABEL}\n{COOKIE_KEY}\n{ccm._binding(COOKIE_KEY, bound)}\n")
        cfg = {
            "Instance Portal": {"external_port": portal_ext, "internal_port": portal.port,
                                "hostname": "127.0.0.1", "open_path": "/", "name": "Instance Portal"},
            "App": {"external_port": app_ext, "internal_port": app.port,
                    "hostname": "127.0.0.1", "open_path": "/", "name": "App"},
        }
        caddyfile, auth, *_ = ccm.generate_caddyfile(cfg)
        ccm._write_private(ccm.AUTH_SNIPPETS_FILE, auth)
        edge_key = ccm.read_instance_key(ccm.EDGE_KEY_FILE, LABEL)
    finally:
        for a, v in saved_attrs.items():
            setattr(ccm, a, v)
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    with tempfile.NamedTemporaryFile("w", suffix=".caddy", delete=False) as f:
        f.write(caddyfile)
    proc = subprocess.Popen([caddy, "run", "--adapter", "caddyfile", "--config", f.name],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    deadline = time.time() + 20
    while time.time() < deadline:
        try:
            socket.create_connection(("127.0.0.1", app_ext), timeout=0.5).close()
            socket.create_connection(("127.0.0.1", portal_ext), timeout=0.5).close()
            break
        except OSError:
            time.sleep(0.1)
    else:
        proc.kill()
        pytest.fail("caddy did not start: " + proc.stderr.read().decode()[-2000:])
    yield {"portal": portal, "app": app, "portal_ext": portal_ext, "app_ext": app_ext,
           "edge_key": edge_key}
    proc.kill()
    proc.wait()
    os.unlink(f.name)


def _get(port, path, method="GET", headers=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method,
                                 headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


COOKIE = {"Cookie": f"{LABEL}_auth_token={COOKIE_KEY}"}
BASIC = {"Authorization": "Basic " + base64.b64encode(f"vastai:{TOKEN}".encode()).decode()}
BEARER = {"Authorization": f"Bearer {TOKEN}"}


@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize("path", PUBLIC_PATHS)
def test_public_path_without_credentials_is_answered_by_caddy(site, path, method):
    for backend, port in ((site["portal"], site["portal_ext"]), (site["app"], site["app_ext"])):
        before = len(backend.seen)
        status, headers, _ = _get(port, path, method)
        assert status == 404, (port, path, status)
        assert headers.get("WWW-Authenticate") is None, "no sign-in challenge on a public path"
        assert len(backend.seen) == before, "Caddy answers this path itself"


@pytest.mark.parametrize("creds", [COOKIE, BASIC, BEARER], ids=["cookie", "basic", "bearer"])
def test_public_path_signed_in_reaches_the_app(site, creds):
    status, _, body = _get(site["app_ext"], "/manifest.json", headers=creds)
    assert (status, body) == (200, b"from-app")


def test_public_path_with_wrong_credentials_asks_for_sign_in(site):
    status, headers, _ = _get(site["app_ext"], "/manifest.json",
                              headers={"Authorization": "Basic d3Jvbmc6d3Jvbmc="})
    assert status == 401 and headers.get("WWW-Authenticate", "").startswith("Basic")


def test_other_paths_still_ask_for_sign_in(site):
    status, headers, _ = _get(site["app_ext"], "/anything")
    assert status == 401 and headers.get("WWW-Authenticate", "").startswith("Basic")


def test_portal_resolver_is_answered_by_caddy(site):
    before = len(site["portal"].seen)
    status, headers, _ = _get(site["portal_ext"], "/portal-resolver")
    assert status == 200 and headers.get("Access-Control-Allow-Origin") == "*"
    assert len(site["portal"].seen) == before


def test_portal_gets_the_edge_key_and_no_other_app_does(site):
    forged = {**COOKIE, ccm.EDGE_HEADER: "not-the-key"}
    assert _get(site["portal_ext"], "/", headers=forged)[0] == 200
    assert _get(site["app_ext"], "/", headers=COOKIE)[0] == 200
    portal_headers = {k.lower(): v for k, v in site["portal"].seen[-1][2].items()}
    app_headers = json.dumps(site["app"].seen[-1][2])
    assert site["edge_key"] and portal_headers.get(ccm.EDGE_HEADER.lower()) == site["edge_key"]
    assert site["edge_key"] not in app_headers
