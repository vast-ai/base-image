# ADR 0070 — A launch with no on-start gets a slim boot

- **Status:** Accepted (2026-12-02)
- **Date:** 2026-12-01
- **Decision owner:** Rob Ballantyne

## Context
In SSH and Jupyter launch modes the platform replaces an image's entrypoint with its own launch
script. Templates in this repository get the image's boot because they supply an on-start that
calls `entrypoint.sh`. A launch that passes an image directly, with no template and no on-start,
therefore runs none of the image's boot. This is the launch the CLI documentation shows first, and
launches without a template are now the larger share of rentals.

Measured on a bare launch of the base image (SSH mode, no on-start):

- only the SSH server is running; no supervisor, portal or Caddy;
- the SSH banner carries the platform's lines and no agent line;
- `/etc/vast-agents-guide.md` and the `AGENTS.md` links do not exist (the source under
  `/etc/vast_agents/` is in the image but is only surfaced at boot);
- `python` is not found and `/venv/main` is not active;
- no `VAST_*` names in the SSH session;
- CUDA selection ([ADR 0024](0024-native-driver-cuda-version-resolution.md)) and the CPU thread
  caps ([ADR 0014](0014-container-aware-cpu-thread-caps.md)) are not applied.

So the agent-facing support added to these images has not been reaching the launches it was
written for.

The platform's launch script, read on two hosts, does this before starting the on-start:
`touch /etc/rc.local`; create a stub `onstart.sh` only if none exists (a shebang, one comment
line and a blank line); then, in the background, run `bash /etc/rc.local` followed by
`bash /root/onstart.sh`. A test on a bare-launched instance confirmed that a non-empty
`/etc/rc.local` runs on container start, before the on-start, and is not overwritten across a
stop and start. This behaviour is not documented by the platform and can change without notice.

Constraints: launches that supply an on-start must behave exactly as today; the change lands in
the shared `ROOT/` overlay and so in every image built on it; one maintainer; no portal change.

Out of scope, by decision: putting the Python environment on the path for non-interactive
`ssh host cmd` sessions. That does not work on template launches either (the image's `.bashrc`
returns early for non-interactive shells) and is a separate change to the full boot.

## Options considered

**1. One boot runner, two profiles, started by a hook in `/etc/rc.local` (chosen).**
Each boot stage declares the profiles it belongs to. `entrypoint-slim.sh` selects the slim
profile of the existing runner. A baked `/etc/rc.local` starts it, detached, only when no
on-start was supplied.
- For: the two launch scripts cannot drift, because there is one runner and one set of stages,
  and adding a stage forces a decision about slim. Headers are comments, so images pinned to an
  older dated base are unaffected and no Dockerfile changes. The documented launch command does
  not change.
- Against: depends on undocumented platform behaviour. The runner used by every template launch
  is edited. Instances keep the hook until they are destroyed.

**2. A separate slim script with a fixed stage list, guide variants baked at image build time,
hook run in the foreground.** Rejected.
- The bake step in every Dockerfile's final `RUN` fails for images that build `FROM` a dated base
  which does not yet contain the bake tool, and contradicts a rollout in which those images gain
  the change when they re-pin.
- The bake is redundant: the same design reassembles the guide at runtime when a stamp differs.
- A fixed list in a second script is a second place to keep in step with the stages.
- A foreground hook would hold up the launch if the platform ever ran `rc.local` before starting
  SSH.
- Its strength, the smallest change to the template path, is kept: see Decision.

**3. No hook; document `--onstart-cmd entrypoint-slim.sh`.** Rejected by the decision owner.
- For: no dependence on the platform's launch script, nothing changes for templates with an
  empty on-start, nothing persists on instances.
- Against: every caller has to copy a longer command, and existing scripts and habits that pass
  only an image get nothing. The slim script remains usable this way; the hook is in addition.
- Dissent recorded: the final critical review held that this alternative was not weighed against
  evidence, and that the count of bare launches from callers who will not change their command is
  what would justify the hook over it. See Binding conditions.

**4. Change the CLI example to pass an on-start that calls the full `entrypoint.sh`.** Rejected:
it starts the portal stack on an instance with no mapped ports, and depends on every caller
copying the longer command.

**5. Trigger whenever the on-start does not mention `entrypoint.sh`.** Rejected: it also fires for
third-party templates with their own on-start, serverless on-starts and customer images with their
own startup, all of which rely on nothing else running.

