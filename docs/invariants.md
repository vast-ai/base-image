# Invariants

Rules the image family actually relies on, **verified against the real files** (not
transcribed from docs). This is the spec a static linter should encode (see
[ADR 0001](adr/0001-image-scaffolding-tooling.md)). Where reality diverges from
`CONTRIBUTING.md` / `.github/AGENTS.md`, it is flagged — **reality wins here.**

Classes: **derivative** (`FROM vastai/base-image`), **pytorch-nested**
(`FROM vastai/pytorch`, under `derivatives/pytorch/derivatives/`), **external**
(`external/*`, multi-stage wrapping an upstream image).

> ⚠️ **Key finding for the linter:** the pattern is *less* uniform than the docs
> claim. Some headline "rules" cannot reach a clean baseline and **must not be
> gated** (see §3). Most importantly, **`external port == internal + 10000` is
> NOT a real invariant** — this directly affects ADR 0001's plan.

---

## 1. Hard invariants — safe to GATE (clean baseline reachable)

All verified clean across existing images.

- **3 LABELs.** Exactly three top-level `LABEL` lines, keys:
  `org.opencontainers.image.source`, `org.opencontainers.image.description`
  (value ends `suitable for Vast.ai.`), `maintainer="Vast.ai Inc <contact@vast.ai>"`.
- **`env-hash` trailer.** Final build instruction is `env-hash > /.env_hash`.
  *(External: it's the last `RUN`, before only `ENTRYPOINT`/`CMD` — not literally
  the last line.)*
- **`COPY ./ROOT /`** present exactly once. *(External also has
  `COPY --from=base_image_source /ROOT /`.)*
- **External graft block** (`external` only): the fixed env block → 4 `COPY`s
  (incl. `convert-non-vast-image.sh`) → the convert `RUN` → `COPY ./ROOT /` →
  `ENTRYPOINT ["/opt/instance-tools/bin/entrypoint.sh"]` + `CMD []`.
- **No surviving `--torch-backend auto`.** The only `auto` occurrences are `sed`
  rewrites that *replace* it with a concrete backend. Flag `auto` only when it's
  the *argument of an install command*.
- **`uv pip` only**, never bare `pip install` (pytorch-nested; spot-check externals).
- **Supervisor util source ORDER.** When utils are sourced, they appear as a
  *subsequence* of: `logging.sh → cleanup_generic.sh → environment.sh →
  exit_serverless.sh → exit_portal.sh`. Zero inversions exist. Match on path
  (`logging.sh` is sometimes called with an argument).
- **conf.d ↔ script ↔ program-name triple** (STRONGEST invariant, 60/60 clean):
  every `etc/supervisor/conf.d/*.conf` has `environment=PROC_NAME="%(program_name)s"`,
  `command=/opt/supervisor-scripts/<x>.sh`, and `[program:NAME]` where `NAME` ==
  conf filename stem. Bonus checkable: the `command=` target script exists on disk.
- **External `05-<name>-env.sh`** present setting `PORTAL_CONFIG` (externals + a
  few derivatives).
- **PORTAL_CONFIG anchors.** First entry always
  `localhost:1111:11111:/:Instance Portal`; a Jupyter entry present.
- **One `build-<name>.yml` per image.**
- **External build passes `--build-context base_image_source=.`** (all 5). This is
  what makes the otherwise-undeclared `base_image_source` stage resolve.

> Note: "one `build-<name>.yml` per image" is **not** universal — 6 images
> (fooocus, kohya_ss, oobabooga, swarmui, tensorflow, UnrealPixelStreaming) build
> via shared/other workflows. The linter treats workflow presence as a WARN (L030),
> not a gate.

## 2. Conditional invariants — GATE per-class, with exceptions encoded

- **FROM matches class** — EXCEPT: `aio-studio` builds on a custom
  `robatvastai/aio-studio:base-*` (not `vastai/pytorch`); `external/openwebui`'s
  upstream stage has **no `AS` alias** (others use `*_build`). The
  `vast_base_image`-first / upstream-second ORDER *is* hard across all externals.
- **torch-drift guard** (pytorch-nested) — present 16/17. EXEMPT: `aio-studio`
  (per-app venvs). ⚠️ The doc describes the **stale torch-only** form; reality
  checks the 4-package ecosystem (`torch|torchvision|torchaudio|torchcodec`).
- **strip upstream torch pins** (`sed` before install) — strong convention, not
  universal; gate only "if requirements installed, a torch-strip precedes it."
- **CI job set** — app images: `{preflight, build, merge-manifests, collect-tags,
  notify}` (allow `resolve-refs` variant; allow drop of `merge-manifests` for
  single-arch, e.g. voicebox). EXEMPT: `base-image`/`pytorch` (bespoke pipelines),
  `aio-studio-base` (2-job). ⚠️ Docs say 4-job and **omit `merge-manifests`** —
  wrong; 5-job dominates (16 workflows).
- **`MATRIX_ID` / built-tag** — `md5sum | cut -c1-8`; artifact `built-tag-*`.
  Strong convention in app workflows.

## 3. NOT invariants — DO NOT GATE (doc claims false against reality)

- ❌ **`external port == internal + 10000`.** Widely violated: Jupyter terminal
  (delta 0), `ollama` (reversed: `21434:11434`) vs `openwebui` (`11434:21434`) —
  the two even disagree on the *same* service; `aio-studio` pervasively (columns
  appear transposed). **This kills a binding assumption in ADR 0001.** At most a
  *soft warning* excluding known-exempt labels; possibly flag "likely transposed
  columns."
- ❌ **Fixed util SET** ("must source all 4"). The set varies legitimately;
  only the order is invariant. *(And there are 6 utils, not 4 —
  `exit_serverless.sh`, `pty.sh` are undocumented.)*
- ❌ **Uniform cron** `'0 0,12 * * *'`. Deliberately staggered across images.
- ❌ **Required `DEFAULT_MULTI_ARCH` / `RELEASE_AGE_THRESHOLD`.** First exists in
  one workflow; the latter is class-dependent (`COMMIT_AGE_THRESHOLD` for git-ref
  images) and absent in several. Only `DEFAULT_DOCKERHUB_REPO` is near-hard.
- ❌ **`set -euo pipefail` in every RUN.** Only the primary install RUN reliably
  has it.
- ❌ **The docs' specific `vast_boot.d` script list.** Numbering scheme is a rule
  (`^[0-9]{2}-.*\.sh$`); the exact list is mid-migration and already wrong in docs.

## 4. Real but NOT statically checkable (linter blind spots → need the build)

These are why ADR 0001 condition #1 holds: **static lint is the fast gate, the
real `docker build` + smoke test is the correctness gate.**

- torch ecosystem *actually* unchanged after install (guard presence ≠ success).
- CPU smoke-tests pass (presence checkable; success runtime-only).
- PORTAL_CONFIG ports match the port the app actually binds.
- An app that rejects a request whose Origin differs from its own Host (Wan2GP since
  its upstream v13) works behind Caddy only if its port is in
  `CADDY_HEADER_UP_LOCALHOST` (ADR 0042, ADR 0043). Whether an app checks Origin is upstream
  runtime behaviour; only a WebSocket/POST through Caddy with a browser Origin shows it.
- Tag commit-hash-vs-version date suffix (depends on the runtime-resolved ref).
- `base_image_source` build-context *content*.
- single shared `/venv/main` assumption (false for aio-studio by design).
- **Container-aware CPU thread caps** (ADR 0014, amended by ADR 0025). On a host
  that oversubscribes (CPU `cpu.max`/`cfs_quota` ≪ visible `nproc`, e.g. ~46-core
  quota but 384 cpuset) the boot hook `12-cpu-thread-limits.sh` must cap
  `OMP_NUM_THREADS` &co to the entitlement so per-process thread pools don't exhaust
  `pids.max` (`pthread_create` EAGAIN). Whether the cgroup is read correctly, the
  arithmetic, the oversubscription trigger, and the "leave user overrides alone" rule
  are all **runtime facts** — a static check could only assert the file exists. Gate:
  the on-box test `tests/base/NN-cpu-thread-limits.sh` + a harness mutation test
  (delete the cap write → test fires), per ADR 0014. Deliberately **not** a linter
  `RULES` code.
  - The Hugging Face half of the cap is `TOKIO_WORKER_THREADS`, **not**
    `HF_HUB_DISABLE_XET` (ADR 0025). `hf-xet` is a hard dependency of
    `huggingface_hub` since 0.34.0, so Xet is the default download path; disabling
    it removed that path from the hosts least able to spare bandwidth. Measured:
    bounding the Tokio pool holds one `hf download` at ~28 threads across 2, 8 and
    16 visible cores, where the unbounded pool scales with the core count. Two
    things this depends on and cannot detect: hf_xet continuing to use Tokio's
    default runtime, and the variable reaching every Tokio program in the instance
    (accepted). **A variable removed from the managed set must be `unset`, not
    merely stopped being written** — `10-prep-env.sh` sources `/etc/environment`
    into the boot shell before the hook runs, so a stale value outlives its own
    removal and reaches supervisord. Covered by the `migrate-unset-xet` assertion.

**Feasible future cross-file static check:** every `exit_portal.sh "<Label>"` in
an image should have a matching `:<Label>` entry in that image's `PORTAL_CONFIG`
(catches typos). Not currently enforced.

## 5. Docs needing correction before they can be trusted

`CONTRIBUTING.md` / `.github/AGENTS.md` are stale on: the torch guard form (§2),
the boot-sequence list (§3), the 4-job pipeline + missing `merge-manifests` (§2),
the undeclared `base_image_source` stage (§1), the missing utils
`exit_serverless.sh`/`pty.sh` (§1), the port +10000 claim (§3), and uniform cron (§3).

## 6. Invariants codified from review

The no-baked-weights policy is now **gated (L053)**, the public-ADR-secret policy is
**gated (L060)**, and the no-internal-ticket-id policy is **gated (L061)**. The copyleft
policy remains review-only for now (statically checkable; should become a lint rule with
the ADR-binding + `RULES`-catalog pattern of §1).

### No baked model weights — **GATED (L053)**

Model weights must NOT be downloaded or baked into the image; they arrive at
runtime via provisioning or the app's own on-start download (see the runtime
conventions in §7). Rationale: keeps images small and rebuildable, and — because
the *tenant* triggers the download — the weight licence (non-commercial / gated /
territory-restricted) is the tenant's to honour, not something the image distributes.

**L053** enforces it, instruction-aware (operates on the parsed RUN code, so a
*commented* example download does not fire). Detected inside a Dockerfile `RUN`:
`hf download` / `huggingface-cli download` / `hf_hub_download(` / `snapshot_download(`,
and a `wget`/`curl` of `*.safetensors|*.gguf|*.ckpt|*.pth|*.onnx`. `*.bin` is
deliberately **excluded** (too many non-model `.bin` files → false positives). Scope:
model weights only — not small non-model assets (tokenizer/config files, a UI's
bundled icons).

**Exemption (dated, tracked):** `comfyui` bakes one small default SD-1.5 checkpoint
for the out-of-box / QA first-run (a §6-style deviation, tracked for migration to
runtime provisioning — see the `EXCEPTIONS` entry). It is the only current exemption;
new images must provision, not bake.

### App base FROM is a concrete pin — **GATED (L005)**

A `pytorch-nested` / `derivative` image must pin a **concrete** base `FROM` — a dated tag or a
digest — never `latest` and never untagged. A floating base lets a rebuild silently land on a
base image this app was never tested against (ADR 0013). `base-image` / `pytorch` themselves may
float; app images may not. **L005** resolves the base ref via ARG defaults (like L004) and fires
on `latest`/untagged; a digest (`@sha256:…`) passes, and a base injected via a defaultless
build-arg (the CI multi-cuda pattern) is skipped — its concrete tag lives in the CI matrix. The
scaffold's `CHANGEME` is L040's surface, not L005's. Pins are produced/refreshed by the DockerHub
resolver (`imagegen resolve-base` / `new --resolve-base` / `bump`, ADR 0013).

### No credential-shaped secret in a public ADR — **GATED (L060)**

`base-image` is public, and `docs/adr/**` is world-readable. An ADR records the
decision + rationale + rejected alternatives; a credential, an exploit-map, or
account/business specifics do not belong in it — they live in the linked Jira issue
(ADR 0012). **L060** (`check_adr_secrets`, a repo-level check — not per-image) scans
`docs/adr/*.md` for credential *shapes*: private-key blocks, AWS access-key ids,
GitHub/Slack tokens, JWTs, and a secret-named field assigned a literal high-entropy
value. Prose mentions of "token"/"key"/"secret" and env-var references (e.g.
`VAST_API_KEY`) do **not** fire — only a credential-shaped value does. The
*exploit-map* half of the ADR-0012 guardrail (which token, which transport, which
soft endpoint) is not machine-detectable and stays review-enforced. Precedent for
the excision: ADR 0005 condition 8, moved to the internal issue.

### No internal tracker ticket id in a public file — **GATED (L061)**

