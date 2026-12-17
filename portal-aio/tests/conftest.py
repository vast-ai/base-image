import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "caddy_manager"))


@pytest.fixture(autouse=True)
def _private_dir(tmp_path, monkeypatch):
    """The config writer keeps its key and credential snippets under /etc/vast-portal;
    tests use a fresh directory each, so no test sees another's key. Imported here, not
    at the top: the image builds' cloudflared contract job runs these tests with only
    what its own test needs installed, and the config writer needs more."""
    if "caddy_config_manager" not in sys.modules:
        try:
            import caddy_config_manager  # noqa: F401
        except ImportError:
            return
    ccm = sys.modules["caddy_config_manager"]
    key_dir = tmp_path / "vast-portal"
    monkeypatch.setattr(ccm, "KEY_DIR", str(key_dir))
    monkeypatch.setattr(ccm, "AUTH_SNIPPETS_FILE", str(key_dir / "auth.caddy"))
