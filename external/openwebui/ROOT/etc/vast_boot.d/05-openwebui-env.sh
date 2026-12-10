#!/bin/bash

# Environment variables for Open WebUI + Ollama

# Do not require this to be set in the template unless user wants an override
if [[ -z $PORTAL_CONFIG ]]; then
    export PORTAL_CONFIG="localhost:1111:11111:/:Instance Portal|localhost:7500:17500:/:Open WebUI|localhost:11434:21434:/:Ollama API|localhost:8080:18080:/:Jupyter|localhost:8080:8080:/terminals/1:Jupyter Terminal"
fi

# OLLAMA_MODEL takes precedence over serverless convention if set
export MODEL_NAME="${OLLAMA_MODEL:-$MODEL_NAME}"
export OLLAMA_MODEL="$MODEL_NAME"

# Bind Ollama to loopback ONLY, on the internal port (Caddy proxies external 11434 ->
# internal 21434 over localhost). Its API has no authentication.
# The bind host is not configurable (ADR 0073): only the port is kept. The launcher sources
# the same file again directly before it starts the server, which is what decides the bind.
. /opt/instance-tools/lib/ollama-loopback.sh

# Persistent model storage in workspace
export OLLAMA_MODELS="${OLLAMA_MODELS:-${WORKSPACE:-/workspace}/ollama/models}"
mkdir -p "${OLLAMA_MODELS}"

# Persistent data directory for Open WebUI (mapped to DATA_DIR at launch)
export OPEN_WEBUI_DATA_DIR="${OPEN_WEBUI_DATA_DIR:-${WORKSPACE:-/workspace}/data}"
mkdir -p "${OPEN_WEBUI_DATA_DIR}"
