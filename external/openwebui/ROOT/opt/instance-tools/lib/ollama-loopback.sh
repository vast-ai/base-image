#!/bin/bash
# Sourced, not run. Ollama's API has no authentication, so on this image it binds loopback
# and is reached through Caddy only (ADR 0073).
#
# The host part of OLLAMA_HOST is not configurable: whatever it holds, only its port is kept
# and the bind is 127.0.0.1. Nothing here tries to recognise a public address; Ollama
# accepts too many spellings of one.
#
# The launcher sources this directly before it starts the server, so a value that arrives
# from the launch environment, /etc/environment or the workspace .env is corrected. The
# boot stage sources it too, for the port.
#
# This file is pinned: the linter holds its exact text and only the default port differs
# between images (L138). Change both together.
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
if ! [[ "$_ollama_port" =~ ^[1-9][0-9]{0,4}$ ]] || (( _ollama_port > 65535 )); then
    _ollama_port=21434
fi
export OLLAMA_HOST="127.0.0.1:${_ollama_port}"
export OLLAMA_PORT="${_ollama_port}"
# Fail closed. The exports above do not take effect on a variable something earlier made
# read-only, and the caller must not start the server on whatever value that left behind.
if [[ "${OLLAMA_HOST:-}" != "127.0.0.1:${_ollama_port}" || "${OLLAMA_PORT:-}" != "${_ollama_port}" ]]; then
    echo "FATAL: could not set OLLAMA_HOST to 127.0.0.1:${_ollama_port}; refusing to continue" >&2
    unset _ollama_addr _ollama_port
    return 1
fi
unset _ollama_addr _ollama_port