`base-image` is public. An internal Jira ticket id (a Vast-internal project key such
as `CON-`/`HOST-`/`CLN-`-####) must not appear in any repo file — it leaks the
tracker's structure and is a dangling reference to a private system for external
readers. The linkage runs one way: the internal issue references the public
ADR/commit, never the reverse. **L061** (`check_internal_ticket_ids`, repo-level)
scans the working tree (text files + Dockerfiles, incl. the first-party `external/`
wrappers) for an explicit internal-prefix set — extend `_INTERNAL_TRACKERS` as new
internal projects appear. Precedent: the CON-/HOST-/CLN- references scrubbed from
docs, workflows, templates, and tooling when this rule landed (ADR 0012).

### A shipped instance test is executable — **GATED (L065)**

`runner.sh` discovers tests with `find … -name '*.sh' -executable`, and the
Dockerfile ships the overlay with a bare `COPY ./ROOT/ /`, which preserves mode.
So a test committed `0644` is **not collected** — and unlike a skip or a missing
required test, it produces no output whatsoever: not a SKIP line, not a "missing
from this image", nothing. The only way to notice is to compare a directory
listing against the collected list, which nobody does.

`base/11-instance-metadata.sh` and `base/12-provisioning.sh` shipped `0644` from
their introducing commit and had therefore **never run once**. Confirmed against
production QA evidence, which records 23 tests where the directory holds 25. Two
consequences ran unnoticed for that whole period: `lib.sh`'s `instance_field()`
reads a metadata file only test 11 writes, so it could only ever have returned
empty *while signalling success* (nothing broke solely because it has no callers
yet — `README.md` advertises it to derivative tests); and `runner.sh`'s
"no blind provisioning wait —
12-provisioning.sh handles monitoring" was false, so tests that document
themselves as running after provisioning were racing it. **L065**
(`check_instance_tests_executable`) is L051's shape applied to
`ROOT/opt/instance-tools/tests/**` and the derivative/external overlays;
`lib.sh` is exempt because it is sourced, not executed.

### The engines do not implement the same OpenAI contract — DECLARED (ADR 0031 6a)

Measured on the first contract run of each engine, not inferred from documentation.
Every one of these is upstream and unfixable from this repo, so each is a declared
deviation in that image's `ENGINE["deviations"]` block: reported on every run, not
blocking, and **automatically a violation again the day it stops reproducing**, so
the entry cannot outlive the defect.

| deviation | vLLM | SGLang | llama.cpp |
|---|---|---|---|
| unknown `model` refused with 4xx | yes | **no — 200** | **no — 200** |
| malformed JSON refused with 4xx | yes | yes | yes (was 500; fixed upstream, see below) |
| `max_tokens` > context refused with 4xx | yes | yes | **no — 200, clamped** |

**vLLM is the only one that implements all three.** That is worth knowing when
choosing an engine for a customer who integrates against error codes.

Each declaration must state UPSTREAM and BOUNDED, and both remaining ones are properly
bounded: the unknown-model case by `identity` (which asserts `/v1/models` advertises
exactly the requested name, so a client can always tell what it is talking to), and
the context-overflow case by `token-arithmetic` and `finish-reason` (which report
what was actually produced, so a caller can see it got fewer tokens than it asked
for).

**llama.cpp's malformed-body deviation EXPIRED, which is the self-expiry working as
designed.** It was the one declaration with a weak bound (nothing else in the suite
covered it; its only mitigation was that a 500 fails loudly). From the scheduled build
of 2026-10-06 onward, llama.cpp answers a truncated body with a 4xx, the declared
deviation turned into a violation on every QA cell, and the build stopped promoting
until the entry was deleted. The check now asserts the 4xx like it does for vLLM and
SGLang.

### Ray's public listeners are an OPEN defect, not a declared exception

Recorded here because the tempting resolutions are both worse than the finding, and
because an undocumented open defect gets rediscovered as a surprise.

`base/28` reports six to seven public listeners on the vLLM and vLLM-omni images —
raylet (2), the dashboard agent (2), and two agent processes — on ports that change
every boot.

**The range is known, and it is not the kernel's.** Ray does not `bind(0)` and let
the OS assign from `ip_local_port_range`; it draws its own numbers
(`ray/_private/services.py`):

```python
def new_port(lower_bound=10000, upper_bound=65535, denylist=None):
    port = random.randint(lower_bound, upper_bound)
```

So the window is **10000-65535**, 55,536 ports, which matches every port observed
live (33365, 39753, 42437, 44217, 44227, 46163, 53265). It is far too wide to
declare: an allowlist entry covering it would pass essentially any high port, which
is not a declaration but a disabled check.

**A second consequence, and the more serious one.** That helper checks its choice
against an in-process `denylist` only — the ports Ray has already picked this run.
It does **not** test whether the port is free on the machine. (The bind-test in
`services.py` around line 1235 is specific to the dashboard port and does not cover
this path.) So Ray can select a port another service holds, or is about to hold.

Our own fixed ports inside that window include `10199` (the instance-test harness),
`18000` (vLLM's internal listener), `11111`, `16006`, `18080`, `18384` and `28265`.
Boot order makes the exposure concrete: `ray.sh` starts Ray, Ray draws roughly six
ports, and only then does `vllm.sh` start vLLM on 18000. A collision is around one
boot in a thousand and presents as an unreproducible startup failure on an image
that is otherwise fine — rare, loud rather than silent, and very hard to diagnose
without this note.

Two attempts to remove the listeners failed, both measured on live cells rather than
reasoned about:

- **Bind loopback.** Refused upstream. `--node-ip-address 127.0.0.1` is routed
  through `services.resolve_ip_for_localhost()`, documented as "Convert to a
  remotely reachable IP if the address is localhost or 127.0.0.1". The cell logged
  `Local node IP: 172.17.0.2` with the flag passed.
- **Pin the ports.** `--node-manager-port`, `--object-manager-port`,
  `--dashboard-agent-*`, `--metrics-export-port`, `--runtime-env-agent-port` and
  `--min/--max-worker-port` are all accepted — Ray rejects unknown options, and
  `--dashboard-port` in the same string took effect — and the observed ports were
  still ephemeral. Those services open more listeners than any flag governs.

**Only `6379` (GCS) is declared**, as class `internal`, because it is the only one
provably pinned. The rest stay VIOLATIONS and stay visible.

**Two fixes that must not be adopted**, both of which make the report go away
without changing what a customer runs:

1. **Do not stop starting Ray on single-GPU deployments.** It would clean the QA
   cells while leaving the exposure intact for anyone running tensor parallelism —
   hiding the defect from ourselves, which is worse than the defect.
2. **Do not widen the allowlist to cover the ephemeral range.** That declares 120
   ports nothing binds and states a pin that was measured not to hold.

The consequence is accepted: `EXPOSURE_ENFORCE` cannot go true on these images until
this is resolved upstream or a real control is found. A gate that cannot be enforced
yet is an honest state; a gate enforced over a declaration nobody established is not.

### A gating template requires the image's own suite — **GATED (L057, L072)**

**L057** was base-only from ADR 0019 until 2026-08-21, on the stated grounds that
widening it had to re-validate two live, currently-passing gates rather than turn
them red from a linter. ADR 0031 is that re-validation, and the scope is now the
gate *wiring* rather than the image class: a template is gating iff some workflow
hands it to `qa-gate.yml` as `template_dir:`. That is read from the workflows, not
from the template's name, because the generator points the gate at
`templates/default` (ADR 0010/0011 — the template users launch IS the template QA
boots), so a `*-qa` name match would exempt precisely the images with no separate
QA template. A `${{ }}` expression is skipped rather than guessed at.

**L072** closes the level above it. The GPU trio is inherited from base and is the
same three names on every image, so a template that names only the trio has a gate
certifying that the *rented box* has a working GPU while asserting nothing about
the app the image exists to ship. Measured on the case that prompted ADR 0031:
`vllm.d/10-vllm-serving.sh` opens `[[ -n "${VLLM_MODEL:-}" ]] || test_skip`, so
dropping one env var from the template deletes every vLLM assertion at once and
the image promotes green — and `build-vllm.yml` passed no `require_tests` either,
so *neither* of the two enforcement layers would have caught it. Scoped to images
that ship an own suite: a suite dir is a subdirectory of the image's
`ROOT/opt/instance-tools/tests/` holding at least one `NN-*.sh`, which excludes
`exposure-allowlist/` (`.conf` data) without a name blocklist. An image whose only
tests are base's inherits base's coverage and owes nothing extra.

### A required test must be able to fail — **GATED (L059)**

L057 makes a gating QA template *name* the tests that must have PASSED. This
closes the next hole down: a named test containing no failure path at all
reports `passed` on every box, so requiring it asserts nothing beyond the script
reaching its `test_pass`, and the gate reads as coverage while certifying
nothing. Not hypothetical — `base/62-gpu-libraries.sh` was in base-qa's
require-pass set with every branch an `echo`/`WARN` and zero `fail_later` calls,
so the third of three gating tests asserted exactly `has_gpu`, which the other
two already assert. **L059** (`check_required_tests_can_fail`) resolves each name
in `INSTANCE_TEST_REQUIRE_PASS` against the base overlay and every derivative
**and external** tests dir, and requires at least one real
`test_fail`/`fail_later` **call** — a
mention in a comment does not count, which is exactly how the defect hid.
Deliberately weak: it asserts a failure path *exists*, not that it is a good one.
Whether a test can fail at all is decidable by reading the file; whether it fails
for the right reasons is a review question.

The rule that makes such a test assertable without false-reddening images that
legitimately ship less: **absent is fine, installed-but-broken is a failure.**
Whether a library is shipped is a property of the image (ours); whether the
hardware exists is a property of the host (not ours). `ldconfig -p` distinguishes
them — `ctypes.CDLL` alone cannot, it fails identically for both.

### A deferred failure is reported before every non-failing exit — **GATED (L062)**

`fail_later` (and `http_check`, which calls it internally) only **records** a
failure; `report_failures` is what turns the record into a failing test. Reach
`test_pass` or `test_skip` with one pending and the runner exits 0 (or 77) with a
`FAIL: …` line in the log and a green verdict — skip-as-pass wearing a different
hat, on the gate that exists to close exactly that. Presence anywhere in the file
is not enough, and neither is textual order: a `report_failures` that runs only
inside a conditional does not clear a failure recorded outside it. **L062**
(`check_fail_later_is_reported`) walks each shipped test under
`ROOT/opt/instance-tools/tests/**` and `derivatives/*/ROOT/…/tests/**`, tracking
branch structure — it merges `if`/`else` arms by OR (an `elif` chain with no
`else` still merges the fall-through arm), restarts each alternative from the
state at the branch, applies a helper function's effect at its call site in body
order, and treats only an unguarded `report_failures` as a clear. Found the
honest way, twice, while adding the CUDA-libpath check to `base/60-gpu-cuda`:
once for a missing report, once for an early exit that discarded it. **Two known
blind spots**, both on the conservative side: a `fail_later` inside a subshell or
pipeline loses its record at runtime and nothing static can see it; and `case`
arms are detected as command positions but not merged as alternatives.

### No script parses nvidia-smi's table for the CUDA version — **GATED (L063)**

Driver branch 610 renamed nvidia-smi's `CUDA Version:` field to
`CUDA UMD Version:`, so every scrape of it returned empty on every 610 host at
once — deterministic and fleet-wide, not a flaky box. `cuDriverGetVersion` is a
stable C ABI that returns the same number from the driver itself. **L063**
(`check_no_nvidia_smi_text_parse`) scans every script that ships inside an image
— `ROOT/`, `portal-aio/`, derivative and external overlays, including the
extensionless tools in `ROOT/opt/instance-tools/bin` — and exempts only
`/opt/instance-tools/bin/cuda-driver-version`, which owns the one sanctioned
text fallback. Comments explaining the history are fine; code is not.

### One native-libcuda resolver, not one per caller — **GATED (L064)**

`cuDriverGetVersion` reports whichever `libcuda.so.1` the loader resolved, so any
code deciding *whether forward compat is needed* must exclude a forward-compat
library — otherwise a stop/start reads the compat version, concludes compat is
unnecessary, and the instance comes back with a newer toolkit on an older driver.
Doing that with `LD_LIBRARY_PATH=<dir> cuda-driver-version` fails **open**:
`LD_LIBRARY_PATH` is a search hint, so a directory with no loadable
`libcuda.so.1` sends the loader on to the ld.so cache — to the compat library,
silently. `cuda-driver-version --native` instead dlopens an absolute path (a name
containing `/` performs no search) and then verifies from `/proc/self/maps` which
file was actually mapped, refusing rather than guessing. **L064**
(`check_no_open_coded_native_libcuda`) forbids re-deriving that anywhere else;
probing for `libcuda.so.*` to ask "does this toolkit ship compat libs" is a
different question and stays legal. The rule exists because the same six lines
lived in both `05-configure-cuda.sh` and `base/60-gpu-cuda`, so the test agreed
with the boot script instead of checking it — and only a manual review caught it.
Behaviour is pinned in both directions by
`tools/imagegen/tests/test_cuda_driver_version.py`.

### One NVIDIA driver-version helper; GPU presence never from the /proc file — **enforced by tests (lint rule pending)**

Images must work under runc and gVisor. Under gVisor the GPU works through the
device nodes and `nvidia-smi` answers, but `/proc/driver/nvidia/` holds only
`params`: there is no `version` file. Code that read it got nothing; code that
tested for it decided there was no GPU (the portal manifest dropped its whole GPU
section). `/opt/instance-tools/bin/nvidia-driver-version` is the one reader: the
`/proc` file first (proprietary and open-module spellings; a file that does not
parse falls through), then `nvidia-smi --query-gpu=driver_version
--format=csv,noheader` (first line, trimmed, time-bounded, never the table —
L063); it prints nothing and exits non-zero when neither answers. GPU presence is
the helper answering or `/dev/nvidiactl` existing. `install-display-drivers` uses
it and fails loudly when `nvidia-smi` exists but no version comes back (no
`nvidia-smi` at all is still a quiet no-op). The portal manifest prefers the
helper and falls back in-process to the same `nvidia-smi` query, because the
latest portal is installed at first boot on images built before the helper
existed; it never reads the `/proc` file. `/opt/instance-tools/bin/is-gvisor`
(`[ -d /proc/gvisor ]`) is the one runtime check, for where no capability can be
probed. Pinned by `tools/imagegen/tests/test_nvidia_driver_version.py` and the
GPU tests in `portal-aio/tests/test_capabilities.py`. The lint rule banning other
readers of the `/proc` file lands with the desktop change, as do the other two rules from ADR 0055
condition 2.

### One TLS cert-usability predicate, not one per caller — **GATED (L066)**

"Can Caddy serve TLS with this pair?" is asked in three places — the boot script
that decides whether to regenerate (`55-tls-cert-gen.sh`), the portal component
that decides whether TLS comes up at all
(`portal-aio/caddy_manager/caddy_config_manager.py`), and the test that asserts
on the result (`base/27-caddy-tls.sh`) — and each had grown a different answer.
Two used `openssl rsa -in KEY -check`, the RSA-*only* entry point: it cannot load
an EC key, so a correct operator-supplied EC pair made the portal give up on TLS
after `MAX_RETRIES` and hard-failed the gate. Neither compared the certificate to
the key, so a mismatched pair — what a half-finished regeneration leaves —
passed both. The third hashed each side's public key before comparing, which
inverts the risk: `sha256sum` of empty input is `e3b0c442…` on *both* sides, so
two failed extractions compare equal and `[[ -n "$c" ]]` guards the digest
rather than the key. That fail-open needs **both** sides to fail: a certificate
whose SPKI **algorithm OID** openssl cannot decode (parses, passes `-checkend`,
yields no public key) supplies the cert side, and an unreadable key the other —
an unknown-OID cert against a *good* key still fails **closed**. (This file
previously called the whole thing unreachable, on the strength of a
corrupted-*modulus* fixture that could not have falsified it — any integer is a
valid modulus. Recorded because the bad inference, not the bug, is the reusable
lesson.) All three call
A helper that is PRESENT but broken is treated as MISSING. `-x` asks only whether
a file exists; a truncated or half-written `cert-usable` passes that and then
fails every predicate it is asked, so the regeneration guard is true on every
boot and the instance churns a fresh keypair and a console CSR forever — the
unbounded churn `55-tls-cert-gen.sh` exists to end, re-entered through the one
door a presence check leaves open (measured before the fix: five boots, five
keys). The gate is now the helper's own contract on inputs that cannot exist:
two absent paths must yield exit 1 with a `cert-usable:` reason.

`/opt/instance-tools/bin/cert-usable <crt> <key>`, which compares PEM SPKI
directly and reports **0 usable / 3 matched-but-expired / 1 unusable** — expiry
is a separate code because it means *regenerate* at boot and *serve anyway* at
the portal, whose only fallback is plaintext on the same public port; **3, not
2**, so a syntactically broken helper's own bash exit 2 cannot be misread as
"expired, serve anyway" (a fail-open at the TLS gate). **L066**
(`check_one_cert_usability_predicate`) blocks the spellings that have already
shipped wrong, across line breaks and in Python argv lists; it is not a proof
that no fourth implementation exists, and generic openssl use — `rand`,
`s_client`, `-checkend`, fingerprints, conversions — stays legal. Behaviour is
pinned by `tools/imagegen/tests/test_cert_usable.py` against real
RSA/EC/mismatched/expired/unreadable/unknown-algorithm fixtures, and the boot
script's across-boot convergence by `test_tls_cert_gen.py` (ADR 0026).

**The certificate follows the machine's address, outside the predicate (ADR 0049).**
Whether the SAN names the machine's live address is the boot script's question,
never `cert-usable`'s: the helper stays network-free with the same three exit
codes (`test_the_helper_never_touches_the_network`). The refresh in
`55-tls-cert-gen.sh` acts only on the pair it installed itself from the console
(fingerprint in `/etc/.instance-cert-console`), so customer pairs, the
self-signed fallback and the platform's own certificates are never touched, and
it leaves Jupyter direct-HTTPS mode (where `/.launch` signs) to the platform. It
keeps the existing key, installs a new certificate only once it is usable and
names the live address, and never removes or downgrades a working pair. It counts
only the console's answers, at most three per observed address
(`/etc/.instance-cert-ip-refresh`); a failed request is not counted. The live
address comes from the instance API, not `$PUBLIC_IPADDR`: the platform writes
that once at creation, and `10-prep-env.sh` re-applies its own snapshot of the
environment on every boot. A non-global address counts as unknown, as it does to
the signer. Pinned by scenarios 17-27 of `tls-cert-gen-harness.sh`, each guard
proven by `tls-cert-gen-mutations.py`.

**Caveat, true at the time of writing:** the portal caller is fixed *in the
repo* only. `portal-aio` is also published as a release tarball, and
`portal-aio/VERSION` has not been bumped — so the published `v3.1.4` tarball
still carries the `openssl rsa -check` form this rule bans, and the name
`v3.1.4` now denotes two different payloads. New images carry the fixed copy
(`COPY ./portal-aio`) and first-boot skips the download on version equality, so
nothing regresses; but no *running* instance gets the fix until a portal release
is cut, and a customer pinning `PORTAL_VERSION` to `v3.1.4` on a new image would
overwrite the fixed copy with the banned one. Bumping `VERSION` is an
unrevertable fleet push (`release-portal.yml` monotonic gate) and is deliberately
a separate decision — see ADR 0026.

### A test-invoked provisioner run does not touch the real one's state

`base/13-provisioner-selftest.sh` executes the shipped provisioner at boot stage
**70**; the customer's own provisioning runs at stage **75**. The provisioner
treats the environment as authoritative over the manifest through two separate
mechanisms (`_apply_env_overrides`, 8 × `PROVISIONER_*`; `apply_env_conventions`,
6 × `PROVISIONING_*`) plus `PROVISIONING_SCRIPT`, `HF_TOKEN`, `CIVITAI_TOKEN`,
`WORKSPACE` and the API credentials — and `load_manifest` expands `$VARS` in the
manifest text, so the reachable surface is "the environment", not a list. A
self-test that unsets the variables its author could name therefore runs the
customer's `post_commands` as root five stages early, writes their provisioning
log, validates their tokens against huggingface.co, and can reach
`vastai destroy instance`. The invariant is the **direction**: `env -i` plus a
named allowlist with **pinned values** — `$PATH` forwarded verbatim would leave
`wget`/`git`/`apt-get`/`vastai` resolvable from a template-set directory, so a
name-only allowlist is just a shorter deny-list — plus `PROVISIONER_STATE_DIR`
pointed at a temp dir so stage hashes cannot mark a stage complete that the real
run has not performed. It covers the test's own **fixture** too: `curl` honours
`http_proxy` and does not auto-bypass loopback, so an unscrubbed readiness probe
let a customer-set proxy skip the download section into a pass.

Not gated by the linter — the property is about side effects, not syntax — but
asserted by `tools/imagegen/tests/test_provisioner_selftest.py`, which runs the
real test under a hostile environment and then checks for the files, log lines,
state entries and outbound connections that must not exist. **Every one of those
eight canaries carries a positive control that evaluates the canary's OWN
predicate** — not a file written directly, which proves only that the directory
is writable, never that the provisioner would write it. This matters because
three of the first seven canaries were structurally unable to fire and reported
`ok` regardless: an early-aborting `PROVISIONING_APT` shadowed `post_commands`;
an unresolvable URL; and a *relative download dest* that was believed to resolve
under `$WORKSPACE` but does not — a download dest lands in the provisioner's CWD,
and `manifest.py` reads `WORKSPACE` only in `_repo_dest_from_url`, the **git-repo**
default-dest helper. So the workspace canary is now driven by a
`PROVISIONING_GIT_REPOS` entry with no dest (the one input that does consult
`$WORKSPACE`), the download canary by an absolute dest, and the `_PATH` pin by a
hostile-directory shim prepended to the harness's PATH. A canary without a proof
that it can fire is decoration.

Two canaries were rebuilt again after a later review: the workspace one fired
only when `WORKSPACE` **and** a git-repo variable both leaked, so leaking
`PROVISIONING_GIT_REPOS` alone cloned an attacker-named repo into the customer's
`/workspace` as root and still reported `ok`. It is now paired with a `git` shim
on the pinned PATH that fires on the ACT of cloning, wherever it lands — a canary
must not depend on the variable it is guarding.

`PROVISIONER_STATE_DIR` is validated rather than trusted: `clear_all_state()`
does `shutil.rmtree` and is reachable from `--force`, so it refuses relative and
system paths (a blocklist of exact roots, **not** a containment rule — the
ownership marker is the real defence). The marker is planted **only in a
directory the provisioner itself created** (`makedirs(exist_ok=False)`), so a
foreign directory it was merely pointed at is never adopted and the next
`--force` never `rmtree`s it; a directory holding only stage-hash files is
treated as ours for migration (already-deployed instances predate the marker).
The marker is written `O_CREAT|O_EXCL|O_NOFOLLOW` and verified with `os.lstat`,
so a planted symlink cannot make root write outside the state dir or forge
ownership; hash files are read and written `O_NOFOLLOW`. `clear_all_state()`
returns whether it cleared, and `--force` **aborts** on a refusal rather than
silently skipping every stage against stale hashes.

### A base/ test must hold on a BARE base image — **GATED (L067)**

`tests/base/` runs on every image, so every assertion in it has to be true of the
base image alone. `86-serverless-pyworker` asserted a running `pyworker` and a
listener on `:3000`. Base ships the pyworker unit, but what binds `:3000` is the
inference engine behind it, which base does not have — so the test was
structurally unsatisfiable. Proven live on a driver-610 host: `pyworker: RUNNING`
followed by `port 3000 not listening after 60s`.

The real cost was not one red test. Because it could not pass, `base-qa` could
never set `SERVERLESS=true` — so **85 and 86 had never executed once, anywhere**,
and serverless mode was entirely unexercised by the gate. `85` stays in base
(non-serverless services stopped, their ports closed, is a property base genuinely
owns); `86` now lives in the four engine `.d/` suites (vllm, sglang, llama,
comfyui), where the backend exists. Its `is_serverless` guard keeps it inert —
not skip-as-pass, since there is nothing to assert when the mode is off — until a
serverless template turns the mode on. **L067**
(`check_base_tests_have_no_serverless_backend`) forbids reintroducing a pyworker
or `:3000` assertion under `tests/base/`; prose explaining the history is fine.

### Process presence is not readiness — **GATED (L069)**

`65-supervisor-launch.sh` backgrounds `supervisord`; boot then walks straight on
to `70-instance-test.sh`, which backgrounds the test runner. The two are
effectively simultaneous, so the suite's **first** test runs while supervisord is
still starting. The gate it used was `pgrep -f supervisord`, which is satisfied
the instant supervisord forks — while the RPC socket that every other service
assertion needs appears later. Measured in the shipped image
(`vastai/base-image:cuda-13.2.0-auto`), idle, 16 cores:

    pgrep -f supervisord  visible at   1.7 ms
    supervisorctl status  usable at  383   ms

380 ms of window on an idle desktop; seconds on a contended host reading the
Python stdlib cold off overlayfs while it provisions. On the 2026-08-18 pytorch
promote, `base/10-supervisor` failed **0.09 s into the suite** with
`supervisorctl cannot communicate with supervisord (exit 4)`, took `20-portal`
and `26-caddy-auth` down as collateral, and blocked every tag in the batch under
all-or-nothing promotion — on an image the same suite proved healthy 53 seconds
later. Reproduced locally at 2 failures in 3 runs, idle.

The same shape one level down: the long-running `conf.d` programs carry
`startsecs=5` (`cron` and `pyworker` are `startsecs=0`), so `supervisorctl status`
legitimately reports `STARTING` for the first five seconds of such a program's
life and a single-shot check reads that as "not running". `25-caddy-proxy` gated
on `pidof caddy` and had the same defect with a five-second window instead of a
sub-second one.

One layer further in again: RUNNING answers for the *wrapper*. `caddy.sh` runs
`caddy_config_manager.py` — cost-14 bcrypt per proxied app, 43 s measured on a
contended host — before it execs `caddy run`, so the caddy BINARY appears well
after supervisord calls the program started. Every readiness question in this
suite has to name which layer it is asking about.

And when the socket is down, `supervisorctl status X | awk '{print $2}'` yields a
word from an **error message**, not an empty string — so "cannot tell" was
already being rendered as a definite answer.

The fix is in `lib.sh`, so every caller inherits it: `wait_for_supervisor`
(bounded wait for the socket, memoised in the caller's shell — inside `$( )` the
memo dies with the subshell and each of eight services would pay the full
timeout), and `assert_service_running` waiting for `RUNNING` with a `FATAL`
short-circuit.

**L069** (`check_no_presence_as_readiness_gate`) forbids asserting that a
supervisord-managed process is UP via `pgrep`/`pidof` unless something
socket-backed appears earlier in the same file. Scope, deliberately narrow:

- **Presence for IDENTITY stays legal.** Caddy's pid is genuinely needed to
  attribute its listening sockets, and supervisord cannot supply it — `caddy.sh`
  is a wrapper, so `supervisorctl pid caddy` returns the shell. Only being the
  *readiness gate* is the defect, so the rule asks about ORDER.
- **An assertion is any of `test_fail`, `test_fatal`, `fail_later`**, anywhere on
  the logical line — not only after `||`. The first version required the
  `|| test_fail` spelling, which left `|| { test_fail ...; }`, `|| fail_later`
  and `if ! pgrep ...; then test_fail; fi` all silent. The last is the most
  idiomatic rewrite of the banned line and reads *more* careful; `fail_later` is
  the house idiom in `26-caddy-auth` and `65-conditional-services`, so the rule
  was blindest in the two files most likely to grow one.
- **Negation is judged by POSITION, not by the token.** `! pidof caddy ||
  test_fail "still running"` asserts ABSENCE and is exempt; `if ! pgrep X; then
  test_fail` asserts PRESENCE and must fire. Same tokens, opposite meanings — an
  exemption keyed on a bare `!` got the second one wrong.
- **`if pgrep` predicates are exempt** — a branch is not an assertion. `if pgrep
  X; then test_fail` is an absence assertion and is likewise exempt.
- **Only WAITING helpers count as reaching the socket.** A bare `supervisorctl
  status` does not: accepting it made the rule satisfiable by hoisting a
  non-waiting call, producing a file that is lint-clean and strictly worse than
  the one that tripped it. That is how a rule gets trained out of people.
- **Helper names inside strings are ignored.** These files carry long narrative
  prose and explicit failure messages, so `echo "run wait_for_supervisor"` used
  to disarm the rule for the whole rest of the file.
- **Program names are read from `ROOT/etc/supervisor/conf.d/`**, never restated
  in the linter, so adding a program arms the rule for it.
- Weak by design, following L059: it checks that the file reached the socket
  first, not that the wait covers the same service. A wait for the wrong service
  is a review problem; no wait at all is a structural one, and only the second is
  decidable by reading the file.
- **Known blind spots, stated rather than implied.** A service name held in a
  variable (`pgrep -f "$svc"`) cannot be resolved statically, and the
  `grep "[s]upervisord"` bracket idiom does not match the program name as
  written. Neither is in the tree; both would pass.

### The home/environment sync is exercised by the gate — base-qa runs it

Boot stages 35 and 37 move `/root`, `/home/*` and `/venv/*` onto `$WORKSPACE` and
symlink them back. **Nothing in this repo turned them on**, so a change to that
code first executed on a customer instance — which is how a bounded-wait fix
shipped with a `return 1` sitting between the `.ssh` MOVE and the symlink back,
leaving an instance that boots green with key-based SSH dead and
`46-user-propagate-ssh-keys.sh` dying on `realpath` under `set -euo pipefail`.

`templates/base-qa` now sets `--sync-home --sync-environment`, deliberately
**without a volume**. No volume is needed to exercise it: `$WORKSPACE` defaults to
a container directory, and the lock, the completion markers, the wait, the
relinking and the `.ssh` round-trip are all identical. Only the multi-instance
race needs a shared volume, and that is a different question from "does this code
still work at all". Measured cost on base: ~17s.

`base/36-home-env-sync.sh` asserts the outcome — that `/root` and `/venv/main`
resolve, that `.synced` is present and `.syncing` is gone, that `.ssh` was
relinked rather than stranded, and that the interpreter in the synced venv
actually executes, because a relink to a half-copied tree resolves fine and runs
nothing. It self-skips when the flags are off, which is correct for every other
image, so `base-qa` names it in `INSTANCE_TEST_REQUIRE_PASS` where that would be
a hole (ADR 0019).

### The launch environment is written to /etc/environment literally — **enforced by test (ADR 0052)**

`10-prep-env.sh` dumps the launch env into `/etc/environment`, which the boot shell,
login shells and supervisor scripts all source, and pam_env and linux-desktop's
`export_env.sh` parse without a shell. Each value gets the quoting every reader agrees
on: `NAME='value'` without a `'`; `NAME="value"` with a `'` but none of `$` `` ` `` `"`
`\`; otherwise a form only bash reads (`'it'\''s'`, or `$'...'` for a control
character: pam_env gets the raw quoted text, the desktop parser skips it). pam_env cuts
any value at its first `#`, whatever the quoting. Sourcing restores exactly what Docker
passed. Nothing is expanded (a generated secret
like `p4$sW0rd` stays intact) and nothing in a value runs. Each variable stays on one
`^NAME=` line, which ADR 0014's `_vast_user_set` depends on. Names that are not shell
identifiers are skipped. `tools/imagegen/tests/test_prep_env_sh.py` sources the
shipped function in a boot-like and a fresh shell, and catches the old `"%s"`
quoting, the `$NAME`-expanding variant and an unescaped embedded `'`, reads the file as
pam_env and the desktop parser do, runs the dump under bash 3.2 and 4.2 (docker), and
checks that `boot_default.sh` unsets every stage's `_VAST_*_LIB_ONLY` switch so a
template can't skip a stage. On a live instance, `base/57-env-literal` (required to pass
in base-qa in all three copies of the list, whose onstart exports the `QA_ENV_*`
probes) checks the same values in a fresh shell, supervisord and caddy.
Because the file no longer expands `$VAR`, the provisioner expands variables in
env-value destination paths itself (`PROVISIONING_DOWNLOADS`, `env_merge`,
`PROVISIONING_GIT_REPOS`, and a local `PROVISIONING_MANIFEST`/`PROVISIONING_SCRIPT`
path; not URLs), with shell semantics in one pass: the SD Forge and A1111 recommended templates set
`url|${WORKSPACE}/...` and relied on the old expansion. `provisioner/tests/test_manifest.py`
covers it, and test 57 checks base-qa's `${WORKSPACE}` download landed in the workspace.
Not statically gated: the property is about what bash does with the output, so only
executing it proves it.

### supervisord's control socket stays at its shipped path wherever it can — **enforced by test**

