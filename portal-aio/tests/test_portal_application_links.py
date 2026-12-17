"""ADR 0077: the portal's application list carries no credential.

Links are plain; the cookie signs the browser in on the instance's address. The only
value handed to the page is the cookie key, for tunnel links, and only to a browser
that already presents it. The platform's own Jupyter (launch mode) is not listed.
"""

import asyncio
import json
import types

import caddy_config_manager as ccm  # on sys.path through conftest

# The fixture stubs httpx and friends in sys.modules for the rest of the session, so
# this file must sort after test_cloudflared_contract.py, as the wiring test does.
from test_provision_route_wiring import portal_app  # noqa: F401  (shared fixture)

LABEL = "C.123"
KEY = "cd" * 32
TOKEN = "instance-token-for-tests"


def _apps():
    return {
        "Instance Portal": {"hostname": "localhost", "external_port": 1111, "internal_port": 11111,
                            "open_path": "/", "name": "Instance Portal"},
        "Jupyter": {"hostname": "localhost", "external_port": 8080, "internal_port": 8080,
                    "open_path": "/", "name": "Jupyter"},
        "ComfyUI": {"hostname": "localhost", "external_port": 8188, "internal_port": 18188,
                    "open_path": "/?tab=1", "name": "ComfyUI"},
    }


def _list(portal, monkeypatch, tmp_path, cookie, apps=_apps):
    key_file = tmp_path / "cookie-key"
    key_file.write_text(f"{LABEL}\n{KEY}\n{ccm._binding(KEY, 'any')}\n")  # the writer's format
    monkeypatch.setattr(portal, "COOKIE_KEY_PATH", str(key_file))
    monkeypatch.setattr(portal, "load_config", lambda: portal.hydrate_applications(apps()))
    monkeypatch.setenv("VAST_CONTAINERLABEL", LABEL)
    monkeypatch.setenv("OPEN_BUTTON_TOKEN", TOKEN)
    for port in (1111, 8080, 8188):  # the platform maps these; Caddy serves them
        monkeypatch.setenv(f"VAST_TCP_PORT_{port}", str(40000 + port))
    request = types.SimpleNamespace(cookies={f"{LABEL}_auth_token": cookie} if cookie else {})
    response = asyncio.run(portal.get_applications(request))
    assert response.headers["cache-control"] == "no-store"
    return json.loads(response.body)


def test_links_are_plain_and_launch_jupyter_is_not_listed(portal_app, monkeypatch, tmp_path):
    listed = _list(portal_app, monkeypatch, tmp_path, KEY)
    assert set(listed) == {"Instance Portal", "ComfyUI"}
    assert listed["ComfyUI"]["open_path"] == "/?tab=1"
    assert TOKEN not in json.dumps(listed)
    assert all(a["tunnel_token"] == KEY for a in listed.values())


def test_the_key_goes_only_to_a_browser_that_presents_it(portal_app, monkeypatch, tmp_path):
    for cookie in (None, TOKEN, "ab" * 32):
        listed = _list(portal_app, monkeypatch, tmp_path, cookie)
        assert all(a["tunnel_token"] is None for a in listed.values()), cookie


def test_jupyter_behind_caddy_stays_listed(portal_app, monkeypatch, tmp_path):
    # Entrypoint launch: Caddy proxies :8080 to the image's Jupyter, which the
    # portal does link.
    def apps():
        a = _apps()
        a["Jupyter"]["internal_port"] = 18080
        return a
    assert "Jupyter" in _list(portal_app, monkeypatch, tmp_path, KEY, apps)


def test_no_key_on_links_to_ports_without_sign_in(portal_app, monkeypatch, tmp_path):
    # Without sign-in on the port nothing strips ?token= before the app sees it.
    def apps():
        a = _apps()
        a["Direct"] = {"hostname": "localhost", "external_port": 7860, "internal_port": 7860,
                       "open_path": "/", "name": "Direct"}
        return a
    monkeypatch.setenv("AUTH_EXCLUDE", "8188, x")
    listed = _list(portal_app, monkeypatch, tmp_path, KEY, apps)
    assert listed["Instance Portal"]["tunnel_token"] == KEY
    assert listed["ComfyUI"]["tunnel_token"] is None
    assert listed["Direct"]["tunnel_token"] is None
    monkeypatch.setenv("ENABLE_AUTH", "false")
    listed = _list(portal_app, monkeypatch, tmp_path, KEY, apps)
    assert all(a["tunnel_token"] is None for a in listed.values())