**6. Trigger only on an exact match of the platform's stub.** Rejected: brittle against a wording
change in the stub. "No executable line" fails in the safe direction if the stub ever gains a
command.

**7. A time limit on the forward-compatibility (`cuInit`) check, or a watchdog over the whole slim
boot.** Rejected: that check runs after the loader entries are cleared, so a timeout selects an
older toolkit, which is the outcome ADR 0024's retry-then-record rule exists to prevent. A
watchdog could kill the CUDA stage midway for the same result. The slim boot is detached, so
bounding it would only shorten the readiness wait.

**8. Leave the instance key out of `/etc/environment` on slim.** Rejected by the decision owner:
what that key can reach is a platform concern, and parity with template launches keeps one
environment code path and keeps the agent guide true. Dissent recorded: the risk comparison rated
this major, because on a bare launch the key is today readable only by root through PID 1's
environment, and after this change it is in a world-readable file and in every SSH session's
environment, where anything an agent installs can read it. Tightening the file's mode for both
profiles is the general fix and would need its own ADR.

**9. A weekly scheduled check that the platform still runs the hook.** Rejected by the decision
owner in favour of checking at each base promotion. Dissent recorded: a platform change between
promotions is not noticed until the next one.

## Decision
A launch in SSH or Jupyter mode that supplies no on-start gets a slim boot.

- **The hook.** `ROOT/etc/rc.local` carries a marker comment and acts only when all of these
  hold: `/.launch` exists; `ENABLE_SLIM_BOOT` is not `false`; `/root/onstart.sh` exists, is
  readable, and has no line that is neither blank nor a comment. When it acts it records the
  queued state, writes one log line, and starts `entrypoint-slim.sh` detached. Otherwise it
  writes one log line and nothing else.
- **Two first-class launch scripts.** `entrypoint.sh` is unchanged. `entrypoint-slim.sh` only
  runs `boot_default.sh --profile slim`.
- **The runner.** `boot_default.sh` gains `--profile` (default `full`), held in a local variable
  and never exported. On the full profile the stage loop is exactly today's: no header parsing,
  no state writes, no lock. On slim it refuses to start over a running supervisor, takes a lock
  against a second slim boot, and records state per stage.
- **Stage headers.** Every `vast_boot.d/*.sh` in the tree carries `# vast-boot-profiles:` in its
  first lines. Slim is `05-configure-cuda`, `10-prep-env`, `11-log-dirs`, `12-cpu-thread-limits`,
  `36-sync-workspace`, `45-user-write-bashrc`, `46-user-propagate-ssh-keys`,
  `47-user-git-safe-dirs` and `80-capabilities-manifest`. Stage 36 is in
  because the workspace directory is not baked into the image: it creates the directory that
  stage 45 sends interactive logins to, and it copies the image's bundled content there, which
  is where an application image's files are expected. Stages 46 and 47 are in so the non-root account can
  connect over SSH and use git in the workspace, as on a full boot. The home and environment
  syncs (35, 37) stay out. Every other stage, including each
  image's own `05-*-env` stage, is full only. A stage with no header is full only.
- **GPU probes.** On slim, the driver-version probe and the `nvidia-smi` queries in stage 05 run
  under an adjustable limit (default 30 s). The wrapper is defined in stage 05 and is a
  pass-through when no limit is set. The forward-compatibility check is not limited.
- **What the instance says about itself.** On slim, stage 80 writes the agent guide as a fixed
  preamble (what ran, what is not running, how to check status, and how to get the full boot through
  the on-start if it is wanted), a divider, then today's guide. It skips the capabilities snapshot,
  and `vast-capabilities` adds a `boot` block to its fallback output. The banner line names the
  slim setup. The full-profile guide is byte-identical to today's.
- **Readiness.** `vast-boot status`, `vast-boot wait` (always with a timeout) and
  a login notice from `/etc/profile.d`, silent on a template launch,
  with a link in `/usr/local/bin` so the command resolves before the environment file exists.
  State is believed only when its recorded PID 1 start time matches the current one.
- **The launch environment** is written by stage 10 unchanged, as on template launches.
- **Enforcement.** Three new linter rules, each with a mutation test: every stage declares its
  profiles and includes `full`; a stage tagged `slim` reaches the GPU only through the probe
  wrapper; `rc.local` has the marker and no `exit`, invokes only the slim script, and no other
  overlay or Dockerfile writes it. `docs/invariants.md`, `docs/context-map.md` and
  `docs/lint-rules.md` are updated with the change.