supervisord binds a temporary name and hard-links it to `/var/run/supervisor.sock`. Some
root filesystems (gVisor with a host-served root) refuse `link()` on a unix socket, and
supervisord then retries forever and starts nothing. `65-supervisor-launch.sh`, every
boot: removes `/var/run/supervisor.sock` (socket or symlink) and
`/etc/supervisor/conf.d/vast-supervisor-socket.conf`; probes bind-then-link in that
directory. If it works the layout is the shipped one: a plain socket, no include. If not,
it `mkdir`s (no `-p`) `/dev/shm/vast-supervisor`, refuses it unless root-owned, 0700 and
not a symlink, probes it, writes the include (only `[unix_http_server] file=`) and links
the usual path to the socket there. `serverurl` stays literal. If nothing works
supervisord is not launched, and `95-supervisor-wait.sh` keeps the boot (the container's
main process) alive instead of returning, so SSH and Jupyter stay up. The chosen path is
logged as `[supervisor-launch] control socket: ...`. `13-run-dirs.sh` recreates
`/run/user/1001` (0700, 1001:0) and `/run/dbus` before that, non-recursively, refusing a
symlink at the path or its parent, and is a no-op where they are already right.
`tools/imagegen/tests/test_supervisor_socket_sh.py` and `test_run_dirs_sh.py` drive the
shipped functions against temporary paths. On a live instance `base/10-supervisor`
re-probes independently: where the probe works the socket must be plain (`[ -S ] && [ ! -L ]`)
with no include, otherwise the symlink, directory and include are checked; in both cases
`supervisorctl status` run with `env -i` (the binary found on PATH first; external images keep it in their own venv) must work. The fallback socket is lost to an
`rm -rf /dev/shm/*` until the next boot.

### Runtime races found by audit 2026-08-20 — fixed, NOT gated

Auditing the whole image surface for the pattern behind L069 and L071 —
*readiness inferred from something other than the thing about to be used* —
turned up four more, three of them reaching a paying customer's instance rather
than a CI cell. None is gated: they are one-off structural fixes, not a rule a
linter can express. Recorded so the pattern is recognisable next time.

**`/etc/portal.yaml` was a presence-gated handshake with a non-atomic writer.**
`exit_portal.sh` waited for the file to EXIST, then decided from its CONTENT.
`caddy_config_manager.py` wrote it with `open(path,"w")`, which truncates
immediately and only lands content at close — measured at ~0.5 ms idle and 90 ms
under CPU throttling, with an independent observer reading an incomplete file in
300/300 trials. Six services key their entire startup on that grep. Losing is not
a retry: the self-skip is `sleep 6; exit 0`, and `autorestart=unexpected` +
`exitcodes=0` makes supervisord treat it as intentional, so the service is gone
for the life of the instance — and the portal HIDES it, because a skip marker
means "not configured" rather than "failed". Worse, `caddy.sh` ran
`touch /etc/portal.yaml` unconditionally, including when the configurator had
raised, so one malformed `PORTAL_CONFIG` entry left a zero-byte file on `/etc`
(which survives stop/start) and every subsequent boot lost the whole portal.
Now: `tempfile` + `os.replace` (the pattern `provisioner/manifest.py` already
used) and a bounded wait for a NON-EMPTY file.

Three corrections came out of review, and each is the same mistake in a new
place. `mkstemp` creates **0600** and `os.replace` publishes that inode, so the
atomic write made `/etc/portal.yaml` root-only — and `syncthing.conf` is the one
base unit that drops privileges (`user=user`), so its grep got EACCES and it
self-skipped permanently. That is the exact failure being fixed, reintroduced by
the fix, deterministically rather than as a race, and persisted on `/etc` where
an image rollback would not clear it. The write now preserves an operator's mode
or falls back to 0644, and resolves symlinks first, because `os.replace` unlinks
a symlink where `open(w)` wrote through it.

And the placeholder must not be published when the configurator FAILED.
`applications: {}` is well-formed and non-empty, so it sails past the very
non-empty wait added above; the grep then misses and all six services self-skip
silently — making the loud path unreachable in precisely the case it was written
for. `caddy.sh` now publishes it only when `PORTAL_CONFIG` is genuinely empty,
and leaves the file absent otherwise so the waiters time out and report.

**The `.syncing` marker was not the lock.** `35-sync-home-dirs.sh` and
`37-sync-environment.sh` acquire with `mkdir "$dir"` — atomic — and then `touch
"$dir/.syncing"` a syscall later. A co-located instance sharing the volume that
observed the directory between the two found no marker, exited its wait on the
first iteration, and ran `rm -rf /venv/main; ln -s ...` against a tree still
being copied. Everything from boot stage 45 onward then runs against a dangling
symlink with no python. Absence of an in-progress marker cannot distinguish "not
started" from "finished", so both now wait for a `.synced` COMPLETION marker,
with a legacy fallback for trees written before markers existed, and a bounded
budget — `.syncing` lives on a shared volume, so an instance destroyed mid-sync
would otherwise block every later instance forever at boot stage 35, before
supervisord launches.

The bound needed two things review caught. `boot_default.sh` DISCARDS a stage's
exit status, so `return 1` is not "fail loudly" — it is "carry on with the stage
half-applied", and by then `35-sync-home-dirs.sh` has already MOVED every `.ssh`
directory to `/home_ssh` with the symlinks back still below the return. The
instance would boot to a green portal with key-based SSH dead and the customer's
home invisible, and `46-user-propagate-ssh-keys.sh` would die on its first line
(`realpath` under `set -euo pipefail`) rather than recreating anything. The
timeout path now restores those links before returning. And the remediation text
now distinguishes a partial tree (delete the directory) from a lock taken by an
instance that died before writing anything (also delete it) — the original text
said "remove `.syncing`", which for a partial tree tells the operator to make it
pass the legacy discriminator and get symlinked.

**Provisioner-registered services could never reach FATAL.** The generated conf
used `autorestart=true` + `startsecs=0` against the base convention of
`unexpected` + `5`. `startsecs=0` is process presence as readiness, encoded as
the default for every manifest-registered customer app; `autorestart=true`
restarts even on a clean exit 0, so the self-skip idiom became a permanent
six-second loop. Measured side by side against a crashing command: the base
convention reaches FATAL and stops, while the generated one re-execs about once a
second for the life of the instance with `supervisorctl status`, the portal
process list and every health check reporting RUNNING.

**The provisioner registered services against a supervisord that could not hear
it.** `supervisorctl reread`/`update` ran at boot stage 75 — inside the window
L069 measured — with `check=False`, and the result was discarded. The conf files
were on disk, so it logged success, the caller wrote the stage hash (never
retried), and the boot set `/.provisioning_complete`. Both detectors fail open:
`base/12-provisioning` passes on the marker, and `65-conditional-services`
downgrades the exact tell to a WARN. It now waits for the RPC socket, and asserts the thing that is actually ours:
that each service it just wrote is known to supervisord. Not the global
`reread` verdict — that parses EVERY file in `conf.d`, so a malformed unit from
a derivative or a customer's own `write_files` would have failed the phase and
aborted the remaining provisioning, including `post_commands` and
`PROVISIONING_SCRIPT`, over a file with nothing to do with that manifest. Note where this sat: L069/L070/L071 all gate
`supervisorctl` readiness in `tests/` only, and the one place in the SHIPPED
RUNTIME that called it with no wait and ignored the exit code was covered by
none of them.

### A restart is not a readiness event — **GATED (L071)**

Two halves of one defect, both measured on live QA hosts, and the second is the
one that cost cells.

`supervisorctl restart` returns when the WRAPPER clears its `startsecs`, not when
the service is usable. Measured in the shipped image with a wrapper that binds
late: restart returned after **5145 ms** with the port still answering `000`.
`26-caddy-auth`'s skip path restarted caddy with no wait at all, which also
leaked a rebinding caddy into `27-caddy-tls` — the file that runs next.

`wait_for_caddy`'s default port is **2019**, Caddy's admin endpoint. It is
enabled by default (`caddy_config_manager.py` emits no `admin` directive) and it
binds before the site listeners are provisioned. `26-caddy-auth` called it bare
six times and then probed `:1111` and `:6006`; it returned success on 2019 with
the site ports unbound, and the checks recorded `expected 401, got 000` — twice
on one machine, on an image the same run proved healthy 12 seconds later.
`27-caddy-tls` never had this defect: it passes `"$test_port"` explicitly.

The silent variant is worse than the loud one. `find_caddy_ports` keys on
`ss -tln`, so a caddy that has not finished binding yields NO ports and
`26-caddy-auth` takes its `test_skip "no external caddy ports found"` exit — a
green run that asserted nothing about auth at all.

The fix is `wait_for_caddy_ports`, which waits until every port the Caddyfile
DECLARES is listening — answerable from the Caddyfile before the listeners
exist, which is the whole point.

**L071** requires every `supervisorctl restart` in a shipped test to be followed
by a readiness wait, and forbids a bare `wait_for_caddy`. Scoped honestly, in
L066's phrasing: it gates that a wait EXISTS and that it NAMES a port, not that
the port is the one the next assertion uses.

### The derivative phase does not start on a failed base — ADR 0030

`base/` is the platform contract and is cheap: 66 s mean across the 70 cells of
the 2026-08-20 pytorch promote. The `*.d/` suites are the expensive part — 79 s
on pytorch, but tens of minutes on an image that downloads model weights and runs
inference.

Under ADR 0019 a failed test meant BLOCK, so finishing the run bought diagnostic
detail. Under ADR 0029 any failure redraws, so once base is red the cell is
already lost and the tail can only spend a rented GPU to reach a conclusion
already reached — then be discarded and paid for again on the redraw. A
derivative PASS on a platform failing its own base contract is not evidence
either.

`runner.sh` now finishes the base phase and refuses to enter the derivative
phase if it failed. The cut is at the phase boundary, NOT at the failing test:
base tests cost seconds, and aborting on the first red would have destroyed the
evidence that produced ADR 0029's amendment — `10-supervisor`, `20-portal` and
`26-caddy-auth` failing together is what identified one shared root cause, and
`67-service-functionality` passing 53 s later is what proved the host innocent.

The report says **NOT ATTEMPTED** in those words. The required-pass gate already
treats a skipped required test as a failure, so the machinery cannot mistake an
unrun test for a passing one; the wording is for the human reading the summary.

### Readiness budgets are levers, and their floors are gated — **GATED (L070)**

The same 2026-08-18 batch lost two more cells to timeouts that are judgement, not
structure. This section previously said they were "fixed but NOT gated", on the
grounds that a linter cannot decide whether a number is large enough. That was
half true and, as an argument for gating nothing, wrong: a linter cannot decide
**sufficiency**, but it can decide whether a budget has been put back **below the
cost that was actually measured**. It had to be: reverting `HTTP_CHECK_MAX_TIME`
to 5 and the portal budget to 30 — the two exact values that failed real cells —
passed every test in this repo.

Two properties, pulling opposite ways, which is why they are one rule:

- **Overridable.** The suite ships INSIDE the image, so a baked number can only
  be corrected by rebuilding and re-promoting every image in the family. Behind
  `${VAR:-N}` it is a template edit. Every other tunable in this harness
  (`PROV_TIMEOUT`, `INSTANCE_TEST_DEFAULT_TIMEOUT`, `EXPOSURE_ENFORCE`) is
  already env-driven; these were the exception.
- **Floor-pinned.** An overridable default is also easy to edit downwards, and
  the values that failed are the ones someone would reach for.

**L070** (`check_readiness_budget_floors`) enforces both, plus the obvious
corollary that `http_check` must READ the variable — a lever nothing uses is not
a lever. It is a FLOOR, not an equality: raising a budget after a new measurement
must never require a linter change.

`caddy hash-password` emits bcrypt at cost **14**, and Caddy verifies an unknown
username against a fake hash anyway so timing cannot enumerate accounts. It
caches successes only, so every distinct WRONG credential pays a full
verification — which is precisely what the auth-rejection checks send. bcrypt is
single-threaded, so the cost tracks the CPU share the container gets. Measured in
the shipped image:

| CPU quota | mean wrong-credential latency |
|---|---|
| 16 cores idle | 690 ms |
| `--cpus=0.50` | 1410 ms |
| `--cpus=0.25` | 2232 ms |
| `--cpus=0.12` | 4666 ms |

`http_check`'s `--max-time 5` sat inside that range, so two rejection checks
returned `000` — a curl timeout, not a server answer — and failed a base test on
a healthy image. `HTTP_CHECK_MAX_TIME` now defaults to **20 s**, covering roughly
a 0.03-core share, and the same raised budget applies to the raw `curl` calls in
`26-caddy-auth` that hit the same auth-protected URLs. The old
budget was also self-amplifying: when curl gives up Caddy carries on computing
the abandoned bcrypt on the same starved core the next check needs, which is why
the production failure came in pairs. Reproduced at `--cpus=0.12`: forcing one
check back to 5 s made the *next* fail at 20 s and reproduced the production line
verbatim; at 20 s throughout, clean. An earlier version of this fix declared `# TEST_TIMEOUT=900` on `26-caddy-auth`
to cover the raised budgets. That was wrong twice: 900 is exactly
`INSTANCE_TEST_DEFAULT_TIMEOUT` in the promote workflow, so it changed nothing in
CI, and it CUT the runner's own 3600 s default by 4x for anyone running the suite
by hand — the slow case it was meant to protect. The ceiling is bounded in the
code instead: the first caddy restart that does not come back now fails the test
immediately, so the worst case is one caddy budget plus the `http_check`s rather
than six budgets.

**A third instance of the same defect was left behind by the first pass.**
`wait_for_caddy` was still 30 s against that measured 43 s restart, and its expiry
only WARNed — every caller ignored it, so the next `http_check` hit a port with no
listener and recorded `expected 401, got 000`, indistinguishable from the bcrypt
timeout and NOT fixable by a longer `--max-time`, because a refused connection
returns instantly. It is now `CADDY_READY_TIMEOUT` (120 s) and every caller fails
the test on expiry.

`20-portal`'s 30 s was a budget for a process, but the wait is on a chain. The
portal binds in 1.9 s (4 cores) / 2.9 s (`--cpus=0.5`) measured cold. What it
waits on is `exit_portal.sh`, which blocks until `/etc/portal.yaml` exists —
created by `caddy.sh` only after `caddy_config_manager.py` has run, which hashes
once per proxied app. On 2026-08-18 the test gave up at 30 s and
`67-service-functionality` passed on the same endpoints 53 s later, on the same
instance; a caddy restart on that box took 43 s. Now `PORTAL_READY_TIMEOUT`,
**120 s**.

`wait_for_url` also could not honour any budget: it had no `--max-time` on the
probe and only advanced its counter when a probe COMPLETED, so a service that
accepts a connection and then wedges blocked the first `curl` forever and the
test ran to the runner's timeout — reporting `timedout`, which names no failing
check at all. Both wait helpers now bound the probe and use a wall-clock
deadline.

### A serverless QA cell cannot reach the production autoscaler — **GATED (L079)**

The worker POSTs its status to `${REPORT_ADDR}/worker_status/`, and **both** layers default
that variable to the live autoscaler:

```
start_server.sh:19   REPORT_ADDR="${REPORT_ADDR:-https://run.vast.ai}"
backend.py:94        os.environ.get("REPORT_ADDR", "https://run.vast.ai")
```

So a cell that sets nothing does not post nowhere — it posts to production. Until
2026-08-27 the declared serverless cells on sglang and llama-cpp did exactly that on every
run since they existed: disposable QA instances announcing themselves to the real
autoscaler as workers, with an unset `MASTER_TOKEN` and a real `CONTAINER_ID`.

**The cause was a good rule applied to the wrong variable.** Those cells deliberately pass
nothing beyond `SERVERLESS=true`, so that `BACKEND`, `MODEL_NAME` and `MODEL_LOG` are read
from the image's own bakes instead of being overridden by the gate — that minimalism is
correct, and it is the whole claim of the serverless-enablement work. `REPORT_ADDR` is not
product configuration; it is the address of a live external service, and there "inherit the
default" means "inherit production". The detection cells added the same day set it and were
never affected, which is why the contrast made the gap visible at all.

**An allowlist on the value, not a blocklist of known hosts.** The address must be under the
RFC 2606 reserved `.invalid` TLD or a loopback literal. Blocklisting `run.vast.ai` by name
would pass every other live endpoint someone reaches for next — the same
enumerate-the-failures shape that let a cancelled run announce a promotion earlier the same
day. `.invalid` cannot resolve, so the POST dies in DNS and no live endpoint can be touched
whatever the value is later renamed to.

**What this costs, stated honestly:** `metrics.py` retries 3x at 2s intervals, logs at DEBUG
and carries on, so the worker still starts, binds :3000, serves and benchmarks. No serverless
QA cell has ever proved that worker status REACHES the autoscaler, and none can — that would
require POSTing fabricated status to production with a fake token. The cells now decline to
imply otherwise rather than quietly doing the real thing.

### A CUDA label is read off the ARTIFACT, never inferred from the tag name — ADR 0035

An upstream tag's spelling is not a stable statement about its contents, because we do
not control the vocabulary and upstream can re-point a name without renaming it.

`vllm/vllm-omni` did exactly that: the bare tag meant CUDA 12.9 up to `v0.18.0` and
CUDA 13.0 from `v0.20.0`, with no `-cu130` variant published to signal the change.
`build-vllm-omni.yml` hardcoded bare -> 12.9, so five published tags
(`v0.20.0` through `v0.28.0`, `-cuda-12.9`) contain CUDA **13.0.2**. The CUDA minor
drives host driver matching, so an understated label can place an image on a host whose
driver cannot run it. The genuine 12.9 image (`minimax-h3-cu129`) was never built,
because the mapper had no `-cu129` branch.

The trap worth recording: `build-vllm.yml` had already met this change and answered it
with `$has_cu130` — treat the bare tag as 13.0 only when no explicit `-cu130` exists.
Copying that to omni looks like the obvious fix and is wrong, because omni has never
published `-cu130`; verified against live tags, it relabels the genuinely-12.9
`v0.14.0`/`v0.16.0`/`v0.18.0` images as 13.0. **A heuristic that is correct for one
upstream is not correct for another that spells things differently.**

So: read `CUDA_VERSION` from the upstream image config, truncate to `major.minor`, and
skip any variant whose CUDA cannot be read rather than defaulting it. Selection is
anchored to `^<version>(-cu[0-9]+)?$` (as `build-sglang.yml:118` already does), which is
what makes reading the artifact safe — `startswith` alone admits `v0.28.0rc1` and
`v0.26.0post1.*`, whose configs resolve to a real CUDA and would enter the matrix as
duplicates.

**A second failure mode, found converting `build-sglang.yml`'s release path
(2026-09-02).** The same inference can DROP an image rather than mislabel one, which is
quieter still. That rule read "treat the bare tag as 13.0 only when no `-cu130` exists",
so for the pre-v0.5.11 shape — bare plus `-cu130`, no `-cu129` — the bare tag matched no
branch and fell through to `empty`. `lmsysorg/sglang:v0.5.8` reports CUDA 12.9.1 today,
so rebuilding it would have silently produced ONE image instead of two, losing the 12.9
build with no error anywhere. Reading the artifact is correct in both eras without
knowing which one it is looking at.

That conversion also has to keep an alias from becoming a duplicate: upstream publishes
the bare tag and `-cuNNN` as the SAME digest (`v0.5.18` and `v0.5.18-cu130` are one
image). Dedupe on **digest**, preferring the explicit name, and reserve the hard error
for two DIFFERENT digests landing on one CUDA label. A blanket collision error — correct
for `vllm-omni`, which has no aliases — would fail every sglang release build.

**GATED (L087), 2026-09-02.** All six sites now read the artifact — `build-vllm.yml`
(nightly + release), `build-vllm-omni.yml` (nightly + release), `build-sglang.yml`
(nightly + release) — so the rule lands on a clean baseline.

Two things about the rule's shape are load-bearing, and both come from how this defect
actually behaved rather than from how it was first described:

- **Scoped to workflows that consume `check-dockerhub-release`**, i.e. those resolving
  someone else's image by tag. `build-comfyui.yml`'s `{cuda: "12.9", py: "py312"}` matrix
  selects OUR pytorch base: a build input we control, not a claim about a foreign
  artifact. A rule that reds it would be wrong.
- **Checked PER STEP, not per file.** `build-vllm-omni.yml` had its release path
  converted and its nightly path left hardcoded in the same file — a file-level check
  finds `CUDA_VERSION` present and calls it clean, which is precisely how that one
  survived a fix aimed at it. `test_L087_is_PER_STEP_not_per_file` pins this.

### A Slack headline may claim a promotion only where the promotion SUCCEEDED — **GATED (test_promote_notification_truth.py)**

The rule is one sentence: **enumerate the way it goes RIGHT, never the ways it goes wrong.**
Every headline that can render "promoted" must be keyed on `needs.<promoting job>.result !=
'success'` taking the negative branch first. The promoting job is `promote` or
`merge-manifests` — two names across the whole tree, and the convention is load-bearing.

This repo has now been bitten by the same class four times, each time in a workflow the
previous fix did not reach:

1. **2026-08-14** — a QA cell drew a GPU-less host, the gate correctly blocked, `promote` was
   skipped, and Slack said "Base image promoted — 1 auto tag(s) HELD". Both arms of the
   expression opened with "Base image promoted" and never consulted `needs.promote.result`.
2. **The first fix** enumerated `'skipped'` and `'failure'` and fell through to the success
   text. A **cancelled** run is neither, so the same false line came back.
3. **2026-08-17** — `build-result` read `needs.build.result` alone, so a run that lost a
   manifest to a GitHub 429 reported "Base Image Build Successful".
4. **2026-08-27** — three branch dispatches were cancelled at the production approval gate.
   Every QA cell had passed, so `qa.outputs.gated` was `'true'` and `merge-manifests` ended
   `'cancelled'`, which is not `'failure'`. Slack: `:x: vLLM promoted — live-GPU QA passed`
   and the same for SGLang, next to red run cards, for images that were not promoted and
   could not have been. `build-llama-cpp.yml` had already been fixed and its comment named
   the other three files by name, adding "the shared guard is the real fix" — which was never
   built, so the fix stayed a local patch and the defect stayed shipped.

**The icon being right does not rescue a false sentence.** In (4) the ❌ was correct
(`build-result` reads the promoting job) while the words said the opposite. That is the worst
combination available: a reader who trusts the words is misinformed, and a reader who notices
the contradiction learns to discount the words entirely — which disarms every future headline.

**The guard is now over ALL callers of `notify-slack.yml`**, discovered by walking the
workflow directory, not over an enumerated list — the enumeration is the same defect one
level up. Two supporting properties, each of which was independently missing:

- `test_the_walker_actually_finds_the_callers` pins a floor on how many notifiers are in
  scope. A discovery-based guard that matches nothing reports green forever.
- `imagegen-tests.yml` must trigger on `.github/workflows/**`, not on four named files. The
  guard reads every workflow, so a PR touching only `build-vllm.yml`'s headline has to run
  it — under the old list it did not, which is precisely how (4) shipped.

### The studio's CUDA backend must be USABLE, not merely present — **GATED (L056, L081)**

ADR 0016 found `unsloth studio setup` shipping a CPU-only llama.cpp: `setup.sh` gates
`-DGGML_CUDA=ON` on a runtime GPU probe that `docker build` cannot satisfy, so it fell
through silently and every inference ran on CPU. The guard was `test -f …libggml-cuda.so`,
and while the binary was COMPILED here that was sufficient — the failure produced no file
at all.

**ADR 0018 invalidates that reasoning.** Once the backend arrives as a prebuilt bundle,
`test -f` is satisfied by `tar x` and proves nothing. llama.cpp is built
`GGML_BACKEND_DL=ON`, so the CUDA backend is a dlopen'd plugin: one that fails to load is
skipped **silently** and the binary serves correct answers, slowly, forever. Same defect,
now expressible with the file present.

Three failures, three instruments, and none of them subsumes another:

