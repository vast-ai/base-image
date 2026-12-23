# AIO_BASE carries NO default ON PURPOSE, for the reason ADR 0018 records for
# LLAMA_CPP_VERSION: a default here is a SECOND source of truth for the same fact,
# and it silently loses. The workflow always passes --build-arg AIO_BASE (from its
# `AIO_BASE` input, falling back to `DEFAULT_AIO_BASE`), so the value baked here was
# only ever consulted by a plain `docker build` -- where it pointed at
# <staging-ns>/aio-studio:base-2026-04-01, a tag from a base build that FAILED, in the
# STAGING namespace, four and a half months stale. That is worse than no default: it
# builds, and it builds on the wrong thing. Fail loudly instead.
#
# The base is a SEPARATE image on purpose and stays that way: it is large, Vast hosts
# cache its layers, and an app-layer update is then a small delta rather than a full
# re-pull. Folding it into this Dockerfile would defeat that.
ARG AIO_BASE

FROM ${AIO_BASE}

# Guard the ARG at the top of the build rather than letting a missing value surface as
# a confusing failure deep in an app install. `FROM ${AIO_BASE}` with an empty ARG is
# itself an error, so this mainly catches a value that resolved to something unusable.
#
# THE VENVS ARE THE REAL CONTRACT. `create_app_venv <app> <base>` resolves /venv/$base,
# so a base that does not carry every venv the apps below ask for fails partway through
# a multi-hour build with an error that names uv, not the base. The list is asserted
# here, once, against what this file actually uses:
#
#   main         comfyui, forge, unsloth, ace-step
#   torch-2.7.1  ostris, wan2gp, whisper
#   torch-2.9.1  voicebox
#
# This is also what pins the base to the RIGHT multi-torch family. vastai/pytorch
# publishes several (multi-210-291-271, multi-2130-2121, multi-2130-2121-2110); only
# the first carries 2.9.1 and 2.7.1, so "upgrade to the newest multi base" would remove
# four apps' torch and is caught here rather than in the app layer.
RUN set -euo pipefail && \
    missing=""; \
    for v in main torch-2.7.1 torch-2.9.1; do \
        [ -x "/venv/$v/bin/python" ] || missing="$missing $v"; \
    done; \
    if [ -n "$missing" ]; then \
        echo "FATAL: AIO_BASE lacks the venv(s):$missing"; \
        echo "  present: $(ls -1 /venv 2>/dev/null | tr '\n' ' ')"; \
        echo "  this base is not built on the multi-210-291-271 pytorch family"; \
        exit 1; \
    fi; \
    echo "base venv contract OK: $(ls -1 /venv | tr '\n' ' ')"

# Maintainer details
LABEL org.opencontainers.image.source="https://github.com/vastai/"
LABEL org.opencontainers.image.description="AIO Studio image suitable for Vast.ai."
LABEL maintainer="Vast.ai Inc <contact@vast.ai>"

# xformers, sageattention, and onnxruntime-gpu ship amd64-only artifacts
# (xformers/sageattention CUDA wheels are manylinux_x86_64-only; onnxruntime-gpu
# has no aarch64 wheels at any version). The RUN blocks below use
# `dpkg --print-architecture` rather than ${TARGETARCH:-amd64} so that
# builds without buildx (no auto-injected TARGETARCH) detect the actual
# container arch instead of silently mis-selecting amd64. The Blender
# install handles both arches by selecting the linux-x64 vs linux-arm64
# artifact via the same arch detection. Mirrors the amd64_only pattern
# used by the pytorch base's torch-companions.json.

# ---------- ComfyUI ----------
ARG COMFYUI_REPO=https://github.com/Comfy-Org/ComfyUI
ARG COMFYUI_REF=v0.18.2
RUN \
    set -euo pipefail && \
    create_app_venv comfyui main && \
    . /venv/comfyui/bin/activate && \
    if [[ "$(dpkg --print-architecture)" == "amd64" ]]; then \
        # xformers 0.0.36 needs mslk, which has no build for this torch.
        uv pip install --no-cache-dir 'xformers<0.0.36' sageattention==1.0.6 --torch-backend "${PYTORCH_BACKEND}"; \
    fi && \
    # onnxruntime-gpu (and insightface, which uses it for face detection/swap)
    # has no aarch64 wheels at any version. Gate the same way as xformers so
    # arm64 builds skip these — those extensions just won't be available
    # there, the rest of ComfyUI still works.
    if [[ "$(dpkg --print-architecture)" == "amd64" ]]; then \
        uv pip install --no-cache-dir onnxruntime-gpu insightface; \
    fi && \
    cd /opt/workspace-internal/ && \
    git clone "${COMFYUI_REPO}" ComfyUI && \
    cd ComfyUI && \
    git checkout "${COMFYUI_REF}" && \
    uv pip install --no-cache-dir -r requirements.txt && \
    # Model symlink
    cd models && ln -s checkpoints ckpt && \
    # Install critical custom nodes
    cd /opt/workspace-internal/ComfyUI/custom_nodes && \
    git clone https://github.com/Comfy-Org/ComfyUI-Manager.git && \
    uv pip install --no-cache-dir -r ComfyUI-Manager/requirements.txt && \
    git clone https://github.com/SethRobinson/comfyui-workflow-to-api-converter-endpoint && \
    # Quick startup test in CPU mode
    cd /opt/workspace-internal/ComfyUI && \
    LD_PRELOAD=libtcmalloc_minimal.so.4 \
        python main.py \
            --cpu \
            --listen 127.0.0.1 \
            --port 11404 \
            --disable-auto-launch \
            --quick-test-for-ci && \
    mkdir -p user/default/ComfyUI-Manager/components

ENV COMFYUI_ARGS="--disable-auto-launch --enable-cors-header --port 18188"

