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
# The host part of OLLAMA_HOST is not configurable here (ADR 0073): whatever is set, at
# launch or by the upstream image, only its port is kept and the bind is 127.0.0.1. The
# stage does not try to recognise a public address; Ollama accepts too many spellings.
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
[[ "$_ollama_port" =~ ^[0-9]{1,5}$ ]] || _ollama_port=21434
OLLAMA_HOST="127.0.0.1:${_ollama_port}"
unset _ollama_addr _ollama_port
export OLLAMA_HOST
export OLLAMA_PORT=${OLLAMA_HOST##*:}

# Persistent model storage in workspace
export OLLAMA_MODELS="${OLLAMA_MODELS:-${WORKSPACE:-/workspace}/ollama/models}"
mkdir -p "${OLLAMA_MODELS}"

# Persistent data directory for Open WebUI (mapped to DATA_DIR at launch)
export OPEN_WEBUI_DATA_DIR="${OPEN_WEBUI_DATA_DIR:-${WORKSPACE:-/workspace}/data}"
mkdir -p "${OPEN_WEBUI_DATA_DIR}"