- **Tests.** Offline tests for the trigger, header parsing, stale state and the golden guide; a
  CUDA harness case with a hanging probe; a live bare-launch cell required at each base
  promotion, which also checks that the platform's launch script still runs the hook before the
  on-start; template cells assert the hook was inert.

Two shared stage files do change on the template path (the probe wrapper in stage 05, an optional
preamble argument in stage 80). They are protected by tests, not by construction.

## Binding conditions
1. **Counts before acceptance.** Two counts are obtained from the platform's data before this ADR
   is accepted: (a) launches of images from this repository with no template and no on-start;
   (b) saved templates on those images, in SSH or Jupyter mode, with an empty on-start. Numeric
   bars for "enough" in (a) and "too many" in (b), and a date by which they are needed, are
   written into this ADR by the decision owner **before the counts are read**. If (b) exceeds its
   bar, the trigger is reconsidered. If (a) is below its bar, the hook is not built and option 3
   stands.

   *Outcome, recorded 2026-12-02.* The counts arrived before the decision owner had written the
   bars, so this condition was not met as written and cannot now be. What can be said: the bars
   proposed in the design review before the counts were known were a few hundred distinct
   customers a week for (a) and about one in a hundred templated launches for (b); (a) came in
   well above its proposed bar and (b) well below. The decision owner proceeds on that basis.
   The counts also showed two things the design did not anticipate: launches in (a) are
   concentrated in a small number of automated accounts, which are the accounts whose instances
   change behaviour; and a minority of (a) are application images, where the slim profile does
   not start the application (see the open items under Consequences).
2. **A logging-only spike before building.** An image whose `rc.local` only logs is launched
   bare, bare with a stop and start, in Jupyter mode and from a template. It must show: a baked
   file runs at first boot; the hook sees the launch environment; the SSH server applies
   `/etc/environment`; when the platform writes `/etc/banner`; and how long a cold
   forward-compatibility check takes on a multi-GPU host. If a baked file does not run at first
   boot, or the hook does not see the launch environment, the decision returns to design.

   *Outcome, recorded 2026-12-02.* Met, with one limit. Three launches of a logging-only image:
   bare SSH mode with a stop and start, Jupyter mode, and SSH mode with an on-start that calls
   the full entrypoint (standing in for a template, which supplies the same fields).
   - The baked file ran at first boot in all three, about six seconds after the container
     started, and again after the stop and start. The platform executes it; it does not source it.
   - The hook saw the launch environment, including the instance key and the port variables.
   - The SSH server applied `/etc/environment` to a non-interactive command.
   - The platform's stub on-start had no executable line in SSH and Jupyter mode; the supplied
     on-start had one. The trigger separates the cases as designed.
   - The platform writes `/etc/banner` before the container starts, replacing a baked one, and
     does not write it again, including across a stop and start. A line appended by the boot
     stays, so the append must not repeat on a restart.
   - The SSH server was already accepting connections when the hook ran. A caller can connect
     before the slim boot finishes, so the readiness command is needed, not optional.
   - The forward-compatibility check took under a quarter of a second cold. The limit: the hosts
     had one to three consumer GPUs. A large datacenter host was not measured.
3. **The hook is safe when sourced.** It contains no `exit` and no top-level `return`; its logic
   is one function that always returns success, defaults every variable it reads and sets no
   shell options. It is tested executed and sourced, under `set -euo pipefail` and in an `&&`
   chain, including with an unwritable log. The decision to check the platform only at promotion
   rests on this.
4. **The forward-compatibility check stays unbounded on slim**, and nothing kills stage 05 from
   outside. ADR 0024 is not superseded.
5. **The full profile does no profile parsing.** A fault in the parser, a header or the profile
   library must not be able to change which stages a template boot runs.
