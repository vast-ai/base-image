"""Slim boot (ADR 0070): the rc.local hook, the runner's slim profile, vast-boot, the guide
preamble and the GPU probe limit, run offline against the real files with their fixed paths
moved into a sandbox. The mutation tests for L132, L133 and L134 are in test_linter.py."""
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from imagegen.discover import find_repo_root

REPO = find_repo_root(Path(__file__).resolve())
BIN = REPO / "ROOT/opt/instance-tools/bin"
STUB = "#!/bin/bash\n# This file is run on instance start. Output in /var/log/onstart.log\n\n"


def _sandbox(tmp_path, src: Path, name: str | None = None) -> Path:
    """Copy `src` with every fixed path it uses moved under tmp_path."""
    text = src.read_text()
    for real in ("/.launch", "/root/onstart.sh", "/run/vast-boot", "/var/log/vast-boot.log",
                 "/var/log/vast-boot-slim.log", "/var/log/vast-boot-full.log", "/etc/vast_boot.d",
                 "/opt/instance-tools/bin/entrypoint-slim.sh", "/opt/instance-tools/bin/entrypoint.sh",
                 "/proc/1"):
        text = text.replace(real, f"{tmp_path}{real}")
    out = tmp_path / (name or src.name)
    out.write_text(text)
    out.chmod(0o755)
    return out


def _hook_env(tmp_path, onstart: str | None = STUB, launch: bool = True):
    for d in ("root", "var/log", "opt/instance-tools/bin", "proc/1", "run"):
        (tmp_path / d).mkdir(parents=True, exist_ok=True)
    if launch:
        (tmp_path / ".launch").write_text("")
    if onstart is not None:
        (tmp_path / "root/onstart.sh").write_text(onstart)
    slim = tmp_path / "opt/instance-tools/bin/entrypoint-slim.sh"
    slim.write_text(f"#!/bin/bash\necho ran > {tmp_path}/slim-ran\n")
    slim.chmod(0o755)
    return _sandbox(tmp_path, REPO / "ROOT/etc/rc.local")


def _fired(tmp_path) -> bool:
    for _ in range(40):
        if (tmp_path / "slim-ran").exists():
            return True
        time.sleep(0.05)
    return False


def _log(tmp_path) -> str:
    return (tmp_path / "var/log/vast-boot.log").read_text()


# --- the hook's trigger ------------------------------------------------------------ #

@pytest.mark.parametrize("onstart", [STUB, "", "\n\n", "# only a comment\n   # indented comment\n\t\n"])
def test_hook_fires_when_the_onstart_has_no_command(tmp_path, onstart):
    hook = _hook_env(tmp_path, onstart)
    assert subprocess.run(["bash", str(hook)]).returncode == 0
    assert _fired(tmp_path)
    assert "status=queued" in (tmp_path / "run/vast-boot/slim.state").read_text()


@pytest.mark.parametrize("onstart", ["entrypoint.sh\n", STUB + "echo hi\n", "#!/bin/bash\n  touch /tmp/x  # trailing\n"])
def test_hook_is_inert_when_the_onstart_has_a_command(tmp_path, onstart):
    hook = _hook_env(tmp_path, onstart)
    assert subprocess.run(["bash", str(hook)]).returncode == 0
    assert not _fired(tmp_path)
    assert "inert: the on-start has commands" in _log(tmp_path)
    assert not (tmp_path / "run/vast-boot/slim.state").exists()


def test_hook_is_inert_outside_a_platform_launch(tmp_path):
    hook = _hook_env(tmp_path, launch=False)
    subprocess.run(["bash", str(hook)], check=True)
    assert not _fired(tmp_path) and "not a platform SSH/Jupyter launch" in _log(tmp_path)


def test_hook_is_inert_without_an_onstart_file(tmp_path):
    hook = _hook_env(tmp_path, onstart=None)
    subprocess.run(["bash", str(hook)], check=True)
    assert not _fired(tmp_path) and "no readable on-start" in _log(tmp_path)