# ---------- SD Forge (classic) ----------
ARG FORGE_REPO=https://github.com/Haoming02/sd-webui-forge-classic
ARG FORGE_REF=f357202
RUN \
    set -euo pipefail && \
    create_app_venv forge main && \
    . /venv/forge/bin/activate && \
    if [[ "$(dpkg --print-architecture)" == "amd64" ]]; then \
        # xformers 0.0.36 needs mslk, which has no build for this torch.
        uv pip install --no-cache-dir 'xformers<0.0.36' sageattention==1.0.6 --torch-backend "${PYTORCH_BACKEND}"; \
    fi && \
    cd /opt/workspace-internal/ && \
    git clone "${FORGE_REPO}" stable-diffusion-webui-forge && \
    cd stable-diffusion-webui-forge && \
    git checkout "${FORGE_REF}" && \
    # Patch neo's interactive version check
    sed -i 's/    launch_utils.verify_version()/#    launch_utils.verify_version()  # bypassed for Docker/' launch.py && \
    # Pin setuptools<78 for legacy CLIP compatibility
    echo 'setuptools<78' > /tmp/pip-constraint.txt && \
    export PIP_CONSTRAINT=/tmp/pip-constraint.txt && \
    forge_req="$([[ -f requirements_versions.txt ]] && echo requirements_versions.txt || echo requirements.txt)" && \
    # OpenCV must be the HEADLESS build. The GUI wheel bundles Qt — opencv-python
    # 5.0.0.93 ships a `cv2/qt/` plugin tree (29 Qt/xcb entries; the headless wheel of
    # the same version ships none) — and in a container with no X server loading it
    # aborts the process: `Could not load the Qt platform plugin "xcb"`, then `Aborted`.
    # Forge itself survives, so supervisord keeps reporting RUNNING while whichever
    # subprocess touched cv2 is gone.
    #
    # Rewrite the PIN, do not swap the installed package afterwards. `requirements_met()`
    # resolves every pinned name through `importlib.metadata.version()`, so an uninstalled
    # `opencv-python` raises, the check returns False, and Forge reinstalls the WHOLE
    # requirements file — non-headless opencv included — on every container start. Editing
    # the file means the GUI wheel is never fetched and the boot-time check stays satisfied.
    # Same version, only the distribution name changes; headless builds exist for every
    # version the variants pin (4.8.1.78, 5.0.0.93, 4.11.0.86 all verified on PyPI).
    # Any specifier form, not just `==`: a variant that moved to `opencv-python>=4.8`
    # would otherwise keep the GUI pin, and the sweep below would then uninstall a package
    # the requirements file still names — reopening the boot-time reinstall path silently.
    # An `==` pin is RELAXED to `>=` with a same-major ceiling, not renamed in place.
    # classic pins `opencv-python==4.8.1.78` while its own `albumentations==1.4.3` requires
    # `opencv-python-headless>=4.9.0`. Under the old names those coexisted as two distinct
    # distributions — which is precisely why a GUI wheel was present to abort — so renaming
    # the pin to `opencv-python-headless==4.8.1.78` collided head-on with that floor and
    # the resolver gave up (ResolutionImpossible, measured). Upstream's exact version was
    # already contradicted inside its own requirements file; the floor is the part worth
    # keeping. `<MAJOR.9999` stops the relaxation drifting into the next major on its own.
    sed -i -E \
        -e 's/^(opencv[-_](contrib[-_])?python)([-_]headless)?[[:space:]]*==[[:space:]]*([0-9]+)((\.[0-9]+)*)/\1-headless>=\4\5,<\4.9999/' \
        -e 's/^(opencv[-_](contrib[-_])?python)([-_]headless)?([[:space:]]*[<>~!])/\1-headless\4/' \
        -e 's/^(opencv[-_](contrib[-_])?python)([-_]headless)?[[:space:]]*$/\1-headless/' \
        "$forge_req" && \
    uv pip install --no-cache-dir -r "$forge_req" && \
    # This image tracks the Haoming02 line, which pins opencv, but the pin rewrite has
    # nothing to bite on where a variant takes opencv transitively. Sweep what landed.
    # Safe to uninstall precisely BECAUSE it is not in the requirements file: nothing at
    # boot resolves its metadata, so this cannot trigger the reinstall described above.
    for _cv in opencv-python opencv-contrib-python; do \
        _cvv="$(python -c "import importlib.metadata as m; print(m.version('${_cv}'))" 2>/dev/null || true)" && \
        [[ -n "${_cvv}" ]] || continue; \
        echo "Replacing transitively-installed ${_cv}==${_cvv} with the headless build" && \
        uv pip uninstall "${_cv}" && \
        uv pip install --no-cache-dir "${_cv}-headless==${_cvv}" || exit 1; \
    done && \
    # PROVE IT ON THE ARTIFACT. A headless install that resolved back to the GUI wheel
    # through some later dependency is invisible until a subprocess aborts at runtime, so
    # ask the installed cv2 what it actually is rather than trusting the install lines.
    python -c "import cv2, pathlib, sys; d = pathlib.Path(cv2.__file__).parent; sys.exit('FATAL: cv2 ships a Qt plugin tree at ' + str(d / 'qt') + ' — the GUI build aborts in a headless container (L090, ADR 0037)') if (d / 'qt').exists() else print('cv2 is headless:', cv2.__version__)" && \
    grep -qiE '^opencv[-_](contrib[-_])?python([[:space:]]*[=<>~!]|[[:space:]]*$)' "$forge_req" && \
        { echo "FATAL: $forge_req still pins a non-headless opencv — Forge would reinstall it on every container start (L090, ADR 0037)"; exit 1; } || true && \
    # Quick startup test in CPU mode
    LD_PRELOAD=libtcmalloc_minimal.so.4 \
        python launch.py \
            --use-cpu all \
            --skip-torch-cuda-test \
            --skip-python-version-check \
            --no-download-sd-model \
            --do-not-download-clip \
            --no-half \
            --port 11404 \
            --exit

# ---------- Shared models: Forge -> ComfyUI (relative symlinks survive workspace sync) ----------
RUN \
    set -euo pipefail && \
    cd /opt/workspace-internal/stable-diffusion-webui-forge && \
    rm -rf models/Stable-diffusion && \
    ln -s ../../ComfyUI/models/checkpoints models/Stable-diffusion && \
    rm -rf models/Lora && \
    ln -s ../../ComfyUI/models/loras models/Lora && \
    rm -rf models/VAE && \
    ln -s ../../ComfyUI/models/vae models/VAE && \
    rm -rf models/ControlNet && \
    ln -s ../../ComfyUI/models/controlnet models/ControlNet && \
    rm -rf embeddings && \
    ln -s ../ComfyUI/models/embeddings embeddings && \
    rm -rf models/ESRGAN && \
    ln -s ../../ComfyUI/models/upscale_models models/ESRGAN

