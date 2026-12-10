# This instance ran a slim setup

It was launched without a template and without an on-start command, so only the
setup stages ran. Read this section first; the guide below it was written for an
instance launched from a template and parts of it do not apply here. Treat this
instance as a base image that has been set up, not as one running Vast's services.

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

What the slim setup did not do:

- It started no services. Supervisor, the Instance Portal, Caddy, Syncthing and any
  application this image provides have not been started by it. In Jupyter launch
  mode the platform runs its own Jupyter server, which is not ours.
- It does not know what is reachable from outside. A launch can map ports without
  an on-start, so do not assume a service you start is private: check
  `env | grep VAST_TCP_PORT` for mapped ports and `ss -ltn` for listeners, and
  bind to 127.0.0.1 unless you mean the service to be public.
- No provisioning. `PROVISIONING_SCRIPT`, a provisioning manifest and
  `HOTFIX_SCRIPT` are not acted on by the slim setup. Provisioning does not need
  the services: run `provisioner <manifest.yaml>`, or
  `PROVISIONING_SCRIPT=<path or URL> provisioner`, yourself when you want it.
- No TLS certificate, no environment backup, no update of the Vast CLI or portal.

Commands:

- `vast-boot status` shows what has run.
- `vast-boot wait` blocks until the slim setup has finished. SSH accepts
  connections before it has, so wait before relying on the items above.
- There is no command that starts Vast's services on this instance. For the
  Instance Portal and its services, launch from a template.
- If you do want the full boot here, add `entrypoint.sh` to `/root/onstart.sh` and
  stop and start the instance. The portal services start only for what
  `PORTAL_CONFIG` names, and are reachable only on ports the launch mapped; with
  neither they skip themselves. Do not run `entrypoint.sh` from a shell: the services would be started with your session's environment.
- To turn the slim setup off, launch with any on-start command, or with
  `ENABLE_SLIM_BOOT=false` in the environment.
