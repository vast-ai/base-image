"""ADR 0074: logs never carry a credential. The shared rule in portal/redact.py."""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "portal"))

import redact  # noqa: E402

ENV = {
    "OPEN_BUTTON_TOKEN": "obt-0123456789abcdef",
    "WEB_PASSWORD": "pw-secret-value",
    "HF_TOKEN": "hf_ABCDEFGHIJKLMNOP",
    "MY_SERVICE_API_KEY": "svc-key-99887766",
    "PATH": "/usr/bin:/bin",
}


def _creds(tmp_path, environ=ENV, env_file_text="", extras=(), workspace_env_text=""):
    env_file = tmp_path / "environment"
    env_file.write_text(env_file_text)
    workspace_env = tmp_path / "workspace.env"
    workspace_env.write_text(workspace_env_text)
    return redact.Credentials(environ=environ, env_file=str(env_file), extra_sources=extras,
                              workspace_env_file=str(workspace_env))


def _leaks(output, value):
    """The value, or a prefix of it longer than 7 characters, in the output."""
    return any(value[:k] in output for k in range(8, len(value) + 1))


@pytest.mark.parametrize("binary", [False, True])
def test_every_credential_split_at_every_position(tmp_path, binary):
    creds = _creds(tmp_path)
    for name in ("OPEN_BUTTON_TOKEN", "WEB_PASSWORD", "HF_TOKEN", "MY_SERVICE_API_KEY"):
        value = ENV[name]
        text = f"started http://x:1111/?token={value}&a=1\nnext line\n"
        data = text.encode() if binary else text
        for cut in range(len(data) + 1):
            r = redact.StreamRedactor(creds, binary=binary)
            out = r.feed(data[:cut]) + r.feed(data[cut:]) + r.flush()
            out = out.decode() if binary else out
            assert not _leaks(out, value), (name, cut, out)
            assert f"${name}" in out
            assert out.replace(f"${name}", value) == text


def test_mutation_without_the_hold_a_split_credential_leaks(tmp_path, monkeypatch):
    """With nothing held at the end of a piece, the split test above sees the leak."""
    monkeypatch.setattr(redact._Table, "hold_from", lambda self, plain, end: len(plain.raw))
    creds = _creds(tmp_path)
    value = ENV["OPEN_BUTTON_TOKEN"]
    text = f"token={value}\n"
    r = redact.StreamRedactor(creds)
    out = r.feed(text[:12]) + r.feed(text[12:]) + r.flush()
    assert _leaks(out, value)


@pytest.mark.parametrize("binary", [False, True])
def test_a_credential_split_by_colour_codes_is_redacted_at_every_cut(tmp_path, binary):
    """Programs colour parts of a line. Stripping the colour for the clean log and the
    console would join the pieces again, so the pieces are a credential too."""
    creds = _creds(tmp_path)
    value = ENV["OPEN_BUTTON_TOKEN"]
    long_sgr = "\x1b[" + ";".join(["38;2;1;2;3"] * 40) + "m"  # longer than the value
    text = f"key {value[:6]}\x1b[1m{value[6:9]}\x1b7{value[9:12]}\x1b[0m{long_sgr}{value[12:]}\x1b[0m end\n"
    data = text.encode() if binary else text
    for cut in range(len(data) + 1):
        r = redact.StreamRedactor(creds, binary=binary)
        out = r.feed(data[:cut]) + r.feed(data[cut:]) + r.flush()
        out = out.decode() if binary else out
        assert out == f"key $OPEN_BUTTON_TOKEN\x1b[1m\x1b7\x1b[0m{long_sgr}\x1b[0m end\n", (cut, out)


# log-tee's cleaning for the console and the clean log, as it stands in log-tee.
def _as_log_tee_cleans(text):
    import re
    return re.sub(r"\x1b\[\??[0-9;]*[A-Za-z]|\x1b[^\[[]", "", text).replace("\x1b", "")


