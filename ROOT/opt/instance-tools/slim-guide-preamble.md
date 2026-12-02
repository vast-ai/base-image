# This instance ran a slim setup

It was launched without a template and without an on-start command, so only the
setup stages ran. Read this section first; the guide below it was written for a
full boot and parts of it do not apply until one has run.

What is set up:

- The CUDA toolkit matched to this host's driver.
- The launch environment in `/etc/environment`, so SSH sessions see the instance's
  variables.
- CPU thread limits on hosts that need them.
- The workspace directory, with the content this image ships for it.
- Interactive logins start in the workspace with the image's Python environment
  active. A non-interactive command (`ssh host 'cmd'`) does not activate it: call
  `/venv/main/bin/python` (or `/venv/main/bin/pip`) by path.
- SSH access for the `user` account, and git safe directories for the workspace.

What is NOT running:

- No services. Supervisor, the Instance Portal, Caddy, Jupyter, Syncthing and any
  application this image provides have not been started.
- No ports were declared at launch, so a service you start is not reachable from
  outside unless you tunnel to it over SSH.
- No provisioning. `PROVISIONING_SCRIPT`, a provisioning manifest and
  `HOTFIX_SCRIPT` are not acted on by the slim setup.
- No TLS certificate, no environment backup, no update of the Vast CLI or portal.

Commands:

- `vast-boot status` shows what has run.
- `vast-boot wait` blocks until the slim setup has finished. SSH accepts
  connections before it has, so wait before relying on the items above.
- `vast-boot full` starts the full boot (services, provisioning) once the slim
  setup has finished. Use it, not `entrypoint.sh` typed in a shell: it starts the
  services with the launch environment, not your session's.
- To get the full boot on every start, put `entrypoint.sh` in the on-start (for a
  running instance: add that line to `/root/onstart.sh`).
- To turn the slim setup off, launch with any on-start command, or with
  `ENABLE_SLIM_BOOT=false` in the environment.
