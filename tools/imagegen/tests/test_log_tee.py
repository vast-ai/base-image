"""log-tee's clean copy carries no escape sequence, wherever the reads fall.

Every supervised service logs through /usr/local/bin/log-tee, which keeps colour in
the portal's copy and strips it from the clean copy and from stdout. It reads its
input in pieces, and a piece can end inside an escape sequence. Cleaning each piece
on its own let the two halves through, and one after the other they are the
sequence again: a colour code in /var/log/<name>.log, which base/70-logging rejects.
Where the reads fall depends on timing, so it showed on some machines only.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

from imagegen.discover import find_repo_root

LOG_TEE = find_repo_root(Path(__file__).resolve()) / "ROOT/usr/local/bin/log-tee"


@pytest.fixture(scope="module")
def log_tee():
    loader = importlib.machinery.SourceFileLoader("log_tee_under_test", str(LOG_TEE))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    # No bytecode beside the tool: ROOT/ is copied into images as it stands.
    was, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = was
    return module


def _fed(log_tee, pieces):
    stream = log_tee.CleanStream()
    return "".join(stream.feed(p) for p in pieces) + stream.flush()


# Every construct the cleaning treats specially, and the orders that matter: a colour
# code between \r and \n, a code directly after \r, \r\r\n, and a 24-bit foreground
# and background in one code (37 characters of parameters).
TEXT = ("\x1b[32mINFO\x1b[0m load \x1b[1;38;5;208mweights\x1b[0m 40%\r\x1b[?25l100%\r\x1b[0m\n"
        "a\r\r\nb\r\x1b[2Kc\x1b[0m\r\n\x1b[38;2;255;128;100;48;2;100;128;255mdone\x1b[0m\n")
CLEAN = "INFO load weights 40%\n100%\na\n\nb\nc\ndone\n"


def test_any_way_of_cutting_the_input_gives_the_same_clean_text(log_tee):
    assert log_tee._clean_for_stdout(TEXT) == CLEAN
    assert _fed(log_tee, [TEXT]) == CLEAN
    assert _fed(log_tee, list(TEXT)) == CLEAN              # one character per read
    for i in range(1, len(TEXT)):                          # every two cuts
        for j in range(i, len(TEXT)):
            pieces = [TEXT[:i], TEXT[i:j], TEXT[j:]]
            assert _fed(log_tee, pieces) == CLEAN, f"cut at {i} and {j}: {pieces!r}"


def test_text_that_only_looks_like_a_sequence_is_released_without_its_escape(log_tee):
    # Past the cap it is not held for ever, and what is released carries no ESC: a
    # final letter arriving later must not complete a sequence in the clean copy.
    stream = log_tee.CleanStream()
    never_ends = "\x1b[" + "1;" * 200
    out = stream.feed(never_ends)
    assert out != "" and "\x1b" not in out
    assert "\x1b" not in stream.feed("m rest\n") + stream.flush()
    # An ESC that begins nothing this tool recognises does not survive either.
    assert "\x1b" not in _fed(log_tee, ["a\x1b[1~b\n"])


def test_the_end_of_input_ends_a_held_line_and_drops_a_sequence_cut_short(log_tee):
    assert _fed(log_tee, ["progress\r"]) == "progress\n"
    for cut_short in ("\x1b", "\x1b[", "\x1b[38;2;25"):
        assert _fed(log_tee, ["done\n" + cut_short]) == "done\n"


def test_a_sequence_across_the_read_size_stays_out_of_the_clean_log(tmp_path):
    """The tool end to end: a write larger than one read, with a colour code lying
    across the boundary. The portal copy keeps its colour; the clean copy and stdout
    have none."""
    portal = tmp_path / "portal" / "svc.log"
    portal.parent.mkdir()
    data = b"x" * (8192 - 3) + b"\x1b[32mINFO\x1b[0m tail\n"
    done = subprocess.run([sys.executable, str(LOG_TEE), str(portal)], input=data,
                          capture_output=True, timeout=30)
    assert done.returncode == 0, done.stderr
    clean = (tmp_path / "svc.log").read_bytes()
    assert b"\x1b" not in clean and clean.endswith(b"INFO tail\n")
    assert done.stdout == clean
    assert portal.read_bytes() == data


# --- ADR 0074: every output has credentials removed ------------------------- #

REDACT = find_repo_root(Path(__file__).resolve()) / "portal-aio/portal/redact.py"
TOKEN = "obt-0123456789abcdef"


def _run_with_redact(tmp_path, data, module, env=None):
    """Run log-tee as the image does, with its redact module path pointed at `module`."""
    portal = tmp_path / "portal" / "svc.log"
    portal.parent.mkdir(exist_ok=True)
    wrapper = (
        "import importlib.machinery, importlib.util, sys\n"
        f"loader = importlib.machinery.SourceFileLoader('log_tee', {str(LOG_TEE)!r})\n"
        "m = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))\n"
        "loader.exec_module(m)\n"
        f"m.REDACT_MODULE = {str(module)!r}\n"
        f"sys.argv = ['log-tee', {str(portal)!r}]\n"
        "m.main()\n"
    )
    env = {"PATH": "/usr/bin:/bin", "OPEN_BUTTON_TOKEN": TOKEN, **(env or {})}
    done = subprocess.run([sys.executable, "-B", "-c", wrapper], input=data, env=env,
                          capture_output=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return portal.read_bytes(), (tmp_path / "svc.log").read_bytes(), done.stdout


def test_a_credential_across_the_read_size_is_redacted_in_all_three_outputs(tmp_path):
    assert REDACT.exists()  # else the run below would pass output through and prove nothing
    data = b"x" * (8192 - 6) + f" token={TOKEN}\n".encode()
    for out in _run_with_redact(tmp_path, data, REDACT):
        assert TOKEN[:8].encode() not in out
        assert out.endswith(b" token=$OPEN_BUTTON_TOKEN\n")


def test_no_escape_log_tee_strips_can_join_a_credential(tmp_path, log_tee):
    """The redactor must know every escape log-tee strips: one it does not know, inside a
    token, hides the token from it, and stripping then joins the token again."""
    assert REDACT.exists()
    escapes = ["\x1b[1m", "\x1b7", "\x1bM", "\x1b[?25l", "\x1b[" + ";".join(["1"] * 300) + "m"]
    data = TOKEN[:4] + "".join(e + TOKEN[4 + i] for i, e in enumerate(escapes)) + TOKEN[4 + len(escapes):]
    for out in _run_with_redact(tmp_path, f"{data}\n".encode(), REDACT):
        assert TOKEN not in log_tee._strip_escapes(out.decode())
        assert "$OPEN_BUTTON_TOKEN" in out.decode()


def test_a_multiline_credential_printed_on_a_terminal_is_redacted(tmp_path, log_tee):
    """A terminal prints a value's newlines as \\r\\n, and log-tee turns them back into
    \\n: the clean log must not get the value back, however the reads are cut."""
    assert REDACT.exists()
    secret = "first-secret-part\nsecond-secret-part"
    data = "key: " + secret.replace("\n", "\r\n") + "\r\ndone\r\n"
    for out in _run_with_redact(tmp_path, data.encode(), REDACT, env={"APP_SECRET": secret}):
        assert b"secret-part" not in out and b"$APP_SECRET" in out
    loader = importlib.machinery.SourceFileLoader("redact_under_test", str(REDACT))
    redact = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(redact)
    creds = redact.Credentials(environ={"APP_SECRET": secret}, env_file="", extra_sources=(),
                               workspace_env_file="")
    for i in range(1, len(data)):
        r, clean = redact.StreamRedactor(creds), log_tee.CleanStream()
        out = "".join(clean.feed(r.feed(p)) for p in (data[:i], data[i:]))
        out += clean.feed(r.flush()) + clean.flush()
        assert "secret-part" not in out and out == "key: $APP_SECRET\ndone\n", f"cut at {i}"


def test_a_read_the_redactor_fails_on_is_withheld(tmp_path):
    broken = tmp_path / "broken_redact.py"
    broken.write_text("class Credentials:\n    pass\n"
                      "class StreamRedactor:\n"
                      "    def __init__(self, credentials): pass\n"
                      "    def feed(self, text, final=False): raise RuntimeError\n"
                      "    def flush(self): raise RuntimeError\n")
    for out in _run_with_redact(tmp_path, f"token={TOKEN}\n".encode(), broken):
        assert TOKEN.encode() not in out and b"withheld" in out


@pytest.mark.parametrize("source", [
    "raise ImportError('broken')\n",
    "class Credentials:\n    def __init__(self): raise OSError\n"
    "class StreamRedactor:\n    def __init__(self, c): pass\n",
])
def test_a_redactor_that_cannot_load_withholds(tmp_path, source):
    # Installed but broken is not the same as absent: nothing unchecked is written.
    broken = tmp_path / "broken_redact.py"
    broken.write_text(source)
    for out in _run_with_redact(tmp_path, f"token={TOKEN}\nmore\n".encode(), broken):
        assert TOKEN.encode() not in out and b"withheld" in out


def test_without_the_portal_module_output_passes_through(tmp_path):
    data = f"token={TOKEN}\n".encode()
    portal, clean, stdout = _run_with_redact(tmp_path, data, tmp_path / "missing.py")
    assert portal == clean == stdout == data