@pytest.mark.parametrize("text", [
    lambda v: f"a {v[:4]}\x1b{v[4:]} b\n",            # a lone ESC inside the value
    lambda v: f"a {v[:2]}\x1b\x1b[1m{v[2:]} b\n",      # a lone ESC, then a colour code
    lambda v: f"a \x1b[{v} b\n",                       # a broken control sequence before it
    lambda v: f"a \x1b[12;{v} b\n",
    lambda v: f"a \x1b{v}\n",                          # ESC straight before the value
    lambda v: f"a \x1b\x1b{v[:3]}\x1b[1m{v[3:]}\n",    # two ESCs: one escape, then the value
])
def test_malformed_escapes_never_hide_a_credential(tmp_path, text):
    """The value is caught in the text as it stands and as log-tee cleans it, and the
    output is the same however the text is cut."""
    creds = _creds(tmp_path)
    value = ENV["OPEN_BUTTON_TOKEN"]
    text = text(value)
    whole = redact.redact(text, creds)
    for cut in range(len(text) + 1):
        r = redact.StreamRedactor(creds)
        out = r.feed(text[:cut]) + r.feed(text[cut:]) + r.flush()
        assert out == whole, (cut, out)
        assert value not in out and value not in _as_log_tee_cleans(out), (cut, out)


def test_short_values_pass_through(tmp_path):
    creds = _creds(tmp_path, environ={"OPEN_BUTTON_TOKEN": "1", "WEB_PASSWORD": "abc"})
    text = "1 abc 11 abcabc\n"
    assert redact.redact(text, creds) == text


def test_values_in_etc_environment_are_read(tmp_path):
    creds = _creds(tmp_path, environ={},
                   env_file_text='PATH="/usr/bin"\nCIVITAI_TOKEN="civ-1234567890"\nexport X_SECRET=shh-secret-1\n')
    out = redact.redact("a civ-1234567890 b shh-secret-1\n", creds)
    assert out == "a $CIVITAI_TOKEN b $X_SECRET\n"


def test_env_file_values_are_read_as_the_shell_reads_them(tmp_path):
    # The lines come from the boot stage's own writer, so a change to how it quotes a
    # value fails here. Nothing is in the process environment: only the file is read.
    import pathlib, subprocess
    stage = pathlib.Path(__file__).resolve().parents[2] / "ROOT/etc/vast_boot.d/10-prep-env.sh"
    if not stage.exists():
        pytest.skip("the boot stage is not in this checkout")
    src = stage.read_text()
    func = src[src.index("_vast_dump_env() {"):]
    func = func[:func.index("\n}\n") + 3]
    values = {
        "A_TOKEN": "it's-a-$ecret\\with`ticks\"",
        "B_TOKEN": "line-one\nline-two-secret",
        "C_TOKEN": "has 'quotes' only-1",
    }
    lines = subprocess.run(["bash", "-c", func + "_vast_dump_env"], env=values,
                           capture_output=True, text=True, check=True).stdout
    lines += "D_TOKEN=trailing-1234567 # a note\n"
    creds = _creds(tmp_path, environ={}, env_file_text=lines)
    text = " | ".join(list(values.values()) + ["trailing-1234567"]) + "\n"
    out = redact.redact(text, creds)
    for v in list(values.values()) + ["trailing-1234567"]:
        assert not _leaks(out, v), (v, lines)


# Each right-hand side as a line of /etc/environment or .env; none uses $NAME, which
# bash would expand and the file keeps as written (ADR 0052).
BASH_LINES = [
    r'"hf_\$dollar-secret"',
    r'"back\\slash\`tick\"quote-1"',
    "'it'\\''s-a-secret-1'",
    r"$'line-one\nline-two-\'q\''",
    "plain-secret-1 # a note",
    r'"keeps\nbackslash-n-1"',
    r"esc\aped\ value-1",
    "'first-secret-part\nsecond-secret-part'",
    '"pem-line-one\npem-line-two\n"',
]