# ---------- Voicebox (base: torch-2.9.1 — flash-attn wheel requires 2.9) ----------
ARG VOICEBOX_REPO=https://github.com/jamiepine/voicebox
ARG VOICEBOX_REF=v0.3.0
RUN \
    set -euo pipefail && \
    create_app_venv voicebox torch-2.9.1 && \
    . /venv/voicebox/bin/activate && \
    torch_versions_pre="$({ uv pip list --format=freeze 2>/dev/null | grep -E '^(torch|torchvision|torchaudio|torchcodec)==' || :; } | sort)" && \
    { [[ "$torch_versions_pre" == *"torch=="* ]] || { echo "FATAL: no torch seen in /venv/voicebox"; exit 1; }; } && \
    printf '%s\n' "$torch_versions_pre" > /tmp/voicebox-torch-constraints.txt && \
    cd /opt/ && \
    git clone "${VOICEBOX_REPO}" voicebox && \
    cd voicebox && \
    git checkout "${VOICEBOX_REF}" && \
    cd backend && \
    sed -i -E '/^(torch|torchvision|torchaudio|torchcodec)([[:space:]]|[<>=!]|$)/d' requirements.txt && \
    uv pip install --no-cache-dir -c /tmp/voicebox-torch-constraints.txt -r requirements.txt && \
    uv pip install --no-cache-dir --no-deps chatterbox-tts && \
    uv pip install --no-cache-dir --no-deps hume-tada && \
    torch_versions_post="$({ uv pip list --format=freeze 2>/dev/null | grep -E '^(torch|torchvision|torchaudio|torchcodec)==' || :; } | sort)" && \
    { [[ "$torch_versions_pre" = "$torch_versions_post" ]] || { echo "torch ecosystem version drift:"; diff <(echo "$torch_versions_pre") <(echo "$torch_versions_post"); exit 1; }; } && \
    /venv/voicebox/bin/python -c "import torchaudio" && \
    # Build web frontend
    cd /opt/voicebox && \
    . /opt/nvm/nvm.sh && \
    npm install -g bun && \
    sed -i "s#'http://localhost:17493'#window.location.origin#g" web/src/platform/lifecycle.ts && \
    sed -i "s#'http://127.0.0.1:17493'#window.location.origin#g" app/src/stores/serverStore.ts && \
    sed -i '/"tauri"/d; /"landing"/d' package.json && \
    sed -i -z 's/,\n  ]/\n  ]/' package.json && \
    bun install --no-save && \
    cd web && bunx --bun vite build && \
    cp -r dist ../frontend

ENV VOICEBOX_ARGS="--host 127.0.0.1 --port 17493"

# ---------- Ostris AI Toolkit (base: torch-2.7.1) ----------
ARG AI_TOOLKIT_REPO=https://github.com/ostris/ai-toolkit
ARG AI_TOOLKIT_REF=dcb7f46
RUN \
    set -euo pipefail && \
    create_app_venv ostris torch-2.7.1 && \
    . /venv/ostris/bin/activate && \
    . /opt/nvm/nvm.sh && \
    cd /opt/workspace-internal && \
    git clone "${AI_TOOLKIT_REPO}" && \
    cd $(basename ${AI_TOOLKIT_REPO}) && \
    git checkout "${AI_TOOLKIT_REF}" && \
    uv pip install --no-cache-dir timm==1.0.22 && \
    uv pip install --no-cache-dir -r requirements.txt && \
    cd ui && \
    # AI Toolkit's UI binds EVERY interface. On the current tree `cron/fileServer.ts`
    # ends in `server.listen(publicPort)` with no host argument, which is 0.0.0.0; the
    # older shape launches `next start --port 8675`, equally wide. Note the same file
    # already pins its INTERNAL Next.js upstream with `--hostname 127.0.0.1` — only the
    # public half is exposed. Everything here sits behind Caddy, so the public listener
    # belongs on loopback (L091).
    #
    # Detect the shape rather than assume it, and make an unrecognised one FATAL. The
    # standalone image resolves the upstream ref in CI; this one is pinned for now
    # (AI_TOOLKIT_PIN in its workflow) but returns to HEAD later, so neither is anchored
    # to a known shape. The ARG default below is a local-build fallback that CI never
    # uses; it is stale enough to describe a DIFFERENT launch shape, which is precisely
    # why the shape must be read from the tree rather than inferred from the ref. A sed
    # that silently matched nothing would ship the public bind, which is the failure this
    # guard exists to prevent.
    #
    # Patched BEFORE `npm run build`, because tsc compiles cron/*.ts into dist/cron/.
    if [ -f cron/fileServer.ts ]; then \
        sed -i -E "s/server\.listen\(publicPort\)/server.listen(publicPort, '127.0.0.1')/" cron/fileServer.ts && \
        grep -qE "listen\(publicPort, ['\"]127\.0\.0\.1['\"]\)" cron/fileServer.ts || \
            { echo "FATAL: fileServer.ts public listen could not be pinned to 127.0.0.1 loopback — upstream changed shape (L091)"; exit 1; }; \
    elif grep -q 'next start' package.json; then \
        grep -q 'next start --hostname 127.0.0.1' package.json || \
            sed -i -E 's/next start/next start --hostname 127.0.0.1/' package.json; \
        grep -q 'next start --hostname 127.0.0.1' package.json || \
            { echo "FATAL: next start could not be pinned to 127.0.0.1 loopback (L091)"; exit 1; }; \
    else \
        echo "FATAL: unrecognised AI Toolkit UI launch shape at ${AI_TOOLKIT_REF} — refusing to ship a bind we cannot pin to loopback (L091)"; exit 1; \
    fi && \
    npm install && \
    npm run update_db && \
    npm run build

# ---------- Wan2GP (base: torch-2.7.1) ----------
ARG WAN2GP_REPO=https://github.com/deepbeepmeep/WanGP
ARG WAN2GP_REF=8675eab
RUN \
    set -euo pipefail && \
    create_app_venv wan2gp torch-2.7.1 && \
    . /venv/wan2gp/bin/activate && \
    cd /opt/workspace-internal/ && \
    git clone "${WAN2GP_REPO}" Wan2GP && \
    cd Wan2GP && \
    git checkout "${WAN2GP_REF}" && \
    uv pip install --no-cache-dir -r requirements.txt

