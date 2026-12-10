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
# internal 21434 over localhost). Its API has no authentication. An all-interfaces host is
# rewritten to loopback, keeping the port; any other value set by the operator stands.
case "${OLLAMA_HOST:-}" in
    ""|0.0.0.0)  OLLAMA_HOST="127.0.0.1:21434" ;;
    0.0.0.0:*)   OLLAMA_HOST="127.0.0.1:${OLLAMA_HOST##*:}" ;;
esac
export OLLAMA_HOST
export OLLAMA_PORT=${OLLAMA_HOST##*:}

# Persistent model storage in workspace
export OLLAMA_MODELS="${OLLAMA_MODELS:-${WORKSPACE:-/workspace}/ollama/models}"
mkdir -p "${OLLAMA_MODELS}"

# Persistent data directory for Open WebUI (mapped to DATA_DIR at launch)
export OPEN_WEBUI_DATA_DIR="${OPEN_WEBUI_DATA_DIR:-${WORKSPACE:-/workspace}/data}"
mkdir -p "${OPEN_WEBUI_DATA_DIR}"