@pytest.mark.parametrize("rhs", BASH_LINES)
def test_env_file_values_match_what_bash_sources(tmp_path, rhs):
    # Whatever bash makes of a line when a service sources the file is a value the
    # redactor knows.
    import subprocess
    f = tmp_path / "line.env"
    f.write_text(f"X_TOKEN={rhs}\n")
    sourced = subprocess.run(["bash", "-c", 'set -a; . "$1"; printf %s "$X_TOKEN"', "-", str(f)],
                             env={}, capture_output=True, text=True, check=True).stdout
    values = [v for n, v in redact._read_env_file(str(f)) if n == "X_TOKEN"]
    assert sourced in values, (rhs, sourced, values)


@pytest.mark.parametrize("where", ["env_file_text", "workspace_env_text"])
def test_a_quoted_value_over_several_lines_is_redacted(tmp_path, where):
    text = "APP_SECRET='first-secret-part\nsecond-secret-part'\nNEXT_TOKEN=next-token-value\n"
    creds = _creds(tmp_path, environ={}, **{where: text})
    out = redact.redact("a first-secret-part\nsecond-secret-part b next-token-value\n", creds)
    assert out == "a $APP_SECRET b $NEXT_TOKEN\n"


@pytest.mark.parametrize("where", ["env_file_text", "workspace_env_text"])
def test_an_escaped_dollar_in_double_quotes_is_redacted(tmp_path, where):
    creds = _creds(tmp_path, environ={}, **{where: 'HF_TOKEN="hf_\\$dollar-secret"\n'})
    out = redact.redact("got hf_$dollar-secret\n", creds)
    assert out == "got $HF_TOKEN\n"


def test_a_credential_added_later_is_caught(tmp_path):
    creds = _creds(tmp_path, environ={})
    r = redact.StreamRedactor(creds)
    assert r.feed("late-token-value\n") == "late-token-value\n"
    (tmp_path / "environment").write_text("LATE_TOKEN=late-token-value\n")
    assert r.feed("late-token-value\n") == "$LATE_TOKEN\n"


def test_extra_sources_and_shared_values(tmp_path):
    # The key file exactly as the config writer makes it, read as the shipped source
    # says: a change to either side's format fails here.
    import caddy_config_manager as ccm
    key = ccm.instance_key(ccm.COOKIE_KEY_FILE, "C.1", "vastai\0pw\0tok")
    edge = ccm.instance_key(ccm.EDGE_KEY_FILE, "C.1")
    extras = tuple((f"{ccm.KEY_DIR}/{name}", repl, line)
                   for name in (ccm.COOKIE_KEY_FILE, ccm.EDGE_KEY_FILE)
                   for path, repl, line in redact.EXTRA_SOURCES if path.endswith("/" + name))
    environ = {"WEB_PASSWORD": "same-value-123", "OPEN_BUTTON_TOKEN": "same-value-123"}
    creds = _creds(tmp_path, environ=environ, extras=extras)
    out = redact.redact(f"{key} {edge} same-value-123\n", creds)
    # The fixed list's order decides which name a shared value is shown as.
    assert out == "[sign-in cookie key] [portal key] $OPEN_BUTTON_TOKEN\n"


def test_every_value_of_a_name_in_every_source_is_caught(tmp_path):
    # Services source /etc/environment and $WORKSPACE/.env over what they inherited,
    # so a value changed there after start is the one they print.
    creds = _creds(tmp_path, environ={"HF_TOKEN": "hf_value_at_start"},
                   env_file_text="HF_TOKEN=hf_value_changed\n",
                   workspace_env_text="export CIVITAI_TOKEN='civitai-in-workspace'\n")
    out = redact.redact("hf_value_at_start hf_value_changed civitai-in-workspace\n", creds)
    assert out == "$HF_TOKEN $HF_TOKEN $CIVITAI_TOKEN\n"