# ---------- Unsloth Studio (base: main/torch2.10) ----------
# llama.cpp comes from the Unsloth fork's PREBUILT portable bundle, matching the
# standalone unsloth-studio image (ADR 0018). This image bundles the same application,
# so it should install it the same way — and until 2026-09-03 it did not: the standalone
# moved to the prebuilt bundle while this file kept source-compiling, which is exactly
# the drift that makes a bundled copy worse than the thing it copies.
#
# What the source build cost here, identically to the standalone: a 20-40 minute CUDA
# compile on every image build; a FABRICATED nvidia-smi stub, because setup.sh gates
# -DGGML_CUDA=ON on a runtime GPU probe `docker build` cannot satisfy and without it
# silently produced a CPU-only binary (ADR 0016); and a hand-pinned arch list
# (80;86;89;90;100;120) with NO sm_75, so Turing had no kernel image at all.
#
# LLAMA_CPP_VERSION carries no default ON PURPOSE, for the reason ADR 0018 records: it
# is RESOLVED from the publisher in CI (check-github-release against unslothai/llama.cpp)
# and passed in, so a default here would be a second, silently-stale source of truth.
ARG LLAMA_CPP_VERSION
ARG LLAMA_BUNDLE=cuda12-portable
ENV LLAMA_CPP_RELEASE=${LLAMA_CPP_VERSION}
RUN \
    set -euo pipefail && \
    [[ -n "${LLAMA_CPP_VERSION}" ]] || { echo "Must specify LLAMA_CPP_VERSION"; exit 1; } && \
    case "$(dpkg --print-architecture)" in \
        amd64) arch_slug=x64 ;; \
        *) echo "aio-studio is amd64-only; got $(dpkg --print-architecture)"; exit 1 ;; \
    esac && \
    package_name="app-${LLAMA_CPP_VERSION}-linux-${arch_slug}-${LLAMA_BUNDLE}.tar.gz" && \
    base_url="https://github.com/unslothai/llama.cpp/releases/download/${LLAMA_CPP_VERSION}" && \
    mkdir -p /opt/llama-cpp/build/bin /tmp/llama-dl && \
    wget -O "/tmp/llama-dl/${package_name}" "${base_url}/${package_name}" && \
    wget -O /tmp/llama-dl/sha256.json "${base_url}/llama-prebuilt-sha256.json" && \
    python3 -c "\
import json,hashlib,sys;\
name=sys.argv[1];\
m=json.load(open('/tmp/llama-dl/sha256.json')).get('artifacts',{});\
e=m.get(name) or sys.exit('no sha256 entry for '+name+' in llama-prebuilt-sha256.json');\
want=e.get('sha256') or sys.exit('empty sha256 entry for '+name);\
h=hashlib.sha256(open('/tmp/llama-dl/'+name,'rb').read()).hexdigest();\
sys.exit(0) if h==want else sys.exit('sha256 mismatch for '+name+': got '+h+' want '+want)\
" "${package_name}" && \
    python3 -c "\
import sys, tarfile;\
src, dest = sys.argv[1], sys.argv[2];\
tarfile.open(src).extractall(dest, filter='data')" \
        "/tmp/llama-dl/${package_name}" /opt/llama-cpp && \
    rm -rf /tmp/llama-dl && \
    # EXTRACT FLAT, THEN MIRROR INTO build/bin. The bundle IS flat, and its two
    # consumers disagree about where the binaries live:
    #
    #   studio setup.sh              expects a source-tree shape, build/bin/
    #   unsloth_zoo check_llama_cpp  searches ONLY the folder ROOT on Linux
    #                                (search_dirs = [llama_cpp_folder]; build/bin is
    #                                consulted on Windows and nowhere else)
    #
    # ADR 0018 extracted into build/bin/ for the first and left the root holding two
    # marker files. That satisfied the installer and broke the exporter: on 2026-09-04 a
    # GGUF export found no llama-quantize at the root, concluded llama.cpp was missing,
    # and installed its OWN prebuilt — which resolved to the CPU bundle and was laid over
    # the root, leaving the image with two llama.cpp installs and a 24-byte
    # llama-quantize stub. Inference kept using build/bin and stayed on the GPU, which is
    # why the downgrade stayed invisible until an export was attempted, long after every
    # build assertion and QA cell had passed.
    #
    # Root is now the real install, matching the bundle's own shape, so the exporter finds
    # it and never reinstalls. build/bin is populated by HARDLINK — same inodes, so no
    # second copy of a 350 MB backend — and setup.sh's expected shape is intact.
    #
    # WHY HARDLINKS ARE SAFE HERE, given they cannot cross a filesystem:
    #
    #  1. Both ends are inside /opt/llama-cpp, created and linked in THIS single RUN
    #     layer. There is no mount boundary between a directory and its own child, so
    #     EXDEV is not reachable at build time.
    #
    #  2. $WORKSPACE — which IS a volume on many instances — never receives these files.
    #     The boot sync (36-sync-workspace.sh) copies /opt/workspace-internal with
    #     `cp -ru`, and the llama.cpp entry there is a SYMLINK to /opt/llama-cpp, not a
    #     copy of it. `cp -ru` preserves symlinks rather than dereferencing them, so the
    #     volume gets a 14-byte link and the binaries stay in the image. Verified on a
    #     live instance 2026-09-04:
    #         /workspace/unsloth/llama.cpp -> /opt/llama-cpp
    #     So no hardlink is ever copied ACROSS the image/volume boundary, and mounting a
    #     volume at $WORKSPACE cannot split the linked pair or duplicate the 350 MB.
    #
    #  3. `find -exec` does NOT propagate the exit status of the command it runs — a
    #     failing `ln` would leave find returning 0 and the build continuing. That is why
    #     the build/bin assertions below are separate and explicit: they are what turns a
    #     silently-missing mirror into a failed build.
    #  4. `cp -al`, not `find -type f -exec ln`. The first attempt used the latter and
    #     the build failed on `llama-server does not execute`: the binaries carry
    #     RUNPATH=$ORIGIN, so they resolve libraries NEXT TO THEMSELVES, and `-type f`
    #     silently skipped the five versioned .so SYMLINKS (libggml.so.0 ->
    #     libggml.so.0.22.0 and friends). The mirror had 56 regular files and none of the
    #     links, so ldd reported five `not found` and the binary would not start from
    #     build/bin. `cp -al` hardlinks regular files AND recreates symlinks as symlinks,
    #     which is what $ORIGIN resolution needs. The bundle ships its own `build/`, so
    #     that entry is excluded rather than recursed into.
    mkdir -p /opt/llama-cpp/build/bin && \
    find /opt/llama-cpp -maxdepth 1 -mindepth 1 ! -name build \
        -exec cp -al -t /opt/llama-cpp/build/bin/ {} + && \
    # THE CUDA BUNDLE IS BINARIES ONLY — no convert_hf_to_gguf.py, no gguf-py (verified
    # against the real artifact: zero .py files). check_llama_cpp requires a quantizer AND
    # a converter, so with the bundle alone it can never pass, whatever the layout, and the
    # exporter reinstalls every time. That is what actually happened on 2026-09-04: the
    # reinstall resolved to the -cpu bundle (which DOES carry the converter) and laid it
    # over our tree.
    #
    # So take the converter from the SAME source tag the binaries were built from, rather
    # than letting the studio fetch a whole second bundle to get it. Pure Python, no build,
    # and pinned to ${LLAMA_CPP_VERSION} so the two halves cannot drift apart.
    _src="https://raw.githubusercontent.com/unslothai/llama.cpp/${LLAMA_CPP_VERSION}" && \
    wget -qO /opt/llama-cpp/convert_hf_to_gguf.py "${_src}/convert_hf_to_gguf.py" && \
    # The converter is NOT self-contained. At b10715-mix-86bd2d3 upstream refactored it
    # into a 307-line CLI wrapper over a sibling `conversion/` package (89 modules, one
    # per architecture family), so the script alone imports nothing and GGUF export dies
    # with `ModuleNotFoundError: No module named 'conversion'`. Both subtrees come from
    # the SAME tarball as the converter, so all three halves are pinned together.
    #
    # `conversion` is imported unqualified, so it must be a SIBLING of the script: Python
    # puts the script's own directory on sys.path, and the studio runs the converter from
    # this folder (unsloth_zoo writes its patched copy in beside it). gguf-py is different
    # - the script inserts that one itself, relative to __file__.
    wget -qO /tmp/llama-src.tar.gz \
        "https://codeload.github.com/unslothai/llama.cpp/tar.gz/refs/tags/${LLAMA_CPP_VERSION}" && \
    for _sub in gguf-py conversion; do \
        mkdir -p "/opt/llama-cpp/${_sub}" && \
        python3 -c "\
import sys,tarfile;\
p,d,v=sys.argv[1],sys.argv[2],sys.argv[3];\
t=tarfile.open(p);\
ms=[m for m in t.getmembers() if '/'+d+'/' in m.name];\
sys.exit('no '+d+' in source tag '+v) if not ms else None;\
root=ms[0].name.split('/'+d+'/')[0]+'/'+d+'/';\
[setattr(m,'name',m.name[len(root):]) for m in ms];\
t.extractall('/opt/llama-cpp/'+d, members=[m for m in ms if m.name], filter='data')\
" /tmp/llama-src.tar.gz "${_sub}" "${LLAMA_CPP_VERSION}" || exit 1; \
    done && \
    rm -f /tmp/llama-src.tar.gz && \
    # BOTH layouts must hold. Asserted separately so a regression names which consumer it
    # broke, rather than failing on a generic "llama-server missing".
    test -x /opt/llama-cpp/llama-quantize || \
        { echo "FATAL: ${package_name} leaves no llama-quantize at the ROOT — check_llama_cpp would reinstall over it (ADR 0036)"; exit 1; } && \
    test -f /opt/llama-cpp/convert_hf_to_gguf.py || \
        { echo "FATAL: convert_hf_to_gguf.py did not land from source tag ${LLAMA_CPP_VERSION} — GGUF export would reinstall llama.cpp"; exit 1; } && \
    test -f /opt/llama-cpp/gguf-py/gguf/__init__.py || \
        { echo "FATAL: gguf-py did not land from source tag ${LLAMA_CPP_VERSION} — the converter cannot import gguf"; exit 1; } && \
    test -f /opt/llama-cpp/conversion/__init__.py || \
        { echo "FATAL: conversion/ did not land from source tag ${LLAMA_CPP_VERSION} — the converter imports it at module scope and GGUF export dies with ModuleNotFoundError (L089)"; exit 1; } && \
    # PRESENCE IS NOT IMPORTABILITY — but the assertion that proves it CANNOT live here.
    # It has to run the converter with the interpreter the exporter uses, and in this image
    # that is /venv/unsloth, which does not exist yet: the unsloth stage is further down.
    # Asserting with /venv/main because it happens to be on hand would prove the wrong
    # environment and pass while the real one was broken, which is the exact shape of the
    # miss this whole change exists to close. The execution assertion is in the unsloth
    # stage instead, beside the venv it is about (L089, ADR 0036).
    test -x /opt/llama-cpp/llama-server || \
        { echo "FATAL: ${package_name} contains no llama-server at the root"; exit 1; } && \
    test -x /opt/llama-cpp/build/bin/llama-server || \
        { echo "FATAL: build/bin mirror lacks llama-server — studio setup.sh will not find it"; exit 1; } && \
    # PRESENCE IS NOT ENOUGH, and this is the assertion the first attempt was missing.
    # RUNPATH=$ORIGIN means each copy resolves libraries beside itself, so a mirror can be
    # complete in filenames and still not start. Run BOTH; --version is the cheapest call
    # that forces the full link closure.
    /opt/llama-cpp/llama-server --version >/dev/null || \
        { echo "FATAL: root llama-server does not execute — link closure incomplete"; exit 1; } && \
    /opt/llama-cpp/build/bin/llama-server --version >/dev/null || \
        { echo "FATAL: mirrored llama-server does not execute — the mirror is missing libraries it resolves via RUNPATH=\$ORIGIN"; exit 1; } && \
    test -f /opt/llama-cpp/libggml-cuda.so || \
        { echo "FATAL: ${package_name} ships no CUDA backend"; exit 1; } && \
    test -f /opt/llama-cpp/build/bin/libggml-cuda.so || \
        { echo "FATAL: build/bin mirror lacks libggml-cuda.so"; exit 1; } && \
    test -f /opt/llama-cpp/THIRD_PARTY_LICENSES.txt || \
        { echo "FATAL: bundle ${package_name} ships no third-party licence notice"; exit 1; } && \
    # Fingerprint the ROOT binary: it is the authoritative install now, and the
    # build/bin mirror is a hardlink of the same inode, so this covers both.
    sha256sum /opt/llama-cpp/llama-server > /opt/llama-cpp.server.sha256