@pytest.mark.parametrize("value", ["false", "FALSE", "False"])
def test_hook_opt_out(tmp_path, value):
    hook = _hook_env(tmp_path)
    subprocess.run(["bash", str(hook)], check=True, env={**os.environ, "ENABLE_SLIM_BOOT": value})
    assert not _fired(tmp_path) and "ENABLE_SLIM_BOOT=false" in _log(tmp_path)


# --- the hook is safe however the platform runs it (binding condition 3) ------------ #

@pytest.mark.parametrize("onstart", [STUB, "entrypoint.sh\n"])
def test_hook_sourced_under_strict_options_does_not_end_the_shell(tmp_path, onstart):
    hook = _hook_env(tmp_path, onstart)
    r = subprocess.run(["bash", "-c", f"set -euo pipefail; . {hook}; echo SURVIVED"],
                       capture_output=True, text=True, env={"PATH": os.environ["PATH"]})
    assert r.returncode == 0 and "SURVIVED" in r.stdout, r.stderr


@pytest.mark.parametrize("onstart", [STUB, "entrypoint.sh\n"])
def test_hook_in_an_and_chain_lets_the_chain_continue(tmp_path, onstart):
    hook = _hook_env(tmp_path, onstart)
    r = subprocess.run(["bash", "-c", f"bash {hook} && echo NEXT; . {hook} && echo NEXT2"],
                       capture_output=True, text=True)
    assert "NEXT" in r.stdout and "NEXT2" in r.stdout


def test_hook_with_an_unwritable_log_still_succeeds_and_fires(tmp_path):
    hook = _hook_env(tmp_path)
    shutil.rmtree(tmp_path / "var/log")
    (tmp_path / "var/log").write_text("a file where the log directory should be")
    r = subprocess.run(["bash", "-c", f"set -euo pipefail; . {hook}; echo SURVIVED"],
                       capture_output=True, text=True)
    assert r.returncode == 0 and "SURVIVED" in r.stdout
    assert _fired(tmp_path)


# --- the runner: which stages each profile runs ------------------------------------- #

def _runner(tmp_path, pid1="100"):
    stages = tmp_path / "etc/vast_boot.d"
    stages.mkdir(parents=True)
    (tmp_path / "proc/1").mkdir(parents=True)
    trace = tmp_path / "trace"
    def stage(name, header):
        (stages / name).write_text(f"#!/bin/bash\n{header}\necho {name} >> {trace}\n")
    stage("05-a.sh", "# vast-boot-profiles: full slim")
    stage("10-b.sh", "# vast-boot-profiles: full")
    stage("20-c.sh", "# vast-boot-profiles: slim full")
    stage("30-noheader.sh", "# nothing here")
    stage("40-late.sh", "\n\n\n\n\n# vast-boot-profiles: full slim")      # header past line five
    stage("50-slimmer.sh", "# vast-boot-profiles: full slimmer")          # not the word slim
    fake = tmp_path / "fakebin"
    fake.mkdir()
    for tool, body in (("pgrep", "exit ${FAKE_SUPERVISOR:-1}"), ("stat", f"echo {pid1}")):
        (fake / tool).write_text(f"#!/bin/bash\n{body}\n")
        (fake / tool).chmod(0o755)
    runner = _sandbox(tmp_path, BIN / "boot_default.sh")
    env = {**os.environ, "PATH": f"{fake}:{os.environ['PATH']}"}
    return runner, trace, env


def test_slim_profile_runs_only_stages_that_declare_it(tmp_path):
    runner, trace, env = _runner(tmp_path)
    subprocess.run(["bash", str(runner), "--profile", "slim"], check=True, env=env)
    assert trace.read_text().split() == ["05-a.sh", "20-c.sh"]
    state = (tmp_path / "run/vast-boot/slim.state").read_text()
    assert "status=done" in state and "pid1_start=100" in state


def test_full_profile_runs_every_stage_and_writes_no_state(tmp_path):
    """Binding condition 5: the full boot reads no header and records nothing."""
    runner, trace, env = _runner(tmp_path)
    subprocess.run(["bash", str(runner)], check=True, env=env)
    assert trace.read_text().split() == ["05-a.sh", "10-b.sh", "20-c.sh", "30-noheader.sh",
                                         "40-late.sh", "50-slimmer.sh"]
    assert not (tmp_path / "run/vast-boot").exists()