| Failure | Instrument | Why the others miss it |
|---|---|---|
| the install did not happen | `test -f …libggml-cuda.so` | — |
| it happened against the wrong CUDA | `ldd -r`, **output inspected** | the file exists; `cuobjdump` reads cubins, not the link closure |
| no cubin for an admitted GPU | `cuobjdump --list-elf` vs literal `sm_NN` | it resolves and loads; it CRASHES at kernel launch (no-kernel-image) rather than falling back |

**`ldd -r` exits 0 while printing `undefined symbol`.** Running it is not the check —
reading its output is. An unchecked run is decoration of the same shape as the
`file … || true` that once "verified" an architecture.

**Read the arch set from the ARTIFACT, never the vendor's metadata.** Measured on a real
release, the bundle's own manifest claimed `sm_103` that `cuobjdump` shows the binary does
not contain.

**Name the BRACKET, not one arch** — the template's `compute_cap` floor and its ceiling. A
build can satisfy one end of the admitted range and miss the other.

Scope: both rules trigger on `unsloth studio setup`, so they cover `unsloth-studio` (now
prebuilt) and `aio-studio` (still source-built). The `ldd -r` requirement applies to both
because the failure it catches does not depend on where the binary came from.

### A bind verdict comes from ss's LOCAL column, never the whole line — **GATED (L082)**

`ss -tln` prints `State Recv-Q Send-Q Local:Port Peer:Port`, and for a **listening** socket
the peer column is always `0.0.0.0:*` (or `[::]:*`) whatever the socket bound to. So

```bash
ss -tln | grep ":8080 " | grep -q "0.0.0.0:"      # true for EVERY listener
```

matches the peer column and is true regardless of the address under test. The address is
field 4.

**Both directions of this were shipping at once**, from one root cause:

- A test expecting LOOPBACK makes the always-true match **always fail**. Measured live on
  a QA cell: `LISTEN 0 2048 127.0.0.1:18888 0.0.0.0:*` — a correct bind — reported as
  `bound to a PUBLIC interface`, failed the cell, and then burned two host redraws
  reproducing an image-independent test bug on fresh hardware.
- `base/65-conditional-services` expects `0.0.0.0` (`.launch`-managed jupyter is
  deliberately public, with TLS), so the same match returned the desired answer **by
  accident** and its `WARN` branch could never fire — a check that cannot fail, in the
  shipped base image.

The fix is a shared helper rather than a corrected regex per caller, because the trap is
in the column layout and every hand-written match re-encounters it: `listener_local_addr`
extracts field 4, `listener_is_public` anchors a wildcard match at the start of it —
unanchored, `0.0.0.0` also matches inside a port or a longer address form, and the port
match is anchored too so `118888` is not a listener on `18888`.

**Scope honestly:** this gates ADDRESS matching only. Reading an `ss` line for a PORT
(`grep -q ":${port} "`) or a pid is unambiguous across columns and is deliberately not
caught — over-firing would push authors toward `awk` for cases that never needed it.

**Bind helpers check that `ss` lists every address family** (behavioural; tested off-box, not
linted). `listeners_visible tcp|udp` (one copy, in `exposure_scan.py --visible`) binds a loopback
sentinel per family (v6 only where a `::1` bind succeeds) and requires `ss` to show it.
`listener_is_public`, `listener_local_addr` and `listener_owner` fail the test as "cannot
determine" when it does not, and `base/28-inadvertent-exposure` fails as "undecided", whatever
`EXPOSURE_ENFORCE` says. `exposure_scan.py` exits 2 for a missing table, a failing `ss`, or a
sentinel `ss` does not show.
**These checks run under runc (ADR 0055 condition 7, as amended).** Under gVisor test 28 skips
("exposure is verified under runc"), and the bind helpers print "not run under gVisor" and return
false. Callers ask `bind_checks_apply` first; a derivative test guards that call with `declare -F`
for a `lib.sh` from an older base. The runtime check is `is_gvisor_runtime`, a fixed path in
`lib.sh`. Tests: `test_instance_test_lib_sh.py`, `test_exposure_scan.py`.

### A supervisor state is not a functional verdict, and "expected" is decided positively — **GATED (L086)**

`service_running` reports a supervisord STATE. Using it as an `if` guard —
`if service_running x && wait_for_port p; then … else skip; fi` — collapses three different
worlds into one silent pass: **not configured**, **RUNNING but never bound its port**, and
**supervisord has never heard of it**. A jupyter that hangs without exiting binds nothing,
and the suite reported ALL TESTS PASSED. `autorestart=unexpected` catches CRASHES, so the
hang is precisely the state nothing else covers. `assert_service_serving NAME PORT` fails on
either half.

**The correction to the first fix is the more important half.** Deciding "is this service
expected?" from `/etc/supervisor/conf.d/NAME.conf` alone is WRONG and would have broken the
build: `syncthing.conf` and `tensorboard.conf` ship unconditionally in base, but 5 of the 7
QA templates carry no portal entry for them, so `exit_portal.sh` correctly exits 0 and the
service sits EXITED by design. Requiring the port there is a 60s wait and a hard fail on a
healthy image — and `runner.sh` skips the entire derivative phase on any `base/*` failure,
so it would have reddened every derivative QA cell. `base-qa` and `pytorch-qa` list every
entry, which is exactly why it looked safe when only base was considered.

The predicate is **configured AND routed AND not-serverless**:

```bash
[[ -f /etc/supervisor/conf.d/<name>.conf ]] && portal_has_entry "<term>" && ! is_serverless
```

The `! is_serverless` half is not optional: `base/85-serverless-services` asserts these SAME
programs are STOPPED in serverless mode, so without it two base tests assert opposite
verdicts on one instance.

### Three more shapes codified from the same audit — **GATED (L083, L084, L085)**

- **`fail_later` takes LABEL and MSG.** A third argument is dropped, the message truncates,
  and the prose fragment becomes the FAILURES label, so `report_failures` emits a sentence
  where a greppable label belongs.
- **`curl -w '%{http_code}' … || echo 000` yields `000000`.** curl writes the template and
  THEN exits non-zero, so the fallback appends and the value matches no arm the author
  wrote. curl already emits `000`.
- **A readiness default must be under the file's own `# TEST_TIMEOUT`.** `runner.sh` execs
  each test under `timeout ${TEST_TIMEOUT}`, so a longer wait is killed mid-flight and
  reported as a bare timeout naming no check — the least actionable failure the harness can
  produce.

**Both new rules shipped broken and were caught before merge**, which is the argument for
running a rule against real input rather than reasoning about it: `L084` was INERT against
the two-line form it was written from (capture and fallback either side of a line
continuation) while FIRING on correct code (a `|| echo WARN` belonging to a later
statement), and the arity counter ran past `;` and ignored single quotes. A rule that cannot
fire is decoration; a rule that fires on correct code is worse than none.

### The cloudflared binary is unpinned, and a CONTRACT is what guards it

`Dockerfile` fetches `cloudflared-linux-${TARGETARCH}` from `releases/latest`, so
what ships is whatever Cloudflare published that morning (observed: 2026.8.2,
built the previous day). That is deliberate — a pin is a knob someone has to turn
on every rebuild, and a version bumped only under time pressure is one nobody
validates. What replaces it is `portal-aio/tests/test_cloudflared_contract.py`,
asserting the three things `tunnel_manager` actually depends on against whatever
binary just shipped: both argv shapes, `--no-autoupdate` **applied** (its absence
removes the key from cloudflared's echoed `Settings: map[...]`, so "accepted" and
"honoured" are distinguishable), and a quick-tunnel announcement matching
`QUICK_TUNNEL_URL_RE` — a module constant both the code and the test read, never
a copy.

**Per architecture.** amd64 and arm64 are different release artifacts, so the
build-time job runs one cell per arch (QEMU/binfmt for the arm64 ELF) and no more:
Cloudflare rate-limits quick-tunnel creation, so a cell per config x python would
rate-limit itself and then report the rate limit as a defect.

**Three outcomes, default BLOCK.** A usage rejection, an unapplied flag, or a
tunnel that announces nothing parseable fails. Only an explicit rate limit
(`429|too many requests|rate.?limit|quota exceeded|error code: 1015`) or an
explicit transport failure (`dial tcp|i/o timeout|no such host|…`) is
inconclusive. The first version folded `failed to request quick Tunnel` into the
rate-limit pattern, so the one failure the gate exists to catch was being skipped.
(An earlier draft of this section called that string the *universal* wrapper for
the creation path. It is not — the rate-limit path emits `failed to unmarshal
quick Tunnel` instead. The claim was reasoned, not measured; the discriminator is
the cause, never the wrapper.)

**Positive evidence is checked BEFORE negative evidence.** If cloudflared says
`quick Tunnel has been created`, the contract question is live and gets answered,
whatever else the log holds. A tunnel is created before its edge connections are
dialled, so transport noise *after* the announcement says nothing about whether
the portal can parse it — and checking the negative patterns first let late noise
overrule a tunnel that demonstrably existed, turning a genuine
`QUICK_TUNNEL_URL_RE` regression into a skip. Proven by mutation: with the old
ordering, a release that moves the announcement format reports `unverified`; with
the fix, `broken`.

**Skip is not pass.** The gate's normal degraded outcome is `skip`, and pytest
exits 0 on it — measured under a real per-IP rate limit: `3 passed, 3 skipped`,
exit 0, where the three passes introspect the portal's own argv and say nothing
about the binary. An exit code therefore cannot express what this gate needs to
say. `portal-aio/tests/classify_contract_run.py` reads the junit report and
returns one of **verified** (every live assertion executed), **unverified**
(nothing failed, but something did not run), or **broken** (a live assertion
failed). Liveness comes from the `@pytest.mark.live` marker carried into the
report by an autouse fixture — never from a list of test names, which a rename
would silently downgrade.

**The result must reach the notification, in three states.** A `needs:` edge alone
is not a control: the Slack status rendered from `needs.build.result` only, so a
failing contract reported green while the staging tags were already pushed. Two
states were not enough either, and got both edges wrong — a rate-limited run
rendered ✅ having proven nothing, and an ordinary build failure (which *skips*
the contract job) rendered "the tunnel binary is UNVALIDATED" over a compile
error. The aggregate is severity-ordered `broken > unverified > verified`, with
`not-run` kept distinct so an upstream failure never claims a tunnel defect.

**The per-PR suite must not spend the tunnel quota.** The live tests create real
trycloudflare tunnels against a per-IP limit; `portal-aio-tests.yml` deselects
them with `-m "not live"`. Running them on every portal PR spends the quota on
`releases/latest` — not the binary that ships — and leaves the build-time run,
which tests what *does* ship, rate-limited and unable to prove anything.

**Known gaps, recorded rather than implied:**

- **Freshness.** `--no-autoupdate` removes the only thing that kept a long-lived
  instance's cloudflared current. Derivatives pin dated base tags, so the fleet's
  spread will widen with no floor and no alert; `base/50-custom-binaries.sh` only
  asserts the binary exists. Cloudflare does age out old builds. Nothing here
  detects that, and the first symptom would be tunnels failing on older images
  only.
- **No integrity check.** The fetch has no checksum or signature. A behavioural
  contract passes just as happily on a substituted binary. (`syncthing` and
  `miniforge` in the same Dockerfile are unpinned-latest too, so this is the house
  convention rather than a new exposure — but the contract does not close it.)
- **The fix does not reach running instances.** `portal-aio` also ships as a
  release tarball (ADR 0015) and `VERSION` is not bumped, so no running instance
  gets `--no-autoupdate`, and `v3.1.4` now names another distinct payload — the
  same caveat already recorded above for ADR 0026.
- **Cloudflare's availability is coupled to the build's headline.** The skip list
  is a closed enumeration of rate-limit and transport strings; anything else that
  fails to produce a tunnel BLOCKs by design. So an `api.trycloudflare.com` 5xx, a
  403, or an expired-certificate error would red a set of images that are fine.
  Accepted deliberately — the alternative is widening the inconclusive bucket,
  which is what let a real break through in the first place — but it is a third
  party's uptime touching the release signal, and if it fires in practice the
  answer is to route those causes to `unverified` (⚠️), not to widen the skip.
- **No skip floor.** Nothing fails the gate when it has been `unverified` for N
  consecutive builds. A gate that is *usually* inconclusive is one nobody reads,
  and the ⚠️ makes that visible without making it enforceable. Deferred, not
  solved: it needs run-history state the build workflow does not currently keep.
- **Promotion does not read this.** `promote-base-image.yml` is a separate
  human-gated dispatch with its own QA gate, and it has no view of the contract
  result. The control here is the build notification plus the human who reads it —
  stated plainly because the wiring could be mistaken for an automated block.

### Copyleft licence compliance — **(a) GATED (L094); (b) NOT ENFORCEABLE**

An image that ships GPL-/AGPL-licensed code must (a) convey the licence **text** in
the image (a LICENSE at a known path, vendored to `/licenses/` if the package does
not carry one), and (b) when the Dockerfile patches the copyleft upstream (a
`sed -i` / `patch` / `git apply` against a cloned or installed copyleft source),
carry a **modification notice** in `LICENSES.md` — GPL §5 / AGPL §4 + §5a.
Corresponding source is this public repo; AGPL §13 (network source offer to users)
stays the tenant-operator's obligation, not the image's.

Because "is this upstream copyleft?" is not reliably inferable, the check is
**declarative**: `LICENSES.md` declares the licence, and the rule verifies that for
each copyleft entry (a) the stated in-image licence path resolves and (b) a
`Modifications:` note exists whenever the Dockerfile patches that app's tree.
Applies to GPL-3.0 too (e.g. ComfyUI), not only AGPL. Reference implementation of
the obligations themselves: the `fix/agpl-license-compliance` change (unsloth-studio,
aio-studio, a1111, sd-forge, oobabooga).

**Obligation (a) is gated by L094.** A copyleft entry must name a
`**License file in image:**`, and a path the image provides through its own `ROOT`
overlay must exist. A declaration is a CLAIM: if the file is absent, the image conveys
copyleft code while pointing at a licence that is not there, which is worse than silence
because the obligation looks discharged. Paths inside an upstream clone
(`$WORKSPACE/...`, `/opt/workspace-internal/...`, `/opt/blender-*`) are deliberately out
of scope — they exist only after a build, and 11 of the repo's copyleft entries use them,
so checking them statically would be guessing, not gating.

**Obligation (b) is NOT statically checkable, and is recorded here rather than
half-enforced.** The rule would be "a `Modifications:` note exists whenever the Dockerfile
patches that app's tree", and the association cannot be made reliably: patches are applied
AFTER a `cd` into the app directory, so the app's name never appears on the `sed -i` line.
Measured while attempting it — a token-matching prototype scored `sd-forge` as patching
nothing, while its Dockerfile demonstrably comments out `launch_utils.verify_version()`.
That is a FALSE NEGATIVE on a compliance rule, the dangerous direction, and a rule in that
state would pass everything forever while looking like enforcement (the failure L092 was
written to avoid). Making it sound needs RUN-scoped `cd` tracking, i.e. parsing shell
control flow, which is a different order of complexity.

Until then (b) is a REVIEW obligation, not a gated one: when a change patches a copyleft
upstream, the `Modifications:` note is the author's job and the reviewer's check. Anyone
tempted to trust the linter here should read this paragraph first.

### `update-portal` works the same from either download source — **GATED (L104)**

`update-portal` installs the portal from the GitHub release (the first-boot path) or from
`PORTAL_DOWNLOAD_URL`. Until 2026-10-06 the temp download path, its cleanup and the argument
parse lived inside the GitHub branch only, so the override path wrote the archive to `/`,
ignored `-v`, and overwrote `/opt/portal-aio/VERSION` with an empty string. Found while
installing a pre-release portal on a live instance for verification.

- Setup, cleanup and the argument parse are at top level; only the release lookup is
  branch-specific.
- A requested `-v` names the installed version; otherwise the archive's own VERSION stands
  (release-portal.yml checks it equals the tag). The installer refuses to finish with an empty
  VERSION: `10-update-instance-portal.sh` treats a missing or empty VERSION as "portal not
  installed" and skips every later update.
- `PORTAL_INSTALL_ROOT` (default `/opt`) exists so `tools/imagegen/tests/test_update_portal.py`
  can run the real script against a local archive through the override.

### Portal container metrics and port list hold under every cgroup layout — **enforced by portal-aio tests**

Container metrics (`portal-aio/capabilities/container_metrics.py`) try cgroup v2, then v1, then
none. A memory limit is real unless it is <= 0, the v1 "unlimited" sentinel (>= 1e15), or
strictly greater than `/proc/meminfo` MemTotal; a limit equal to MemTotal is real (a sandboxed
kernel reports the limit as MemTotal). Limit and usage come from the same cgroup version; with
nothing readable the portal falls back to psutil. Tests: `test_container_metrics.py` (a v2 host, a
v1 sandbox with `pids.max` = `max` and MemTotal equal to the limit, no cgroup).

Disk figures (`disk_usage`, for the container disk and the `$WORKSPACE` volume) are never the
host's: when the mount holding the path is host-served (`9p`, gVisor with a host-served root),
`statfs` describes the host's filesystem, so the figure is `available: false` with a reason and
null numbers, and the portal shows "Not reported under this runtime". Tests:
`test_container_metrics.py` (9p root, overlay root, longest mount match, unreadable mounts).

Where the sandbox hides the allocation, the totals come from `/run/vast-allocation.json`, written
once per boot by `14-instance-allocation.sh` (`bin/instance-allocation`) under gVisor only; under
runc the stage does nothing. A local figure always wins: the RAM total is the recorded allocation
only when neither `memory.low` (v2) nor the soft limit (v1) is real, and the disk total only on a
host-served mount, with usage still null. The helper sends the container key in a header, makes
one 5 s request, writes only the derived numbers, and on failure keeps any earlier record.
Tests: `test_container_metrics.py` (allocation over a hard limit, a visible guarantee winning, unusable records ignored, allocated
disk total), `tools/imagegen/tests/test_instance_allocation.py` (derivation from a real record,
header and file contents, failure keeps the record, gVisor-only stage).

The capability manifest decides a TCP port is in use from `/proc/net/tcp` and `tcp6`; only when
the `tcp6` table is ABSENT (not empty) does it also connect-probe 127.0.0.1 and ::1 (150 ms, no
data), so hosts with full tables are never probed. A port is free only when both refuse; a probe
that times out leaves the TCP port marked free with `in_use_verified: false`, as does a UDP port
that looks free while `udp6` is absent. The manifest reports supervisord's control socket at
`supervisor.control_socket`; a symlink at `/var/run/supervisor.sock` means the `/dev/shm`
fallback is in use. Tests: `test_capabilities.py`.


**Two portals, one version label, until the portal release.** These portal changes ship baked into
the image while `portal-aio/VERSION` stays at the last release, so the published tarball with that
version is the older code. First boot replaces the image's portal whenever the latest release or
`PORTAL_VERSION` differs from the image's `VERSION`, and keeps it when they match. So an image built
from this code keeps it only while no newer portal release exists; setting `PORTAL_VERSION` to the
same label keeps it too, and any other value replaces it. Bumping
`VERSION` in the same change is not the fix: an image whose installed version is newer than the latest release would downgrade itself at first boot (ADR 0015).
The release follows the base rollout.
### Portal "not ready" interstitial is CDN-safe (200 for Cloudflare only) — **enforced by portal-aio tests (ADR 0017)**

When a proxied backing service has not started yet, Caddy's `handle_errors 502 503
504` serves the `502.html` loading page. It **must** be served as **200 only for
requests that arrive over a Cloudflare tunnel** (they carry `Cf-Ray`) and keep the
real **5xx for every other path** (direct access, Vast's proxy, uptime probes),
because a CDN tunnel replaces an origin **5xx body** with its own "Host is down"
page — so a raw 502 loader never reaches a tunnelled user, and the poll, hitting
the same tunnel, would loop on Cloudflare's page forever. Both paths carry an
`X-Portal-Placeholder` marker (plus `Cache-Control: no-store`); the proxy blocks
strip any upstream copy so only Caddy sets it. `502.html`'s poll **must** reload
only when the marker is **absent AND status < 500**, never on the 502 status code.
Because request matchers do not discriminate inside `handle_errors` on the shipped
Caddy build, the Cloudflare decision is made at site scope via a request var read
back as the `status` placeholder. Enforced by
`portal-aio/tests/test_caddy_config_manager.py` (contract predicate + generator↔poll
round-trip + a regex that pins the poll's reload condition) and a `caddy validate`
step in `.github/workflows/portal-aio-tests.yml` (the portal-aio analogue of the
imagegen linter — which only lints image definitions, not the portal Caddy
generator; hence not an `L0xx` code). **Scope:** direct-bind apps
(`external_port == internal_port`, e.g. launch-mode Jupyter) are not fronted by
Caddy and are not covered — cloudflared hits connection-refused there (error 1033),
a different failure with no origin 5xx to convert.

### No `-auto` tag moves without same-run, digest-matched QA evidence — **enforced by executed tests (ADR 0019)**

`cuda-X.Y.Z-auto` is what Vast's `@vastai-automatic-tag` backend resolves for live
customer templates, so it is the highest-blast-radius write in this repo. The
invariant:

> An auto tag may only move to a digest that PASSED live-GPU QA in this run, on
> that exact digest. Anything else HOLDS the tag at its current digest.

Not statically checkable — it is a property of ~420 lines of bash inside
`promote-base-image.yml`, and a linter cannot see a working gate versus a copy of
one. It has been disarmed three times, each time with the whole suite green:

| how it was disarmed | why the tests missed it |
|---|---|
| the hold check was written into `dry-run`, not `promote` | the test grepped the whole file and found the stray copy |
| the `continue` was deleted from the hold branch | the test asserted the `if` line exists, not that it skips |
| five assignments were deleted from the `dry-run` loop | nothing asserted anything about `dry-run` |

### Each auto tag has one config, and it is never Ubuntu 26.04 — **enforced by executed tests (ADR 0054)**

The auto tag is keyed by CUDA version alone, and 26.04 configs share CUDA versions
with 24.04 ones. A config sets `"auto_tag": false` to take no auto tag (and so no QA
cell). promote derives `auto_version` once, in `generate-configs`, and fails the run
if two configs claim the same tag. 24.04 stays the default because it is the newest
host OS. Held by `test_base_config_table.py` (one config per tag, `auto_tag` only
`false`, no 26.04 config auto-tagged, a single derivation) and
`test_promote_auto_tag_optout.py` (the real steps, run against a fake registry). The
manual tag move refuses an image whose Ubuntu label is not 22.04 or 24.04
(`test_move_auto_tag_behaviour.py`).

### A failing cell redraws before it blocks (ADR 0029)

`qa-gate.yml` is shared by base, comfyui and vllm (and imagegen-tests), none
of which carries retry logic of its own — so base-image is the reference for
how a QA cell behaves everywhere. (pytorch's gate is real but lives on an
unmerged branch; it is NOT on main, so a reader following this to
`promote-pytorch.yml` will not find a QA job there yet.)

A cell redraws on any non-zero exit except `config_error` (4) and `interrupted`
(130), because reproducibility rather than symptom is what separates a bad host from a bad image: measured on 2026-08-18,
six of seventy pytorch cells blocked and every one investigated passed on other
hardware, all of them with FAILED tests that the previous zero-failure rule could
not redraw. **Amended 2026-08-19:** on re-examination only THREE of those six were
host faults (across three machines). The other three were defects in our own test
suite — the supervisord readiness race now gated by L069, and the two budgets
above — and two of those three ran on the same machine, so they had been counted
as independent exhibits. The redraw stands; its evidence base is half what it
claimed.

Every failed attempt records the `machine_id` it ran on (`SUSPECT-HOST`, and a
job-summary table), because the instance is destroyed immediately afterwards and
the evidence is otherwise lost. The table separates the readings deliberately: a
cell that PASSED after a redraw exonerates the image; a cell that never passed
does not, and de-verifying those hosts would be wrong.

**A redraw pass is necessary but NOT sufficient to blame the host** (ADR 0029,
amended 2026-08-19). It has three causes, not two: a host fault, a flaky image
defect, and a defect in our own suite that a slower host merely exposed. A cell
whose failing test was later contradicted by a passing test of the same property
**in the same run** is self-contradicted — a harness defect, no host suspicion.
That happened twice on 2026-08-18: `20-portal` failed and
`67-service-functionality` passed on the same endpoints, on the same instance,
53 seconds later. The unamended rule would have nominated a healthy machine
twice. De-verification acts on someone else's hardware, so a suspect-list entry is
a **candidate for investigation, never an instruction** — nothing yet computes
self-contradiction, and until it does the two known harness pairs are checked by
hand.

Accepted cost, stated: a FLAKY image defect can now pass by luck, where the old
rule would have blocked it. A deterministic one still fails every draw and blocks.
The suspect record is what makes the trade defensible — an image failing across
many DIFFERENT machines shows as a pattern rather than a green tick.


There is **no bypass**: the `SKIP_QA` dispatch input added on 2026-08-05 was
removed on 2026-08-07 (ADR 0019 cond 3, amended). Its untested-ness stuck to the
run rather than the digest, so re-dispatching the same staging date afterwards
rendered as a clean gated promotion. Holding is affordable because a held auto tag
does not block shipping — the dated prod tags promote regardless of the decision,
so only the customer-facing pointer waits for evidence. Moving a pointer without
CI evidence is the separately-approved `Move Base Auto Tag` workflow.

So it is enforced by **executing the workflow's shell**:
`tools/template_manager/tests/wfexec.py` extracts a step's `run:` script, runs it
under bash with a stub `crane` over a fake registry, and the tests assert the
resulting digest of each auto tag. `test_promote_behaviour.py`,
`test_preflight_behaviour.py` and `test_rollback_behaviour.py` each carry the
mutation that the string-matching tests survive.

A third rule follows from a defect found reviewing this: **every artifact a
promotion copies is read from the registry exactly once, at plan time, and copied
by digest.** Staging tags are mutable — a same-day rebuild rewrites them — so a
tag ref read at write time can be different bits from the ones that were resolved,
tested and approved. Previously only the default-python image was pinned; the other
four pythons and the mini variants were copied by tag, justified by "the drift
check already aborted if the dated source moved". That was false: the drift check
only re-resolves the *default-python* tag, using it as a proxy for "the whole
config was rebuilt". The proxy holds for an all-or-nothing rebuild and breaks for a
FILTERed or partially re-run one. A missing pin now fails the step rather than
falling back to the tag.

Two further rules, both themselves tested:

- **A dispatch input must reach a script via `env:`, never `${{ }}`.** Inputs are
  free text; `${{ }}` splices them in before the shell parses the line, so a value
  containing `$(...)` executes — and in `promote` that is inside the job holding
  production credentials. `wfexec.step_script` refuses any non-secret expression
  left in a `run:` block, so this cannot regress silently.
- **The required-test list must be identical in all four places** it appears
  (the QA template, the `qa` job input, `qa-summary`'s `REQUIRE_TESTS`, and the
  linter). `qa-summary`'s copy is the actual flip/hold arbiter; emptying it makes
  a self-skipped GPU suite classify as a pass.

### A workflow `if:` block scalar carries no `#` comment — **GATED (L095)**