ARG UNSLOTH_VERSION=0.1.35-Beta
RUN \
    set -euo pipefail && \
    # cuda-cuobjdump is still needed: the SASS arch-coverage assertion below reads the
    # SHIPPED binary. The cublas/cudart DEV packages the source build linked against are
    # no longer required — the bundle is prebuilt — but the runtime libs must still be
    # present for libggml-cuda.so to LOAD, which `ldd -r` below proves.
    apt-get update && \
    apt-get install -y --no-install-recommends cuda-cuobjdump-12-9 && \
    rm -rf /var/lib/apt/lists/* && ldconfig && \
    . /opt/nvm/nvm.sh && \
    create_app_venv unsloth main && \
    . /venv/unsloth/bin/activate && \
    uv pip install --no-cache-dir unsloth && \
    mkdir -p /opt/workspace-internal/unsloth/studio && \
    ln -sf /opt/workspace-internal/unsloth /root/.unsloth && \
    ln -sf /venv/unsloth /opt/workspace-internal/unsloth/studio/unsloth_studio && \
    # EXECUTE the vendored converter with the interpreter the studio will actually invoke
    # — the line above is what makes that /venv/unsloth, since the exporter resolves python
    # through .../studio/unsloth_studio/bin/python. `--help` is enough: argparse returns 0
    # only after every module-scope import has resolved, so gguf, conversion and torch are
    # all covered in one call. `test -f` on the files was what let a converter that could
    # not import ship green, pass QA and fail at export time on a rented GPU (L089, ADR 0036).
    /venv/unsloth/bin/python /opt/llama-cpp/convert_hf_to_gguf.py --help >/dev/null || \
        { echo "FATAL: convert_hf_to_gguf.py does not execute under /venv/unsloth — its import closure is incomplete at tag ${LLAMA_CPP_VERSION}, so GGUF export would fail at runtime (ADR 0036, L089)"; exit 1; } && \
    find /venv/unsloth/lib -name 'install_python_stack.py' -path '*/studio/*' \
        -exec sed -i 's|--torch-backend=auto|--torch-backend=cu128|' {} + && \
    # Point setup.sh at the VERIFIED bundle. Because this path differs from the canonical
    # install dir, setup.sh symlinks the canonical dir at it and sets
    # _NEED_LLAMA_SOURCE_BUILD=false + _SKIP_PREBUILT_INSTALL=true, so it neither
    # downloads (its resolver needs a real driver, absent here) nor compiles.
    #
    # Fail-closed by construction: if a future studio release drops that reuse branch,
    # setup falls through to its own prebuilt path (unavailable without a driver) and
    # then to a source build with no nvcc on PATH — which produces no libggml-cuda.so,
    # so the assertions below fail the build rather than shipping a CPU-only binary.
    export UNSLOTH_LOCAL_LLAMA_CPP_DIR=/opt/llama-cpp && \
    export SKIP_STUDIO_BASE=1 && \
    # Use the frontend dist the wheel already ships, instead of rebuilding it.
    # setup.sh's `_packaged_frontend_available` skips the build when three things hold:
    # STUDIO_LOCAL_INSTALL=0, no pyproject.toml at the repo root, and
    # frontend/dist/index.html present. Upstream's own install.sh sets that variable for
    # PyPI installs; we call `unsloth studio setup` directly, so it was never set and
    # setup fell through to its mtime heuristic — which upstream documents as unreliable
    # ("wheel extraction mtimes do not preserve build ordering"). We were therefore
    # rebuilding a frontend that ships prebuilt, on every build of every version.
    #
    # 2026.9.3 turned that waste into a hard failure: the wheel dropped the frontend
    # src/ tree (1368 .ts/.tsx files down to 17, no src/components, no src/features)
    # while keeping 14 smoke-*.tsx entry points that import it, so `tsc -b` fails with
    # dozens of TS2307. The dist itself is present and current (717 files), so the built
    # artifact was never the problem — only our rebuilding of it.
    #
    # Declaring 0 is accurate rather than a trick: this IS a pip install. Verified in
    # both 2026.9.2 and 2026.9.3 that all three conditions hold.
    export STUDIO_LOCAL_INSTALL=0 && \
    # CONDITIONAL npm workaround, and the condition is the whole point: it applies only
    # while the studio frontend ships WITHOUT its lockfile, so it retires itself the day
    # upstream puts one back. A permanent `legacy-peer-deps` would silently install a
    # dependency tree upstream never tested, forever, for a slip that is probably one
    # release long.
    #
    # unsloth 2026.9.3 shipped studio/frontend/ with no package-lock.json; 2026.9.2 had
    # one, and the pins in package.json are byte-identical between them. With the lock,
    # npm replays the recorded tree. Without it, npm re-resolves and hits a conflict that
    # has been latent since 2026-07-28: @assistant-ui/core@0.1.17 peer-requires BOTH
    # tap@^0.5.10 and store@^0.2.9, and the newest matching store@0.2.22 peer-requires
    # tap@^0.9.0, against a project pinning tap@0.5.10 — ERESOLVE, and `unsloth studio
    # setup` dies at its npm step.
    #
    # /venv/unsloth, NOT /venv/main: this image installs unsloth into its own app venv,
    # which is where the frontend lands. The standalone unsloth-studio image carries the
    # same block against /venv/main. Scanning the wrong venv would find nothing, take the
    # else branch, and leave the build failing exactly as it does today.
    #
    # npm_config_* is scoped to THIS build step and never written to an .npmrc, so the
    # shipped image's npm behaves normally. Both outcomes are logged: the day the notice
    # stops appearing is the day this block can go.
    _uns_fe="$(find /venv/unsloth/lib -type d -path '*/studio/frontend' -print -quit 2>/dev/null || true)" && \
    if [[ -n "${_uns_fe}" && ! -f "${_uns_fe}/package-lock.json" ]]; then \
        echo "NOTICE: ${_uns_fe} ships no package-lock.json — enabling legacy-peer-deps for this build only"; \
        export npm_config_legacy_peer_deps=true; \
    else \
        echo "unsloth frontend lockfile present (or frontend not found at the expected path) — no npm workaround applied"; \
    fi && \
    unsloth studio setup && \
    # PROVE the reuse branch fired — do not infer it. Two independent facts: the
    # canonical install path resolves to our tree, AND the binary is byte-identical to
    # the one whose sha256 was verified before setup ran.
    [[ "$(readlink -f /opt/workspace-internal/unsloth/llama.cpp)" == "/opt/llama-cpp" ]] || \
        { echo "FATAL: studio setup did not reuse /opt/llama-cpp — it built or downloaded its own llama.cpp"; exit 1; } && \
    sha256sum -c /opt/llama-cpp.server.sha256 >/dev/null || \
        { echo "FATAL: llama-server changed during studio setup — the verified bundle was replaced"; exit 1; } && \
    rm -f /opt/llama-cpp.server.sha256 && \
    # The binary must EXECUTE: the fork links llama-server against OpenSSL, so `test -x`
    # can pass on a binary that dies at load time.
    /opt/llama-cpp/build/bin/llama-server --version || \
        { echo "FATAL: llama-server does not execute — its link closure is incomplete"; exit 1; } && \
    # GGML_BACKEND_DL=ON, so a libggml-cuda.so whose dlopen fails is skipped SILENTLY
    # and every inference runs on CPU. `ldd -r` EXITS 0 while printing `undefined
    # symbol`, so the OUTPUT is the check, not the status. Gated by L056.
    export PATH="/usr/local/cuda/bin:${PATH}" && \
    ldd -r /opt/llama-cpp/build/bin/libggml-cuda.so > /tmp/ggml-cuda.ldd 2>&1; \
    if grep -qE "not found|undefined symbol" /tmp/ggml-cuda.ldd; then \
        echo "FATAL: libggml-cuda.so does not resolve:"; cat /tmp/ggml-cuda.ldd; exit 1; \
    fi && \
    rm -f /tmp/ggml-cuda.ldd && \
    # SASS coverage read from the BINARY, not the bundle's manifest. Bracket the QA
    # template's floor: sm_80 (its compute_cap gte 800) and sm_120 (consumer Blackwell).
    # The bundle also carries sm_75, but admitting Turing is a SEPARATE step gated on a
    # live run on Turing hardware (ADR 0018) — image first, floor second. Capture ONCE
    # then match in-shell: piping into `grep -q` SIGPIPEs cuobjdump under pipefail and
    # reports failure on a MATCH. Gated by L081.
    _elf="$(cuobjdump --list-elf /opt/llama-cpp/build/bin/libggml-cuda.so)" && \
    for _a in sm_80 sm_120; do \
        [[ "$_elf" == *"$_a"* ]] || \
            { echo "FATAL: libggml-cuda.so has no $_a SASS — wrong bundle for this image's GPU floor"; exit 1; }; \
    done && \
    # The runtime loader needs the bundle's shared objects on the path. The source build
    # copied them to /opt/llama-cpp-gpu; the bundle already lives outside the workspace
    # sync, so point at it directly rather than duplicating a gigabyte.
    echo "/opt/llama-cpp" > /etc/ld.so.conf.d/llama-cpp.conf && \
    ldconfig

