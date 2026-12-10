ARG VLLM_BASE=vllm/vllm-openai:v0.13.0
ARG VAST_BASE=vastai/base-image:stock-ubuntu24.04-py312-2026-11-20

FROM ${VAST_BASE} AS vast_base_image
FROM ${VLLM_BASE} AS vllm_build

# Maintainer details
LABEL org.opencontainers.image.source="https://github.com/vastai/"
LABEL org.opencontainers.image.description="vLLM image suitable for Vast.ai."
LABEL maintainer="Vast.ai Inc <contact@vast.ai>"

### Convert non-Vast image to more closely resemble images derived from vastai/base-image ###
SHELL ["/bin/bash", "-c"]
ENV DATA_DIRECTORY=/workspace
ENV WORKSPACE=/workspace
ENV PIP_BREAK_SYSTEM_PACKAGES=1
ENV DEBIAN_FRONTEND=noninteractive
ENV PYTHONUNBUFFERED=1
ENV TCLLIBPATH=/usr/lib/tcltk/default
ENV PATH=/opt/instance-tools/bin:/opt/sys-venv/shim:${PATH}
# uv hardlinks break volume sync; force copy (matches vastai/base-image)
ENV UV_LINK_MODE=copy
WORKDIR /

COPY --from=base_image_source /ROOT /
COPY --from=base_image_source /portal-aio /opt/portal-aio
COPY --from=vast_base_image /opt/portal-aio/caddy_manager/caddy /opt/portal-aio/caddy_manager/caddy
# The engine's interpreter and the modules that prove it: /venv/main mirrors it (ADR 0048).
ENV VAST_ENGINE_PYTHON=/usr/bin/python3
ENV VAST_ENGINE_IMPORT="vllm"
COPY --from=base_image_source tools/convert-non-vast-image.sh /tmp/convert-non-vast-image.sh

ARG TARGETARCH
RUN \
    set -euo pipefail && \
    chmod +x /tmp/convert-non-vast-image.sh && \
    /tmp/convert-non-vast-image.sh && \
    rm /tmp/convert-non-vast-image.sh

### Begin vLLM specific configuration ###

# Install Model UI (lightweight web interface) — chat only by default
ENV MODEL_UI_CHAT_CAPS=all
# Inference test endpoint: chat (default), none (skip).
# Override for non-chat models (e.g. embeddings, rerankers).
ENV VLLM_TEST_ENDPOINT=chat
COPY --from=base_image_source tools/model-ui /opt/model-ui
RUN uv venv /opt/model-ui/venv && \
    uv pip install --python /opt/model-ui/venv/bin/python --no-cache-dir -r /opt/model-ui/requirements.txt

# Copy Supervisor configuration and startup scripts
COPY ./ROOT /

# Register Jupyter kernels (ipykernel installed into /venv/main by convert-non-vast-image.sh)
RUN /venv/main/bin/python -m ipykernel install --name "python3" --display-name "Python 3 (ipykernel)" && \
    /venv/main/bin/python -m ipykernel install --name "vllm" --display-name "vLLM"

# Use familiar workspace
RUN \
    set -euo pipefail && \
    mv /vllm-workspace /opt/workspace-internal

# Add Ray dashboard, into /venv/main: a --system install would bypass its mirror (ADR 0048).
# Constrained to what /venv/main already has, so the resolver picks a ray that fits this
# engine instead of replacing the engine's packages (venv-mirror verify fails the build
# if it does). Direct-URL entries such as the engine's own wheel are not constraints.
#
# Ray is held below 2.61 (L132). Ray 2.61 turns token authentication on by default,
# and `ray start --head` in ray.sh then refuses to start for want of a token, so the
# engine never comes up. The pin keeps Ray 2.60 behaviour until the authentication
# and exposure decision is made in a security review (ADR 0071). Do not lift it
# without deciding how the head and the in-container vLLM client get a token, or an
# explicit, reviewed opt-out. The spec is quoted: unquoted, the shell reads `<` as a
# redirect. The check after the install is the real gate: it reads the Ray that is
# installed, however it arrived (the engine's own, a dependency, this install), and
# fails the build at 2.61 or later.
RUN \
    set -euo pipefail && \
    uv pip freeze --python /venv/main/bin/python | grep -v -E ' @ |^-e ' > /tmp/engine-constraints.txt && \
    uv pip install --python /venv/main/bin/python --no-cache-dir --constraint /tmp/engine-constraints.txt "ray[default]<2.61" && \
    /venv/main/bin/python -c "import re, sys, ray; v = ray.__version__; sys.exit(0 if tuple(map(int, re.match(r'(\d+)\.(\d+)', v).groups())) < (2, 61) else 'ray ' + v + ' is 2.61 or later; see ADR 0071')" && \
    rm /tmp/engine-constraints.txt

