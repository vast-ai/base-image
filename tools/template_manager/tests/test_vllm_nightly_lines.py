"""build-vllm.yml's nightly step leaves a stale upstream line out (ADR 0072).

Runs the step's real `run:` script (wfexec.step_script) with a stub `docker` that
serves image configs from a fixture, the same way the promote tests stub crane.
L135 only sees that the step reads `created`. These tests check what the step does
with it: which lines reach the matrix, and when the run fails.
"""

from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from wfexec import REPO, requires_tools, step_script

pytestmark = pytest.mark.skipif(not requires_tools(), reason="jq not available")

WORKFLOW = REPO / ".github/workflows/build-vllm.yml"

# Serves `docker buildx imagetools inspect --format '{{ json .Image }}' <repo>:<tag>`
# from FAKE_IMAGES ({"tag": <config JSON>}). An unknown tag exits 1, as a missing
# tag does for the real command. Any other invocation fails loudly rather than
# returning something plausible.
_DOCKER_STUB = r'''#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
if a[:3] != ["buildx", "imagetools", "inspect"] or "--format" not in a:
    sys.stderr.write("docker stub: unexpected call %r\n" % a); sys.exit(97)
tag = a[-1].rsplit(":", 1)[1]
images = json.loads(os.environ["FAKE_IMAGES"])
if tag not in images:
    sys.stderr.write("ERROR: %s: not found\n" % a[-1]); sys.exit(1)
print(json.dumps(images[tag]))
'''


def _ts(days_ago: float) -> str:
    t = datetime.now(timezone.utc) - timedelta(days=days_ago)
    # Upstream writes nanoseconds; the step has to cope with the fraction.
    return t.strftime("%Y-%m-%dT%H:%M:%S.123456789Z")


def _platform(cuda: str, days_ago: float | None) -> dict:
    cfg = {"rootfs": {"type": "layers"}, "config": {"Env": [f"CUDA_VERSION={cuda}"]}}
    if days_ago is not None:
        cfg["created"] = _ts(days_ago)
    return cfg


def _index(cuda: str, amd64: float | None, arm64: float | None) -> dict:
    return {"linux/amd64": _platform(cuda, amd64), "linux/arm64": _platform(cuda, arm64)}


def _run(tmp_path: Path, images: dict, max_age_days: int = 7) -> dict:
    script = step_script(WORKFLOW, "preflight", "Handle nightly build")
    bindir = tmp_path / "bin"
    bindir.mkdir(parents=True, exist_ok=True)
    (bindir / "docker").write_text(_DOCKER_STUB)
    (bindir / "docker").chmod(0o755)
    out = tmp_path / "github_output"
    out.write_text("")
    env = {
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "FAKE_IMAGES": json.dumps(images),
        "GITHUB_OUTPUT": str(out),
        "NIGHTLY_MAX_AGE_DAYS": str(max_age_days),
        "HOME": str(tmp_path),
    }
    proc = subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env,
                          capture_output=True, text=True, timeout=60)
    outputs = dict(l.split("=", 1) for l in out.read_text().splitlines() if "=" in l)
    matrix = json.loads(outputs["matrix"]) if "matrix" in outputs else None
    return {"code": proc.returncode, "log": proc.stdout + proc.stderr, "matrix": matrix}


def _tags(r: dict) -> list:
    return [m["tag"] for m in r["matrix"]]


def test_a_frozen_line_is_left_out_and_the_current_one_builds(tmp_path):
    """The case that blocked every nightly: cu129-nightly frozen 55 days."""
    r = _run(tmp_path, {"nightly": _index("13.2.1", 0.3, 0.3),
                        "cu129-nightly": _index("12.9.1", 55, 55)})
    assert r["code"] == 0, r["log"]
    assert r["matrix"] == [{"tag": "nightly", "cuda": "13.2"}]
    assert "::warning::cu129-nightly" in r["log"]


def test_current_lines_all_build(tmp_path):
    r = _run(tmp_path, {"nightly": _index("13.2.1", 0.3, 0.3),
                        "cu129-nightly": _index("12.9.1", 1, 1)})
    assert r["code"] == 0, r["log"]
    assert _tags(r) == ["nightly", "cu129-nightly"]
    assert "::warning::" not in r["log"]


def test_the_oldest_platform_decides(tmp_path):
    """A fresh amd64 does not carry a stale arm64 into the build."""
    r = _run(tmp_path, {"nightly": _index("13.2.1", 0.3, 0.3),
                        "cu129-nightly": _index("12.9.1", 0.3, 30)})
    assert r["code"] == 0, r["log"]
    assert _tags(r) == ["nightly"]


def test_a_platform_with_no_created_time_fails_the_run(tmp_path):
    """One platform's age unknown is an unreadable age, not a skipped platform.
    Filtering configs on `has("created")` let a fresh amd64 vouch for it."""
    r = _run(tmp_path, {"nightly": _index("13.2.1", 0.3, None),
                        "cu129-nightly": _index("12.9.1", 0.3, 0.3)})
    assert r["code"] != 0
    assert "::error::nightly: could not read" in r["log"]


def test_an_unparseable_created_time_fails_the_run(tmp_path):
    images = {"nightly": _index("13.2.1", 0.3, 0.3),
              "cu129-nightly": _index("12.9.1", 0.3, 0.3)}
    images["nightly"]["linux/arm64"]["created"] = "yesterday"
    r = _run(tmp_path, images)
    assert r["code"] != 0
    assert "::error::nightly: could not read" in r["log"]


def test_a_tag_that_does_not_resolve_fails_the_run(tmp_path):
    r = _run(tmp_path, {"nightly": _index("13.2.1", 0.3, 0.3)})
    assert r["code"] != 0
    assert "::error::cu129-nightly: could not read" in r["log"]


def test_every_line_stale_fails_the_run(tmp_path):
    r = _run(tmp_path, {"nightly": _index("13.2.1", 9, 9),
                        "cu129-nightly": _index("12.9.1", 55, 55)})
    assert r["code"] != 0
    assert "nothing current to build" in r["log"]