# ---------- Whisper WebUI (base: torch-2.7.1) ----------
ARG WHISPER_REPO=https://github.com/jhj0517/Whisper-WebUI
ARG WHISPER_REF=v1.0.8
RUN \
    set -euo pipefail && \
    create_app_venv whisper torch-2.7.1 && \
    . /venv/whisper/bin/activate && \
    # uv, not pip: this venv has no pip of its own.
    torch_versions_pre="$({ uv pip list --format=freeze 2>/dev/null | grep -E '^(torch|torchvision|torchaudio|torchcodec)==' || :; } | sort)" && \
    { [[ "$torch_versions_pre" == *"torch=="* ]] || { echo "FATAL: no torch seen in /venv/whisper; the constraint and the drift check would be empty"; exit 1; }; } && \
    cd /opt/workspace-internal/ && \
    git clone "${WHISPER_REPO}" Whisper-WebUI && \
    cd Whisper-WebUI && \
    git checkout "${WHISPER_REF}" && \
    # Strip torch pins — provided by the base venv
    sed -i '/^torch[>=<]/d; /^torchaudio[>=<]/d; /^--extra-index-url.*pytorch/d' requirements.txt && \
    # Ensure setuptools<78 for legacy pkg_resources in build deps
    uv pip install --no-cache-dir 'setuptools<78' && \
    # Hold torch while resolving (pytorch-metric-learning 3.x wants torch>=2.14).
    printf '%s\n' "$torch_versions_pre" > /tmp/whisper-torch-constraints.txt && \
    # faster-whisper 1.1.1 can't open files on PyAV 19.
    uv pip install --no-cache-dir --no-build-isolation -c /tmp/whisper-torch-constraints.txt -r requirements.txt -r backend/requirements-backend.txt 'av<19' && \
    # uvr imports audioread without declaring it.
    uv pip install --no-cache-dir audioread && \
    /venv/whisper/bin/python -c "from uvr.models import MDX, Demucs, VrNetwork, MDXC" && \
    /venv/whisper/bin/python -c "import tempfile, wave, faster_whisper.audio as fa; f = tempfile.NamedTemporaryFile(suffix='.wav', delete=False); w = wave.open(f.name, 'wb'); w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(bytes(3200)); w.close(); fa.decode_audio(f.name)" && \
    torch_versions_post="$({ uv pip list --format=freeze 2>/dev/null | grep -E '^(torch|torchvision|torchaudio|torchcodec)==' || :; } | sort)" && \
    [[ "$torch_versions_pre" = "$torch_versions_post" ]] || { echo "torch ecosystem version drift:"; diff <(echo "$torch_versions_pre") <(echo "$torch_versions_post"); exit 1; }

