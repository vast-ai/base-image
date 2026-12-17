"""AccessCheck: the portal and the tunnel manager admit only their real callers (ADR 0078).

A caller inside the container is admitted. A proxied request is
admitted only by the portal, and only when it carries the key Caddy was configured
with. The tunnel manager admits local callers only. Whether the middleware is
attached to each app is checked here for the tunnel manager and in
test_provision_route_wiring.py for the portal.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "portal"))
import access_check as ca  # noqa: E402

KEY = "ab" * 32


def _run(scope_type, headers, allow_caddy):
    called, sent = [], []

    async def app(scope, receive, send):
        called.append(True)

    async def receive():
        return {"type": "http.request"}

    async def send(message):
        sent.append(message)

    scope = {"type": scope_type, "headers": [(k.encode(), v.encode()) for k, v in headers.items()]}
    loop = asyncio.new_event_loop()  # leaves the current loop alone for other test files
    try:
        loop.run_until_complete(ca.AccessCheck(app, allow_caddy=allow_caddy)(scope, receive, send))
    finally:
        loop.close()
    return bool(called), sent


@pytest.fixture(autouse=True)
def key_file(tmp_path, monkeypatch):
    path = tmp_path / "edge-key"
    path.write_text(f"C.test\n{KEY}\nbinding\n")  # the layout the config writer uses
    monkeypatch.setattr(ca, "EDGE_KEY_FILE", str(path))
    return path


PROXIED = {"x-real-ip": "203.0.113.5"}


@pytest.mark.parametrize("allow_caddy", [True, False])
def test_local_caller_is_admitted(allow_caddy):
    assert _run("http", {}, allow_caddy)[0]


@pytest.mark.parametrize("headers", [PROXIED, {"cf-ray": "x"},
                                     {**PROXIED, ca.EDGE_HEADER: "cd" * 32}])
def test_proxied_without_the_key_is_refused(headers):
    admitted, sent = _run("http", headers, allow_caddy=True)
    assert not admitted and sent[0]["status"] == 403


def test_proxied_with_the_key_is_admitted_by_the_portal_only():
    headers = {**PROXIED, ca.EDGE_HEADER: KEY}
    assert _run("http", headers, allow_caddy=True)[0]
    assert not _run("http", headers, allow_caddy=False)[0]


def test_no_key_file_admits_no_proxied_request(key_file):
    key_file.unlink()
    assert not _run("http", {**PROXIED, ca.EDGE_HEADER: KEY}, allow_caddy=True)[0]


def test_websocket_is_checked_too():
    admitted, sent = _run("websocket", PROXIED, allow_caddy=True)
    assert not admitted and sent == [{"type": "websocket.close", "code": 1008}]


def test_tunnel_manager_admits_local_callers_only():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tunnel_manager"))
    import tunnel_manager as tm

    checks = [m for m in tm.app.user_middleware if m.cls is ca.AccessCheck]
    assert len(checks) == 1
    assert checks[0].kwargs == {"allow_caddy": False}


def test_a_caddyfile_from_an_older_portal_is_found(tmp_path):
    caddyfile = tmp_path / "Caddyfile"
    caddyfile.write_text(":1111 {\n}\n")
    written = caddyfile.stat().st_mtime
    assert ca.caddy_config_is_older(written - 5, str(caddyfile))
    # Written before this run of Caddy: Caddy is about to write a new one.
    assert not ca.caddy_config_is_older(written + 5, str(caddyfile))
    caddyfile.write_text("")  # the config writer is part way through
    assert not ca.caddy_config_is_older(written - 5, str(caddyfile))
    caddyfile.write_text(f"{ca.CADDY_KEY_IMPORT}\n:1111 {{\n}}\n")
    assert not ca.caddy_config_is_older(written - 5, str(caddyfile))
    assert not ca.caddy_config_is_older(written - 5, str(tmp_path / "absent"))


def _fresh(relative, name):
    """A fresh copy of a module: the fixtures move the shared copies' paths."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parents[1] / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_portal_reads_what_the_config_writer_writes():
    ccm = _fresh("caddy_manager/caddy_config_manager.py", "ccm_defaults")
    check = _fresh("portal/access_check.py", "access_check_defaults")
    assert check.CADDY_KEY_IMPORT == f"import {ccm.AUTH_SNIPPETS_FILE}"
    assert check.EDGE_KEY_FILE == f"{ccm.KEY_DIR}/{ccm.EDGE_KEY_FILE}"