In a folded (`>-`) or literal (`|`) block scalar, `#` does **not** start a comment. YAML
folds the line into the string, so prose written under an `if:` key lands *inside* the
GitHub expression and the workflow stops parsing.

Measured 2026-09-02 to 2026-09-09. `abba35d` (PR #274) added a nine-line rationale under
`if: >-` in the `merge-manifests` job of all four engine builds. **Every engine image
build was dead for a week** — no scheduled rebuilds, security rebuilds included, and no
`workflow_dispatch` possible.

The failure mode is why it lasted that long. Parsing happens before any job is created,
so the run reports `conclusion: failure` with `jobs: []`: there is no failing step, and
no step log naming a cause. A dispatch is refused by the API with
`HTTP 422 ... Unexpected symbol: '#'`, which is the only place the real reason appears.
It is silent as well as opaque — `notify-slack` is itself a job in the run, so it never
executed and no alert fired. The pipeline did not break loudly; it stopped.

L095 parses each workflow and reads the RESOLVED `if:` value rather than matching
indentation, so every block-scalar form is covered at once. A `#` inside a quoted string
is legal in an expression (`contains(msg, '#skip')`) and is not reported: quoted spans
are blanked first.

The fix is always the same — move the prose ABOVE the `if:` key, where it is a real
comment. Note that the same `#` under a `run:` key IS a shell comment and is fine; this
rule is scoped to `if:` for that reason.
### A suite does not fail on its own probe's artifact — **GATED (L093)**

A `*.d` suite that greps its engine log for `ERROR`/`CRITICAL` must exclude the sentinel
its own sibling test deliberately provokes — **on the engines that actually refuse**.

Every engine suite ships a `contract_check.py` defining
`NO_SUCH_MODEL = "__vast_contract_no_such_model__"` and posts it to
`/v1/chat/completions` on purpose: `check_unknown_model` asserts a nonexistent model is
REFUSED rather than quietly substituted (ADR 0031). On an engine that refuses, the
refusal it logs is the assertion **succeeding**. The `10-<engine>-serving.sh` in the
same directory then scans that log and `fail_later`s on it.

It is not a first-pass problem, which is why it survived. Discovery order runs `10-`
before `12-`, so on a cold boot the sentinel is not in the log yet. It bites on the
**second** run — `runner.sh --manual` over SSH, which is what the qa-fix loop does on a
held instance — where run *N*'s probe fails run *N+1*, and the failure names a model
nobody asked for. Reported 2026-09-02 from a live vLLM instance; no log excerpt was
captured, so the symptom is on the record and the emitting line is not.

**Scope is the half that was got wrong first.** The rule initially demanded the
exclusion from all four engine suites — contradicting the measured table above, which
records SGLang and llama.cpp answering this probe **200** and serving whatever they
loaded. They never refuse, never log, and have nothing to excuse; an ERROR-severity
rule demanding a no-op paste is the habit that makes a log scan worthless. Both declare
`error-unknown-model` in `ENGINE["deviations"]`, and L093 reads that same declaration.
Because deviations are self-expiring, the day an engine starts refusing its entry
becomes a violation, the entry goes, and **the rule arms itself**.

In scope: `vllm`, `vllm-omni` (the latter by declaration — its `deviations` is `{}`,
inherited from the copy it was made from, and unmeasured). Out: `sglang`, `llama-cpp`.

Boundary — only the call whose label matches the suite stem (`vllm.d` →
`check_log_errors "vllm"`); a sidecar scan (`check_log_errors "ray"`) sees a process
the probe never reaches. And only a REAL exclusion counts: `check_log_errors` reads
`$3` and nothing else, so the sentinel must be an alternative of that one quoted
argument — a fourth argument, a splice without the `|`, or the string elsewhere on the
line is decorative and is reported. A suite in scope with no label-matching call is
itself a finding.

The exclusion must be the sentinel string, not a broad pattern — a loose
`.*model.*not found` would hide the real substitution defect ADR 0031 exists to catch.
Excusing upstream log *noise* is a separate judgement outside L093.

**Not closed by this rule:** llama.cpp's malformed-body probe is the same shape —
`check_malformed_body` runs every time — but a malformed body carries no sentinel to
exclude, so it is left open pending a log excerpt from a live instance rather than
fixed blind. See ADR 0039. llama.cpp now answers it with a 4xx rather than a 500 (see
the table above), which may mean it no longer logs an error, but that is unverified.

### A `curl` that writes a file fails on an HTTP error — **GATED (L092)**

Without `-f`/`--fail`, curl writes the ERROR BODY to the target and exits 0. The build then
carries on with a 404 or 504 page as its artifact, and fails later somewhere unrelated.

Measured 2026-09-07: GitHub's release CDN returned 504s during a base build, and
`curl -L -o /tmp/miniforge3.sh` saved the HTML. `bash` ran it. Seven of 25 configs died with

```
miniforge3.sh: line 1: `<html><body><h1>504 Gateway Timeout
miniforge3.sh: line 4: Hello: command not found
```

which names neither the download nor the URL. 17 configs passed, so it also read as a flaky
build rather than a missing guard.

**`wget` is not in scope and is not the same defect:** it exits 8 on a server error and does
not leave the body as the artifact, so a `set -e` build already stops there. What wget lacked
was retries, which is a robustness fix rather than a correctness one.

Two details the rule earns the hard way. `-f` counts inside a cluster (`-LsSf`, this repo's
house style), and the check runs after blanking quoted strings and bare URLs — a `-f` inside
`conda-forge` in the URL is not the flag, and matching it there produced a wrong first answer
when this was investigated by hand. The scan also joins backslash continuations first: a
hardened curl wraps across lines, and a scan that stopped at the newline saw no `-o`, skipped
the command as "not writing a file", and exempted the very line it existed for.

**`--fail` only judges the STATUS.** A 200 carrying the wrong body still becomes the artifact,
so the base additionally asserts the payload is a script (`head -1 | grep -q '^#!'`) before
executing it — the artifact, not the transfer. That assertion is BRACED so its `||` binds to
the check alone; left bare, `curl && check || FATAL` reports "not a script" for a download
that never happened.

### AI Toolkit's public UI listener is pinned to loopback at BUILD time — **GATED (L091)**

An image that installs AI Toolkit must pin its UI's public listener to `127.0.0.1` during
the build, and must FAIL the build when the patch does not apply.

Upstream binds every interface. On the current tree `ui/cron/fileServer.ts` ends in
`server.listen(publicPort)` with no host argument; the older shape launches
`next start --port 8675`. Both are 0.0.0.0. Tellingly, that same file already pins its
INTERNAL Next.js upstream with `--hostname 127.0.0.1` — only the public half is exposed.
Everything here sits behind Caddy, so a service binding a public interface inside the
container is reachable however the platform maps ports.

**The runtime control cannot see this.** `base/28-inadvertent-exposure` scans listeners, and
every app in these images ships `autostart=false`, so during a QA gate nothing is listening
and the scan inspects an empty set. The build is the only place it can be caught — the same
reason ADR 0036 and ADR 0037 put their guards there.

**Detect the launch shape; never assume it.** BOTH images resolve the upstream ref in CI —
each workflow resolves HEAD and passes `<APP>_REF` — so neither is anchored to a known shape
and either can meet either one on any given day. The `ARG <APP>_REF=` default in each
Dockerfile is a local-build fallback CI never uses; it is stale enough to name a DIFFERENT
launch shape, which is what makes reading the shape from the tree the only reliable move. An unrecognised third shape must be FATAL: a sed that
silently matches nothing would ship the public bind, which is exactly the failure the guard
exists to prevent. The pin is applied BEFORE `npm run build`, because `tsc` compiles
`cron/*.ts` into the `dist/cron/` files the launcher actually runs — a pin applied afterwards
would edit sources nothing loads (the ordering trap of L089).

L091 requires the pin be attached to AI Toolkit's own launch, not merely present in the file:
aio-studio builds nine apps and already pins loopback for ComfyUI and voicebox, either of
which satisfied a whole-file check while AI Toolkit stayed wide open.

### Forge's OpenCV is headless, fixed in the requirements FILE — **GATED (L090)**

An image that installs Forge must rewrite the opencv pin to the headless build *in the
requirements file*, and must prove on the artifact that the installed `cv2` carries no Qt.

The GUI wheel bundles Qt: `opencv-python==5.0.0.93` ships 29 Qt/xcb entries including a
`cv2/qt/` plugin tree; the headless wheel of the same version ships none (measured against
both wheels). With no X server, loading it aborts the process — `Could not load the Qt
platform plugin "xcb"`, then `Aborted`. **Forge survives**: the abort takes whichever
subprocess touched cv2, so the log continues and supervisord still reports RUNNING. Nothing
in QA sees it, which is why this is a build-time obligation.

**Swapping the installed package is not the fix and reintroduces the bug at every boot.**
`launch_utils.requirements_met()` resolves each pinned name through
`importlib.metadata.version()`; an uninstalled `opencv-python` raises, the check returns
False, and Forge reinstalls the whole requirements file — GUI opencv included — on every
container start. Editing the pin means the GUI wheel is never fetched and the boot check
stays satisfied. The variants disagree about whether they declare opencv at all (classic
pins 4.8.1.78, neo 5.0.0.93, lllyasviel and reForge take it transitively), so the sweep for
a transitively-installed build is also required.

An `==` pin is RELAXED to `>=VERSION,<MAJOR.9999` rather than renamed in place. `classic`
pins `opencv-python==4.8.1.78` while its own `albumentations==1.4.3` requires
`opencv-python-headless>=4.9.0`; under the original names those coexist as two distributions
(the mechanism by which a GUI wheel is present at all), and merging the names surfaces the
contradiction as a hard `ResolutionImpossible`. Keep the floor, drop the false precision.

L090 demands a headless pin that is OPERATIVE (`-headless` followed by a version operator),
never a mention: its own first draft was satisfied by its FATAL string and would have passed
an image shipping the GUI wheel (ADR 0037).

### A vendored script is proven by RUNNING it, not by `test -f` — **GATED (L089)**

An image that fetches a Python entrypoint into itself must EXECUTE that script during the
build. Presence is not importability: a script can land byte-perfect and still be unusable
because a module it imports at module scope was never fetched with it.

Measured 2026-09-04. `unsloth-studio` vendored `convert_hf_to_gguf.py` from the pinned
llama.cpp source tag, guarded by `test -f` and a separate `import gguf` probe. Both passed.
Upstream had refactored that script into a thin CLI wrapper over a sibling `conversion/`
package of 89 modules, which the build never fetched. The image built green, passed its QA
gate, was promoted, and GGUF export failed on a rented GPU with `ModuleNotFoundError: No
module named 'conversion'` — the first moment anything executed the file.

The probe is the part worth keeping in mind. It asserted the sibling the author had in
mind rather than the closure the script actually reaches for, so it could only confirm an
existing belief. **The file is the authority on what it imports.** Running it (`--help` is
enough — argparse returns 0 only after every module-scope import resolves) settles the
question in seconds, and must use the interpreter the CONSUMER will use: asserting with the
system `python3` when the app runs `/venv/main/bin/python` proves the wrong environment.
It must also run at a point where that environment is COMPLETE: the same converter reaches
`transformers` through `conversion/`, which arrives with the app's own install, so a probe
placed in an earlier stage reds a healthy build instead of proving anything.

This is L088 one layer up — a test that reaches for a sibling helper must ship it; a
script that imports a sibling package must have it fetched alongside — and the same blind
spot as the `find -type f` mirror bug in ADR 0036, where presence was asserted and
behaviour was what mattered. Not gated by QA and cannot be: the export path runs after
every cell has closed, so the build-time assertion is the only control (ADR 0036 amendment).

### Multi-entry env vars split on `,` or `;`, in one place (ADR 0053, L107)

Vast drops any template variable whose value contains `;` (verified 2026-10-07: stored on
the instance, absent from PID 1's environment). The provisioner split every
`PROVISIONING_*` list, `env_merge` variable and `PROVISIONING_COMFYUI_WORKFLOWS` on `;`
alone, and so did sd-forge's bash parser, so any list of two or more entries set in a
template never arrived.

- Every multi-entry env var is split by `provisioner/envlist.py` `split_entries`. A value
  containing `;` splits on `;` only, exactly as before (live templates export `;` lists
  from onstart, past the platform filter); otherwise on `,`, except a comma inside `[...]`
  (pip extras) or followed by a version operator (pip ranges). A test pins every `;` value
  to the old split. sd-forge's scripts split a `;` value with their original `read` and
  call the same file only for a value without `;`, falling back to a plain `,` split on
  images built before it.
- A manifest `list[str]` field that arrives as one string (`packages: "${PIP_PACKAGES}"`)
  is split by the same rule; it used to reach pip one character at a time.
- A command field written as one string (`post_commands`, `pre_commands`) stays one command.
- Callers outside the base survive an older pinned base: the ComfyUI extension falls back to
  `;` if `provisioner.envlist` is missing (a failed import aborts every ComfyUI instance's
  provisioning), and sd-forge splits on `,` and `;` if the splitter is missing or fails.
- **Gated by L107:** no `;` split (`.split`, `.rsplit`, `split(sep=...)`, `re.split`) in the
  provisioner or an extension outside an extension's `def split_entries` fallback within
  `except ImportError:`, and no
  `IFS=';'` in any provisioning script outside `split_env_entries`. Exempt by name:
  `downloaders/wget.py` (an HTTP header). Held by `test_envlist.py`, `test_manifest.py`,
  the ComfyUI extension's tests and `test_sdforge_env_lists.py`.

### A job fed an optional generated matrix skips when it is empty — **gated by L108**

GitHub cannot create a job from an empty matrix (`{"include":[]}`): it fails the whole run
and does not list the job. The base workflows fed their mini lists straight into
`build-mini` / `extend-mini` and `merge-mini-manifests`, so any `FILTER` that matched no
mini config (`cuda-12.9-24`, `stock`) reported failure on builds whose every image pushed.
`generate-matrix` now sets `has-mini`, and the mini jobs skip on `false`, as the pytorch
workflows already did with `has-mini` / `has-multi`. L108 requires a job whose matrix is
`fromJson(needs.<job>.outputs.<name>)` with `mini` or `multi` in the name to read
`needs.<job>.outputs` in its `if:`. The main build and merge lists are out of scope: an
empty one means `FILTER` matched nothing, and failing the run is right.

### An upstream tag is built only on the architectures upstream published — **gated by L129**

The vLLM and SGLang workflows crossed every upstream variant tag with a fixed
`[amd64, arm64]` list. Upstream publishes some tags for one architecture only (measured
2026-11-23 on `lmsysorg/sglang`: `dev-ernie-55-flash` is amd64 only,
`dev-inkling-2-small-cu134` and `qwen38-fn-rubin` are arm64 only). The build for the missing
architecture failed, and because promotion requires every build job to succeed, the run
published nothing, including a sibling variant that had built on both. Preflight now reads
the published architectures from the image config, as it reads the CUDA version (ADR 0035,
amendment 2026-11-23): the build matrix and the manifest merge cover exactly those. A tag
with no amd64 image is skipped with a warning, because live QA runs on amd64 only and the
image could only be published untested. L129 requires the three parts (the matrix entry
records `arches`, the cross-product filters on it, the merge is passed it) of any workflow
with a `check-dockerhub-release` step and an `ARCHES_JSON` naming `linux/arm64`.
`build-vllm-omni.yml` names amd64 alone and is out of scope.

### Every CI job refreshes the runner's CA store first — **GATED (L109)**

A GitHub-hosted runner image is built days before it serves jobs, so an Ubuntu CA distrust
reaches our runners late. In October 2026 runner image `20261018` was still serving jobs a
day after Ubuntu distrusted `emSign ECC Root CA - G3`. Checkout, registry logins, pulls,
pushes and Vast API calls all went through that stale store. The first step of every job
with steps is `Refresh runner CA trust store`: it upgrades `ca-certificates` (allowed to
fail, so a mirror outage does not stop CI), prints the version, then fails if a distrusted
root is still linked in `/etc/ssl/certs`. It must come before checkout, which is why it is
inline text and not a local composite action. L109 requires it first in every job and
requires each copy to equal `linter.CA_REFRESH_STEP_RUN`; the generator's workflow template
carries it too (ADR 0056).

### The roots the image distrusts, and the Node trust floor, have one source — **GATED (L110)**

`ROOT/opt/instance-tools/lib/distrusted-roots.txt` lists the roots no CA store may trust (name
and SHA-256); `lib/node-trust-floor.txt` lists the first Node release on each line whose trust
excludes them. `lib/assert-distrust.sh` reads the list and fails unless the OS store has dropped
every root, by file and by bundle content. The base Dockerfile runs it right after its
`apt-get upgrade`, and `convert-non-vast-image.sh` right after its apt install. The base Node
check reads the floor file. The CI runner step (L109)
runs before checkout and cannot read the list, so it carries a copy, and L110 requires that copy
to name exactly the listed roots. In 2026-10 the three copies had already drifted (ADR 0058).
The pip trust floor (version, wheel URL, SHA-256) lives only in `lib/pip-trust-floor.env`; it is a
FLOOR, raised only when a new distrust needs a newer pip, and `lib/refresh-ca-data.sh` and the
test source it rather than define their own.

### Only our own services follow the OS store through trust-env.sh — **GATED (L111)**

`lib/trust-env.sh` sets `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE` and `UV_SYSTEM_CERTS` as
defaults. It is sourced, guarded, by the portal, tunnel manager, provisioner, `update-portal` and
every external model-ui launcher, and never by `supervisor-scripts/utils/environment.sh`, which
user apps source too. The provisioner's children (the user's provisioning script and manifest
installs) inherit the defaults; a value the user set wins (ADR 0058).

### No in-image test hunts for stale CA data — not gated (L112 retired)

The build applies the fixes (the OS store's distrust, the pip and Node floors, the refresh of
bundled CA data) and fails when one cannot be applied. Nothing in the image then searches it for
copies the build missed. Until 2026-11 `tests/base/29-ca-trust.sh` did, as a required test in the
promotion gates, with a dated list of exemptions. The first date passed and blocked every
serverless QA cell for ten days; keeping the test honest needed per-image exemptions, rules and
repairs for one class of issue. It was withdrawn, and rule L112 with it. Finding what an image
still carries is the job of a vulnerability scan over the published images, not of the image's
own test suite (ADR 0058, amendment 2026-11-20).

### An image's default base reference is a dated tag — **GATED (L113)**

`ARG <NAME>=vastai/base-image:<tag>` in an external or derivative Dockerfile names a dated tag.
The base promote writes dated tags and moves `-auto` ones and never touches an undated tag such
as `stock-ubuntu24.04-py312`, so a default pointing at one builds from whatever that tag last held.
In 2026-10 all five externals defaulted to that tag and no workflow overrode it; its last write
was in January, so every external shipped January's Caddy and base tooling (ADR 0058).

### Every xcaddy `--with` names a version — **GATED (L120)**

Each `--with` in an `xcaddy build` carries `@<version>`, including the one that swaps the Caddy
module for the patched local clone (`--with github.com/caddyserver/caddy/v2@${CADDY_VERSION}=/src/caddy`).
xcaddy turns a `--with` with no version into `go get <module>`, which Go reads as the latest
release. For the Caddy module that sits beside xcaddy's own `go get caddy/v2@<pinned>`, and the
two agree only while the pin is the latest release: when Caddy v2.11.8 and v2.11.9 were published,
every base build failed with `caddy/v2@v2.11.7 conflicts with caddy/v2@upgrade (v2.11.9)`. For any
other module the version would float silently. ADR 0057 pins every Caddy build input.

### refresh-ca-data.sh ends every install on the new base — **GATED (L114)**

An image built on a base that ships `lib/refresh-ca-data.sh` runs it after its last install step
and before `env-hash`. The base refreshes its own CA data, but each later install can bring a
stale ensurepip wheel, pip or grpcio bundle back. In 2026-10 the pytorch multi images created
supplementary venvs after the base's refresh, each bundling pip 25.0.1, which blocked the
pytorch promotion. L114 covers `linter.REFRESH_CA_DATA_DOCKERFILES` (pytorch,
llama-cpp, linux-desktop) and widens as each derivative moves to such a base (ADR 0058).

### An overlay copy of a CA-trust file matches the base's — **GATED (L115)**

A derivative or external image takes `lib/refresh-ca-data.sh` and `lib/pip-trust-floor.env`
from its dated base. When its base predates a CA-trust fix, the image
may overlay the current copies under its own `ROOT/opt/instance-tools/` as a one-off until the base
is rebuilt; its `COPY ./ROOT /` then shadows the base. L115 requires every such copy to be
byte-identical to the base's, so a later base change cannot be silently overridden by a stale copy. The copies are removed once the image is pinned
to a base that ships the same files (ADR 0058).

## 7. Application runtime conventions (how apps are launched & fed models)

These govern how an application's supervisor script launches the app and how a model
reaches it. Verified across the LLM-serving fleet (vllm, sglang, ollama, llama-cpp,
oobabooga). The `new-image` skill + generator encode them.

- **`<APP>_ARGS` — runtime args from the template, not baked into code.** The primary
  app-server launch reads `${<NAME_UPPER>_ARGS:-<sensible defaults incl. the explicit
  loopback bind>}`, so a template or user tunes runtime flags without editing the image
  (`VLLM_ARGS`, `SGLANG_ARGS`, `LLAMA_ARGS`, `OOBABOOGA_ARGS`, …). The default **must**
  carry `--host 127.0.0.1 --port <port>` (Caddy is the sole public edge; never `0.0.0.0`).
  **Not statically gated** — it is *not* universal by design: config-file apps (invokeai,
  fluxgym, … pin via a config file, not ARGS) and infra/helper services (desktop stack,
  `model-ui`, `api-wrapper`, `ray`) legitimately have no `<APP>_ARGS`, and there is no
  reliable static way to distinguish "primary launch that should have ARGS" from those. It
  is enforced by the skill + scaffold, not the linter.

- **`<APP>_MODEL` + provision the model at runtime (never bake — see §6 / L053).** A
  model-serving app names a default model via an `<APP>_MODEL` env set in
  `templates/default/template.yml` (`VLLM_MODEL: Qwen/Qwen3-8B-FP8`, `SGLANG_MODEL`,
  `OLLAMA_MODEL`, `LLAMA_MODEL`). The supervisor waits for provisioning
  (`while [ -f /.provisioning ]; do …`), then the app downloads that model to
  `$WORKSPACE/<name>/models` (or its own `--download-dir`) at runtime and serves it,
  **refusing/skipping if the model env is unset** (`vllm.sh`: *"Refusing to start —
  VLLM_MODEL not set"*). Heavier/multi-step setup lives in a `provisioning_scripts/<name>.sh`
  (run via `PROVISIONING_SCRIPT`). So "launch the template" yields a working model, and no
  weights ship in the image.
- **VRAM floor sized to the model — `gpu_ram` / `gpu_total_ram` (validity GATED, L054).** A
  template's `extra_filters` should carry a VRAM floor sized to the model the image actually
  runs, so box selection rents a GPU that can hold it — `gpu_ram: {gte: <MB>}` (must fit a
  single GPU) or `gpu_total_ram: {gte: <MB>}` (summed across GPUs). **Boundary:** a *single*
  fixed/provisioned-model image SHOULD set it; a **multi-model host** (the user picks the model
  via `<APP>_MODEL`) leaves it **unset** on the launch template, and the live-GPU gate supplies
  a floor at rent time (`imagegen qa --min-vram <GB>` → injected `gpu_total_ram`, ADR 0010) so
  the *test* model fits without over-constraining the launch template. Presence + the value are
  judgment (the linter can't know a model's footprint); **L054 gates only FORMAT** — a VRAM
  filter, if set, must use a valid key with a numeric floor (a misspelled key or a key-only
  floor lints falsely clean but selects nothing).
- **External images set `TCLLIBPATH` (GATED, L055).** An external image `FROM`s the upstream's
  prebuilt image, so it does NOT inherit the base image's ENV. It must set
  `ENV TCLLIBPATH=/usr/lib/tcltk/default` itself, or the base pty helper's `unbuffer` (Tcl/Expect)
  fails early in boot and the launch cascade dies — the LLaMA-Factory scaffold shipped without it
  and died on a live box (no supervisord, `can't find package Expect`). The `/opt/sys-venv/shim`
  PATH entry most externals also carry is **NOT gated**: `vast_boot.d/10-prep-env.sh` adds it at
  runtime, so `vllm-omni` omits it from the Dockerfile and works fine. Root cause was a generator
  bug (`_DF_EXTERNAL` set neither); fixed + gated.
- **External images set `PIP_BREAK_SYSTEM_PACKAGES=1` (GATED, L116).** Base ENV an external does
  not inherit, like `TCLLIBPATH`. Without it pip refuses installs into an externally managed system
  Python and `base/55-environment` fails. Open WebUI predates the generator, shipped without it,
  and nothing caught it because its build had no live QA.

- **A source-built Unsloth Studio llama.cpp asserts its CUDA backend (GATED, L056).** Unsloth
  Studio's `setup.sh` gates `-DGGML_CUDA=ON` on a **runtime GPU probe** (`nvidia-smi -L`, then
  `/proc/driver/nvidia/gpus`) that is absent inside `docker build`, so it silently builds a
  CPU-only llama.cpp (only `libggml-cpu-*.so`, no `libggml-cuda.so`) and every runtime inference
  offloads to CPU. Any image running `unsloth studio setup` must force the CUDA build (a build-only
  stub `nvidia-smi` + `nvcc` on PATH + `UNSLOTH_LLAMA_CUDA_ARCHS`) **and** carry a post-build
  `test -f …/libggml-cuda.so` assertion so the CPU-only regression fails the build instead of
  shipping. **L056** gates the assertion. Both `unsloth-studio` and `aio-studio` are fixed (ADR 0016).

- **A llama.cpp image proves its CUDA backend is IN USE, not merely present (GATED, L076).**
  llama.cpp is built `ggml_backend_dl: ON`, so the CUDA backend is a dlopen'd plugin. When that
  dlopen fails, `llama-server` does not crash and does not exit non-zero — it falls back to the CPU
  backend and serves correct answers, slowly, indefinitely. Nothing else in the suite can see it:
  `10-llama-serving` asserts the service, `/health`, a non-empty `/v1/models` and a non-zero token
  count; `12-llama-contract` asserts token arithmetic, a grammar, a named tool, a status class and
  a bind address; the serverless cell asserts a benchmark score was written. **A 0.5B q8_0 GGUF on
  CPU satisfies every one of those in seconds, so before `llama.d/11-llama-offload` existed a fully
  CPU-only image passed the entire gate on every cell** — the gate certified a GPU image that was
  not using the GPU. The dlopen fails for causes no other check sees: a libcublas minor the bundle
  was not built against, a driver too old for the bundle's CUDA major, or a host compute capability
  with neither a cubin nor JITable PTX in the binary. L056 does **not** reach this: it triggers on
  `unsloth studio setup`, so any image installing a PREBUILT bundle is exempt from it by
  construction. **L076** gates both halves — the assertion must exist with a real failure path, and
  a gating template must name it in `INSTANCE_TEST_REQUIRE_PASS`, because an offload test that is
  not required can `test_skip` and the gate stays green. `test -f …libggml-cuda.so` does not
  satisfy it: the file is present in exactly the failure being caught.
  **Two instruments, and the choice between them was made the wrong way round first.**
  Gating: (a) `llama-server --list-devices` enumerates a GPU — portable, depends only on the
  binary and the driver, and catches the dominant failures; note it exits 0 printing `(none)`
  when it finds nothing, so the enumerated device is the check, not the exit code. The match is
  LINE-ANCHORED and case-sensitive, because stderr is folded in and ggml's loader prints the
  `.so` path on failure: an unanchored `grep -i '(CUDA|...)[0-9]'` finds `cuda12` inside
  `/opt/llama.cpp/x64-cuda12-portable/libggml-cuda.so` and reports a GPU on the exact failure it
  is looking for (ADR 0033 names the bundles). An output matching NEITHER a device line nor an
  explicit empty listing is a WARN, not a verdict — hard-failing on an unrecognised format would
  repeat the log mistake below. (b) The DRIVER's own view, `nvidia-smi --query-compute-apps`,
  attributes VRAM to the llama-server pid **above a floor derived from the model on disk**, not
  merely above zero: a bare CUDA context plus cuBLAS workspace is a few hundred MiB, so `> 0`
  passes a server whose weights never left system RAM — the `-ngl 0` / partial-offload family,
  which is the larger one. An EMPTY compute-app list is disambiguated by device-total
  `memory.used`, which is namespace-proof: empty beside a loaded device is the documented NVML
  PID-namespace effect and WARNs; empty beside an idle device is the CPU fallback and fails. A
  non-numeric figure (`[N/A]` on MIG/vGPU) is the driver declining to answer, not zero. NOT gating: the server's LOG. The first version inverted this — it gated on
  `ggml_cuda_init` / `load_tensors: offloaded N/N layers to GPU`, the wording llama.cpp printed
  for years, and demoted compute-app attribution on a general concern about PID-namespace
  isolation. Both halves were wrong, measured on run 32835411583: llama.cpp v0.2.0 rewrote its
  logging and prints NO device or offload line at verbosity 3, so the gating check failed on a
  box where `--query-compute-apps` reported the model resident in 836 MiB from inside the
  instance. A gating assertion whose evidence upstream is free to stop printing is a false-red
  generator. Where PID-namespace skew genuinely lands — VRAM held but not attributable to our
  pid — is a WARN, not a failure, because arm (a) has already proved the backend loads (ADR 0016).

- **The engine listens where the OpenAI-core worker proxies, and the pin cannot be erased
  (GATED, L078).** pyworker's `workers/openai/core.py` proxies to `MODEL_SERVER_URL =
  "http://127.0.0.1"` and `MODEL_SERVER_PORT = 18000`. Those two are module CONSTANTS — the only
  values in that file that are not `os.environ` reads, while `MODEL_LOG`,
  `MODEL_HEALTH_ENDPOINT`, `MODEL_LOAD_LOG_MSG` and the model name (across four spellings) all
  are. So `127.0.0.1:18000` is an obligation on the image and its template; no variable can move
  the worker to meet an engine that listened elsewhere. Every worker hardcodes its own address —
  `comfyui-json`, `ace` and `wan` at 18288, `tgi` at `0.0.0.0:5001` — so the rule is scoped by
  BACKEND, not applied to the shape. **Two arms, because the three engines got it wrong from
  opposite sides.** (a) `llama.sh` shipped `${LLAMA_ARGS:---port 18000}`, and a `:-` default
  applies only while the variable is entirely UNSET: a template setting `LLAMA_ARGS` for any
  unrelated reason (`-ngl 99`, `--ctx-size 8192`) erased the port, and llama-server fell back to
  its own default of 8080 (llama.cpp `common.h`: `int32_t port = 8080`), breaking the portal's
  API entry and the serverless worker at once. It was **known**: `llama.d/10-llama-serving.sh`
  carried a comment quoting the defective line, and three more docs told operators to work around
  it — a defect documented into permanence, which is what an invariant plus a rule is for. The
  QA gate could not see it because the QA template passes the port itself. (b) `vllm.sh` and
  `sglang.sh` interpolate `${VLLM_ARGS:-}` / `${SGLANG_ARGS:-}` BARE, with no image-side default
  at all, so for those two the address exists only in the template — and vLLM's own default is
  `0.0.0.0:8000`, a PUBLIC bind, so an unpinned template fails the loopback-behind-Caddy rule as
  well as the worker. L078 therefore requires both: no listen-address pin inside a `${VAR:-…}`
  default in the image's supervisor scripts, and `--host 127.0.0.1` plus `--port 18000` pinned in
  **this engine's own args variable** (`LLAMA_ARGS`/`VLLM_ARGS`/`SGLANG_ARGS`) in the gating QA
  template — the template a production template is copied from. It must be that variable and not
  merely "some key ending in `_ARGS`": a first draft joined every such key and searched the
  concatenation, which a decoy `DUMMY_ARGS`, or the two flags split across two unrelated
  variables, satisfied while the engine's own args stayed empty — L076's satisfied-by-cosmetics
  trap reintroduced inside the rule written to avoid it. Both spellings count (`--host=…` as well
  as `--host …`), because argparse accepts both and rejecting one would be a false red.
  **Scope honestly:** it reaches this repo's templates only; it checks that the pin is PRESENT,
  not that the engine honoured it (`llama.d/10` and the serverless cell do that live); and arm (a)
  never requires an image-side pin to EXIST — it cannot, because `vllm.sh` and `sglang.sh`
  legitimately have none. Arm (b) is what guarantees a pin exists at all; arm (a) guarantees an
  image that HAS one cannot lose it. The fix shape is to add each flag only when the variable does
  not already carry it, so a template that deliberately pins its own address still wins — and to
  log only what the script ADDED, never the operator's args, which may carry `--api-key` and are
  tee'd to a log the portal serves and the gate collects.

- **Serverless mode is DECLARED by the platform; the image never infers it.**
  `SERVERLESS=true` switches the whole runtime: `boot_default.sh`'s update flags, every
  service sourcing `utils/exit_serverless.sh` (caddy, portal, jupyter, syncthing,
  tensorboard, tunnel manager, the engine images' model-ui), `pyworker.sh`, and supervisor
  units authored from a provisioning manifest, which default to `skip_on_serverless: True`.

  For a period the autoscaler injected `MASTER_TOKEN` but not `SERVERLESS`, and
  `01-detect-serverless.sh` inferred the mode from `MASTER_TOKEN` + `REPORT_ADDR` as a
  declared bridge (ADR 0034). The backend now injects `SERVERLESS` at instance-create, so
  the bridge is deleted and **no inference remains anywhere** — not in the image, and not
  in `test_template.py`'s `detect_serverless`, which mirrored it and would otherwise have
  the client believe a cell runs serverless while the instance does not (ADR 0038).

  Two things the bridge owned that outlive it. The **cold-start block** — a serverless
  worker skips the portal and vast-cli updates — now lives in `25-first-boot.sh`, beside
  the `first_boot/` scripts that read those flags, and therefore AFTER `10-prep-env.sh`
  sources `/etc/environment`: a `SERVERLESS` set by hand in that file is honoured there
  where it was invisible to stage 01. And the **QA cells that exercised the inference now
  declare `SERVERLESS=true`**, which is what a real worker gets; `promote-base-image`'s
  `qa-detect` matrix is kept, because it is the only cell in which base's serverless path
  runs at all.

  **No retraction shipped with the deletion, deliberately.** ADR 0034 made one a binding
  condition, reasoning that stage 10's first-boot `env -0` dump bakes `SERVERLESS` into
  `/etc/environment` where deleting the stage cannot clear it. That is true, but it is a
  pre-existing condition rather than anything the removal causes: a correctly-detected
  instance now receives `SERVERLESS` from the backend regardless, and a false positive is
  already darkened today and stays exactly as it was. There is also no persistent
  provenance — the marker lived in tmpfs — so a strip could not tell our inference from a
  value the user typed, and `/etc/environment` is the user's file by the same ADR. The
  residue is therefore left as environment, which is what it now is (ADR 0038).


### An image whose app checks Origin declares its port for `CADDY_HEADER_UP_LOCALHOST` — ADR 0042/0043, **enforced by test_caddy_localhost_ports_sh.py**

Caddy forwards `Host: {upstream_hostport}` (always `localhost:<port>`) and the browser's
own `Origin`. An app that requires `Origin == scheme://Host` therefore rejects every
WebSocket and POST from a real browser. Wan2GP does this since its upstream v13: its UI
loops on "Connection to server lost" and its generation requests fail with 403. The
ACE Step UI has needed the same rewrite, which its templates carried until now: Vite
proxies its API to a Node backend whose CORS callback accepts only a `localhost` Origin
(while `NODE_ENV` is `development`, the default).

The rule, as a convention the image owns (not the template):

- An image whose app needs the rewrite ships `vast_boot.d/05-caddy-localhost-ports.sh`.
  The body is identical in every image; only the `caddy_localhost_ports=(...)` line
  differs. Today: wan2gp `${WAN2GP_PORT:-7860}`, ace-step `3000`, aio-studio
  `${WAN2GP_PORT:-17861} 3000`.
- The ports are INTERNAL ports (the third field of a `PORTAL_CONFIG` entry), and each must
  be the port the image actually serves that app on: the launcher's default, or, for the
  ACE Step UI, the port hardcoded upstream, which both Dockerfiles assert at build.
- The stage adds each port that is missing and keeps the template's entries. `true` means
  every port, so it is never appended to: that would turn it into a list and remove the
  rewrite from every other app. The stage parses the variable the way
  `caddy_config_manager.py` does, and the test pins both.

Not a linter rule: whether an upstream app checks Origin is runtime behaviour that a
static check cannot see. The test does fail if an image ships the stage without being
covered, if the body drifts, or if a declared port stops matching the image, and
`imagegen-tests.yml` runs it on PRs touching derivative boot stages, launchers and
Dockerfiles. NOT gated: a new upstream origin check. No QA cell sends a WebSocket or
POST through Caddy with a browser Origin, which is how aio-studio `2026-09-15` shipped
with a broken Wan2GP.

### An app that enforces same-origin itself gets the browser's Host, not a rewrite — ADR 0050, **config shape enforced by portal-aio test_caddy_config_manager.py; the app's Origin refusal by aio-studio-base QA (aio-base.d/25-selkies-live), not gated on linux-desktop**

Selkies 2.0 compares the browser's `Origin` with `Host` and refuses a mismatch. Behind
Caddy's default `Host: localhost:<port>` it refused every browser WebSocket (verified
live). The ADR 0042/0043 localhost rewrite would make it work by rewriting `Origin`
too, which turns the check off: a foreign Origin carrying valid Basic credentials got
`101` with the rewrite and `403` without it.

- Such an app's internal port goes in `CADDY_HOST_PASSTHROUGH` (a port list; there is
  deliberately no `true` form). Caddy then omits `header_up Host`, so the browser's Host
  reaches the app and the app's own check holds on direct, tunnel, and changed-IP paths.
- Passthrough wins over `CADDY_HEADER_UP_LOCALHOST` for the same port.
- **Why the Host rewrite stays the default.** It was introduced in 2025 with no recorded
  reason, but it is load-bearing: an app that guards against DNS rebinding with a Host
  allowlist refuses the browser's Host. Ollama bound to loopback (as it is behind Caddy)
  returns 403 unless Host is loopback, a private IP, `localhost`, or a `.local`/`.internal`
  name (its `allowedHostsMiddleware`; verified live on `vastai/ollama:0.34.0`: 200 with the
  rewrite, 403 for a public-IP or tunnel Host with its port passed through); Vite dev servers
  have the same kind of guard.
  The base apps do not depend on it: Syncthing runs with `insecure-skip-host-check` and
  Jupyter with `allow_remote_access`. No audit of the remaining apps exists, and the portal
  reaches every image version at first boot, so flipping the default needs that audit first
  (ADR 0050).
- The portal reads it at first boot, so an image setting it needs a portal release that
  understands it (portal v3.1.7 and later). An older portal ignores it and the app's
  WebSockets fail as before.

### Logs never carry a credential — ADR 0074, **GATED (L137)** for prints; redaction enforced by portal-aio test_redact.py, test_portal_log_redaction.py, test_caddy_banner.py and imagegen test_log_tee.py

- A credential is the value (8 characters or more) of a variable named in the fixed list
  or ending `_TOKEN`, `_API_KEY`, `_PASSWORD`, `_PASS`, `_SECRET`, `_SECRET_KEY`,
  `_ACCESS_KEY` or `_AUTHKEY` (not `INSTANCE_TEST_REQUIRE_PASS`), from
  the process environment, `/etc/environment` or `$WORKSPACE/.env` (every value a name
  has in any of them), plus the generated password and the cookie key (line 2 of
  `/etc/vast-portal/cookie-key`). A value with escape sequences between its characters
  still matches. The one definition is `portal-aio/portal/redact.py`; `log-tee` loads it
  from `/opt/portal-aio`, and L137 reads its name rule.
- The portal's live stream, its replay and `/download-logs` are redacted, so every image
  gets this with the portal update. `log-tee` redacts its three outputs on images built
  from now on.
- A value cut across two reads is held until the next read decides, so it never leaves
  in two halves.
- The Caddy banner names where the credentials are and prints none. A generated password
  goes to the console only, through `VAST_CONSOLE_FD` (kept by `logging.sh` before
  `log-tee` when `caddy.sh` asks with `keep_console=1`, closed in `log-tee` itself,
  handed to the configurator alone and closed before Caddy starts), and is recorded first in `/run/vast-portal/generated-password` for the
  redactors.
- L137: no `echo`/`printf` in the base `ROOT/` expands a credential variable
  (`${#NAME}` and `${NAME:+...}` are allowed), and no `print()` in `portal-aio` uses one.

### Credentials the browser adds by itself pass cross-site only for reads — ADR 0075, **enforced by portal-aio test_origin_rule_real_caddy.py (real Caddy 2.8.4 and 2.11.7) and base test 29 (required by the base and pytorch QA gates)**

On a site that signs in, a request that relies on the cookie or a cached Basic login is
served only when it has no `Origin`, its `Origin` is the origin it arrived on (scheme
from `Cf-Visitor` through a tunnel, then `Host` as received), its `Origin` is listed in
`CADDY_CORS_ALLOWED_ORIGINS`, or it is a `GET`/`HEAD`/`OPTIONS` with no `Upgrade`.
Anything else gets `403` with `X-Vast-Refused: origin`.

- The rule is for the credentials a browser adds by itself, the cookie and a cached
  Basic login; Bearer and `?token=` are matched before the cookie.
- The matcher states when a request is allowed, so a CEL evaluation error never lets a
  request through (upstream Caddy 2.8.4 and 2.11.7, and the fork build older images
  carry, answer `500`).
- `null` in `CADDY_CORS_ALLOWED_ORIGINS` is ignored.
- `*` in `CADDY_CORS_ALLOWED_ORIGINS` turns the rule off, and the config writer says so
  in its log.

### The sign-in cookie never holds the instance token, and the Caddyfile holds no credential — ADR 0077, **enforced by portal-aio tests (test_origin_rule_real_caddy.py, test_portal_application_links.py) and base test 26**

- The cookie's value is a random key in `/etc/vast-portal/cookie-key`, tied to the
  container label and to the credentials, so a snapshot or committed image started
  elsewhere makes a new one and changing the web password replaces it. A cookie
  holding the token or the web password opens nothing.
- Every credential Caddy compares (token, web password, cookie key, password hash) is in
  `/etc/vast-portal/auth.caddy` (`0600`, directory `0700`), which `/etc/Caddyfile`
  imports. The Caddyfile stays world-readable because non-root programs read it
  (Selkies looks for `tls` to choose its transport); writing it `0600` breaks them.
- `?token=` accepts the cookie key as well as the token, for links the portal opens on
  another host name (a tunnel); Bearer does not.
- `/get-applications` returns plain links. It hands the cookie key to the page only when
  the request already presents it, and leaves out the platform's own Jupyter (launch mode).

### Selkies is pinned, identical across desktop images, and installed wherever they build — ADR 0050, **GATED (L102, L103)**

Selkies 2.0 shipped on 2026-09-23 and upstream deleted every 1.x release (and 1.x left
PyPI). Both desktop images fetched `releases/latest` and broke the same day.

- **L102.** Every Dockerfile that installs Selkies carries a concrete
  `ARG SELKIES_VERSION`, per-arch `ARG SELKIES_SHA256_{AMD64,ARM64}` checked with
  `sha256sum -c`, and no `releases/latest` lookup; all of them carry the same version
  and digests. This amends ADR 0027's float-by-default convention for this artifact:
  2.0 changes behaviour under unchanged flag names (1.x `x264enc` is now hardware-first
  `h264enc`; unknown flags only warn), so a float changes what ships with no build signal.
- **L103.** No boot stage removes a `PORTAL_CONFIG` entry because a binary probe failed.
  The 1.x images stripped the Desktop route when `selkies-gstreamer` was absent; 2.0
  renamed the binary, so the strip would have deleted the route silently. A route the
  image ships is installed on every arch it builds.
- **Shared, held identical by test** (`test_selkies_sh.py`, `test_selkies_nvreach.py`):
  `opt/supervisor-scripts/utils/selkies.sh` (the launch plan),
  `etc/vast_boot.d/05-caddy-host-passthrough.sh`, and `selkies/nvreach.c`.
- **The transport follows what Caddy serves**, not `ENABLE_HTTPS`: Caddy serves TLS only
  when `ENABLE_HTTPS` is true AND a usable certificate exists, and the supervisor
  scripts reload the template's original `ENABLE_HTTPS` from `/etc/environment`. The
  WebSocket client needs a secure context (WebCodecs); plain HTTP with the TURN ports
  (73478 and 73479/udp) mapped streams over WebRTC through the in-image coturn.
- **An old portal is named, not silent.** Caddy forwards the browser's Host to Selkies only
  from portal v3.1.7; an image built on an older base gets it from the first-boot update,
  which can be skipped. The launcher warns when `/opt/portal-aio/VERSION` predates v3.1.7.
- **Microphone, camera and gamepads reach the desktop's applications.** The launcher enables
  the microphone and camera on `demand` (upstream defaults leave both off; the toggle alone
  delivered silence live). The KDE session preloads the input and V4L2 interposers
  (`selkies_session_preload`), which Selkies is told about but never loads. Held by
  `test_selkies_sh.py`; aio-base QA checks both interposers ship.
- **The RTC config is always written.** With no TURN it holds no servers; otherwise
  Selkies falls back to a public relay (verified live).
- **coturn** runs as the desktop user, never with `allow-loopback-peers`, denies
  private ranges except the container's own addresses, and keeps its credential off
  argv. TCP takes directive 73478 and UDP takes 73479 (Vast refuses one number mapped for
  both protocols, L106); each maps to its own 1:1 port, and each TURN URL carries its own.
- **nvreach** (`/usr/local/lib/selkies/nvreach.so`, preloaded into Selkies only) makes
  `access(F_OK)` on a `/dev/nvidiaN` that refuses `open()` report absent. On a subset-GPU
  rental every node exists and the cgroup refuses the unallocated ones, so pixelflux's
  multi-GPU NVENC filter never installed. Deleting the nodes is no fix: any root
  NVML/CUDA process, the portal's GPU metrics among them, re-creates them. Remove the
  shim when the pinned Selkies `.deb` bundles a pixelflux release containing commit `7f8369e`
  (selkies-project/pixelflux#44, merged 2026-10-05; Selkies 2.0.0 bundles pixelflux 2.1.0, which
  predates it).

NOT gated: whether NVENC is actually used on a given host, which is runtime behaviour;
the selkies log names the encoder (`Encoder: NVENC ...` or `software`).

### A vLLM-derived image ships the engine's audio extra — **GATED (L096)**

vLLM registers `/v1/audio/transcriptions` (>= v0.7.3) and `/v1/audio/translations`
(>= v0.9.2) whatever is installed, but keeps the DECODING behind an optional `audio`
extra — upstream PR #8063, prompted by issue #8030: librosa pulls `soxr`, which is
LGPL, and that blocked installs at licence-strict sites. The upstream `vllm/vllm-openai`
image has never installed it (zero hits for librosa/soundfile/soxr in vLLM's own
Dockerfile at v0.13.0 or v0.29.0), so this is upstream behaviour, not a regression.

Measured 2026-09-18 on a live v0.29.0 instance built from `vastai/vllm`: a 16 kHz PCM
WAV posted straight to the engine returned `400 {"message":"Invalid or unsupported audio
file."}`, with `ImportError('Please install vllm[audio] for audio support')` in the
engine log and nowhere else. The serverless worker in front of it reported `No successful
responses from benchmark` and never became ready — an endpoint with zero capacity whose
error names the engine rather than the missing package.

Two properties are gated, because they fail differently:

- **The list comes from the engine's own metadata**, never a hardcoded set. One
  Dockerfile builds many engine tags and the extra's members changed under it: v0.13 is
  `librosa + soundfile + mistral_common[audio]`, v0.28+ is `av + scipy + soundfile +
  soxr + mistral_common[audio]`, and the decode path changed with them (`librosa.load`,
  then soundfile → torchcodec → PyAV). Pinning the current list leaves an older tag
  without librosa: still broken, while looking fixed.
- **Every member is imported after installing.** Installing is not resolving — the
  lesson L056 records for llama.cpp's CUDA backend. The realistic failure is a PARTIAL
  install, and it is silent per-format: measured with `soundfile` present and `av`
  missing, wav/mp3/ogg/flac returned 200 while m4a/webm returned 400. The serverless
  worker accepts all nine formats the OpenAI spec lists, so three of them fail against
  an image that looks fixed.

Scoped to the vLLM-derived images (`external/vllm`, `external/vllm-omni`) because the
extra is vLLM's. The other two engines have the same route and different shapes, and
demanding this of them would be a no-op paste:

- **SGLang** carries `soundfile` and `torchaudio` as CORE dependencies — nothing to
  install. Its blocker is the engine VERSION: `/v1/audio/transcriptions` landed in
  v0.5.10 and `external/sglang` pins v0.5.8, so the route 404s rather than 400s. It
  implements no `/v1/audio/translations` in any version.
- **llama.cpp** decodes in C++ via vendored miniaudio — no Python dependency at all.
  `llama-server` has served `/v1/audio/transcriptions` since b8784 (the image's b11027
  has it), but only for an audio-capable mtmd model with an audio `--mmproj`, not
  Whisper GGUF.

NOT gated: that an audio request actually returns 200. That needs an ASR model on a
rented GPU, and the QA templates run a tiny chat model — a runtime check there could not
distinguish a missing package from a model that does not transcribe.

### A probe deadline is sized by declared work — **enforced by executed tests (tests/test_probe_timeout.py)**

`probe_test_server` waits in two tiers: nothing but connection timeouts means the host is
black-holing packets and it is abandoned after `NETWORK_PROBE_TIMEOUT` (60s); a
connection REFUSED proves the host is reachable and only the test server is missing, so
the wait extends to the provisioning-aware deadline. That two-tier shape is right and is
unchanged.

What was wrong is the second number. It was `PROV_TIMEOUT (3600) + TIMEOUT_HEADROOM
(600)` unconditionally — and neither QA template declares `PROVISIONING_SCRIPT` or
`PROV_TIMEOUT`, so 3600 was the DEFAULT for a provisioning phase that cell never runs.
Reported 2026-09-18 on a vLLM serverless cell sitting at 4200s against a test server that
was never coming. The deadline is per ATTEMPT, so a cell drawing bad hosts burns over an
hour on each before it can try another, on a rented GPU, while the run still looks alive.

Measured in the same workflow run (35347701559), on the cell that was healthy: `Instance
51435903 running` at 13:15:43.67 and the results server answering at 13:15:44.03 —
**0.36s**, because boot binds it before the client ever polls. `PROBE_TIMEOUT_NO_PROVISIONING`
is 300s, which is three orders of magnitude of headroom over the measurement.

`compute_probe_timeout` now sizes the wait from what the TEMPLATE declares:

- **`PROVISIONING_SCRIPT` declared** → `PROV_TIMEOUT + TIMEOUT_HEADROOM`, unchanged. The
  boot sequence runs provisioning to completion before `85-instance-test.sh` starts the
  server, so that window is earned, and a template that needs longer raises `PROV_TIMEOUT`
  itself.
- **Not declared** → `PROBE_TIMEOUT_NO_PROVISIONING`. Only the boot sequence is being
  waited for.

No image in this repo bakes `PROVISIONING_SCRIPT` into its Dockerfile (checked across
`external/`, `derivatives/` and the root Dockerfiles), so the template env is the whole
authority on whether provisioning runs. If one ever does, it must also declare
`PROV_TIMEOUT` on its QA template, or this will size its probe as if it provisions in
zero time.

NOT a linter rule: this is tooling arithmetic rather than a property of an image or a
workflow, which is what `imagegen lint` reads. It is codified the way the
promotion-headline invariant is — an executed test, run by `imagegen-tests.yml` on any
change under `tools/template_manager/`. Each half is mutation-checked: reverting to the
inherited 4200, widening the short window back to 4200, and cutting the earned
provisioning window each turn the suite red.

### A workflow requires only tests the image it builds ships — **GATED (L097)**

A QA cell declares its required set in TWO places, and they fail differently on purpose:
`require_tests` on the qa-gate call (the CI-side gate, checked against the verdict
payload) and `INSTANCE_TEST_REQUIRE_PASS` inside `extra_env` (the runner's own gate,
inside the instance). L057, L059 and L072 read the TEMPLATE's
`env.INSTANCE_TEST_REQUIRE_PASS` and can see neither: a serverless cell declares its
requirements in the WORKFLOW precisely because the template is shared with the on-demand
cell, which must not require serverless tests. So the one place those requirements are
written was the one place nothing checked them.

A name with no file cannot pass, so the gate does fail — on a rented GPU, after a full
image build, reporting a missing TEST rather than a missing FILE that was visible in the
repo the whole time (ADR 0001: static checks are the fast gate). Found while wiring
vllm-omni's serverless cell (ADR 0044): deleting `vllm-omni.d/20-serverless-pyworker.sh`
left the workflow requiring it with every static check clean.

Four properties are gated, each because it has been wrong:

- **The workflow is PARSED, not scanned.** The regex it replaced had exactly ONE defect:
  `\s*` stops at the block-scalar indicator, so a folded (`>-`) or literal (`|`) value
  was captured as the literal indicator and every name on the following lines was
  invisible — a SILENT pass, in the shape these values naturally take, since they run
  past 150 characters and this repo already writes long values that way (it is why L095
  exists). A folded list whose **second half** holds the deleted test therefore passed
  the static gate and failed on the GPU: the exact failure this rule exists to prevent,
  reproduced by the rule.

  **An earlier version of this section claimed four shapes, and was wrong about two.**
  A blank line above the key and a file with no trailing newline are the SAME defect —
  they read correctly unless the value is a block scalar, and the test bodies that
  "proved" them had set the value to `>-`, so one defect was measured three times. A
  `with: { require_tests: ... }` flow mapping was never broken by that regex at all; it
  broke under an intermediate fix that never shipped, and the test written to prove
  otherwise passes against the regex it accuses. The correction is recorded rather than
  quietly replaced because the taxonomy is what licenses the next claim: if you do not
  know what actually broke, you cannot know what is still broken.

  `yaml.safe_load` returns the resolved value, so every SCALAR style is covered at once.
  **The claim stops at scalars.** Two non-scalar shapes were live counterexamples and
  are handled explicitly rather than assumed away: a `.yaml` workflow, invisible to a
  `*.yml` glob (this repo has shipped one, and L097 was the only workflow reader in the
  linter not testing both suffixes), and a `require_tests`/`extra_env` that is a
  sequence or mapping, dropped by an `isinstance` check. L095 already took this route
  for `if:`, and `_serverless_gate_callers` already walked jobs per-job for L073 — the
  right pattern was in this file through two earlier attempts at this rule.
- **Scope is per JOB, not per file.** Reading the file as text pooled every
  `template_dir` and every require-set in it, so in a two-cell workflow a name valid for
  one cell satisfied the other, and prose inside an input's `description:` was read as a
  value. `jobs.<id>.with` pairs the template with the names that go with it.
- **A name must match a filename EXACTLY.** `runner.sh:584` compares with `==`, so a
  prefix that satisfies a `startswith` check here still fails on the GPU with "missing
  from this image".
- **Everything unreadable is NAMED, never dropped.** The value is split into tokens the
  way both consumers split it (`runner.sh:575` and `qa_verdict.py`'s `parse_required`:
  commas and whitespace), and EVERY token is accounted for. A workflow that does not
  parse, a declaration that is not a string, a token shaped like a test but outside the
  `<suite>/<NN>-<name>` form the resolver understands (`runner.sh` imposes no numeric
  convention and no rule enforces one), a `${{ }}` value, and an `extra_env` line that is
  an expression rather than `KEY=value` (`extra_env: ${{ matrix.extra_env }}`) all
  produce a WARN identifying themselves. A token with no `base/` or `<suite>.d/` prefix
  is an ERROR, not a WARN: `runner.sh` only discovers those suites, so such a name can
  never match and the gate is certain to fail. The parse-failure branch previously
  carried a comment saying malformed YAML was another rule's problem; no rule reports
  it, so such a file got no coverage from ANY workflow check with nothing said.

  **An earlier version of this bullet already claimed "never dropped", and was wrong.**
  The value was searched for matches rather than split, so any token matching neither
  pattern vanished (`x/10-x-serving`, a bare `10-x-serving`), and a partial match stood
  in for its token: `foo-base/60-gpu-cuda` was read as `base/60-gpu-cuda`, which exists,
  and passed. Each of those fails on the GPU as "missing from this image". An `extra_env`
  that was wholly an expression was also silent.

Suites are INHERITED, so base's count for every image and pytorch's for a pytorch-nested
one: aio-studio requires `pytorch.d/05-venv-manifest` and ships no `pytorch.d` of its
own, correctly — that was this check's first false positive. A repo-root template
(`templates/base-qa`, `templates/pytorch-qa`) gates an image elsewhere in the tree and
its `template.yml` DECLARES which one (`image: vastai/pytorch`); deriving it from the
directory stem guessed, and guessed only in `derivatives/<stem>` and `external/<stem>`,
so a repo-root template for any of the 16 images under `derivatives/pytorch/derivatives/`
resolved to nothing and that image's own tests were reported missing. Latent — no
workflow in the tree triggers it today — but the mapping now reads what the template
states.

**NOT gated: a set built at runtime.** `promote-pytorch.yml` passes
`${{ matrix.require_tests }}`, resolved per cell from `torch-companions.json` so an image
that legitimately ships no torchaudio is not required to pass `pytorch.d/30-torchaudio`.
That value cannot be read statically, and it is reported as a WARN naming itself rather
than dropped — the failure mode L087 condemns. `pytorch.d/30-torchaudio` is consequently
the one required name on that gate covered by nothing static. The other names in that
matrix happen to be repeated in `templates/pytorch-qa/template.yml`, which
`test_required_test_names.py` checks — but the matrix builds them from a jq literal that
nothing ties to the template, so that coverage is a coincidence of today's text, not a
gate.

The WARN must stay VISIBLE, which is a property of the CLI rather than the rule:
`lint --all` counted warnings after filtering them out, so the "I could not check this"
report printed nowhere under the invocation the docs prescribe and every evidence paste
is quoted from. The silent drop had moved from the check into the presentation layer.
`tools/imagegen/tests/test_cli_lint_summary.py` pins the count, its accuracy and the
`--warn` hint; restoring the original ordering turns it red.
### A serverless image owns its engine's log path — **GATED (L098)**

The worker that reads `MODEL_LOG` lives in another repo and hardcodes a filename per
backend (`workers/vllm` → `vllm.log`, `workers/sglang` → `sglang.log`, `workers/llama` →
`llama.log`, `workers/comfyui-json` → `api-wrapper.log`). The path an image actually
writes is derived from its supervisor program name:
`ROOT/opt/supervisor-scripts/utils/logging.sh` writes
`${logpath:-/var/log/portal/${PROC_NAME}.log}` and supervisord sets `PROC_NAME` to
`%(program_name)s`. Nothing connected the two, so every serverless image worked by a
coincidence of naming across a repo boundary.

Measured where the coincidence ran out (2026-09-21): vllm-omni runs `BACKEND=vllm` under
a program named `vllm-omni`, so the worker tailed `/var/log/portal/vllm.log`, a file that
image never writes. It started, bound :3000, and never benchmarked — 1800s, on three
consecutive hosts, with every static check clean and the failure reported as an engine
problem rather than a missing file.

How thin the coincidence is elsewhere: **llama-cpp's image, directory and tag are all
`llama-cpp` while its supervisor program is `llama`** — the only reason it matches. A
rename for clarity would break serverless silently.

**Scope is what the WORKER does, not whether a `BACKEND` is baked.** Upstream, only
`workers/openai/core.py` consults the environment —
`model_log_file=os.environ.get("MODEL_LOG", defaults.model_log_file)` — and
`workers/{vllm,sglang,llama}` are the `EngineDefaults` feeding it. `workers/comfyui-json`,
`workers/ace` and `workers/wan` are standalone: they assign a module constant straight
into `WorkerConfig` and never read the environment at all. So `BACKEND` baked and
`MODEL_LOG` read are different sets, and the difference is comfyui.

Requiring it there would be worse than not requiring it, in two ways:

- **It would certify the break it exists to catch.** Rename comfyui's `api-wrapper`
  program, dutifully update `MODEL_LOG` to match as the rule demands, lint green — and
  the worker goes on tailing `/var/log/portal/api-wrapper.log`, because it never reads
  the variable. The rule would turn an unguarded rename into a blessed one.
- **`MODEL_LOG` is not a free name in that image.** comfyui's own provisioning scripts
  already use it with a different meaning and a different default —
  `MODEL_LOG="${MODEL_LOG:-/var/log/portal/comfyui.log}"` in the serverless scripts, plus
  the error traps in roughly ten on-demand ones — and the provisioner runs them with
  `os.environ`. Baking it would move every model-download line and every
  `[ERROR] Provisioning Script failed at line N` into another file, on **on-demand**
  launches too, and in every customer script forked from our starter template. No QA cell
  sets `PROVISIONING_SCRIPT`, so CI could not see it.

For the images in scope, the value must name that image's **single** engine program. The
rule fails CLOSED on ambiguity: with two non-infra programs, which one emits the load line
is a property of the launch scripts rather than the confs, so the check refuses instead of
accepting either. Every image in scope has exactly one today; infrastructure programs
(ray, model-ui and the like) are excluded so the value names the engine, not a sidecar.
The values are identical to what the defaults resolve to today, so the worker tails the
same file it did before — it converts a coincidence into a contract. **It is not fully
inert:** upstream `start_server.sh` truncates `$MODEL_LOG` at worker start when a template
sets `ROTATE_MODEL_LOG=true` (`[ "$ROTATE_MODEL_LOG" = "true" ] && [ -e "$MODEL_LOG" ]`).
With `MODEL_LOG` unset in that shell, as it was for these three before the bake, the
option did nothing; now it acts. On a restart where the engine logs its load line before
`start_server.sh` reaches that point, the line is truncated away and the worker waits for
readiness that has already happened — the same hang vllm-omni had. Opt-in, a narrow
race, and the flag's documented meaning; no template in this repo sets it.

**A template override is gated too.** A template env entry WINS over the baked `ENV`
(Docker `-e` beats image `ENV`, and `10-prep-env.sh` sources `${WORKSPACE}/.env` after
`/etc/environment` with `set -a`), so a template naming a different `MODEL_LOG` silently
re-opens the gap the bake closes. The bake is a guarantee only if nothing quietly
overrides it; a template restating the SAME value is redundant, not wrong, and passes.

**An unrecognised `BACKEND` is a WARN, not silence.** Whether a given backend's worker
reads the variable is a fact about another repo that this check cannot see, and a new
engine is exactly when the question matters. The backend is also matched
case-insensitively, as L078 already does for the same read.

**The static rule checks a NAME. The two ends are checked on the rented GPU.** What must
actually agree is the file the engine WRITES and the file the worker OPENS, and neither
is visible to a linter:

- `logging.sh` accepts an explicit path as `$1`, so a launch script can write somewhere
  other than `/var/log/portal/${PROC_NAME}.log` — and L098 would then demand, and pass,
  the wrong value. Nothing gates that.
- The worker is a git checkout in the PERSISTENT `$WORKSPACE`: base `pyworker.sh` only
  fetches upstream `start_server.sh` (from `main`), and it is `start_server.sh` that
  clones only if absent, pulls only under `FORCE_UPDATE`, and honours a
  template-settable `PYWORKER_REF`. The bootstrap floats; the checkout it manages does
  not. A reused volume can therefore run a build predating `MODEL_LOG`
  support, which hardcodes the path — and benchmarks perfectly well while the image's
  declaration is ignored. **A green benchmark score does not prove the declaration is
  true.**
- A program registered at runtime (the provisioner writes supervisor confs), or a child
  image inheriting `BACKEND` and `MODEL_LOG` through `FROM` without redeclaring either,
  is invisible to the static check.

So each engine's `20-serverless-pyworker.sh` asserts that the file `$MODEL_LOG` names
exists, is non-empty, and contains `$MODEL_LOAD_LOG_MSG`, on hardware already rented. That
closes the ENGINE side — the `$1` override, a runtime-registered program, an inherited
declaration — because each one leaves the declared file unwritten or without the load
line. It does **not** close the stale worker: a worker that ignores `MODEL_LOG` passes
whenever its hardcoded path happens to equal the declared one, and when they differ the
benchmark-score check fails first. **An earlier version of this paragraph said "one
assertion closes all four"; there were three bullets, and it closes two.** Note
`base/70-logging.sh` skips in serverless mode, so without it nothing checks any log path
at runtime there.

**`MODEL_LOG` is container-wide, not worker-private.** `ROOT/etc/vast_boot.d/10-prep-env.sh`
dumps the environment into `/etc/environment`, which `45-user-write-bashrc.sh` sources
into every login shell, so the variable reaches every supervisor-launched process and the
provisioner's `os.environ` — i.e. every provisioning script. Our own published comfyui
starter template reads `MODEL_LOG="${MODEL_LOG:-/var/log/portal/comfyui.log}"`; a customer
forking that script onto vllm/sglang/llama-cpp will interleave download output into the
engine log that `check_log_errors` greps. Narrow, but real, and it lands on on-demand
launches too.

NOT gated: that the worker still READS `MODEL_LOG` at all. If the upstream worker stopped
honouring the variable, the bake would become inert again — the runtime assertion above
would still pass, because it checks the engine's writing, not the worker's reading. The
mirror case is equally ungated: because the bake now WINS over the upstream default, a
future fix to `EngineDefaults` can no longer reach these images.

**Rollback, if a baked value is ever wrong.** Promotion on all three engines is gated on
`needs.qa-serverless.result == 'success'`, so a wrong value fails to promote rather than
shipping. If one did reach a published tag: set `MODEL_LOG` to the correct path in the
endpoint's template env — never to the empty string, since
`os.environ.get("MODEL_LOG", default)` returns `""` and not the default — then revert the
`ENV` line and re-dispatch that engine's build.

### The clean log carries no escape character, wherever the reads fall

`/usr/local/bin/log-tee` keeps colour in `/var/log/portal/<name>.log` and removes every
escape sequence, and any ESC left over, from `/var/log/<name>.log` and from stdout. It
reads in pieces, and a piece can end inside a sequence or between `\r` and `\n`. The
unfinished end of a piece is held for the next one (`CleanStream`); cleaning each piece
alone lets both halves of a split sequence through. Where reads fall depends on timing,
so a regression shows on some machines only.

- What is guaranteed for every way of cutting the input: no ESC in the clean copy.
- The text also equals cleaning the input whole, except for two ESC in a row, a would-be
  sequence longer than the hold cap, and a sequence unfinished at the end of input.
- `tools/imagegen/tests/test_log_tee.py` cuts at every pair of positions, and
  `base/70-logging` checks the clean copy on a live instance.

### A dispatch narrows QA only through a validated output — **GATED (L099)**

`set_filters` and `max_price` are the two qa-gate inputs that decide what hardware the
promotion gate rents and at what price. Until PR #270 every value that reached them was
committed in a workflow and reviewed (a matrix floor, or a literal). A dispatch input is
typed at run time and reviewed by nobody, so ADR 0047 allows one only through a
preflight step that validates it:

- **Only with `CUSTOM_IMAGE_TAG`.** A version or nightly tag publishes under the sm_80
  production floor. `create.py`'s raise-only check stops QA *widening* past the linted
  floor, but not QA *narrowing* below what production promises, and a mainline tag
  certified on Blackwell only would still be rented on Ampere.
- **Only `compute_cap.gte` / `compute_cap.lte`.** The raise-only merge accepts a new key
  or operator unchecked, so `machine_id` could pin the gate to one host.
- **A price in (0, `QA_MAX_PRICE_HARD_MAX`].** `0` used to remove the `dph_total` cap
  (`if args.max_price:`), and a malformed value exited 2, which the redraw loop reads as
  "no offers".
- **Visible.** A non-default run writes the override into the step summary and prefixes
  the Slack headline, so a narrowed pass never reads like a normal one.

The QA cells therefore take `needs.preflight.outputs.qa-*`, never `inputs.*`. L099 fails
any qa-gate caller whose `set_filters` or `max_price` names a dispatch input directly,
which is how PR #270 first wired both vLLM cells. `tools/template_manager/tests/
test_qa_floor_override.py` executes the preflight step itself for each refusal. The
same bound is enforced for every caller in qa-gate's create step, and by the client
(`_positive_price`).

**Offers are not searched cheapest-first.** `make_offer_sort_key` ranks by VRAM overshoot,
then the lowest `compute_cap` at or above the floor, then GPU count, and price is only a
cap. So raising only the lower bound draws the smallest-VRAM card above it:
`compute_cap.gte=1000` lands on a consumer sm_120 card before any sm_100 one. An
override names a RANGE, the same rule as "Name the BRACKET" above.

NOT gated: whether the template a custom tag's users launch it under carries the floor
QA used. A pass on overridden floors is visible, not tied back to that template. ADR 0047
records the per-model template class plus a lint rule linking the two as the deferred
durable fix.

### Every custom-tag QA workflow offers the override, the one way — **GATED (L100)**

ADR 0047's override is the accepted pattern, not a vLLM feature. Every build workflow
with a QA cell and a `CUSTOM_IMAGE_TAG` dispatch input carries it, identically:

- the `QA_SET_FILTERS` and `QA_MAX_PRICE` dispatch inputs;
- exactly one job running `./.github/actions/validate-qa-override` (the rules and the
  hard maximum live in that one action), exposing `qa-set-filters`, `qa-max-price` and
  `qa-override-note`. The job is whichever one the QA cells already `need`: `preflight`
  on most, `resolve-refs` on aio-studio, `build` on aio-studio-base;
- every qa-gate cell's `set_filters` carrying that job's `qa-set-filters` (llama.cpp adds
  it to its committed `cuda_max_good` driver floor) and `max_price` equal to its
  `qa-max-price`;
- the Slack notify passing `qa-override-note`, which `notify-slack.yml` prefixes to the
  header whether or not the caller sets a headline (unsloth-studio does not).

`imagegen new` scaffolds this wiring, and `test_generate.py` asserts a fresh scaffold
passes L099 and L100 untouched. L100 fails any in-scope workflow missing an arm; it was
mutated arm by arm on six different real workflows.

Scope: the promotion gates (`promote-base-image`, `promote-pytorch`) have no custom tag
and only certify mainline tags, where condition 1 refuses every override, so they carry
none and L100 does not ask them to.

### `EXPOSE` maps a port — correcting L073's stated reason

L073's original text said the platform injects `VAST_TCP_PORT_<n>` **only** for ports a
template maps. That is false: an EXPOSEd port is mapped too — ATTRIBUTED, not measured here
(platform owner, 2026-09-22). What would measure it: a serverless launch with no
3000 entry in the template, showing `VAST_TCP_PORT_3000` present in the instance
env. The rule's REQUIREMENT does not rest on it either way, which is why the
correction was recorded rather than waited on. The measurement behind the original claim is real but predates the
mechanism it was used to deny — the `KeyError: 'VAST_TCP_PORT_3000'` was recorded at
12:30 on 2026-08-24 (`0b31803`) and `EXPOSE 3000` first entered the engine images at
18:29 the same day (`2fea0c9`), so at the moment of that KeyError there was nothing
exposed to map.

What is unchanged: the SDK's lookup is unguarded
(`os.environ[f"VAST_TCP_PORT_{WORKER_PORT}"]`), so a missing mapping is a KeyError during
Backend construction, before the worker binds a port. L073 therefore stands on a narrower
footing — a serverless QA template maps the port explicitly so it does not DEPEND on the
image continuing to EXPOSE it, and so a reader of the template can see it.

Also recorded, because it was raised as a security concern and is not one: Vast's port
declarations exist so that many instances can share one address, not as a security
boundary. A process binding `0.0.0.0` on a rented box is reachable regardless.

### An external image's /venv/main mirrors its declared engine, file by file — **GATED (L101)**

On an external image (vllm, vllm-omni, openwebui, sglang, ollama, and every image the
imagegen `external` template generates), `/venv/main` is a plain venv with
`include-system-site-packages = false` whose site-packages is a per-file symlink mirror of
the engine interpreter's own site directories (ADR 0048). Verified against the images:

- uv does not count packages a venv only INHERITS as installed (astral-sh/uv#4466), so the
  previous inheriting `/venv/main` let `uv pip install` lay a second torch under the engine
  (a template's `PROVISIONING_PIP=voxcpm==2.0.3` broke vllm-omni that way), and our own
  build installs had left 32 copies over vllm's.
- The engine interpreter is DECLARED in the Dockerfile before the convert step
  (`VAST_ENGINE_PYTHON`, `none` for no Python engine; `VAST_ENGINE_IMPORT`), never guessed
  from PATH: the guess was wrong on sglang.
- No directory under the mirror is a symlink (uv installs per file path and wrote through a
  directory link into the engine's tree). A file no project lists goes only into a
  directory created for the same source.
- The mirror is built once, in the image, before any install into the venv, and the final
  RUN runs `venv-mirror verify --build` before `env-hash`; no `uv pip install --system`
  after the convert step. No boot stage modifies `/venv/main`: after first boot it is the
  user's.

Exemptions: base and pytorch images (their conda `/venv/main` owns its packages and never
inherited); `VAST_ENGINE_PYTHON=none` images have no mirror and nothing to verify.
Runtime check: `base/46-venv-mirror.sh`.

### No image takes automatic venv backups (ADR 0059) — **not gated yet**

The boot stage `48-venv-backup.sh` and `venv-backup.sh` are gone. No user-facing doc may describe
automatic venv backups, `.venv-backups` or `VENV_BACKUP_COUNT`; the move between instances takes
the package list by hand on the source at transfer time (`pip freeze > /workspace/venv-main.txt`).
Gate: pending a decision on a lint rule (a documented env var must be read by the image, with
upstream-read variables marked).

### Images ship compiled bytecode, valid where it is imported (ADR 0060) — **GATED (L117)**

- Every image runs `compile-bytecode` in its final RUN, BEFORE `env-hash > /.env_hash` and, on an
  external image, before `venv-mirror verify`; only the final RUN may compile (anything installed
  later ships uncompiled). Enforced on the base image now; on derivatives and external images
  once their base pin moves to a base that ships the helper (see Rollout).
- The base image sets `ENV UV_COMPILE_BYTECODE=1`: each uv install compiles what it adds (current
  uv compiles only the installed packages, about 0.03 s per small install).
- The helper compiles the site-packages of every venv under `/venv` and every venv found by its
  `pyvenv.cfg` under `/opt`, each with its own interpreter, and each `/opt/workspace-internal/<app>`
  once per distinct Python version among them (an app may run in any of the venvs), in explicit
  timestamp mode, tolerating
  per-file failures but failing the build below 95% of a tree. It records trees and interpreters
  in `/etc/vast-bytecode.tsv`. On an external image it compiles the `/venv/main` mirror (real
  bytecode files in its `__pycache__` directories, which `venv-mirror verify` accepts), never the
  engine's own site-packages or an engine venv under `/opt` (an unused second copy).
- Boot stage 36 copies app trees with `--preserve=timestamps`; without it every copied app's
  bytecode is discarded on first boot.

Rollout: derivatives and external images add `compile-bytecode &&` to their final RUN (external
images also `ENV UV_COMPILE_BYTECODE=1`) when their base pin moves to a base that ships the helper;
until then its uv installs are compiled by the base's ENV but its app tree and pip installs are
not. L117 then requires the call of every image. Runtime check: `base/47-bytecode.sh`.


### A build-time install into the mirrored /venv/main is held to what the engine provides — **GATED (L130)**

On an external image `/venv/main` mirrors the engine's packages (the section above). An
install that is free to choose versions replaces a mirrored package with a newer copy
whenever something it pulls asks for one, and `venv-mirror verify` then fails the build,
correctly: the engine would run the copy.

- Measured 2026-11-26 on the vllm-omni v0.34.0 build. `tools/convert-non-vast-image.sh`
  ran a plain `uv pip install ipykernel`; that resolved ipython 9.19.1, which requires
  psutil >= 7 (as every ipython from 9.13 does); the engine ships psutil 6.1.0; uv
  removed it and installed 7.2.2. Nothing in this tree had changed. The engine's psutil
  had.
- The script freezes what is installed and constrains its own installs to that; the two
  Dockerfiles that add Ray already did. `ipykernel` has a floor (`>=6.29`), so an engine
  whose packages allow only an older kernel fails the build instead of shipping one that
  no test starts.
- **`venv-mirror verify --build` is the gate.** Every image with a mirror runs it, and it
  fails the build on any replaced package however the install was written.
- **L130 is an early warning**, so the common mistake is caught without a build. It reads
  `uv pip install` in the convert script and in external Dockerfiles, where `uv` is the
  command that runs and the environment is named by `--python`/`-p` (the directory or any
  path in it) or by a `VIRTUAL_ENV=`/`UV_PYTHON=` assignment in front of the command. It
  splits a line with shell quoting and reads a Dockerfile's exec form as a list.
- L130 does not see: `pip` run from the environment, an activated environment, `uv`
  behind a wrapper or with an option before `pip`, an interpreter named through a
  variable (as `tools/install-vllm-audio-extras.sh` does), or a constraint file that
  constrains nothing. An install written as data inside a heredoc is reported as if it
  ran.
- Build time only. A customer's own packages are installed at first boot without a
  constraint, by design.

### The platform's create-time install lands in /opt/sys-venv, not in the engine — **GATED (L131)**

When an instance is created in Jupyter launch mode the platform rebuilds the image on the
host and runs `pip install jupyter tornado notebook jupyterlab bash_kernel ipython ...`,
unpinned, with the first `pip` on PATH. Then it starts Jupyter from PATH.

- `tools/convert-non-vast-image.sh` builds `/opt/sys-venv` with those packages already
  installed, and `/opt/sys-venv/shim` exposing its binaries, `pip` included. With the
  shim first on PATH the platform's install lands there and finds nothing to do.
- An external image does not inherit our base's ENV, so its Dockerfile must put
  `/opt/sys-venv/shim` on `ENV PATH` ahead of the inherited PATH. That is the rule.
  It is read from the final stage's `ENV PATH` assignments applied in order, so a later
  assignment that drops the shim, or one in another stage, fails it.
- Without it the first `pip` is the engine's. The install then changes the engine's own
  packages, on every host, to whatever PyPI holds on the day that host first builds the
  image.
- Measured 2026-11-26 on vllm-omni v0.34.0, the one external image without the entry.
  The engine ships psutil 6.1.0; the newest ipython requires psutil >= 7; the platform's
  pip upgraded it in place. On the instance `/venv/main` pointed at files that no longer
  existed (`base/46-venv-mirror`: dangling links) and the engine failed on
  `import psutil`. Every draw failed.
- The entry had been left out on the reasoning that `vast_boot.d/10-prep-env.sh` adds
  it at boot. The platform's install runs at create, before any boot stage.
- The platform's launch script runs `pip install bash_kernel` again on every start, so
  nothing may remove `pip` or `python` from the shim. `10-prep-env.sh` and the `jupyter`
  wrapper replace the shim on PATH with `/opt/sys-venv/tools`, the same commands without
  those two, so that after boot the image's own interpreters are the ones found.
  Runtime check: `base/47-sys-venv-path.sh`.
- Not covered: entrypoint launch mode and SSH launch mode were not measured.


### An image that installs Ray bounds its version from above — **GATED (L132)**

vllm and vllm-omni add `ray[default]` to `/venv/main` for the head `ray.sh` starts. The
install is constrained to the engine's freeze (L130). Upstream vLLM 0.13 to 0.17 require
`ray[cgraph]>=2.48` and ship Ray (v0.13.0 ships 2.52.1), so on those engines, the
Dockerfiles' default bases among them (vllm v0.13.0, vllm-omni v0.14.0), Ray comes from
the freeze and stays below 2.61. vLLM 0.18 and later ship no Ray: the freeze holds no
Ray version, and an unbounded install took the newest release.

- Ray 2.61 made token authentication the default. `ray start --head` exits with "Token
  authentication is enabled but no authentication token was found", and `ray start`
  never creates a token. `vllm.sh` waits for the head, times out and restarts: the
  engine crash-loops and `10-vllm-serving` and `12-vllm-contract` fail. Images built
  with Ray 2.60 or older were unaffected. Nothing in this tree had changed.
- The rule: every `pip install`/`uv pip install` of `ray` or `ray[...]` (any case) in a
  Dockerfile carries a spec that excludes Ray 2.61 and every later release, and the spec
  is quoted, because an unquoted `<` is a shell redirect and the bound never reaches the
  installer. `<2.61`, `<=2.60.1`, `==2.60.1`, `===2.60.1`, `==2.60.*` and
  `>=2.40,<2.61` pass; `<3`, `==2.*`, `~=2.60`, `<=2.61.0`, a lower bound or `!=` alone
  fail. The 2.61 ceiling is ADR 0071's and moves only with that decision.
- Both images hold `"ray[default]<2.61"`. The pin is temporary: how the head and the
  engine (a Ray client in the same container) authenticate, and what that means for the
  dashboard behind Caddy and the unmapped listeners in the section on Ray's public
  listeners above, is deferred to a security review (ADR 0071). Lifting the pin needs
  that decision first.
- **The build-time assertion is the gate; L132 is the early warning.** Right after the
  install, each Dockerfile runs `/venv/main/bin/python` to read `ray.__version__` and
  fails the build at 2.61 or later. It sees the Ray that is installed however it
  arrived: from the engine, as a dependency, through a file, or from this install. It
  is the backstop for everything below that L132 cannot see.
- L132 is a guard for direct installs, not a shell interpreter. It splits commands
  the way L130 does and counts `uv pip install`, `pip`/`pip3`/`pip3.12 install` (uv and
  pip also by path) and `python -m pip install` only as the command word, so `echo pip
  install ray` is text. It reads shell and exec form, joins continuations, takes a
  `RUN <<EOF` script line by line and ignores a heredoc fed to another command as data.
  A quoted spec may contain spaces (`"ray>=2.40, <2.61"`); a PEP 508 marker after `;`
  is not a bound.
- L132 blind spots, all covered by the assertion: `sudo`; `bash -c '...'`; uv global
  options before `pip` (`uv --quiet pip install`); a `RUN --mount=... <<EOF` script
  (parse() reads the `--flag` as the command word); requirements and constraint files;
  an install run through a variable or wrapper; Ray as another package's dependency.


### A nightly build leaves out an upstream line that has stopped publishing — **GATED (L135)**

`build-vllm.yml` builds a nightly from each line in a fixed list (`nightly`,
`cu129-nightly`). Upstream stops publishing a line without deleting its tag:
`cu129-nightly` froze on 2026-10-14 and `cu134-nightly` on 2026-11-11, and both still
resolve. The frozen cu129 image crashes on boot (`libnvrtc.so.13` missing). Its QA cell
blocks, a blocked cell skips the manifest merge for every cell, and no vLLM nightly
published until a single commit was dispatched by hand as a custom tag.

- The rule: the nightly step reads each line's build time (`created`, the oldest
  across the platforms in the index) from the same image config the CUDA label comes
  from (ADR 0035). A line older than `NIGHTLY_MAX_AGE_DAYS` (7) is left out with a
  `::warning::` naming it. The run fails if a build time cannot be read, or if no line
  is left (ADR 0072). Every platform in the index must carry a readable `created`. A
  platform without one is an unreadable age, not a platform to skip: skipping it would
  let a fresh amd64 config vouch for an arm64 of unknown age.
- `tools/template_manager/tests/test_vllm_nightly_lines.py` runs the step's real
  script against a stub `docker` and checks which lines reach the matrix: a frozen line
  is left out, the oldest platform decides, and a missing or unparseable `created`, an
  unresolvable tag and an all-stale list each fail the run. Restoring the filter that
  skipped platforms without `created` fails the missing-`created` test.
- Verified against upstream on 2026-12-08 by running the step's script: `nightly`
  (built 2026-12-08) is kept, `cu129-nightly` (55 days old) is left out with a
  warning, a 120-day threshold keeps both, a 0-day threshold fails with nothing to
  build, and a tag that does not resolve fails on the unreadable build time.
- L135 is a presence check, as L087 is. In a workflow that resolves upstream images,
  a step that loops over more than one tag, with at least one nightly tag, must read
  `.created`. The check is per step. A mutation test strips the read from the shipped
  `build-vllm.yml` and expects L135 to fire.
- Out of scope: the vllm-omni and sglang nightly steps each build one upstream tag,
  so there is no other line to fall back to. Lines upstream publishes but the list
  does not name (`cu135-nightly`) are not added. Which lines to build is our decision
  (ADR 0072, Option D).


### Instances are listed through the paged v1 endpoint — **GATED (L136)**

Vast retired the v0 instance collection, `GET /api/v0/instances/`, without notice. It has
answered HTTP 410 `{"error": "deprecated_endpoint"}` since 2026-12-07 (first failed
reaper sweep 20:06 UTC; the 19:41 sweep was the last to pass). Two callers broke:

- `reap_orphans.py` died on its first call, every half-hour sweep, so nothing was reaped.
  The workflow went red, but no orphan was destroyed while it did.
- `test_template.py`'s startup poll asks the list for the port mapping and public IP once
  the instance reports running. It reads through `_request_safe`, which treats an HTTP
  error as a passing blip, so the 410 became `None` on every tick: no instance was ever
  seen running with ports, each attempt idled to the poll timeout and was destroyed, and
  the next offer was tried. A run ends as a launch failure after paying for every attempt.

- The rule: list through `/api/v1/instances/`, sending `select_filters`, `order_by` and
  `limit` as JSON query values. The server returns at most 25 rows a page; follow
  `next_token`, sent back as `after_token`, to the last page. With no `select_cols` a row
  carries the same fields the v0 list did (vast-cli `_fetch_all_instances_v1`, which made
  this move on 2026-06-09).
- A listing is all or nothing. A failed page, or running out of the page cap, is an
  error: the reaper raises, and `VastAPI.list_instances(safe=True)` returns `None`, never
  the pages read so far. `get_instance` reads "not in the list" as destroyed, and the
  reaper would report a clean `reaped: 0` over orphans on pages it never read.
- The per-instance paths, `/api/v0/instances/{id}/` and below (`ssh/`, destroy, the
  status poll, the boot-time cert refresh), still serve (measured 2026-12-08) and stay on
  v0. v1 has no `/{id}/` path (404). L136 matches the collection only: the full path with
  nothing id-shaped after it, or a relative `/instances/` in a file that names a v0 base
  URL. It scans `.py`, `.sh`, `.yml`/`.yaml` and Dockerfiles outside `docs/`, skipping `#`
  comment lines.
- Measured on a live instance (2026-12-08): a v1 row carries 110 fields, among them
  `label`, `image_uuid`, `start_date`, `actual_status`, `public_ipaddr`, `jupyter_token`,
  `disk_space` and the Docker-style `ports` mapping the startup poll reads.
  `uptime_mins` is present but `null` on a running instance, so the reaper ages every
  instance from `start_date`; that fallback in `_age_min` is load-bearing, not a corner
  case. The fixed `get_instance` saw the instance running with its port mapping, the
  reaper listed it as a candidate in its label scope, and its per-instance v0 destroy
  removed it.


### A desktop's VNC server is bound to loopback — **GATED (L139)**

The image's services listen on loopback and are reached through Caddy, which carries the
instance's authentication and TLS, or over SSH. Both desktop images (`linux-desktop`, and
`aio-studio` through its base) launch `x11vnc` with `-localhost`, so it follows the same
convention.

- Every `x11vnc` server launch in the repo has `-localhost` as its first argument (L139; mutation tests
  `test_L139_mut_x11vnc_back_on_every_interface_fires`, one per image).
- On a running instance the suite holds it there: `linux-desktop.d/20-vnc-loopback.sh`
  and `aio-base.d/26-vnc-loopback.sh` read the bind from the socket table, require a VNC
  greeting on `127.0.0.1:5900`, and require a connection to each of the container's own
  non-loopback addresses to be refused.
- Templates need no change. One that maps 5900 keeps working; the mapping is unused.
- The browser routes are unchanged (Selkies and Guacamole behind Caddy; Guacamole
  connects to `127.0.0.1:5900`). A native VNC client uses an SSH tunnel.
- This supersedes the part of ADR 0028 that expected `linux-desktop`'s x11vnc to be
  declared in an exposure allowlist (ADR 0073).