# pytubefix depends on nodejs-wheel-binaries, which bundles its own Node (24.19.0 at the time of
# writing, below the Node 24 trust floor, with no fixed release on PyPI). Node compiles its roots in,
# so point the bundled binary at the image's own Node (the base's LTS), as the whisper image does.
RUN \
    set -euo pipefail && \
    for w in /venv/whisper/lib/python3*/site-packages/nodejs_wheel/bin/node; do \
        if [[ -x "$w" && ! -L "$w" ]]; then \
            own=$(ls -d /opt/nvm/versions/node/v*/bin/node 2>/dev/null | sort -V | tail -1 || true) && \
            [[ -n "$own" ]] || { echo "FATAL: no image Node to replace the bundled one"; exit 1; } && \
            ln -sf "$own" "$w" && \
            echo "bundled Node now $("$w" --version)"; \
        fi; \
    done

# ---------- ACE Step 1.5 (base: main/torch2.10) ----------
ARG ACE_STEP_REPO=https://github.com/ace-step/ACE-Step-1.5
ARG ACE_STEP_REF=v0.1.5
ARG ACE_STEP_UI_REPO=https://github.com/fspecii/ace-step-ui
ARG ACE_STEP_UI_REF=8f67d6a
RUN \
    set -euo pipefail && \
    create_app_venv ace-step main && \
    . /venv/ace-step/bin/activate && \
    . /opt/nvm/nvm.sh && \
    cd /opt/workspace-internal/ && \
    git clone "${ACE_STEP_REPO}" ACE-Step-1.5 && \
    cd ACE-Step-1.5 && \
    git checkout "${ACE_STEP_REF}" && \
    # Blackwell (compute >= 12) fix: CUDA graph capture fails in nanovllm
    sed -i 's/enforce_eager_for_vllm = bool(is_rocm or is_jetson)/is_blackwell = False\n            try:\n                cc = torch.cuda.get_device_capability()\n                is_blackwell = cc[0] >= 12\n            except Exception:\n                pass\n            enforce_eager_for_vllm = bool(is_rocm or is_jetson or is_blackwell)/' \
        acestep/llm_inference.py && \
    # Strip torch ecosystem deps — provided by the base venv
    sed -i '/^[[:space:]]*"torch[>=<;",]/d; /^[[:space:]]*"torchvision[>=<;",]/d; /^[[:space:]]*"torchaudio[>=<;",]/d; /^[[:space:]]*"torchcodec[>=<;",]/d' pyproject.toml && \
    # Fail loudly if upstream pyproject formatting changes and the strip misses a dep —
    # silent passthrough would let uv pip install clobber the base venv's torch stack
    if grep -qE '^[[:space:]]*"(torch|torchvision|torchaudio|torchcodec)([^A-Za-z0-9_-]|$)' pyproject.toml; then \
        echo "ERROR: torch ecosystem deps still present in pyproject.toml after strip:" >&2; \
        grep -nE '^[[:space:]]*"(torch|torchvision|torchaudio|torchcodec)' pyproject.toml >&2; \
        exit 1; \
    fi && \
    uv pip install --no-cache-dir hatchling && \
    uv pip install --no-cache-dir --no-build-isolation ./acestep/third_parts/nano-vllm . && \
    uv pip install --no-cache-dir bitsandbytes && \
    # UI looks for .venv in the project root
    ln -s /venv/ace-step .venv && \
    # Clone and install ace-step-ui
    cd /opt/workspace-internal/ && \
    git clone "${ACE_STEP_UI_REPO}" ace-step-ui && \
    cd ace-step-ui && \
    git checkout "${ACE_STEP_UI_REF}" && \
    # The frontend port is fixed in vite.config.ts, not configurable, and
    # 05-caddy-localhost-ports.sh and PORTAL_CONFIG both assume 3000 (ADR 0043).
    { grep -qE '^[[:space:]]*port:[[:space:]]*3000,' vite.config.ts || { echo "ERROR: ace-step-ui vite.config.ts no longer serves on port 3000; update 05-caddy-localhost-ports.sh and PORTAL_CONFIG" >&2; exit 1; }; } && \
    npm install && \
    cd server && \
    # Upstream pins better-sqlite3 ^11: it aborts under Node 24 and won't build under Node 26.
    npm pkg set dependencies.better-sqlite3=^12 && \
    npm install && \
    node -e "const v=require(\"better-sqlite3/package.json\").version; if(+v.split(\".\")[0]<12){console.error(\"FATAL: better-sqlite3 \"+v+\" cannot run on this Node; wanted >=12\");process.exit(1)} console.log(\"better-sqlite3 \"+v+\" ok for node \"+process.version)" && \
    node -e "new (require(\"better-sqlite3\"))(\":memory:\").prepare(\"select 1\").get(); console.log(\"better-sqlite3 loads and executes under \"+process.version)" && \
    cp .env.example .env

