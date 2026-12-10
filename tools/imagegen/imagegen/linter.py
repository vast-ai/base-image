"""Invariant checks. Scope = docs/invariants.md §1-2 (the verified gateable set).

Checks are instruction-aware (see dockerfile.py) so keywords in comments, across
continuations, or in the wrong position don't produce false passes. Each check is
a function (Image) -> Iterable[Finding]. ERROR gates; WARN is advisory.

Per-image exceptions (real, documented divergences) are SCOPED to a message
substring, not a whole check — so a *different* future break of the same code is
NOT silently suppressed (tested by test_no_stale_exceptions).
"""
from __future__ import annotations
import ast
import os
import datetime
import json
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from .discover import Image, discover
from .dockerfile import parse, stages, code_text, ini_sections, arg_defaults, resolve, parse_ref
from .dockerfile import _HEREDOC

_DOCKER_HUB = (None, "docker.io", "index.docker.io", "registry-1.docker.io")

ERROR = "ERROR"
WARN = "WARN"


@dataclass
class Finding:
    code: str
    severity: str
    image: str
    path: str
    msg: str


# Scoped, verified exceptions: (image, code) -> (reason, msg_substring_to_suppress).
EXCEPTIONS: dict[tuple[str, str], tuple[str, str]] = {
    ("aio-studio", "L004"): ("builds on custom robatvastai/aio-studio:base-* (invariants §2)",
                             "must derive from vastai/pytorch"),
    ("aio-studio", "L020"): ("uses per-app venvs, not a single /venv/main guard (invariants §2)",
                             "torch-drift guard"),
    # Provisional (2026-07-06): comfyui bakes one small default SD-1.5 checkpoint for the
    # out-of-box / QA first-run. Deviation from invariants §6 (no baked weights), tracked for
    # migration to runtime provisioning — not an endorsement of baking. See ADR 0011 discussion.
    ("comfyui", "L053"): ("bakes one small default SD-1.5 checkpoint for out-of-box/QA — "
                          "provisioning migration tracked (2026-07-06)",
                          "baked model weights"),
}

CANONICAL_UTILS = ["logging", "cleanup_generic", "environment", "exit_serverless", "exit_portal"]
REQUIRED_LABEL_KEYS = ["org.opencontainers.image.source", "org.opencontainers.image.description", "maintainer"]

# Authoritative rule catalog — the single source of truth. docs/lint-rules.md is
# GENERATED from this (see rules_markdown / `imagegen rules`), and a test fails if
# they drift, so the docs can never silently disagree with the enforced checks.
RULES: list[tuple[str, str, str]] = [
    ("L001", ERROR, "Exactly 3 LABEL key=value pairs, including the required keys"),
    ("L002", ERROR, "`env-hash > /.env_hash` is the final RUN (executed shell, not heredoc data)"),
    ("L003", ERROR, "A local `COPY ./ROOT /` is present"),
    ("L004", ERROR, "FROM matches the declared class — structural base identity (registry+repo), incl. external stage order"),
    ("L005", ERROR, "App base FROM is a CONCRETE pin — a dated tag or a digest, not `latest` and not untagged — so a rebuild can't jump to an untested base (pytorch-nested & derivative; ADR 0013). base-image/pytorch may float"),
    ("L010", ERROR, "Each [program:NAME]: PROC_NAME + command=/opt/supervisor-scripts/NAME.sh; file stem is a program"),
    ("L011", ERROR, "Sourced utils appear as an ordered subsequence of the canonical order"),
    ("L020", ERROR, "torch-drift guard: a pre==post comparison wired to an exit on the same statement"),
    ("L021", ERROR, "No `--torch-backend auto` except inside a real sed substitution"),
    ("L022", WARN, "Prefer `uv pip install` over bare `pip install`"),
    ("L030", WARN, "A build-<name>.yml workflow exists (not universal)"),
    ("L040", ERROR, "No unfilled generator skeleton markers (CHANGEME / CHANGEPORT / >>> FILL)"),
    ("L041", ERROR, "No hardcoded staging namespace in a new image's committed files — reference the DOCKERHUB_NAMESPACE_STAGING secret"),
    ("L050", ERROR, "A shipped template.yml declares a compute_cap floor in extra_filters (ADR 0005)"),
    ("L051", ERROR, "Supervisor launch scripts (ROOT/opt/supervisor-scripts/*.sh) are executable — the .conf execs them directly"),
    ("L052", ERROR, "A shipped templates/*/README.md launch link uses the <<LAUNCH_LINK>> placeholder, not a hardcoded cloud.vast.ai ref link (ADR 0011)"),
    ("L053", ERROR, "No baked model weights in a Dockerfile RUN — models arrive at runtime via provisioning / <APP>_MODEL (invariants §6)"),
    ("L054", ERROR, "A template's VRAM floor, IF set, uses a valid key (gpu_ram / gpu_total_ram, MB) with a numeric value — presence is optional (multi-model hosts omit it; qa supplies it)"),
    ("L055", ERROR, "External images set ENV TCLLIBPATH=/usr/lib/tcltk/default (they FROM upstream, not our base, so don't inherit it) — else the pty helper's unbuffer/Expect fails and the app launch dies at boot"),
    ("L056", ERROR, "An image that installs Unsloth Studio's llama.cpp (`unsloth studio setup`) MUST assert the CUDA backend both EXISTS (`test -f …libggml-cuda.so`) and RESOLVES (`ldd -r` on it, with the output actually CHECKED for `not found`/`undefined symbol`). Existence alone was sufficient while the binary was compiled in this image — a CPU-only fallback then produced no file at all, which is the defect ADR 0016 found: setup.sh gates -DGGML_CUDA=ON on a runtime GPU probe absent in `docker build`, so it silently shipped a CPU-only binary. Once the backend arrives as a PREBUILT bundle (ADR 0018), `test -f` is satisfied by `tar x` and proves nothing. llama.cpp is built GGML_BACKEND_DL=ON, so a libggml-cuda.so that fails to dlopen is skipped SILENTLY and every inference runs on CPU — the same defect, now expressible with the file present. `ldd -r` is what distinguishes a usable backend from a present one, and its output must be inspected: it exits 0 while printing `undefined symbol`, so running it and discarding the result is decoration. Both halves are required because they fail differently — a missing file means the install did not happen, an unresolved one means it happened against the wrong CUDA (ADR 0016, ADR 0018)"),
    ("L057", ERROR, "A gating QA template declares env.INSTANCE_TEST_REQUIRE_PASS naming the tests that must have PASSED — without it a self-skipping test (the GPU trio skips when nvidia-smi/libcuda is absent) reports the suite green and the gate certifies an image it never exercised (ADR 0019)"),
    ("L072", ERROR, "A gating QA template's env.INSTANCE_TEST_REQUIRE_PASS names at least one test from the image's OWN suite (ROOT/opt/instance-tools/tests/<name>.d/), not only the GPU trio it inherits from base. L057 gets the declaration written; this closes the level above it. The trio is the same three names on every image, so a template that stops there has a gate certifying that the RENTED BOX has a working GPU while asserting nothing about the app the image exists to ship. Measured on vLLM, which prompted ADR 0031: `vllm.d/10-vllm-serving.sh` opens `[[ -n \"${VLLM_MODEL:-}\" ]] || test_skip`, so dropping one env var from the template deletes every vLLM assertion at once and the image promotes green — and build-vllm.yml passed no `require_tests`, so neither of the two enforcement layers would have caught it. ADR 0005 named that exact file as the canonical skip-as-pass hole in June 2026; base and pytorch closed it and vLLM did not, for fourteen months. Scoped to images that actually ship an own suite — an image whose only tests are base's inherits base's coverage and owes nothing extra (ADR 0031)"),
    ("L073", ERROR, "A QA template booted by a gate that sets SERVERLESS=true MAPS the serverless worker port (WORKER_PORT, default 3000), and does not rely on the image's EXPOSE to do it. HISTORY CORRECTED 2026-09-22: this rule's original text said the platform injects VAST_TCP_PORT_<n> ONLY for ports a template maps. That is FALSE -- an EXPOSEd port is mapped too. The measurement behind the original claim is real but predates the mechanism it was used to deny: the KeyError was recorded at 12:30 on 2026-08-24 (0b31803) and `EXPOSE 3000` first entered the engine images at 18:29 the same day (2fea0c9), so at the moment of that KeyError there was nothing exposed to map. What the SDK does is unchanged and is why the port must come from somewhere: `worker_port = os.environ[f\"VAST_TCP_PORT_{os.environ['WORKER_PORT']}\"]` is an unguarded lookup, so a missing mapping is a KeyError in Metrics() during Backend construction, before the worker binds a port or runs a benchmark. The rule stands on a narrower and truer footing: the template must not depend on the IMAGE continuing to EXPOSE the port, since an image can drop an EXPOSE without any template noticing, and an explicit entry is visible to whoever reads the template. Harmless on the standard cells: nothing binds 3000 there, and base/28 scans LISTENERS rather than mappings, so an unused mapping is not an exposure. Vast's port declarations exist so many instances can share one address, not as a security boundary"),
    ("L074", ERROR, "No template maps a port an exposure-allowlist fragment declares `internal`. The `internal` class means a service may bind a public interface INSIDE the container but must never appear in the published port map — the declaration permits the bind, never the publication. It exists for a service with no auth of its own that cannot be moved to loopback, and Ray is the case that produced it: `ray start` refuses to bind loopback (services.resolve_ip_for_localhost converts 127.0.0.1 to a routable address on purpose, measured live as `Local node IP: 172.17.0.2`), so its GCS, raylet, dashboard agent and workers are declared as a pinned range instead. An allowlist entry passes a port REGARDLESS of what is listening on it, so declaring that range without this rule silently permits a template to publish an unauthenticated cluster control plane to the internet — and the scan would print `ok`. base/28 catches it at runtime; this catches it before the image ships, which is the difference between a red cell and a red diff (ADR 0028)"),
    ("L075", ERROR, "base/13-provisioner-selftest.sh pins a PATH for its `env -i` run, and that PATH includes the IMAGE-OWNED tool directories (/opt/instance-tools/bin and /opt/sys-venv/shim), not only the system ones. The provisioner shells out to `supervisorctl` by bare name to register a service, and supervisor is installed into /opt/sys-venv by tools/convert-non-vast-image.sh — so with only system directories on PATH the call resolves purely by accident of what the UPSTREAM base image happens to ship. Measured on the first SGLang QA cell ever run: `Service registration failed: [Errno 2] No such file or directory: 'supervisorctl'`, deterministically on both cells and on the retry, while vLLM passed the identical test because its base also puts supervisorctl in /usr/local/bin. A self-test whose verdict depends on the base image is testing the base image. Pinning stays: the point of the pin is to refuse a TEMPLATE-set PATH, and these are baked root-owned paths no template can influence"),
    ("L058", ERROR, "A QA template that declares recommended_disk_space also declares a disk_space floor in extra_filters at least that large — recommended_disk_space is only the REQUEST for overlayfs space (the image is stored separately and not charged to the instance), so without a matching search floor the client rents a box that cannot satisfy the request and only learns after launch, burning a bounded launch attempt (ADR 0019)"),
    ("L059", ERROR, "Every test named in a gating QA template's INSTANCE_TEST_REQUIRE_PASS contains at least one real test_fail/fail_later CALL (a mention in a comment does not count) — L057 makes the template name the tests that must pass, and this closes the next hole down: a named test with no failure path reports `passed` on every box, so requiring it asserts nothing beyond the script reaching its test_pass, and the gate reads as coverage while certifying nothing (ADR 0019)"),
    ("L065", ERROR, "Every shipped instance test (ROOT/opt/instance-tools/tests/**/*.sh, and the same path under derivatives/external overlays) is executable — runner.sh discovers tests with `find … -executable`, so a 0644 test is not skipped, not reported missing, and emits no line at all: it silently does not exist. base/11-instance-metadata.sh and base/12-provisioning.sh shipped 0644 from their first commit and had therefore never run once, which also meant lib.sh's instance_field() always returned empty and nothing ever waited for provisioning to finish. Same failure and same fix as L051 for supervisor scripts"),
    ("L060", ERROR, "No credential-shaped secret committed in docs/adr/** — this repo is public; sensitive specifics live in the internal tracker, not the ADR (ADR 0012)"),
    ("L061", ERROR, "No internal tracker ticket id (CON-/HOST-/CLN-…) in any public-repo file — it leaks the internal tracker and dangles for external readers; the internal issue links to the ADR/commit, not the reverse (ADR 0012)"),
    ("L062", ERROR, "A shipped test that defers a failure MUST report it before every exit that does not fail — `fail_later` (and `http_check`, which calls it internally) only RECORDS a failure; `report_failures` is what turns the record into a failing test. Reaching test_pass or test_skip with one pending prints `FAIL: ...` and then exits 0 (or 77), silently discarding it — the exact skip-as-pass shape the QA gate exists to close. Presence is not enough and neither is textual order: a `report_failures` that runs only inside a conditional does not clear a failure recorded outside it (found while adding the CUDA-libpath check to base/60-gpu-cuda, twice: once for the missing report, once for an early exit that discarded it)"),
    ("L063", ERROR, "No shipped script parses nvidia-smi's human-readable table for the driver's CUDA version — use /opt/instance-tools/bin/cuda-driver-version, which asks the driver via cuDriverGetVersion. Driver branch 610 renamed that field from `CUDA Version:` to `CUDA UMD Version:`, so every scrape returned empty on every 610 host at once; in 05-configure-cuda.sh the empty value aborted AFTER the CUDA ld.so.conf entries had already been deleted, leaving instances with no system CUDA library path (invisible, because torch uses its own bundled libs)"),
    ("L064", ERROR, "No shipped script open-codes the native-libcuda bypass (an `LD_LIBRARY_PATH=<dir>` wrapper around cuda-driver-version, or its own search for libcuda.so.1 to feed one) — call `/opt/instance-tools/bin/cuda-driver-version --native`, which dlopens an absolute path and then confirms from /proc/self/maps which file was actually mapped. LD_LIBRARY_PATH is a search HINT, not a pin: name a directory with no loadable libcuda.so.1 and the loader carries on to the ld.so cache, i.e. to a previous boot's forward-compat library — a probe that fails OPEN to precisely the wrong answer. The same six lines lived in both 05-configure-cuda.sh and base/60-gpu-cuda, so the test agreed with the boot script instead of checking it"),
    ("L068", ERROR, "No shipped script interpolates a `VAST_TCP_PORT_*` / `VAST_UDP_PORT_*` variable into the PORT position of a listen address without a guard. The platform injects these only for ports the instance actually publishes -- a template mapping OR an image `EXPOSE` (history corrected 2026-09-22 with L073; the earlier wording here said `only when the template maps that port`, which is false and is the same misstatement L073 carried) -- and an unset one does not fail loudly — it yields a syntactically valid address with an empty port, which the server resolves to its OWN default. Measured: `syncthing.sh` built `tcp://0.0.0.0:${VAST_TCP_PORT_72299}` with the var unset, persisted `<listenAddress>tcp://0.0.0.0:</listenAddress>` into config.xml on overlayfs, and syncthing bound `[::]:22000` — a port nothing publishes, so direct sync (the entire point of syncthing) silently never worked, and the exposure allowlist keyed `env:VAST_TCP_PORT_72299` could never match the port actually bound. Scoped to the interpolation site, not the variable: reading the var to build a display URL or an `if` test is fine. The blessed idiom is already in the tree — coturn's `-p \"${VAST_UDP_PORT_70000:-3478}\"` (ADR 0028)"),
    ("L071", ERROR, "In a shipped instance test, every `supervisorctl restart <program>` is followed by a readiness wait, and `wait_for_caddy` is never called bare. Two halves of one defect, both measured on a live QA host. (a) `supervisorctl restart` returns when the WRAPPER clears its `startsecs`, not when the service is usable — measured: restart returned after 5145ms with the port still answering 000, because supervisord times the process, not readiness. An unguarded restart in `26-caddy-auth`'s skip path also leaked a rebinding caddy into `27-caddy-tls`, which runs next. (b) `wait_for_caddy` defaults to port 2019, Caddy's DEFAULT admin endpoint (caddy_config_manager.py emits no `admin` directive, so it is always enabled), while the tests probe :1111 and :6006. It returned success on 2019 with the site ports unbound and the checks recorded `expected 401, got 000` — twice on one machine, on an image the same run proved healthy 12 seconds later, and under ADR 0029 that redraws a cell whose derivative phase can cost tens of minutes. The silent variant is worse: `find_caddy_ports` keys on `ss -tln`, so a caddy that has not finished binding yields NO ports and `26-caddy-auth` takes its `test_skip` exit — a green run asserting nothing about auth. Use `wait_for_caddy_ports` (every port the Caddyfile declares) or pass an explicit port as `27-caddy-tls` already does. A restart on the way OUT of a test is exempt: it has no next probe, and the cross-FILE hazard it used to carry is closed at the other end — 26-caddy-auth and 27-caddy-tls each wait for the ports before enumerating them, so every file guards its own entry instead of trusting its predecessor's exit. Requiring a wait there produced one that provably could not fail, which reads as protection and is worse than none. Scope honestly: this gates that a wait EXISTS and that it names a port, not that the port is the right one (ADR 0029)"),
    ("L070", ERROR, "The readiness budgets in ROOT/opt/instance-tools/tests/lib.sh are env-overridable AND their defaults do not fall below the cost that was actually measured. docs/invariants.md called these \"fixed but NOT gated\" on the grounds that a linter cannot decide whether a number is large enough — true, and a dodge: it cannot decide SUFFICIENCY, but it can decide whether someone has quietly put a budget back below the measured floor. Proven: reverting `HTTP_CHECK_MAX_TIME` to 5 and the portal budget to 30 — the two exact values that failed cells on 2026-08-18 — passed every test in this repo. Floors, each from a measurement recorded in docs/invariants.md: HTTP_CHECK_MAX_TIME 20 (a cost-14 bcrypt verification of one wrong credential measures 4666ms at --cpus=0.12, and Caddy caches only successes), PORTAL_READY_TIMEOUT 120 (the portal cannot bind until caddy_config_manager.py has hashed once per proxied app; observed not serving at 30s and serving 53s later), CADDY_READY_TIMEOUT 120 (a caddy restart measured 43s on a contended host, against a 30s ceiling that only WARNed), SUPERVISOR_READY_TIMEOUT 60 (socket usable at 383ms idle, seconds under contention). Also gated: `http_check` must READ the variable rather than re-hardcode a literal, since a lever nothing uses is not a lever. The budgets stay overridable because the suite ships INSIDE the image — baked, a wrong number can only be corrected by rebuilding and re-promoting every image; behind a variable it is a template edit (ADR 0029)"),
    ("L069", ERROR, "No shipped instance test asserts that a supervisord-managed process is UP by process presence (`pgrep`/`pidof`) unless the supervisord RPC socket has already been reached earlier in the same file. Presence is satisfied the instant supervisord forks; the socket is what every downstream service assertion actually needs, and the gap between the two is real and load-dependent. Measured in the shipped image on an idle 16-core host: `pgrep -f supervisord` succeeded at 1.7ms, `supervisorctl status` only became usable at 383ms. base/10-supervisor.sh sat in exactly that window — `pgrep` gate on one line, socket call on the next — and on a contended QA host it failed `supervisorctl cannot communicate with supervisord (exit 4)` 0.09s into the suite, taking 20-portal and 26-caddy-auth down as collateral and blocking the whole promote batch; the same suite proved the image healthy 53s later. Presence may still be used for IDENTITY (which pid is caddy, so its listeners can be attributed) — it must not be the readiness gate. Exempt: negated assertions (`! pidof caddy` in serverless mode), because absence cannot be waited for and presence is the right instrument for it; and `if pgrep`/`if pidof` branch predicates, which are not assertions. Reach readiness through `wait_for_supervisor`, `assert_service_running` or `service_running`, which go through the socket with a bounded wait (ADR 0029)"),
    ("L067", ERROR, "No test in `tests/base/` asserts a serverless BACKEND — a running `pyworker` or a listener on :3000. The base image ships `pyworker.sh`, but it only bootstraps a worker; what binds :3000 is the inference engine, which base does not have. So `base/86-serverless-pyworker` could not hold on a bare base image and its failure was structural, not a defect — proven live on a 610 host: `pyworker: RUNNING` then `port 3000 not listening after 60s`. It also meant `base-qa` could never set SERVERLESS=true, so 85 and 86 had never executed once. 85 stays in base (services stopped, ports closed IS a base property); 86 belongs in the engine images' `.d/` suites, where the backend exists. Their `is_serverless` guard keeps it dormant until a template turns serverless on"),
    ("L076", ERROR, "An image that ships a `llama.d/` instance-test suite MUST carry a test asserting the CUDA backend is ACTUALLY SERVING — and its gating QA template must name that test in INSTANCE_TEST_REQUIRE_PASS. llama.cpp is built `ggml_backend_dl: ON`, so a `libggml-cuda.so` that fails to dlopen does not crash: llama-server starts, /health returns 200, /v1/models is populated, and every completion is served from CPU. The dlopen can fail for reasons no other check sees — a libcublas minor the bundle was not built against, a driver too old for the bundle\'s CUDA major, or no cubin AND no JITable PTX for the host\'s compute capability. Measured against the shipped suite: 10-llama-serving asserts the service runs, /health, a non-empty /v1/models, and that at least one of three prompts returns completion_tokens > 0; 12-llama-contract asserts token arithmetic, a grammar, a named tool, a status class and a bind address; the serverless cell asserts a benchmark score was written. A 0.5B q8_0 GGUF on CPU satisfies EVERY one of those in seconds, so a fully CPU-only image passes the whole gate on every cell — the gate certifies a GPU image that is not using the GPU. This is ADR 0016\'s defect at runtime instead of build time, and L056 does not reach it: L056 triggers only on `unsloth studio setup`, so the prebuilt-bundle path is exempt by construction. A `test -f …libggml-cuda.so` does not satisfy this rule either — the file existing is not the backend loading (ADR 0016, ADR 0031)"),
    ("L077", ERROR, "A shipped script that declares itself temporary with an `EXPIRES: YYYY-MM-DD` line must still be in date. WARN while it holds, ERROR once the date passes — so a bridge cannot quietly become load-bearing. `EXPIRES:` followed by anything that is not a parseable date is an ERROR immediately, because `EXPIRES: TBD` is how an expiry becomes decorative. The date is only defensible when expiry degrades to the PREVIOUS behaviour rather than to a broken one, which is the property the declaring file must state: ADR 0034's serverless detection expires to templates setting SERVERLESS by hand, which 9 of 10 published autoscaler templates already do. Note what this rule does NOT do — it cannot tell whether the mechanism is still needed, only that nobody has looked. That is the point: it converts silence into a decision (ADR 0034)"),
    ("L078", ERROR, "An image that bakes a serverless `BACKEND` served by pyworker's OpenAI-compatible core (vllm/sglang/llama/openai) must pin its engine to 127.0.0.1:18000, and must pin it somewhere a template cannot silently erase. That address is not negotiable and cannot be overridden: `MODEL_SERVER_URL = \"http://127.0.0.1\"` and `MODEL_SERVER_PORT = 18000` are module CONSTANTS in vastai/pyworker `workers/openai/core.py` — unlike every other value the same file reads (MODEL_LOG, MODEL_HEALTH_ENDPOINT, MODEL_LOAD_LOG_MSG, and the model name across four spellings), all of which ARE `os.environ` reads. Two arms, because the two sides get it wrong differently. (a) The image must not hide the pin inside a `${VAR:-...}` default. `llama.sh` shipped `pty llama-server -hf \"$LLAMA_MODEL\" ${LLAMA_ARGS:---port 18000}`, and that default applies only when LLAMA_ARGS is entirely UNSET — a template setting it for any unrelated reason (`-ngl 99`, `--ctx-size 8192`) erased the port and llama-server fell back to its own default of 8080 (llama.cpp `common.h`: `int32_t port = 8080`), breaking both the worker proxy and the portal API entry PORTAL_CONFIG fronts at 18000. Nothing could catch it: `10-llama-serving.sh` carried a COMMENT describing the quirk and no assertion, and the QA template happens to pass the port, so every cell stayed green — a defect documented into permanence instead of gated. (b) vLLM and SGLang supply no image-side default at all; `vllm.sh`/`sglang.sh` interpolate `${VLLM_ARGS:-}`/`${SGLANG_ARGS:-}` bare, so for them the address exists ONLY in the template, and a template that omits it leaves vLLM on its own default of `0.0.0.0:8000` — not merely unreachable by the worker but PUBLICLY bound, the shape the loopback-behind-Caddy rule exists to prevent. So a gating QA template for such an image must pin both `--host 127.0.0.1` and `--port 18000` in an engine-args variable. Scope honestly: this reaches the templates in THIS repo, which is what a production template is copied from — it cannot see published templates that live outside it, and it checks that the pin is PRESENT, not that the engine honoured it (llama.d/10 and the serverless cell do that live). Out of scope by construction: backends whose worker hardcodes a different address (comfyui-json/ace/wan at 18288, tgi at 5001). comfyui carries the same erasable SHAPE in `${COMFYUI_ARGS:-...}` without the same contract — its worker port 18288 is pinned unconditionally in `api-wrapper.sh`, and every template plus the README states the port as part of a whole-string replacement"),
    ("L079", ERROR, "A QA gate that turns serverless ON must pin REPORT_ADDR to an address that CANNOT resolve. The serverless worker POSTs its status to `${REPORT_ADDR}/worker_status/` and both layers default that variable to the real production autoscaler — `start_server.sh`: `REPORT_ADDR=\"${REPORT_ADDR:-https://run.vast.ai}\"`, and the SDK's `backend.py`: `os.environ.get(\"REPORT_ADDR\", \"https://run.vast.ai\")`. So a cell that sets nothing does not go nowhere; it goes to production. Measured 2026-08-27: every declared serverless cell on sglang and llama-cpp had been announcing itself to `https://run.vast.ai/worker_status/` with an unset MASTER_TOKEN and a real CONTAINER_ID, from disposable QA instances, on every run since those cells existed — phantom workers reporting to the live autoscaler, which nobody chose and nobody would have looked for. The cause is a GOOD rule applied to the wrong variable: those cells deliberately pass nothing beyond `SERVERLESS=true` so that BACKEND, MODEL_NAME and MODEL_LOG are read from the image's own bakes rather than overridden by the gate — correct for product configuration, and wrong for the address of a live external service, where 'inherit the default' means 'inherit production'. This is an ALLOWLIST on the value, not a blocklist of known production hosts: the host must be under the RFC 2606 reserved `.invalid` TLD or a loopback literal, because blocklisting `run.vast.ai` would pass every other real endpoint someone might reach for next — the same enumerate-the-failures shape that let a cancelled run announce a promotion. Scoped to gates that actually enable serverless, declared or inferred, read from the caller's extra_env: a cell that never turns the worker on cannot post anything and is not asked to declare an address"),
    ("L080", ERROR, "No shipped template declares UNSECURED. It is a QA-only lever and it belongs in a gate's `extra_env`, never in a template.yml. `UNSECURED=true` makes the serverless worker skip TWO things: the pubkey gate that blocks marking the model loaded, and `__check_signature`, which then returns True for every inbound request without verifying it — so on a live worker it turns off request-signature verification entirely. The QA cells set it deliberately, and only because they also set an unresolvable sentinel REPORT_ADDR (L079): `GET ${REPORT_ADDR}/pubkey/` cannot succeed against `.invalid`, so the gate is guaranteed to fail for a reason QA created, and skipping it masks nothing that any configuration of ours could have made pass. Measured on a live debug instance: benchmark score 995.55 written, then `Cannot mark model as loaded: pubkey fetch failed`. That reasoning holds ONLY where the sentinel holds. A template has no sentinel, reaches the real autoscaler, and is — by L079's own argument — what a production template gets copied from, so the flag would travel from a QA artefact into a customer-facing one and silently disable authentication on a real endpoint. The extra_env/template split is the whole control: scaffolding stays in the workflow where a copy cannot pick it up"),
    ("L082", ERROR, "No shipped instance test decides a BIND ADDRESS by matching an `ss` line as a whole. `ss -tln` prints `State Recv-Q Send-Q Local:Port Peer:Port`, and for a LISTENING socket the peer column is always `0.0.0.0:*` (or `[::]:*`). So `ss -tln | grep -q '0.0.0.0:'` matches every listener ever printed, whatever it actually bound to — the address being tested is in field 4 and the match lands on field 5. Measured live on a QA host: `LISTEN 0 2048 127.0.0.1:18888 0.0.0.0:*` — a correct loopback bind — reported as `bound to a PUBLIC interface` and failed the cell, then burned two redraws reproducing an image-independent test bug on fresh hardware. The same mistake sits in `base/65-conditional-services` pointing the other way: it expects 0.0.0.0 there, so the always-true match returns the desired answer by accident and its WARN branch can never fire — a check that cannot fail, which is the shape this suite exists to eliminate. Extract the local address (`awk '{print $4}'`, or `ss -tlnH` and read field 4) and match THAT, anchored at the start so `0.0.0.0` cannot match inside a port or a v6 form. Scoped to address matching: reading an `ss` line to find a PORT (`grep -q \":${port} \"`) or a pid is unaffected, because neither is ambiguous across columns"),
    ("L083", ERROR, "`fail_later` is called with exactly two arguments. lib.sh's signature is `fail_later LABEL MSG`: a third argument is silently DROPPED, the operator's message truncates mid-sentence, and — because callers reach for a third arg by splitting prose across line continuations — the whole first fragment becomes the FAILURES label, so `report_failures` emits a sentence where a greppable label belongs. Found twice in base/67-service-functionality, where a syncthing failure reported `syncthing config.xml has a listen address with an EMPTY port` as its LABEL and lost the two clauses that said what to do about it. Exact and false-positive-free: the rule counts top-level quoted arguments on the call"),
    ("L084", ERROR, "A `curl -w '%{http_code}'` capture is not followed by `|| echo <status>`. curl WRITES the -w template and THEN exits non-zero on a connection failure, so `code=$(curl -w '%{http_code}' … || echo 000)` yields `000000` — matching neither the 000 arm the author wrote nor any success arm, so a dead socket is reported as whatever the final `*)` says (in unsloth.d/10: \"the app is not serving\"). curl already emits `000` itself; the fallback is not merely redundant, it corrupts the value. NOT extended to every literal `--max-time` in a test: that was tried and rejected on evidence. L070's 20s floor is measured on a cost-14 bcrypt verification behind Caddy's auth, and applying it repo-wide fired on 15 plain loopback /health probes where no such cost exists. The floor belongs to the authenticated path, and `http_check` — which is L070-gated — is how a test reaches it"),
    ("L085", ERROR, "A shipped test's `# TEST_TIMEOUT=N` header exceeds every readiness-timeout DEFAULT declared in the same file. runner.sh execs each test under `timeout ${TEST_TIMEOUT}`, so a wait budgeted longer than the file's own header can never complete: it is killed mid-wait and reported as `FAILED (timeout after Ns)` naming no check at all — the least actionable failure the harness can produce. Measured on llama.d/11-llama-offload, which declared TEST_TIMEOUT=1800 and then waited up to 3600s for readiness. The check reads the same header runner.sh parses, so the two cannot disagree about what the budget is"),
    ("L086", ERROR, "`service_running` is not the guard of a compound that also waits for a port — use `assert_service_serving NAME PORT`. `service_running` reports a supervisord STATE, and `if service_running x && wait_for_port p; then … else skip; fi` collapses three different worlds into one silent pass: not configured, RUNNING but never bound, and supervisord has never heard of it. A jupyter that hangs without exiting — a blocked server extension, a stuck workspace mount — is RUNNING, binds nothing, and the suite reported ALL TESTS PASSED. `autorestart=unexpected` catches CRASHES, so the hang is precisely the state nothing else covers. Whether a service is EXPECTED must be decided positively (a supervisor conf, a portal entry), never inferred from the status word, because every failure also produces a non-RUNNING word"),
    ("L087", ERROR, "A CUDA label for an UPSTREAM image is read from the artifact, never inferred from that image's tag name (ADR 0035). We do not control the vocabulary and upstream can re-point a name without renaming it: `vllm/vllm-omni`'s bare tag moved from CUDA 12.9 to 13.0 at v0.20.0 with no rename and no -cu130 to signal it, so five published tags said `-cuda-12.9` and contained 13.0.2; `lmsysorg/sglang:dev` did the same, mislabelling every nightly. The failure is not always a wrong label — the sglang RELEASE rule read `bare tag is 13.0 only when no -cu130 exists`, so for the pre-v0.5.11 shape (bare plus -cu130, no -cu129) the genuine 12.9 image matched no branch and was DROPPED, quieter still. Read `CUDA_VERSION` out of the image config (`docker buildx imagetools inspect`) and fail rather than guess when it is absent or ambiguous. Scoped to workflows that resolve someone else's image by tag (they consume `check-dockerhub-release`); a matrix like build-comfyui's `{cuda: \"12.9\", py: \"py312\"}` selects OUR pytorch base and is a build input we control, not a claim about a foreign artifact. Checked PER STEP, not per file: build-vllm-omni.yml had its release path converted and its nightly path left hardcoded in the same file, which a file-level check would have called clean"),
    ("L088", ERROR, "A test script that reaches for a sibling helper must SHIP it. `12-<engine>-contract.sh` resolves its assertions from `$(dirname \"$0\")/contract_check.py`, and `base/28` does the same for `exposure_scan.py` — a suite copied file-by-file rather than directory-by-directory arrives without them. Measured 2026-09-02: the vllm-omni gate was assembled by copying the two `.sh` files out of `vllm.d` and shipped without the 811-line `contract_check.py` beside them. The test failed correctly and loudly (`contract_check.py missing beside this test — the assertions cannot run`), but only after a full image build and a rented GPU had been spent to discover something that is visible in the repo. This is a STATIC fact — the reference and the file are both in the tree — so it belongs in the fast gate, not the correctness gate (ADR 0001). Scoped to `$(dirname \"$0\")/NAME` where NAME is a filename rather than a path segment, so the ubiquitous `$(dirname \"$0\")/../lib.sh` is not swept in"),
    ("L104", ERROR, "`update-portal` works the same whichever source it downloads from: the temp download path (`TEMP_DIR=`, `DOWNLOAD_FILE=`) and the argument parse are set up at top level, not inside the branch that resolves a GitHub release, and the script refuses to finish with an empty installed `portal-aio/VERSION`. With `PORTAL_DOWNLOAD_URL` set, all three lived only in the other branch: curl wrote the archive to `/` and the script overwrote VERSION with an empty string, and an empty VERSION makes every later first boot report \"No portal VERSION file found\" and skip portal updates for the life of the instance. Found while verifying portal v3.1.7 through that override"),
    ("L107", ERROR, "Provisioning code splits a multi-entry env var with the provisioner's splitter (`provisioner/envlist.py`: a value with `;` splits on `;` only, as before; otherwise on `,`, where a comma inside `[...]` or before a version operator does not split). Checked: no `;` split (`.split(\";\")`, `.rsplit`, `split(sep=\";\")`, `re.split` on `;`) in the provisioner or a provisioner extension outside an extension's `def split_entries` fallback within `except ImportError:`, and no `IFS=';'` in a provisioning script (any depth under `provisioning_scripts/`, and `provisioning/`) outside its `split_env_entries` function (where a value containing `;` keeps its original split). A `;` split written another way is not caught. Vast drops any template variable whose value contains `;`, so a `;`-only parser makes every multi-entry value set in a template disappear before the instance starts. Exempt: `downloaders/wget.py`, which splits an HTTP Content-Disposition header (ADR 0053)"),
    ("L108", ERROR, "A workflow job whose matrix is an optional generated list -- `fromJson(needs.<job>.outputs.<name>)` where the name contains `mini` or `multi` -- has a job-level `if:` that reads `needs.<job>.outputs`, so an empty list skips the job. GitHub cannot create a job from an empty matrix: it fails the whole run without listing the job. A FILTER legitimately leaves these lists empty (`FILTER=cuda-12.9-24` builds no mini image), so build-base-image reported failure on builds whose every image pushed, and a red run stopped meaning anything. The main build and merge lists are out of scope: an empty one means FILTER matched nothing, and failing the run is the right result"),
    ("L109", ERROR, "The first step of every workflow job that has steps is `Refresh runner CA trust store`, with exactly the text of `linter.CA_REFRESH_STEP_RUN`: upgrade ca-certificates (allowed to fail, so a mirror outage does not stop CI), print its version, then fail if a distrusted root is still linked in /etc/ssl/certs. A hosted runner image is built days before it serves jobs, so an Ubuntu CA distrust reaches it late: in 2026-10 the eMudhra distrust shipped on 20 Oct while runner image 20261018 kept serving jobs, and every job logged in to Docker Hub, pulled bases and called the Vast API through a store that still trusted the compromised roots. The step must come FIRST because checkout is itself a TLS fetch, which is also why it is inline text rather than a local composite action (those need a checkout). One canonical text, so adding a root is one edit re-applied everywhere, never a drifted copy. Reusable-workflow calls have no steps and are skipped; the called workflow's own jobs are checked (ADR 0056)"),
    ("L110", ERROR, "The roots the image must not trust have ONE source, `ROOT/opt/instance-tools/lib/distrusted-roots.txt` (name and SHA-256), and so does the Node trust floor, `lib/node-trust-floor.txt`. The base Dockerfile, `Dockerfile.runtime` (the mini images) and `convert-non-vast-image.sh` all run `lib/assert-distrust.sh`, which reads the list; the base Node check reads the floor file; and the CI runner step (`linter.CA_REFRESH_STEP_RUN`, L109), which runs before checkout and so carries a copy, must name exactly the listed roots. The pip trust floor (version, wheel URL and SHA-256) likewise lives only in `lib/pip-trust-floor.env`, which `lib/refresh-ca-data.sh` sources; it may not define its own `PIP_FLOOR`. In 2026-10 the base checked one root while convert and the runner checked two: a list kept in three places had already drifted (ADR 0058)"),
    ("L111", ERROR, "Our own services, and only they, source `lib/trust-env.sh` (the portal, tunnel manager, provisioner, update-portal and every external model-ui launcher), with the guarded line `[[ -r ... ]] && . ...`. It must never be sourced from `supervisor-scripts/utils/environment.sh`, which every supervisor script sources, user apps included: set there it would override users' certifi, conda's OpenSSL and private-CA setups, which ADR 0058 rejects. A service that does not source it keeps trusting the certifi it was built with until the next rebuild"),
    ("L113", ERROR, "A default base reference in an external or derivative Dockerfile (`ARG <NAME>=vastai/base-image:<tag>`) is a DATED tag. The base promote writes dated tags and moves `-auto` ones; it never touches an undated tag like `stock-ubuntu24.04-py312`, so a default pointing at one builds from whatever that tag last held. In 2026-10 all five externals defaulted to it, no workflow overrode it, and its last write was January: every external shipped January's Caddy fork and base tooling through the CA-distrust remediation (ADR 0058)"),
    ("L114", ERROR, "An image built on a base that ships `lib/refresh-ca-data.sh` runs it after its last install step and before `env-hash` (the Dockerfiles in `linter.REFRESH_CA_DATA_DOCKERFILES`, widened as each derivative moves to such a base). The base refreshes its own CA data, but every later install can bring a stale copy back: in 2026-10 the pytorch multi images created supplementary venvs after the base's refresh, each bundling an ensurepip pip 25.0.1 whose vendored certifi trusted the compromised eMudhra chains, which blocked the pytorch promotion (ADR 0058)"),
    ("L115", ERROR, "A derivative or external image that overlays one of the CA-trust files (`lib/refresh-ca-data.sh`, `lib/pip-trust-floor.env` under its own `ROOT/opt/instance-tools/`) carries a byte-identical copy of the base's. Derivatives take these files from their dated base, so an image pinned to a base older than a CA-trust fix overlays the current copies as a one-off until the base is rebuilt; but its `COPY ./ROOT /` then shadows the base, and a copy left behind when the base changes again keeps the old floor and the old refresh -- the drift L110 exists to stop, invisible to L110 because L110 reads only the base's paths. Identical, or removed (ADR 0058)"),
    ("L135", ERROR, "A nightly step that builds more than one upstream line (a `for` loop over several tags, one of them a nightly tag) reads each line's age from the image config (`created`) and leaves a stale line out. Upstream stops publishing a nightly line without deleting its tag, so the tag keeps resolving to the last image it got: `vllm/vllm-openai:cu129-nightly` froze on 2026-10-14 and `cu134-nightly` on 2026-11-11, while `nightly` and `cu135-nightly` moved on. `build-vllm.yml` built every listed line, the frozen cu129 image crashed on boot (`libnvrtc.so.13` missing), its QA cell blocked, and a blocked cell skips the manifest merge for EVERY cell, so no nightly published for weeks with nothing in this tree changed. Read the age from the same config the CUDA label comes from (ADR 0035), leave a line older than the threshold out with a warning, and fail when the age cannot be read or no line is left (ADR 0072). Checked PER STEP, as L087 is. A nightly step with a single upstream tag (vllm-omni, sglang) is out of scope: it has no other line to fall back to"),
    ("L138", ERROR, "An image that runs Ollama binds it to loopback by structure, and the host part of `OLLAMA_HOST` is not configurable (ADR 0073). Four obligations, none of which reads what a shell assignment evaluates to. (1) The Dockerfile's final stage sets `ENV OLLAMA_HOST` exactly once, to the literal `127.0.0.1:<port>`, and the name appears in no other Dockerfile instruction. (2) The image ships `/opt/instance-tools/lib/ollama-loopback.sh`, identical to the text the linter holds with that port as its default; it keeps only the port and exports `127.0.0.1:<port>`, and fails closed. (3) Every command in the overlay that starts the server is exactly the line `ollama serve ${OLLAMA_ARGS:-} 2>&1 &`, and the statement before it is exactly the line `. /opt/instance-tools/lib/ollama-loopback.sh || exit 1`, so nothing runs between them. Lines are read as the shell reads them, with a backslash joining a line to the next, and a start written as an argument list or spread over several lines counts as a start. (4) As a tripwire for accidental edits, `OLLAMA_HOST` appears in no other code line of the overlay. The rule applies to any image whose overlay starts Ollama (`serve` or its alias `start`, in a text file of any suffix), whose Dockerfile takes Ollama from upstream, or that ships the normaliser. It guards against honest regression in what the image ships; shell written to hide the name is a review matter. Upstream `ollama/ollama` bakes `OLLAMA_HOST=0.0.0.0:11434` and `EXPOSE 11434`, and the API has no authentication; it is reached through Caddy only."),
    ("L136", ERROR, "No code in the repo lists instances through Vast's retired v0 collection endpoint, `GET /api/v0/instances/`. Since 2026-12-07 it answers HTTP 410 `deprecated_endpoint`; the QA reaper died on it every sweep, and test_template.py's startup poll swallowed it as a transient blip on every tick, so every QA attempt idled to the poll timeout and was retried on another rented GPU. List through `/api/v1/instances/` and follow `next_token` (sent back as `after_token`) to the last page: the server returns at most 25 rows a page, and a client that reads one page silently misses the rest. Fires on the full path with no instance id after it and on a relative `/instances/` path in a file whose base URL is v0. The per-instance paths (`/api/v0/instances/{id}/` and below) are live and out of scope. Scans `.py`, `.sh`, `.yml`/`.yaml` and Dockerfiles outside docs, skipping `#` comment lines (prose about the retirement calls nothing); the linter and its own tests carry the pattern as fixtures and are skipped"),
    ("L132", ERROR, "Every `pip install`/`uv pip install` of Ray (`ray` or `ray[...]`, any case) in an image's Dockerfile carries a version spec that excludes Ray 2.61 and every later release -- an upper bound such as `<2.61`, `<=2.60.1` or `==2.60.1`; `<3`, `==2.*`, `~=2.60` or a lower bound alone do not -- and the spec is quoted so the shell does not read `<` as a redirect. Recent upstream vLLM images (0.18 and later) ship no Ray, so the engine freeze these installs are constrained to holds none and an unbounded install took the newest release: Ray 2.61 turned token authentication on by default, `ray start --head` then exits for want of a token, and the engine crash-looped on every host with nothing in this tree changed. The 2.61 ceiling is ADR 0071's temporary pin and moves only with that decision; the build-time assertion in each Dockerfile is the backstop for Ray arriving by any route this rule cannot see (ADR 0071)"),
    ("L131", ERROR, "An external image's Dockerfile puts `/opt/sys-venv/shim` on `ENV PATH` ahead of the inherited `PATH`. When an instance is created in Jupyter launch mode the platform rebuilds the image and runs an unpinned `pip install jupyter ... ipython ...` with the first `pip` on PATH. `tools/convert-non-vast-image.sh` builds `/opt/sys-venv` with those packages already in it and a shim directory exposing its `pip`, so that install lands there and finds nothing to do. Without the shim on PATH the first `pip` is the ENGINE's, and the install changes the engine's own packages on every host, to whatever PyPI holds that day. Measured 2026-11-26 on vllm-omni v0.34.0, the one external image without the entry: the engine ships psutil 6.1.0, the newest ipython requires psutil >= 7, the platform's pip upgraded it in place, and on the instance `/venv/main` pointed at files that no longer existed and the engine could not import psutil. It failed on every draw. The entry was left out on the reasoning that `vast_boot.d/10-prep-env.sh` adds it at boot; the platform's install runs at create, before any boot stage. External only: an image built on our base inherits the entry"),
    ("L130", ERROR, "A `uv pip install` into `/venv/main` in `tools/convert-non-vast-image.sh` or in an external image's Dockerfile carries a constraint file. On an external image `/venv/main` mirrors the engine's own packages (ADR 0048), and an install that is free to choose versions replaces a mirrored package with a newer copy whenever something it pulls asks for one. `venv-mirror verify` then fails the build, correctly: the engine would run the copy. Measured 2026-11-26 on the vllm-omni v0.34.0 build: the script's plain `uv pip install ipykernel` resolved ipython 9.19.1, which requires psutil >= 7; the engine ships psutil 6.1.0, so uv removed it and installed 7.2.2, and no v0.34.0 image could be built. Nothing in our tree had changed; the engine's psutil had. Constrained to what is already installed, the same command resolves ipython 9.12.0 and leaves psutil alone. The two Dockerfiles that add Ray already did this; the shared script did not. THIS RULE IS AN EARLY WARNING, NOT THE GATE. It reads `uv pip install` where `uv` is the command that runs and the environment is named by `--python`/`-p` (the directory or any path in it) or by a `VIRTUAL_ENV=`/`UV_PYTHON=` assignment in front of the command. It does not see `pip` run from the environment, an activated environment, `uv` behind a wrapper or with an option before `pip`, or an interpreter named through a variable. The gate for all of those is `venv-mirror verify --build`, which every image with a mirror runs and which fails the build on any replaced package"),
    ("L129", ERROR, "A workflow that builds upstream registry tags on both amd64 and arm64 builds and merges only the architectures upstream published for each tag. The variant matrix used to be crossed with a fixed [amd64, arm64] list. Upstream publishes some tags for one architecture only (measured 2026-11-23 on lmsysorg/sglang: `dev-ernie-55-flash` is amd64 only, `dev-inkling-2-small-cu134` and `qwen38-fn-rubin` are arm64 only), so the build for the missing architecture failed with `no match for platform in manifest` or `exec format error`, and because promotion requires every build job to succeed, the run published nothing, including a sibling variant that had built on both. The rule requires three things of a workflow that has a `check-dockerhub-release` step and an `ARCHES_JSON` naming linux/arm64: the matrix entry records `arches`, the cross-product filters on it, and `merge-arch-manifests` is passed `arches:`. ADR 0035, amendment 2026-11-23"),
    ("L120", ERROR, "Every `--with` in an `xcaddy build` names a version, including one that replaces the module with a local path (`--with github.com/caddyserver/caddy/v2@${CADDY_VERSION}=/src/caddy`). xcaddy turns a `--with` that has no version into `go get <module>`, which Go reads as the latest release. On the Caddy module that request sits beside xcaddy's own `go get caddy/v2@<pinned>`, and the two agree only while the pin IS the latest release: the base built while v2.11.7 was the latest, and once upstream published v2.11.8 and v2.11.9 every base build failed with `caddy/v2@v2.11.7 conflicts with caddy/v2@upgrade (v2.11.9)`, though the local replacement meant v2.11.9 would never have been compiled. On any other module a versionless `--with` floats silently. ADR 0057 requires every Caddy build input to be pinned"),
    ("L116", ERROR, "External images set ENV PIP_BREAK_SYSTEM_PACKAGES=1 (they FROM upstream, not our base, so don't inherit it) -- else pip refuses every install into the system Python of a distro that marks it externally managed, and base/55-environment fails. Open WebUI shipped without it and nothing gated it, because its build had no live QA"),
    ("L106", ERROR, "No template maps one port number for both TCP and UDP (`73478:73478` with `73478:73478/udp`). Vast's port validator refuses the pair, so the template cannot launch; the platform names its variables per protocol (`VAST_TCP_PORT_N`, `VAST_UDP_PORT_N`), and a service that needs both protocols takes a separate number for each. The desktop images' TURN server did: Selkies 2.0 relays over UDP as well as TCP, and both were first mapped on 73478. It now takes 73478 for TCP and 73479 for UDP (ADR 0050)"),
    ("L103", ERROR, "No boot stage removes a `PORTAL_CONFIG` entry because a binary probe failed (`command -v`/`which`). The desktop images stripped the Selkies Desktop route whenever `selkies-gstreamer` was absent; Selkies 2.0 renamed the binary, so a rename silently deletes the route and every QA cell still passes, because nothing streams through it. A route the image ships is installed on every arch it builds, and a missing app is a build failure, not a silent boot-time edit (ADR 0050)"),
    ("L102", ERROR, "Every Dockerfile that installs Selkies pins it: a concrete `ARG SELKIES_VERSION=X.Y.Z`, `ARG SELKIES_SHA256_AMD64` and `ARG SELKIES_SHA256_ARM64` as 64-hex digests checked with `sha256sum -c`, and no `releases/latest` lookup for it; and every such Dockerfile carries the SAME version and digests. Upstream deleted every 1.x release when 2.0 shipped, which broke both desktop images on the same day, and 2.0 changes behaviour under unchanged flag names (1.x `x264enc` became hardware-first `h264enc`; unknown flags only warn), so a float can change what ships with no build signal. Amends ADR 0027 for this artifact (ADR 0050)"),
    ("L101", ERROR, "An external image declares its engine interpreter (`ENV VAST_ENGINE_PYTHON=<absolute path>` or `none`, plus `ENV VAST_ENGINE_IMPORT`) before the convert RUN, runs `venv-mirror verify --build` before `env-hash` when it has an engine, and installs nothing `--system` after convert; the convert script builds /venv/main with `venv-mirror build`, never `--system-site-packages`. uv does not see packages a venv inherits, so an inheriting /venv/main let installs lay a second torch under the engine, and the PATH guess for the interpreter was wrong on sglang (ADR 0048)"),
    ("L100", ERROR, "Every build workflow with a QA cell and a `CUSTOM_IMAGE_TAG` dispatch input offers the ADR 0047 QA override the ONE way: `QA_SET_FILTERS` and `QA_MAX_PRICE` inputs, a job that runs `./.github/actions/validate-qa-override`, every qa-gate cell's `set_filters` carrying and `max_price` equal to that job's validated outputs, and the Slack notify passing its `qa-override-note`. A per-model preview build whose kernels exist only for a newer architecture fails every draw on the template floor (hy4-preview: A10, RTX 3080, RTX 4000 Ada, `no kernel image is available`), so every image that can be built under a custom tag needs the escape hatch -- and a hatch copied by hand is a hatch that drifts: one workflow validating, another wired raw, a third announcing a narrowed pass as a normal one. The generator emits this wiring for a new image; this rule keeps the rest from falling behind. SCOPED TO CUSTOM-TAG WORKFLOWS: the promotion gates (promote-base-image, promote-pytorch) only certify mainline tags, where ADR 0047 condition 1 refuses every override, so they carry none. Complements L099, which bars a raw dispatch input in `set_filters`/`max_price` wherever it appears"),
    ("L099", ERROR, "A qa-gate caller never feeds `set_filters` or `max_price` from a raw dispatch input (`inputs.*` / `github.event.inputs.*`); it passes a value a preflight step has VALIDATED (ADR 0047). Those two inputs decide what hardware the gate that decides promotion rents, and at what price. Every value that reached them used to be committed in the workflow and reviewed; a dispatch input is typed at run time and reviewed by nobody. Raise-only filtering in create.py stops QA widening past the linted floor, but not QA NARROWING below what production promises: a mainline tag certified on Blackwell only would publish to customers renting sm_80. So the validation is what carries ADR 0047's conditions -- only with a custom tag, only `compute_cap`, a positive price under a hard maximum -- and wiring a cell straight to the input skips all of it while every other check stays green. Found designing PR #270, which did exactly that on both vLLM cells. Scoped to `set_filters` and `max_price`: the other qa-gate inputs do not change what is rented"),
    ("L098", ERROR, "An image whose serverless worker READS `MODEL_LOG` bakes it, and its value is `/var/log/portal/<program>.log` for that image's single engine program. SCOPED BY WHAT THE WORKER DOES, not by whether a BACKEND is baked: upstream only `workers/openai/core.py` consults the environment (`model_log_file=os.environ.get(\"MODEL_LOG\", defaults.model_log_file)`), and `workers/{vllm,sglang,llama}` are the EngineDefaults feeding it. `workers/comfyui-json`, `workers/ace` and `workers/wan` are standalone and assign a module constant straight into WorkerConfig, so for those the ENV is never read -- and requiring it would be WORSE than not: the rule would demand the value be updated on a program rename while the worker kept tailing the old file, certifying the exact break it exists to catch. comfyui shows a second cost, because `MODEL_LOG` is not a private name there: its own provisioning scripts already use it with a different default, and the provisioner runs them with os.environ, so baking it would move every model-download line and every provisioning error into another file on ON-DEMAND launches too, in every customer script forked from our starter template. The rule FAILS CLOSED on ambiguity: with two non-infra programs, which one emits the load line is a property of the launch scripts, so the check refuses rather than accepting either (every image in scope today has exactly one, and infrastructure programs -- ray, model-ui and the like -- are excluded so the value names the engine rather than a sidecar). The log path is derived mechanically from the supervisor program name: `ROOT/opt/supervisor-scripts/utils/logging.sh` writes `${logpath:-/var/log/portal/${PROC_NAME}.log}` and supervisord sets PROC_NAME to `%(program_name)s`. The worker that reads it lives in ANOTHER REPO and hardcodes a filename per backend (`workers/vllm` -> vllm.log, `workers/sglang` -> sglang.log, `workers/llama` -> llama.log), so an image whose program name happens to match works by coincidence rather than contract -- and llama-cpp shows how thin that is: the image, directory and tag are all `llama-cpp` while the program is `llama`, which is the only reason it matches. Measured where the coincidence ran out: vllm-omni runs BACKEND=vllm under a program named `vllm-omni`, so the worker tailed /var/log/portal/vllm.log, a file that image never writes. It started, bound :3000, and never benchmarked -- 1800s, on three consecutive hosts, with every static check clean and the failure reported as an engine problem. Nothing else sees this: the value is only read under SERVERLESS=true, so an on-demand cell cannot notice, and the serverless cell that does notice costs a rented GPU to say so (ADR 0044, ADR 0001)"),
    ("L097", ERROR, "Every test a WORKFLOW requires -- in a qa-gate caller's `require_tests`, or in the `INSTANCE_TEST_REQUIRE_PASS` it injects through `extra_env` -- names a test file the image THAT WORKFLOW BUILDS will actually have. L057, L059 and L072 read the TEMPLATE's `env.INSTANCE_TEST_REQUIRE_PASS` and cannot see these: a serverless cell declares its required set in the workflow, because the template is shared with the on-demand cell that must not require serverless tests. So the one place the serverless requirements are written was the one place nothing checked them. A name with no file cannot pass, so the gate fails -- but it fails on a RENTED GPU after a full image build, reporting a missing test rather than a missing FILE, and the fact is visible in the repo the whole time (ADR 0001: static checks are the fast gate). Same shape as L088 one level up. Found while wiring vllm-omni's serverless cell (ADR 0044) -- deleting `vllm-omni.d/20-serverless-pyworker.sh` left the workflow requiring it and every static check clean. SCOPED TO THE IMAGE, not the tree: the workflow is tied to its image through `template_dir`, so a workflow copied between images and left naming the suite it came from is caught -- which is exactly how vllm-omni's gate was first assembled (L088's story), and a first draft of this rule that matched any suite anywhere missed it. Suites are INHERITED, so base's count for every image and pytorch's for a pytorch-nested one: aio-studio requires `pytorch.d/05-venv-manifest` and ships no pytorch.d of its own, correctly. A value built at runtime (`${{ matrix.require_tests }}`) cannot be read here and is reported as a WARN naming itself, rather than dropped silently -- the failure mode L087 condemns. The workflow is PARSED, not scanned. The regex it replaced had ONE defect, measured shape by shape rather than asserted: `\\s*` stops at the block-scalar indicator, so a folded (`>-`) or literal (`|`) value was captured as the literal indicator and every name on the following lines was invisible -- a SILENT pass, in the shape these values naturally take, since they run past 150 characters and this repo already writes long values that way (it is why L095 exists). A folded list whose SECOND half held the deleted test passed here and failed on a rented GPU: the failure this rule exists to prevent, reproduced by the rule. An earlier version of THIS text claimed four shapes; a blank line above the key and a missing trailing newline are the same defect (they read correctly unless the value is a block scalar), and a `with: { ... }` flow mapping was never broken by that regex at all -- it broke under an intermediate fix that never shipped. The correction is recorded rather than quietly dropped because knowing what actually broke is what licenses any claim about what is still broken. `yaml.safe_load` returns the RESOLVED value, so every SCALAR style is covered at once -- and the claim stops there: two non-scalar shapes were live counterexamples, a `.yaml` workflow invisible to a `*.yml` glob and a sequence/mapping value dropped by an isinstance check, and both are now read or WARNed rather than assumed away. Anything else this check cannot read is NAMED: an unparseable workflow, a non-string declaration, an `extra_env` line that is an expression rather than `KEY=value`, and a test-shaped token outside the `<suite>/<NN>-<name>` form `_TEST_NAME` resolves. The value is SPLIT the way runner.sh and qa_verdict.py split it (commas and whitespace) and every token is accounted for; an earlier version of this text claimed the same while SEARCHING the value, so a token matching no pattern vanished and `foo-base/60-gpu-cuda` was read as `base/60-gpu-cuda` and passed. A token with no `base/` or `<suite>.d/` prefix can never equal a runner test name and is an ERROR. L095 took the same route for `if:`. Parsing is also what makes SCOPED TO THE IMAGE true rather than aspirational: reading the file as text pooled every `template_dir` and every require-set in it, so in a two-cell workflow a name valid for one cell satisfied the other, and prose in an input's `description:` was read as a value. `jobs.<id>.with` pairs them per job. A repo-root template (`templates/pytorch-qa`) gates an image elsewhere in the tree and its `template.yml` DECLARES which (`image: vastai/pytorch`); deriving it from the directory stem guessed, and guessed only in `derivatives/<stem>` and `external/<stem>`, so a repo-root template for any of the images under `derivatives/pytorch/derivatives/` resolved to nothing and that image's own tests were reported missing (latent: no workflow in the tree triggered it)"),
    ("L096", ERROR, "An image built FROM a vLLM upstream image (`vllm/vllm-openai`, `vllm/vllm-omni`) MUST install vLLM's optional `audio` extra AND prove it imports, by running `tools/install-vllm-audio-extras.sh`. vLLM registers `/v1/audio/transcriptions` (>= v0.7.3) and `/v1/audio/translations` (>= v0.9.2) whatever is installed, but keeps the DECODING behind an extra — upstream PR #8063, prompted by issue #8030: librosa pulls soxr, which is LGPL, and that blocked installs at licence-strict sites. The upstream image has never installed it (zero hits for librosa/soundfile/soxr in vLLM's own Dockerfile at v0.13.0 or v0.29.0), so the route exists and answers 400 `Invalid or unsupported audio file` for EVERY request, with `ImportError('Please install vllm[audio] for audio support')` visible only in the engine log. Measured 2026-09-18 on a live v0.29.0 instance: a 16 kHz PCM WAV posted straight to the engine returned 400, and the serverless worker fronting it reported `No successful responses from benchmark` — an endpoint with zero capacity whose error names the engine, not the missing package. The list must be READ FROM METADATA, never hardcoded: this one Dockerfile builds many engine tags and the extra's members changed under it (v0.13 is librosa + soundfile + mistral_common[audio]; v0.28+ is av + scipy + soundfile + soxr + mistral_common[audio]), so pinning the current list leaves an older tag without librosa — still broken, while looking fixed. Installing is also not resolving, the lesson L056 records for llama.cpp's CUDA backend: the script imports every member, because a wheel that unpacks but cannot load leaves the route failing in exactly the way the install was meant to prevent. Partial installs are the realistic failure and they are SILENT per-format: with soundfile present but `av` missing, wav/mp3/ogg/flac return 200 while m4a/webm return 400 — and the worker accepts all nine formats the OpenAI spec lists, so three of them fail against an image that looks fixed. Scoped to the vLLM-derived images because the extra is vLLM's: SGLang carries soundfile and torchaudio as CORE dependencies (nothing to install), and llama.cpp decodes in C++ via vendored miniaudio (no Python dependency at all) — three engines, three different shapes, and demanding this of the other two would be a no-op paste"),
    ("L095", ERROR, "A workflow `if:` written as a block scalar must not contain a `#` comment line. In a folded (`>-`) or literal (`|`) block scalar, `#` does NOT start a comment — YAML folds the whole line into the string, so the text lands INSIDE the GitHub expression and the workflow fails to parse. Measured 2026-09-02 to 2026-09-09: `abba35d` (PR #274) added a 9-line rationale under `if: >-` in the merge-manifests job of all four engine builds, and every engine build died for a week. The failure gives almost nothing to work with: parsing happens before any job is created, so the run shows `conclusion: failure` with `jobs: []`, no step log names the cause, and `workflow_dispatch` is refused outright with `HTTP 422 ... Unexpected symbol: '#'`. It is silent as well as opaque — `notify-slack` is itself a job in the run, so it never executes and no alert fires; the scheduled rebuilds simply stopped, security rebuilds included, and nothing said so. Detected by parsing the workflow and reading the RESOLVED `if:` value, not by matching indentation, so every block-scalar form is covered at once. A `#` inside a quoted string is legal in an expression (`contains(msg, '#skip')`) and is not reported: quoted spans are blanked before the check. The fix is always the same — move the prose ABOVE the `if:` key, where it is a real comment"),
    ("L094", ERROR, "A copyleft entry in LICENSES.md must declare an in-image licence path, and a path the IMAGE itself provides must actually exist. GPL \u00a74 / AGPL \u00a74 require the licence text to accompany the program, and this repo conveys it by declaring `**License file in image:** `/path``. A declaration is a CLAIM: if the file is not there, the image ships copyleft code while telling the reader where to find a licence that does not exist, which is worse than silence because it looks discharged. Checked for paths the image provides through its own ROOT overlay (e.g. `/licenses/AGPL-3.0.txt` <- `ROOT/licenses/AGPL-3.0.txt`). Paths inside an upstream clone or a versioned install directory are NOT checked: they exist only after the build has cloned or unpacked the app, so a static check would be guessing rather than gating (the excluded prefixes are listed in the check's own docstring). Scoped to entries whose declared licence matches AGPL or GPL-2/3 - permissive entries carry no conveyance obligation. L094 covers only obligation (a) of the copyleft invariant; obligation (b), a `Modifications:` note whenever the Dockerfile patches that app, is NOT statically checkable and is documented as such rather than half-enforced (ADR 0012 territory, docs/invariants.md)"),
    ("L093", ERROR, "A suite that greps its engine log for ERROR/CRITICAL must exclude the sentinel its OWN sibling test deliberately provokes — but only where the engine actually refuses. Every engine suite ships a `contract_check.py` defining `NO_SUCH_MODEL = \"__vast_contract_no_such_model__\"` and posts it to /v1/chat/completions on purpose: check_unknown_model asserts a nonexistent model is REFUSED rather than quietly substituted (ADR 0031). On an engine that refuses, the refusal it logs is the assertion SUCCEEDING, and the serving test in the same directory then greps that log and fails the instance. It is not a first-pass problem, which is why it survived: discovery order runs `10-<engine>-serving.sh` before `12-<engine>-contract.sh`, so on a cold boot the sentinel is not in the log yet. It bites on the SECOND run — `runner.sh --manual` over SSH, which is exactly what the qa-fix loop does on a held instance — where run N's probe fails run N+1 and the reported failure names a model nobody asked for. Reported 2026-09-02 from a live vLLM instance serving Qwen3.8-Flash-Next. SCOPE IS LOAD-BEARING and was got wrong first: this rule initially demanded the exclusion from all four engine suites, but docs/invariants.md already records SGLang and llama.cpp answering the probe HTTP 200 and serving whatever they loaded — no refusal, no log line, nothing to excuse, and a demanded no-op paste is the habit that makes a log scan worthless. Both declare `error-unknown-model` in `ENGINE[\"deviations\"]`, so the rule reads that same declaration and skips them. Those deviations are self-expiring, so the day an engine starts refusing, the entry becomes a violation, it goes, and this rule arms itself with no one remembering to. Scoped further to the call whose label matches the suite stem — a sidecar log (`check_log_errors \"ray\"`) never sees the probe. The exclusion must be an ALTERNATIVE of the single quoted third argument: check_log_errors reads only $3, so a sentinel in a fourth argument, spliced without its `|`, or sitting elsewhere on the line is decorative and is reported as such. A suite in scope with no label-matching call is also a finding: the convention the check reads has broken and the engine log is no longer identifiable"),
    ("L092", ERROR, "A `curl` that writes a file must fail on an HTTP error. Without `-f`/`--fail`, curl writes the ERROR BODY to the target and exits 0, so a 404 or 504 page becomes the artifact and the build carries on. Measured 2026-09-07: GitHub's release CDN returned 504s during a base build and `curl -L -o /tmp/miniforge3.sh` saved the HTML, which `bash` then executed - 7 of 25 configs died with `miniforge3.sh: line 1: `<html><body><h1>504 Gateway Timeout` and `line 4: Hello: command not found`, a shell-syntax error several lines from the real cause that names nothing useful. `wget` is NOT in scope and is not the same defect: it exits 8 on a server error, so a `set -e` build already stops there. Scoped to curl invocations that write a file (`-o`/`-O`), because a curl whose output is piped or captured is read by something that can judge it. `-f` counts inside a cluster (`-LsSf`), which is this repo's house style. Detected after blanking quoted strings and bare URLs, so a `-f` inside `conda-forge` cannot satisfy the check - that false positive is real and cost a wrong first answer here"),
    ("L091", ERROR, "An image that installs AI Toolkit must pin its UI's PUBLIC listener to loopback at build time, and fail the build if it cannot. Upstream binds every interface: on the current tree `ui/cron/fileServer.ts` ends in `server.listen(publicPort)` with no host argument, which is 0.0.0.0 - note the same file already pins its INTERNAL Next.js upstream with `--hostname 127.0.0.1`, so only the public half is exposed. On the older shape the UI is `next start --port 8675`, equally wide. Everything behind Caddy binds loopback; a service that binds a public interface inside the container is reachable however the platform maps ports. The runtime control cannot see this: `base/28-inadvertent-exposure` scans listeners, and every app in these images ships `autostart=false`, so during a QA gate nothing is listening and the scan inspects an empty set. That makes the build the only place it can be caught. The launch shape must be handled by DETECTION, not assumption, and an unrecognised third shape must be a FATAL rather than a pass: BOTH images resolve the upstream ref in CI (each workflow resolves HEAD and passes `<APP>_REF`), so neither is anchored to a known shape and either can meet either one on any given day. The `ARG <APP>_REF=` default in each Dockerfile is a local-build fallback CI never uses, and is stale enough to name a DIFFERENT launch shape — reading the shape from the tree is the only reliable move, and a silent no-op patch would ship the wide bind"),
    ("L090", ERROR, "An image that installs Forge must make OpenCV HEADLESS in the requirements FILE, and prove it. The GUI wheel bundles Qt: `opencv-python==5.0.0.93` ships 29 Qt/xcb entries including a `cv2/qt/` plugin tree, the headless wheel of the same version ships none (measured against both wheels). In a container with no X server that tree aborts the process - `Could not load the Qt platform plugin \"xcb\"` then `Aborted` - killing whichever Forge subprocess touched cv2 while Forge itself survives, so supervisord reports RUNNING and nothing else notices. The variants disagree about whether they even declare it (classic pins `opencv-python==4.8.1.78`, neo `==5.0.0.93`, lllyasviel and reForge name no opencv at all and take it transitively), so BOTH paths must be covered. Swapping the installed package alone is WRONG and reintroduces the bug at every boot: `launch_utils.requirements_met()` resolves each pinned name through `importlib.metadata.version()`, so an uninstalled `opencv-python` raises, the check returns False, and Forge reinstalls the WHOLE requirements file - non-headless opencv included - on every container start. Rewrite the pin in the file (`opencv-python==X` to `opencv-python-headless==X`, same version) so nothing GUI is ever fetched and the boot-time check stays satisfied, then sweep any transitively-installed non-headless build. Presence is not proof: assert on the ARTIFACT by importing cv2 and failing if a `qt` directory sits beside it (ADR 0037)"),
    ("L089", ERROR, "A Python entrypoint vendored into the image must be EXECUTED by the build, not merely tested for presence. `test -f` proves a file arrived and says nothing about whether it can import. Measured 2026-09-04: unsloth-studio fetched `convert_hf_to_gguf.py` from the pinned llama.cpp source tag and guarded it with `test -f` plus a separate `import gguf` probe. Both passed. But at tag b10715-mix-86bd2d3 upstream had refactored that script into a 307-line CLI wrapper whose line 18 is `from conversion import (...)` - an 89-module sibling package the build never fetched. The image built green, passed QA, was promoted, and GGUF export failed on a rented GPU with `ModuleNotFoundError: No module named 'conversion'`, the first moment anything actually executed the file. The `import gguf` probe asserted the sibling the author had in mind instead of the closure the script really reaches for, which is L088 one layer up. Running the script forces the whole closure and costs seconds: `--help` is enough, because argparse exits 0 only after every import at module scope has resolved. Invoke it with the interpreter the CONSUMER will use, not the system python, or the probe proves the wrong environment. Sibling of ADR 0036, whose lesson was to assert a BINARY executes rather than merely exists - this extends the same rule to scripts"),
    ("L081", ERROR, "An image that installs Unsloth Studio's llama.cpp (`unsloth studio setup`) MUST assert the SASS arch coverage of the shipped `libggml-cuda.so` with `cuobjdump --list-elf`, naming literal `sm_NN` targets. This is a different failure from L056's: a backend that exists and resolves still CRASHES with no-kernel-image on an admitted GPU whose compute capability has no cubin — it does not fall back to CPU, so no amount of dlopen checking sees it. The arch set must be read from the ARTIFACT, never from the vendor's metadata: measured on a real release, the bundle's own manifest claimed sm_103 that `cuobjdump` shows the binary does not contain. Name the BRACKET of the template's admitted range (its floor and its ceiling) rather than one arch, since a build can satisfy one end and miss the other. Capture the listing once and match in-shell — piping `cuobjdump` into `grep -q` SIGPIPEs it under `set -o pipefail`, and the pipeline then reports failure on a MATCH (ADR 0016, ADR 0018)"),
    ("L066", ERROR, "No shipped script uses a KNOWN-BROKEN TLS cert/key check — call `/opt/instance-tools/bin/cert-usable <crt> <key>` (exit 0 usable, 3 matched-but-expired, 1 unusable — 3, not 2, so a syntactically broken helper's own exit 2 cannot be misread as expired). Scope honestly: this rule blocks the two shapes that have already shipped wrong, not every possible re-implementation. `openssl rsa -in KEY -check` (and `-modulus`, which on the certificate side is spelled `openssl x509 -modulus` and contains no `rsa` token) is the RSA-ONLY entry point and cannot load an EC key, so a correct operator-supplied certificate was declared invalid and HTTPS went off — at base/27-caddy-tls.sh, and at portal-aio's caddy_config_manager, which is not a test but the gate on Caddy's TLS listener. Hashing the two public keys before comparing them fails the other way: `sha256sum` of empty input is e3b0c442… on BOTH sides, so two failed extractions compare EQUAL and a `[[ -n ... ]]` guard checks the digest rather than the key. That needs BOTH sides to fail: a certificate whose SPKI algorithm OID openssl cannot decode (parses, passes -checkend, yields no public key) supplies the cert side and an unreadable key the other — an unknown-OID cert against a good key still fails closed (ADR 0026)"),
]


def rules_markdown() -> str:
    """Render docs/lint-rules.md from RULES. Regenerate with `imagegen rules`."""
    lines = [
        "# Lint rules (generated)",
        "",
        "> Generated from `tools/imagegen/imagegen/linter.py` (`RULES`). Do not edit by",
        "> hand — run `imagegen rules > docs/lint-rules.md`. This is the authoritative",
        "> rule list; `CONTRIBUTING.md` / `.github/AGENTS.md` must not contradict it.",
        "",
        "| Code | Severity | Rule |",
        "|---|---|---|",
    ]
    lines += [f"| {code} | {sev} | {summary} |" for code, sev, summary in RULES]
    return "\n".join(lines) + "\n"


# ---- Dockerfile checks ------------------------------------------------------

# quote-aware: key="quoted value with = inside" | key='same, single' | key=bareword
_KV_PAIR = re.compile(r"""([\w.]+)=("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|\S+)""")


def _kv_pairs(value: str) -> list[tuple[str, str]]:
    """`key=value` pairs from an instruction value, with surrounding quotes removed.

    BOTH quote styles. Docker accepts `ENV K='v'` and it means `v`; a parser that
    strips only `"` returns `'v'`, which then matches no known value — that is how
    ONE quote character silently switched L078 off for a whole image.
    """
    out: list[tuple[str, str]] = []
    for k, v in _KV_PAIR.findall(value):
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        out.append((k, v))
    return out


def _label_keys(value: str) -> list[str]:
    return [k for k, _ in _kv_pairs(value)]


def check_labels(img: Image) -> Iterable[Finding]:
    """L001 — exactly 3 LABEL key=value pairs (any line layout) with the required keys."""
    labels = [i for i in parse(img.text) if i.cmd == "LABEL"]
    keys: list[str] = []
    for l in labels:
        keys += _label_keys(l.value)
    if len(keys) != 3:
        yield Finding("L001", ERROR, img.name, "Dockerfile", f"expected exactly 3 LABEL key=value pairs, found {len(keys)}")
    for key in REQUIRED_LABEL_KEYS:
        if key not in keys:
            yield Finding("L001", ERROR, img.name, "Dockerfile", f"missing required LABEL key: {key}")


def check_env_hash(img: Image) -> Iterable[Finding]:
    """L002 — env-hash > /.env_hash is the FINAL RUN (not commented, not stale)."""
    runs = [i for i in parse(img.text) if i.cmd == "RUN"]
    if not runs or "env-hash > /.env_hash" not in runs[-1].exec:
        yield Finding("L002", ERROR, img.name, "Dockerfile", "`env-hash > /.env_hash` must be the final RUN instruction")


def check_copy_root(img: Image) -> Iterable[Finding]:
    """L003 — a local `COPY ./ROOT /` (not the external --from copy)."""
    copies = [i for i in parse(img.text) if i.cmd == "COPY"]
    if not any(re.fullmatch(r"\./ROOT/?\s+/", c.value.strip()) for c in copies):
        yield Finding("L003", ERROR, img.name, "Dockerfile", "missing local `COPY ./ROOT /`")


def check_from_class(img: Image) -> Iterable[Finding]:
    """L004 — FROM matches declared class. Resolves the actual base ref via ARG
    defaults (not a global substring), so a decoy `vastai/...` elsewhere can't fool it."""
    instrs = parse(img.text)
    ct = code_text(instrs)
    defs = arg_defaults(instrs)
    sts = stages(instrs)

    def is_base(ref: str, repo: str) -> bool:
        reg, r, _ = parse_ref(resolve(ref, defs))
        return reg in _DOCKER_HUB and r == repo  # structural: registry + repo path, not substring

    if img.cls == "derivative":
        ok = any(is_base(ref, "vastai/base-image") for ref, _ in sts)
        if not ok:
            # base injected via build-arg (pytorch hub): ARG VAST_BASE w/ no default
            ok = (defs.get("VAST_BASE", "x") is None
                  and any(re.fullmatch(r"\$\{?VAST_BASE\}?", ref.strip()) for ref, _ in sts))
        if not ok:
            yield Finding("L004", ERROR, img.name, "Dockerfile", "derivative must derive from vastai/base-image")
    elif img.cls == "pytorch-nested":
        if not any(is_base(ref, "vastai/pytorch") for ref, _ in sts):
            yield Finding("L004", ERROR, img.name, "Dockerfile", "pytorch-nested must derive from vastai/pytorch")
    elif img.cls == "external":
        vast = [ref for ref, alias in sts if alias == "vast_base_image"]
        if not vast:
            yield Finding("L004", ERROR, img.name, "Dockerfile", "external must have a `FROM ... AS vast_base_image` stage")
        else:
            if sts[0][1] != "vast_base_image":
                yield Finding("L004", ERROR, img.name, "Dockerfile", "external stage order: vast_base_image must be the FIRST FROM")
            if not is_base(vast[0], "vastai/base-image"):
                yield Finding("L004", ERROR, img.name, "Dockerfile", "external vast_base_image stage must resolve to vastai/base-image")
        if "convert-non-vast-image.sh" not in ct:
            yield Finding("L004", ERROR, img.name, "Dockerfile", "external must graft via convert-non-vast-image.sh")


_FLOATING_BASE_TAGS = {None, "latest"}   # a rebuild onto these is not reproducible


def check_base_pin(img: Image) -> Iterable[Finding]:
    """L005 — a pytorch-nested/derivative image must pin a CONCRETE base FROM: a dated tag or a
    digest, never `latest` and never untagged. A floating base lets a rebuild silently land on a
    base this image was never tested against (ADR 0013). `base-image`/`pytorch` may float; app
    images may not. The scaffold's `CHANGEME` is L040's job, not this one. A base injected via a
    defaultless build-arg (the CI multi-cuda pattern) has no in-Dockerfile tag to check, so it is
    skipped — its concrete tag lives in the CI matrix. `@vastai-automatic-tag` is a template-tag
    token, not a valid Dockerfile `FROM`, so it is not this check's surface."""
    if img.cls not in ("pytorch-nested", "derivative"):
        return
    want = "vastai/pytorch" if img.cls == "pytorch-nested" else "vastai/base-image"
    instrs = parse(img.text)
    defs = arg_defaults(instrs)
    for ref, _alias in stages(instrs):
        resolved = resolve(ref, defs)
        reg, repo, tag = parse_ref(resolved)
        if reg in _DOCKER_HUB and repo == want:
            if "@" in resolved:      # a digest pin (repo@sha256:…) is the strongest concrete pin
                return
            if tag in _FLOATING_BASE_TAGS:
                yield Finding("L005", ERROR, img.name, "Dockerfile",
                              f"base FROM must be a concrete pin, not {tag or 'untagged'} — pin a "
                              "dated tag (`imagegen resolve-base` / `imagegen bump`); a floating "
                              "base rebuilds onto an untested image (ADR 0013)")
            return   # the base stage is checked; done


def check_torch_guard(img: Image) -> Iterable[Finding]:
    """L020 — torch-drift guard: the pre==post comparison must be wired to an exit
    on the SAME statement (a stray `exit 1` elsewhere, e.g. the REF guard, must not satisfy it)."""
    if img.cls != "pytorch-nested":
        return
    ct = code_text(parse(img.text))
    # a [[ ... ]] test mentioning BOTH pre and post (either order, = or !=) wired to an
    # exit via || or && on the same statement. A stray exit elsewhere does not satisfy it.
    wired = re.search(
        r"\[\[?.*?\$torch_versions_(?:pre|post).*?\$torch_versions_(?:pre|post).*?\]\]?"
        r"\s*(?:\|\||&&)\s*\{?[^}\n]*\bexit\b",
        ct,
    )
    if not wired:
        yield Finding("L020", ERROR, img.name, "Dockerfile",
                      "torch-drift guard not wired to exit on drift (pre==post comparison must `|| ... exit`)")


def check_no_auto_backend(img: Image) -> Iterable[Finding]:
    """L021 — no `--torch-backend auto` except inside a real sed substitution."""
    if img.cls not in ("pytorch-nested", "external"):
        return
    for line in code_text(parse(img.text)).splitlines():
        if re.search(r"--torch-backend[ =]auto", line) and not re.search(r"sed\b.*s[|/#@].*auto", line):
            yield Finding("L021", ERROR, img.name, "Dockerfile", "`--torch-backend auto` must be a concrete backend")


def check_uv_pip(img: Image) -> Iterable[Finding]:
    """L022 — prefer `uv pip` over bare pip (advisory)."""
    if img.cls != "pytorch-nested":
        return
    for line in code_text(parse(img.text)).splitlines():
        if re.search(r"(?<![\w/])pip\s+install\b", line) and not re.search(r"\buv\s+pip\s+install\b", line):
            yield Finding("L022", WARN, img.name, "Dockerfile", "bare `pip install` (prefer `uv pip install`)")


# A model-weight file fetched into the image, or an explicit model download, inside a RUN.
# .bin is intentionally excluded (too many non-model .bin files → false positives).
_WEIGHT_FILE = re.compile(r"\.(?:safetensors|gguf|ckpt|pth|onnx)\b")
_MODEL_DOWNLOAD = re.compile(
    r"\bhf\s+download\b|\bhuggingface-cli\s+download\b|\bhf_hub_download\s*\(|\bsnapshot_download\s*\(")


def check_no_baked_weights(img: Image) -> Iterable[Finding]:
    """L053 — model weights must NOT be baked into the image (invariants §6). They arrive at
    runtime via provisioning (a `provisioning_scripts/<name>.sh` / `PROVISIONING_SCRIPT`) or the
    app's own on-start download driven by an `<APP>_MODEL` env — because the *tenant* triggers
    the download, the weight licence stays theirs and the image stays small and rebuildable.

    Instruction-aware (operates on `code_text`, so COMMENTED example downloads don't fire).
    Detects, inside a real RUN: `hf download` / `huggingface-cli download` / `hf_hub_download(` /
    `snapshot_download(`, or a `wget`/`curl` of a model-weight file. Small non-model assets
    (tokenizer/config, a UI's bundled icons) are out of scope — only the weight extensions match."""
    if img.cls == "base":
        return
    for line in code_text(parse(img.text)).splitlines():
        reason = None
        if _MODEL_DOWNLOAD.search(line):
            reason = "a model download (hf/huggingface-cli/snapshot_download)"
        elif re.search(r"\b(?:wget|curl)\b", line) and _WEIGHT_FILE.search(line):
            reason = "a wget/curl of a model-weight file"
        if reason:
            yield Finding("L053", ERROR, img.name, "Dockerfile",
                          f"baked model weights — {reason}; models must arrive at runtime via "
                          f"provisioning / <APP>_MODEL, not the image layer (invariants §6)")
            return  # one finding per image is enough


# ---- ROOT/ overlay checks (supervisor) --------------------------------------

def check_conf_triple(img: Image) -> Iterable[Finding]:
    """L010 — every [program:NAME] has PROC_NAME + command=/opt/.../NAME.sh; file stem is a program."""
    if not img.root:
        return
    confd = img.root / "etc" / "supervisor" / "conf.d"
    if not confd.is_dir():
        return
    for conf in sorted(confd.glob("*.conf")):
        rel = str(conf.relative_to(img.dir))
        secs = ini_sections(conf.read_text(encoding="utf-8", errors="replace"))
        programs = {name.split(":", 1)[1]: kv for name, kv in secs.items() if name.startswith("program:")}
        if conf.stem not in programs:
            yield Finding("L010", ERROR, img.name, rel, f"no [program:{conf.stem}] matching the file name (programs: {sorted(programs) or 'none'})")
        for pname, kv in programs.items():
            if "PROC_NAME" not in kv.get("environment", ""):
                yield Finding("L010", ERROR, img.name, rel, f"[program:{pname}] missing environment PROC_NAME")
            m = re.match(r"/opt/supervisor-scripts/(\S+)\.sh", kv.get("command", ""))
            if not m:
                yield Finding("L010", ERROR, img.name, rel, f"[program:{pname}] command must be /opt/supervisor-scripts/*.sh")
            elif m.group(1) != pname:
                yield Finding("L010", ERROR, img.name, rel, f"[program:{pname}] command targets {m.group(1)}.sh (basename != program name)")
            elif not (img.root / "opt" / "supervisor-scripts" / f"{pname}.sh").exists():
                yield Finding("L010", WARN, img.name, rel, f"{pname}.sh not in this image's ROOT (may inherit from base)")


def check_util_order(img: Image) -> Iterable[Finding]:
    """L011 — sourced utils appear as an ordered subsequence of CANONICAL_UTILS."""
    if not img.root:
        return
    sdir = img.root / "opt" / "supervisor-scripts"
    if not sdir.is_dir():
        return
    for script in sorted(sdir.glob("*.sh")):
        rel = str(script.relative_to(img.dir))
        seq: list[str] = []
        for line in script.read_text(encoding="utf-8", errors="replace").splitlines():
            if not re.match(r"\s*(\.|source)\s", line):  # only `source`/`.` lines
                continue
            for name in CANONICAL_UTILS:
                if re.search(rf"""(?:^|[/"'\s]){re.escape(name)}\.sh\b""", line):
                    seq.append(name)
        idxs = [CANONICAL_UTILS.index(n) for n in seq]
        if any(b < a for a, b in zip(idxs, idxs[1:])):
            yield Finding("L011", ERROR, img.name, rel, f"util source order violates canonical order: {seq}")


# ---- CI workflow (advisory) -------------------------------------------------

def check_workflow(img: Image, repo: Path) -> Iterable[Finding]:
    """L030 — a build-<name>.yml workflow exists (advisory; not all images have one)."""
    if img.cls == "base":
        return
    if not (repo / ".github" / "workflows" / f"build-{img.name}.yml").exists():
        yield Finding("L030", WARN, img.name, ".github/workflows", f"no build-{img.name}.yml (may build via a shared workflow)")


_SKELETON_MARKERS = ("CHANGEME", "CHANGEPORT", ">>> FILL")


def _image_files(img: Image, repo: Path) -> list:
    """The image's own committed files that skeleton/leak checks scan: Dockerfile, both
    READMEs, everything under ROOT/, the QA template(s) under templates/ (which sit OUTSIDE
    ROOT/, so they must be added explicitly — else a scaffolded QA template's markers slip
    past L040), and the build workflow."""
    files = [img.dockerfile, img.dir / "README.md", img.dir / "README.template.md"]
    if img.root:
        files += [p for p in img.root.rglob("*") if p.is_file()]
    tdir = img.dir / "templates"
    if tdir.is_dir():
        files += [p for p in tdir.rglob("*") if p.is_file()]
    wf = repo / ".github" / "workflows" / f"build-{img.name}.yml"
    if wf.exists():
        files.append(wf)
    return files


def check_skeleton(img: Image, repo: Path) -> Iterable[Finding]:
    """L040 — unfilled generator markers must not pass as 'clean'. So a scaffold can
    never be mistaken for a complete, buildable image. Scoped to the image's own files."""
    if img.cls == "base":
        return
    files = _image_files(img, repo)
    for p in files:
        if not p.is_file():
            continue
        try:
            t = p.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        if any(mk in t for mk in _SKELETON_MARKERS):
            try:
                rel = str(p.relative_to(img.dir))
            except ValueError:
                rel = str(p.name)
            yield Finding("L040", ERROR, img.name, rel,
                          "unfilled skeleton marker (CHANGEME / >>> FILL) — complete before build")


# Images whose base image legitimately lives on the staging account, so a staging
# namespace in their Dockerfile is expected, not a leak (invariants §2). aio-studio
# builds FROM a custom staging base and already carries L004/L020 exceptions for the
# same reason. Grandfathered here rather than via EXCEPTIONS because L041 only emits its
# ERROR when the namespace env is set, which would make the msg-scoped exception read as
# "stale" on an env-unset run (test_no_stale_exceptions).
# EMPTY, and that is the point: an exemption here expires by being FIXED, not by
# accumulating. aio-studio was the sole entry — its Dockerfile pinned a base in the
# staging namespace — and removing that pin (2026-09-02) retired the exemption
# rather than renewing it. Add a name here only with a dated reason and a plan to
# remove it.
_L041_GRANDFATHERED: frozenset[str] = frozenset()


def check_no_hardcoded_staging_namespace(img: Image, repo: Path) -> Iterable[Finding]:
    """L041 — a new image's committed files must not hardcode the staging Docker Hub
    namespace; reference the ``DOCKERHUB_NAMESPACE_STAGING`` secret so the account stays
    single-sourced. This is NOT about secrecy — a namespace is a public identifier, and
    the prod namespace is the product users pull — it's about not adding new coupling that
    a future rename would have to chase, and keeping scaffolds honest.

    The namespace to match is supplied via the ``DOCKERHUB_NAMESPACE_STAGING`` env var at
    lint time, so the literal never lives in this source. Unset -> a single WARN (never a
    silent skip, so a run with the check disabled is visible); CI sets it from the secret,
    so the gate is real there. Scoped to the image's own files (same set as L040), so
    legacy repo-root scripts that predate this rule don't fail CI. The prod namespace is
    deliberately NOT matched (it's the public product)."""
    if img.cls == "base":
        return
    if img.name in _L041_GRANDFATHERED:
        return
    ns = os.environ.get("DOCKERHUB_NAMESPACE_STAGING", "").strip()
    if not ns:
        yield Finding("L041", WARN, img.name, "-",
                      "L041 not enforced: DOCKERHUB_NAMESPACE_STAGING unset (CI sets it from the secret)")
        return
    pat = re.compile(r"(?<![\w./-])" + re.escape(ns) + r"/")
    files = _image_files(img, repo)
    for p in files:
        if not p.is_file():
            continue
        try:
            t = p.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        if pat.search(t):
            try:
                rel = str(p.relative_to(img.dir))
            except ValueError:
                rel = str(p.name)
            yield Finding("L041", ERROR, img.name, rel,
                          "hardcoded staging namespace — reference ${{ secrets.DOCKERHUB_NAMESPACE_STAGING }} "
                          "/ $DOCKERHUB_NAMESPACE_STAGING instead")


def _is_number(v) -> bool:
    """True if v is a usable numeric floor (not a bool, not None, not unparseable)."""
    if isinstance(v, bool) or v is None:
        return False
    if isinstance(v, (int, float)):
        return True
    if isinstance(v, str):
        try:
            float(v)
            return True
        except ValueError:
            return False
    return False


def _has_compute_cap_floor(entry) -> bool:
    """True if a parsed template entry declares a *usable* compute_cap floor.

    The value must be parseable as a number — a key-only ``{compute_cap: {gte: null}}``
    or a non-numeric value passes neither this check nor the tester's
    ``_required_floor``, so it must NOT satisfy L050 (else it lints clean but
    drives selection into the floor-less fallback). Accepts ``{gte|gt|eq: N}`` or a
    bare scalar ``{compute_cap: N}`` (mirrors test_template._required_floor).
    """
    if not isinstance(entry, dict):
        return False
    ef = entry.get("extra_filters")
    if not isinstance(ef, dict):
        return False
    spec = ef.get("compute_cap")
    if isinstance(spec, dict):
        return any(op in spec and _is_number(spec[op]) for op in ("gte", "gt", "eq"))
    return _is_number(spec)


def check_template_floor(img: Image, repo: Path) -> Iterable[Finding]:
    """L050 — a shipped template.yml must declare a compute_cap floor (ADR 0005).

    The live-GPU QA gate selects the smallest viable box at or above the template's
    compute_cap floor; without one there is nothing to select against (selection
    would fall back to a random GPU generation). Only fires for images that ship a
    ``templates/`` dir — not every image has one.

    Applies to the base image too (ADR 0019): base gained its own QA template, and
    the floor rule is exactly as load-bearing there. Base's ``img.dir`` is the repo
    root and the scan is rooted at ``<img.dir>/templates``, so this picks up
    ``templates/base-qa/`` and nothing else.
    """
    tdir = img.dir / "templates"
    if not tdir.is_dir():
        return
    import yaml  # lazy: only template-bearing images need the YAML dep
    for tpl in sorted(tdir.rglob("template.yml")):
        try:
            rel = str(tpl.relative_to(img.dir))
        except ValueError:
            rel = tpl.name
        try:
            data = yaml.safe_load(tpl.read_text(encoding="utf-8", errors="replace"))
        except Exception as e:
            yield Finding("L050", ERROR, img.name, rel, f"template.yml is not valid YAML: {e}")
            continue
        entries = data if isinstance(data, list) else [data]
        for entry in entries:
            if not _has_compute_cap_floor(entry):
                yield Finding("L050", ERROR, img.name, rel,
                              "must declare a compute_cap floor in extra_filters "
                              "(e.g. extra_filters: {compute_cap: {gte: 700}}) — ADR 0005")
                break  # one finding per file is enough


_VALID_VRAM_KEYS = ("gpu_ram", "gpu_total_ram")
_VRAM_TYPO_KEYS = ("vram", "gpu_vram", "gpu_mem", "gpu_memory", "gpu_ram_gb",
                   "gpu_ram_mb", "gpu_ram_total", "total_ram", "min_vram")


def _vram_findings(entry, img_name: str, rel: str) -> Iterable[Finding]:
    if not isinstance(entry, dict):
        return
    ef = entry.get("extra_filters")
    if not isinstance(ef, dict):
        return
    for bad in _VRAM_TYPO_KEYS:
        if bad in ef:
            yield Finding("L054", ERROR, img_name, rel,
                          f"extra_filters.{bad} is not a Vast filter — a VRAM floor is "
                          f"`gpu_ram` (per-GPU MB) or `gpu_total_ram` (total MB)")
    for key in _VALID_VRAM_KEYS:
        if key not in ef:
            continue
        spec = ef[key]
        ok = (isinstance(spec, dict) and any(op in spec and _is_number(spec[op])
                                             for op in ("gte", "gt", "eq"))) or _is_number(spec)
        if not ok:
            yield Finding("L054", ERROR, img_name, rel,
                          f"extra_filters.{key} needs a numeric floor (MB), e.g. "
                          f"{{{key}: {{gte: 24000}}}} — a key-only floor selects nothing")


def check_template_vram(img: Image, repo: Path) -> Iterable[Finding]:
    """L054 — a template's VRAM floor, IF present, must use a valid key (gpu_ram / gpu_total_ram,
    in MB) with a numeric value. Presence is OPTIONAL and by judgment: a single-fixed-model image
    SHOULD set it sized to its model; a model-agnostic host leaves it unset and the qa gate
    supplies a floor at rent time (ADR 0010 amendment). The linter validates FORMAT only — a
    misspelled key or a key-only floor lints falsely clean but selects nothing at rent time.

    Applies to the base image too (ADR 0019) — see the note in check_template_floor.
    """
    tdir = img.dir / "templates"
    if not tdir.is_dir():
        return
    import yaml  # lazy — only template-bearing images
    for tpl in sorted(tdir.rglob("template.yml")):
        try:
            rel = str(tpl.relative_to(img.dir))
        except ValueError:
            rel = tpl.name
        try:
            data = yaml.safe_load(tpl.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue                       # invalid YAML is L050's report, not ours
        for entry in (data if isinstance(data, list) else [data]):
            yield from _vram_findings(entry, img.name, rel)


# Tests a gating QA template must demand actually ran. The GPU trio is the case that
# motivated the rule: all three open with `has_gpu || test_skip`, so on a box whose
# driver or CUDA userland never came up they skip, the suite reports green, and the
# gate certifies an image it never exercised.
_REQUIRED_GPU_TESTS = ("base/60-gpu-cuda", "base/61-cuda-compute", "base/62-gpu-libraries")


_TEMPLATE_DIR_REF = re.compile(r"^\s*template_dir:\s*(\S+)\s*$", re.M)


def _gating_template_dirs(repo: Path) -> set[str]:
    """Repo-relative template dirs that a live-GPU QA gate actually boots.

    A template is GATING iff some workflow hands it to `qa-gate.yml` as
    `template_dir:`. That is the definition, not a naming convention, and it is why
    this reads the workflows instead of matching `*-qa`: the generator wires the
    gate at `templates/default` (ADR 0010/0011 — the template users launch IS the
    template QA boots), so a name-based rule would exempt precisely the images that
    have no separate QA template.

    Read as text, not YAML: every caller writes a plain literal here, and a
    `${{ }}` expression could not be resolved at lint time anyway — those are
    skipped rather than guessed at.
    """
    wfdir = repo / ".github" / "workflows"
    dirs: set[str] = set()
    if not wfdir.is_dir():
        return dirs
    for wf in sorted(wfdir.iterdir()):
        if wf.suffix not in (".yml", ".yaml") or not wf.is_file():
            continue
        try:
            text = wf.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for m in _TEMPLATE_DIR_REF.finditer(text):
            val = m.group(1).strip().strip("'\"")
            if "${{" in val or not val:
                continue
            dirs.add(val.rstrip("/"))
    return dirs


def check_template_require_pass(img: Image, repo: Path) -> Iterable[Finding]:
    """L057 — a gating QA template declares env.INSTANCE_TEST_REQUIRE_PASS (ADR 0019).

    Scope is the gate wiring, not the image class. This was base-only from ADR 0019
    until 2026-08-21, on the stated grounds that widening it had to re-validate two
    live, currently-passing gates rather than turn them red from a linter. ADR 0031
    is that re-validation: vllm-qa and comfyui-qa now carry the declaration and the
    callers pass the matching `require_tests`, so the exemption is spent.

    Format only: this asserts the declaration exists and covers the GPU trio. Whether
    the tests then pass is the runner's job (INSTANCE_TEST_REQUIRE_PASS) and CI's
    (qa_verdict) — the two enforcement layers this declaration feeds.
    """
    tdir = img.dir / "templates"
    if not tdir.is_dir():
        return
    gating = _gating_template_dirs(repo)
    if not gating:
        return
    import yaml  # lazy — only template-bearing images
    for tpl in sorted(tdir.rglob("template.yml")):
        try:
            reldir = str(tpl.parent.relative_to(repo))
        except ValueError:
            continue
        if reldir not in gating:
            continue        # not wired into a gate — it certifies nothing, so it owes nothing
        try:
            rel = str(tpl.relative_to(img.dir))
        except ValueError:
            rel = tpl.name
        try:
            data = yaml.safe_load(tpl.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue                       # invalid YAML is L050's report, not ours
        for entry in (data if isinstance(data, list) else [data]):
            if not isinstance(entry, dict):
                continue
            env = entry.get("env")
            declared = env.get("INSTANCE_TEST_REQUIRE_PASS", "") if isinstance(env, dict) else ""
            names = set(str(declared).replace(",", " ").split())
            if not names:
                yield Finding("L057", ERROR, img.name, rel,
                              "no env.INSTANCE_TEST_REQUIRE_PASS — a self-skipping test would "
                              "report the suite green and the gate would certify an untested image")
                continue
            missing = [t for t in _REQUIRED_GPU_TESTS if t not in names]
            if missing:
                yield Finding("L057", ERROR, img.name, rel,
                              "env.INSTANCE_TEST_REQUIRE_PASS omits " + ", ".join(missing) +
                              " — these skip themselves when the GPU/driver is unavailable")


def _own_test_prefixes(img: Image) -> list[str]:
    """Test-name prefixes for the suites THIS image ships.

    A suite dir is a subdirectory of the image's `ROOT/opt/instance-tools/tests/`
    holding at least one `NN-*.sh`. That excludes `exposure-allowlist/`, which sits
    beside the suites and holds `.conf` data, without needing a name blocklist.

    The prefix is the name the RUNNER uses, which is not always the directory name:
    derivatives store `vllm.d/` on disk and report `vllm.d/10-vllm-serving`, while
    base stores and reports `base/`. Both are returned verbatim as they appear on
    disk, because that is what the runner emits.
    """
    # EVERY overlay the image ships, not just ROOT. aio-studio is a two-STAGE build:
    # Dockerfile.base copies ROOT_BASE (the cached base layer) and Dockerfile copies
    # ROOT on top, so a suite living in ROOT_BASE ships in BOTH images and is as much
    # this image's own as anything in ROOT. Scanning ROOT alone made L072 report that
    # the base's QA template "names no test from this image's own suite" while it was
    # naming two of them. Generalised by glob rather than by hardcoding ROOT_BASE, so a
    # future second overlay is not a second silent gap.
    out = []
    for overlay in sorted(img.dir.glob("ROOT*")):
        tests = overlay / "opt/instance-tools/tests"
        if not tests.is_dir():
            continue
        for sub in sorted(tests.iterdir()):
            if sub.is_dir() and any(re.match(r"\d+-.*\.sh$", f.name) for f in sub.iterdir() if f.is_file()):
                if sub.name not in out:
                    out.append(sub.name)
    return sorted(out)


def _serverless_gate_callers(repo: Path) -> dict[str, int]:
    """{repo-relative template dir: worker port} for every gate that turns serverless ON.

    Parsed from the workflow YAML rather than grepped: the pair that matters is
    (template_dir, extra_env) on the SAME job, and a regex over the file cannot tell
    which `extra_env` belongs to which caller when a workflow has more than one — and
    build-vllm.yml has exactly that, a standard `qa` and a `qa-serverless`.
    """
    out: dict[str, int] = {}
    wfdir = repo / ".github" / "workflows"
    if not wfdir.is_dir():
        return out
    import yaml  # lazy
    for wf in sorted(wfdir.iterdir()):
        if wf.suffix not in (".yml", ".yaml") or not wf.is_file():
            continue
        try:
            data = yaml.safe_load(wf.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        for job in (data.get("jobs") or {}).values():
            if not isinstance(job, dict):
                continue
            if not str(job.get("uses", "")).endswith("qa-gate.yml"):
                continue
            with_ = job.get("with")
            if not isinstance(with_, dict):
                continue
            tdir = str(with_.get("template_dir", "")).strip().rstrip("/")
            env = str(with_.get("extra_env", "") or "")
            if not tdir or "${{" in tdir:
                continue
            pairs = dict(
                ln.split("=", 1) for ln in env.splitlines()
                if "=" in ln and not ln.lstrip().startswith("#"))
            # A cell turns serverless ON two ways now (ADR 0034), and this must mirror
            # the IMAGE's activation rule or the rule silently stops covering cells that
            # exercise the inferred path — which is exactly what would happen if a caller
            # swapped SERVERLESS=true for the autoscaler signals.
            _sl = pairs.get("SERVERLESS", "").strip().lower()
            if _sl == "false":
                continue                       # explicit off beats everything
            _inferred = bool(pairs.get("MASTER_TOKEN", "").strip()
                             and pairs.get("REPORT_ADDR", "").strip())
            if _sl != "true" and not _inferred:
                continue
            # A cell that explicitly skips the worker does not need the port. The rule's
            # whole rationale is that the pyworker SDK looks up VAST_TCP_PORT_3000
            # unguarded; with no worker there is nothing to look it up. Base's detection
            # cell is the case: it exercises the mode switch on an image with no engine.
            if pairs.get("SUPERVISOR_SKIP_PYWORKER", "").strip().lower() == "true":
                continue
            try:
                port = int(pairs.get("WORKER_PORT", "3000").strip())
            except ValueError:
                port = 3000
            out[tdir] = port
    return out


def _internal_ports(img: Image) -> dict[int, str]:
    """Ports this image declares `internal` -> the fragment line that declares them.

    Literals and `range:` only. An `env:` spec cannot be resolved without an
    instance, so it is skipped rather than guessed at — this rule reports what it can
    prove and leaves the runtime scan to cover the rest.
    """
    out: dict[int, str] = {}
    d = img.root / "opt/instance-tools/tests/exposure-allowlist"
    if not d.is_dir():
        return out
    for conf in sorted(d.glob("*.conf")):
        for lineno, raw in enumerate(conf.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            parts = line.split(None, 2)
            if len(parts) < 2 or parts[1] != "internal" or "/" not in parts[0]:
                continue
            spec, _, proto = parts[0].rpartition("/")
            src = f"{conf.name}:{lineno}"
            if spec.isdigit():
                out[int(spec)] = src
            elif spec.startswith("range:"):
                m = re.fullmatch(r"(\d+)-(\d+)", spec[6:])
                if m and int(m.group(1)) <= int(m.group(2)):
                    for port in range(int(m.group(1)), int(m.group(2)) + 1):
                        out[port] = src
    return out


_L075_REQUIRED_PATH_DIRS = ("/opt/instance-tools/bin", "/opt/sys-venv/shim")


def check_selftest_path_reaches_image_tools(img: Image, repo: Path) -> Iterable[Finding]:
    """L075 — the provisioner selftest's pinned PATH must find the image's own tools."""
    if img.cls != "base":
        return
    f = img.root / "opt/instance-tools/tests/base/13-provisioner-selftest.sh"
    if not f.is_file():
        return
    text = f.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"^_PATH=(\S+)", text, re.M)
    if not m:
        yield Finding("L075", ERROR, img.name,
                      "ROOT/opt/instance-tools/tests/base/13-provisioner-selftest.sh",
                      "no _PATH assignment found — the pinned PATH is the whole point of the "
                      "`env -i` run and cannot be checked if it is not there")
        return
    dirs = set(m.group(1).split(":"))
    missing = [d for d in _L075_REQUIRED_PATH_DIRS if d not in dirs]
    if missing:
        yield Finding("L075", ERROR, img.name,
                      "ROOT/opt/instance-tools/tests/base/13-provisioner-selftest.sh",
                      "_PATH omits " + ", ".join(missing) + " — the provisioner execs "
                      "`supervisorctl` by bare name and supervisor lives in /opt/sys-venv, so "
                      "the call would resolve only by accident of the upstream base image")


def check_no_template_publishes_an_internal_port(img: Image, repo: Path) -> Iterable[Finding]:
    """L074 — a template must not publish a port declared `internal` (ADR 0028)."""
    internal = _internal_ports(img)
    if not internal:
        return
    tdir = img.dir / "templates"
    if not tdir.is_dir():
        return
    import yaml  # lazy
    for tpl in sorted(tdir.rglob("template.yml")):
        try:
            rel = str(tpl.relative_to(img.dir))
        except ValueError:
            rel = tpl.name
        try:
            data = yaml.safe_load(tpl.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
        for entry in (data if isinstance(data, list) else [data]):
            if not isinstance(entry, dict):
                continue
            for spec in (entry.get("ports") or []):
                text = str(spec).strip().strip('"').strip("'")
                # "external:internal", or a bare port. The INTERNAL side is what the
                # service actually binds, and therefore what publication exposes.
                inner = text.split(":")[-1] if ":" in text else text
                if not inner.isdigit():
                    continue
                port = int(inner)
                if port in internal:
                    yield Finding("L074", ERROR, img.name, rel,
                                  f"maps port {port}, which {internal[port]} declares `internal` — "
                                  "that class permits the BIND and never the publication; an "
                                  "internal service has no auth of its own, so publishing it puts "
                                  "it on the internet unauthenticated")


def check_serverless_template_maps_worker_port(img: Image, repo: Path) -> Iterable[Finding]:
    """L073 — a serverless gate's template must map the worker port (ADR 0031)."""
    tdir = img.dir / "templates"
    if not tdir.is_dir():
        return
    gates = _serverless_gate_callers(repo)
    if not gates:
        return
    import yaml  # lazy
    for tpl in sorted(tdir.rglob("template.yml")):
        try:
            reldir = str(tpl.parent.relative_to(repo))
        except ValueError:
            continue
        if reldir not in gates:
            continue
        port = gates[reldir]
        try:
            rel = str(tpl.relative_to(img.dir))
        except ValueError:
            rel = tpl.name
        try:
            data = yaml.safe_load(tpl.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
        for entry in (data if isinstance(data, list) else [data]):
            if not isinstance(entry, dict):
                continue
            ports = entry.get("ports") or []
            mapped = set()
            for spec in ports if isinstance(ports, list) else []:
                # "3000:3000" and a bare "3000" both map the port; take the INTERNAL
                # side, which is what the platform names the variable after.
                text = str(spec).strip().strip('"').strip("'")
                head = text.split(":")[-1] if ":" in text else text
                if head.isdigit():
                    mapped.add(int(head))
            if port not in mapped:
                yield Finding("L073", ERROR, img.name, rel,
                              f"gate sets SERVERLESS=true but the template does not map port {port} — "
                              f"the pyworker SDK looks VAST_TCP_PORT_{port} up unguarded, so the worker "
                              "dies with a KeyError inside Metrics() before it binds or benchmarks. An "
                              "EXPOSE in the image also maps it, but the template must not DEPEND on "
                              "that: an image can drop an EXPOSE without any template noticing")


def check_own_suite_is_required(img: Image, repo: Path) -> Iterable[Finding]:
    """L072 — a gating QA template requires at least one of the image's OWN tests.

    L057 makes the template name the GPU trio, which is inherited from base and is
    the same three names on every image. An engine image that names only those has a
    gate certifying that the box has a working GPU — not that the engine serves.

    Measured on the thing that prompted ADR 0031: `vllm.d/10-vllm-serving.sh` opens
    with `[[ -n "${VLLM_MODEL:-}" ]] || test_skip`, so a template that lost
    `VLLM_MODEL` deletes the entire vLLM assertion set and promotes green — and the
    caller passed no `require_tests` either, so neither enforcement layer noticed.
    ADR 0005 named that file, by name, as the canonical skip-as-pass hole in June
    2026; base and pytorch closed it and vLLM did not.

    Scoped to images that HAVE an own suite: an image whose only tests are base's
    inherits base's coverage and owes nothing extra.
    """
    tdir = img.dir / "templates"
    if not tdir.is_dir():
        return
    prefixes = _own_test_prefixes(img)
    if not prefixes:
        return
    gating = _gating_template_dirs(repo)
    if not gating:
        return
    import yaml  # lazy — only template-bearing images
    for tpl in sorted(tdir.rglob("template.yml")):
        try:
            reldir = str(tpl.parent.relative_to(repo))
        except ValueError:
            continue
        if reldir not in gating:
            continue
        try:
            rel = str(tpl.relative_to(img.dir))
        except ValueError:
            rel = tpl.name
        try:
            data = yaml.safe_load(tpl.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
        for entry in (data if isinstance(data, list) else [data]):
            if not isinstance(entry, dict):
                continue
            env = entry.get("env")
            declared = env.get("INSTANCE_TEST_REQUIRE_PASS", "") if isinstance(env, dict) else ""
            names = str(declared).replace(",", " ").split()
            if not names:
                continue        # L057's report, not ours — one finding per defect
            if any(n.split("/")[0] in prefixes for n in names):
                continue
            yield Finding("L072", ERROR, img.name, rel,
                          "env.INSTANCE_TEST_REQUIRE_PASS names no test from this image's own "
                          "suite (" + ", ".join(prefixes) + ") — the GPU trio is inherited from "
                          "base, so the gate certifies the BOX and the app suite could self-skip "
                          "or vanish entirely and still promote green")



def _has_failure_path(text: str) -> bool:
    """True if the script can actually FAIL, not merely mention failing.

    Counts invocations at a command position only. A bare mention does not count
    — `62-gpu-libraries.sh` carried the comment

        # FAILURES and fail_later/report_failures come from lib.sh

    and no call, so any rule matching the substring would have been satisfied by
    the comment describing the machinery the file never used. Same trap L056
    documents for the libggml-cuda assertion.
    """
    for raw in text.splitlines():
        line = _strip_comment(raw)
        for fn in ("test_fail", "fail_later"):
            if _line_calls(line, fn):
                return True
    return False


def check_instance_tests_executable(img: Image, repo: Path) -> Iterable[Finding]:
    """L065 — a shipped instance test must be executable.

    `runner.sh` discovers with `find "${TESTS_DIR}/base" -name '*.sh' -executable`,
    and the Dockerfile ships the overlay with a bare `COPY ./ROOT/ /`, which
    preserves mode. So a test committed 0644 is not collected — and unlike a
    skip or a missing required test, it produces NO output whatsoever. It does
    not appear in the run, in the counts, or in the results JSON. The only way
    to notice is to compare a directory listing against the collected list.

    That is not hypothetical: `base/11-instance-metadata.sh` and
    `base/12-provisioning.sh` were 0644 from their introducing commit and had
    never executed. Two consequences ran unnoticed for the whole of that period —
    `lib.sh`'s `instance_field()` reads a metadata file only test 11 writes, so it
    could only ever have returned empty (it has no callers today, which is the
    only reason nothing broke); and `runner.sh`'s
    "no blind provisioning wait — 12-provisioning.sh handles monitoring" was
    false, so tests that document themselves as running after provisioning were
    racing it.

    Repo-level (like L060/L061): the tests are shipped by whichever image owns
    the overlay, and a mode is a property of the file, not of a build.
    """
    if img.cls != "base":
        return
    roots = [repo / "ROOT/opt/instance-tools/tests"]
    roots += sorted((repo / "derivatives").glob("*/ROOT/opt/instance-tools/tests"))
    roots += sorted((repo / "derivatives").glob("*/derivatives/*/ROOT/opt/instance-tools/tests"))
    roots += sorted((repo / "external").glob("*/ROOT/opt/instance-tools/tests"))
    for root in roots:
        if not root.is_dir():
            continue
        for sh in sorted(root.rglob("*.sh")):
            # lib.sh is SOURCED by every test, never executed. runner.sh is
            # executed and is deliberately NOT exempt: exempting the whole tests
            # root (the first version of this rule) would have left the one file
            # whose losing +x disables the entire suite ungated.
            if sh.name == "lib.sh":
                continue
            if not (sh.stat().st_mode & 0o111):
                try:
                    rel = str(sh.relative_to(repo))
                except ValueError:
                    rel = sh.name
                yield Finding("L065", ERROR, img.name, rel,
                              "instance test is not executable (chmod +x) — runner.sh "
                              "collects with `find -executable`, so it would never run "
                              "and would report nothing at all")


def check_required_tests_can_fail(img: Image, repo: Path) -> Iterable[Finding]:
    """L059 — a test named in INSTANCE_TEST_REQUIRE_PASS must be able to fail.

    L057 makes a gating template NAME the tests that must pass. This closes the
    next hole down: a named test that contains no failure path at all reports
    `passed` on every box, so requiring it asserts nothing beyond the fact that
    the script ran to its `test_pass`. The gate then reads as coverage while
    certifying nothing — the same skip-as-pass shape as an unnamed self-skipping
    test, one level lower and harder to see (ADR 0019).

    Not hypothetical: `base/62-gpu-libraries.sh` was named in base-qa's
    require-pass set while every one of its branches was an `echo`/`WARN`. Under
    the gate it asserted exactly `has_gpu`, which 60 and 61 already assert.

    Scoped to base, following L057's precedent: comfyui-qa and vllm-qa are live
    gates, and turning them red from a linter rule is a separate change that must
    re-validate each first.

    Deliberately weak by design: this asserts a failure path EXISTS, not that it
    is a good one. A test that can fail for the wrong reasons is a review problem;
    a test that cannot fail at all is a structural one, and only the second is
    decidable by reading the file.
    """
    if img.cls != "base":
        return
    tdir = img.dir / "templates"
    if not tdir.is_dir():
        return
    import yaml  # lazy — only template-bearing images
    # A required test may live in the base overlay OR in a derivative's own tests
    # dir. Looking only in ROOT/ would silently skip every derivative test — the
    # rule would report clean precisely where the newest tests are.
    # `**` and external/, not `derivatives/*`: the old glob reached exactly one
    # level, so it missed BOTH nested derivatives
    # (derivatives/pytorch/derivatives/comfyui) and every external image
    # (external/vllm). L059 therefore reported clean on `vllm.d/10-vllm-serving`
    # by failing to find it — the rule was silent precisely where ADR 0031 found
    # the hole.
    test_roots = [repo / "ROOT/opt/instance-tools/tests"]
    test_roots += sorted(repo.glob("derivatives/**/ROOT/opt/instance-tools/tests"))
    test_roots += sorted(repo.glob("external/*/ROOT/opt/instance-tools/tests"))

    def _find(name: str) -> Path | None:
        for root in test_roots:
            p = root / f"{name}.sh"
            if p.is_file():
                return p
            # derivatives name their dir `<img>.d` but declare `<img>/<test>`
            head, _, tail = name.partition("/")
            if tail:
                p = root / f"{head}.d" / f"{tail}.sh"
                if p.is_file():
                    return p
        return None

    for tpl in sorted(tdir.rglob("template.yml")):
        try:
            rel = str(tpl.relative_to(img.dir))
        except ValueError:
            rel = tpl.name
        try:
            data = yaml.safe_load(tpl.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue                       # invalid YAML is L050's report, not ours
        for entry in (data if isinstance(data, list) else [data]):
            if not isinstance(entry, dict):
                continue
            env = entry.get("env")
            declared = env.get("INSTANCE_TEST_REQUIRE_PASS", "") if isinstance(env, dict) else ""
            for name in str(declared).replace(",", " ").split():
                path = _find(name)
                if path is None:
                    # Not resolvable in this repo at all — an external image's
                    # test, or a typo. The runner fails closed on a required test
                    # missing from the image, which is the right layer for that;
                    # this rule only judges files it can actually read.
                    continue
                if not _has_failure_path(path.read_text(encoding="utf-8", errors="replace")):
                    yield Finding("L059", ERROR, img.name, rel,
                                  f"required test {name} contains no test_fail/fail_later "
                                  "call — it cannot fail, so naming it in "
                                  "INSTANCE_TEST_REQUIRE_PASS asserts nothing")


def _line_calls(line: str, fn: str) -> bool:
    """True if `fn` is invoked at a command position on THIS line.

    `{` counts: `finish() { report_failures; test_pass "ok"; }` is a call, and
    omitting it made the rule report a *correct* helper as never calling
    report_failures.

    `)` counts too, for `case` arms — `a) fail_later "x" "y" ;;`. Omitting it did
    worse than miss the call: with no deferring call seen anywhere, the whole
    file was treated as non-deferring and skipped, taking the never-reports check
    with it. A blind spot that silently exempts the file is not a blind spot, it
    is a hole.
    """
    return bool(re.search(rf"(^|[;&|{{()]|\b(?:then|else|do|;)\s)\s*{fn}\b", line))


def _line_calls_unconditionally(line: str, fn: str) -> bool:
    """True if `fn` runs whenever this line is reached.

    `report_failures` only clears a pending failure if it is not itself guarded:
    `[[ -n "$Q" ]] && report_failures` and `... ; then report_failures` run only
    sometimes, so treating them as a clear is how the rule certifies the very bug
    it exists to catch. A statement STARTING with the name is unguarded; one
    reached through `&&`, `||` or `then` is not — so the split is on `;`, `{` and
    `}`, which end a statement, and never on `&&`/`||`, which do not.

    Block structure (a `report_failures` inside an if that may not run) is a
    separate question, handled by the frame stack in _scan_shell_flow.
    """
    for stmt in re.split(r"[;{}]", line):
        if re.match(rf"\s*{fn}\b", stmt):
            return True
    return False


def _blank_quoted(line: str) -> str:
    """Replace quoted spans with spaces, preserving length.

    Structure detection must not read shell keywords out of string literals:
    `grep -qE "a|done"` and `echo "; fi"` are data, not control flow, and a
    close keyword found inside one suppresses a frame that should have been
    pushed. Length is preserved so reported columns stay meaningful.
    """
    out = []
    quote = None
    escaped = False
    for ch in line:
        if quote:
            out.append(" " if ch != quote or escaped else ch)
            if escaped:
                escaped = False
            elif ch == "\\" and quote == '"':
                escaped = True
            elif ch == quote:
                quote = None
                out[-1] = ch
        elif ch in ("'", '"'):
            quote = ch
            out.append(ch)
        else:
            out.append(ch)
    return "".join(out)


def _calls(text: str, fn: str) -> bool:
    """True if `fn` is INVOKED at a command position (not merely mentioned)."""
    for raw in text.splitlines():
        if _line_calls(_strip_comment(raw), fn):
            return True
    return False


# Exits that DISCARD pending deferred failures: both leave the runner with a
# non-failing status (test_pass exits 0, test_skip exits 77), so reaching either
# with a recorded failure throws it away. test_fail is not here — it exits
# non-zero, so the failure is not lost.
_DISCARDING_EXITS = ("test_pass", "test_skip")
_DEFERRING_CALLS = ("fail_later", "http_check")

_FN_DEF = re.compile(r"^\s*(?:function\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*\(\s*\)\s*\{")
_BLOCK_OPEN = re.compile(r"^\s*(if|for|while|until|case)\b")
_BLOCK_CLOSE = re.compile(r"^\s*(fi|done|esac)\b")
# `elif` restarts an alternative but does NOT mean the chain is exhaustive —
# an if/elif with no else can fall through all of them, so only a literal `else`
# may suppress the fall-through arm at close.
_BLOCK_ALT = re.compile(r"^\s*(else|elif)\b")
_BLOCK_ELSE = re.compile(r"^\s*else\b")
# A block that opens and closes on ONE line (`if Z; then fin; fi`) is a statement,
# not a frame. Pushing a frame for it leaks: nothing ever pops it, so every later
# close pops the wrong frame and the merge is silently wrong from there on.
#
# Anchored to a real statement boundary — `;`, `&&`, `||` or line start. A bare
# `|` must NOT count: `grep -qE "a|done"` contains `|done`, and treating that as
# a close suppressed the frame push for the whole block, making every conditional
# inside it read as unconditional. That turned this fix into the very
# false-negative L062 exists to prevent.
_BLOCK_CLOSE_ANYWHERE = re.compile(r"(^|;|&&|\|\|)\s*(fi|done|esac)\b")


def _walk(lines, pending, fns):
    """Frame-aware walk over a list of already-stripped shell lines.

    Shared by the file-level scan and by function-body analysis so a guard
    closed at one level cannot stay open at the other — which is exactly how the
    guarded-helper hole survived being fixed at the call site.

    Returns (first-bad-exit-index, ever_deferred, ever_reported, pending-at-end).
    The index is 1-based into `lines`, so a caller passing a filtered list must
    map it back to the real file line itself.
    """
    ever_deferred = False
    ever_reported = False
    stack: list[dict] = []
    bad_exit = None

    for n, line in enumerate(lines, 1):
        if _BLOCK_CLOSE.match(line) and stack:
            frame = stack.pop()
            frame["arms"].append(pending)
            if not frame["has_else"]:
                frame["arms"].append(frame["entry"])
            pending = any(frame["arms"])
            continue
        if _BLOCK_ALT.match(line) and stack:
            stack[-1]["arms"].append(pending)
            # Only a literal `else` makes the chain exhaustive. An `elif` with no
            # `else` after it can fall through every arm, so the entry state must
            # still be merged at close.
            if _BLOCK_ELSE.match(line):
                stack[-1]["has_else"] = True
            pending = stack[-1]["entry"]
            # `elif cond; then` may itself call things; fall through to the
            # call handling below rather than `continue`.
        elif _BLOCK_OPEN.match(line) and not _BLOCK_CLOSE_ANYWHERE.search(line):
            stack.append({"entry": pending, "arms": [], "has_else": False})

        for name, info in fns.items():
            if not _line_calls(line, name):
                continue
            if info["defers"]:
                pending = True
                ever_deferred = True
            # A helper only CLEARS when the call itself is unguarded — the same
            # rule as an inline report_failures. `if Z; then fin; fi` runs `fin`
            # only sometimes, so it cannot be trusted to have reported.
            if info["clears"] and _line_calls_unconditionally(line, name):
                ever_reported = True
                pending = False
            elif info["reports"]:
                # It reports, but not in a way that can be trusted to have run —
                # enough to satisfy "this file does call report_failures", not
                # enough to clear.
                ever_reported = True
            if info["exits"] and pending and bad_exit is None:
                bad_exit = n
            elif info["exits_dirty"] and info["defers"] and bad_exit is None:
                # The helper discards its OWN deferred failure, regardless of
                # what was pending at the call site.
                bad_exit = n

        if any(_line_calls(line, d) for d in _DEFERRING_CALLS):
            pending = True
            ever_deferred = True
        if _line_calls(line, "report_failures"):
            ever_reported = True
            if _line_calls_unconditionally(line, "report_failures"):
                pending = False
        if pending and bad_exit is None and any(
            _line_calls(line, e) for e in _DISCARDING_EXITS
        ):
            bad_exit = n

    return bad_exit, ever_deferred, ever_reported, pending


def _scan_shell_flow(text: str):
    """Walk a shell test, tracking whether a deferred failure is pending.

    Returns (line-number-of-first-discarding-exit-while-pending, ever_deferred,
    ever_reported).

    This is a control-flow approximation, not a bash parser, and it is
    deliberately asymmetric: it is CONSERVATIVE about what clears a pending
    failure (only an unguarded `report_failures`) and GENEROUS about what
    defers one (any branch that could run). The alternative — a linear walk —
    got both directions wrong: a `report_failures` inside an untaken `if`
    cleared the state for the rest of the file (the rule certifying its own
    bug), while a `test_pass` in the `else` arm of the branch that deferred was
    reported as a defect on correct code.

    Branch handling: entering `if`/`for`/`while`/`case` snapshots the pending
    state; `else`/`elif` restarts the alternative from that snapshot; closing
    merges every arm by OR, including the fall-through arm when there is no
    `else` (a loop body or an unelsed `if` may not run at all).

    Function bodies are analysed by the SAME walk and their effect applied at
    the CALL site, so `finish() { report_failures; test_pass "ok"; }` reads as
    "clears, then exits" wherever `finish` is invoked — while
    `fin() { if x; then report_failures; fi; }` does not clear, because the
    frame merge inside the body says it might not have run. Analysing bodies
    with a flat presence scan left exactly that hole one level down from the
    call-site guard.

    Known limit: a `fail_later` inside a subshell or a pipeline loses its record
    at RUNTIME (the array is written in a child), which this cannot see — that
    is a different defect needing a different check.
    """
    lines = [_blank_quoted(_strip_comment(raw)) for raw in text.splitlines()]

    # Pass 1: function bodies. Brace-depth counted from the definition line.
    fns: dict[str, dict] = {}
    body_lines: set[int] = set()
    i = 0
    while i < len(lines):
        m = _FN_DEF.match(lines[i])
        if not m:
            i += 1
            continue
        # End the body at a closing brace in column 0 (house style, and what
        # every shipped test uses) OR when brace depth returns to zero,
        # whichever comes first. Either alone is brittle: an indented `}` never
        # matches the first, and an unbalanced brace inside a string or regex
        # (`grep -E '[{]'`) breaks the second — and a body that never ends
        # swallows the rest of the file, taking its report_failures with it.
        depth = lines[i].count("{") - lines[i].count("}")
        body = [lines[i]]
        body_lines.add(i)
        j = i
        while depth > 0 and j + 1 < len(lines):
            j += 1
            body.append(lines[j])
            body_lines.add(j)
            if lines[j].startswith("}"):
                break
            depth += lines[j].count("{") - lines[j].count("}")
        # The body goes through the same walk, twice, because two different
        # questions are being asked and each needs its own starting state:
        #   * seeded PENDING, does the body clear it? Only an unconditional
        #     report does; a report inside an unelsed `if` leaves the merge
        #     pending, which is the correct answer.
        #   * seeded CLEAN, does the body reach a discarding exit with its own
        #     deferral outstanding? That is a defect wherever it is called.
        # Order matters for both, which a presence scan cannot express:
        # `bad() { fail_later x y; test_pass ok; report_failures; }` contains a
        # report but discards the failure before reaching it.
        _, _, _, pending_after = _walk(body, True, fns)
        dirty_exit, body_defers, body_reports, _ = _walk(body, False, fns)
        fns[m.group(1)] = {
            "clears": not pending_after,
            "reports": body_reports,
            "exits": any(_line_calls(b, e) for b in body for e in _DISCARDING_EXITS),
            "exits_dirty": dirty_exit is not None,
            "defers": body_defers,
        }
        i = j + 1

    # Function bodies are analysed above and skipped here, so the walk sees only
    # top-level flow. Real file line numbers are carried alongside, because a
    # finding that points at the wrong line is a finding nobody can act on.
    outer, outer_lineno = [], []
    for k, ln in enumerate(lines):
        if k not in body_lines:
            outer.append(ln)
            outer_lineno.append(k + 1)
    bad_exit, ever_deferred, ever_reported, _ = _walk(outer, False, fns)
    if bad_exit is not None:
        bad_exit = outer_lineno[bad_exit - 1]
    return bad_exit, ever_deferred, ever_reported


_SMI_TEXT_PARSE = re.compile(r"CUDA[A-Za-z ]*Version[:\\]")

def _strip_comment(line: str) -> str:
    """Drop a trailing shell comment without mangling code.

    Splitting on the first `#` is wrong often enough to matter: it truncates
    `${varname#"${prefix}"}` mid-expansion (which unbalanced the brace count in
    26-caddy-auth.sh and swallowed the rest of the file, hiding its
    report_failures) and `sed 's#a#b#'`. In bash a `#` starts a comment only at
    the start of a word and only outside quotes.
    """
    out: list[str] = []
    quote = None
    escaped = False
    for ch in line:
        if quote:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\" and quote == '"':
                escaped = True
            elif ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
            out.append(ch)
        elif ch == "#" and (not out or out[-1] in " \t"):
            break
        else:
            out.append(ch)
    return "".join(out)


_CUDA_HELPER = "cuda-driver-version"
# `LD_LIBRARY_PATH=<anything> ... cuda-driver-version` — the fail-open wrapper.
_LDPATH_PROBE = re.compile(r"LD_LIBRARY_PATH=.*" + _CUDA_HELPER)
# A hand-rolled hunt for the driver library, which only ever feeds such a wrapper.
# The exact SONAME, deliberately: probing for `libcuda.so.*` is how a script asks
# "are there compat libs in this directory" — a legitimate, different question
# that 05-configure-cuda.sh and base/60-gpu-cuda both ask.
_LIBCUDA_SEARCH = re.compile(r"\b(?:find|ls|compgen|glob|rglob|iglob)\b[^\n]*libcuda\.so\.1\b")

_CERT_HELPER = "cert-usable"

# RSA-only validity checks, in three spellings. `openssl rsa` cannot load an EC
# key at all, so -check on it rejects correct keys. `-modulus` is the other half
# of the classic matching idiom and exists only for RSA — on the CERT side it is
# spelled `openssl x509 -modulus`, with no `rsa` token anywhere, so a pattern
# keyed on the subcommand exempts exactly half of the idiom it targets. And
# `openssl rsa -in K -noout` is the same RSA-only load with no flag at all,
# unless it is producing output, in which case it is a conversion and legitimate.
#
# The `rsa` token lookahead REFUSES a following `:` as well as `[\w-]`, so
# `openssl req -newkey rsa:2048 ... -noout` — the textbook key-generation idiom,
# which pairs `rsa:` with `-noout` to suppress the CSR — is not read as the
# RSA-only `openssl rsa` subcommand. Without the `:` the baseline was clean only
# because the one shipped call site happened to also carry `-out`.
#
# `.` rather than `[^\n]` throughout, because these are matched against JOINED
# windows as well as single lines — see _logical_windows.
_OPENSSL_RSA_ONLY = re.compile(
    r"\bopenssl\b(?:(?!\bopenssl\b).)*?(?:"
    r"(?<![\w-])rsa(?![\w:-])(?:(?!\bopenssl\b).)*?(?<![\w-])-check(?![\w-])"
    r"|(?<![\w-])-modulus(?![\w-])"
    r")",
    re.S,
)
_OPENSSL_RSA_NOOUT = re.compile(
    r"\bopenssl\b(?:(?!\bopenssl\b).)*?(?<![\w-])rsa(?![\w:-])"
    r"(?:(?!\bopenssl\b).)*?(?<![\w-])-noout(?![\w-])",
    re.S,
)
_OPENSSL_PRODUCES_OUTPUT = re.compile(r"(?<![\w-])-(?:pubout|out|outform|text)(?![\w-])")

# Narrow deliberately: piping a PUBLIC KEY out of openssl into a digest, which is
# the shape in which an empty result stops looking empty. Hashing a whole cert for
# a fingerprint is a different, legitimate thing and is not matched.
_PUBKEY_DIGEST = re.compile(
    r"\bopenssl\b.*?(?:-pubkey|-pubout|-pubin|-modulus).*?\|.*?"
    r"\b(?:sha\d+sum|md5sum|cksum)\b",
    re.S,
)

# How many lines to fold into each window (the line itself plus _WINDOW-1 that
# follow it). The portal's call is a Python argv list, and any formatter that
# wraps it splits `openssl`/`rsa` from `-check` across lines — which made the
# single-line regexes exempt the one caller that gates Caddy's TLS listener,
# while the mutation test kept passing because it only ever mutated to the
# one-line form.
#
# It must be wide enough for the shape a magic trailing comma FORCES: ruff and
# black explode a 6-element list to one element per line, so `"openssl"` and
# `"-check"` land five lines apart. A window of 4 caught a hand-wrapped
# two-per-line form and MISSED that one-per-line explosion (pinned by
# test_L066_a_one_element_per_line_argv_does_not_escape). Widened to cover it;
# the alternation refuses to span a second `openssl`, so the join cannot stitch
# two independent openssl statements into one match even at this width.
_WINDOW = 7


def _py_prose_lines(path: Path) -> set[int]:
    """Line numbers occupied by Python DOCSTRINGS (and bare string statements).

    `_shipped_scripts` strips `#` comments, which is all a shell script needs.
    Python keeps its prose in string literals, and the window join above makes
    that prose dangerous: an explanatory docstring saying the old code used
    "`openssl rsa` … its `-check` flag" across two lines becomes a match. That
    is not hypothetical — it fired on the very docstring explaining this rule.

    Blanking ALL string literals would be the obvious move and is wrong: the
    portal's offending call IS a list of string literals (`["openssl", "rsa", …]`),
    so that would exempt the one site with the worst blast radius. Docstrings and
    bare string statements are prose by construction and are never an argv, so
    only those are dropped.
    """
    if path.suffix != ".py":
        return set()
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (SyntaxError, ValueError, OSError):
        return set()                           # not our business to diagnose
    out: set[int] = set()
    for node in ast.walk(tree):
        if (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)):
            out.update(range(node.lineno, (node.end_lineno or node.lineno) + 1))
    return out


def _logical_windows(lines):
    """Yield (start_lineno, text, covered_linenos) for each line and for each
    short join of it with the lines that follow, so a statement broken across
    lines is still one string.

    `covered_linenos` is every source line the window folded in, so a caller can
    mark the WHOLE matched statement as seen — deduping on the start line alone
    reports the same offending statement once per overlapping window that reaches
    it, one of them pointing at a bare `[`."""
    for i, (n, line) in enumerate(lines):
        covered = [n]
        yield n, line, list(covered)
        joined = line
        for m, nxt in lines[i + 1:i + _WINDOW]:
            joined = f"{joined} {nxt.strip()}"
            covered.append(m)
            yield n, joined, list(covered)


def _shipped_scripts(repo: Path):
    """Yield (path, repo-relative-path, [(lineno, code-without-comment)]) for
    every script that ships INSIDE an image.

    Extension is not the boundary: 10 of the 12 tools in
    ROOT/opt/instance-tools/bin are extensionless by convention, including the
    CUDA helper itself, so an `*.sh`/`*.py` glob silently exempts the directory
    most likely to re-introduce these bugs. Derivative and external overlays
    ship into images too and are included for the same reason.
    """
    roots = [repo / "ROOT", repo / "portal-aio"]
    roots += sorted((repo / "derivatives").glob("*/ROOT"))
    roots += sorted((repo / "derivatives").glob("*/derivatives/*/ROOT"))
    roots += sorted((repo / "external").glob("*/ROOT"))
    for root in roots:
        if not root.is_dir():
            continue
        for f in sorted(root.rglob("*")):
            if not f.is_file() or f.is_symlink():
                continue
            try:
                text = f.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue                       # binary or unreadable: not a script
            if f.suffix not in (".sh", ".py") and not text.startswith("#!"):
                continue
            lines = [(n, _strip_comment(raw))
                     for n, raw in enumerate(text.splitlines(), 1)]
            try:
                rel = str(f.relative_to(repo))
            except ValueError:
                rel = f.name
            yield f, rel, lines


def check_fail_later_is_reported(img: Image, repo: Path) -> Iterable[Finding]:
    """L062 — a test that defers a failure must also report it.

    `fail_later` only RECORDS a failure; `report_failures` is what turns the
    record into a failing test. Without it the test prints `FAIL: ...` and then
    exits 0 via `test_pass`, so the suite goes green with a visible failure in
    the log — the skip-as-pass shape the gate exists to close, wearing a
    different hat.

    Found the honest way: adding the CUDA-libpath check to base/60-gpu-cuda with
    `fail_later` produced exactly that. It printed FAIL and passed. Only running
    it caught that; reading it did not.

    Scoped to base, following L057/L059. Every image's tests are read from the
    base overlay plus any derivative tests dir, and the check runs once per
    repo rather than per template — a shipped test is wrong regardless of which
    template happens to name it.
    """
    if img.cls != "base":
        return
    roots = [repo / "ROOT/opt/instance-tools/tests"]
    roots += sorted((repo / "derivatives").glob("*/ROOT/opt/instance-tools/tests"))
    for root in roots:
        if not root.is_dir():
            continue
        for sub in sorted(root.iterdir()):
            if not sub.is_dir() or (sub.name != "base" and not sub.name.endswith(".d")):
                continue
            for f in sorted(sub.glob("*.sh")):
                text = f.read_text(encoding="utf-8", errors="replace")
                # ORDER MATTERS, not mere presence. `report_failures` somewhere in
                # the file is not enough: an EARLIER test_pass/test_skip exits
                # without failing and throws the deferred failures away. That is
                # not hypothetical — the driver-version assertion added to
                # base/60-gpu-cuda was discarded on its "no CUDA toolkit installed"
                # early exit while this rule, in its presence-only form, certified
                # the file as compliant.
                #
                # http_check (lib.sh) calls fail_later INTERNALLY, so a test using
                # only http_check defers failures without ever naming fail_later.
                # Gating on the literal name alone would let the most common
                # deferring shape through — which it did, until it was added to
                # the deferring set.
                bad_exit, ever_deferred, ever_reported = _scan_shell_flow(text)
                if not ever_deferred:
                    continue
                if bad_exit is not None:
                    try:
                        rel = str(f.relative_to(repo))
                    except ValueError:
                        rel = f.name
                    yield Finding("L062", ERROR, img.name, f"{rel}:{bad_exit}",
                                  "test_pass/test_skip exits without failing here while a "
                                  "deferred failure is pending — call report_failures "
                                  "before every exit path")
                    continue
                if not ever_reported:
                    try:
                        rel = str(f.relative_to(repo))
                    except ValueError:
                        rel = f.name
                    yield Finding("L062", ERROR, img.name, rel,
                                  "calls fail_later but never report_failures — the deferred "
                                  "failure is discarded and the test exits 0 via test_pass")


def check_no_nvidia_smi_text_parse(img: Image, repo: Path) -> Iterable[Finding]:
    """L063 — do not scrape nvidia-smi's table for the driver CUDA version.

    NVIDIA renamed the field in driver 610 ("CUDA Version" -> "CUDA UMD
    Version"). Every scrape of it returned empty on every 610 host
    simultaneously — a deterministic fleet-wide break, not a flaky box. The
    stable answer is cuDriverGetVersion via libcuda, wrapped by
    /opt/instance-tools/bin/cuda-driver-version.

    Scoped to base (which owns these scripts) and to shipped runtime code: the
    helper itself is exempt, as is any comment explaining the history.
    """
    if img.cls != "base":
        return
    for f, rel, lines in _shipped_scripts(repo):
        if f.name == _CUDA_HELPER:
            continue                           # the one sanctioned implementation
        for n, line in lines:
            if _SMI_TEXT_PARSE.search(line):
                yield Finding("L063", ERROR, img.name, f"{rel}:{n}",
                              "parses nvidia-smi's table for the CUDA version — "
                              "use /opt/instance-tools/bin/cuda-driver-version instead")


def check_no_open_coded_native_libcuda(img: Image, repo: Path) -> Iterable[Finding]:
    """L064 — do not re-derive the native libcuda; ask the helper.

    `cuDriverGetVersion` reports whichever libcuda.so.1 the loader resolved, so
    any code deciding *whether forward compat is needed* must exclude a compat
    library explicitly. Both callers used to do that themselves, in bash:

        _libcuda_path=$(find /usr/lib -name 'libcuda.so.1' ... | head -1)
        LD_LIBRARY_PATH="$(dirname "$_libcuda_path")" cuda-driver-version

    which fails OPEN. LD_LIBRARY_PATH is a search hint: if the named directory
    yields nothing loadable the loader continues to the ld.so cache — on a
    second boot, the previous boot's `0-compat-cuda.conf`. The two copies also
    drifted, so base/60-gpu-cuda agreed with the boot script rather than
    checking it, and a review had to catch by hand what a rule should catch.

    `cuda-driver-version --native` dlopens an absolute path (a name containing
    "/" performs no search at all) and then verifies from /proc/self/maps which
    file was actually mapped, refusing rather than guessing. One implementation,
    tested in both directions by tools/imagegen/tests/test_cuda_driver_version.py.
    """
    if img.cls != "base":
        return
    for f, rel, lines in _shipped_scripts(repo):
        if f.name == _CUDA_HELPER:
            continue                           # the one sanctioned implementation
        for n, line in lines:
            if _LDPATH_PROBE.search(line):
                yield Finding("L064", ERROR, img.name, f"{rel}:{n}",
                              "wraps cuda-driver-version in LD_LIBRARY_PATH — that is a "
                              "search hint, not a pin, and falls through to a compat "
                              "libcuda; use `cuda-driver-version --native`")
            elif _LIBCUDA_SEARCH.search(line):
                yield Finding("L064", ERROR, img.name, f"{rel}:{n}",
                              "searches for libcuda.so.1 to pick a native driver library — "
                              "use `cuda-driver-version --native`, which resolves it once "
                              "and verifies what the loader actually mapped")


_SERVERLESS_BACKEND = re.compile(
    r"(?<![\w-])pyworker(?![\w-])|(?<![\d:.])3000(?![\d.])")


def check_base_tests_have_no_serverless_backend(img: Image, repo: Path) -> Iterable[Finding]:
    """L067 — a base/ test may not assert an engine-provided serverless backend.

    `base/` runs on EVERY image, so every assertion in it has to hold on a bare
    base image. `86-serverless-pyworker` asserted a running pyworker and a
    listener on :3000; the base image ships the pyworker unit but nothing to put
    behind it, so under SERVERLESS=true it failed structurally. Measured on a
    610 host: `pyworker: RUNNING`, then `port 3000 not listening after 60s`.

    The cost was not one red test. It meant `base-qa` could never set
    SERVERLESS=true, so `85` and `86` had never run once anywhere — the mode was
    entirely unexercised. 85 moves nothing (services stopped and ports closed is
    a property base genuinely owns); 86 goes to the engine `.d/` suites, whose
    `is_serverless` guard keeps it dormant until a serverless template exists.
    """
    if img.cls != "base":
        return
    base_dir = repo / "ROOT/opt/instance-tools/tests/base"
    if not base_dir.is_dir():
        return
    for f in sorted(base_dir.glob("*.sh")):
        for n, line in enumerate(f.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            code = _strip_comment(line)
            if _SERVERLESS_BACKEND.search(code):
                yield Finding("L067", ERROR, img.name,
                              f"ROOT/opt/instance-tools/tests/base/{f.name}:{n}",
                              "asserts a serverless backend (pyworker / :3000) from a "
                              "base test — base has no inference engine, so it cannot "
                              "hold; move it to the engine images' .d/ suites")


# A liveness assertion answered by process presence, and the socket-backed
# helpers that actually answer it. Kept next to the check so the two lists are
# read together.
_L069_PRESENCE_VERB = r"(?<![\w-])(pgrep|pidof|ps)\b"
# ANY of these verbs, anywhere on the logical line — not only after `||`.
# `|| { test_fail ...; }` and `|| fail_later ...` are the same assertion, and
# `fail_later` is the house idiom in the two files most likely to grow one of
# these (26-caddy-auth, 65-conditional-services). Requiring the `|| test_fail`
# spelling meant the rule was blind exactly where it was most needed.
_L069_ASSERTS = re.compile(r"(?<![\w-])(test_fail|test_fatal|fail_later)\b")
# Only the helpers that WAIT. A bare `supervisorctl status` used to count, which
# made the rule satisfiable by hoisting a non-waiting call — producing a file
# that is lint-clean and strictly worse than the one that tripped it. That is how
# a rule gets trained out of people.
_L069_SOCKET = re.compile(
    r"\b(wait_for_supervisor|assert_service_running|assert_service_stopped"
    r"|service_running)\b")


def _strip_shell_strings(code: str) -> str:
    """Blank out quoted string bodies, keeping the code around them.

    Only used when looking for a SOCKET call. `echo "waiting for
    wait_for_supervisor"` and `test_fail "supervisorctl unreachable"` are prose,
    and in a suite written in this repo's narrative style a helper name inside a
    message is a realistic accident — one that would silently disarm the rule for
    the rest of the file. Presence probes are matched against the RAW line
    instead, because `pgrep -f "supervisord"` legitimately quotes the name.
    """
    out: list[str] = []
    quote = None
    escaped = False
    for ch in code:
        if quote:
            if escaped:
                escaped = False
            elif ch == "\\" and quote == '"':
                escaped = True
            elif ch == quote:
                quote = None
                out.append(" ")
            continue
        if ch in ("'", '"'):
            quote = ch
            out.append(" ")
            continue
        out.append(ch)
    return "".join(out)



# (variable, floor, why the floor is where it is). Floors come from measurements
# recorded in docs/invariants.md, not from taste — the rule is "not below what we
# measured", never "big enough", which is not decidable here.
_L070_FLOORS = (
    ("SUPERVISOR_READY_TIMEOUT", 60,
     "the RPC socket is usable at 383ms idle and seconds under contention"),
    ("PORTAL_READY_TIMEOUT", 120,
     "the portal waits on caddy's config generation; observed down at 30s, up 53s later"),
    ("CADDY_READY_TIMEOUT", 120,
     "a caddy restart measured 43s on a contended host"),
    ("HTTP_CHECK_MAX_TIME", 20,
     "one cost-14 bcrypt verification measures 4666ms at --cpus=0.12"),
)


_L071_RESTART = re.compile(r"(?<![\w-])supervisorctl\s+restart\s+(\S+)")
# Only ENDPOINT waits count. `assert_service_running` and `wait_for_supervisor`
# were on this list and should never have been: they wait for the WRAPPER to
# reach RUNNING, or for supervisord's own socket, and the whole premise of this
# rule is that neither says anything about the restarted program. caddy.sh clears
# startsecs=5 while caddy_config_manager.py is still hashing, so
# `restart && assert_service_running caddy` reproduces the exact defect the rule
# exists to stop — and was lint-clean until this list was narrowed.
_L071_WAIT = re.compile(r"\b(wait_for_caddy_ports|wait_for_caddy|wait_for_url"
                        r"|wait_for_port)\b")
# `wait_for_caddy` with no argument silently means port 2019 — the admin
# endpoint, which no test probes.
_L071_BARE_CADDY = re.compile(r"(?<![\w-])wait_for_caddy\s*(\||&|;|$)")
# A restart on the way OUT of a test has no "next probe" to race. The hazard it
# used to carry was cross-FILE — leaking a rebinding caddy into the test that
# runs next — and that is now closed at the other end: 26-caddy-auth and
# 27-caddy-tls each wait for the ports before enumerating them, so every file
# guards its own entry rather than trusting its predecessor's exit. Requiring a
# wait here instead produces a guard that provably cannot fail (the skip path is
# only reachable when zero ports are declared, so the wait iterates nothing),
# and a guard that cannot fail is worse than none because it reads as protection.
# Anchored: the line's FIRST command must be the exit. Matching these verbs
# anywhere let an error handler on the racing probe itself exempt the restart —
# `http_check ... || test_fail "..."` is a PROBE, not a departure, and it is the
# house idiom this diff adds at ten sites. The rule would have been blind to the
# population it created.
_L071_LEAVING = re.compile(r"^\s*(test_skip|test_fail|test_fatal|exit)\b")


def check_restart_is_followed_by_readiness(img: Image, repo: Path) -> Iterable[Finding]:
    """L071 — a restart is not a readiness event, and 2019 is not the port.

    `supervisorctl restart` returns when the wrapper has survived its
    `startsecs`, which says nothing about whether the service is serving.
    Measured in the shipped image with a wrapper that binds late: restart
    returned after 5145ms and the port answered 000.

    The second half is subtler and is what actually cost QA cells.
    `wait_for_caddy`'s default port is 2019 — Caddy's admin endpoint, enabled by
    default because the generated Caddyfile carries no `admin` directive. It
    comes up while the site listeners are still being provisioned. Six bare calls
    in `26-caddy-auth` therefore waited on a port the test never probes, returned
    success, and the following checks hit :1111 and :6006 unbound. `27-caddy-tls`
    sat beside it doing the same restarts correctly, passing `"$test_port"`.

    Under ADR 0029 that is not a cosmetic flake: any failure redraws, and on a
    derivative image the discarded cell may have spent tens of minutes on model
    downloads and inference first.

    Deliberately weak, following L066's phrasing: this gates that a wait EXISTS
    after a restart and that `wait_for_caddy` NAMES a port. It cannot decide that
    the named port is the one the next assertion uses — that is a review problem.
    """
    if img.cls != "base":
        return
    roots = [repo / "ROOT/opt/instance-tools/tests"]
    roots += sorted((repo / "derivatives").glob("*/ROOT/opt/instance-tools/tests"))
    roots += sorted((repo / "derivatives").glob("*/derivatives/*/ROOT/opt/instance-tools/tests"))
    roots += sorted((repo / "external").glob("*/ROOT/opt/instance-tools/tests"))
    for root in roots:
        if not root.is_dir():
            continue
        for sh in sorted(root.rglob("*.sh")):
            if sh.name == "lib.sh":
                continue
            try:
                rel = str(sh.relative_to(repo))
            except ValueError:
                rel = sh.name
            lines = [(n, _strip_comment(t)) for n, t in _logical_lines(
                sh.read_text(encoding="utf-8", errors="replace"))]
            for i, (n, code) in enumerate(lines):
                if _L071_BARE_CADDY.search(code):
                    yield Finding("L071", ERROR, img.name, f"{rel}:{n}",
                                  "wait_for_caddy called with no port — that waits on "
                                  ":2019, Caddy's admin endpoint, which no test probes "
                                  "and which binds before the site listeners; use "
                                  "wait_for_caddy_ports or pass the port explicitly")
                m = _L071_RESTART.search(code)
                if not m:
                    continue
                # The rest of THIS line, then a few lines ahead. Starting at
                # i+1 rejected `restart && wait_for_caddy_ports` and
                # `restart; wait_for_caddy_ports` — the two most natural
                # spellings — and, worse, rejected the backslash-continued form,
                # because _logical_lines folds it into this same line. A rule
                # that only accepts one layout is a formatting opinion.
                # Count CODE, not lines: _strip_comment blanks a comment, but a
                # blank still consumed a window slot, so a five-line explanation
                # between a restart and its wait pushed the wait out of view.
                # Same class of bug as the window that started at i+1 — the rule
                # was reading layout instead of behaviour.
                window = [(n, code[m.end():])]
                for ln, c in lines[i + 1:]:
                    if not c.strip():
                        continue
                    window.append((ln, c))
                    if len(window) > 5:
                        break
                if any(_L071_WAIT.search(c) for _, c in window):
                    continue
                # Leaving the test? Then there is no next probe here, and the
                # next FILE guards its own entry.
                leaving = False
                # window[1:] — NOT window. window[0] is the remainder of the
                # restart's OWN line, and `|| test_fail` matches _L071_LEAVING,
                # so a restart with its error guarded inline exempted itself.
                # This diff adds exactly that idiom at ten sites, making it house
                # style: the rule would have been blind to precisely the
                # population it had just created.
                for _, c in window[1:]:
                    if _L071_WAIT.search(c):
                        break
                    if _L071_LEAVING.search(c):
                        leaving = True
                        break
                if not leaving:
                    yield Finding("L071", ERROR, img.name, f"{rel}:{n}",
                                  f"restarts {m.group(1)} without waiting for it to be "
                                  "usable again — supervisorctl restart returns when the "
                                  "wrapper clears startsecs, not when the service serves; "
                                  "the next probe (or the next test file) races it")


def check_readiness_budget_floors(img: Image, repo: Path) -> Iterable[Finding]:
    """L070 — a budget may be raised or overridden, never quietly lowered.

    The companion to L069. L069 gates the STRUCTURE (readiness is a wait, not a
    presence probe); this gates the NUMBERS, which structure cannot reach.

    Both halves matter and they pull in opposite directions, which is why this is
    one rule and not two. The budgets must stay env-overridable, because the test
    suite ships inside the image: a number baked here can only be corrected by
    rebuilding and re-promoting every image in the family, so a wrong guess costs
    a release cycle. But an overridable default is also an easy thing to edit
    downwards, and the values that failed real cells on 2026-08-18 are exactly
    the ones someone would reach for.

    Deliberately a FLOOR, not an equality: raising a budget after a new
    measurement must not need a linter change, and pinning the exact value would
    make the rule an obstacle rather than a guard.
    """
    if img.cls != "base":
        return
    lib = repo / "ROOT/opt/instance-tools/tests/lib.sh"
    if not lib.is_file():
        return
    text = lib.read_text(encoding="utf-8", errors="replace")
    rel = "ROOT/opt/instance-tools/tests/lib.sh"
    for var, floor, why in _L070_FLOORS:
        m = re.search(rf'^{var}="\$\{{{var}:-(\d+)\}}"', text, re.M)
        if m is None:
            yield Finding("L070", ERROR, img.name, rel,
                          f"{var} is not defined as an overridable default "
                          f'({var}="${{{var}:-N}}") — the suite ships inside the '
                          "image, so a baked budget can only be corrected by "
                          "rebuilding every image in the family")
            continue
        if int(m.group(1)) < floor:
            yield Finding("L070", ERROR, img.name, rel,
                          f"{var} default is {m.group(1)}, below the measured "
                          f"floor of {floor}: {why}. Raising a budget is always "
                          "allowed; lowering it past what was measured is what "
                          "reintroduced the 2026-08-18 failures")
    # A lever nothing reads is not a lever.
    if not re.search(r'--max-time\s+"\$HTTP_CHECK_MAX_TIME"', text):
        yield Finding("L070", ERROR, img.name, rel,
                      "http_check does not pass \"$HTTP_CHECK_MAX_TIME\" to curl — "
                      "a hardcoded literal here cannot be overridden from a "
                      "template, which is the whole point of the variable")


def _logical_lines(text: str) -> Iterable[tuple[int, str]]:
    """Yield (first_line_number, joined_line), folding backslash-continuations.

    A rule that scans raw lines is defeated by a line break. `caddy_pid=$(pidof
    caddy) \\` + `    || test_fail "..."` is one command, and reading it as two
    hides the `|| test_fail` from the probe on the first half — which is exactly
    how the L069 mutation test first passed against a file that had the defect.
    """
    buf: list[str] = []
    start = 0
    for n, raw in enumerate(text.splitlines(), 1):
        if not buf:
            start = n
        stripped = raw.rstrip()
        if stripped.endswith("\\") and not stripped.endswith("\\\\"):
            buf.append(stripped[:-1])
            continue
        buf.append(raw)
        yield start, " ".join(buf)
        buf = []
    if buf:
        yield start, " ".join(buf)


def _asserts_in_block(lines: list[tuple[int, str]], start: int, limit: int = 25) -> bool:
    """Does the `if` block opening at *start* contain a failure assertion?

    Bounded and shallow on purpose: this decides whether `if ! pgrep X; then ...`
    is an assertion or a branch, and the answer is "does anything in it fail the
    test". Stops at the first `fi`, or after *limit* logical lines.
    """
    depth = 0
    for idx, (n, code) in enumerate(lines[start:start + limit]):
        if re.match(r"^\s*(el)?if\s", code):
            depth += 1
        if idx and _L069_ASSERTS.search(code):
            return True
        if re.match(r"^\s*fi\b", code.strip()):
            depth -= 1
            if depth <= 0:
                return False
    return False


def _supervisord_programs(repo: Path) -> list[str]:
    """Program names supervisord manages, read from the overlay it ships.

    Read, not hardcoded: a list restated here would go stale the first time a
    program is added, and the rule would report clean on precisely the newest
    service. `supervisord` itself is included — it is the process whose presence
    and whose socket diverge, and the exhibit that produced this rule.
    """
    names = {"supervisord"}
    for conf in sorted((repo / "ROOT/etc/supervisor/conf.d").glob("*.conf")):
        m = re.search(r"^\[program:([A-Za-z0-9_.-]+)\]", conf.read_text(
            encoding="utf-8", errors="replace"), re.M)
        if m:
            names.add(m.group(1))
    return sorted(names)



def check_no_presence_as_readiness_gate(img: Image, repo: Path) -> Iterable[Finding]:
    """L069 — `pgrep` answers "was it forked", not "is it serving".

    65-supervisor-launch.sh backgrounds supervisord and boot walks straight on to
    70-instance-test.sh, which backgrounds the runner. The two are effectively
    simultaneous, so the suite's FIRST test races supervisord's startup — and the
    gate it used, process presence, is satisfied at fork while the RPC socket it
    then calls is not. Measured in vastai/base-image:cuda-13.2.0-auto, idle,
    16 cores: presence at 1.7ms, socket usable at 383ms. A 380ms window on an
    idle desktop is seconds on a contended host with a cold page cache, which is
    what a QA box is while it provisions.

    The cost was not one red test. On the 2026-08-18 pytorch promote it took
    20-portal and 26-caddy-auth with it, blocked the cell, and under
    all-or-nothing promotion blocked every tag in the batch — while the same
    suite proved the portal healthy 53 seconds later, on the same instance.

    Ordering, not presence-vs-absence: the fix is not to delete `pidof`. Caddy's
    pid is genuinely needed to attribute its listening sockets, and supervisord
    cannot supply it (the program is a wrapper script, so `supervisorctl pid
    caddy` returns the shell). Presence is fine for identity. It is being the
    READINESS GATE that is the defect, so the rule asks only that something
    socket-backed came first.

    Deliberately weak, following L059: it does not verify that the earlier socket
    call covers the same service, only that the file established the socket
    before trusting a pid. A wait for the wrong service is a review problem; no
    wait at all is a structural one, and only the second is decidable by reading
    the file.

    Repo-level like L065: the tests are shipped by whichever image owns the
    overlay, so this runs once, under base.
    """
    if img.cls != "base":
        return
    names = _supervisord_programs(repo)
    if not names:
        return
    presence = re.compile(_L069_PRESENCE_VERB + r"[^|;&]*?(?<![\w-])("
                          + "|".join(map(re.escape, names)) + r")(?![\w-])")
    # `! pidof caddy || test_fail "still running"` asserts ABSENCE — nothing to
    # wait for, and presence is the right instrument. Keyed on the negation
    # sitting immediately before the probe, NOT on a `!` anywhere on the line:
    # `if ! pgrep X; then test_fail` is a PRESENCE assertion spelled with `!`,
    # and exempting it left the most idiomatic spelling of the defect uncaught.
    inline_neg = re.compile(r"(^|\|\||&&|;)\s*!\s*" + _L069_PRESENCE_VERB)
    if_head = re.compile(r"^\s*(el)?if\s")
    if_neg_head = re.compile(r"^\s*(el)?if\s+!\s")
    roots = [repo / "ROOT/opt/instance-tools/tests"]
    roots += sorted((repo / "derivatives").glob("*/ROOT/opt/instance-tools/tests"))
    roots += sorted((repo / "derivatives").glob("*/derivatives/*/ROOT/opt/instance-tools/tests"))
    roots += sorted((repo / "external").glob("*/ROOT/opt/instance-tools/tests"))
    for root in roots:
        if not root.is_dir():
            continue
        for sh in sorted(root.rglob("*.sh")):
            # lib.sh DEFINES the socket helpers; it asserts nothing itself.
            if sh.name == "lib.sh":
                continue
            lines = [(n, _strip_comment(t)) for n, t in _logical_lines(
                sh.read_text(encoding="utf-8", errors="replace"))]
            socket_seen = False
            for i, (n, code) in enumerate(lines):
                if not code.strip():
                    continue
                if not socket_seen and _L069_SOCKET.search(_strip_shell_strings(code)):
                    socket_seen = True
                if not presence.search(code):
                    continue
                # An `if` head is a predicate unless it is NEGATED and its block
                # asserts: `if pgrep X; then test_fail` says X must be ABSENT,
                # `if ! pgrep X; then test_fail` says X must be PRESENT.
                if if_head.match(code):
                    if not if_neg_head.match(code) or not _asserts_in_block(lines, i):
                        continue
                elif not _L069_ASSERTS.search(code) or inline_neg.search(code):
                    continue
                # Ordering is enforced by this being a single forward pass:
                # socket_seen is only true for calls EARLIER in the file.
                if socket_seen:
                    continue
                try:
                    rel = str(sh.relative_to(repo))
                except ValueError:
                    rel = sh.name
                yield Finding("L069", ERROR, img.name, f"{rel}:{n}",
                              "asserts a supervisord-managed process is up by process "
                              "presence before anything has reached the supervisord "
                              "socket — presence is true at fork, the socket is what "
                              "the next assertion needs; gate on wait_for_supervisor "
                              "or assert_service_running first")


def check_one_cert_usability_predicate(img: Image, repo: Path) -> Iterable[Finding]:
    """L066 — do not re-implement "is this cert usable"; ask the helper.

    Three sites had grown three different answers, and each was wrong in a
    direction its author had no fixture for:

      base/27-caddy-tls.sh   openssl rsa -in KEY -check
      caddy_config_manager   ["openssl","rsa","-in",KEY,"-check","-noout"]
      55-tls-cert-gen.sh     sha256sum of each side's DER public key

    `openssl rsa` is the RSA-*only* entry point. On a valid EC key it exits
    non-zero, so both -check callers reject a perfectly good keypair and turn
    HTTPS off — and the portal one is not a test, it is what gates Caddy's TLS
    listener. Neither -check caller compares the cert to the key at all, so a
    mismatched pair passes.

    The digest form fails the other way. `sha256sum` of EMPTY input is
    e3b0c442… — a fixed, non-empty string — so two openssl invocations that both
    failed produce identical digests and an unreadable cert and an unreadable key
    are certified as a matching pair. `[[ -n "$c" ]]` does not save it: the
    digest is what is non-empty, not the key. That fail-open IS reachable — it
    needs BOTH sides to fail, and a certificate whose SPKI algorithm OID openssl
    cannot decode (parses, passes -checkend, yields no public key) supplies the
    cert side; an unreadable key supplies the other. An unknown-OID cert against
    a GOOD key still fails closed. A record here once called it unreachable on
    the strength of a corrupted-modulus fixture, which could not have shown
    otherwise because any integer is a valid modulus; that is corrected in
    ADR 0026 and pinned by
    test_old_digest_form_fails_open_on_an_unknown_key_algorithm.

    One implementation, /opt/instance-tools/bin/cert-usable: it compares the
    PEM SubjectPublicKeyInfo of each side directly, with no hashing step in
    which emptiness can disappear, and it is exercised against real RSA, EC,
    mismatched, expired, unreadable and unknown-algorithm fixtures by
    tools/imagegen/tests/test_cert_usable.py.
    """
    if img.cls != "base":
        return
    for f, rel, lines in _shipped_scripts(repo):
        if f.name == _CERT_HELPER:
            continue                           # the one sanctioned implementation
        seen: set[int] = set()
        prose = _py_prose_lines(f)
        # BLANK prose lines, do not drop them: dropping closes the gap so a
        # window stitches code from either side of a docstring into a false
        # positive. Blanking keeps the line numbers contiguous, so the join only
        # ever spans genuinely adjacent code.
        scan = [(n, "" if n in prose else line) for n, line in lines]
        for n, text, covered in _logical_windows(scan):
            if n in seen:
                continue
            rsa_only = (_OPENSSL_RSA_ONLY.search(text)
                        or (_OPENSSL_RSA_NOOUT.search(text)
                            and not _OPENSSL_PRODUCES_OUTPUT.search(text)))
            if rsa_only:
                seen.update(covered)
                yield Finding("L066", ERROR, img.name, f"{rel}:{n}",
                              "validates or matches a TLS key with an RSA-only openssl "
                              "form (`openssl rsa -check/-noout`, `-modulus`) — it "
                              "rejects a valid EC key; call "
                              "`/opt/instance-tools/bin/cert-usable <crt> <key>`")
            elif _PUBKEY_DIGEST.search(text):
                seen.update(covered)
                yield Finding("L066", ERROR, img.name, f"{rel}:{n}",
                              "hashes an openssl public key before comparing it — the "
                              "digest of empty input is equal on both sides, so two "
                              "failures read as a match; call "
                              "`/opt/instance-tools/bin/cert-usable <crt> <key>`")


def check_template_disk_floor(img: Image, repo: Path) -> Iterable[Finding]:
    """L058 — a QA template's disk floor must FILTER offers, not just size the request.

    NOT about image size. On Vast the container image is stored separately and is not
    charged to the instance; `recommended_disk_space` requests the additional
    (overlayfs) space for what the instance writes. A large -devel image therefore
    does not need a large disk request, and an offer with less disk than the image is
    not thereby unable to run it.

    The failure this prevents is mechanical: the client requests that disk at create
    time and rejects any instance that comes up with less than the full request
    (DISK_TOLERANCE). With no matching search floor, offers are never filtered on
    available disk, so the client rents a box that cannot satisfy the request and
    discovers it only after launch — spending one of its bounded launch attempts.

    Measured on the base-qa filters when this rule was written: 31 of 773 admitted
    offers (4%) had less disk than the request, the smallest having 9 GB.

    Format AND adequacy. A floor below the request is the subtle case: it looks like
    the axis is covered while silently readmitting exactly those offers.

    Scoped to the base image for now, on the same reasoning as L057: comfyui-qa (40 GB)
    and vllm-qa (32 GB) have the identical hole, but widening the rule to
    them turns two live, currently-passing gates red and changes which hosts they
    select — a linter rule is not the place to do that quietly. Widen once each has
    been re-validated.
    """
    if img.cls != "base":
        return
    tdir = img.dir / "templates"
    if not tdir.is_dir():
        return
    import yaml  # lazy — only template-bearing images
    for tpl in sorted(tdir.rglob("template.yml")):
        try:
            rel = str(tpl.relative_to(img.dir))
        except ValueError:
            rel = tpl.name
        try:
            data = yaml.safe_load(tpl.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue                       # invalid YAML is L050's report, not ours
        for entry in (data if isinstance(data, list) else [data]):
            if not isinstance(entry, dict):
                continue
            want = entry.get("recommended_disk_space")
            if not _is_number(want):
                continue                   # nothing declared, nothing to enforce
            ef = entry.get("extra_filters")
            spec = ef.get("disk_space") if isinstance(ef, dict) else None
            floor = None
            if isinstance(spec, dict):
                for op in ("gte", "gt", "eq"):
                    if op in spec and _is_number(spec[op]):
                        floor = float(spec[op])
                        break
            elif _is_number(spec):
                floor = float(spec)
            if floor is None:
                yield Finding("L058", ERROR, img.name, rel,
                              f"recommended_disk_space={want} GB but extra_filters has no "
                              f"numeric disk_space floor — offers are not filtered on disk, so a "
                              f"box that cannot satisfy the request is selectable and only "
                              f"fails after launch")
            elif floor < float(want):
                yield Finding("L058", ERROR, img.name, rel,
                              f"extra_filters.disk_space floor {floor} GB is below "
                              f"recommended_disk_space={want} GB — it admits boxes that cannot "
                              f"satisfy what the client then requests")


def check_supervisor_executable(img: Image) -> Iterable[Finding]:
    """L051 — supervisor launch scripts must be executable. The generated .conf runs
    `command=/opt/supervisor-scripts/<name>.sh` directly (no interpreter prefix), so a
    non-executable script makes supervisor fail the program on launch — a fatal the static
    scaffold otherwise hides (the generator wrote the file 0644). Checks the on-disk mode,
    which git tracks (100755). Only the top-level launch scripts; sourced `utils/` are
    excluded (glob is non-recursive)."""
    if img.cls == "base" or not img.root:
        return
    sdir = img.root / "opt" / "supervisor-scripts"
    if not sdir.is_dir():
        return
    for sh in sorted(sdir.glob("*.sh")):
        if not (sh.stat().st_mode & 0o111):
            try:
                rel = str(sh.relative_to(img.dir))
            except ValueError:
                rel = sh.name
            yield Finding("L051", ERROR, img.name, rel,
                          "supervisor script is not executable (chmod +x); the .conf execs it directly")


# A hardcoded Vast launch link carries a referral id (ref_id / creator_id) — the exact
# anti-pattern L052 forbids in a co-located recommended-template README.
_HARDCODED_LAUNCH_LINK = re.compile(r"cloud\.vast\.ai[^)\s]*[?&](?:ref_id|creator_id)=")


def check_launch_link_placeholder(img: Image) -> Iterable[Finding]:
    """L052 — a shipped recommended-template README (``templates/*/README.md``) must express
    its Vast launch link as the ``<<LAUNCH_LINK>>`` placeholder, which ``create.py`` substitutes
    with the publisher's referral URL at publish time — NOT a hardcoded
    ``cloud.vast.ai/?ref_id=…`` link. A baked ref link nails one account's referral id into
    every published template and silently diverges from the publish tooling (ADR 0011).

    Scoped to ``templates/*/README.md`` — the co-located file ``create.py`` actually injects.
    The legacy root ``README.template.md`` (which the tooling never consumed) is intentionally
    out of scope, so this rule bites exactly where publishing happens and the baseline stays
    clean during the migration."""
    if img.cls == "base":
        return
    tdir = img.dir / "templates"
    if not tdir.is_dir():
        return
    for readme in sorted(tdir.rglob("README.md")):
        try:
            text = readme.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        if _HARDCODED_LAUNCH_LINK.search(text):
            try:
                rel = str(readme.relative_to(img.dir))
            except ValueError:
                rel = readme.name
            yield Finding("L052", ERROR, img.name, rel,
                          "hardcoded cloud.vast.ai launch link — use the <<LAUNCH_LINK>> "
                          "placeholder (create.py substitutes the referral URL at publish) — ADR 0011")


def check_external_env(img: Image) -> Iterable[Finding]:
    """L055 — an external image FROMs the upstream, so it does NOT inherit the base image's ENV
    and must set `TCLLIBPATH=/usr/lib/tcltk/default` itself, or the base pty helper's `unbuffer`
    (Tcl/Expect) fails early in boot ("can't find package Expect") and the launch cascade dies.
    llama-factory scaffolded without it and died on a live box; every working external sets
    it. Fix surface: the Dockerfile ENV. External only. (The /opt/sys-venv/shim PATH entry
    is L131.)"""
    if img.cls != "external":
        return
    env = " ".join(i.value for i in parse(img.text) if i.cmd == "ENV")
    # must be set to the canonical path — a wrong value (e.g. /tmp) still breaks unbuffer/Expect,
    # so a bare `TCLLIBPATH` substring is not enough to lint clean.
    if not re.search(r"TCLLIBPATH\s*=\s*/usr/lib/tcltk/default(\b|$)", env):
        yield Finding("L055", ERROR, img.name, "Dockerfile",
                      "external image must set ENV TCLLIBPATH=/usr/lib/tcltk/default — it does not "
                      "inherit the base ENV, and the pty helper's unbuffer/Expect needs it or the "
                      "app launch dies at boot")


def check_external_pip_break(img: Image) -> Iterable[Finding]:
    """L116 — like TCLLIBPATH (L055), PIP_BREAK_SYSTEM_PACKAGES=1 is base ENV an external image
    does not inherit. Without it pip refuses installs into an externally managed system Python,
    and base/55-environment fails. External only."""
    if img.cls != "external":
        return
    env = " ".join(i.value for i in parse(img.text) if i.cmd == "ENV")
    if not re.search(r"PIP_BREAK_SYSTEM_PACKAGES\s*=\s*1(\s|$)", env):
        yield Finding("L116", ERROR, img.name, "Dockerfile",
                      "external image must set ENV PIP_BREAK_SYSTEM_PACKAGES=1 — it does not inherit "
                      "the base ENV, and pip refuses system installs on an externally managed Python")


_PATH_ASSIGN = re.compile(r"""(?:^|\s)PATH(?:=|\s+)("[^"]*"|'[^']*'|\S+)""")
_INHERITED_PATH = "<inherited>"


def _final_stage_path(text: str) -> list[str]:
    """The final stage's PATH as a list of entries, with the PATH it starts from (the
    engine image's) as the one entry `_INHERITED_PATH`. ENV assignments are applied in
    order, each `$PATH` replaced by the value so far; a stage built FROM an earlier
    stage starts with that stage's value."""
    done: dict[str, str] = {}
    name, cur = "", _INHERITED_PATH
    for ins in parse(text):
        if ins.cmd == "FROM":
            done[name] = cur
            words = [w for w in ins.value.split() if not w.startswith("--")]
            cur = done.get(words[0], _INHERITED_PATH) if words else _INHERITED_PATH
            name = words[2] if len(words) >= 3 and words[1].upper() == "AS" else ""
        elif ins.cmd == "ENV":
            for m in _PATH_ASSIGN.finditer(ins.value):
                val = m.group(1).strip("\"'")
                cur = re.sub(r"\$\{PATH\}|\$PATH\b", lambda _m, c=cur: c, val)
    return cur.split(":")


def check_external_sys_venv_shim_on_path(img: Image) -> Iterable[Finding]:
    """L131 — an external image's final stage ends with /opt/sys-venv/shim on PATH ahead
    of the PATH inherited from the engine image, so the platform's create-time
    `pip install` lands in /opt/sys-venv and not in the engine's own packages. A later
    `ENV PATH=` that drops the shim, or one in another stage, does not count.
    External only."""
    if img.cls != "external":
        return
    path = _final_stage_path(img.text)
    shim = "/opt/sys-venv/shim"
    if shim not in path or (_INHERITED_PATH in path
                            and path.index(shim) > path.index(_INHERITED_PATH)):
        yield Finding("L131", ERROR, img.name, "Dockerfile",
                      "external image must put /opt/sys-venv/shim on ENV PATH ahead of the "
                      "inherited PATH — without it the platform's create-time `pip install` "
                      "runs the engine's pip and replaces the engine's packages (L131)")


_RAY_REQ = re.compile(r"^ray(?:\[[^\]]*\])?\s*(?P<spec>[<>=!~].*)?$", re.S | re.I)
# ADR 0071's temporary pin: an install must exclude this release and every later one.
_RAY_CEILING = (2, 61)
_SPEC_CLAUSE = re.compile(r"^\s*(===|==|~=|<=|>=|!=|<|>)\s*(\d+(?:\.\d+)*)(\.\*)?")


def _release(parts: tuple[int, ...], n: int) -> tuple[int, ...]:
    return parts + (0,) * (n - len(parts))


def _spec_excludes_from(spec: str, ceiling: tuple[int, ...]) -> bool:
    """Whether a PEP 440 specifier admits no version at or above `ceiling`. A spec is
    the intersection of its clauses, so one clause that caps below the ceiling is
    enough: `<X` with X <= ceiling, `<=X`/`==X`/`===X` with X < ceiling, `==X.*` and
    `~=X.Y` when the release they stop short of is <= ceiling. Only the release
    numbers are compared (stdlib; imagegen does not depend on `packaging`). A clause
    that does not parse caps nothing."""
    for clause in spec.split(","):
        m = _SPEC_CLAUSE.match(clause)
        if not m:
            continue
        op, ver, wild = m.group(1), tuple(int(x) for x in m.group(2).split(".")), m.group(3)
        n = max(len(ver), len(ceiling)) + 1
        v, c = _release(ver, n), _release(ceiling, n)
        if wild or op == "~=":
            # ==2.60.* stops short of 2.61; ~=2.60.1 means ==2.60.*; ~=2.60 means ==2.*
            prefix = ver if wild else ver[:-1]
            if op not in ("==", "~=") or not prefix:
                continue
            stop = _release(prefix[:-1] + (prefix[-1] + 1,), n)
            if stop <= c:
                return True
        elif (op == "<" and v <= c) or (op in ("<=", "==", "===") and v < c):
            return True
    return False


def _run_lines(ins) -> list[str]:
    """A RUN's executed shell as logical lines. parse() joins a continuation with a
    newline, so outside a heredoc a newline is not a command boundary. A heredoc that
    IS the script (`RUN <<EOF`, `bash <<EOF`) is in `exec` with its real lines, joined
    only at a backslash; one fed to another command is data and is not in `exec`."""
    text = ins.exec
    if _HEREDOC.search(ins.value) and text == ins.value:
        return ("RUN " + text.replace("\\\n", " ")).split("\n")
    return ["RUN " + text.replace("\n", " ")]


def _pip_install_args(words: list[str]) -> list[str] | None:
    """The arguments when the command RUNS a pip install: `uv pip install`, `pip`,
    `pip3`, `pip3.12` `install` (uv and pip also by path), or `python[3] -m pip install`. None otherwise, so
    `echo pip install ray` is text, not an install."""
    w = words[_command_word(words)[0]:]
    base = w[0].rsplit("/", 1)[-1] if w else ""
    if base == "uv" and w[1:3] == ["pip", "install"]:
        return w[3:]
    if re.fullmatch(r"pip[\d.]*", base) and w[1:2] == ["install"]:
        return w[2:]
    if re.fullmatch(r"python[\d.]*", base) and w[1:4] == ["-m", "pip", "install"]:
        return w[4:]
    return None


def _redirected_word_prefixes(line: str) -> set[str]:
    """For each unquoted `<`/`>` that falls INSIDE a shell word, the word as the shell
    reads it up to that point (quotes removed). Scans with _shell_commands' quoting
    rules and stops at an unquoted word-initial `#`, so a redirect in a comment, or one
    that begins its own word (`... > log`), is not reported."""
    found, word, quote, in_word, i, n = set(), [], None, False, 0, len(line)
    while i < n:
        c = line[i]
        if quote:
            if c == quote:
                quote = None
            elif c == "\\" and quote == '"' and i + 1 < n:
                i += 1
                word.append(line[i])
            else:
                word.append(c)
        elif c in "'\"":
            quote, in_word = c, True
        elif c == "\\" and i + 1 < n:
            i += 1
            word.append(line[i])
            in_word = True
        elif c in "<>":
            if in_word:
                found.add("".join(word))
            word, in_word = [], False
        elif c.isspace() or c in ";&|()`":
            word, in_word = [], False
        elif c == "#" and not in_word:
            break
        else:
            word.append(c)
            in_word = True
        i += 1
    return found


def _ray_installs(text: str) -> Iterable[tuple[int, str, bool]]:
    """(line, requirement, unquoted) for each `ray`/`ray[...]` requirement a RUN's pip
    install names (L130's shell splitting: quotes removed, `#` comments dropped, exec
    form read as its argv). A PEP 508 marker (`; python_version ...`) is dropped from
    the requirement. `unquoted` is set when an unquoted `<`/`>` sits inside the
    requirement's own shell word (`ray[default]<2.61`, `"ray[default]"<2.61`): the shell
    took the bound as a redirect and the installer never saw it. A redirect that starts
    a word of its own, and anything in a comment, is not the requirement's."""
    for ins in parse(text):
        if ins.cmd != "RUN":
            continue
        for line in _run_lines(ins):
            for words in _line_commands(line):
                for arg in _pip_install_args(words) or []:
                    req = arg.split(";", 1)[0].strip()
                    m = _RAY_REQ.match(req)
                    if not m:
                        continue
                    name = (req[:m.start("spec")] if m.group("spec") else req).strip()
                    yield ins.line, req, name in _redirected_word_prefixes(line)


def check_ray_version_bounded(img: Image) -> Iterable[Finding]:
    """L132 — an image that installs Ray bounds its version from above.

    vllm and vllm-omni installed `ray[default]` with no bound. Upstream vLLM 0.18 and
    later ship no Ray, so the engine freeze they constrain against held none and the
    resolver took the newest release (0.13-0.17 ship Ray, which the freeze holds). Ray 2.61
    made token authentication the default, `ray start --head` in ray.sh exited for want
    of a token, and the engine crash-looped on every host. A Ray upgrade changes how the
    cluster authenticates and what it exposes, so it must be a reviewed change (ADR 0071).

    Reads `pip install`/`uv pip install` in RUN instructions, shell or exec form, across
    continuation lines and with comments dropped. Blind spots (docs/invariants.md) are
    covered by the build-time assertion on the installed Ray in each Dockerfile."""
    for line, req, unquoted in _ray_installs(img.text):
        if unquoted:
            yield Finding("L132", ERROR, img.name, f"Dockerfile:{line}",
                          f"Ray spec {req} is unquoted -- the shell reads `<`/`>` as a "
                          "redirect; quote the whole spec (ADR 0071)")
            continue
        spec = _RAY_REQ.match(req).group("spec") or ""
        if not _spec_excludes_from(spec, _RAY_CEILING):
            what = "admits Ray 2.61 or later" if spec.strip() else "has no upper bound"
            yield Finding("L132", ERROR, img.name, f"Dockerfile:{line}",
                          f"Ray installed as {req} {what} -- a rebuild takes whatever "
                          "Ray is newest (2.61 made token auth the default and "
                          "`ray start --head` stopped starting); bound it, e.g. "
                          "\"ray[default]<2.61\" (ADR 0071)")


def check_llama_cuda_assert(img: Image) -> Iterable[Finding]:
    """L056 — an image that source-builds Unsloth Studio's bundled llama.cpp via
    `unsloth studio setup` MUST also assert the CUDA backend artifact exists.

    The studio's setup.sh gates `-DGGML_CUDA=ON` on a RUNTIME GPU probe
    (`nvidia-smi -L` / `/proc/driver/nvidia/gpus`). Inside `docker build` there is
    no GPU, so the probe fails and the build silently falls through to a CPU-only
    llama.cpp (only `libggml-cpu-*.so`, no `libggml-cuda.so`). Nothing fails, so the
    image ships and every runtime inference offloads to CPU. The fix forces the CUDA
    build; the durable guard is a post-build `test -f …/libggml-cuda.so` that fails
    the build when the backend is missing. Detected instruction-aware on `code_text`,
    so a commented-out example does not satisfy the requirement.

    Trigger: a real RUN invokes `unsloth studio setup`. Requirement: a real
    file-existence assertion on the artifact — `test -f …libggml-cuda.so` or a
    `[ -f …libggml-cuda.so ]` / `[[ -f …libggml-cuda.so ]]` test. A bare mention
    of the filename (e.g. `echo libggml-cuda.so`) does NOT satisfy it: it would
    leave a CPU-only build lint-clean, defeating the rule's purpose."""
    code = code_text(parse(img.text))
    if not re.search(r"\bunsloth\s+studio\s+setup\b", code):
        return
    # Require an actual `-f` existence test on the artifact, not just the substring.
    if not re.search(r"(?:\btest|\[\[?)\s+-f\s+\S*libggml-cuda\.so", code):
        yield Finding("L056", ERROR, img.name, "Dockerfile",
                      "source-builds Unsloth Studio's llama.cpp (`unsloth studio setup`) but has no "
                      "existence assertion for the CUDA backend — the GPU-less docker build "
                      "silently produces a CPU-only binary; add a `test -f …/libggml-cuda.so || exit 1` "
                      "guard (a bare mention of the filename does not count) (ADR 0016)")

    # `ldd -r` EXITS 0 while printing `undefined symbol`, so running it is not the check
    # — reading its output is. Require both the invocation on the artifact and a match on
    # the failure strings, or the guard is decoration.
    if not re.search(r"\bldd\s+-r\s+\S*libggml-cuda\.so|\bldd\s+-r\s+\"?\$\{?LLAMA_CUDA", code):
        yield Finding("L056", ERROR, img.name, "Dockerfile",
                      "installs Unsloth Studio's llama.cpp but never runs `ldd -r` on libggml-cuda.so — "
                      "with a PREBUILT bundle `test -f` is satisfied by `tar x`, and GGML_BACKEND_DL=ON "
                      "means an unresolvable backend is skipped silently and every inference runs on "
                      "CPU (ADR 0016, ADR 0018)")
    elif not re.search(r"not found\|undefined symbol|undefined symbol\|not found", code):
        yield Finding("L056", ERROR, img.name, "Dockerfile",
                      "runs `ldd -r` on libggml-cuda.so but never inspects the output for `not found` / "
                      "`undefined symbol` — ldd -r exits 0 while reporting them, so an unchecked run "
                      "asserts nothing (ADR 0018)")


def check_llama_sass_coverage(img: Image) -> Iterable[Finding]:
    """L081 — the shipped CUDA backend must carry SASS for the admitted GPU range."""
    code = code_text(parse(img.text))
    if not re.search(r"\bunsloth\s+studio\s+setup\b", code):
        return
    if not re.search(r"cuobjdump\s+--list-elf\s+\S*libggml-cuda\.so|cuobjdump\s+--list-elf\s+\"?\$\{?LLAMA_CUDA", code):
        yield Finding("L081", ERROR, img.name, "Dockerfile",
                      "installs Unsloth Studio's llama.cpp but never checks the SASS arch coverage of "
                      "libggml-cuda.so — an admitted GPU with no kernel image CRASHES (no-kernel-image), "
                      "it does not fall back, so neither existence nor `ldd -r` can see it "
                      "(`cuobjdump --list-elf`) (ADR 0018)")
        return
    if len(set(re.findall(r"\bsm_(\d+)\b", code))) < 2:
        yield Finding("L081", ERROR, img.name, "Dockerfile",
                      "checks SASS coverage against fewer than two literal sm_NN targets — a build can "
                      "satisfy one end of the admitted range and miss the other, so name the BRACKET "
                      "(the template's compute_cap floor and its ceiling) (ADR 0018)")


# ADR 0016 at runtime. The evidence tokens are deliberately about the RUNNING server,
# not about the image's contents: `test -f libggml-cuda.so` passes on an image whose
# backend cannot load, which is the exact gap this rule exists to close.
#   query-compute-apps  nvidia-smi attributes non-zero GPU memory to the server pid
#   --list-devices      llama-server enumerates a CUDA device
#   offloaded/offloading  llama.cpp's own load_tensors line, "offloaded N/N layers to GPU"
_OFFLOAD_EVIDENCE = re.compile(
    r"query-compute-apps|--list-devices|\boffload(ed|ing)\b", re.I)


def check_llama_offload_is_asserted(img: Image, repo: Path) -> Iterable[Finding]:
    """L076 — a llama.cpp image must assert its CUDA backend actually serves.

    Two halves, because either alone is a hole. A test that exists but is not
    REQUIRED can take a `test_skip` and the gate stays green (the shape L059/L072
    exist for). A template that names a test which cannot fail asserts nothing.
    So: the suite must contain an offload assertion with a real failure path, and a
    gating template must require it by name.
    """
    if "llama.d" not in _own_test_prefixes(img):
        return
    tdir = img.root / "opt/instance-tools/tests/llama.d"
    if not tdir.is_dir():
        return

    found: list[str] = []
    for f in sorted(tdir.iterdir()):
        if not f.is_file() or not re.match(r"\d+-.*\.sh$", f.name):
            continue
        body = f.read_text(encoding="utf-8", errors="replace")
        # COMMENT-STRIPPED, and this is the whole rule. Searching the raw body made
        # L076 satisfiable by a COMMENT: delete 11-llama-offload.sh entirely, put the
        # word "offloading" in a comment in 10-llama-serving.sh — which already has a
        # real test_fail and is already named in INSTANCE_TEST_REQUIRE_PASS — and the
        # baseline reported CLEAN with the assertion gone. That is precisely the trap
        # _has_failure_path's own docstring documents (`62-gpu-libraries.sh` carried a
        # comment naming the machinery it never called), reintroduced one level up in
        # the function that cites it. _has_failure_path still reads the RAW body: it
        # strips comments itself, and passing it pre-stripped text would double-strip.
        code = "\n".join(_strip_comment(line) for line in body.splitlines())
        if _OFFLOAD_EVIDENCE.search(code) and _has_failure_path(body):
            found.append(f"llama.d/{f.stem}")

    if not found:
        yield Finding("L076", ERROR, img.name, "ROOT/opt/instance-tools/tests/llama.d",
                      "ships a llama.d suite with no GPU-offload assertion — with "
                      "ggml_backend_dl:ON a failed dlopen of libggml-cuda.so degrades to CPU "
                      "SILENTLY and every existing cell (serving, contract, serverless) passes "
                      "on a small model, so the gate certifies a GPU image running on CPU "
                      "(ADR 0016)")
        return

    gating = _gating_template_dirs(repo)
    tpldir = img.dir / "templates"
    if not gating or not tpldir.is_dir():
        return
    import yaml  # lazy — only template-bearing images
    for tpl in sorted(tpldir.rglob("template.yml")):
        try:
            reldir = str(tpl.parent.relative_to(repo))
        except ValueError:
            continue
        if reldir not in gating:
            continue
        try:
            rel = str(tpl.relative_to(img.dir))
        except ValueError:
            rel = tpl.name
        try:
            data = yaml.safe_load(tpl.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue                       # invalid YAML is L050's report, not ours
        for entry in (data if isinstance(data, list) else [data]):
            if not isinstance(entry, dict):
                continue
            env = entry.get("env")
            declared = env.get("INSTANCE_TEST_REQUIRE_PASS", "") if isinstance(env, dict) else ""
            named = set(str(declared).replace(",", " ").split())
            if not named & set(found):
                yield Finding("L076", ERROR, img.name, rel,
                              "gating QA template does not require the GPU-offload test "
                              f"({' or '.join(found)}) in INSTANCE_TEST_REQUIRE_PASS — an "
                              "offload assertion that is not required can test_skip and the "
                              "gate stays green (ADR 0016, ADR 0031)")


# pyworker's OpenAI-compatible core proxies to a HARDCODED http://127.0.0.1:18000
# (workers/openai/core.py — module constants, not os.environ reads). Every other worker
# hardcodes its OWN address: comfyui-json/ace/wan at 18288, tgi at 0.0.0.0:5001. Only
# this family is gated, because only for this family is 18000 the contract (L078).
_OPENAI_CORE_BACKENDS = frozenset({"vllm", "sglang", "llama", "openai"})
_WORKER_BIND_HOST = "127.0.0.1"
_WORKER_BIND_PORT = 18000

# A `${VAR:-...}` whose DEFAULT carries a listen-address flag. The pin holds only while
# VAR is unset, so a template setting VAR for any unrelated reason erases the bind.
# `:-` `-` `:=` `=` alike: every one of them supplies the default only while the
# variable is unset (or unset/empty), so every one of them is erasable by a template.
_ERASABLE_BIND_DEFAULT = re.compile(
    r"\$\{([A-Za-z_]\w*):?[-=]([^}]*?(?:--host|--port|--listen)[^}]*)\}")

# `--flag value` and `--flag=value` both. argparse (vLLM, SGLang) accepts the `=`
# spelling, so rejecting it would be a FALSE error on a correctly pinned template.
# The trailing (?!\S) is what stops `--port 18000` matching inside `--port 180000`.
_PINNED_HOST = re.compile(r"--host[=\s]+127\.0\.0\.1(?!\S)")
_PINNED_PORT = re.compile(r"--port[=\s]+18000(?!\S)")

# BACKEND -> the variable carrying THIS engine's launch flags. Checking "any key
# ending in _ARGS" instead let a decoy (`DUMMY_ARGS`) or a split across two unrelated
# variables satisfy the rule while the engine's own args were empty — the same
# satisfied-by-cosmetics trap L076 documents, reintroduced one level up. `openai` is
# the worker's alias for vllm (core.py prints it as such), so it reads the same var.
_ENGINE_ARGS_VAR = {
    "vllm": "VLLM_ARGS", "openai": "VLLM_ARGS",
    "sglang": "SGLANG_ARGS", "llama": "LLAMA_ARGS",
}


def _baked_env(img: Image, key: str) -> str:
    """Value of `ENV key=value` as the SHIPPED stage carries it ('' if absent).

    Final stage wins and, within it, the last write wins — which is what docker does.
    Reading the first match across every stage gets both halves wrong: an `ENV` in a
    BUILDER stage never reaches the image (it would invent an obligation the shipped
    image does not carry), and a later `ENV` in the same stage is the value that
    actually ships (reading the earlier one hides the real setting).
    """
    val = ""
    for ins in parse(img.text):
        if ins.cmd == "FROM":
            val = ""            # a new stage inherits none of the previous stage's ENV
        elif ins.cmd == "ENV":
            for k, v in _kv_pairs(ins.value):
                if k == key:
                    val = v
    return val


def check_worker_model_server_address_is_pinned(img: Image, repo: Path) -> Iterable[Finding]:
    """L078 — the engine must listen where the OpenAI-core worker proxies (ADR 0031).

    Two arms because the failure arrives from two sides: the image can hide the pin in
    a default a template erases (llama.cpp), or supply no default at all and leave the
    address entirely to the template (vLLM, SGLang). Neither is visible to the QA gate,
    which passes the port itself and so cannot notice that nothing else guarantees it.

    Note what arm (a) does NOT do: it never requires an image-side pin to EXIST. It
    cannot, because vllm.sh and sglang.sh legitimately have none — for those the
    template is the only place the address can live. Arm (b) is what guarantees a pin
    exists at all; arm (a) guarantees that an image which HAS one cannot lose it.
    """
    backend = _baked_env(img, "BACKEND").lower()
    if backend not in _OPENAI_CORE_BACKENDS:
        return

    # (a) Image side: the pin must not sit inside an erasable default.
    sdir = (img.root / "opt/supervisor-scripts") if img.root else None
    if sdir and sdir.is_dir():
        for sh in sorted(sdir.glob("*.sh")):
            body = sh.read_text(encoding="utf-8", errors="replace")
            for lineno, raw in enumerate(body.splitlines(), 1):
                # Comment-stripped: llama.d/10-llama-serving.sh quotes the defective
                # line verbatim to explain it, and a raw-body match would fire on the
                # file that DOCUMENTS the bug.
                for m in _ERASABLE_BIND_DEFAULT.finditer(_strip_comment(raw)):
                    var = m.group(1)
                    yield Finding("L078", ERROR, img.name,
                        f"ROOT/opt/supervisor-scripts/{sh.name}:{lineno}",
                        f"listen-address pin hidden in `${{{var}:-...}}` — that default holds "
                        f"only while {var} is UNSET, so a template setting it for any other "
                        f"reason silently drops the bind and the service falls back to its "
                        f"upstream default, away from the {_WORKER_BIND_HOST}:{_WORKER_BIND_PORT} "
                        f"the {backend} pyworker proxies to and away from the port "
                        f"PORTAL_CONFIG fronts. Pin each flag unconditionally, adding it only "
                        f"when {var} does not already carry it (ADR 0031)")

    # (b) Template side: a gating QA template must pin host AND port in THIS engine's
    # args variable. Not "any *_ARGS": see _ENGINE_ARGS_VAR for why that was a hole.
    argsvar = _ENGINE_ARGS_VAR.get(backend)
    gating = _gating_template_dirs(repo)
    tpldir = img.dir / "templates"
    if not argsvar or not gating or not tpldir.is_dir():
        return
    import yaml  # lazy — only template-bearing images
    for tpl in sorted(tpldir.rglob("template.yml")):
        try:
            reldir = str(tpl.parent.relative_to(repo))
        except ValueError:
            continue
        if reldir not in gating:
            continue
        try:
            rel = str(tpl.relative_to(img.dir))
        except ValueError:
            rel = tpl.name
        try:
            data = yaml.safe_load(tpl.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue                       # invalid YAML is L050's report, not ours
        for entry in (data if isinstance(data, list) else [data]):
            if not isinstance(entry, dict):
                continue
            env = entry.get("env")
            if not isinstance(env, dict):
                continue                   # a template with no env block is L057's report, not ours
            args = str(env.get(argsvar, "") or "")
            missing = []
            if not _PINNED_HOST.search(args):
                missing.append(f"--host {_WORKER_BIND_HOST}")
            if not _PINNED_PORT.search(args):
                missing.append(f"--port {_WORKER_BIND_PORT}")
            if missing:
                yield Finding("L078", ERROR, img.name, rel,
                    f"gating QA template pins no {' and no '.join(missing)} in {argsvar} — the "
                    f"{backend} pyworker proxies to a HARDCODED "
                    f"{_WORKER_BIND_HOST}:{_WORKER_BIND_PORT} that no env var can move, so an "
                    f"unpinned engine listens on its own upstream default instead (vLLM's is "
                    f"0.0.0.0:8000, which is also a public bind). It must be in {argsvar} itself: "
                    f"the flags only reach the engine through the variable its launcher "
                    f"interpolates. This template is what a production template gets copied "
                    f"from (ADR 0031)")


# L089 - a vendored Python entrypoint must be executed by the build, not just
# `test -f`-ed. Capture the OUTPUT path of a wget/curl fetch (the token right after
# the -O flag), not the URL, which for a raw.githubusercontent fetch ends in .py too.
_FETCHED_PY = re.compile(r"(?:wget|curl)\s[^\n]*?-[a-zA-Z]*[oO]\s*(\S+\.py)\b")


def check_vendored_script_is_executed(img: Image) -> Iterable[Finding]:
    """L089 - a Python entrypoint fetched into the image is RUN at build time.

    Presence is not importability. A fetched script can land intact and still be
    unusable because a sibling module it imports was never fetched with it; nothing
    reveals that until something executes the file, which by then is a rented GPU.
    Executing it (`--help` suffices - argparse exits 0 only after module-scope
    imports resolve) forces the full closure inside the build."""
    code = code_text(parse(img.text))
    for out_path in dict.fromkeys(_FETCHED_PY.findall(code)):
        base = out_path.rsplit("/", 1)[-1]
        # An interpreter invocation naming the script. The fetch line itself carries
        # the basename but never `python`, so it cannot satisfy this on its own.
        if re.search(rf"python\S*\s[^\n]*\b{re.escape(base)}", code):
            continue
        yield Finding("L089", ERROR, img.name, "Dockerfile",
                      f"fetches `{base}` into the image but never executes it - `test -f` proves "
                      f"the file arrived, not that it can import. A vendored script whose sibling "
                      f"package was not fetched with it builds green and fails at first use on a "
                      f"rented GPU; run it (`--help`) with the interpreter the consumer uses")


# L090 - Forge pulls a Qt-bearing OpenCV. Detect the image by the clone directory
# every Forge variant lands in, which is stable across the four upstream repos.
_FORGE_MARK = re.compile(r"stable-diffusion-webui-forge")


def check_forge_opencv_is_headless(img: Image) -> Iterable[Finding]:
    """L090 - an image that installs Forge ships a headless OpenCV and proves it.

    Two separate obligations, because either alone leaves the bug reachable: the
    requirements FILE must be rewritten (a swap of the installed package alone makes
    Forge reinstall the whole file at every boot), and cv2 must be checked on the
    artifact for a `qt` directory rather than assumed."""
    code = code_text(parse(img.text))
    if not _FORGE_MARK.search(code):
        return
    # Require headless to be OPERATIVE, not mentioned. `-headless` must be followed by a
    # version operator or a sed backreference, so both working spellings match — a literal
    # `opencv-python-headless==X` and a substitution rewriting the pin to `\\1-headless\\4`
    # — while prose does not. A bare mention must NOT count: the first draft of this rule
    # was satisfied by its own FATAL string ("still pins a non-headless opencv") and would
    # have passed an image that shipped the GUI wheel and merely complained about it.
    if not re.search(r"opencv[^\n]*[-_]headless[\\=<>~!]", code):
        yield Finding("L090", ERROR, img.name, "Dockerfile",
                      "installs Forge but never makes OpenCV headless - the GUI wheel's "
                      "`cv2/qt/` plugin tree aborts any Forge subprocess that touches cv2 in "
                      "a container with no X server, while Forge survives and supervisord "
                      "still reports RUNNING; rewrite the pin in the requirements FILE, since "
                      "swapping only the installed package makes Forge reinstall it at boot")
    if not re.search(r"import cv2[^\n]*\bqt\b|\bqt\b[^\n]*import cv2", code):
        yield Finding("L090", ERROR, img.name, "Dockerfile",
                      "installs Forge but never asserts cv2 is Qt-free - a headless install "
                      "that silently resolved back to the GUI wheel is invisible until a "
                      "subprocess aborts at runtime; import cv2 and fail if a `qt` directory "
                      "sits beside it")


# L091 - AI Toolkit's UI binds every interface unless pinned. Detect the image by the
# upstream repo name, which both images clone.
_AITK_MARK = re.compile(r"ai-toolkit")


def check_ai_toolkit_binds_loopback(img: Image) -> Iterable[Finding]:
    """L091 - an image that installs AI Toolkit pins its public UI listener to loopback.

    Two obligations. The bind must actually be pinned to 127.0.0.1, and the patch must
    FAIL the build when it does not apply - BOTH images resolve the upstream ref in CI,
    so neither is anchored to a known launch shape and a patch that silently matched
    nothing would ship a public bind."""
    code = code_text(parse(img.text))
    if not _AITK_MARK.search(code):
        return
    # The pin must be attached to AI TOOLKIT's own launch, not merely present. A
    # whole-file check is useless here: aio-studio builds nine apps and already pins
    # loopback for ComfyUI (`--listen 127.0.0.1`) and voicebox (`--host 127.0.0.1`),
    # either of which satisfied the first draft while AI Toolkit stayed wide open.
    # Naming the upstream launch shapes is deliberate — when they change, the FATAL
    # obligation below turns that into a failed build rather than a silent pass.
    _PINNED = (r"(fileServer|next start|publicPort|--hostname)[^\n]*127\.0\.0\.1"
               r"|127\.0\.0\.1[^\n]*(fileServer|next start|publicPort|--hostname)")
    if not re.search(_PINNED, code):
        yield Finding("L091", ERROR, img.name, "Dockerfile",
                      "installs AI Toolkit but never pins its UI listener to loopback - "
                      "upstream's public server takes no host argument and binds 0.0.0.0, "
                      "reachable however the platform maps ports; everything behind Caddy "
                      "binds 127.0.0.1")
    elif not re.search(r"FATAL[^\n]*(bind|loopback|listen|127\.0\.0\.1)", code, re.I):
        yield Finding("L091", ERROR, img.name, "Dockerfile",
                      "pins AI Toolkit's bind but does not fail the build when the patch "
                      "does not apply - one image floats to the latest upstream commit, so "
                      "a launch shape that stops matching would silently restore the public "
                      "bind; an unrecognised shape must be FATAL")


# L138 - Ollama's API has no authentication, so on an image that runs it the bind is forced
# to loopback by STRUCTURE, never by judging what a shell assignment evaluates to (ADR 0073).
#
# An earlier form of this rule checked the value of every `OLLAMA_HOST=` assignment with a
# regex. Five review rounds each found another string that passed (a scheme prefix, a space
# inside quotes, a substituted port, `+=`, `printf -v`, a nameref): a pattern over shell text
# cannot decide what a word expands to. So the rule checks four things it CAN decide exactly:
# one literal ENV, one pinned file, one pinned pair of lines, and where a name appears.
#
# What it guards: honest regression in what the image ships. Shell written to hide the name
# (`eval`, a constructed variable name, a renamed binary) is a matter for review, not for
# this rule, and a renter's own later edits are theirs.
_OLLAMA_NORMALISER_REL = "opt/instance-tools/lib/ollama-loopback.sh"
_OLLAMA_SOURCE_LINE = ". /opt/instance-tools/lib/ollama-loopback.sh || exit 1"
_OLLAMA_SERVE_LINE = "ollama serve ${OLLAMA_ARGS:-} 2>&1 &"
# `ollama serve`, its alias `ollama start`, and the same two words as adjacent items of an
# argument list (`["ollama", "serve"]`), on one line or across several.
_OLLAMA_STARTS_SERVER = re.compile(r"\bollama[\"']?(?:\s|,)+[\"']?(?:serve|start)\b")
_OLLAMA_IN_DOCKERFILE = re.compile(r"ollama/ollama|ollama-linux-|ollama\.com/install")
_OLLAMA_ENV_VALUE = re.compile(r"^127\.0\.0\.1:([1-9]\d{0,4})$")
_OLLAMA_NORMALISER_CANON = '''#!/bin/bash
# Sourced, not run. Ollama's API has no authentication, so on this image it binds loopback
# and is reached through Caddy only (ADR 0073).
#
# The host part of OLLAMA_HOST is not configurable: whatever it holds, only its port is kept
# and the bind is 127.0.0.1. Nothing here tries to recognise a public address; Ollama
# accepts too many spellings of one.
#
# The launcher sources this directly before it starts the server, so a value that arrives
# from the launch environment, /etc/environment or the workspace .env is corrected. The
# boot stage sources it too, for the port.
#
# This file is pinned: the linter holds its exact text and only the default port differs
# between images (L138). Change both together.
_ollama_addr="${OLLAMA_HOST:-}"
_ollama_addr="${_ollama_addr#*://}"          # scheme
_ollama_addr="${_ollama_addr%%/*}"           # path
_ollama_addr="${_ollama_addr//[[:space:]]/}"
_ollama_port=""
case "$_ollama_addr" in
    *]:*)  _ollama_port="${_ollama_addr##*]:}" ;;   # [v6]:port
    *:*:*) ;;                                       # bare IPv6, which carries no port
    *:*)   _ollama_port="${_ollama_addr##*:}" ;;    # host:port
esac
if ! [[ "$_ollama_port" =~ ^[1-9][0-9]{0,4}$ ]] || (( _ollama_port > 65535 )); then
    _ollama_port=@PORT@
fi
export OLLAMA_HOST="127.0.0.1:${_ollama_port}"
export OLLAMA_PORT="${_ollama_port}"
# Fail closed. The exports above do not take effect on a variable something earlier made
# read-only, and the caller must not start the server on whatever value that left behind.
if [[ "${OLLAMA_HOST:-}" != "127.0.0.1:${_ollama_port}" || "${OLLAMA_PORT:-}" != "${_ollama_port}" ]]; then
    echo "FATAL: could not set OLLAMA_HOST to 127.0.0.1:${_ollama_port}; refusing to continue" >&2
    unset _ollama_addr _ollama_port
    return 1
fi
unset _ollama_addr _ollama_port
'''


def _overlay_text_files(img: Image) -> dict[Path, str]:
    """Every text file in the image's overlay except Markdown, whatever its suffix."""
    out: dict[Path, str] = {}
    if img.root is None:
        return out
    for p in sorted(img.root.rglob("*")):
        if not p.is_file() or p.suffix == ".md" or p.stat().st_size > 1_000_000:
            continue
        try:
            out[p] = p.read_text()
        except (UnicodeDecodeError, OSError):
            continue
    return out


def _code_lines(text: str) -> list[tuple[int, str]]:
    """Logical code lines: blank and comment lines dropped, and a line ending in a backslash
    joined to the next, as the shell joins them. Each keeps the number of its first line.

    Physical lines are not enough. `ollama \\` followed by `serve` is one command, and a line
    ending in a backslash swallows the line after it, so a source line that follows one is
    an argument to something else and never runs. A line ending in `&&`, `||` or `|` also
    continues: after `true ||` the source line is skipped."""
    out: list[tuple[int, str]] = []
    start, buf = 0, None
    for n, line in enumerate(text.splitlines(), 1):
        if buf is None:
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            start, buf = n, ""
        buf += line
        if len(buf) - len(buf.rstrip("\\")) & 1:      # an odd run of backslashes continues the line
            buf = buf[:-1]
            continue
        if buf.rstrip().endswith(("&&", "||", "|")):   # so does a trailing operator: `true ||`
            buf += "\n"                               # then the source line never runs it
            continue
        out.append((start, buf))
        buf = None
    if buf is not None:
        out.append((start, buf))
    return out


def _final_stage_env(instrs, name: str) -> list[str]:
    """Every value the final stage's ENV instructions give `name`, in order."""
    last_from = max((n for n, i in enumerate(instrs) if i.cmd == "FROM"), default=0)
    values = []
    for ins in instrs[last_from:]:
        if ins.cmd != "ENV":
            continue
        try:
            words = shlex.split(ins.value)
        except ValueError:
            words = ins.value.split()
        if words and "=" not in words[0]:          # legacy `ENV KEY value...`
            if words[0] == name:
                values.append(" ".join(words[1:]))
            continue
        values += [w.partition("=")[2] for w in words if w.partition("=")[0] == name]
    return values


def check_ollama_binds_loopback(img: Image) -> Iterable[Finding]:
    """L138 - an image that runs Ollama binds it to loopback, by structure (ADR 0073)."""
    texts = _overlay_text_files(img)
    normaliser = (img.root / _OLLAMA_NORMALISER_REL) if img.root else None
    instrs = parse(img.text)
    starts = [(p, n, l) for p, t in texts.items() if p != normaliser
              for n, l in _code_lines(t) if _OLLAMA_STARTS_SERVER.search(l)]
    starts += [(p, 0, "") for p, t in texts.items() if p != normaliser
               if any("\n" in m.group(0) for m in
                      _OLLAMA_STARTS_SERVER.finditer("\n".join(l for _, l in _code_lines(t))))]
    if not (starts or _OLLAMA_IN_DOCKERFILE.search(img.text)
            or (normaliser is not None and normaliser.exists())):
        return

    def rel(p: Path) -> str:
        return str(p.relative_to(img.dir))

    # 1. The image environment: one literal loopback ENV in the final stage, and the name
    #    in no other Dockerfile instruction (heredoc bodies included).
    values = _final_stage_env(instrs, "OLLAMA_HOST")
    port = None
    if len(values) != 1:
        yield Finding("L138", ERROR, img.name, "Dockerfile",
                      f"the final stage must set `ENV OLLAMA_HOST=127.0.0.1:<port>` exactly once; "
                      f"found {len(values)} (L138)")
    else:
        m = _OLLAMA_ENV_VALUE.match(values[0])
        if not m or int(m.group(1)) > 65535:
            yield Finding("L138", ERROR, img.name, "Dockerfile",
                          f"`ENV OLLAMA_HOST={values[0]}` is not the literal `127.0.0.1:<port>` (L138)")
        else:
            port = m.group(1)
    last_from = max((n for n, i in enumerate(instrs) if i.cmd == "FROM"), default=0)
    for n, ins in enumerate(instrs):
        final_env = n >= last_from and ins.cmd == "ENV"
        if "OLLAMA_HOST" in ins.value and not final_env:
            yield Finding("L138", ERROR, img.name, f"Dockerfile:{ins.line}",
                          f"`OLLAMA_HOST` appears in a {ins.cmd} instruction; in a Dockerfile it "
                          "belongs only in the final stage's ENV (L138)")

    # 2. The pinned normaliser: the one file allowed to set the variable, byte for byte.
    if normaliser is None or not normaliser.exists():
        yield Finding("L138", ERROR, img.name, f"ROOT/{_OLLAMA_NORMALISER_REL}",
                      "missing; an image that runs Ollama ships the pinned loopback normaliser (L138)")
    elif port is not None and texts.get(normaliser) != _OLLAMA_NORMALISER_CANON.replace("@PORT@", port):
        yield Finding("L138", ERROR, img.name, rel(normaliser),
                      "differs from the pinned text held by the linter, with the Dockerfile's port "
                      f"({port}) as its default; change the two together (L138)")

    # 3. The pinned pair: every line that starts the server is exactly the canonical one,
    #    and the statement before it is exactly the source line. Nothing can run between
    #    them, so nothing else in the image can decide the bind.
    for p, t in texts.items():
        if p == normaliser:
            continue
        code = _code_lines(t)
        # A start spread over several lines with no backslash (an argument list in Python) is on no single logical line, so look across them as well.
        for m in _OLLAMA_STARTS_SERVER.finditer("\n".join(l for _, l in code)):
            if "\n" in m.group(0):
                yield Finding("L138", ERROR, img.name, rel(p),
                              f"starts Ollama with a line other than exactly `{_OLLAMA_SERVE_LINE}` "
                              "at the start of the line: the command is spread over several lines (L138)")
        for i, (n, line) in enumerate(code):
            if not _OLLAMA_STARTS_SERVER.search(line):
                continue
            if line != _OLLAMA_SERVE_LINE:
                yield Finding("L138", ERROR, img.name, f"{rel(p)}:{n}",
                              f"starts Ollama with a line other than exactly `{_OLLAMA_SERVE_LINE}` "
                              "at the start of the line; no prefix, wrapper or other spelling (L138)")
            elif i == 0 or code[i - 1][1] != _OLLAMA_SOURCE_LINE:
                yield Finding("L138", ERROR, img.name, f"{rel(p)}:{n}",
                              f"the statement before `ollama serve` is not exactly `{_OLLAMA_SOURCE_LINE}`; "
                              "nothing may run between the normaliser and the server (L138)")
    if not any(l == _OLLAMA_SERVE_LINE for _, _, l in starts):
        yield Finding("L138", ERROR, img.name, "Dockerfile",
                      "ships Ollama but no overlay file starts it with the canonical line; Ollama is "
                      "started only by the image's own launcher (L138)")

    # 4. A tripwire for accidental edits, not the guarantee: the name appears in no other
    #    code line of the overlay. Presence only; no value is read.
    for p, t in texts.items():
        if p == normaliser:
            continue
        for n, line in _code_lines(t):
            if "OLLAMA_HOST" in line:
                yield Finding("L138", ERROR, img.name, f"{rel(p)}:{n}",
                              "names `OLLAMA_HOST`; outside the Dockerfile's ENV only the pinned "
                              "normaliser may read or set it (use `OLLAMA_PORT` for the port) (L138)")


# L092 - a curl that writes a file must use --fail, or an HTTP error body becomes the
# artifact. Blank quoted strings and bare URLs BEFORE looking for flags: `-f` occurs
# inside real URLs (conda-forge), and matching it there is a false pass.
_CURL_WRITES = re.compile(r"\bcurl\b[^\n|;&]*")
_URLISH = re.compile(r"\"[^\"]*\"|'[^']*'|https?://\S+")


def check_curl_download_fails_on_http_error(img: Image) -> Iterable[Finding]:
    """L092 - `curl -o` carries `--fail`, so a 404/504 body never becomes the artifact."""
    # Read the RAW Dockerfile, not code_text, and join backslash continuations before
    # scanning. A hardened curl is usually wrapped across lines, putting `-o` on a
    # different line from `curl`; a scan that stops at the newline sees no `-o`, skips
    # the command as "not writing a file", and silently exempts the exact shape this
    # rule exists to police. code_text cannot be used for the join because it strips the
    # backslashes and keeps the newlines, leaving nothing to join on — so drop comment
    # lines here instead, which is the only thing code_text was wanted for.
    # The mutation test is what caught this; the first draft was decorative.
    _raw = "\n".join(l for l in img.text.splitlines() if not l.lstrip().startswith("#"))
    code = re.sub(r"\\\s*\n\s*", " ", _raw)
    for m in _CURL_WRITES.finditer(code):
        cmd = _URLISH.sub(" URL ", m.group(0))
        if not re.search(r"(?:^|\s)-[A-Za-z]*[oO](?:\s|$)", cmd):
            continue  # not writing a file; whatever consumes it can judge it
        if re.search(r"(?:^|\s)-[A-Za-z]*f[A-Za-z]*(?:\s|$)|--fail", cmd):
            continue
        yield Finding("L092", ERROR, img.name, "Dockerfile",
                      f"`{m.group(0).strip()[:60]}...` writes a file without --fail - curl "
                      f"saves the HTTP ERROR BODY and exits 0, so a 504 page becomes the "
                      f"artifact and the failure surfaces later as nonsense (a 504 HTML page "
                      f"executed as a shell script)")


_CONVERT_RE = re.compile(r"convert-non-vast-image\.sh")


def check_engine_python_declared(img: Image) -> Iterable[Finding]:
    """L101 — an external image declares its engine interpreter before the convert step,
    verifies the mirror in its env-hash RUN, and never installs `--system` after convert
    (ADR 0048). External only."""
    if img.cls != "external":
        return
    instrs = parse(img.text)
    convert = next((k for k, i in enumerate(instrs)
                    if i.cmd == "RUN" and _CONVERT_RE.search(i.exec or i.value)), None)
    if convert is None:
        return
    env_before = " ".join(i.value for i in instrs[:convert] if i.cmd == "ENV")
    m = re.search(r"VAST_ENGINE_PYTHON\s*=\s*(\S+)", env_before)
    py = m.group(1).strip("\"'") if m else ""
    if py == "CHANGEME":
        return          # an unfilled generator skeleton: L040 reports the marker
    if not py or not (py == "none" or py.startswith("/")):
        yield Finding("L101", ERROR, img.name, "Dockerfile",
                      "declare `ENV VAST_ENGINE_PYTHON=<absolute path of the engine's python>` "
                      "(or `none`) BEFORE the convert RUN: the convert script builds /venv/main "
                      "from it and refuses to guess (ADR 0048)")
        return
    if py != "none":
        mi = re.search(r"VAST_ENGINE_IMPORT\s*=\s*(\"[^\"]*\"|\S+)", env_before)
        mods = mi.group(1).strip("\"'").strip() if mi else ""
        if not mods:
            yield Finding("L101", ERROR, img.name, "Dockerfile",
                          "declare `ENV VAST_ENGINE_IMPORT=\"<modules>\"` before the convert RUN: "
                          "the modules venv-mirror verify must import from the engine's files")
        runs = [i for i in instrs if i.cmd == "RUN"]
        last = runs[-1].exec if runs else ""
        m = re.search(r"venv-mirror\s+verify\b[^;&|]*\s--build(?=\s|$)", last)
        e = last.find("env-hash > /.env_hash")
        if not m or e < 0 or m.start() > e:
            yield Finding("L101", ERROR, img.name, "Dockerfile",
                          "the final RUN must run `venv-mirror verify --build --engine-import "
                          "\"${VAST_ENGINE_IMPORT}\"` BEFORE `env-hash > /.env_hash`, so the hash "
                          "describes a mirror that passed")
    for i in instrs[convert + 1:]:
        if i.cmd == "RUN" and re.search(r"\buv\s+pip\s+install\b[^\n;&|]*\s--system\b", i.exec):
            yield Finding("L101", ERROR, img.name, f"Dockerfile:{i.line}",
                          "`uv pip install --system` after the convert step lands in the engine's "
                          "site-packages after /venv/main's mirror was built, so the venv never sees "
                          "it: install with `--python /venv/main/bin/python` (ADR 0048)")


IMAGE_CHECKS: list[Callable[[Image], Iterable[Finding]]] = [
    check_labels, check_env_hash, check_copy_root, check_from_class, check_base_pin,
    check_torch_guard, check_no_auto_backend, check_uv_pip,
    check_conf_triple, check_util_order, check_supervisor_executable,
    check_external_env, check_external_pip_break, check_external_sys_venv_shim_on_path,
    check_ray_version_bounded,
    check_llama_cuda_assert, check_llama_sass_coverage,
    check_vendored_script_is_executed, check_forge_opencv_is_headless,
    check_ai_toolkit_binds_loopback, check_ollama_binds_loopback,
    check_curl_download_fails_on_http_error,
    check_engine_python_declared]


# ---- Repo-level checks (not tied to a single image) -------------------------

# ADR 0012: docs/adr/** is world-readable. Detect high-signal *credential shapes*
# only — near-zero false positives. The words "token"/"key"/"secret" in prose are
# NOT flagged; only a credential-shaped VALUE is. Sensitive specifics belong in the
# linked Jira issue, not the public ADR.
_ENV_IDENT = re.compile(r"^[A-Z][A-Z0-9_]*$")            # e.g. VAST_API_KEY (a reference, not a value)
_SECRET_PLACEHOLDER = re.compile(
    r"^(?:x{3,}|\*{3,}|<.*>|\$\{.*\}|\$[A-Za-z]|change|changeme|redacted|example|"
    r"placeholder|your[_-]|none|null|true|false)", re.I)
_SECRET_PATTERNS: list[tuple[str, str]] = [
    (r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----", "private key block"),
    (r"\bAKIA[0-9A-Z]{16}\b", "AWS access key id"),
    (r"\bgh[posru]_[A-Za-z0-9]{36,}\b", "GitHub token"),
    (r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b", "Slack token"),
    (r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b", "JWT"),
    # a secret-named field assigned a literal high-entropy value (see value guard below)
    (r"(?i)\b(?:api[_-]?key|secret|passwd|password|access[_-]?key|auth[_-]?token)\b"
     r"\s*[:=]\s*[\"']?([A-Za-z0-9+/_\-]{20,})[\"']?", "credential assignment"),
]


def check_adr_secrets(repo: Path) -> Iterable[Finding]:
    """L060 — no committed credential-shaped secret in docs/adr/** (a public repo). ADR 0012:
    the ADR carries the decision + rationale; the sensitive specific lives in the linked Jira
    issue. Prose mentions of 'token'/'key'/'secret' are fine — only a credential-shaped value fires."""
    adr_dir = repo / "docs" / "adr"
    if not adr_dir.is_dir():
        return
    for md in sorted(adr_dir.glob("*.md")):
        text = md.read_text(encoding="utf-8", errors="replace")
        for pat, label in _SECRET_PATTERNS:
            for m in re.finditer(pat, text):
                if m.groups():   # generic assignment: exclude env-var references and placeholders
                    val = m.group(1)
                    if _ENV_IDENT.match(val) or _SECRET_PLACEHOLDER.match(val):
                        continue
                line = text.count("\n", 0, m.start()) + 1
                yield Finding("L060", ERROR, "(repo)", f"{md.relative_to(repo)}:{line}",
                              f"credential-shaped secret in a public ADR ({label}) — move the "
                              "specific to the linked Jira issue (ADR 0012)")
                break   # one finding per pattern per file is enough signal


# ADR 0012: base-image is public, so an internal Jira ticket id (a Vast-internal
# project key) must not appear in any repo file — it leaks the tracker's structure and
# is a dangling reference to a private system for external readers. Explicit prefix set
# (not a generic `[A-Z]{2,5}-\d+`) to keep false positives at zero — extend as new
# internal projects appear. The internal issue links to the public ADR/commit; the
# public repo never names the ticket.
# CS = the customer-escalation project, added 2026-08-17 after a CS- id reached a
# commit message and a shipped test docstring with the rule green: the list named
# three projects and the tracker has more. A prefix list is only as good as its
# completeness, so treat an unlisted project as the expected failure mode rather
# than a surprise — add here first, then fix what it finds.
_INTERNAL_TRACKERS = ("CON", "HOST", "CLN", "CS")
_TICKET_RE = re.compile(r"\b(?:" + "|".join(_INTERNAL_TRACKERS) + r")-[0-9]{1,6}\b")
# .diff/.patch included: docs/panels/ and docs/redteam/ persist review artifacts
# verbatim, and a saved diff leaks a ticket id exactly as a source file does.
_TICKET_SCAN_EXT = {".md", ".yml", ".yaml", ".py", ".sh", ".txt", ".toml", ".cfg",
                    ".ini", ".json", ".diff", ".patch"}
_TICKET_SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build",
                     ".mypy_cache", ".pytest_cache", ".ruff_cache"}


def check_internal_ticket_ids(repo: Path) -> Iterable[Finding]:
    """L061 — no internal tracker ticket id (CON-/HOST-/CLN-…) anywhere in this public repo.
    Scans the working tree (text files + Dockerfiles), including the first-party external/
    wrapper images. See ADR 0012."""
    for path in sorted(repo.rglob("*")):
        rel = path.relative_to(repo)
        if any(part in _TICKET_SKIP_DIRS for part in rel.parts):
            continue
        if not path.is_file() or (path.suffix not in _TICKET_SCAN_EXT and path.name != "Dockerfile"):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        m = _TICKET_RE.search(text)
        if m:
            line = text.count("\n", 0, m.start()) + 1
            yield Finding("L061", ERROR, "(repo)", f"{rel}:{line}",
                          f"internal ticket id {m.group(0)!r} in a public file — remove it; the "
                          "internal tracker links to the ADR/commit, not the reverse (ADR 0012)")


# ---- L068: a listen address built from an unguarded platform port variable ---
#
# `VAST_TCP_PORT_<n>` / `VAST_UDP_PORT_<n>` are injected by the platform only for ports
# the instance publishes -- a template mapping OR an image `EXPOSE`. (This comment used
# to say "ONLY when the template maps that port". That is false; see L073, corrected
# 2026-09-22. It does not change this rule: syncthing's 72299 is neither mapped nor
# EXPOSEd, so the measured failure stands.) Interpolating one unguarded into a listen
# address
# does not fail loudly — it produces a syntactically valid address with an empty
# port, which servers resolve to their OWN default. Measured on a live instance:
#
#   syncthing.sh:  LISTEN_ADDR="tcp://0.0.0.0:${VAST_TCP_PORT_72299}"   # unset
#   config.xml:    <listenAddress>tcp://0.0.0.0:</listenAddress>        # persisted
#   syncthing.log: TCP listener starting (address="[::]:22000")         # its default
#
# Three consequences, all silent: the service binds a port nobody published, so it
# is unreachable and the feature it exists to provide (direct sync) never works; an
# allowlist entry keyed `env:VAST_TCP_PORT_<n>` can never match the port actually
# bound, so the exposure gate reports it forever; and the malformed value is
# PERSISTED to a config file on overlayfs, which outlives the fix.
#
# The guarded idiom already in the tree is the blessed one and keeps this clean:
#   coturn.sh:  -p "${VAST_UDP_PORT_70000:-3478}"
_LISTEN_CTX = re.compile(
    r"(?:tcp|udp|quic|https?|ws|wss)://[^\s\"']*:\s*$"      # scheme://host:<here>
    r"|(?:\b(?:0\.0\.0\.0|127\.0\.0\.1|localhost|\[::\]|\*)):\s*$"   # host:<here>
    r"|--(?:port|listen|listen-address|bind|rfbport|gui-address)[=\s\"']*$",
    re.I)
_VAST_PORT_VAR = re.compile(r"\$\{?(VAST_(?:TCP|UDP)_PORT_[0-9A-Za-z_]+)\}?")
# `${VAR:-x}` / `${VAR:?}` / `${VAR:+x}` are self-guarding; a bare `${VAR}` is not.
_VAST_PORT_GUARDED = re.compile(r"\$\{VAST_(?:TCP|UDP)_PORT_[0-9A-Za-z_]+:[-?+=]")
_GUARD_NEARBY = re.compile(
    r"-n\s+\"?\$\{?(VAST_(?:TCP|UDP)_PORT_[0-9A-Za-z_]+)"      # [[ -n "$VAR" ]]
    r"|-z\s+\"?\$\{?(VAST_(?:TCP|UDP)_PORT_[0-9A-Za-z_]+)"     # [[ -z "$VAR" ]] && ...
    r"|=~\s*\^\[0-9\]"                                         # =~ ^[0-9]+$
    r"|\[\[\s+\"?\$\{?(VAST_(?:TCP|UDP)_PORT_[0-9A-Za-z_]+)")


def _triple_quoted_lines(lines) -> set[int]:
    """Line numbers inside a triple-quoted block, for ANY shipped script.

    `_py_prose_lines` is AST-based and returns nothing for a `.sh`. But the
    biggest single python file in the tree is a heredoc INSIDE a shell script
    (`28-inadvertent-exposure.sh` runs `python3 - <<'PY'`), and its docstrings are
    prose about ports and listen addresses — which is exactly the vocabulary this
    rule matches. Caught the first time L068 ran: it flagged the docstring that
    DESCRIBES the syncthing bug, alongside the bug itself.

    A quote-toggle scanner is cruder than an AST but works on both, and prose is
    all it needs to find.
    """
    out: set[int] = set()
    inside = False
    for n, line in lines:
        ticks = line.count('"""') + line.count("'''")
        if inside:
            out.add(n)
        if ticks % 2:
            if not inside:
                out.add(n)                     # the opening line is prose too
            inside = not inside
    return out


def check_unguarded_listen_port(repo: Path) -> Iterable[Finding]:
    """L068 — a listen address may not interpolate an unguarded VAST_*_PORT_* var.

    Scoped to the interpolation SITE, not to the variable: `VAST_TCP_PORT_*` is
    read all over the tree for perfectly good reasons (building a URL to show a
    user, an `if` test, a log line). Only a use that lands the value in the port
    position of an address can produce the empty-port bind, so only that shape is
    flagged — which is what keeps this from being a false-positive generator.
    """
    for f, rel, lines in _shipped_scripts(repo):
        prose = _triple_quoted_lines(lines) | _py_prose_lines(f)
        guarded_vars: set[str] = set()
        for n, line in lines:
            if n in prose:
                continue                       # a docstring about ports is not a bind
            g = _GUARD_NEARBY.search(line)
            if g:
                guarded_vars.update(x for x in g.groups() if x)
            m = _VAST_PORT_VAR.search(line)
            if not m:
                continue
            var = m.group(1)
            if _VAST_PORT_GUARDED.search(line) or var in guarded_vars:
                continue
            # Is the interpolation in the PORT position of an address?
            before = line[:m.start()]
            if not _LISTEN_CTX.search(before):
                continue
            yield Finding("L068", ERROR, "", rel,
                          f"line {n}: listen address interpolates ${{{var}}} with no "
                          f"guard — the platform injects it only for ports the instance "
                          f"publishes (a template mapping or an image EXPOSE), so when "
                          f"unset this builds an address with an EMPTY "
                          f"port and the server binds its own default instead (measured: "
                          f"syncthing bound [::]:22000). Use ${{{var}:-<default>}}, or "
                          f"guard with [[ -n \"${{{var}}}\" ]] and configure no listener "
                          f"when it is unset")



# ADR 0034. A bridge with no expiry becomes load-bearing, and this repo has the shape
# already: ADR 0031 decision 6a makes a declared deviation expire on EVIDENCE (it becomes
# a violation when it stops reproducing). That works when another assertion covers the
# hazard. When nothing does, a date is the honest substitute — it cannot decide whether
# the mechanism is still needed, only that nobody has looked, which is exactly the
# failure being guarded against.
_EXPIRES_LOOSE = re.compile(r"^#\s*EXPIRES:\s*(.+?)\s*$", re.M)


def check_declared_expiry(repo: Path) -> Iterable[Finding]:
    """L077 — a script declaring `EXPIRES:` must still be in date, and the date must parse."""
    roots = [repo / "ROOT"]
    roots += sorted(repo.glob("derivatives/**/ROOT"))
    roots += sorted(repo.glob("external/*/ROOT"))
    today = datetime.date.today()
    for root in roots:
        if not root.is_dir():
            continue
        for f in sorted(root.rglob("*.sh")):
            try:
                text = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            m = _EXPIRES_LOOSE.search(text)
            if not m:
                continue
            rel = str(f.relative_to(repo))
            raw = m.group(1)
            try:
                when = datetime.date.fromisoformat(raw)
            except ValueError:
                # Fail closed. An unparseable date is not "no expiry", it is an expiry
                # nobody can act on — the decorative form this rule exists to forbid.
                yield Finding("L077", ERROR, "(repo)", rel,
                              f"EXPIRES: {raw!r} is not a YYYY-MM-DD date — an expiry that "
                              "cannot be evaluated is decorative, which is how a bridge "
                              "becomes permanent (ADR 0034)")
                continue
            if when < today:
                yield Finding("L077", ERROR, "(repo)", rel,
                              f"declared EXPIRES: {when} has passed — either delete the "
                              "mechanism (and ship the retraction it owes, per "
                              "docs/invariants.md on removing a managed variable) or "
                              "extend the date deliberately (ADR 0034)")
            else:
                yield Finding("L077", WARN, "(repo)", rel,
                              f"temporary mechanism, EXPIRES: {when} — revisit before then")


# RFC 2606 reserves `.invalid` precisely so it can never resolve; a loopback literal
# cannot leave the box either. Anything else — including an empty value — is treated as
# reaching the outside world, because the DEFAULT is production (L079).
_UNREACHABLE_REPORT_ADDR = re.compile(
    r"^\w+://(?:[^/@]*@)?(?:[^/:]+\.invalid|127\.0\.0\.1|\[::1\]|localhost)(?::\d+)?(?:/|$)", re.I)


def check_serverless_gate_cannot_reach_production(repo: Path) -> Iterable[Finding]:
    """L079 — a serverless QA cell must not be able to POST to the real autoscaler."""
    wfdir = repo / ".github" / "workflows"
    if not wfdir.is_dir():
        return
    import yaml  # lazy
    for wf in sorted(wfdir.iterdir()):
        if wf.suffix not in (".yml", ".yaml") or not wf.is_file():
            continue
        try:
            data = yaml.safe_load(wf.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        for jobname, job in (data.get("jobs") or {}).items():
            if not isinstance(job, dict) or not str(job.get("uses", "")).endswith("qa-gate.yml"):
                continue
            env = str((job.get("with") or {}).get("extra_env", "") or "")
            pairs = dict(
                ln.split("=", 1) for ln in env.splitlines()
                if "=" in ln and not ln.lstrip().startswith("#"))
            declared = pairs.get("SERVERLESS", "").strip().lower() == "true"
            inferred = bool(pairs.get("MASTER_TOKEN", "").strip()
                            and pairs.get("REPORT_ADDR", "").strip())
            if not (declared or inferred):
                continue                   # the worker never starts; nothing to post
            addr = pairs.get("REPORT_ADDR", "").strip()
            if not addr:
                yield Finding("L079", ERROR, "-", f".github/workflows/{wf.name}",
                              f"job `{jobname}` enables serverless but sets no REPORT_ADDR — "
                              f"unset does not mean nowhere, it means "
                              f"https://run.vast.ai (start_server.sh and the SDK both default "
                              f"to it), so this cell posts worker status to the PRODUCTION "
                              f"autoscaler from a disposable QA instance")
            elif not _UNREACHABLE_REPORT_ADDR.match(addr):
                yield Finding("L079", ERROR, "-", f".github/workflows/{wf.name}",
                              f"job `{jobname}` points REPORT_ADDR at {addr!r}, which is not a "
                              f"provably unreachable address — use a host under the RFC 2606 "
                              f"`.invalid` TLD or a loopback literal, so the cell cannot reach "
                              f"any live endpoint whatever it is renamed to")


# UNSECURED disables the pubkey gate AND per-request signature verification
# (__check_signature returns True immediately). Legitimate in a QA gate's extra_env,
# never in a template a customer could launch or copy from (L080).
_UNSECURED_DECL = re.compile(r"(?m)^\s*(?:-\s*)?[\"']?UNSECURED[\"']?\s*[:=]")


def check_no_template_declares_unsecured(repo: Path) -> Iterable[Finding]:
    """L080 — UNSECURED is QA scaffolding; it must not live in a template."""
    for tpl in sorted(repo.rglob("templates/**/template.yml")):
        if ".git" in tpl.parts:
            continue
        try:
            text = tpl.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for lineno, raw in enumerate(text.splitlines(), 1):
            line = raw.split("#", 1)[0]
            if _UNSECURED_DECL.match(line):
                yield Finding("L080", ERROR, "-", str(tpl.relative_to(repo)) + f":{lineno}",
                              "template declares UNSECURED — it disables the pubkey gate and makes "
                              "__check_signature accept every request unverified, so a live worker "
                              "launched from this template would serve unauthenticated. It is QA "
                              "scaffolding and belongs in the gate's extra_env, which a copied "
                              "template cannot pick up (L079, L080)")


# `ss -tln` columns: State Recv-Q Send-Q Local:Port Peer:Port. For a LISTENER the peer
# column is ALWAYS 0.0.0.0:* / [::]:*, so a whole-line match for a wildcard address is
# true for every listener regardless of its actual bind (L082).
_SS_INVOCATION = re.compile(r"\bss\s+-[a-zA-Z]*t[a-zA-Z]*l[a-zA-Z]*n")
_WILDCARD_ADDR = re.compile(r"0\\?\.0\\?\.0\\?\.0|\\\[::\\\]|\[::\]")
# Evidence the LOCAL field was isolated before matching.
# Only the SHARED helpers count. A bare `$4` was accepted as proof of correctness, and
# that is precisely how 67-service-functionality's awk passed lint while reporting the
# first listener on the box (sshd on :22): its program had been destroyed by shell
# quoting into a constant-true pattern, and it still contained a `$4`. Hand-rolled ss
# parsing has been wrong every time it has been written here.
_LOCAL_FIELD = re.compile(r"listener_local_addr|listener_is_public|listener_owner")


def check_bind_address_reads_the_local_field(repo: Path) -> Iterable[Finding]:
    """L082 — a bind-address verdict must come from ss's LOCAL column, not the whole line."""
    roots = [repo / "ROOT/opt/instance-tools/tests"]
    roots += sorted((repo / "derivatives").rglob("ROOT/opt/instance-tools/tests"))
    roots += sorted((repo / "external").rglob("ROOT/opt/instance-tools/tests"))
    for root in roots:
        if not root.is_dir():
            continue
        for sh in sorted(root.rglob("*.sh")):
            try:
                body = sh.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for lineno, raw in enumerate(body.splitlines(), 1):
                # Comment-stripped: the files that DOCUMENT this trap quote the broken
                # form verbatim, and firing on the explanation is the trap one level up.
                line = _strip_comment(raw)
                if not _SS_INVOCATION.search(line) or not _WILDCARD_ADDR.search(line):
                    continue
                if _LOCAL_FIELD.search(line):
                    continue
                try:
                    rel = str(sh.relative_to(repo))
                except ValueError:
                    rel = sh.name
                yield Finding("L082", ERROR, "-", f"{rel}:{lineno}",
                              "decides a bind address by matching an `ss` line as a whole — the peer "
                              "column is 0.0.0.0:* for EVERY listener, so this is true regardless of "
                              "what the socket actually bound to. Extract the local address (field 4) "
                              "and match that, anchored (L082)")


# lib.sh: `fail_later LABEL MSG`. A third argument is dropped and the prose fragment
# becomes the label (L083).
_FAIL_LATER_CALL = re.compile(r"\bfail_later\s+(.*)$")

def _quoted_arg_count(text: str) -> int:
    """Count TOP-LEVEL double-quoted arguments in a shell call's argument text.

    Command substitutions are skipped, quotes and all. A naive quote count reported
    `fail_later "label" "msg: $(echo "$x" | tail -3)"` as three arguments — the two
    quotes inside the substitution are not argument boundaries, they are nested shell.
    That was a false ERROR on a correct call, which is the failure mode a linter can
    least afford.
    """
    n, i, depth = 0, 0, 0
    quote = ""            # "" | '"' | "'"
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2; continue

        # Inside a command substitution nothing else matters until it closes. Quotes in
        # there belong to the nested shell, not to this call's arguments.
        if depth:
            if text[i:i + 2] == "$(":
                depth += 1; i += 2; continue
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
            i += 1; continue

        # A `$( )` is STILL a substitution inside double quotes — that is the whole point
        # of `"msg: $(echo "$x")"`. Treating the inner quotes as argument boundaries made
        # that read as three arguments and reported a correct call as a defect.
        if quote != "'" and text[i:i + 2] == "$(":
            depth += 1; i += 2; continue

        if quote:
            if c == quote:
                quote = ""
            i += 1; continue

        # The CALL ends at the first unquoted statement separator. Counting past it made
        # `fail_later "a" "b"; echo "c"` read as three arguments.
        if c in ";&|":
            break
        if c in "\"'":
            n += 1
            quote = c
        i += 1
    return n


def _shipped_test_files(repo: Path):
    roots = [repo / "ROOT/opt/instance-tools/tests"]
    roots += sorted((repo / "derivatives").rglob("ROOT/opt/instance-tools/tests"))
    roots += sorted((repo / "external").rglob("ROOT/opt/instance-tools/tests"))
    for root in roots:
        if not root.is_dir():
            continue
        for sh in sorted(root.rglob("*.sh")):
            yield sh


def check_fail_later_arity(repo: Path) -> Iterable[Finding]:
    """L083 — fail_later takes LABEL and MSG; a third arg is silently dropped."""
    for sh in _shipped_test_files(repo):
        try:
            body = sh.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        # Join line continuations first: the offending calls split prose across them.
        joined, buf, start = [], "", 0
        for lineno, raw in enumerate(body.splitlines(), 1):
            line = _strip_comment(raw)
            if not buf:
                start = lineno
            buf += line.rstrip("\\")
            if line.rstrip().endswith("\\"):
                continue
            joined.append((start, buf)); buf = ""
        for lineno, line in joined:
            m = _FAIL_LATER_CALL.search(line)
            if not m or "()" in line:
                continue
            if _quoted_arg_count(m.group(1)) > 2:
                yield Finding("L083", ERROR, "-",
                              f"{sh.relative_to(repo)}:{lineno}",
                              "fail_later called with more than two arguments — lib.sh takes "
                              "LABEL and MSG, so the extra is DROPPED and the prose fragment "
                              "becomes the FAILURES label (L083)")


# Match the capture and its fallback inside ONE command substitution. Two earlier forms
# were both wrong and in opposite directions: a per-line regex missed the real defect
# entirely (the `curl` and the `|| echo` sit either side of a line continuation), and a
# whole-line form fired on `code=$(curl -w '%{http_code}' …); [[ … ]] || echo WARN`,
# where the fallback belongs to a LATER statement and is correct.
_CURL_CODE_FALLBACK = re.compile(
    r"\$\((?:[^()]|\$\([^()]*\))*%\{http_code\}(?:[^()]|\$\([^()]*\))*\|\|\s*echo",
    re.S)


def check_curl_status_capture(repo: Path) -> Iterable[Finding]:
    """L084 — no `|| echo` after a %{http_code} capture; --max-time meets L070's floor."""
    for sh in _shipped_test_files(repo):
        try:
            body = sh.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        # Join line continuations before matching: the defect this rule exists for spans
        # one, and a per-line scan could not see it.
        joined, buf, start = [], "", 0
        for lineno, raw in enumerate(body.splitlines(), 1):
            line = _strip_comment(raw)
            if not buf:
                start = lineno
            buf += line.rstrip("\\")
            if line.rstrip().endswith("\\"):
                continue
            joined.append((start, buf)); buf = ""
        if buf:
            joined.append((start, buf))
        for lineno, line in joined:
            if _CURL_CODE_FALLBACK.search(line):
                yield Finding("L084", ERROR, "-", f"{sh.relative_to(repo)}:{lineno}",
                              "`curl -w '%{http_code}' … || echo …` — curl writes the template "
                              "THEN exits non-zero, so the fallback APPENDS and the capture "
                              "becomes e.g. `000000`, matching no arm the author wrote. curl "
                              "already emits 000 (L084)")


_TEST_TIMEOUT_HDR = re.compile(r"^#\s*TEST_TIMEOUT=(\d+)", re.M)
_READY_DEFAULT = re.compile(r"^\s*\w*(?:TIMEOUT|_TIMEOUT)\w*=\"?\$\{[A-Z_]+:-(\d+)\}", re.M)


def check_test_timeout_covers_its_waits(repo: Path) -> Iterable[Finding]:
    """L085 — the file's TEST_TIMEOUT must exceed every readiness default it declares."""
    for sh in _shipped_test_files(repo):
        try:
            body = sh.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        hdr = _TEST_TIMEOUT_HDR.search(body)
        if not hdr:
            continue
        budget = int(hdr.group(1))
        for m in _READY_DEFAULT.finditer(body):
            val = int(m.group(1))
            if val >= budget:
                lineno = body[:m.start()].count("\n") + 1
                yield Finding("L085", ERROR, "-", f"{sh.relative_to(repo)}:{lineno}",
                              f"a readiness default of {val}s is not less than this file's own "
                              f"`# TEST_TIMEOUT={budget}` — runner.sh execs the test under "
                              f"`timeout {budget}`, so the wait is killed mid-flight and reported "
                              f"as a bare timeout naming no check (L085)")


_SERVICE_RUNNING_GUARD = re.compile(r"\bservice_running\b[^\n]*&&[^\n]*\bwait_for_port\b")


def check_running_is_not_a_serving_verdict(repo: Path) -> Iterable[Finding]:
    """L086 — RUNNING plus a port wait must be assert_service_serving, not an `if` guard."""
    for sh in _shipped_test_files(repo):
        try:
            body = sh.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for lineno, raw in enumerate(body.splitlines(), 1):
            line = _strip_comment(raw)
            if _SERVICE_RUNNING_GUARD.search(line):
                yield Finding("L086", ERROR, "-", f"{sh.relative_to(repo)}:{lineno}",
                              "`service_running … && wait_for_port …` as a guard collapses "
                              "'not configured', 'RUNNING but never bound' and 'no such program' "
                              "into one silent skip — a hung service reports ALL TESTS PASSED. "
                              "Use assert_service_serving and decide 'configured' positively (L086)")



# L087 — a CUDA label for an upstream image must come from the artifact (ADR 0035).
# Matches a literal like `"cuda":"13.0"` or `cuda: "12.9"` being assigned as a build
# matrix value. The evidence that a step did the right thing instead is that it reads
# CUDA_VERSION out of the image config.
_CUDA_LITERAL = re.compile(r'["\']?cuda["\']?\s*:\s*["\'][0-9]+\.[0-9]+["\']')


def check_upstream_cuda_label_comes_from_the_artifact(repo: Path) -> Iterable[Finding]:
    """L087 — an upstream image's CUDA label is read, not inferred from its tag name."""
    wfdir = repo / ".github" / "workflows"
    if not wfdir.is_dir():
        return
    import yaml  # lazy
    for wf in sorted(wfdir.iterdir()):
        if wf.suffix not in (".yml", ".yaml") or not wf.is_file():
            continue
        text = wf.read_text(encoding="utf-8", errors="replace")
        # Scope: only workflows that resolve SOMEONE ELSE'S image by tag. A matrix
        # naming our own pytorch base is a build input, not a claim about a foreign
        # artifact, and must not be caught here.
        if "check-dockerhub-release" not in text:
            continue
        try:
            data = yaml.safe_load(text)
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        for jobname, job in (data.get("jobs") or {}).items():
            if not isinstance(job, dict):
                continue
            for step in (job.get("steps") or []):
                if not isinstance(step, dict):
                    continue
                run = str(step.get("run") or "")
                if not run or not _CUDA_LITERAL.search(run):
                    continue
                # PER STEP: a sibling step reading the artifact does not excuse this
                # one. That is exactly how build-vllm-omni.yml kept a hardcoded
                # nightly label after its release path was converted.
                if "CUDA_VERSION" in run:
                    continue
                name = step.get("name") or step.get("id") or "<unnamed>"
                yield Finding("L087", ERROR, "-", f".github/workflows/{wf.name}",
                              f"job `{jobname}` step `{name}` assigns a literal CUDA version to "
                              f"an upstream image's build matrix — read it from the artifact "
                              f"(`docker buildx imagetools inspect --format '{{{{ json .Image }}}}'` "
                              f"then CUDA_VERSION) and fail rather than guess, because upstream "
                              f"re-points tags without renaming them (ADR 0035)")



# L135 - a nightly step that builds several upstream lines leaves a stale one out
# (ADR 0072). Evidence of the check is the step reading the image's `created` time.
_NIGHTLY_LOOP = re.compile(r"^\s*for\s+\w+\s+in\s+([^;\n]+?)\s*;?\s*do\b", re.M)
_READS_CREATED = re.compile(r"\.created\b")


def check_nightly_lines_are_current(repo: Path) -> Iterable[Finding]:
    """L135 - each upstream nightly line's age is read and a stale line is left out."""
    wfdir = repo / ".github" / "workflows"
    if not wfdir.is_dir():
        return
    import yaml  # lazy
    for wf in sorted(wfdir.iterdir()):
        if wf.suffix not in (".yml", ".yaml") or not wf.is_file():
            continue
        text = wf.read_text(encoding="utf-8", errors="replace")
        if "check-dockerhub-release" not in text:
            continue
        try:
            data = yaml.safe_load(text)
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        for jobname, job in (data.get("jobs") or {}).items():
            if not isinstance(job, dict):
                continue
            for step in (job.get("steps") or []):
                if not isinstance(step, dict):
                    continue
                run = str(step.get("run") or "")
                lines = [m.group(1).split() for m in _NIGHTLY_LOOP.finditer(run)]
                if not any(len(w) > 1 and any("nightly" in x for x in w) for w in lines):
                    continue
                if _READS_CREATED.search(run):
                    continue
                name = step.get("name") or step.get("id") or "<unnamed>"
                yield Finding("L135", ERROR, "-", f".github/workflows/{wf.name}",
                              f"job `{jobname}` step `{name}` builds several upstream nightly "
                              f"lines without reading their age - upstream stops publishing a "
                              f"line without deleting its tag, and one frozen line blocks the "
                              f"manifest merge for every cell. Read `created` from the image "
                              f"config and leave a stale line out (ADR 0072)")


# L088 - a test that sources a sibling helper must ship it. `$(dirname "$0")/NAME`
# where NAME is a bare filename; `/../lib.sh` and friends are path segments, not
# siblings, and are deliberately not matched.
_SIBLING_REF = re.compile(r'\$\(dirname\s+"\$0"\)/([A-Za-z0-9_][A-Za-z0-9_.-]*)')


def check_a_test_ships_the_sibling_it_reaches_for(repo: Path) -> Iterable[Finding]:
    """L088 - a referenced sibling helper exists beside the test that needs it."""
    for sh in sorted(repo.rglob("opt/instance-tools/tests/**/*.sh")):
        if not sh.is_file():
            continue
        try:
            text = sh.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for name in dict.fromkeys(_SIBLING_REF.findall(text)):
            if (sh.parent / name).exists():
                continue
            yield Finding("L088", ERROR, "-", str(sh.relative_to(repo)),
                          f"reaches for `{name}` beside it but that file is not in "
                          f"{sh.parent.relative_to(repo)} - a suite copied file-by-file "
                          f"instead of directory-by-directory ships without its helper, "
                          f"and the gap only surfaces on a rented GPU")


# L094 - a declared in-image copyleft licence path must resolve.
_LIC_ENTRY = re.compile(r"^## (?P<app>.+?)$(?P<body>.*?)(?=^## |\Z)", re.M | re.S)
_LIC_KIND = re.compile(r"\*\*License:\*\*\s*(?P<lic>[^\n]+)")
_LIC_PATH = re.compile(r"\*\*License file in image:\*\*\s*`(?P<p>[^`]+)`")
_LIC_COPYLEFT = re.compile(r"\bAGPL\b|\bGPL-[23]", re.I)
# Paths that only exist after a build: an upstream clone, or a versioned install dir.
# Checking these statically would be guessing, so they are declared out of scope rather
# than silently passed.
_LIC_RUNTIME = ("$WORKSPACE", "/opt/workspace-internal", "/opt/blender", "/opt/voicebox")


def check_copyleft_licence_path_resolves(repo: Path) -> Iterable[Finding]:
    """L094 - a copyleft entry declares a licence path, and an image-provided one exists."""
    for lm in sorted(repo.rglob("*/LICENSES.md")):
        if "/pcl/" in str(lm):
            continue
        root = lm.parent                      # the ROOT* overlay the file sits in
        try:
            text = lm.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        rel = lm.relative_to(repo)
        for m in _LIC_ENTRY.finditer(text):
            body, app = m.group("body"), m.group("app").strip()
            kind = _LIC_KIND.search(body)
            if not kind or not _LIC_COPYLEFT.search(kind.group("lic")):
                continue
            pm = _LIC_PATH.search(body)
            if not pm:
                yield Finding("L094", ERROR, "-", str(rel),
                              f"`{app}` is declared copyleft but names no "
                              f"`**License file in image:**` - GPL/AGPL require the licence "
                              f"text to accompany the program, and nothing here says where "
                              f"it ships")
                continue
            path = pm.group("p").strip()
            if path.startswith(_LIC_RUNTIME):
                continue                      # only exists after a build; not our claim to check
            cand = root / path.lstrip("/")
            if not cand.exists():
                yield Finding("L094", ERROR, "-", str(rel),
                              f"`{app}` declares its licence ships at `{path}`, but "
                              f"{cand.relative_to(repo)} is not in the overlay - the image "
                              f"would convey copyleft code while pointing at a licence that "
                              f"is not there")

# L093 — a test suite must not fail on the error its own sibling test provokes.
# The sentinel is defined by contract_check.py and posted to the engine on purpose;
# the engine REFUSING it is the assertion succeeding, and the refusal is what gets
# logged. An engine that does not refuse logs nothing, so it has nothing to excuse —
# and each suite already declares which it is, in ENGINE["deviations"].
_NO_SUCH_MODEL_DEF = re.compile(r'^NO_SUCH_MODEL\s*=\s*["\']([^"\']+)["\']', re.M)
_LOG_SCAN_CALL = re.compile(r'check_log_errors\s+"([^"]+)"\s+"([^"]+)"\s*(.*)$')
# `"error-unknown-model":` as a key of the deviations dict. A suite that declares this
# has MEASURED that its engine answers the probe 200 and serves normally.
_DECLARES_UNKNOWN_MODEL_DEVIATION = re.compile(
    r'"deviations"\s*:\s*\{.*?"error-unknown-model"\s*:', re.S)


def _contract_probe_suites(repo: Path):
    """(suite_dir, engine_label, sentinel) for every *.d suite whose probe actually
    provokes an engine-side error.

    A suite is in scope only when its contract_check.py defines the sentinel AND does
    NOT declare the `error-unknown-model` deviation. That deviation is the suite's own
    measured statement that the engine answers HTTP 200 and serves whatever it loaded
    (docs/invariants.md: SGLang and llama.cpp both do). No refusal means no log line
    means nothing to exclude, and demanding the string anyway would be a no-op paste.

    Reading the same declaration the suite asserts against is what stops the two
    drifting: the deviations are self-expiring, so the day an engine starts refusing,
    the deviation becomes a violation, the entry goes, and this rule arms itself.

    The engine label is the suite stem: `vllm.d` -> `vllm`, `vllm-omni.d` ->
    `vllm-omni`. That is the string the suite passes to check_log_errors for its own
    engine, and it is what separates the engine log from a sidecar's.
    """
    roots = [repo / "ROOT"]
    roots += sorted((repo / "derivatives").rglob("ROOT/opt/instance-tools/tests"))
    roots += sorted((repo / "external").rglob("ROOT/opt/instance-tools/tests"))
    seen = set()
    for root in roots:
        tests = root if root.name == "tests" else root / "opt/instance-tools/tests"
        if not tests.is_dir() or tests in seen:
            continue
        seen.add(tests)
        for sub in sorted(tests.iterdir()):
            if not sub.is_dir() or not sub.name.endswith(".d"):
                continue
            cc = sub / "contract_check.py"
            if not cc.is_file():
                continue
            text = cc.read_text(encoding="utf-8", errors="replace")
            m = _NO_SUCH_MODEL_DEF.search(text)
            if not m:
                continue
            if _DECLARES_UNKNOWN_MODEL_DEVIATION.search(text):
                continue               # measured: this engine does not refuse
            yield sub, sub.name[:-2], m.group(1)


def check_probe_artifact_is_excluded_from_its_own_log_scan(repo: Path) -> Iterable[Finding]:
    """L093 — the engine-log scan must exclude the sibling contract probe's sentinel."""
    for sub, engine, sentinel in _contract_probe_suites(repo):
        matched_any = False
        for sh in sorted(sub.glob("*.sh")):
            try:
                body = sh.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for lineno, raw in enumerate(body.splitlines(), 1):
                m = _LOG_SCAN_CALL.search(_strip_comment(raw))
                if not m or m.group(1) != engine:
                    continue           # a sidecar log never sees the probe
                matched_any = True
                exclude = m.group(3).strip()
                # The exclusion is the THIRD argument. A sentinel that lands in a
                # fourth argument, or anywhere else on the line, is decorative:
                # check_log_errors reads only $3.
                if not (exclude.startswith('"') and exclude.endswith('"')
                        and exclude.count('"') == 2):
                    yield Finding("L093", ERROR, "-", f"{sh.relative_to(repo)}:{lineno}",
                                  f"the {engine} log scan must pass its exclusions as ONE "
                                  f"quoted third argument — check_log_errors reads only $3, "
                                  f"so anything after it is silently dropped (L093)")
                    continue
                alts = [a for a in exclude[1:-1].split("|") if a]
                if sentinel in alts:
                    continue
                extra = (" — it appears on the line but not as an alternative of $3, "
                         "so the ERE never matches it") if sentinel in exclude else ""
                yield Finding("L093", ERROR, "-", f"{sh.relative_to(repo)}:{lineno}",
                              f"this scans the {engine} log for ERROR/CRITICAL but does not "
                              f"exclude {sentinel}{extra}, which {sub.name}/contract_check.py "
                              f"posts to the engine ON PURPOSE — a re-run of the suite fails "
                              f"on its own probe from the previous run (L093)")
        if not matched_any:
            yield Finding("L093", ERROR, "-", str(sub.relative_to(repo)),
                          f"this suite defines the {sentinel} probe and does not declare the "
                          f"error-unknown-model deviation, but has no "
                          f"`check_log_errors \"{engine}\" ...` call — the engine log can no "
                          f"longer be identified, so the probe-artifact exclusion is "
                          f"unenforceable here (L093)")



# L095 — a `#` inside a block-scalar `if:` is not a comment, it is part of the
# expression. YAML folds it in and the workflow stops parsing entirely.
def _blank_quoted(expr: str) -> str:
    """Blank single/double-quoted spans so a legal `'#skip'` cannot look like a comment."""
    out, quote = [], None
    for ch in expr:
        if quote:
            out.append(" ")
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
            out.append(" ")
        else:
            out.append(ch)
    return "".join(out)


def _walk_if_values(node):
    """Yield every value of an `if:` key anywhere in the workflow tree."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "if" and isinstance(v, str):
                yield v
            yield from _walk_if_values(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk_if_values(v)


def check_workflow_if_has_no_folded_comment(repo: Path) -> Iterable[Finding]:
    """L095 — a workflow `if:` block scalar must not carry a `#` comment line."""
    wfdir = repo / ".github" / "workflows"
    if not wfdir.is_dir():
        return
    import yaml  # lazy
    for wf in sorted(wfdir.iterdir()):
        if wf.suffix not in (".yml", ".yaml") or not wf.is_file():
            continue
        try:
            data = yaml.safe_load(wf.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue                       # malformed YAML is a different problem
        for expr in _walk_if_values(data):
            if "#" not in _blank_quoted(expr):
                continue
            frag = expr[max(0, _blank_quoted(expr).index("#") - 40):][:110]
            yield Finding("L095", ERROR, "-", str(wf.relative_to(repo)),
                          "a `#` comment inside this block-scalar `if:` is folded INTO "
                          "the expression, so the whole workflow fails to parse before "
                          "any job is created (no step log, no Slack alert, "
                          "workflow_dispatch refused with HTTP 422). Move the prose "
                          f"above the `if:` key. Near: ...{frag.strip()}... (L095)")



# L096 — a vLLM-derived image must install the engine's audio extra and prove it imports.
_VLLM_BASE_ARG = re.compile(r"^ARG\s+\w*VLLM\w*BASE\s*=\s*(vllm/vllm-[\w.-]+)", re.M)
_AUDIO_INSTALLER = "tools/install-vllm-audio-extras.sh"


def check_vllm_audio_extra_is_installed(repo: Path) -> Iterable[Finding]:
    """L096 — vLLM's audio extra is installed from metadata, and imported to prove it."""
    for df in sorted(repo.glob("external/*/Dockerfile")):
        try:
            text = df.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        if not _VLLM_BASE_ARG.search(text):
            continue                       # not a vLLM-derived image; the extra is vLLM's
        rel = df.relative_to(repo)
        if _AUDIO_INSTALLER not in text:
            yield Finding("L096", ERROR, "-", str(rel),
                          f"builds FROM a vLLM upstream image but never runs "
                          f"{_AUDIO_INSTALLER} - /v1/audio/transcriptions and "
                          f"/v1/audio/translations are registered by the engine and would "
                          f"answer 400 for every request (L096)")
            continue
        script = repo / _AUDIO_INSTALLER
        if not script.exists():
            yield Finding("L096", ERROR, "-", str(rel),
                          f"runs {_AUDIO_INSTALLER}, which is not in the tree (L096)")
            continue
        body = script.read_text(encoding="utf-8", errors="replace")
        if "Requires-Dist" not in body:
            yield Finding("L096", ERROR, "-", _AUDIO_INSTALLER,
                          "does not read the extra from vLLM's own metadata "
                          "(`Requires-Dist`) - a hardcoded package list is wrong for some "
                          "engine tag this same Dockerfile builds (L096)")
        if "import_module" not in body:
            yield Finding("L096", ERROR, "-", _AUDIO_INSTALLER,
                          "installs the extra without importing it - installing is not "
                          "resolving, and an unimportable wheel leaves the audio routes "
                          "failing exactly as before (L096)")



# L097 — a workflow cannot require a test the image it builds does not ship.
#
# The require-set is read by PARSING the workflow, not by matching lines.
#
# What the replaced regex (`require_tests:\s*(?P<v>[^\n]+)`) actually got wrong, measured
# shape by shape rather than asserted: ONE thing. `\s*` stops at the block-scalar
# indicator, so a folded (`>-`) or literal (`|`) value was captured as the literal `>-`
# and every name on the following lines was invisible -- a SILENT pass, and the shape
# these values naturally take, because they run past 150 characters and this repo already
# writes long values that way (it is why L095 exists). A folded list whose SECOND half
# held the deleted test therefore passed here and failed on a rented GPU: the failure
# this rule exists to prevent, reproduced by the rule.
#
# Recorded because an earlier version of this comment got it wrong: a blank line above
# the key and a file with no trailing newline are the SAME defect, not two more -- they
# read correctly unless the value is a block scalar. And `with: { require_tests: ... }`
# flow mapping was never broken by that regex at all; it broke under an intermediate fix
# that is not in this history. Knowing what actually broke is what licenses any claim
# about what is still broken.
#
# yaml.safe_load hands back the RESOLVED value, so every SCALAR style is covered at once
# -- the claim stops there, deliberately. Two non-scalar shapes were live counterexamples
# and are handled explicitly rather than assumed away: a `.yaml` workflow (invisible to a
# `*.yml` glob) and a value that is a sequence or mapping (dropped by an isinstance
# check). Both are now read or WARNed. L095 already took this route for `if:` and says so
# in its own text; every workflow in this repo parses.
#
# Parsing also gives the scope the rule's name claims. Reading the file as text pooled
# every `template_dir` and every require-set in it, so in a workflow with two cells a
# name valid for one satisfied the other, and prose in an input's `description:` was read
# as a value. `jobs.<id>.with` pairs them per job. `_serverless_gate_callers` above
# already parses per job for the same reason (L073) -- this is the second such walker in
# this file, and the right pattern was in it through two earlier attempts at this rule.
#
# Both patterns are matched against WHOLE TOKENS, split the way the consumers split them
# (runner.sh: `${INSTANCE_TEST_REQUIRE_PASS//,/ }` then `read -ra`; qa_verdict.py's
# parse_required: `replace(",", " ").split()`). Searching the value for matches instead
# let everything that matched NEITHER pattern vanish, and let a partial match stand in
# for the token: `foo-base/60-gpu-cuda` was read as `base/60-gpu-cuda` and passed.
_TEST_NAME = re.compile(r"(?:base|[A-Za-z0-9._-]+\.d)/[0-9]+[A-Za-z0-9._-]*")
# Anything shaped like a test reference, INCLUDING the forms _TEST_NAME cannot resolve.
# _TEST_NAME requires a digit after the slash; runner.sh imposes no such convention and
# no rule enforces one, so `x.d/serverless-missing` used to vanish from the required set
# without a word -- a silent drop inside the rule whose whole subject is silent drops.
# runner.sh also discovers tests recursively (`find "$d" -name '*.sh'`), so a nested
# `x.d/sub/10-y` is a name it can produce: carried, not resolved, and said so.
_TEST_REF = re.compile(r"(?:base|[A-Za-z0-9._-]+\.d)/[A-Za-z0-9._/-]+")
_REQUIRE_ENV_KEY = "INSTANCE_TEST_REQUIRE_PASS"
_ENV_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
# Sentinel for "this key is present and this check cannot read it".
_UNREADABLE = object()


def _suite_dirs(root: Path) -> dict[str, Path]:
    """The test suites one image ships, by directory name."""
    out: dict[str, Path] = {}
    for tests in sorted(root.glob("ROOT*/opt/instance-tools/tests")):
        for suite in sorted(tests.iterdir()):
            if suite.is_dir():
                out.setdefault(suite.name, suite)
    return out


def _job_with_blocks(data: object) -> Iterable[tuple[str, dict]]:
    """Each job's `with:` mapping — the inputs it passes to the workflow it calls.

    Scoped to `jobs`, which is what keeps an input DECLARATION out of the results:
    qa-gate.yml describes `require_tests` in a `description: >-` under
    `on.workflow_call.inputs`, and a text scan reads that prose as a value.
    """
    jobs = data.get("jobs") if isinstance(data, dict) else None
    if not isinstance(jobs, dict):
        return
    for jid, job in sorted(jobs.items()):
        if isinstance(job, dict) and isinstance(job.get("with"), dict):
            yield str(jid), job["with"]


def _require_declarations(w: dict) -> Iterable[tuple[str, str]]:
    """The require-set declarations in one job's `with:`, as (where, value).

    Two doors, and they must agree: the `require_tests` input is the CI-side gate, and
    the `INSTANCE_TEST_REQUIRE_PASS` inside `extra_env` is the runner's own. They fail
    differently on purpose, so both are read.
    """
    v = w.get("require_tests")
    if isinstance(v, str):
        if v.strip():
            yield "require_tests", v
    elif v is not None:
        # Present but not a string -- a sequence, a mapping, a number. qa-gate declares
        # the input `type: string` so GitHub would refuse it there, but this walks jobs
        # calling ANY reusable workflow, where nothing guarantees that. The `${{ }}`
        # branch below is the only sanctioned way to not-read a value; everything else
        # gets named, per the principle this rule quotes from L087.
        yield "require_tests", _UNREADABLE

    env = w.get("extra_env")
    if isinstance(env, str):
        for line in env.splitlines():
            line = line.strip()
            if line.startswith(f"{_REQUIRE_ENV_KEY}="):
                yield f"extra_env {_REQUIRE_ENV_KEY}", line.split("=", 1)[1]
            elif "${{" in line and not _ENV_ASSIGNMENT.match(line):
                # A line that is not `KEY=value` but carries an expression -- most
                # plainly `extra_env: ${{ matrix.extra_env }}`. It can expand to an
                # INSTANCE_TEST_REQUIRE_PASS line this check never sees, so it is named.
                # An expression INSIDE another key's value (comfyui's
                # PROVISIONING_COMFYUI_WORKFLOWS=...${{ github.sha }}...) cannot, and
                # stays quiet.
                yield "extra_env", line
    elif env is not None:
        yield "extra_env", _UNREADABLE


def _image_dir_for_template(repo: Path, template_dir: str) -> Path | None:
    """The image a QA template belongs to.

    An image OWNS the template nested under it, so the path prefix is exact and works
    at any depth -- including `derivatives/pytorch/derivatives/<name>`, where 16 of this
    repo's images live. The repo-root templates (`templates/base-qa`, `templates/
    pytorch-qa`) belong to an image somewhere else in the tree, and they SAY which one:
    `templates/pytorch-qa/template.yml` declares `image: vastai/pytorch`. Deriving it
    from the directory stem instead guessed, and guessed only in `derivatives/<stem>`
    and `external/<stem>` -- so a repo-root template for any nested image resolved to
    nothing and reported that image's own tests as missing.
    """
    if "/templates/" in template_dir:
        return repo / template_dir.split("/templates/")[0]
    if not template_dir.startswith("templates/"):
        return None
    import yaml  # lazy
    tpl = repo / template_dir / "template.yml"
    try:
        declared = (yaml.safe_load(tpl.read_text(encoding="utf-8", errors="replace"))
                    or {}).get("image")
    except Exception:
        return None
    if not isinstance(declared, str):
        return None
    stem = declared.rsplit("/", 1)[-1].split(":")[0]
    for img in discover(repo):
        if img.name == stem:
            return img.dir
    # The base image is discovered under the checkout's directory name, so a clone
    # named anything but `base-image` would not match `vastai/base-image` by stem.
    return repo


def check_workflow_required_tests_exist(repo: Path) -> Iterable[Finding]:
    """L097 — every test a workflow requires ships in the image that workflow builds."""
    import yaml  # lazy
    base_suites = _suite_dirs(repo)                     # base's own overlay

    wfdir = repo / ".github" / "workflows"
    if not wfdir.is_dir():
        return
    for wf in sorted(wfdir.iterdir()):
        # `.yaml` is as valid as `.yml` to GitHub, and this repo has shipped one
        # (build-comfyui.yaml). Globbing `*.yml` gave such a file ZERO coverage with no
        # word said -- every other workflow reader in this file already tests both.
        if wf.suffix not in (".yml", ".yaml") or not wf.is_file():
            continue
        rel = f".github/workflows/{wf.name}"
        try:
            data = yaml.safe_load(wf.read_text(encoding="utf-8", errors="replace"))
        except Exception as exc:
            # NOT silence. A workflow this cannot parse gets no coverage from any
            # workflow rule in this file, so the gap is reported rather than assumed to
            # be someone else's: in practice PyYAML failing means GitHub fails too, but
            # "someone else checks it" was not true and should not be written as if it
            # were.
            yield Finding("L097", WARN, "-", rel,
                          f"could not be parsed as YAML ({type(exc).__name__}), so the "
                          f"tests it requires are ungated here (L097)")
            continue

        for jid, w in _job_with_blocks(data):
            declarations = list(_require_declarations(w))
            if not declarations:
                continue

            # An image is claimed by the template_dir the job boots, so a workflow
            # copied between images is judged against the image it actually builds
            # rather than against whichever suite happens to exist somewhere.
            tdir = w.get("template_dir")
            tdir = tdir if isinstance(tdir, str) else ""
            if "${{" in tdir:
                yield Finding("L097", WARN, "-", rel,
                              f"job `{jid}` boots a template chosen at runtime "
                              f"(`{tdir[:40]}...`), so the image its required tests "
                              f"belong to cannot be read here and they are ungated "
                              f"(L097)")
                continue
            img = _image_dir_for_template(repo, tdir) if tdir else None

            # A suite name can be shipped by several layers (an overlay that patches one
            # base test still inherits the rest), so each name keeps every directory.
            suites = {k: [v] for k, v in base_suites.items()}
            if img is not None:
                # Suites are INHERITED through the image chain, not only shipped in an
                # image's own overlay: every class carries base's, and a pytorch-nested
                # image carries pytorch's too. aio-studio requires `pytorch.d/05-venv-
                # manifest` and ships no pytorch.d of its own, which is correct and was
                # this check's first false positive.
                df = img / "Dockerfile"
                layers = [_suite_dirs(img)]
                if df.exists() and "vastai/pytorch" in df.read_text(errors="replace"):
                    layers.insert(0, _suite_dirs(repo / "derivatives/pytorch"))
                for layer in layers:
                    for k, v in layer.items():
                        suites.setdefault(k, []).append(v)

            names: set[str] = set()
            for where, value in declarations:
                if value is _UNREADABLE:
                    yield Finding("L097", WARN, "-", rel,
                                  f"job `{jid}` declares `{where}` as something other "
                                  f"than a string, which this check cannot read - the "
                                  f"names in it are ungated (L097)")
                    continue
                if "${{" in value:
                    yield Finding("L097", WARN, "-", rel,
                                  f"job `{jid}` requires tests from a runtime "
                                  f"expression in `{where}` (`{value.strip()[:40]}...`), "
                                  f"which this check cannot read - the names in it are "
                                  f"ungated (L097)")
                    continue
                for tok in value.replace(",", " ").split():
                    if _TEST_NAME.fullmatch(tok):
                        names.add(tok)
                    elif _TEST_REF.fullmatch(tok):
                        # A reference this check cannot turn into a filename. runner.sh
                        # will still compare it with ==, so it is a real requirement
                        # being carried ungated; dropping it quietly is the defect this
                        # rule exists to remove, one level in.
                        yield Finding("L097", WARN, "-", rel,
                                      f"job `{jid}` requires `{tok}` in `{where}`, "
                                      f"which does not match the `<suite>/<NN>-<name>` "
                                      f"form this check resolves - it is ungated here "
                                      f"and runner.sh will still require it (L097)")
                    else:
                        # runner.sh only discovers `base/` and `*.d/` suites and names
                        # each test by its path under them, so a token without that
                        # prefix can NEVER equal a test name. Not "cannot check": certain
                        # to fail, so an ERROR.
                        yield Finding("L097", ERROR, "-", rel,
                                      f"job `{jid}` requires `{tok}` in `{where}`, which "
                                      f"can never match a test: runner.sh names tests "
                                      f"`base/<name>` or `<suite>.d/<name>` - the gate "
                                      f"would fail on a rented GPU (L097)")

            for name in sorted(names):
                suite_name, _, stem = name.partition("/")
                suite = suites.get(suite_name)
                if suite is None:
                    owned = ", ".join(sorted(n for n in suites if n != "base")) or "none"
                    yield Finding("L097", ERROR, "-", rel,
                                  f"job `{jid}` requires `{name}`, but the image this "
                                  f"job builds ships no `{suite_name}/` suite (it "
                                  f"ships: {owned}) - a workflow copied between images "
                                  f"names the suite it came from (L097)")
                    continue
                # runner.sh compares test names with ==, so a prefix that passes here
                # still fails on a rented GPU with "missing from this image".
                if not any(f.name == f"{stem}.sh" for d in suite for f in d.iterdir()):
                    yield Finding("L097", ERROR, "-", rel,
                                  f"job `{jid}` requires `{name}`, which is not a file "
                                  f"in {suite[-1].relative_to(repo)} - the gate would fail "
                                  f"on a rented GPU over something visible here (L097)")


# L098 — a serverless image owns its engine's log path.
_PROGRAM = re.compile(r"^\[program:([A-Za-z0-9._-]+)\]", re.M)
# Sidecars, not the engine: naming one of these in MODEL_LOG would point the worker at
# a log that never carries the model-loaded line.
_INFRA_PROGRAMS = {"ray", "model-ui", "caddy", "jupyter", "syncthing", "cron",
                   "instance_portal", "tunnel_manager", "pyworker", "sshd", "portal"}


# The serverless workers that READ `MODEL_LOG` from the environment. This is the whole
# scope of L098, and it is not the same set as "images that bake a BACKEND".
#
# Upstream, only `workers/openai/core.py` consults the environment:
#     model_log_file=os.environ.get("MODEL_LOG", defaults.model_log_file)
# `workers/{vllm,sglang,llama}` are the EngineDefaults feeding that core, so they read it.
# `workers/comfyui-json`, `workers/ace` and `workers/wan` are standalone and assign a
# module constant straight into WorkerConfig -- for those, baking the ENV changes nothing
# the worker does, and REQUIRING it would be worse than useless: it would certify a value
# nothing reads, so renaming the program while dutifully updating MODEL_LOG (as the rule
# would demand) leaves the worker tailing the old file and the gate green.
#
# comfyui shows the second cost: `MODEL_LOG` is not a private name there. Its own
# provisioning scripts use it with a different default
# (`MODEL_LOG="${MODEL_LOG:-/var/log/portal/comfyui.log}"`, plus the error traps in
# ~10 on-demand scripts), and the provisioner runs them with os.environ -- so baking it
# would move every model-download line and every provisioning error into another file,
# on ON-DEMAND launches too, in every customer script forked from our starter template.
_MODEL_LOG_BACKENDS = {"vllm", "sglang", "llama", "openai"}
# Backends whose worker assigns the path as a module constant and never consults the
# environment, so baking MODEL_LOG is inert at best. `tgi` is here for completeness --
# its worker uses /workspace/infer.log, not a portal path at all -- because an
# enumeration that reads as a census has to be one.
_HARDCODED_LOG_BACKENDS = {"comfyui-json", "ace", "wan", "tgi"}


def check_serverless_image_bakes_model_log(img: Image, repo: Path) -> Iterable[Finding]:
    """L098 — an image whose worker reads MODEL_LOG bakes it, naming its engine program."""
    backend = (_baked_env(img, "BACKEND") or "").strip().lower()
    if not backend:
        return
    if backend in _HARDCODED_LOG_BACKENDS:
        # Baking here is not merely useless, it is harmful: MODEL_LOG is a container-wide
        # ENV that reaches /etc/environment and so every provisioning script, and
        # comfyui's own scripts already use the name with a different default.
        if _baked_env(img, "MODEL_LOG"):
            yield Finding("L098", ERROR, img.name, "Dockerfile",
                          f"bakes MODEL_LOG under BACKEND={backend}, whose worker "
                          f"hardcodes its log path and never reads the variable - the "
                          f"bake cannot reach the worker, and the name is already used "
                          f"by provisioning scripts with a different default (L098)")
        return
    if backend not in _MODEL_LOG_BACKENDS:
        # NOT silence. Whether this backend's worker reads MODEL_LOG is a fact about
        # another repo that this check cannot see, and dropping it quietly is the L087
        # failure mode L097's text condemns one rule over.
        yield Finding("L098", WARN, img.name, "Dockerfile",
                      f"bakes BACKEND={backend}, which is in neither the set of workers "
                      f"known to read MODEL_LOG nor the set known to hardcode it - "
                      f"whether this image must bake MODEL_LOG is ungated (L098)")
        return
    model_log = _baked_env(img, "MODEL_LOG")
    programs = set()
    for conf in sorted(img.dir.glob("ROOT*/etc/supervisor/conf.d/*.conf")):
        try:
            programs.update(_PROGRAM.findall(conf.read_text(encoding="utf-8",
                                                            errors="replace")))
        except Exception:
            continue
    engines = sorted(p for p in programs if p not in _INFRA_PROGRAMS)

    # Fail CLOSED on ambiguity. With one engine program the right value is decidable;
    # with two, which one emits MODEL_LOAD_LOG_MSG is a property of the launch scripts,
    # and a rule that accepted either would bless the wrong one. Every image in scope
    # today has exactly one.
    if len(engines) != 1:
        yield Finding("L098", ERROR, img.name, "Dockerfile",
                      f"bakes BACKEND={backend}, whose worker tails MODEL_LOG, but this "
                      f"image defines {len(engines)} non-infra supervisor programs "
                      f"({', '.join(engines) or 'none'}) - which one emits the load line "
                      f"cannot be decided here, so the value cannot be checked. If the "
                      f"engine program is unambiguous to a human, record it with an "
                      f"EXCEPTIONS[({img.name!r}, 'L098')] entry rather than adding the "
                      f"other name to _INFRA_PROGRAMS, which would weaken this rule for "
                      f"every image (L098)")
        return
    expected = f"/var/log/portal/{engines[0]}.log"

    if not model_log:
        yield Finding("L098", ERROR, img.name, "Dockerfile",
                      f"bakes BACKEND={backend} but no MODEL_LOG, so the worker falls "
                      f"back to a filename hardcoded in another repo and this image "
                      f"passes only while the two happen to agree. This image writes "
                      f"{expected} (L098)")
        return

    if model_log != expected:
        yield Finding("L098", ERROR, img.name, "Dockerfile",
                      f"MODEL_LOG={model_log} is not this image's engine log - its "
                      f"supervisor program is `{engines[0]}`, which writes {expected}, "
                      f"so the worker would tail a file nothing writes: it binds :3000, "
                      f"never sees the load line, and never benchmarks (L098)")
        return

    # A template env entry WINS over the baked ENV (10-prep-env.sh sources
    # ${WORKSPACE}/.env after /etc/environment with `set -a`, and Docker -e beats image
    # ENV), so a template can silently re-open the exact gap the bake closes. The bake
    # is only a guarantee if nothing quietly overrides it.
    import yaml  # lazy
    for tpl in sorted(img.dir.rglob("templates/*/template.yml")):
        try:
            env = (yaml.safe_load(tpl.read_text(encoding="utf-8", errors="replace"))
                   or {}).get("env") or {}
        except Exception:
            continue
        override = env.get("MODEL_LOG") if isinstance(env, dict) else None
        if override is not None and str(override) != expected:
            yield Finding("L098", ERROR, img.name,
                          str(tpl.relative_to(img.dir)),
                          f"sets MODEL_LOG={override}, overriding the image's baked "
                          f"{expected} - a template env entry wins over image ENV, so "
                          f"this re-opens the gap the bake exists to close (L098)")


# L099 — a qa-gate caller's selection inputs come from a validated preflight output.
#
# The two qa-gate inputs that decide WHAT is rented and at WHAT PRICE. The rest (tag,
# label, retries, ...) shape the run but not the hardware a pass certifies.
_QA_SELECTION_INPUTS = ("set_filters", "max_price")
_RAW_DISPATCH_INPUT = re.compile(r"\$\{\{[^}]*\b(?:github\.event\.)?inputs\.[A-Za-z_]")


def check_qa_selection_is_validated(repo: Path) -> Iterable[Finding]:
    """L099 — no qa-gate caller passes a raw dispatch input to set_filters/max_price."""
    import yaml  # lazy
    wfdir = repo / ".github" / "workflows"
    if not wfdir.is_dir():
        return
    for wf in sorted(wfdir.iterdir()):
        if wf.suffix not in (".yml", ".yaml") or not wf.is_file():
            continue
        rel = f".github/workflows/{wf.name}"
        try:
            data = yaml.safe_load(wf.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue    # L097 already names an unparseable workflow
        jobs = data.get("jobs") if isinstance(data, dict) else None
        if not isinstance(jobs, dict):
            continue
        for jid, job in sorted(jobs.items()):
            if not isinstance(job, dict) or "qa-gate.yml" not in str(job.get("uses", "")):
                continue
            w = job.get("with") if isinstance(job.get("with"), dict) else {}
            for key in _QA_SELECTION_INPUTS:
                val = w.get(key)
                if isinstance(val, str) and _RAW_DISPATCH_INPUT.search(val):
                    yield Finding("L099", ERROR, "-", rel,
                                  f"job `{jid}` passes `{key}: {val.strip()}` straight "
                                  f"from a dispatch input - route it through a preflight "
                                  f"step that validates it (custom tag only, compute_cap "
                                  f"only, bounded price; ADR 0047) and pass that step's "
                                  f"output (L099)")


# L100 — every custom-tag build workflow with a QA cell offers the ADR 0047 override,
# wired the one way.
_QA_OVERRIDE_ACTION = "./.github/actions/validate-qa-override"


def check_qa_override_is_the_pattern(repo: Path) -> Iterable[Finding]:
    """L100 — custom-tag QA workflows expose the validated override, uniformly."""
    import yaml  # lazy
    wfdir = repo / ".github" / "workflows"
    if not wfdir.is_dir():
        return
    for wf in sorted(wfdir.iterdir()):
        if wf.suffix not in (".yml", ".yaml") or not wf.is_file():
            continue
        rel = f".github/workflows/{wf.name}"
        try:
            data = yaml.safe_load(wf.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue    # L097 already names an unparseable workflow
        if not isinstance(data, dict) or not isinstance(data.get("jobs"), dict):
            continue
        on = data.get("on", data.get(True))     # YAML 1.1 reads a bare `on:` as True
        disp = on.get("workflow_dispatch") if isinstance(on, dict) else None
        inputs = (disp or {}).get("inputs") or {} if isinstance(disp, dict) else {}
        jobs = data["jobs"]
        cells = [j for j, v in jobs.items()
                 if isinstance(v, dict) and "qa-gate.yml" in str(v.get("uses", ""))]
        if "CUSTOM_IMAGE_TAG" not in inputs or not cells:
            continue

        def _err(msg):
            return Finding("L100", ERROR, "-", rel, f"{msg} (ADR 0047, L100)")

        for name in ("QA_SET_FILTERS", "QA_MAX_PRICE"):
            if name not in inputs:
                yield _err(f"declares CUSTOM_IMAGE_TAG and a QA cell but no `{name}` "
                           f"dispatch input")
        gates = [j for j, v in jobs.items() if isinstance(v, dict) and any(
            isinstance(st, dict) and st.get("uses") == _QA_OVERRIDE_ACTION
            for st in (v.get("steps") or []))]
        if len(gates) != 1:
            yield _err(f"must run `{_QA_OVERRIDE_ACTION}` in exactly one job, found "
                       f"{len(gates)} ({', '.join(gates) or 'none'})")
            continue
        g = gates[0]
        outs = jobs[g].get("outputs") or {}
        for o in ("qa-set-filters", "qa-max-price", "qa-override-note"):
            if o not in outs:
                yield _err(f"job `{g}` runs the override action but does not expose "
                           f"output `{o}`")
        want_sf = f"needs.{g}.outputs.qa-set-filters"
        want_mp = f"${{{{ needs.{g}.outputs.qa-max-price }}}}"
        for c in cells:
            w = jobs[c].get("with") if isinstance(jobs[c].get("with"), dict) else {}
            if want_sf not in str(w.get("set_filters", "")):
                yield _err(f"qa cell `{c}` does not take `{want_sf}` in set_filters")
            if str(w.get("max_price", "")).strip() != want_mp:
                yield _err(f"qa cell `{c}` must pass `max_price: {want_mp}`")
            if g not in (jobs[c].get("needs") or []):
                yield _err(f"qa cell `{c}` does not `needs` `{g}`, so it cannot read "
                           f"the validated override")
        notifiers = [j for j, v in jobs.items()
                     if isinstance(v, dict) and "notify-slack.yml" in str(v.get("uses", ""))]
        want_note = f"${{{{ needs.{g}.outputs.qa-override-note }}}}"
        for n in notifiers:
            w = jobs[n].get("with") if isinstance(jobs[n].get("with"), dict) else {}
            if str(w.get("qa-override-note", "")).strip() != want_note:
                yield _err(f"notify job `{n}` must pass `qa-override-note: {want_note}`, "
                           f"or a narrowed pass reads like a normal one")


def check_convert_builds_the_mirror(repo: Path) -> Iterable[Finding]:
    """L101 (repo) — tools/convert-non-vast-image.sh builds /venv/main as a mirror of the
    declared engine interpreter, never as an inheriting venv (ADR 0048)."""
    path = repo / "tools" / "convert-non-vast-image.sh"
    if not path.exists():
        return
    code = "\n".join(l.split("#", 1)[0] for l in path.read_text().splitlines())
    rel = "tools/convert-non-vast-image.sh"
    if re.search(r"uv\s+venv\b[^\n]*--system-site-packages", code):
        yield Finding("L101", ERROR, "repo", rel,
                      "/venv/main is created with --system-site-packages: uv cannot see "
                      "inherited packages and re-installs the engine's stack over it")
    if not re.search(r"venv-mirror\s+build\b", code):
        yield Finding("L101", ERROR, "repo", rel,
                      "the convert script never runs `venv-mirror build`, so /venv/main does not "
                      "mirror the engine's site-packages")


# L130 — an install into the mirrored /venv/main is held to what the engine provides.
_MAIN_VENV = "/venv/main"


def _shell_commands(line: str) -> list[list[str]]:
    """One logical line as commands, each a list of words. Commands end at an unquoted
    `&&`, `||`, `;` or `|`, and at a parenthesis or backquote (a subshell or a command
    substitution holds commands of its own); an unquoted `#` that starts a word ends
    the line. Quotes group a word and are removed, so a quoted `;` or `#` is part of
    its word."""
    commands, words, word, quote, in_word = [], [], [], None, False
    i, n = 0, len(line)

    def end_word():
        nonlocal word, in_word
        if in_word:
            words.append("".join(word))
        word, in_word = [], False

    def end_command():
        nonlocal words
        end_word()
        if words:
            commands.append(words)
        words = []

    while i < n:
        c = line[i]
        if quote:
            if c == quote:
                quote = None
            elif c == "\\" and quote == '"' and i + 1 < n:
                i += 1
                word.append(line[i])
            else:
                word.append(c)
        elif c in "'\"":
            quote, in_word = c, True
        elif c == "\\" and i + 1 < n:
            i += 1
            word.append(line[i])
            in_word = True
        elif c.isspace():
            end_word()
        elif c in ";&|()`":
            end_command()
        elif c == "#" and not in_word:
            break
        else:
            word.append(c)
            in_word = True
        i += 1
    end_command()
    return commands


# Words that may stand before the command a shell actually runs.
_SHELL_PREFIX = frozenset({"RUN", "if", "elif", "then", "else", "while", "until", "do", "!",
                           "{", "time", "exec", "env"})


def _in_main_venv(value: str) -> bool:
    """`/venv/main` itself (uv accepts the environment's directory) or a path in it."""
    return value.rstrip("/") == _MAIN_VENV or value.startswith(_MAIN_VENV + "/")


def _command_word(words: list[str]) -> tuple[int, dict[str, str]]:
    """Index of the word a simple command runs, past `RUN --flag`s, `VAR=value`
    assignments and the `_SHELL_PREFIX` words, and the assignments seen on the way."""
    k, env = 0, {}
    if words[:1] == ["RUN"]:                       # RUN --mount=... --network=... <command>
        k = 1
        while k < len(words) and words[k].startswith("--"):
            k += 1
    while k < len(words):
        assignment = re.fullmatch(r"([A-Za-z_]\w*)=(.*)", words[k])
        if assignment:
            env[assignment.group(1)] = assignment.group(2)
        elif words[k] not in _SHELL_PREFIX:
            break
        k += 1
    return k, env


def _unconstrained_main_venv_install(words: list[str]) -> bool:
    """Whether a command RUNS `uv pip install` into /venv/main with no constraint file.
    `uv` must be the command itself: `echo uv pip install ...` prints text.

    The environment is named by `--python`/`-p`, or, without one, by a `VIRTUAL_ENV=`
    or `UV_PYTHON=` assignment in front of the command."""
    k, env = _command_word(words)
    if words[k:k + 3] != ["uv", "pip", "install"]:
        return False
    args = words[k + 3:]

    def values(long, short):
        """Every value given for an option: two words, `--long=value`, or `-svalue`."""
        out = [nxt for a, nxt in zip(args, args[1:]) if a in (long, short)]
        out += [a.split("=", 1)[1] for a in args if a.startswith((long + "=", short + "="))]
        out += [a[len(short):] for a in args
                if a.startswith(short) and not a.startswith("--") and len(a) > len(short)
                and "=" not in a]
        return out

    pythons = values("--python", "-p")
    if pythons:
        target = any(_in_main_venv(v) for v in pythons)
    else:
        target = any(_in_main_venv(env.get(name, "")) for name in ("VIRTUAL_ENV", "UV_PYTHON"))
    constrained = bool(values("--constraint", "-c") or values("--constraints", "-c"))
    return target and not constrained


def _line_commands(line: str) -> list[list[str]]:
    """The commands on one logical line. A Dockerfile's exec form
    (`RUN ["uv", "pip", ...]`) is one command given as a JSON list."""
    m = re.match(r"\s*RUN\s+(\[.*\])\s*$", line)
    if m:
        try:
            argv = json.loads(m.group(1))
        except ValueError:
            argv = None
        if isinstance(argv, list) and all(isinstance(a, str) for a in argv):
            return [argv]
    return _shell_commands(line)


def check_main_venv_installs_are_constrained(repo: Path) -> Iterable[Finding]:
    """L130 — every `uv pip install` into /venv/main, in the convert script and in an
    external Dockerfile, carries `--constraint`."""
    paths = [repo / "tools" / "convert-non-vast-image.sh",
             *sorted(repo.glob("external/*/Dockerfile"))]
    for path in paths:
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8", errors="replace").replace("\\\n", " ")
        for line in text.splitlines():
            for words in _line_commands(line):
                if not _unconstrained_main_venv_install(words):
                    continue
                what = " ".join(words)[:110]
                yield Finding("L130", ERROR, "repo", str(path.relative_to(repo)),
                              f"`{what}` installs into /venv/main without `--constraint`: "
                              f"it can replace a package mirrored from the engine with a "
                              f"newer copy, and `venv-mirror verify` then fails the build "
                              f"(L130)")

def check_update_portal_paths_agree(repo: Path) -> Iterable[Finding]:
    """L104 (repo) — update-portal sets up its download and its argument parse on every
    path, and never finishes with an empty installed VERSION."""
    path = repo / "ROOT" / "opt" / "instance-tools" / "bin" / "update-portal"
    if not path.exists():
        return
    rel = "ROOT/opt/instance-tools/bin/update-portal"
    # A bash comment starts at a `#` that begins a word; `$#` is not one.
    lines = [re.sub(r"(^|\s)#.*$", "", l).rstrip() for l in path.read_text().splitlines()]
    def top(pattern):
        return any(re.match(pattern, l) for l in lines)
    for var in ("TEMP_DIR", "DOWNLOAD_FILE"):
        if not top(rf"^{var}="):
            yield Finding("L104", ERROR, "repo", rel,
                          f"`{var}` is not assigned at top level, so a download from "
                          f"PORTAL_DOWNLOAD_URL runs without it (L104)")
    if not top(r"^while \[\[ \$# -gt 0 \]\]"):
        yield Finding("L104", ERROR, "repo", rel,
                      "the argument parse is not at top level, so `-v` is ignored on the "
                      "PORTAL_DOWNLOAD_URL path (L104)")
    if not re.search(r"-s\s+\"?[^\s\"]*portal-aio/VERSION", "\n".join(lines)):
        yield Finding("L104", ERROR, "repo", rel,
                      "nothing refuses an empty installed portal-aio/VERSION, which makes "
                      "every later first boot skip portal updates (L104)")


# Splits on ";" that are not env lists, with the reason (L107).
_L107_EXEMPT = {
    "ROOT/opt/instance-tools/lib/provisioner/downloaders/wget.py": "Content-Disposition header parameters",
}


def check_env_lists_use_the_splitter(repo: Path) -> Iterable[Finding]:
    """L107 (repo) — multi-entry env vars are split only by provisioner/envlist.py (ADR 0053)."""
    py_split = re.compile(r"""\.r?split\(\s*(?:sep\s*=\s*)?r?['"];['"]|\bre\.split\(\s*r?['"]\[?;\]?['"]""")
    sh_split = re.compile(r"""\bIFS=\$?['"\\]?;""")
    py = sorted(repo.glob("ROOT/opt/instance-tools/lib/provisioner/**/*.py")) + sorted(
        repo.glob("derivatives/**/lib/provisioner_*/**/*.py"))
    for f in py:
        rel = str(f.relative_to(repo))
        if "/tests/" in rel or rel.endswith("/envlist.py") or rel in _L107_EXEMPT:
            continue
        # The one allowed `;` split: an extension's `def split_entries` fallback inside
        # `except ImportError:`, for a pinned base that predates envlist.py.
        extension = "/provisioner_" in rel
        except_indent = None
        fallback_indent = None
        for n, line in enumerate(f.read_text().splitlines(), 1):
            body = line.lstrip()
            indent = len(line) - len(body)
            if fallback_indent is not None and body and indent <= fallback_indent:
                fallback_indent = None
            if except_indent is not None and body and indent <= except_indent:
                except_indent = None
            if body.startswith("except ImportError"):
                except_indent = indent
                continue
            if extension and except_indent is not None and body.startswith("def split_entries("):
                fallback_indent = indent
                continue
            if fallback_indent is None and not body.startswith("#") and py_split.search(line):
                yield Finding("L107", ERROR, "repo", f"{rel}:{n}",
                              "splits on \";\" directly; Vast drops a template variable containing "
                              "\";\", so use provisioner.envlist.split_entries (ADR 0053, L107)")
    sh = sorted({*repo.glob("derivatives/**/provisioning_scripts/**/*.sh"),
                 *repo.glob("external/**/provisioning_scripts/**/*.sh"),
                 *repo.glob("provisioning_scripts/**/*.sh"), *repo.glob("provisioning/**/*.sh")})
    for f in sh:
        rel = str(f.relative_to(repo))
        in_splitter = False
        for n, line in enumerate(f.read_text().splitlines(), 1):
            if line.startswith("split_env_entries()"):
                in_splitter = True
            elif in_splitter and line.startswith("}"):
                in_splitter = False
            if not in_splitter and not line.lstrip().startswith("#") and sh_split.search(line):
                yield Finding("L107", ERROR, "repo", f"{rel}:{n}",
                              "splits an env list on \";\" only; call split_env_entries, which uses "
                              "the provisioner's splitter (ADR 0053, L107)")


def check_optional_matrix_jobs_are_guarded(repo: Path) -> Iterable[Finding]:
    """L108 (repo) — a job fed an optional generated matrix (mini/multi) skips when it is
    empty instead of failing the run."""
    import yaml  # lazy
    for wf in sorted((repo / ".github/workflows").glob("*.yml")):
        try:
            data = yaml.safe_load(wf.read_text())
        except Exception:
            continue
        for name, job in ((data or {}).get("jobs") or {}).items():
            matrix = ((job or {}).get("strategy") or {}).get("matrix")
            m = re.search(r"fromJson\(\s*needs\.([\w-]+)\.outputs\.([\w-]+)\s*\)", str(matrix))
            if not m or not re.search(r"mini|multi", m.group(2)):
                continue
            if f"needs.{m.group(1)}.outputs." not in str(job.get("if", "")):
                yield Finding("L108", ERROR, "repo", f".github/workflows/{wf.name}:{name}",
                              f"matrix comes from needs.{m.group(1)}.outputs.{m.group(2)}, which a "
                              "FILTER can leave empty, but the job's if: never reads that job's "
                              "outputs; an empty matrix fails the whole run (L108)")


# The first step of every workflow job (L109, ADR 0056). A hosted runner image is built
# days before it serves jobs, so a CA distrust shipped by Ubuntu reaches our runners late:
# the 2026-10 eMudhra distrust landed on 20 Oct, and runner image 20261018 was still serving
# jobs on 21 Oct. Every job then logged in to Docker Hub, pulled bases and talked to the Vast
# API through a store that still trusted the compromised roots. The apt steps may fail (a
# mirror outage must not block CI); the check that follows may not, so an unpatched runner
# fails closed. Add a root to the loop when Ubuntu distrusts one.
CA_REFRESH_STEP_NAME = "Refresh runner CA trust store"
CA_REFRESH_STEP_RUN = """\
sudo apt-get update -qq || true
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --only-upgrade ca-certificates || true
dpkg-query -W ca-certificates
for root in emSign_ECC_Root_CA_-_G3 Comodo_AAA_Services_root; do
  if [ -e "/etc/ssl/certs/${root}.pem" ]; then
    echo "::error::runner trust store still trusts ${root}"; exit 1
  fi
done
"""


def check_jobs_refresh_runner_ca_first(repo: Path) -> Iterable[Finding]:
    """L109 (repo) — every job with steps refreshes the runner's CA store before anything
    else touches the network."""
    import yaml  # lazy
    for wf in sorted((repo / ".github/workflows").glob("*.yml")):
        try:
            data = yaml.safe_load(wf.read_text())
        except Exception:
            continue
        for name, job in ((data or {}).get("jobs") or {}).items():
            steps = (job or {}).get("steps")
            if not steps:
                continue                   # a reusable-workflow call; its own jobs are checked
            first = steps[0] if isinstance(steps[0], dict) else {}
            if first.get("name") != CA_REFRESH_STEP_NAME:
                yield Finding("L109", ERROR, "repo", f".github/workflows/{wf.name}:{name}",
                              f"first step is not `{CA_REFRESH_STEP_NAME}`; checkout, registry "
                              "logins and pulls would run through the runner image's stale CA "
                              "store (L109)")
            elif str(first.get("run", "")).strip() != CA_REFRESH_STEP_RUN.strip():
                yield Finding("L109", ERROR, "repo", f".github/workflows/{wf.name}:{name}",
                              f"`{CA_REFRESH_STEP_NAME}` differs from linter.CA_REFRESH_STEP_RUN; "
                              "edit the canonical text and re-apply it, never one copy (L109)")


DISTRUSTED_ROOTS = "ROOT/opt/instance-tools/lib/distrusted-roots.txt"
ASSERT_DISTRUST = "/opt/instance-tools/lib/assert-distrust.sh"


def check_distrusted_roots_have_one_source(repo: Path) -> Iterable[Finding]:
    """L110 (repo) — the distrusted-root list, and the Node trust floor, each have one source."""
    lst = repo / DISTRUSTED_ROOTS
    if not lst.is_file():
        yield Finding("L110", ERROR, "repo", DISTRUSTED_ROOTS, "missing; it is the one list of roots the image must not trust (L110)")
        return
    names = [ln.split("|", 1)[0].strip() for ln in lst.read_text().splitlines()
             if ln.strip() and not ln.lstrip().startswith("#")]
    m = re.search(r"for root in ([^;]+);", CA_REFRESH_STEP_RUN)
    runner = m.group(1).split() if m else []
    if sorted(runner) != sorted(names):
        yield Finding("L110", ERROR, "repo", "tools/imagegen/imagegen/linter.py:CA_REFRESH_STEP_RUN",
                      f"runner step checks {runner} but {DISTRUSTED_ROOTS} lists {names}; the runner runs "
                      "before checkout so it carries a copy, and the copy must match (L110)")
    for rel in ("Dockerfile", "Dockerfile.runtime", "tools/convert-non-vast-image.sh"):
        f = repo / rel
        if f.is_file() and ASSERT_DISTRUST not in f.read_text():
            yield Finding("L110", ERROR, "repo", rel, f"does not run {ASSERT_DISTRUST}; the OS store's distrust "
                          "must be asserted from the one list before anything is fetched (L110)")
    df = repo / "Dockerfile"
    if df.is_file() and "node-trust-floor.txt" not in df.read_text():
        yield Finding("L110", ERROR, "repo", "Dockerfile", "the Node check does not read node-trust-floor.txt, "
                      "so the floor has a second copy that drifts (L110)")
    for rel in ("ROOT/opt/instance-tools/lib/refresh-ca-data.sh",):
        f = repo / rel
        if not f.is_file():
            continue
        text = f.read_text()
        if "pip-trust-floor.env" not in text or re.search(r"^\s*PIP_FLOOR=", text, re.M):
            yield Finding("L110", ERROR, "repo", rel, "must take the pip trust floor from lib/pip-trust-floor.env "
                          "and define no PIP_FLOOR of its own; a second copy drifts (L110)")


TRUST_ENV_SOURCE = "[[ -r /opt/instance-tools/lib/trust-env.sh ]] && . /opt/instance-tools/lib/trust-env.sh"
TRUST_ENV_SERVICES = ("ROOT/opt/supervisor-scripts/instance_portal.sh", "ROOT/opt/supervisor-scripts/tunnel_manager.sh",
                      "ROOT/opt/instance-tools/bin/provisioner", "ROOT/opt/instance-tools/bin/update-portal")


def check_trust_env_is_ours_only(repo: Path) -> Iterable[Finding]:
    """L111 (repo) — our own services source trust-env.sh; nothing user-facing does."""
    services = [repo / s for s in TRUST_ENV_SERVICES] + sorted(repo.glob("external/*/ROOT/opt/supervisor-scripts/model-ui.sh"))
    for f in services:
        if f.is_file() and TRUST_ENV_SOURCE not in f.read_text():
            yield Finding("L111", ERROR, "repo", str(f.relative_to(repo)),
                          "does not source lib/trust-env.sh, so this service keeps trusting whatever certifi it was "
                          "built with until the next rebuild (ADR 0058, L111)")
    env = repo / "ROOT/opt/supervisor-scripts/utils/environment.sh"
    if env.is_file() and "trust-env" in env.read_text():
        yield Finding("L111", ERROR, "repo", str(env.relative_to(repo)),
                      "sources trust-env.sh, but every supervisor script sources environment.sh, including user "
                      "apps; trust-env is for our own services only (ADR 0058, L111)")


_BASE_DEFAULT = re.compile(r"^ARG\s+([A-Z_]+)=(vastai/base-image:\S+)\s*$", re.M)
_DATED_TAG = re.compile(r"-\d{4}-\d{2}-\d{2}$")


def check_base_defaults_are_dated(repo: Path) -> Iterable[Finding]:
    """L113 (repo) — an image's default vastai/base-image reference is a dated tag."""
    for df in sorted(list(repo.glob("external/*/Dockerfile*")) + list(repo.glob("derivatives/*/Dockerfile*"))):
        for m in _BASE_DEFAULT.finditer(df.read_text()):
            if not _DATED_TAG.search(m.group(2)):
                yield Finding("L113", ERROR, "repo", str(df.relative_to(repo)),
                              f"ARG {m.group(1)}={m.group(2)} floats; promote never moves an undated tag, so this "
                              "builds from whatever it last pointed at. Pin a dated tag (L113)")


# Images built on the 2026-10-21 base or later, whose Dockerfiles must end their installs with
# refresh-ca-data.sh. Widened to every derivative as each moves to a base that ships the script.
REFRESH_CA_DATA_DOCKERFILES = ("Dockerfile.extend", "derivatives/pytorch/Dockerfile", "derivatives/pytorch/Dockerfile.multi-torch",
                               "derivatives/llama-cpp/Dockerfile", "derivatives/linux-desktop/Dockerfile",
                               "derivatives/pytorch/derivatives/a1111/Dockerfile",
                               "derivatives/pytorch/derivatives/ace-step/Dockerfile",
                               "derivatives/pytorch/derivatives/aio-studio/Dockerfile",
                               "derivatives/pytorch/derivatives/aio-studio/Dockerfile.base",
                               "derivatives/pytorch/derivatives/comfyui/Dockerfile",
                               "derivatives/pytorch/derivatives/fluxgym/Dockerfile",
                               "derivatives/pytorch/derivatives/fooocus/Dockerfile",
                               "derivatives/pytorch/derivatives/invokeai/Dockerfile",
                               "derivatives/pytorch/derivatives/kohya_ss/Dockerfile",
                               "derivatives/pytorch/derivatives/oobabooga/Dockerfile",
                               "derivatives/pytorch/derivatives/ostris-ai-toolkit/Dockerfile",
                               "derivatives/pytorch/derivatives/sd-forge/Dockerfile",
                               "derivatives/pytorch/derivatives/swarmui/Dockerfile",
                               "derivatives/pytorch/derivatives/unsloth-studio/Dockerfile",
                               "derivatives/pytorch/derivatives/voicebox/Dockerfile",
                               "derivatives/pytorch/derivatives/wan2gp/Dockerfile",
                               "derivatives/pytorch/derivatives/whisper/Dockerfile")
_INSTALL_STEP = re.compile(r"pip install|uv pip|conda (?:create|install)|npm (?:ci|install)|install-torch-venv|apt-get install")


def check_refresh_ca_data_ends_installs(repo: Path) -> Iterable[Finding]:
    """L114 (repo) — refresh-ca-data.sh runs after a Dockerfile's last install, before env-hash."""
    for rel in REFRESH_CA_DATA_DOCKERFILES:
        f = repo / rel
        if not f.is_file():
            continue
        lines = f.read_text().splitlines()
        last_install = max((i for i, ln in enumerate(lines) if _INSTALL_STEP.search(ln) and not ln.lstrip().startswith("#")), default=-1)
        refresh = [i for i, ln in enumerate(lines) if "refresh-ca-data.sh" in ln and not ln.lstrip().startswith("#")]
        env_hash = [i for i, ln in enumerate(lines) if "env-hash" in ln and not ln.lstrip().startswith("#")]
        if not refresh or refresh[-1] < last_install or (env_hash and refresh[-1] > env_hash[-1]):
            yield Finding("L114", ERROR, "repo", rel,
                          "must run /opt/instance-tools/lib/refresh-ca-data.sh after its last install step and before "
                          "env-hash: every install can bring back a stale ensurepip wheel, pip or grpcio bundle, and "
                          "the base's own refresh ran before it (ADR 0058, L114)")


def _selkies_dockerfiles(repo: Path) -> list[Path]:
    out = []
    for df in sorted(repo.glob("derivatives/**/Dockerfile*")):
        if "pcl" in df.relative_to(repo).parts:
            continue
        if re.search(r"selkies-project/selkies", df.read_text()):
            out.append(df)
    return out


def check_selkies_pinned(repo: Path) -> Iterable[Finding]:
    """L102 (repo) — Selkies is pinned to one version and per-arch checksum across every
    desktop image, never fetched from releases/latest (ADR 0050)."""
    pins = {}
    for df in _selkies_dockerfiles(repo):
        rel = str(df.relative_to(repo))
        code = "\n".join(l.split("#", 1)[0] for l in df.read_text().splitlines())
        def _err(msg):
            return Finding("L102", ERROR, "repo", rel, f"{msg} (ADR 0050, L102)")
        if re.search(r"selkies[^\n]*releases/latest|releases/latest[^\n]*selkies", code, re.I):
            yield _err("Selkies is resolved from releases/latest; pin SELKIES_VERSION instead")
        ver = re.search(r"^ARG\s+SELKIES_VERSION=(\d+\.\d+\.\d+)\s*$", code, re.M)
        shas = {a: re.search(rf"^ARG\s+SELKIES_SHA256_{a}=([0-9a-f]{{64}})\s*$", code, re.M)
                for a in ("AMD64", "ARM64")}
        if not ver:
            yield _err("no concrete `ARG SELKIES_VERSION=X.Y.Z`")
        for a, m in shas.items():
            if not m:
                yield _err(f"no `ARG SELKIES_SHA256_{a}=<64-hex digest>`")
        # On the line that checks the Selkies .deb itself: any other `sha256sum -c` in the file
        # (the desktop's CRLSet seed has one) must not satisfy this.
        if not re.search(r"^[^\n]*\$\{?deb\b[^\n]*\|\s*sha256sum\s+-c", code, re.M):
            yield _err("the downloaded Selkies package is never checked with `sha256sum -c`")
        if ver and all(shas.values()):
            pins[rel] = (ver.group(1), shas["AMD64"].group(1), shas["ARM64"].group(1))
    if len(set(pins.values())) > 1:
        detail = "; ".join(f"{r}: {v[0]}" for r, v in pins.items())
        for rel in pins:
            yield Finding("L102", ERROR, "repo", rel,
                          f"desktop images disagree on the Selkies pin ({detail}); they must "
                          f"carry the same version and digests (ADR 0050, L102)")


def check_no_route_strip_on_binary_probe(repo: Path) -> Iterable[Finding]:
    """L103 (repo) — no boot stage deletes a PORTAL_CONFIG entry because a binary probe
    failed (ADR 0050)."""
    for st in sorted(repo.glob("derivatives/**/vast_boot.d/*.sh")) + sorted(repo.glob("ROOT/etc/vast_boot.d/*.sh")):
        if "pcl" in st.relative_to(repo).parts:
            continue
        code = "\n".join(l.split("#", 1)[0] for l in st.read_text().splitlines())
        probes = re.search(r"\bcommand\s+-v\b|\bwhich\s+\S", code)
        strips = re.search(r"PORTAL_CONFIG=\$\([^\n]*grep\s+-v", code)
        if probes and strips:
            yield Finding("L103", ERROR, "repo", str(st.relative_to(repo)),
                          "removes a PORTAL_CONFIG entry behind a binary probe; a renamed "
                          "binary silently deletes the route (ADR 0050, L103)")


def check_no_port_mapped_for_both_protocols(repo: Path) -> Iterable[Finding]:
    """L106 (repo) — no template maps one port number for both TCP and UDP; Vast's
    port validator refuses the pair (ADR 0050)."""
    import yaml  # lazy
    for tpl in sorted(repo.glob("**/templates/**/template.yml")):
        rel = str(tpl.relative_to(repo))
        try:
            data = yaml.safe_load(tpl.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
        for entry in (data if isinstance(data, list) else [data]):
            if not isinstance(entry, dict) or not isinstance(entry.get("ports"), list):
                continue
            protos: dict[str, set[str]] = {}
            for spec in entry["ports"]:
                text = str(spec).strip().strip('"').strip("'")
                port, _, proto = text.split(":")[-1].partition("/")
                protos.setdefault(port, set()).add(proto or "tcp")
            for port, seen in sorted(protos.items()):
                if {"tcp", "udp"} <= seen:
                    yield Finding("L106", ERROR, "repo", rel,
                                  f"maps port {port} for both TCP and UDP; Vast refuses the pair, "
                                  "so give each protocol its own number (ADR 0050, L106)")


CA_TRUST_OVERLAY_FILES = ("lib/refresh-ca-data.sh", "lib/pip-trust-floor.env")


def check_ca_trust_overlays_match_base(repo: Path) -> Iterable[Finding]:
    """L115 (repo) — an image's overlay copy of a CA-trust file is byte-identical to the base's."""
    for name in CA_TRUST_OVERLAY_FILES:
        base = repo / "ROOT/opt/instance-tools" / name
        if not base.is_file():
            continue
        want = base.read_bytes()
        for copy in sorted(repo.glob(f"*/**/ROOT/opt/instance-tools/{name}")):
            if copy.read_bytes() != want:
                yield Finding("L115", ERROR, "repo", str(copy.relative_to(repo)),
                              f"differs from ROOT/opt/instance-tools/{name}: an overlay copy shadows the "
                              "base's, so a stale one keeps an old floor or refresh while its own test "
                              "passes; copy the base's again or delete it (ADR 0058, L115)")


_XCADDY_WITH = re.compile(r"--with[\s=]+(\S+)")
# One shell command: an xcaddy build ends at the next operator, not at the end of the RUN.
_SHELL_OPERATOR = re.compile(r"&&|\|\||[;|]")


def check_xcaddy_with_is_versioned(repo: Path) -> Iterable[Finding]:
    """L120 (repo) — every `--with` in an xcaddy build names a version (ADR 0057). Reads the
    executed shell of each RUN, so comments and heredoc data neither hide nor raise a finding."""
    for df in sorted(repo.glob("**/Dockerfile*")):
        if ".git" in df.parts or not df.is_file():
            continue
        for ins in parse(df.read_text()):
            if ins.cmd != "RUN":
                continue
            for command in _SHELL_OPERATOR.split(ins.exec):
                if not re.search(r"\bxcaddy\s+build\b", command):
                    continue
                for m in _XCADDY_WITH.finditer(command):
                    module = m.group(1).split("=", 1)[0]
                    if "@" not in module:
                        yield Finding("L120", ERROR, "repo", f"{df.relative_to(repo)}:{ins.line}",
                                      f"xcaddy --with {m.group(1)} names no version, so xcaddy asks Go for the "
                                      f"latest {module}; name the pinned version (`{module}@<version>`) "
                                      "(ADR 0057, L120)")


def check_upstream_arches_come_from_the_artifact(repo: Path) -> Iterable[Finding]:
    """L129 (repo) -- a workflow that builds upstream tags on amd64 and arm64 builds and
    merges only the architectures upstream published for each tag (ADR 0035 amendment)."""
    for wf in sorted((repo / ".github/workflows").glob("*.yml")):
        text = wf.read_text()
        m = re.search(r"ARCHES_JSON='\[(.*?)\]'", text, re.S)
        if "check-dockerhub-release" not in text or not m or "linux/arm64" not in m.group(1):
            continue
        rel = f".github/workflows/{wf.name}"
        if not re.search(r"\+ \[\{[^}]*\barches: \$a\b", text):
            yield Finding("L129", ERROR, "repo", rel,
                          "the variant matrix does not record the architectures upstream "
                          "published for each tag (`arches`) (L129)")
        if not re.search(r"\$v\.arches\b[^\n]*index\(\$a\.suffix\)", text):
            yield Finding("L129", ERROR, "repo", rel,
                          "the build matrix crosses every variant with every architecture "
                          "without filtering on the variant's `arches` (L129)")
        for step in re.finditer(r"uses: \./\.github/actions/merge-arch-manifests\n\s+with:\n((?:\s{10,}.*\n)+)", text):
            if not re.search(r"^\s+arches: .*matrix\.arches", step.group(1), re.M):
                yield Finding("L129", ERROR, "repo", rel,
                              "merge-arch-manifests is not passed the variant's `arches`, so it "
                              "merges amd64 and arm64 whether or not both were built (L129)")


# ---- L136: the retired v0 instance-list endpoint ---------------------------------
#
# Vast retired `GET /api/v0/instances/` without notice (HTTP 410 `deprecated_endpoint`,
# first seen 2026-12-07 20:06 UTC). The per-instance paths under it still serve, so the
# rule matches the collection only: the full path with nothing id-shaped after the
# slash, or a bare relative "/instances/" in a file that also names a v0 base URL.
_V0_LIST_FULL = re.compile(r"api/v0/instances/(?=[\"'?\s`),;]|$)")
_V0_LIST_REL = re.compile(r"[\"']/instances/(?=[\"'?])")
_V0_BASE = re.compile(r"api/v0[\"']")
_V0_LIST_EXT = {".py", ".sh", ".yml", ".yaml"}
_V0_LIST_SKIP = {"tools/imagegen/imagegen/linter.py", "tools/imagegen/tests/test_linter.py"}


def check_no_v0_instance_list(repo: Path) -> Iterable[Finding]:
    """L136 — nothing lists instances through the retired `GET /api/v0/instances/`."""
    for path in sorted(repo.rglob("*")):
        rel = path.relative_to(repo)
        if rel.parts[:1] == ("docs",) or any(part in _TICKET_SKIP_DIRS for part in rel.parts):
            continue
        if not path.is_file() or (path.suffix not in _V0_LIST_EXT and path.name != "Dockerfile"):
            continue
        if rel.as_posix() in _V0_LIST_SKIP:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        v0_base = bool(_V0_BASE.search(text))
        line = next((n for n, ln in enumerate(text.splitlines(), 1)
                     if not ln.lstrip().startswith("#")
                     and (_V0_LIST_FULL.search(ln) or (v0_base and _V0_LIST_REL.search(ln)))), None)
        if line:
            yield Finding("L136", ERROR, "(repo)", f"{rel}:{line}",
                          "lists instances through the retired GET /api/v0/instances/ (HTTP 410 "
                          "since 2026-12-07) -- use /api/v1/instances/ and follow next_token "
                          "to the last page (L136)")


REPO_CHECKS: list[Callable[[Path], Iterable[Finding]]] = [
    check_adr_secrets, check_internal_ticket_ids, check_update_portal_paths_agree,
    check_env_lists_use_the_splitter,
    check_optional_matrix_jobs_are_guarded, check_selkies_pinned,
    check_no_route_strip_on_binary_probe, check_no_port_mapped_for_both_protocols,
    check_unguarded_listen_port,
    check_declared_expiry, check_serverless_gate_cannot_reach_production,
    check_no_template_declares_unsecured, check_bind_address_reads_the_local_field,
    check_fail_later_arity, check_curl_status_capture,
    check_test_timeout_covers_its_waits, check_running_is_not_a_serving_verdict,
    check_upstream_cuda_label_comes_from_the_artifact,
    check_upstream_arches_come_from_the_artifact,
    check_nightly_lines_are_current,
    check_a_test_ships_the_sibling_it_reaches_for,
    check_copyleft_licence_path_resolves,
    check_workflow_if_has_no_folded_comment,
    check_probe_artifact_is_excluded_from_its_own_log_scan,
    check_vllm_audio_extra_is_installed,
    check_workflow_required_tests_exist,
    check_qa_selection_is_validated,
    check_qa_override_is_the_pattern,
    check_convert_builds_the_mirror,
    check_main_venv_installs_are_constrained,
    check_jobs_refresh_runner_ca_first,
    check_distrusted_roots_have_one_source, check_trust_env_is_ours_only,
    check_base_defaults_are_dated,
    check_refresh_ca_data_ends_installs, check_ca_trust_overlays_match_base,
    check_xcaddy_with_is_versioned,
    check_no_v0_instance_list]


def lint_repo(repo: Path) -> list[Finding]:
    """Run repo-level checks (not per-image). Called once by the CLI alongside the image sweep."""
    out: list[Finding] = []
    for chk in REPO_CHECKS:
        out.extend(chk(repo))
    return out


def _suppressed(img_name: str, f: Finding) -> bool:
    ex = EXCEPTIONS.get((img_name, f.code))
    return bool(ex and ex[1] in f.msg)


def lint_image(img: Image, repo: Path, *, apply_exceptions: bool = True) -> list[Finding]:
    out: list[Finding] = []
    for chk in IMAGE_CHECKS:
        out.extend(chk(img))
    out.extend(check_workflow(img, repo))
    out.extend(check_skeleton(img, repo))
    out.extend(check_no_hardcoded_staging_namespace(img, repo))
    out.extend(check_template_floor(img, repo))
    out.extend(check_template_vram(img, repo))
    out.extend(check_template_require_pass(img, repo))
    out.extend(check_own_suite_is_required(img, repo))
    out.extend(check_llama_offload_is_asserted(img, repo))
    out.extend(check_worker_model_server_address_is_pinned(img, repo))
    out.extend(check_serverless_template_maps_worker_port(img, repo))
    out.extend(check_no_template_publishes_an_internal_port(img, repo))
    out.extend(check_selftest_path_reaches_image_tools(img, repo))
    out.extend(check_instance_tests_executable(img, repo))
    out.extend(check_required_tests_can_fail(img, repo))
    out.extend(check_fail_later_is_reported(img, repo))
    out.extend(check_no_nvidia_smi_text_parse(img, repo))
    out.extend(check_no_open_coded_native_libcuda(img, repo))
    out.extend(check_one_cert_usability_predicate(img, repo))
    out.extend(check_no_presence_as_readiness_gate(img, repo))
    out.extend(check_readiness_budget_floors(img, repo))
    out.extend(check_restart_is_followed_by_readiness(img, repo))
    out.extend(check_base_tests_have_no_serverless_backend(img, repo))
    out.extend(check_serverless_image_bakes_model_log(img, repo))
    out.extend(check_template_disk_floor(img, repo))
    out.extend(check_launch_link_placeholder(img))
    out.extend(check_no_baked_weights(img))
    if apply_exceptions:
        out = [f for f in out if not _suppressed(img.name, f)]
    return out
