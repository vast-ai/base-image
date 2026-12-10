#!/bin/bash
# Sourced, not run. Ollama's API has no authentication, so on this image it binds loopback
# and is reached through Caddy only (ADR 0073).
#
# The host part of OLLAMA_HOST is not configurable: whatever it holds, only its port is kept
# and the bind is 127.0.0.1. Nothing here tries to recognise a public address; Ollama
# accepts too many spellings of one.
#
# Sourced by the boot stage, and again by the launcher after its last environment load and
# immediately before `ollama serve`, so a value that arrives later from /etc/environment or
# the workspace .env is corrected too (L138).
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
[[ "$_ollama_port" =~ ^[0-9]{1,5}$ ]] || _ollama_port=11434
export OLLAMA_HOST="127.0.0.1:${_ollama_port}"
export OLLAMA_PORT="${_ollama_port}"
unset _ollama_addr _ollama_port