6. **The slim boot offers no command that starts the full boot.** The route to a full boot on
   such an instance is `entrypoint.sh` in the on-start and a stop and start, and the guide says
   so. A full boot must not be started alongside a slim boot in progress, and must not be
   started from a login shell.

   *Amended 2026-12-10, before merge.* The change was first built with a `vast-boot full`
   command that waited for the slim boot and started the full boot detached, with the launch
   environment. It was removed. A launch with no declared ports gets no reachable services
   from a full boot: with no portal configuration the portal services skip themselves and only
   cron stays up, which testers read as a failed boot. Provisioning does not need it either,
   since the provisioner runs on its own from a shell. What is left is a base image that has
   been set up, and the guide, banner and login notice now say only that.

   *Evidence, recorded 2026-12-02, from a prototype of the runner and hook.* After
   `entrypoint.sh` was added to the on-start of an instance that had run the slim boot, and the
   instance was stopped and started, the hook was inert, the earlier slim state was ignored,
   and the instance matched one that had only ever run the full boot: the same services
   running and stopped, the same listening ports, the same environment names in supervisor
   and in `/etc/environment`, the same CUDA selection, and one `.bashrc` block, one banner
   line, one guide and one supervisor. Running `entrypoint.sh` by hand from a login shell
   after the slim boot brings up the same services but passes the shell's own variables
   (environment activation, locale, SSH session) to supervisor, which is why the guide warns
   against it.
7. **The opt-out is documented with the change:** any on-start command, or
   `ENABLE_SLIM_BOOT=false` at launch or as an image `ENV`.

## Consequences
Positive:
- A bare launch of an image from this repository gets CUDA selection, the launch environment in
  SSH sessions, CPU thread caps, a working interactive Python environment, and an agent guide
  that says truthfully what is and is not running.
- The CLI documentation can then point at these images without sending callers to an image that
  does not set itself up. That documentation change is separate and follows this one.
- Agents get a readiness command they can wait on.

Accepted negative:
- Behaviour changes for existing bare launches of these images: CUDA selection, an
  `/etc/environment` whose path puts the image's tools first, CPU thread caps, removal of the
  system-venv Python shims, and an activated environment in interactive shells.
- The instance key is readable inside the container on slim launches (option 8).
- Templates with an empty on-start gain the slim boot (condition 1).
- No remote switch. Instances already created keep the hook until destroyed, and re-pointing the
  rolling tags does not reach anyone pinned to a dated tag that has it.
- External images copy `ROOT/` from the repository at build time, so each one rebuilt after the
  merge ships the hook; only one gets a bare cell beforehand.
- Images built by others `FROM` these images inherit the hook and get the nine base stages on a
  bare launch.
- An image's own `05-*-env` values are not in SSH sessions on a slim-booted instance.
- A probe stuck in uninterruptible sleep cannot be ended by a limit; the status command then
  reports the boot as still running, and the wait times out.
- Every boot stage, now and in future, carries a profile header.
- Before the last slim stage runs there is no guide, as today.

Open, not addressed here: ADR 0024 requires that nothing in the boot path calls `nvidia-smi`
without a timeout. Stage 05's three query calls do not meet that on the full profile today. This
ADR bounds them on slim only.

Decided after the counts and the spike, by the decision owner:

- **Application images get the slim boot like every other image.** A bare launch declares no
  ports, so an application started by the boot would not be reachable from outside. The caller
  lands in the image's Python environment on an interactive login and starts the application as
  they see fit. The guide preamble says the application is not started and that no ports were
  declared.
- **Launch variables the slim boot does not act on are named in the guide preamble.** A
  provisioning script or manifest and a hotfix script are handled by stages that stay full only.
  A caller who sets one with no on-start gets no provisioning and no error, so the preamble
  says so and names the command that runs them.
- **No per-stage markers.** Skipping a stage on the full boot because the slim boot already ran
  it was considered and rejected. Stages are sourced and set shell state that later stages and
  supervisor inherit, so a skipped stage would leave the files right and the services wrong;
  every stage is already safe to repeat, because the full boot repeats them on every stop and
  start; and the full boot reading slim state would break condition 5.
- **The banner says how to reach the Python environment from a non-interactive command.** The
  launch environment reaches `ssh host cmd` through `/etc/environment`; the Python environment
  does not, on any launch path (see Context). This change does not alter the path. The slim
  banner line names the environment's interpreter path, and the SSH server shows the banner to
  non-interactive commands as well as logins. Accepted limits: a caller that suppresses SSH
  diagnostics does not see it, and a command sent before the boot has appended the line does not
  see it either. Putting the environment on the path for all sessions remains a separate change.

## What would reverse this
- The platform stops running `/etc/rc.local`, runs it after the on-start, or overwrites it.
- The platform's stub on-start gains a command (the hook then never fires; the bare cell reports
  it).
- The platform provides a documented image hook for these launch modes, which would replace the
  dependence on its launch script.
- Count (a) falls below its bar, or count (b) exceeds its bar.
- The spike shows the hook cannot see the launch environment.
- Evidence that existing bare launchers are harmed by the changed defaults.
