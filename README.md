# Vast.ai Base Docker Image

A feature-rich base image designed for GPU computing on [Vast.ai](https://vast.ai). This image extends large, commonly-used base images to maximize Docker layer caching benefits, resulting in faster instance startup times.

## Why This Image?

### Optimized for Fast Startup Through Layer Caching

Vast.ai host machines cache commonly-used Docker image layers. By building on top of large, popular base images like `nvidia/cuda` and `rocm/dev-ubuntu`, most of the image content is already present on host machines before you even start your instance.

**How it works:**
- Base images (NVIDIA CUDA, AMD ROCm, Ubuntu) are multi-gigabyte images commonly used across the platform
- These base layers are frequently cached on Vast.ai hosts
- Our image adds development tools, security features, and convenience utilities as additional layers
- When you start an instance, only the smaller top layers need to be downloaded
- Result: Fast startup times despite having a comprehensive development environment

### CUDA Compatibility

#### Minor Version Compatibility

NVIDIA's [minor version compatibility](https://docs.nvidia.com/deploy/cuda-compatibility/minor-version-compatibility.html) guarantees that an application built with any CUDA toolkit release within a major version family will run on a system with a driver from the same major family. In practice:

- A `cuda-12.9` image will run on any machine with a CUDA 12.x driver (driver >= 525).
- A `cuda-13.0` image will run on any machine with a CUDA 13.x driver (driver >= 580).
- The 12.x and 13.x families are separate — a `cuda-13.0` image will not work with a 12.x driver under minor version compatibility alone.

**PTX caveat:** Applications that compile device code to PTX rather than pre-compiled SASS for the target architecture will not work on older drivers within the same major family.

#### Forward Compatibility

[Forward compatibility](https://docs.nvidia.com/deploy/cuda-compatibility/forward-compatibility.html) is a separate mechanism that allows newer CUDA toolkit versions to run on older drivers across major version boundaries. It is only available on **datacenter GPUs** (and select NGC Server Ready RTX cards). Our images include the CUDA Compatibility Package (`cuda-compat`) to support this.

For example, with forward compatibility a `cuda-13.0` image could run on a machine with a CUDA 12.x datacenter driver. Consumer GPUs do not support this.

## Available Image Variants

We build multiple variants to support different hardware and Python requirements:

### Base Images

| Type | Base Image | Ubuntu | Notes |
|------|-----------|--------|-------|
| **Stock** | `ubuntu:22.04`, `ubuntu:24.04`, `ubuntu:26.04` | 22.04, 24.04, 26.04 | No CUDA/ROCm libraries, but NVIDIA drivers are still loaded at runtime |
| **NVIDIA CUDA** | `nvidia/cuda:*-cudnn-devel-ubuntu*` | 22.04, 24.04, 26.04 | Full CUDA toolkit + cuDNN (11.8, 12.1, 12.4, 12.6, 12.8, 12.9, 13.0, 13.1, 13.2, 13.3, 13.4 — latest patch per minor; 26.04 for 13.4 only) |
| **AMD ROCm** | `rocm/dev-ubuntu-*:6.2.4-complete` | 22.04, 24.04 | Complete ROCm 6.2.4 development environment |

**Ubuntu 26.04 is opt-in.** Choose it by its explicit tag (for example `cuda-13.4.2-cudnn-devel-ubuntu26.04`). The automatic tags (`cuda-X.Y.Z-auto`) stay on 24.04, the newest host OS, so no existing template moves. 26.04 images need a host kernel of 5.6 or newer: its `tar` cannot extract archives on older kernels.

**Note:** Stock images can still access NVIDIA GPUs—they simply don't include the heavier CUDA development libraries. Use these when you want a lighter image and will install specific CUDA components yourself.

### Python Versions

Each base image variant is available with Python 3.7 through 3.14. The default Python version matches the Ubuntu release:
- Ubuntu 22.04: Python 3.10
- Ubuntu 24.04: Python 3.12
- Ubuntu 26.04: Python 3.14

### Tag Format

**Explicit tags** for specific configurations:
```
vastai/base-image:cuda-12.8.1-cudnn-devel-ubuntu22.04-py310
                  ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^ ^^^^^
                  Base image identifier              Python version
```

Tags without the Python suffix use the Ubuntu default (e.g., `cuda-12.8.1-cudnn-devel-ubuntu22.04` uses Python 3.10).

Pre-built images are available on [DockerHub](https://hub.docker.com/repository/docker/vastai/base-image/tags).

## Features

### Development Environment

| Category | Tools Included |
|----------|---------------|
| **Python** | Miniforge/Conda, uv package manager, pre-configured `/venv/main` environment |
| **Build Tools** | build-essential, cmake, ninja-build, gdb, libssl-dev |
| **Version Control** | git, git-lfs |
| **Node.js** | NVM with latest LTS version |
| **Editors** | vim, nano |
| **Shell Utilities** | curl, wget, jq, rsync, rclone, zip/unzip, zstd |

### GPU & Compute Support

| Feature | Description |
|---------|-------------|
| **CUDA** | Full development toolkit with cuDNN (NVIDIA CUDA variants) |
| **ROCm** | Complete ROCm development environment (AMD variants) |
| **OpenCL** | Headers, ICD loaders, and runtime for both NVIDIA and AMD |
| **Vulkan** | Runtime and tools |
| **NVIDIA Extras** | OpenGL, video encode/decode libraries (auto-selected for driver compatibility) |
| **Infiniband** | rdma-core, libibverbs, infiniband-diags for high-speed networking |

### System Monitoring

| Tool | Purpose |
|------|---------|
| **htop** | Interactive process viewer |
| **nvtop** | GPU process monitoring |
| **iotop** | I/O usage monitoring |

### Pre-configured Applications

| Application | Description | Default Port |
|-------------|-------------|--------------|
| **Jupyter** | Interactive Python notebooks | 8080 |
| **Syncthing** | Peer-to-peer file synchronization | 8384 |
| **Tensorboard** | ML experiment visualization | 6006 |
| **Cron** | Task scheduling | - |

All applications are managed by [Supervisor](https://supervisord.readthedocs.io/) with configs in `/etc/supervisor/conf.d/`.

### Additional Tools

| Tool | Purpose |
|------|---------|
| **Vast CLI** | Manage Vast.ai instances from the command line |
| **magic-wormhole** | Secure file transfer between machines |
| **Syncthing** | Keep files synchronized across instances |
| **rclone** | Cloud storage management |

### User Configuration

- **Non-root user**: `user` account (UID 1001) with passwordless sudo
- **Shared permissions**: umask 002 for collaborative file access
- **SSH key propagation**: Keys automatically set up for both root and user accounts

## Container Runtimes

Instances of this image can run under the standard container runtime (runc) or under
[gVisor](https://gvisor.dev) (`runsc`), a sandbox that runs the container on its own
user-space kernel. The image detects what it needs at boot and works under both; you do not
choose a tag for either. To check which one you have, `/opt/instance-tools/bin/is-gvisor`
exits 0 under gVisor.

Under gVisor some things behave differently:

- **Not available:** 32-bit programs (they stay installed and run under runc), anything
  that opens `/dev/dri` (VA-API, GBM, Wayland/KMS sessions), kernel profilers, `io_uring`,
  FUSE mounts, and `nvidia-smi topo`.
- **Degraded:** anything that touches many files or starts many processes is slower. Measured
  against the same instance under runc: small-file create/stat/delete about 4x, process
  start-up about 4.7x, `pip`/`apt` 1.5-5x, Python imports 1.4-2.6x, so an app restart (ComfyUI,
  A1111, Fooocus, Forge, Unsloth) takes 1.4-2.6x as long, and the vLLM API 3.2-3.5x after a
  reboot. Single-thread CPU and GPU compute run
  at the same speed, and model weights already in the page cache load onto the GPU at nearly
  the same speed. X11 round trips are slower; NCCL cannot see the PCI/NUMA topology; `ss` and
  `/proc/net` may not list every listening socket (IPv6 and UDP in particular).
- **Tools:** `strace` and `gdb` work; `perf`, eBPF tools and `iotop` do not.
- **`sudo` for the non-root user** works only where the sandbox allows setuid programs.
- **supervisord's control socket** normally lives at `/var/run/supervisor.sock`. Where that
  directory cannot hold it, the boot puts the socket in a root-only directory under
  `/dev/shm` and leaves a symlink at the usual path, so `supervisorctl` and the portal work
  unchanged. Clearing `/dev/shm` (`rm -rf /dev/shm/*`) then removes the socket until the
  next restart.
- The cgroup filesystem may be v1, v2 or absent, `nproc` reflects the CPU quota, and
  `MemTotal` reflects the memory limit.
- Where the root filesystem is served by the host, `df` reports the host's filesystem rather
  than your instance's disk. The Instance Portal shows your disk allocation instead, without a
  usage figure, and shows your guaranteed RAM as it does under runc.

## Instance Portal

The Instance Portal is a web-based dashboard for managing applications running on your instance. It provides secure access through TLS, authentication, and Cloudflare tunnels.

Access the portal by clicking "Open" on your instance card in the Vast.ai console. See the [Instance Portal documentation](https://docs.vast.ai/documentation/instances/connect/instance-portal) for complete details.

### PORTAL_CONFIG

The `PORTAL_CONFIG` environment variable defines which applications appear in the Instance Portal. Format:

```
hostname:external_port:internal_port:path:name|hostname:external_port:internal_port:path:name|...
```

| Field | Description |
|-------|-------------|
| `hostname` | Usually `localhost` |
| `external_port` | Port exposed via `-p` flag (must be open in template) |
| `internal_port` | Port where your application listens |
| `path` | URL path for access (usually `/`) |
| `name` | Display name in the portal |

**Example:**
```bash
PORTAL_CONFIG="localhost:1111:11111:/:Instance Portal|localhost:8080:18080:/:Jupyter|localhost:7860:17860:/:My App"
```

**Port behavior:**
- When `external_port` ≠ `internal_port`: Caddy reverse proxy makes the app available on the external port with TLS and authentication
- When `external_port` = `internal_port`: The application bypasses proxying (direct access), but tunnel links are still created

The configuration is written to `/etc/portal.yaml` on first boot. You can edit this file at runtime and restart Caddy with `supervisorctl restart caddy`.

### Enabling HTTPS

To enable HTTPS for all proxied applications, set:

```bash
ENABLE_HTTPS=true
```

When enabled:
- Caddy serves applications over HTTPS using certificates at `/etc/instance.crt` and `/etc/instance.key`
- Self-signed certificates are generated automatically during boot
- Install the [Vast.ai Jupyter certificate](https://vast.ai/docs/instance-setup/jupyter#installing-the-tls-certificate) locally to avoid browser warnings

### Authentication

Authentication is enabled by default for all proxied ports. Access methods:

1. **Open Button**: Click "Open" on your instance card—automatically sets an auth cookie
2. **Basic Auth**: Username `vastai`, password is your `OPEN_BUTTON_TOKEN`
3. **Bearer Token**: Include `Authorization: Bearer ${OPEN_BUTTON_TOKEN}` header for API access

**Related variables:**
| Variable | Description |
|----------|-------------|
| `ENABLE_AUTH` | Set to `false` to disable authentication (default: `true`) |
| `AUTH_EXCLUDE` | Comma-separated list of external ports to exclude from auth |
| `WEB_USERNAME` | Custom username for basic auth (default: `vastai`) |
| `WEB_PASSWORD` | Custom password (default: auto-generated or `OPEN_BUTTON_TOKEN`) |

### Cloudflare Tunnels

The Instance Portal automatically creates Cloudflare tunnels for your applications, providing URLs like:
```
https://four-random-words.trycloudflare.com
```

For persistent custom domains, set `CF_TUNNEL_TOKEN` to your Cloudflare tunnel token. Note: Each running instance requires a separate tunnel token.

## AI Agents

Every instance is self-describing, so an AI agent can discover what it offers and how to operate it with no prior knowledge. There are two ways to connect your agent.

### Give your agent a shell (simplest)

Run your coding agent on the instance — SSH in (use the **Connect** button on the instance card for the command) or open a terminal in Jupyter — or point any shell-capable agent at it. It lands in `${WORKSPACE}` (interactive shells) or the home directory (one-shot SSH), where it finds:

- **`AGENTS.md` / `CLAUDE.md`** — an operations guide written for agents (Python environments, services and ports, the auth model, storage/persistence, provisioning, and managing the instance itself). The canonical copy is `/etc/vast_agents/base.md`.
- **`vast-capabilities`** — a command that prints a live, machine-readable JSON manifest of the instance.

Most agents find these on their own. If not, just tell yours to *"read AGENTS.md and run vast-capabilities"*.

### Call the capability API (remote / programmatic agents)

Agents that drive the instance over the network can read the same manifest from the Instance Portal's REST API, at the public address that port `1111` maps to (shown on the instance card, i.e. `VAST_TCP_PORT_1111`).

Remote calls require an auth token, and you need one whose value you know. `OPEN_BUTTON_TOKEN` is always auto-generated by the platform — you cannot set it (a supplied value is overwritten), and it can't be read from outside without SSH. So to authenticate remotely, either:

- **Set `WEB_PASSWORD` at launch** (recommended for automation): pass it as a template environment variable and use that value as the bearer token; or
- **Read the generated token over SSH**: `echo $OPEN_BUTTON_TOKEN` (it is exported to `/etc/environment`).

```bash
TOKEN=<the token you set at launch, or read via SSH>
curl -H "Authorization: Bearer $TOKEN" https://<public-ip>:<mapped-1111-port>/capabilities
```

An agent running *on* the instance needs no token at all — requests to `localhost:11111` bypass the auth edge — so the shell method above is the simplest.

Useful routes:

| Route | Returns |
|-------|---------|
| `GET /capabilities` | Full manifest (tools, environments, hardware, services, provisioning, auth). Add `?include=metrics,packages` for live metrics and package versions. |
| `GET /capabilities/services` | Running/known services with their externally reachable URLs and state |
| `GET /capabilities/endpoints` | OpenAI-compatible `/v1` endpoints (when an inference server is running) |
| `GET /openapi.json` | The full portal REST surface |

## Startup Configuration

### Entrypoint Arguments

The default boot script (`/opt/instance-tools/bin/boot_default.sh`) accepts these arguments:

| Argument | Description |
|----------|-------------|
| `--no-user-keys` | Skip SSH key propagation to the `user` account |
| `--no-export-env` | Don't load `/etc/environment` and `${WORKSPACE}/.env` into the boot shell or users' `.bashrc`. The file is still written at first boot, and Supervisor services still load it |
| `--no-cert-gen` | Skip TLS certificate generation |
| `--no-update-portal` | Don't check for Instance Portal updates |
| `--no-update-vast` | Don't check for Vast CLI updates |
| `--no-activate-pyenv` | Don't activate Python environment in shell |
| `--sync-environment` | Sync Python/Conda environments to workspace volume for persistence |
| `--sync-home` | Sync home directories to workspace |
| `--jupyter-override` | Force Jupyter to start even in non-Jupyter launch modes |
| `--no-force-jupyter` | Don't re-add Jupyter to the portal config in entrypoint mode (no `/.launch`) |
| `--no-agent-banner` | Suppress the AI-agent notice on the SSH banner (sets `ENABLE_AGENT_BANNER=false`) |

**Example** (in Docker run command or template):
```bash
/opt/instance-tools/bin/entrypoint.sh --sync-environment --no-update-portal
```

### Startup Environment Variables

| Variable | Description |
|----------|-------------|
| `BOOT_SCRIPT` | URL to a custom boot script that **replaces** the entire default startup routine |
| `HOTFIX_SCRIPT` | URL to a script that runs very early in boot, before most initialization—use to patch broken containers |
| `PROVISIONING_MANIFEST` | URL or local path to a declarative YAML manifest processed by the [provisioner](ROOT/opt/instance-tools/lib/provisioner/README.md) |
| `PROVISIONING_SCRIPT` | URL to a script that runs after Supervisor starts—use to install packages and configure applications |
| `SERVERLESS` | Set to `true` to skip update checks for faster cold starts |

**Execution order:**
1. `BOOT_SCRIPT` (if set, replaces everything below)
2. `HOTFIX_SCRIPT` (runs first, can modify any part of startup)
3. Normal boot sequence (environment setup, workspace sync, TLS certs, Supervisor)
4. `PROVISIONING_MANIFEST` (runs after Supervisor, declarative setup via provisioner)
5. `PROVISIONING_SCRIPT` (runs after manifest, imperative customizations)

### Template Environment Values Are Literal

At first boot the template's environment variables are written to `/etc/environment`, which login shells, Supervisor services and provisioning scripts all load. They get every value exactly as you wrote it, whatever characters it contains: `;`, `$`, quotes, backticks, `\`, newlines. Nothing is expanded or run, so a generated password like `p4$sW0rd` stays intact. The boot log names any variable whose value contains `$NAME` text, since that is no longer expanded.

Non-interactive SSH commands (`ssh host cmd`, rsync, scp) and `sudo` read the same file without a shell. They get every value right too, with two exceptions: a value is cut at its first `#`, and one that contains a single quote together with `$`, a backtick, `"` or `\`, or a newline or tab, arrives as the quoted text from the file.

To build one value from another (for example `MODEL_DIR=$WORKSPACE/models`), put the line in `${WORKSPACE}/.env`, which is loaded as a shell script after `/etc/environment`, or set it in a provisioning script.

### Custom Boot Scripts

For derivative images, you can add custom scripts to `/etc/vast_boot.d/` to hook into the boot sequence. Scripts are sourced in alphabetical order by filename, so use numeric prefixes to control ordering:

```
/etc/vast_boot.d/
├── 10-prep-env.sh
├── 25-first-boot.sh
├── 35-sync-home-dirs.sh
├── ...
├── 65-supervisor-launch.sh
├── 75-provisioning-manifest.sh  # Provisioning (YAML manifest + legacy script)
├── 80-my-custom-script.sh       # Runs every boot
└── first_boot/
    ├── 05-update-vast.sh        # Runs only on first boot
    └── 20-my-first-boot.sh      # Your first-boot script
```

- **Every boot:** Add scripts directly to `/etc/vast_boot.d/`
- **First boot only:** Add scripts to `/etc/vast_boot.d/first_boot/`

Key ordering points:
- Scripts before `65-*` run before Supervisor starts
- Scripts at `75-*` or later run after Supervisor is running
- First-boot scripts (in `first_boot/`) are sourced at position `25-*`

### Provisioning Manifest (Declarative)

The provisioner lets you define instance setup declaratively in a YAML manifest instead of writing shell scripts. It handles execution order, parallelism, idempotency, and failure recovery automatically.

**Activation:** Set `PROVISIONING_MANIFEST` to a URL or local path, or bake a `/provisioning.yaml` file into your image. If `/provisioning.yaml` exists, it is used automatically — no environment variable needed.

```yaml
version: 1

pip_packages:
  - packages: [torch, torchvision, torchaudio]
    args: "--torch-backend auto"

git_repos:
  - url: https://github.com/comfyanonymous/ComfyUI
    dest: /workspace/ComfyUI
    post_commands:
      - "uv pip install --no-cache --python /venv/main/bin/python -r requirements.txt"

downloads:
  - url: https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0/resolve/main/sd_xl_base_1.0.safetensors
    dest: /workspace/ComfyUI/models/checkpoints/sd_xl_base_1.0.safetensors

services:
  - name: comfyui
    portal_search_term: "ComfyUI"
    workdir: /workspace/ComfyUI
    command: "python main.py --listen 127.0.0.1 --port 18188"
```

The manifest runs at boot step 75 via `75-provisioning-manifest.sh`. The `PROVISIONING_SCRIPT` is also handled by the provisioner (as Phase 9), so both can be used together. On success, `/.provisioning_complete` is touched to skip re-provisioning on subsequent boots.

See the full [Provisioner Reference](ROOT/opt/instance-tools/lib/provisioner/README.md) for all available sections, options, and examples.

### Provisioning Script (Imperative)

For quick customizations without building a new image. When a manifest is also configured, `PROVISIONING_SCRIPT` runs as the final phase (Phase 9) of the provisioner — gaining automatic retries, failure actions, and webhook notifications. See the [Provisioner Reference](ROOT/opt/instance-tools/lib/provisioner/README.md#provisioning_script-phase-9) for details.

```bash
#!/bin/bash
set -eo pipefail

# Activate the main virtual environment
. /venv/main/bin/activate

# Install packages
pip install torch transformers

# Download models
hf download meta-llama/Llama-2-7b-hf --local-dir /workspace/models

# Add a new application to Supervisor (see "Adding Custom Applications" for details)
cat > /etc/supervisor/conf.d/my-app.conf << 'EOF'
[program:my-app]
environment=PROC_NAME="%(program_name)s"
command=/opt/supervisor-scripts/my-app.sh
autostart=true
autorestart=true
stdout_logfile=/dev/stdout
stdout_logfile_maxbytes=0
redirect_stderr=true
EOF

# Reload Supervisor to pick up new config
supervisorctl reread && supervisorctl update
```

## Building a Derived Image (Recommended)

The best way to create a custom image is to extend our pre-built images from DockerHub. This preserves the layer caching benefits—Vast.ai hosts already have our base layers cached, so only your custom layers need to be downloaded.

### Workspace Directory

The contents of `/opt/workspace-internal/` are copied to `$WORKSPACE` (default `/workspace`) on first boot. This happens because:
- `/workspace` may be a volume mount
- Even if not mounted, copying moves content to the uppermost OverlayFS layer, enabling effective use of Vast's copy tools

**For large models:** Don't place large files directly in `/opt/workspace-internal/`. Instead, store them elsewhere (e.g., `/models/`) and create symlinks:

```dockerfile
# Store large model outside workspace-internal
RUN hf download stabilityai/stable-diffusion-xl-base-1.0 --local-dir /models/sdxl-base

# Create symlink in workspace-internal
RUN mkdir -p /opt/workspace-internal/ComfyUI/models/checkpoints && \
    ln -s /models/sdxl-base /opt/workspace-internal/ComfyUI/models/checkpoints/sdxl-base
```

This avoids duplicating large files when they're copied to the workspace volume.

### Example Dockerfile

```dockerfile
# Extend the pre-built image to preserve layer caching benefits
FROM vastai/base-image:cuda-12.8.1-cudnn-devel-ubuntu22.04

# Install Python packages into the main virtual environment
RUN . /venv/main/bin/activate && \
    pip install torch torchvision torchaudio transformers accelerate

# Download a large model to a location outside workspace-internal
RUN . /venv/main/bin/activate && \
    hf download stabilityai/stable-diffusion-xl-base-1.0 --local-dir /models/sdxl-base

# Create symlink so it appears in workspace
RUN mkdir -p /opt/workspace-internal/models && \
    ln -s /models/sdxl-base /opt/workspace-internal/models/sdxl-base

# Add a custom application managed by Supervisor
COPY my-app.conf /etc/supervisor/conf.d/
COPY my-app.sh /opt/supervisor-scripts/
RUN chmod +x /opt/supervisor-scripts/my-app.sh

# Configure Instance Portal to include your app
ENV PORTAL_CONFIG="localhost:1111:11111:/:Instance Portal|localhost:8080:18080:/:Jupyter|localhost:7860:17860:/:My App"
```

### Adding Custom Applications

Supervisor manages all long-running applications. To add your own:

**1. Create a Supervisor config (`my-app.conf`):**

```ini
[program:my-app]
environment=PROC_NAME="%(program_name)s"
command=/opt/supervisor-scripts/my-app.sh
autostart=true
autorestart=true
# IMPORTANT: Log to stdout for Vast.ai logging integration
stdout_logfile=/dev/stdout
stdout_logfile_maxbytes=0
redirect_stderr=true
```

> **Note:** Always configure `stdout_logfile=/dev/stdout` and `redirect_stderr=true`. If you log directly to files, output won't appear in Vast.ai's logging system.

**2. Create a wrapper script (`my-app.sh`):**

```bash
#!/bin/bash

# Import logging utilities for Portal log viewer
utils=/opt/supervisor-scripts/utils
. "${utils}/logging.sh"
. "${utils}/environment.sh"

# Activate the virtual environment
source /venv/main/bin/activate

# Run your application (bind to localhost, Caddy handles external access)
exec python /opt/my-app/main.py --host localhost --port 17860
```

The logging utilities in `/opt/supervisor-scripts/utils/` handle:
- `logging.sh` - Tees output to `/var/log/portal/${PROC_NAME}.log` for the Portal log viewer
- `environment.sh` - Sets up common environment variables
- `exit_portal.sh` - Checks if the app is configured in portal.yaml before starting

### Key Paths

| Path | Purpose |
|------|---------|
| `/venv/main/` | Primary Python virtual environment (Conda-managed) |
| `/workspace/` | Persistent workspace directory |
| `/opt/workspace-internal/` | Contents copied to `/workspace` on first boot |
| `/etc/supervisor/conf.d/` | Supervisor service configurations |
| `/opt/supervisor-scripts/` | Service wrapper scripts |
| `/opt/supervisor-scripts/utils/` | Shared utilities for logging, environment setup |
| `/etc/portal.yaml` | Instance Portal configuration (generated from `PORTAL_CONFIG`) |
| `/var/log/portal/` | Application logs (viewable in Instance Portal) |
| `/etc/instance.crt`, `/etc/instance.key` | TLS certificates |

## Environment Variables Reference

### Instance Portal

| Variable | Description |
|----------|-------------|
| `PORTAL_CONFIG` | Application configuration (see [PORTAL_CONFIG](#portal_config)) |
| `ENABLE_HTTPS` | Enable HTTPS for proxied applications (default: `false`) |
| `ENABLE_AUTH` | Enable authentication (default: `true`) |
| `AUTH_EXCLUDE` | Comma-separated ports to exclude from authentication |
| `WEB_USERNAME` | Basic auth username (default: `vastai`) |
| `WEB_PASSWORD` | Basic auth password (default: `OPEN_BUTTON_TOKEN`) |
| `CF_TUNNEL_TOKEN` | Cloudflare tunnel token for custom domains |

### Startup

| Variable | Description |
|----------|-------------|
| `BOOT_SCRIPT` | URL to custom boot script (replaces default startup) |
| `HOTFIX_SCRIPT` | URL to early-run patch script |
| `PROVISIONING_MANIFEST` | URL or local path to a declarative YAML [provisioning manifest](ROOT/opt/instance-tools/lib/provisioner/README.md) |
| `PROVISIONING_SCRIPT` | URL to post-Supervisor setup script |
| `SERVERLESS` | Set to `true` for faster cold starts |

### Applications

| Variable | Description |
|----------|-------------|
| `TENSORBOARD_LOG_DIR` | Tensorboard log directory (default: `/workspace`) |

### Logging

| Variable | Description |
|----------|-------------|
| `DISABLE_PTY` | Set to `true` to disable PTY wrapping (unbuffer) for all supervisor scripts |

## Building From Source (Not Recommended)

> **Note:** Building from source creates new image layers that won't be cached on Vast.ai hosts. For most use cases, [extending our pre-built images](#building-a-derived-image-recommended) is faster and more efficient.

If you need to modify the base image itself (not just add layers on top), you can build from source:

```bash
git clone https://github.com/vast-ai/base-image
cd base-image

# Build a specific variant
docker buildx build \
    --build-arg BASE_IMAGE=nvidia/cuda:12.8.1-cudnn-devel-ubuntu22.04 \
    --build-arg PYTHON_VERSION=3.11 \
    -t my-base-image .

# Or use the build script for all variants
./build.sh --filter cuda-12.8 --dry-run  # Preview what would be built
./build.sh --filter cuda-12.8            # Build CUDA 12.8 variants
./build.sh --list                        # Show all available configurations
```

## Third-Party Licenses

Most derivative and external images ship a `/LICENSES.md` file at the
filesystem root that lists the vendor application(s) bundled in that image,
their license types, upstream repositories, and (where known) the location of
the corresponding license files inside the container. See the "Licenses"
section in each image's README for a per-image summary.

## License

See [LICENSE.md](LICENSE.md) for details.