# ---------- Google Chrome (amd64 only — no aarch64 .deb from Google) ----------
RUN \
    set -euo pipefail && \
    if [[ "$(dpkg --print-architecture)" == "amd64" ]]; then \
        cd /tmp && \
        curl -o google-chrome-stable.deb -fsSL "https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb" && \
        apt-get update && apt-get install -y ./google-chrome-stable.deb && \
        rm -f google-chrome-stable.deb && apt-get clean && rm -rf /var/lib/apt/lists/* && \
        # Point google-chrome-stable at our wrapper which adds --no-sandbox (required for root)
        ln -sf /usr/local/bin/google-chrome /usr/bin/google-chrome-stable; \
    else \
        echo "Skipping Google Chrome on $(dpkg --print-architecture); Google does not publish an aarch64 .deb."; \
    fi

# ---------- Blender ----------
# Blender ships ONLY linux-x64 tarballs on the official archive — there is no
# Linux arm64 tarball at any version (verified across 4.x..5.x). So on amd64
# we install the latest official tarball; on arm64 we install Ubuntu's
# distro-packaged blender (older, but a real working .deb). Same pattern as
# derivatives/linux-desktop/Dockerfile.
ARG BLENDER_VERSION=""
RUN \
    set -euo pipefail && \
    if [[ "$(dpkg --print-architecture)" == "amd64" ]]; then \
        if [ -z "$BLENDER_VERSION" ]; then \
            MAJOR_MINOR=$(curl -fsSL "https://download.blender.org/release/" | \
                grep -oP 'Blender\K\d+\.\d+' | sort -V | tail -1) && \
            BLENDER_VERSION=$(curl -fsSL "https://download.blender.org/release/Blender${MAJOR_MINOR}/" | \
                grep -oP "blender-\K${MAJOR_MINOR}\.\d+" | sort -V | tail -1); \
        fi && \
        echo "Installing Blender ${BLENDER_VERSION} (amd64 tarball)" && \
        cd /opt && \
        wget "https://download.blender.org/release/Blender${BLENDER_VERSION%.*}/blender-${BLENDER_VERSION}-linux-x64.tar.xz" && \
        tar xf "blender-${BLENDER_VERSION}-linux-x64.tar.xz" && rm "blender-${BLENDER_VERSION}-linux-x64.tar.xz" && \
        ln -s "/opt/blender-${BLENDER_VERSION}-linux-x64/blender" /usr/bin/blender && \
        cp "/opt/blender-${BLENDER_VERSION}-linux-x64/blender.desktop" /usr/share/applications && \
        cp "/opt/blender-${BLENDER_VERSION}-linux-x64/blender.svg" /usr/share/icons/hicolor/scalable/apps/; \
    else \
        echo "Installing Blender from apt (arm64; no official Linux arm64 tarball exists)" && \
        apt-get update && \
        apt-get install --no-install-recommends -y blender && \
        apt-get clean && rm -rf /var/lib/apt/lists/*; \
    fi

# ==========================================================================
# Final assembly
# ==========================================================================

# Copy Supervisor configuration and startup scripts
COPY ./ROOT /

# ComfyUI provisioner extension (from comfyui build context)
# Build with: --build-context comfyui=../comfyui
COPY --from=comfyui ROOT/opt/instance-tools/lib/provisioner_comfyui /opt/instance-tools/lib/provisioner_comfyui
COPY --from=comfyui ROOT/opt/instance-tools/bin/ /opt/instance-tools/bin/

# Blender's bundled Python ships its own certifi (its extensions and add-ons fetch over HTTPS with
# it), which does not follow the OS store. Link it to the OS bundle, as linux-desktop does.
RUN \
    set -euo pipefail && \
    for f in /opt/blender-*/*/python/lib/python3*/site-packages/certifi/cacert.pem; do \
        if [[ -f "$f" && ! -L "$f" ]]; then ln -sf /etc/ssl/certs/ca-certificates.crt "$f"; fi; \
    done

# CA data that does not follow the OS store on its own, after every install above (ADR 0058).
RUN /opt/instance-tools/lib/refresh-ca-data.sh

# Defend against environment clashes when syncing to volume
RUN env-hash > /.env_hash