def test_a_value_stays_caught_after_its_file_changes(tmp_path):
    # A service started before the change still runs with the old value, and an
    # editor that truncates before writing leaves the file empty for a moment.
    old, new = "hf_old_value_123", "hf_new_value_456"
    key_file = tmp_path / "key"
    key_file.write_text("C.1\nkey-old-value-123\n")
    creds = _creds(tmp_path, environ={}, workspace_env_text=f"HF_TOKEN={old}\n",
                   extras=((str(key_file), "[key]", 1),))
    assert redact.redact(f"{old} key-old-value-123", creds) == "$HF_TOKEN [key]"
    workspace_env = tmp_path / "workspace.env"
    workspace_env.write_text("")
    assert redact.redact(f"{old}\n", creds) == "$HF_TOKEN\n"
    workspace_env.write_text(f"HF_TOKEN={new}\n")
    key_file.write_text("C.1\nkey-new-value-456\n")
    out = redact.redact(f"{old} {new} key-old-value-123 key-new-value-456\n", creds)
    assert out == "$HF_TOKEN $HF_TOKEN [key] [key]\n"


@pytest.mark.parametrize("text", [
    'HF_TOKEN="hf_super_\\\nsecret_0123456789"\n',
    'HF_TOKEN=hf_super_\\\nsecret_0123456789\n',
], ids=["double-quoted", "unquoted"])
def test_a_value_continued_with_a_backslash_is_joined_as_bash_joins_it(tmp_path, text):
    creds = _creds(tmp_path, environ={}, workspace_env_text=text)
    assert redact.redact("hf_super_secret_0123456789\n", creds) == "$HF_TOKEN\n"


@pytest.mark.parametrize("text", [
    "HF_TOKEN='hf_super_\\\nsecret_0123456789'\n",
    "HF_TOKEN=$'hf_super_\\\nsecret_0123456789'\n",
], ids=["single-quoted", "ansi-c"])
def test_a_backslash_and_newline_in_single_quotes_stay_in_the_value(tmp_path, text):
    creds = _creds(tmp_path, environ={}, workspace_env_text=text)
    assert redact.redact("hf_super_\\\nsecret_0123456789\n", creds) == "$HF_TOKEN\n"


def test_the_workspace_etc_environment_names_is_followed(tmp_path):
    # Services source /etc/environment before $WORKSPACE/.env, so a WORKSPACE set there
    # decides which .env they read, whatever this process started with.
    (tmp_path / "new").mkdir()
    (tmp_path / "new" / ".env").write_text("HF_TOKEN=hf_new_workspace_123\n")
    env_file = tmp_path / "environment"
    env_file.write_text("")
    creds = redact.Credentials(environ={"WORKSPACE": str(tmp_path / "old")},
                               env_file=str(env_file), extra_sources=())
    assert redact.redact("hf_new_workspace_123", creds) == "hf_new_workspace_123"
    env_file.write_text(f"WORKSPACE='{tmp_path / 'new'}'\n")
    assert redact.redact("hf_new_workspace_123", creds) == "$HF_TOKEN"
    (tmp_path / "new" / ".env").write_text("HF_TOKEN=hf_changed_value_456\n")
    assert redact.redact("hf_new_workspace_123 hf_changed_value_456", creds) == "$HF_TOKEN $HF_TOKEN"


def test_names_that_count_as_credentials():
    for name in ("API_KEY", "OPENAI_API_KEY", "DB_PASSWORD", "FTP_PASS", "APP_SECRET",
                 "AWS_SECRET_KEY", "AWS_SECRET_ACCESS_KEY", "TS_AUTHKEY", "GH_TOKEN",
                 "JUPYTER_TOKEN"):
        assert redact.is_credential_name(name), name
    for name in ("PATH", "TOKENIZERS_PARALLELISM", "PASSWORD_HINT", "MAX_TOKENS", "AWS_ACCESS_KEY_ID"):
        assert not redact.is_credential_name(name), name