# vLLM keeps audio decoding behind an optional extra and the upstream image does not
# install it, so /v1/audio/transcriptions and /v1/audio/translations -- routes vLLM
# registers regardless -- answer 400 for every request. The installer reads the extra
# from the engine's own metadata (its members differ by vLLM version) and then imports
# every package, because installing is not resolving. See the script for the detail.
COPY --from=base_image_source tools/install-vllm-audio-extras.sh /tmp/install-vllm-audio-extras.sh
RUN \
    set -euo pipefail && \
    chmod +x /tmp/install-vllm-audio-extras.sh && \
    /tmp/install-vllm-audio-extras.sh && \
    rm /tmp/install-vllm-audio-extras.sh

# Fix vllm shebang so it runs through the venv Python, allowing users to
# install/upgrade dependencies (e.g. transformers) into /venv/main and have
# vllm pick them up.  Also enables volume sync of the environment.
RUN sed -i '1s|#!/usr/bin/python3|#!/venv/main/bin/python|' /usr/local/bin/vllm

# Serverless (autoscaler) PyWorker defaults, overridable by the launch template
# (docker -e / template env: wins over image ENV). No-op on-demand: pyworker.sh runs the
# worker only when SERVERLESS=true. BACKEND=vllm selects workers/vllm — a thin adapter
# over the shared OpenAI-compatible core in workers/openai/core.py — now that the
# per-engine split has landed upstream. `openai` remains a backwards-compatible alias
# that imports the same module, so this could say either; `vllm` is the honest name and
# matches what sglang and llama.cpp bake, rather than leaving one image on the legacy
# alias. The cost of the choice is that this image now REQUIRES a pyworker containing the
# split — which is always true, because pyworker.sh fetches main at every boot, and is
# only a consideration if that split were ever reverted.
#
# MODEL_LOAD_LOG_MSG is the log line the worker waits on to mark the model loaded. It was
# inert until the split — the old worker had it as a Python constant — and core.py now
# reads it via os.environ. It can change between engine versions, and the image is the
# only layer version-locked to the engine build, so the image owns it.
ENV BACKEND=vllm
ENV MODEL_LOAD_LOG_MSG="Application startup complete."

# MODEL_LOG is baked rather than left to the worker's default, and the value is this
# image's own: /var/log/portal/<program>.log, where <program> is the supervisor program
# that runs the engine (ROOT/opt/supervisor-scripts/utils/logging.sh derives the path
# from PROC_NAME, which supervisord sets to %(program_name)s).
#
# The default resolves to the same file TODAY, by coincidence rather than contract:
# workers/{engine} in the pyworker repo hardcodes a filename that happens to match this
# image's program name. vllm-omni is where that ran out -- its program is `vllm-omni`
# while it runs BACKEND=vllm, so the worker tailed a file the image never writes, bound
# :3000 and never benchmarked, on three hosts in a row. Renaming a program here would do
# the same to this image, silently and only under serverless. Baking the value makes the
# image own the fact it is the only layer that knows (L098).
ENV MODEL_LOG=/var/log/portal/vllm.log

# Reserve the serverless worker port (WORKER_PORT default 3000). EXPOSE makes Vast map
# it, so VAST_TCP_PORT_3000 is set for the worker's self-report with NO template
# port entry. Only on these serverless images (not base-inherited); unbound and harmless
# on-demand (the worker binds 3000 only under SERVERLESS=true). 3000 stays reserved for the worker.
EXPOSE 3000

# Defend against environment clashes when syncing to volume
RUN venv-mirror verify --build --engine-import "${VAST_ENGINE_IMPORT}" && env-hash > /.env_hash

ENTRYPOINT ["/opt/instance-tools/bin/entrypoint.sh"]
CMD []