def test_slim_refuses_to_run_over_a_running_supervisor(tmp_path):
    runner, trace, env = _runner(tmp_path)
    r = subprocess.run(["bash", str(runner), "--profile", "slim"], env={**env, "FAKE_SUPERVISOR": "0"},
                       capture_output=True, text=True)
    assert r.returncode == 0 and "supervisor is running" in r.stdout
    assert not trace.exists()


def test_a_second_slim_boot_does_nothing_while_the_first_holds_the_lock(tmp_path):
    runner, trace, env = _runner(tmp_path)
    (tmp_path / "run/vast-boot").mkdir(parents=True)
    lock = tmp_path / "run/vast-boot/slim.lock"
    holder = subprocess.Popen(["bash", "-c", f"exec 9>{lock}; flock 9; echo held; sleep 5"],
                              stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        r = subprocess.run(["bash", str(runner), "--profile", "slim"], env=env, capture_output=True, text=True)
        assert "holds the lock" in r.stdout and not trace.exists()
    finally:
        holder.kill()


# --- vast-boot: state is believed only for this container start ---------------------- #

def _vast_boot(tmp_path, state: str | None, pid1="100", supervisor=False):
    (tmp_path / "run/vast-boot").mkdir(parents=True)
    (tmp_path / "proc/1").mkdir(parents=True)
    if state is not None:
        (tmp_path / "run/vast-boot/slim.state").write_text(state)
    fake = tmp_path / "fakebin"
    fake.mkdir()
    for tool, body in (("pgrep", f"exit {0 if supervisor else 1}"), ("stat", f"echo {pid1}")):
        (fake / tool).write_text(f"#!/bin/bash\n{body}\n")
        (fake / tool).chmod(0o755)
    tool = _sandbox(tmp_path, BIN / "vast-boot")
    env = {**os.environ, "PATH": f"{fake}:{os.environ['PATH']}"}
    return lambda *a: subprocess.run(["bash", str(tool), *a], capture_output=True, text=True, env=env)


def test_status_reports_a_current_slim_boot(tmp_path):
    run = _vast_boot(tmp_path, "status=running\nstage=36-sync-workspace.sh\npid1_start=100\n")
    assert run("status").stdout.splitlines() == ["slim boot: running (36-sync-workspace.sh)", "full boot: not started"]
    assert run("wait", "1").returncode == 1
    assert "still running" in run("login-notice").stdout


def test_state_from_an_earlier_container_start_is_ignored(tmp_path):
    """The overlay persists across stop and start; a `done` from before the restart is stale."""
    run = _vast_boot(tmp_path, "status=done\nstage=\npid1_start=99\n", pid1="100")
    assert run("status").stdout.splitlines()[0] == "slim boot: none"
    assert run("login-notice").stdout == ""
    assert run("wait", "1").returncode == 1


def test_done_slim_boot_waits_at_once_and_login_notice_names_the_full_boot(tmp_path):
    run = _vast_boot(tmp_path, "status=done\nstage=\npid1_start=100\n")
    assert run("wait", "1").returncode == 0
    assert "vast-boot full" in run("login-notice").stdout


def test_full_is_refused_while_supervisor_runs_and_login_notice_goes_quiet(tmp_path):
    run = _vast_boot(tmp_path, "status=done\nstage=\npid1_start=100\n", supervisor=True)
    assert "already running" in run("full").stdout
    assert run("login-notice").stdout == ""


def test_full_does_not_start_while_the_slim_boot_is_unfinished(tmp_path):
    """Binding condition 6: no full boot alongside a slim boot in progress."""
    run = _vast_boot(tmp_path, "status=running\nstage=05-configure-cuda.sh\npid1_start=100\n")
    r = run("full", "1")
    assert r.returncode == 1 and "not starting the full boot" in r.stderr
    assert not (tmp_path / "var/log/vast-boot-full.log").exists()


# --- the guide: the full boot's text is unchanged, slim puts a preamble before it --- #

def _guide(tmp_path, profile: str | None) -> str:
    root = tmp_path / (profile or "full")
    (root / "etc/vast_agents").mkdir(parents=True)
    (root / "etc/vast_agents/base.md").write_text("# Base guide\n\nbody of the base guide\n")
    (root / "opt/instance-tools").mkdir(parents=True)
    shutil.copy(REPO / "ROOT/opt/instance-tools/slim-guide-preamble.md", root / "opt/instance-tools/")
    text = (REPO / "ROOT/etc/vast_boot.d/80-capabilities-manifest.sh").read_text()
    for real in ("/etc/vast_agents", "/etc/vast-agents-guide.md", "/etc/vast_capabilities.json", "/etc/banner",
                 "/opt/instance-tools/slim-guide-preamble.md", "/opt/portal-aio", "/root", "/home/user"):
        text = text.replace(real, f"{root}{real}")
    stage = root / "stage80.sh"
    stage.write_text(text)
    (root / "etc/banner").write_text("Welcome to vast.ai.\nHave fun!\nAI agents: an older line\n")
    pre = f"boot_profile={profile}; " if profile else ""
    subprocess.run(["bash", "-c", f"{pre}WORKSPACE={root}/workspace; . {stage}"], check=True, capture_output=True)
    return (root / "etc/vast-agents-guide.md").read_text().replace(str(root), ""), (root / "etc/banner").read_text()


def test_slim_guide_is_the_preamble_then_the_full_guide_unchanged(tmp_path):
    full, full_banner = _guide(tmp_path, None)
    slim, slim_banner = _guide(tmp_path, "slim")
    assert full.startswith("# Agent guide for this instance")
    preamble = (REPO / "ROOT/opt/instance-tools/slim-guide-preamble.md").read_text()
    assert slim.startswith(preamble) and slim.endswith(full) and len(slim) > len(preamble) + len(full)
    for banner, word in ((full_banner, "it is the operating guide"), (slim_banner, "SLIM setup")):
        agent_lines = [l for l in banner.splitlines() if l.startswith("AI agents:")]
        assert len(agent_lines) == 1 and word in agent_lines[0]
    assert "vast-boot full" in slim_banner and "entrypoint.sh" not in slim_banner


def test_preamble_names_what_is_ignored_and_the_opt_out():
    """Binding condition 7 and the ignored launch variables are documented where an agent reads."""
    text = (REPO / "ROOT/opt/instance-tools/slim-guide-preamble.md").read_text()
    for needle in ("ENABLE_SLIM_BOOT=false", "PROVISIONING_SCRIPT", "HOTFIX_SCRIPT", "vast-boot full", "No ports were declared"):
        assert needle in text


# --- the GPU probe limit ---------------------------------------------------------------- #

def _probe_fn() -> str:
    text = (REPO / "ROOT/etc/vast_boot.d/05-configure-cuda.sh").read_text()
    start = text.index("_vast_probe() {")
    return text[start:text.index("\n}\n", start) + 3]


def test_probe_ends_a_hanging_query_at_the_limit():
    t0 = time.time()
    r = subprocess.run(["bash", "-c", _probe_fn() + "_vast_probe_limit=1; _vast_probe sleep 30; echo rc=$?"],
                       capture_output=True, text=True)
    assert "rc=124" in r.stdout and time.time() - t0 < 10


def test_probe_is_a_plain_call_with_no_limit():
    r = subprocess.run(["bash", "-c", _probe_fn() + "_vast_probe echo through; unset _vast_probe_limit; _vast_probe false; echo rc=$?"],
                       capture_output=True, text=True)
    assert r.stdout.split() == ["through", "rc=1"]


def test_the_forward_compatibility_check_is_not_limited():
    """Binding condition 4 / ADR 0024."""
    text = (REPO / "ROOT/etc/vast_boot.d/05-configure-cuda.sh").read_text()
    line = next(l for l in text.splitlines() if "cuInit" in l or 'LD_LIBRARY_PATH="$COMPAT_DIR" python3' in l)
    assert "_vast_probe" not in line and "timeout" not in line
