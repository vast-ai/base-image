"""The launch PATH keeps /opt/sys-venv/shim's pip; the PATH after boot does not have it (L131).

The snippets run are cut from the shipped files, with /opt/sys-venv moved to a temp dir.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
HOOK = REPO / "ROOT/etc/vast_boot.d/10-prep-env.sh"
WRAPPER = REPO / "ROOT/opt/instance-tools/bin/jupyter"
CONVERT = REPO / "tools/convert-non-vast-image.sh"


def _sh(script: str, **env: str) -> str:
    return subprocess.run(["/bin/bash", "-euc", script], env={"PATH": "/usr/bin:/bin", **env},
                          capture_output=True, text=True, check=True).stdout.strip()


def _sys_venv(tmp_path: Path) -> Path:
    """/opt/sys-venv with the shim and tools directories the convert script makes."""
    sv = tmp_path / "sys-venv"
    (sv / "bin").mkdir(parents=True)
    for n in ("pip", "pip3", "pip3.12", "python", "python3", "python3.12", "jupyter", "supervisorctl"):
        f = sv / "bin" / n
        f.write_text('#!/bin/bash\necho "$0|$PATH"\n')
        f.chmod(0o755)
    text = CONVERT.read_text()
    block = text[text.index("mkdir -p /opt/sys-venv/shim"):text.index("# /venv/main: a plain venv")]
    _sh(block.replace("/opt/sys-venv", str(sv)))
    return sv


def _swap_line(path: Path) -> str:
    lines = [ln for ln in path.read_text().splitlines() if ln.startswith("[[ -d /opt/sys-venv/tools ]]")]
    assert len(lines) == 1
    return lines[0]


def test_tools_is_the_shim_without_pip_and_python(tmp_path):
    sv = _sys_venv(tmp_path)
    assert {p.name for p in (sv / "shim").iterdir()} == {p.name for p in (sv / "bin").iterdir()}
    assert {p.name for p in (sv / "tools").iterdir()} == {"jupyter", "supervisorctl"}


def test_boot_never_changes_the_shim():
    for f in sorted((REPO / "ROOT/etc/vast_boot.d").rglob("*.sh")):
        assert not re.search(r"^\s*(rm|mv)\b.*sys-venv/shim", f.read_text(), re.M), f.name


def test_the_hook_and_the_jupyter_wrapper_make_the_same_swap():
    assert _swap_line(HOOK) == _swap_line(WRAPPER)


def test_the_swap_changes_only_the_shim_entry():
    line = _swap_line(HOOK).replace("-d /opt/sys-venv/tools", "-d /")
    path = "/opt/sys-venv/shim-extra/bin:/opt/instance-tools/bin:/opt/sys-venv/shim:/opt/engine/bin:/usr/bin:/bin"
    out = _sh(line + '; echo "$PATH"', PATH=path)
    assert out == path.replace("/shim:", "/tools:")
    assert _sh(line + '; echo "$PATH"', PATH="/usr/bin:/bin") == "/usr/bin:/bin"


def test_jupyter_started_with_the_launch_path_does_not_pass_the_shim_on(tmp_path):
    sv = _sys_venv(tmp_path)
    wrapper = tmp_path / "jupyter"
    esc = str(sv).replace("/", "\\/")
    wrapper.write_text(WRAPPER.read_text().replace("\\/opt\\/sys-venv", esc).replace("/opt/sys-venv", str(sv)))
    out = _sh(f'bash "{wrapper}" lab', PATH=f"{sv}/shim:/usr/bin:/bin")
    assert out == f"{sv}/bin/jupyter|{sv}/tools:/usr/bin:/bin"
