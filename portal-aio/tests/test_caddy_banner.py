"""ADR 0074: the config writer's banner prints no credential. A generated password
goes to the console only, and is recorded for the log redactors first."""

import os
import sys
import types

import pytest

import caddy_config_manager as ccm

TOKEN = "obt-0123456789abcdef"
PASSWORD = "web-pass-for-tests"


@pytest.fixture
def run_main(monkeypatch, tmp_path, capfd):
    monkeypatch.setitem(sys.modules, "mptcp_off", types.SimpleNamespace(apply=lambda: None))
    monkeypatch.setattr(ccm, "load_config", lambda: {})
    monkeypatch.setattr(ccm, "CADDY_CONFIG", str(tmp_path / "Caddyfile"))
    monkeypatch.setattr(ccm, "CADDY_BIN", "true")
    monkeypatch.setattr(ccm, "GENERATED_PASSWORD_DIR", str(tmp_path / "run"))
    monkeypatch.setattr(ccm, "GENERATED_PASSWORD_FILE", str(tmp_path / "run" / "generated-password"))
    console_r, console_w = os.pipe()
    monkeypatch.setenv("VAST_CONSOLE_FD", str(console_w))
    monkeypatch.setenv("VAST_CONTAINERLABEL", "C.1")

    def run(**env):
        for k in ("WEB_PASSWORD", "OPEN_BUTTON_TOKEN"):
            monkeypatch.delenv(k, raising=False)
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        ccm.main()
        os.close(console_w)
        console = os.read(console_r, 65536).decode()
        return capfd.readouterr().out, console

    return run


@pytest.mark.parametrize("env", [
    {"OPEN_BUTTON_TOKEN": TOKEN},
    {"WEB_PASSWORD": PASSWORD},
    {"OPEN_BUTTON_TOKEN": TOKEN, "WEB_PASSWORD": PASSWORD},
])
def test_the_banner_names_credentials_and_never_prints_them(run_main, env):
    out, console = run_main(**env)
    assert "$OPEN_BUTTON_TOKEN" in out
    for value in env.values():
        assert value not in out and value not in console
    assert console == ""
    assert not os.path.exists(ccm.GENERATED_PASSWORD_FILE)


def test_a_generated_password_goes_to_the_console_only(run_main):
    out, console = run_main()
    recorded = open(ccm.GENERATED_PASSWORD_FILE).read().strip()
    assert len(recorded) >= 8
    assert recorded in console and recorded not in out
    assert os.stat(ccm.GENERATED_PASSWORD_FILE).st_mode & 0o077 == 0
